"""Instance administration (Owner only): users, instance settings, backups."""
import asyncio
import json
import secrets
from datetime import datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from starlette.datastructures import UploadFile

from citadel import alerts, backup, db, readiness, retention
from citadel.i18n import translator
from citadel.instance_keys import fingerprint
from citadel.security import hash_password
from citadel.web import deps, health
from citadel.web.routes_setup import _valid_url

router = APIRouter(prefix="/admin")
ACTIONS = {"disable", "enable", "delete", "reset-password", "reset-2fa", "sign-out"}


def _users_page(request: Request, status: int = 200, **ctx):
    rows = deps.conn(request).execute(
        """SELECT u.*, (SELECT COUNT(*) FROM passkeys p WHERE p.user_id = u.id) AS passkey_count,
                  (SELECT COUNT(*) FROM sessions s WHERE s.user_id = u.id AND NOT s.mfa_pending AND s.expires_at >= ?)
                    AS session_count,
                  (SELECT MAX(last_seen) FROM sessions s WHERE s.user_id = u.id AND NOT s.mfa_pending) AS last_active
           FROM users u ORDER BY u.role DESC, u.username""", (db.now(),)).fetchall()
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
    if action in ("disable", "delete", "reset-password", "reset-2fa", "sign-out"):
        c.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
    db.audit(c, f"user.{action}", user=me, target=target["username"], ip=deps.client_ip(request))
    if temp:
        return _users_page(request, created={"username": target["username"], "password": temp})
    return RedirectResponse("/admin/users", status_code=303)


def _instance_page(request: Request, status: int = 200, **ctx):
    c = deps.conn(request)
    cfg = request.app.state.cfg
    return deps.render(request, "admin/instance.html", status=status,
                       retention=retention.load(c), retention_days=retention.DAYS, retention_mb=retention.SCREENS_MB,
                       usage=retention.usage(c, cfg.data_dir, cfg.db_path),
                       public_url=db.get_setting(c, "public_url") or "",
                       key_fingerprint=fingerprint(request.app.state.cfg.keys_dir),
                       service=health.checks(request.app), **ctx)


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
    await asyncio.to_thread(readiness.probe_fresh, request.app.state.cfg)       # the Overview says at once if it works
    return RedirectResponse("/admin/instance?notice=common.saved", status_code=303)


@router.post("/instance/retention")
async def retention_save(request: Request):
    me = deps.owner(request)
    data = await deps.form(request)
    p = retention.parse(data)
    if p is None:
        return _instance_page(request, 400, error="retention.invalid")
    c = deps.conn(request)
    retention.save(c, p)
    gone = retention.apply(c, request.app.state.cfg.data_dir)
    db.audit(c, "instance.retention", user=me, ip=deps.client_ip(request),
             detail=" ".join(f"{k}={v}" for k, v in vars(p).items()) + " · " + " ".join(f"-{k}={v}" for k, v in gone.items() if v))
    return RedirectResponse("/admin/instance?notice=common.saved#retention", status_code=303)


# ---------- backups ----------

def _backup_page(request: Request, status: int = 200, **ctx):
    c = deps.conn(request)
    cfg = request.app.state.cfg
    info = backup.key_info(c)
    keep = backup.keep(c)
    now = datetime.now()
    nxt = now.replace(hour=backup.NIGHTLY_HOUR, minute=0, second=0, microsecond=0)
    if db.get_setting(c, "backup_nightly_day") == now.strftime("%Y-%m-%d") or now >= nxt:
        nxt += timedelta(days=1)
    load = lambda k: json.loads(db.get_setting(c, k) or "null")
    return deps.render(request, "admin/backup.html", status=status, key=info, keep=keep, keep_choices=backup.KEEP_CHOICES,
                       backups=backup.listing(cfg), last=load("backup_last"), failure=load("backup_error") or None,
                       restored=load("restored"), next_at=int(nxt.timestamp()) if keep and info else None,
                       next_day="today" if nxt.date() == now.date() else "tomorrow",
                       just_now=bool(load("backup_last")) and db.now() - load("backup_last")["at"] < 90,
                       min_passphrase=backup.MIN_PASSPHRASE, data_dir=str(cfg.data_dir), **ctx)


