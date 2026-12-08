"""Device API v1 (LVS Sentinel). Requests are signed with the device key; replies carry
envelopes signed with the instance key. See docs/protocol.md."""
import json
import re
import secrets

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from citadel import db, licenses
from citadel.instance_keys import fingerprint, sign
from citadel.protocol import (b64u, license_id, load_device_key, normalize_secret, signing_string,
                              unb64u, verify)
from citadel.security import clear_failures, record_failure, same, throttled
from citadel.web import deps

router = APIRouter(prefix="/api/v1")
MAX_BODY = 64 * 1024
_LICENSE_RE = re.compile(r"^\d{4}$")
# Fields a check-in may report, with their types. Anything else is dropped.
STATUS_FIELDS = {
    "battery": int, "charging": bool, "uptime": int, "storage_free": int, "storage_total": int,
    "network": str, "sentinel": str, "sentinel_code": int, "build": str, "android": str,
    "device_owner": bool, "setup_complete": bool, "state_seq": int,
}
INFO_FIELDS = {"serial": str, "model": str, "manufacturer": str, "build": str, "android": str,
               "sentinel": str, "sentinel_code": int}


def error(status: int, code: str, **extra) -> JSONResponse:
    return JSONResponse({"error": code, **extra}, status_code=status)


def clean(data, fields: dict) -> dict:
    out = {}
    if isinstance(data, dict):
        for key, kind in fields.items():
            value = data.get(key)
            if isinstance(value, kind) and not (kind is int and isinstance(value, bool)):
                out[key] = value[:200] if isinstance(value, str) else value
    return out


async def read_body(request: Request) -> bytes | None:
    body = await request.body()
    return body if len(body) <= MAX_BODY else None


def signed_headers(request: Request) -> tuple[str, int, bytes] | None:
    lic = request.headers.get("x-lvs-license", "")
    seq = request.headers.get("x-lvs-seq", "")
    sig = request.headers.get("x-lvs-signature", "")
    if not _LICENSE_RE.match(lic) or not seq.isdigit() or not sig or len(seq) > 18:
        return None
    try:
        return lic, int(seq), unb64u(sig)
    except ValueError:
        return None


def state_payload(request: Request, row, req_seq: int, **extra) -> dict:
    c = deps.conn(request)
    return {
        "license": license_id(row["number"]),
        "instance": fingerprint(request.app.state.cfg.keys_dir),
        "state": row["state"],
        "seq": row["state_seq"],
        "req": req_seq,
        "interval": licenses.interval(c),
        "issued": db.now(),
        **extra,
    }


@router.post("/activate")
async def activate(request: Request):
    c = deps.conn(request)
    ip = deps.client_ip(request) or "?"
    body = await read_body(request)
    hdr = signed_headers(request)
    if body is None:
        return error(413, "too_large")
    try:
        data = json.loads(body)
        number = int(data["license"])
        secret = normalize_secret(str(data["secret"]))
        key_der = unb64u(str(data["device_key"]))
    except (ValueError, KeyError, TypeError):
        return error(400, "bad_request")
    if hdr is None or hdr[0] != data["license"] or hdr[1] != 1:
        return error(400, "bad_request")
    keys = (f"activate-ip:{ip}", f"activate-license:{number}")
    if throttled(c, *keys):
        return error(429, "throttled")
    row = licenses.get(c, number)
    if row is None or not row["activation_secret"] or not same(row["activation_secret"], secret):
        record_failure(c, *keys)
        db.audit(c, "device.activation_failed", target=license_id(number) if row else None, ip=ip)
        return error(403, "invalid_code")
    if row["state"] != "active":
        return error(403, "revoked")
    key = load_device_key(key_der)
    if key is None or not verify(key, signing_string("POST", request.url.path, hdr[0], 1, body), hdr[2]):
        return error(400, "bad_signature")

    unlock_secret = secrets.token_bytes(32)
    c.execute("BEGIN IMMEDIATE")
    try:
        done = c.execute(
            """UPDATE licenses SET device_key = ?, unlock_secret = ?, activated_at = ?, activations = activations + 1,
                   activation_secret = NULL, activation_created = NULL, last_req_seq = 1, last_seen = ?, last_ip = ?,
                   device_info = ?, status = NULL
               WHERE number = ? AND activation_secret = ?""",
            (key_der, unlock_secret, db.now(), db.now(), ip, json.dumps(clean(data.get("device"), INFO_FIELDS)),
             number, row["activation_secret"])).rowcount
        if not done:                                   # raced with another activation
            c.execute("ROLLBACK")
            return error(403, "invalid_code")
        db.audit(c, "device.activated", target=license_id(number), ip=ip)
        clear_failures(c, *keys)
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    row = licenses.get(c, number)
    payload = state_payload(request, row, 1, t="activation", unlock_secret=b64u(unlock_secret))
    return JSONResponse({"activation": sign(request.app.state.cfg.keys_dir, payload)})


@router.post("/checkin")
async def checkin(request: Request):
    c = deps.conn(request)
    ip = deps.client_ip(request) or "?"
    body = await read_body(request)
    hdr = signed_headers(request)
    if body is None:
        return error(413, "too_large")
    if hdr is None:
        return error(400, "bad_request")
    keys = (f"device-ip:{ip}",)
    if throttled(c, *keys):
        return error(429, "throttled")
    lic, seq, sig = hdr
    row = licenses.get(c, int(lic))
    key = load_device_key(row["device_key"]) if row and row["device_key"] else None
    if key is None or not verify(key, signing_string("POST", request.url.path, lic, seq, body), sig):
        record_failure(c, *keys)
        return error(401, "unauthorized")
    if seq <= row["last_req_seq"]:
        return error(409, "stale_seq", last=row["last_req_seq"])
    try:
        data = json.loads(body) if body else {}
    except ValueError:
        return error(400, "bad_request")
    status = clean(data.get("status"), STATUS_FIELDS)
    c.execute("UPDATE licenses SET last_req_seq = ?, last_seen = ?, last_ip = ?, status = ? WHERE number = ? AND last_req_seq < ?",
              (seq, db.now(), ip, json.dumps(status), row["number"], seq))
    payload = state_payload(request, row, seq, t="state", commands=[])
    return JSONResponse({"state": sign(request.app.state.cfg.keys_dir, payload)})
