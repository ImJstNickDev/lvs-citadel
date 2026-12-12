"""/connect: a signed-in user lets an lvs-installer in with the code it shows, and the
installer's API (link, token, images, downloads, activation codes), authorized by that token."""
import asyncio
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

import segno

from citadel import db, installer_links, licenses, live
from citadel.protocol import format_secret, license_id, qr_text
from citadel.security import clear_failures, record_failure, throttled
from citadel.web import deps
from citadel.web.routes_images import archive_path

router = APIRouter()


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers={"Cache-Control": "no-store"})


# --- the page ---------------------------------------------------------------------------

@router.get("/connect")
async def connect_page(request: Request, code: str = ""):
    deps.user(request)
    return deps.render(request, "connect.html", step="code", code=installer_links.normalize(code)[:9])


@router.post("/connect")
async def connect_code(request: Request):
    me = deps.user(request)
    c = deps.conn(request)
    data = await deps.form(request)
    keys = (f"connect-user:{me['id']}", f"connect-ip:{deps.client_ip(request)}")
    if throttled(c, *keys):
        return deps.render(request, "connect.html", status=429, step="code", error="error.throttled", code="")
    row = installer_links.pending(c, str(data.get("code", "")))
    if row is None:
        record_failure(c, *keys)
        return deps.render(request, "connect.html", status=400, step="code", error="connect.code_wrong",
                           code=installer_links.normalize(str(data.get("code", "")))[:9])
    clear_failures(c, *keys)
    return deps.render(request, "connect.html", step="confirm", link=row, token_days=installer_links.TOKEN_DAYS)


@router.post("/connect/confirm")
async def connect_confirm(request: Request):
    me = deps.user(request)
    c = deps.conn(request)
    data = await deps.form(request)
    row = installer_links.pending(c, str(data.get("code", "")))
    allow = data.get("decision") == "allow"
    if row is None or not installer_links.decide(c, row["id"], me, allow):
        return deps.render(request, "connect.html", status=400, step="code", error="connect.code_expired", code="")
    db.audit(c, "installer.linked" if allow else "installer.refused", user=me, target=row["client"] or None,
             ip=deps.client_ip(request))
    return deps.render(request, "connect.html", step="done" if allow else "refused", link=row)


@router.post("/account/installers/{link_id}/revoke")
async def installer_revoke(request: Request, link_id: int):
    me = deps.user(request)
    c = deps.conn(request)
    await deps.form(request)
    if installer_links.revoke(c, link_id, me["id"]):
        db.audit(c, "installer.revoked", user=me, target=str(link_id), ip=deps.client_ip(request))
    return RedirectResponse("/account?notice=connect.revoked#installers", status_code=303)


# --- the installer's API ----------------------------------------------------------------

async def _json(request: Request) -> dict:
    try:
        data = await request.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _token(request: Request):
    """The installer link behind the Bearer token, or None."""
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return None
    c = deps.conn(request)
    row = installer_links.lookup(c, auth[7:].strip())
    if row is not None:
        installer_links.touch(c, row["id"], deps.client_ip(request))
    return row


@router.post("/api/installer/link")
async def api_link(request: Request):
    data = await _json(request)
    client = str(data.get("client") or "lvs-installer")
    link = installer_links.start(deps.conn(request), client, deps.client_ip(request))
    if link is None:
        return _error(429, "too_many")
    url = deps.public_origin(request) + "/connect"
    return JSONResponse(link | {"verification_uri": url, "verification_uri_complete": f"{url}?code={link['user_code']}"},
                        headers={"Cache-Control": "no-store"})


@router.post("/api/installer/token")
async def api_token(request: Request):
    data = await _json(request)
    c = deps.conn(request)
    state, info = installer_links.poll(c, str(data.get("device_code") or ""))
    if state != "ok" or info is None:
        return _error(428 if state == "pending" else 400, state)
    return JSONResponse({"token": info["token"], "expires_at": info["expires_at"], "user": info["user"],
                         "instance": db.get_setting(c, "instance_name") or "LVS Citadel"},
                        headers={"Cache-Control": "no-store"})


@router.get("/api/installer/me")
async def api_me(request: Request):
    row = _token(request)
    if row is None:
        return _error(401, "unauthorized")
    return JSONResponse({"user": row["username"], "expires_at": row["token_expires"],
                         "instance": db.get_setting(deps.conn(request), "instance_name") or "LVS Citadel"},
                        headers={"Cache-Control": "no-store"})


@router.post("/api/installer/logout")
async def api_logout(request: Request):
    row = _token(request)
    if row is None:
        return _error(401, "unauthorized")
    installer_links.revoke(deps.conn(request), row["id"])
    return JSONResponse({"ok": True})


@router.get("/api/installer/images")
async def api_images(request: Request):
    if _token(request) is None:
        return _error(401, "unauthorized")
    return JSONResponse(installer_links.images(deps.conn(request)), headers={"Cache-Control": "no-store"})


@router.get("/api/installer/builds/{build_id}")
async def api_download(request: Request, build_id: int):
    """A finished archive; Range requests let the installer resume."""
    row = _token(request)
    if row is None:
        return _error(401, "unauthorized")
    c = deps.conn(request)
    b = c.execute("SELECT * FROM builds WHERE id = ? AND state = 'done' AND file IS NOT NULL", (build_id,)).fetchone()
    if b is None:
        return _error(404, "not_found")
    try:
        path = archive_path(request, b)
    except HTTPException:
        return _error(404, "not_found")
    if not path.is_file():
        return _error(404, "not_found")
    if not request.headers.get("range"):
        target = f"license {b['license']:04d}" if b["license"] else f"base {b['release']}"
        db.audit(c, "image.downloaded", user={"id": row["user_id"], "username": row["username"]}, target=target,
                 detail=f"{path.name} (installer)", ip=deps.client_ip(request))
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)


def _activation(row) -> dict:
    """What the installer shows at the end: the QR and the typed code, or that the tablet is
    already activated and a new code is needed."""
    secret = row["activation_secret"]
    info = licenses.device_info(row)
    out = {"license": license_id(row["number"]), "activated": row["activated_at"] is not None,
           "activated_at": row["activated_at"], "device": {k: info.get(k) for k in ("model", "serial")},
           "revoked": row["state"] == "revoked", "code": None, "qr_text": None, "qr_svg": None}
    if secret and row["state"] != "revoked":
        text = qr_text(row["number"], secret)
        out |= {"code": format_secret(secret), "qr_text": text,
                "qr_svg": segno.make(text, error="m").svg_inline(scale=6, border=3, dark="#000", light="#fff",
                                                                 omitsize=True)}
    return out


WAIT_MAX = 30


@router.get("/api/installer/licenses/{number}/activation")
async def api_activation(request: Request, number: int, wait: int = 0, since: int = 0):
    """With wait (seconds, at most 30) the answer waits until the license is activated after
    `since` (its activated_at as last seen, 0 = never): the installer hears the tablet use the
    code the moment it happens."""
    if _token(request) is None:
        return _error(401, "unauthorized")
    c = deps.conn(request)
    row = licenses.get(c, number)
    if row is None:
        return _error(404, "not_found")
    if wait > 0 and (row["activated_at"] or 0) <= since and row["state"] != "revoked":
        w = live.subscribe(number)
        try:
            deadline = time.monotonic() + min(wait, WAIT_MAX)
            while (left := deadline - time.monotonic()) > 0:
                try:                                # a notification, or a look every 5 s anyway
                    await asyncio.wait_for(w.queue.get(), min(left, 5))
                except TimeoutError:
                    pass
                if await request.is_disconnected():
                    break
                row = licenses.get(c, number)
                if row is None or (row["activated_at"] or 0) > since or row["state"] == "revoked":
                    break
        finally:
            live.unsubscribe(number, w)
        if row is None:
            return _error(404, "not_found")
    return JSONResponse(_activation(row), headers={"Cache-Control": "no-store"})


@router.post("/api/installer/licenses/{number}/activation")
async def api_new_activation(request: Request, number: int):
    """A new single-use code, as "New activation code" on the license page does."""
    link_row = _token(request)
    if link_row is None:
        return _error(401, "unauthorized")
    c = deps.conn(request)
    row = licenses.get(c, number)
    if row is None:
        return _error(404, "not_found")
    if row["state"] == "revoked":
        return _error(409, "revoked")
    licenses.new_activation(c, number)
    db.audit(c, "license.activation_code", user={"id": link_row["user_id"], "username": link_row["username"]},
             target=license_id(number), detail="installer", ip=deps.client_ip(request))
    return JSONResponse(_activation(licenses.get(c, number)), headers={"Cache-Control": "no-store"})