@router.get("/backup")
async def backup_page(request: Request):
    deps.owner(request)
    q = request.query_params
    return _backup_page(request, notice=q.get("notice"), error=q.get("error"))


@router.post("/backup/passphrase")
async def backup_passphrase(request: Request):
    me = deps.owner(request)
    data = await deps.form(request)
    p1, p2 = data.get("passphrase") or "", data.get("passphrase2") or ""
    if p1 != p2:
        return RedirectResponse("/admin/backup?error=backup.passphrase_mismatch", status_code=303)
    c = deps.conn(request)
    changed = backup.key_info(c) is not None
    try:
        backup.set_passphrase(c, p1, me["username"])
    except backup.BackupError as e:
        return RedirectResponse(f"/admin/backup?error={e}", status_code=303)
    db.audit(c, "backup.passphrase", user=me, detail="changed" if changed else "set", ip=deps.client_ip(request))
    return RedirectResponse("/admin/backup?notice=backup.passphrase_saved", status_code=303)


@router.post("/backup/keep")
async def backup_keep(request: Request):
    me = deps.owner(request)
    data = await deps.form(request)
    c = deps.conn(request)
    try:
        backup.set_keep(c, int(data.get("keep") or "-1"))
    except (ValueError, backup.BackupError):
        return RedirectResponse("/admin/backup?error=backup.keep_invalid", status_code=303)
    gone = backup.prune(request.app.state.cfg, c) if backup.keep(c) else 0
    db.audit(c, "backup.settings", user=me, detail=f"keep {backup.keep(c)}" + (f", {gone} removed" if gone else ""),
             ip=deps.client_ip(request))
    return RedirectResponse("/admin/backup?notice=common.saved#nightly", status_code=303)


@router.post("/backup/create")
async def backup_create(request: Request):
    me = deps.owner(request)
    await deps.form(request)
    c = deps.conn(request)
    try:
        path = backup.create(request.app.state.cfg, c, "manual")
    except backup.BackupError as e:
        return RedirectResponse(f"/admin/backup?error={e}", status_code=303)
    db.audit(c, "backup.created", user=me, target=path.name, detail="manual", ip=deps.client_ip(request))
    return RedirectResponse("/admin/backup?notice=backup.created#list", status_code=303)


@router.get("/backup/file/{name}")
async def backup_download(request: Request, name: str):
    me = deps.owner(request)
    path = backup.path_of(request.app.state.cfg, name)
    if path is None:
        raise HTTPException(status_code=404)
    db.audit(deps.conn(request), "backup.downloaded", user=me, target=name, ip=deps.client_ip(request))
    return FileResponse(path, filename=name, media_type="application/octet-stream")


@router.post("/backup/file/{name}/delete")
async def backup_delete(request: Request, name: str):
    me = deps.owner(request)
    await deps.form(request)
    path = backup.path_of(request.app.state.cfg, name)
    if path is None:
        raise HTTPException(status_code=404)
    path.unlink()
    db.audit(deps.conn(request), "backup.deleted", user=me, target=name, ip=deps.client_ip(request))
    return RedirectResponse("/admin/backup?notice=backup.deleted#list", status_code=303)


@router.post("/backup/verify")
async def backup_verify(request: Request):
    """A test restore of an uploaded backup, without touching the instance."""
    me = deps.owner(request)
    data = await deps.form_multi(request)
    cfg = request.app.state.cfg
    upload = data.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return RedirectResponse("/admin/backup?error=backup.no_file#restore", status_code=303)
    tmp = await save_upload(cfg, upload)
    try:
        m = backup.verify(tmp, str(data.get("passphrase") or ""))
    except backup.BackupError as e:
        return _backup_page(request, 400, error=str(e), verified=None)
    finally:
        tmp.unlink(missing_ok=True)
    db.audit(deps.conn(request), "backup.verified", user=me, target=upload.filename, ip=deps.client_ip(request))
    return _backup_page(request, verified=m | {"file": upload.filename})


