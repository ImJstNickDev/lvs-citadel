"""Dashboard, audit log, health check."""
from fastapi import APIRouter, Request
from urllib.parse import urlsplit

from fastapi.responses import PlainTextResponse, RedirectResponse

from citadel import db, licenses
from citadel.i18n import LANGS
from citadel.instance_keys import fingerprint
from citadel.web import deps

router = APIRouter()
AUDIT_PAGE = 100


@router.get("/")
async def dashboard(request: Request):
    deps.user(request)
    c = deps.conn(request)
    every = licenses.interval(c)
    rows = c.execute("SELECT * FROM licenses").fetchall()
    activated = [r for r in rows if r["activated_at"]]
    return deps.render(request, "dashboard.html",
                       devices_total=len(activated),
                       devices_online=sum(1 for r in activated if licenses.is_online(r, every)),
                       licenses_total=len(rows),
                       licenses_pending=sum(1 for r in rows if not r["activated_at"]),
                       users_count=c.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                       public_url=db.get_setting(c, "public_url"),
                       key_fingerprint=fingerprint(request.app.state.cfg.keys_dir),
                       recent=c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 8").fetchall())


@router.get("/audit")
async def audit(request: Request):
    deps.user(request)
    before = request.query_params.get("before")
    c = deps.conn(request)
    if before and before.isdigit():
        rows = c.execute("SELECT * FROM audit WHERE id < ? ORDER BY id DESC LIMIT ?", (int(before), AUDIT_PAGE)).fetchall()
    else:
        rows = c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (AUDIT_PAGE,)).fetchall()
    older = rows[-1]["id"] if len(rows) == AUDIT_PAGE else None
    return deps.render(request, "audit.html", rows=rows, older=older)


@router.get("/lang/{code}")
async def set_language(request: Request, code: str):
    target = "/"
    referer = request.headers.get("referer")
    if referer:
        u = urlsplit(referer)
        if u.netloc == request.url.netloc:
            target = deps.safe_next(u.path)
    response = RedirectResponse(target, status_code=303)
    if code in LANGS:
        response.set_cookie("citadel_lang", code, max_age=365 * 86400, samesite="lax", secure=deps.secure(request))
    return response


@router.get("/healthz")
async def healthz(request: Request):
    deps.conn(request).execute("SELECT 1")
    return PlainTextResponse("ok")
