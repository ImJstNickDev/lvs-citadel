"""Login (password + optional TOTP, or passkey) and logout."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from citadel import db
from citadel.security import DUMMY_HASH, clear_failures, record_failure, throttled, verify_password, verify_totp
from citadel.web import deps, passkeys

router = APIRouter()


@router.get("/login")
async def login_page(request: Request):
    if deps.session(request) is not None and not deps.session(request)["mfa_pending"]:
        return RedirectResponse(deps.safe_next(request.query_params.get("next")), status_code=303)
    return deps.render(request, "login.html", next=deps.safe_next(request.query_params.get("next")))


@router.post("/login")
async def login(request: Request):
    c = deps.conn(request)
    data = await deps.form(request, csrf=False)
    username = (data.get("username") or "").strip()
    nxt = deps.safe_next(data.get("next"))
    keys = (f"ip:{deps.client_ip(request)}", f"user:{username.lower()}")
    if throttled(c, *keys):
        return deps.render(request, "login.html", status=429, error="error.throttled", next=nxt, username=username)
    row = c.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    ok = verify_password(row["password_hash"] if row else DUMMY_HASH, data.get("password", ""))
    if not row or not ok or row["disabled"]:
        record_failure(c, *keys)
        db.audit(c, "login.failed", target=username, ip=deps.client_ip(request))
        return deps.render(request, "login.html", status=400, error="login.failed", next=nxt, username=username)
    clear_failures(c, *keys)
    if row["totp_enabled"]:
        response = RedirectResponse(f"/login/totp?next={nxt}", status_code=303)
        deps.end_session(request, response)
        deps.create_session(request, response, row["id"], mfa_pending=True)
        return response
    response = RedirectResponse(nxt, status_code=303)
    deps.end_session(request, response)
    deps.create_session(request, response, row["id"])
    db.audit(c, "login", user=row, detail="password", ip=deps.client_ip(request))
    return response


@router.get("/login/totp")
async def totp_page(request: Request):
    s = deps.session(request)
    if s is None or not s["mfa_pending"]:
        return RedirectResponse("/login", status_code=303)
    return deps.render(request, "login_totp.html", next=deps.safe_next(request.query_params.get("next")))


@router.post("/login/totp")
async def totp(request: Request):
    s = deps.session(request)
    if s is None or not s["mfa_pending"]:
        return RedirectResponse("/login", status_code=303)
    c = deps.conn(request)
    data = await deps.form(request, csrf=False)
    nxt = deps.safe_next(data.get("next"))
    keys = (f"ip:{deps.client_ip(request)}", f"user:{s['username'].lower()}")
    if throttled(c, *keys):
        return deps.render(request, "login_totp.html", status=429, error="error.throttled", next=nxt)
    if not verify_totp(s["totp_secret"], data.get("code", "")):
        record_failure(c, *keys)
        db.audit(c, "login.failed", user=s, detail="totp", ip=deps.client_ip(request))
        return deps.render(request, "login_totp.html", status=400, error="login.totp_wrong", next=nxt)
    clear_failures(c, *keys)
    response = RedirectResponse(nxt, status_code=303)
    user_id = s["id"]
    deps.end_session(request, response)            # rotate the token after the second factor
    deps.create_session(request, response, user_id, method="password+totp")
    db.audit(c, "login", user=s, detail="password+totp", ip=deps.client_ip(request))
    return response


@router.post("/logout")
async def logout(request: Request):
    s = deps.session(request)
    await deps.form(request, csrf=s is not None)
    response = RedirectResponse("/login", status_code=303)
    if s is not None:
        db.audit(deps.conn(request), "logout", user=s, ip=deps.client_ip(request))
    deps.end_session(request, response)
    return response


@router.post("/login/passkey/options")
async def passkey_login_options(request: Request):
    return passkeys.authentication_options(request)


@router.post("/login/passkey/verify")
async def passkey_login_verify(request: Request):
    c = deps.conn(request)
    key = f"ip:{deps.client_ip(request)}"
    if throttled(c, key):
        raise HTTPException(status_code=429)
    payload = await request.json()
    try:
        row = passkeys.verify_authentication(request, payload.get("credential") or {})
    except HTTPException:
        record_failure(c, key)
        raise
    except Exception:
        record_failure(c, key)
        raise HTTPException(status_code=400, detail="Passkey verification failed")
    user = c.execute("SELECT * FROM users WHERE id = ?", (row["user_id"],)).fetchone()
    if user is None or user["disabled"]:
        raise HTTPException(status_code=403)
    clear_failures(c, key)
    response = JSONResponse({"redirect": deps.safe_next(payload.get("next"))})
    deps.end_session(request, response)
    deps.create_session(request, response, user["id"], method="passkey")
    db.audit(c, "login", user=user, detail=f"passkey:{row['name']}", ip=deps.client_ip(request))
    return response
