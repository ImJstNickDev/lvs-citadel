"""Device API v1 (LVS Sentinel). Requests are signed with the device key; replies carry
envelopes signed with the instance key. See docs/protocol.md."""
import asyncio
import json
import re
import secrets
import time

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from citadel import commands, db, diagnostics, licenses, live, remote_files, stackshot, tunnels
from citadel.imaging import catalog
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
    "maintenance_until": int, "maintenance_id": int, "pin_set": bool,
    "kiosk": str, "kiosk_restart": int, "adb_wifi": str, "ip": str, "cmd_last": int,
    "private_dns": str, "private_dns_host": str, "private_dns_active": bool,
    "image_build": int, "brightness": int, "brightness_auto": bool, "volume": int, "screen_timeout": int, "timezone": str, "device_name": str,
}
# One app of the inventory: package, version code and name, label, enabled, system, uninstall blocked.
APP_FIELDS = {"p": str, "v": int, "n": str, "l": str, "e": bool, "s": bool, "b": bool}
MAX_APPS = 400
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
        **licenses.device_policy(row),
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
    live.notify(number, "activation")        # an installer waiting on this license hears it now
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
    # after a restore from an older backup the tablet may be ahead: catch up, so that it accepts the
    # signed state and does not mistake the next maintenance request or kiosk restart for an old one
    for col, key in (("state_seq", "state_seq"), ("maint_id", "maintenance_id"), ("kiosk_restart", "kiosk_restart")):
        if isinstance(status.get(key), int) and status[key] > row[col]:
            c.execute(f"UPDATE licenses SET {col} = ? WHERE number = ?", (status[key], row["number"]))
    row = licenses.get(c, row["number"])
    commands.record_results(c, row["number"], data.get("results"))
    if len(data.get("results") or []) < 50 and commands.catch_up(c, row["number"], status.get("cmd_last")):
        live.notify(row["number"], "commands")
    diagnostics.sample(c, row["number"], status)
    live.notify(row["number"], "device")
    if data.get("results"):
        live.notify(row["number"], "commands")
    if isinstance(data.get("apps"), list):        # sent only when it changes
        apps = [a for a in (clean(x, APP_FIELDS) for x in data["apps"][:MAX_APPS])
                if catalog.PACKAGE_RE.match(a.get("p", ""))]
        c.execute("UPDATE licenses SET apps = ?, apps_at = ? WHERE number = ?",
                  (json.dumps(sorted(apps, key=lambda a: a["p"])), db.now(), row["number"]))
    payload = state_payload(request, row, seq, t="state", commands=commands.pending(c, row["number"]))
    return JSONResponse({"state": sign(request.app.state.cfg.keys_dir, payload)})


@router.get("/apps/{lic}/{package}/{version_code}.apk")
async def apk(request: Request, lic: str, package: str, version_code: int, t: str = ""):
    """APK download for an app_install command: the token in its URL is tied to the license's
    unlock secret, the package and the version."""
    if not _LICENSE_RE.match(lic) or not catalog.PACKAGE_RE.match(package):
        return error(404, "not_found")
    c = deps.conn(request)
    ip = deps.client_ip(request) or "?"
    keys = (f"device-ip:{ip}",)
    if throttled(c, *keys):
        return error(429, "throttled")
    row = licenses.get(c, int(lic))
    if row is None or not row["unlock_secret"] or not same(t, commands.apk_token(row["unlock_secret"], row["number"],
                                                                                 package, version_code)):
        record_failure(c, *keys)
        return error(403, "forbidden")
    app = catalog.find(request.app.state.cfg.apps_dir, f"{package}:{version_code}")
    if app is None:
        return error(404, "not_found")
    return FileResponse(app.path, media_type="application/vnd.android.package-archive")


LIVE_LABEL = "LVS1-live"


def live_signing(lic: str, nonce: bytes) -> bytes:
    return f"{LIVE_LABEL}\n{lic}\n{b64u(nonce)}".encode()


