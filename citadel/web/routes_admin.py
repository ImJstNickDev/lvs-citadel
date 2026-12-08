"""Instance administration (Owner only): users and instance settings."""
import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from citadel import db
from citadel.instance_keys import fingerprint
from citadel.security import hash_password
from citadel.web import deps
from citadel.web.routes_setup import _valid_url

router = APIRouter(prefix="/admin")
ACTIONS = {"disable", "enable", "delete", "reset-password", "reset-2fa"}


def _users_page(request: Request, status: int = 200, **ctx):
    rows = deps.conn(request).execute(
        """SELECT u.*, (SELECT COUNT(*) FROM passkeys p WHERE p.user_id = u.id) AS passkey_count
           FROM users u ORDER BY u.role DESC, u.username""").fetchall()
    return deps.render(request, "admin/users.html", status=status, users=rows, **ctx)


@router.get("/users")
async def users(request: Request):
    deps.owner(request)
    return _users_page(request)


@router.post("/users")
async def create_user(request: Request):
    me = deps.owner(request)
    data = await deps.form(request)
    username = (data.get("username") or "").strip()
    if not username or len(username) > 64:
        return _users_page(request, 400, error="user.username_invalid")
    c = deps.conn(request)
    if c.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        return _users_page(request, 400, error="user.username_taken")
    temp = secrets.token_urlsafe(12)
    c.execute("INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, 'admin', ?)",
              (username, hash_password(temp), db.now()))
    db.audit(c, "user.created", user=me, target=username, detail="admin", ip=deps.client_ip(request))
    return _users_page(request, created={"username": username, "password": temp})


@router.post("/users/{user_id}/{action}")
async def user_action(request: Request, user_id: int, action: str):
    me = deps.owner(request)
    await deps.form(request)
    if action not in ACTIONS:
        raise HTTPException(status_code=404)
    c = deps.conn(request)
    target = c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if target is None or target["role"] == "owner":
        raise HTTPException(status_code=403)
    temp = None
    if action == "disable":
        c.execute("UPDATE users SET disabled = 1 WHERE id = ?", (user_id,))
    elif action == "enable":
        c.execute("UPDATE users SET disabled = 0 WHERE id = ?", (user_id,))
    elif action == "delete":
        c.execute("DELETE FROM users WHERE id = ?", (user_id,))
    elif action == "reset-password":
        temp = secrets.token_urlsafe(12)
        c.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(temp), user_id))
    elif action == "reset-2fa":
        c.execute("UPDATE users SET totp_enabled = 0, totp_secret = NULL WHERE id = ?", (user_id,))
        c.execute("DELETE FROM passkeys WHERE user_id = ?", (user_id,))
    if action in ("disable", "delete", "reset-password", "reset-2fa"):
        c.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    db.audit(c, f"user.{action}", user=me, target=target["username"], ip=deps.client_ip(request))
    if temp:
        return _users_page(request, created={"username": target["username"], "password": temp})
    return RedirectResponse("/admin/users", status_code=303)


def _instance_page(request: Request, status: int = 200, **ctx):
    c = deps.conn(request)
    return deps.render(request, "admin/instance.html", status=status,
                       public_url=db.get_setting(c, "public_url") or "",
                       key_fingerprint=fingerprint(request.app.state.cfg.keys_dir), **ctx)


@router.get("/instance")
async def instance(request: Request):
    deps.owner(request)
    return _instance_page(request, notice=request.query_params.get("notice"))


@router.post("/instance")
async def instance_save(request: Request):
    me = deps.owner(request)
    data = await deps.form(request)
    name = (data.get("instance_name") or "").strip()
    url = (data.get("public_url") or "").strip().rstrip("/")
    if not name:
        return _instance_page(request, 400, error="setup.name_required")
    if not _valid_url(url):
        return _instance_page(request, 400, error="setup.url_invalid")
    c = deps.conn(request)
    db.set_setting(c, "instance_name", name)
    db.set_setting(c, "public_url", url)
    db.audit(c, "instance.settings", user=me, detail=f"{name} {url}", ip=deps.client_ip(request))
    return RedirectResponse("/admin/instance?notice=common.saved", status_code=303)
