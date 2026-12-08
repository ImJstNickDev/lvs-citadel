"""The signed-in user's account: password, TOTP, passkeys, language."""
import segno
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from citadel import db
from citadel.i18n import LANGS
from citadel.security import (MIN_PASSWORD, hash_password, new_totp_secret, totp_uri, verify_password,
                              verify_totp)
from citadel.web import deps, passkeys

router = APIRouter()


def _page(request: Request, status: int = 200, **ctx):
    u = deps.user(request)
    c = deps.conn(request)
    keys = c.execute("SELECT id, name, created_at, last_used FROM passkeys WHERE user_id = ? ORDER BY created_at",
                     (u["id"],)).fetchall()
    totp_qr = None
    if u["totp_secret"] and not u["totp_enabled"]:
        uri = totp_uri(u["totp_secret"], u["username"], db.get_setting(c, "instance_name") or "LVS Citadel")
        totp_qr = segno.make(uri, error="m").svg_inline(scale=5, border=2, dark="#000", light="#fff")
    return deps.render(request, "account/account.html", status=status, passkeys=keys, totp_qr=totp_qr, **ctx)


def _back(anchor: str = "") -> RedirectResponse:
    return RedirectResponse(f"/account{anchor}", status_code=303)


@router.get("/account")
async def account(request: Request):
    return _page(request, notice=request.query_params.get("notice"))


@router.post("/account/password")
async def change_password(request: Request):
    u = deps.user(request)
    data = await deps.form(request)
    if not verify_password(u["password_hash"], data.get("current", "")):
        return _page(request, 400, error="account.current_wrong")
    new = data.get("password", "")
    if len(new) < MIN_PASSWORD:
        return _page(request, 400, error="user.password_short")
    if new != data.get("password2", ""):
        return _page(request, 400, error="user.password_mismatch")
    c = deps.conn(request)
    c.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new), u["id"]))
    c.execute("DELETE FROM sessions WHERE user_id = ? AND token_hash != ?", (u["id"], u["token_hash"]))
    db.audit(c, "account.password", user=u, ip=deps.client_ip(request))
    return RedirectResponse("/account?notice=account.password_changed", status_code=303)


@router.post("/account/totp/start")
async def totp_start(request: Request):
    u = deps.user(request)
    await deps.form(request)
    if not u["totp_enabled"]:
        deps.conn(request).execute("UPDATE users SET totp_secret = ? WHERE id = ?", (new_totp_secret(), u["id"]))
    return _back("#totp")


@router.post("/account/totp/confirm")
async def totp_confirm(request: Request):
    u = deps.user(request)
    data = await deps.form(request)
    if u["totp_enabled"] or not u["totp_secret"]:
        return _back("#totp")
    if not verify_totp(u["totp_secret"], data.get("code", "")):
        return _page(request, 400, error="login.totp_wrong")
    c = deps.conn(request)
    c.execute("UPDATE users SET totp_enabled = 1 WHERE id = ?", (u["id"],))
    db.audit(c, "account.totp_enabled", user=u, ip=deps.client_ip(request))
    return RedirectResponse("/account?notice=account.totp_on", status_code=303)


@router.post("/account/totp/disable")
async def totp_disable(request: Request):
    u = deps.user(request)
    data = await deps.form(request)
    if u["totp_enabled"] and not verify_password(u["password_hash"], data.get("current", "")):
        return _page(request, 400, error="account.current_wrong")
    c = deps.conn(request)
    c.execute("UPDATE users SET totp_enabled = 0, totp_secret = NULL WHERE id = ?", (u["id"],))
    db.audit(c, "account.totp_disabled", user=u, ip=deps.client_ip(request))
    return RedirectResponse("/account?notice=account.totp_off", status_code=303)


@router.post("/account/passkeys/options")
async def passkey_options(request: Request):
    u = deps.user(request)
    deps.check_csrf_header(request)
    return passkeys.registration_options(request, u)


@router.post("/account/passkeys/verify")
async def passkey_verify(request: Request):
    u = deps.user(request)
    deps.check_csrf_header(request)
    payload = await request.json()
    name = (payload.get("name") or "").strip()[:64] or "Passkey"
    try:
        verified = passkeys.verify_registration(request, u, payload.get("credential") or {})
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Passkey registration failed")
    c = deps.conn(request)
    c.execute("INSERT INTO passkeys (user_id, credential_id, public_key, sign_count, name, created_at) VALUES (?, ?, ?, ?, ?, ?)",
              (u["id"], verified.credential_id, verified.credential_public_key, verified.sign_count, name, db.now()))
    db.audit(c, "account.passkey_added", user=u, detail=name, ip=deps.client_ip(request))
    return JSONResponse({"redirect": "/account?notice=account.passkey_added"})


@router.post("/account/passkeys/{passkey_id}/delete")
async def passkey_delete(request: Request, passkey_id: int):
    u = deps.user(request)
    await deps.form(request)
    c = deps.conn(request)
    row = c.execute("SELECT name FROM passkeys WHERE id = ? AND user_id = ?", (passkey_id, u["id"])).fetchone()
    if row:
        c.execute("DELETE FROM passkeys WHERE id = ?", (passkey_id,))
        db.audit(c, "account.passkey_removed", user=u, detail=row["name"], ip=deps.client_ip(request))
    return _back("#passkeys")


@router.post("/account/language")
async def language(request: Request):
    u = deps.user(request)
    data = await deps.form(request)
    lang = data.get("locale")
    deps.conn(request).execute("UPDATE users SET locale = ? WHERE id = ?", (lang if lang in LANGS else None, u["id"]))
    return _back()