@router.websocket("/live")
async def live_channel(ws: WebSocket):
    """The tablet's live channel (see citadel/live.py). Citadel sends a nonce, the tablet
    answers with its license and the nonce signed with its device key; then heartbeats and,
    in live mode, status messages go up, "sync" and "live" requests go down."""
    await ws.accept()
    cfg = ws.app.state.cfg
    ip = ws.client.host if ws.client else "?"
    nonce = secrets.token_bytes(24)
    await ws.send_json({"t": "hello", "v": 1, "nonce": b64u(nonce), "heartbeat": live.HEARTBEAT})
    c = db.connect(cfg.db_path)
    try:
        try:
            msg = await asyncio.wait_for(ws.receive_json(), 15)
        except (asyncio.TimeoutError, ValueError, WebSocketDisconnect):
            await ws.close(code=4400)
            return
        keys = (f"device-ip:{ip}",)
        if throttled(c, *keys):
            await ws.close(code=4429)
            return
        lic = str(msg.get("license", "")) if isinstance(msg, dict) else ""
        row = licenses.get(c, int(lic)) if _LICENSE_RE.match(lic) else None
        key = load_device_key(row["device_key"]) if row and row["device_key"] else None
        try:
            sig = unb64u(str(msg.get("sig", "")))
        except ValueError:
            sig = b""
        if msg.get("t") != "auth" or key is None or not verify(key, live_signing(lic, nonce), sig):
            record_failure(c, *keys)
            await ws.close(code=4401)
            return
        number = row["number"]
    finally:
        c.close()
    ch = live.attach(number)
    await ws.send_json({"t": "ok"})
    last_db = 0.0

    async def reader():
        nonlocal last_db
        while True:
            m = await asyncio.wait_for(ws.receive_json(), live.DEAD_AFTER)
            ch.last_message = time.time()
            if isinstance(m, dict) and str(m.get("t", "")).startswith(("shell_", "tun_", "screen_", "files_")):
                live.from_tablet(number, m)
                continue
            if isinstance(m, dict) and m.get("t") == "stackshot_state":
                if stackshot.set_phase(number, m):
                    live.notify(number, "commands")
                continue
            if isinstance(m, dict) and m.get("t") == "stackshot":
                # writing and analysing a large bundle must not hold up the event loop
                if await asyncio.to_thread(_stackshot_chunk, cfg, number, m):
                    live.notify(number, "commands")
                continue
            if isinstance(m, dict) and m.get("t") == "screenshot":
                conn = db.connect(cfg.db_path)
                try:
                    if diagnostics.store_screenshot(conn, cfg.data_dir, number, m.get("id"), m.get("data")):
                        live.notify(number, "commands")
                finally:
                    conn.close()
                continue
            status = clean(m.get("status"), STATUS_FIELDS) if isinstance(m, dict) and m.get("t") == "status" else None
            if status is None and time.time() - last_db < 60:
                continue
            last_db = time.time()
            conn = db.connect(cfg.db_path)
            try:
                if status is not None:
                    conn.execute("UPDATE licenses SET last_seen = ?, last_ip = ?, status = ? WHERE number = ?",
                                 (db.now(), ip, json.dumps(status), number))
                    diagnostics.sample(conn, number, status)
                    live.notify(number, "device")
                else:
                    conn.execute("UPDATE licenses SET last_seen = ?, last_ip = ? WHERE number = ?", (db.now(), ip, number))
            finally:
                conn.close()

    async def writer():
        while True:
            m = await ch.queue.get()
            if m.get("t") == "close":
                return
            await ws.send_json(m)

    tasks = [asyncio.create_task(reader()), asyncio.create_task(writer())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        live.detach(ch)
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass                                    # the tablet has already gone


SCREEN_LABEL = "LVS1-screen"


async def _device_auth(ws: WebSocket, label: str):
    """The handshake of the side channels the tablet opens when asked (screen, files): Citadel
    sends a nonce, the tablet answers with its license, the session id and both signed with
    its device key. (license row, sid), or None after closing the socket."""
    await ws.accept()
    cfg = ws.app.state.cfg
    ip = ws.client.host if ws.client else "?"
    nonce = secrets.token_bytes(24)
    await ws.send_json({"t": "hello", "v": 1, "nonce": b64u(nonce)})
    try:
        msg = await asyncio.wait_for(ws.receive_json(), 15)
    except (asyncio.TimeoutError, ValueError, KeyError, WebSocketDisconnect):
        await ws.close(code=4400)
        return None
    c = db.connect(cfg.db_path)
    try:
        keys = (f"device-ip:{ip}",)
        if throttled(c, *keys):
            await ws.close(code=4429)
            return None
        lic = str(msg.get("license", "")) if isinstance(msg, dict) else ""
        sid = str(msg.get("sid", "")) if isinstance(msg, dict) else ""
        row = licenses.get(c, int(lic)) if _LICENSE_RE.match(lic) else None
        key = load_device_key(row["device_key"]) if row and row["device_key"] else None
        try:
            sig = unb64u(str(msg.get("sig", "")))
        except ValueError:
            sig = b""
        if msg.get("t") != "auth" or key is None or \
                not verify(key, f"{label}\n{lic}\n{sid}\n{b64u(nonce)}".encode(), sig):
            record_failure(c, *keys)
            await ws.close(code=4401)
            return None
    finally:
        c.close()
    return row, sid


@router.websocket("/screen")
async def screen_channel(ws: WebSocket):
    """The video of a remote screen session (see live.Screen), opened by the tablet when asked
    on its live channel (see _device_auth). Then binary packets go up (kind, flags, time,
    H.264 data) and the viewer's touches, keys and requests go down."""
    auth = await _device_auth(ws, SCREEN_LABEL)
    if auth is None:
        return
    row, sid = auth
    s = live.screen(sid)
    if s is None or s.number != row["number"] or s.linked.is_set():
        await ws.close(code=4404)
        return
    s.linked.set()
    await ws.send_json({"t": "ok"})

    async def up():
        while True:
            m = await ws.receive()
            if m.get("type") == "websocket.disconnect":
                return
            if m.get("bytes"):
                s.packet(m["bytes"])

    async def down():
        while True:
            await ws.send_json(await s.down.get())

    tasks = [asyncio.create_task(up()), asyncio.create_task(down()), asyncio.create_task(s.ended.wait())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        s.ended.set()
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass


@router.websocket("/files")
async def files_channel(ws: WebSocket):
    """The file manager's connection (see remote_files), opened by the tablet when asked on its
    live channel (see _device_auth). Requests and uploaded pieces go down, answers and
    contents come up."""
    auth = await _device_auth(ws, remote_files.LABEL)
    if auth is None:
        return
    row, sid = auth
    s = remote_files.by_sid(sid)
    if s is None or s.number != row["number"] or s.linked.is_set():
        await ws.close(code=4404)
        return
    s.linked.set()
    await ws.send_json({"t": "ok"})

    async def up():
        while True:
            m = await ws.receive()
            if m.get("type") == "websocket.disconnect":
                return
            if m.get("bytes") is not None:
                await s.from_tablet(m["bytes"])
            elif m.get("text"):
                try:
                    await s.from_tablet(json.loads(m["text"]))
                except ValueError:
                    pass

    async def down():
        while True:
            m = await s.down.get()
            if isinstance(m, bytes):
                await ws.send_bytes(m)
            else:
                await ws.send_json(m)

    tasks = [asyncio.create_task(up()), asyncio.create_task(down()), asyncio.create_task(s.ended.wait())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        s.close("the tablet closed the connection")
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass


def _stackshot_chunk(cfg, number: int, m: dict) -> bool:
    conn = db.connect(cfg.db_path)
    try:
        return stackshot.receive(conn, cfg.data_dir, number, m)
    finally:
        conn.close()


TUNNEL_CHUNK = 32 * 1024


@router.websocket("/tunnel")
async def adb_tunnel(ws: WebSocket):
    """adb tunnel for the LVS installer (M7): `Authorization: Bearer <token>` of a tunnel an
    Owner created on the license page. Binary frames both ways; the tablet connects them to
    its own adbd only during maintenance and with an authorization signed by this instance."""
    cfg = ws.app.state.cfg
    auth = ws.headers.get("authorization", "")
    token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    c = db.connect(cfg.db_path)
    try:
        tun = tunnels.lookup(c, token) if token else None
        lic = c.execute("SELECT * FROM licenses WHERE number = ?", (tun["license"],)).fetchone() if tun else None
    finally:
        c.close()
    if tun is None or lic is None:
        await ws.close(code=4401)
        return
    number, tunnel_id = tun["license"], tun["id"]
    st = licenses.status(lic)
    if not st.get("maintenance_until") or not st.get("adb_wifi"):
        await ws.close(code=4403, reason="maintenance with wireless debugging is off")
        return
    if not live.connected(number) or live.tunnels_open(number) >= tunnels.MAX_CONNECTIONS:
        await ws.close(code=4409, reason="tablet offline or too many tunnels")
        return
    await ws.accept()
    sid = "t-" + secrets.token_urlsafe(9)
    w = live.shell_attach(number, sid)
    envelope = sign(cfg.keys_dir, {"t": "tunnel", "license": license_id(number), "instance": fingerprint(cfg.keys_dir),
                                   "sid": sid, "exp": db.now() + 60})
    live.to_tablet(number, {"t": "tun_open", "sid": sid, "auth": envelope})
    ip = ws.client.host if ws.client else None

    def record(action: str | None = None) -> None:
        c = db.connect(cfg.db_path)
        try:
            tunnels.touch(c, tunnel_id)
            if action:
                user = c.execute("SELECT * FROM users WHERE username = ?", (tun["username"],)).fetchone()
                db.audit(c, action, user=user, target=license_id(number), detail=f"tunnel {tunnel_id}", ip=ip)
        finally:
            c.close()

    try:
        first = await asyncio.wait_for(w.queue.get(), 10)
    except asyncio.TimeoutError:
        first = {"t": "tun_error", "msg": "no answer from the tablet"}
    if first.get("t") != "tun_ok":
        live.shell_detach(sid)
        await ws.close(code=4502, reason=str(first.get("msg", "refused"))[:100])
        return
    record("license.tunnel_opened")
    kicked = tunnels.register(tunnel_id)
    last = [time.monotonic()]

    async def from_client():
        while True:
            m = await ws.receive()
            if m.get("type") == "websocket.disconnect":
                return
            data = m.get("bytes")
            if data:
                last[0] = time.monotonic()
                for i in range(0, len(data), TUNNEL_CHUNK):
                    live.to_tablet(number, {"t": "tun_data", "sid": sid, "data": b64u(data[i:i + TUNNEL_CHUNK])})

    async def to_client():
        while True:
            m = await w.queue.get()
            if m.get("t") == "tun_data":
                last[0] = time.monotonic()
                await ws.send_bytes(unb64u(str(m.get("data", ""))))
            elif m.get("t") in ("tun_close", "tun_error", "error"):
                return

    async def watchdog():
        """Closed from the page, expired, or IDLE seconds without traffic."""
        while True:
            try:
                await asyncio.wait_for(kicked.wait(), 30)
                return
            except asyncio.TimeoutError:
                pass
            if time.monotonic() - last[0] > tunnels.IDLE:
                return
            c = db.connect(cfg.db_path)
            try:
                if not tunnels.is_open(c, tunnel_id):
                    return
                tunnels.touch(c, tunnel_id)
            finally:
                c.close()

    tasks = [asyncio.create_task(from_client()), asyncio.create_task(to_client()), asyncio.create_task(watchdog())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        tunnels.unregister(tunnel_id, kicked)
        live.to_tablet(number, {"t": "tun_close", "sid": sid})
        live.shell_detach(sid)
        record("license.tunnel_closed")
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass
