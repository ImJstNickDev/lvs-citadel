"""First-run wizard: one-time code from the log -> Owner account + instance settings."""
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from citadel import backup, db
from citadel.i18n import LANGS
from citadel.instance_keys import ensure_key
from citadel.security import (MIN_PASSWORD, clear_failures, hash_password, new_token, normalize_setup_code,
                              record_failure, same, throttled, token_hash)
from citadel.web import deps

router = APIRouter()
SETUP_COOKIE = "citadel_setup"
SETUP_TTL = 30 * 60


def _done(request: Request) -> bool:
    return db.has_users(deps.conn(request))


def _setup_token_ok(request: Request) -> bool:
    c = deps.conn(request)
    token = request.cookies.get(SETUP_COOKIE)
    stored = db.get_setting(c, "setup_token")
    if not token or not stored:
        return False
    h, _, expires = stored.partition(":")
    return same(token_hash(token), h) and int(expires) > db.now()


@router.get("/setup")
async def setup_page(request: Request):
    if _done(request):
        return RedirectResponse("/", status_code=303)
    if _setup_token_ok(request):
        return deps.render(request, "setup/instance.html", values={"public_url": deps.public_origin(request)})
    return deps.render(request, "setup/code.html")


@router.post("/setup/code")
async def setup_code(request: Request):
    if _done(request):
        return RedirectResponse("/", status_code=303)
    c = deps.conn(request)
    data = await deps.form(request, csrf=False)
    key = f"setup-ip:{deps.client_ip(request)}"
    row = c.execute("SELECT code_hash FROM setup WHERE id = 1").fetchone()
    if throttled(c, key, "setup"):
        return deps.render(request, "setup/code.html", status=429, error="error.throttled")
    if not row or not same(token_hash(normalize_setup_code(data.get("code", ""))), row["code_hash"]):
        record_failure(c, key, "setup")
        return deps.render(request, "setup/code.html", status=400, error="setup.code_wrong")
    clear_failures(c, key)
    token = new_token()
    db.set_setting(c, "setup_token", f"{token_hash(token)}:{db.now() + SETUP_TTL}")
    response = RedirectResponse("/setup", status_code=303)
    response.set_cookie(SETUP_COOKIE, token, httponly=True, samesite="strict", secure=deps.secure(request),
                        max_age=SETUP_TTL, path="/setup")
    return response


def _valid_url(url: str) -> bool:
    u = urlsplit(url)
    return u.scheme in ("http", "https") and bool(u.netloc) and not u.path.strip("/") and not u.query


@router.post("/setup/restore")
async def setup_restore(request: Request):
    """A new instance takes over an old one from its backup (no users yet, so nothing is lost;
    the files that were there are kept in pre-restore-<time>/)."""
    if _done(request):
        return RedirectResponse("/", status_code=303)
    if not _setup_token_ok(request):
        return RedirectResponse("/setup", status_code=303)
    from starlette.datastructures import UploadFile
    from citadel.web.routes_admin import save_upload
    data = await request.form()
    upload = data.get("file")
    cfg = request.app.state.cfg
    if not isinstance(upload, UploadFile) or not upload.filename:
        return deps.render(request, "setup/instance.html", status=400, error="backup.no_file", values={}, pane="restore")
    tmp = await save_upload(cfg, upload)
    try:
        m = backup.restore(cfg, tmp, str(data.get("passphrase") or ""))
    except backup.BackupError as e:
        return deps.render(request, "setup/instance.html", status=400, error=str(e), values={}, pane="restore")
    finally:
        tmp.unlink(missing_ok=True)
    # the request's own connection still points at the replaced database: write through a new one
    c = db.connect(cfg.db_path)
    try:
        db.audit(c, "backup.restored", target=upload.filename, detail=f"setup; made {m.get('created')}",
                 ip=deps.client_ip(request))
    finally:
        c.close()
    response = RedirectResponse("/login?notice=backup.restored_login", status_code=303)
    response.delete_cookie(SETUP_COOKIE, path="/setup")
    return response


@router.post("/setup/finish")
async def setup_finish(request: Request):
    if _done(request):
        return RedirectResponse("/", status_code=303)
    if not _setup_token_ok(request):
        return RedirectResponse("/setup", status_code=303)
    c = deps.conn(request)
    data = await deps.form(request, csrf=False)
    values = {k: (data.get(k) or "").strip() for k in ("instance_name", "public_url", "username", "locale")}
    values["public_url"] = values["public_url"].rstrip("/")
    password, password2 = data.get("password", ""), data.get("password2", "")
    error = None
    if not values["instance_name"]:
        error = "setup.name_required"
    elif not _valid_url(values["public_url"]):
        error = "setup.url_invalid"
    elif not values["username"] or len(values["username"]) > 64:
        error = "user.username_invalid"
    elif len(password) < MIN_PASSWORD:
        error = "user.password_short"
    elif password != password2:
        error = "user.password_mismatch"
    if error:
        return deps.render(request, "setup/instance.html", status=400, error=error, values=values)

    locale = values["locale"] if values["locale"] in LANGS else None
    c.execute("BEGIN IMMEDIATE")
    try:
        if db.has_users(c):
            c.execute("ROLLBACK")
            return RedirectResponse("/", status_code=303)
        cur = c.execute(
            "INSERT INTO users (username, password_hash, role, locale, created_at) VALUES (?, ?, 'owner', ?, ?)",
            (values["username"], hash_password(password), locale, db.now()),
        )
        db.set_setting(c, "instance_name", values["instance_name"])
        db.set_setting(c, "public_url", values["public_url"])
        c.execute("DELETE FROM setup")
        c.execute("DELETE FROM settings WHERE key = 'setup_token'")
        owner = {"id": cur.lastrowid, "username": values["username"]}
        db.audit(c, "instance.setup", user=owner, detail=values["public_url"], ip=deps.client_ip(request))
        c.execute("COMMIT")
    except Exception:
        c.execute("ROLLBACK")
        raise
    ensure_key(request.app.state.cfg.keys_dir)
    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SETUP_COOKIE, path="/setup")
    deps.create_session(request, response, owner["id"], method="setup")
    return response