async def save_upload(cfg, upload: UploadFile):
    d = backup.backups_dir(cfg) / ".uploads"
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f"{secrets.token_hex(8)}.lvsbak"
    with open(tmp, "wb") as f:
        while chunk := await upload.read(1024 * 1024):
            f.write(chunk)
    return tmp


# --- alerts (ntfy) ------------------------------------------------------------------------

@router.get("/alerts")
async def alerts_page(request: Request):
    deps.owner(request)
    c = deps.conn(request)
    q = request.query_params
    return deps.render(request, "admin/alerts.html", s=alerts.settings(c), events=alerts.EVENTS,
                       offline_choices=alerts.OFFLINE_MINUTES, sent=alerts.recent(c),
                       notice=q.get("notice"), error=q.get("error"), test_error=q.get("test_error"))


def _alerts_form(data, old: dict) -> dict:
    """The settings from the form; secrets left empty keep the saved ones. Raises ValueError(i18n key)."""
    enabled = data.get("enabled") == "1"
    url = (data.get("url") or "").strip()
    if (url or enabled) and alerts.topic_url(url) is None:
        raise ValueError("alerts.url_invalid")
    auth = data.get("auth") if data.get("auth") in ("none", "token", "basic") else "none"
    token = (data.get("token") or "").strip() or (old["token"] if auth == "token" else "")
    user = (data.get("user") or "").strip()
    password = data.get("password") or (old["password"] if auth == "basic" and user == old["user"] else "")
    if auth == "token" and not token or auth == "basic" and not (user and password):
        raise ValueError("alerts.auth_missing")
    try:
        minutes = int(data.get("offline_minutes") or alerts.DEFAULT_OFFLINE)
    except ValueError:
        minutes = alerts.DEFAULT_OFFLINE
    return {"enabled": enabled, "url": url, "auth": auth, "token": token if auth == "token" else "",
            "user": user if auth == "basic" else "", "password": password if auth == "basic" else "",
            "events": [e for e in alerts.EVENTS if data.get(f"ev_{e}") == "1"],
            "offline_minutes": minutes if minutes in alerts.OFFLINE_MINUTES else alerts.DEFAULT_OFFLINE}


@router.post("/alerts")
async def alerts_save(request: Request):
    me = deps.owner(request)
    data = await deps.form(request)
    c = deps.conn(request)
    try:
        s = _alerts_form(data, alerts.settings(c))
    except ValueError as e:
        return RedirectResponse(f"/admin/alerts?error={e}", status_code=303)
    alerts.save(c, s)
    db.audit(c, "alerts.settings", user=me, ip=deps.client_ip(request),
             detail=f"{'on' if s['enabled'] else 'off'}, {len(s['events'])} events, auth {s['auth']}")
    return RedirectResponse("/admin/alerts?notice=common.saved", status_code=303)


@router.post("/alerts/test")
async def alerts_test(request: Request):
    """A test message with the saved settings, sent now (whether alerts are on or not)."""
    me = deps.owner(request)
    await deps.form(request)
    c = deps.conn(request)
    s = alerts.settings(c)
    if not s["url"]:
        return RedirectResponse("/admin/alerts?error=alerts.url_invalid", status_code=303)
    t = translator(deps.locale(request))
    title, body = t("alert.test_title"), t("alert.test_body", name=db.get_setting(c, "instance_name", "LVS Citadel"))

    def go() -> None:                      # in a thread, with its own connection
        conn = db.connect(request.app.state.cfg.db_path)
        try:
            alerts.send(conn, s, "test", title, body)
        finally:
            conn.close()
    try:
        await asyncio.to_thread(go)
    except alerts.AlertError as e:
        db.audit(c, "alerts.test", user=me, detail=f"failed: {e}", ip=deps.client_ip(request))
        return RedirectResponse(f"/admin/alerts?test_error={quote(str(e))}#test", status_code=303)
    db.audit(c, "alerts.test", user=me, detail="sent", ip=deps.client_ip(request))
    return RedirectResponse("/admin/alerts?notice=alerts.test_sent#test", status_code=303)
