"""Dashboard, audit log, health check."""
import asyncio

from fastapi import APIRouter, Request
from urllib.parse import urlsplit

from fastapi.responses import RedirectResponse

from citadel import db, licenses, live, logs, readiness
from citadel.protocol import license_id
from citadel.i18n import LANGS
from citadel.instance_keys import fingerprint
from citadel.web import deps, health

router = APIRouter()


@router.get("/")
async def dashboard(request: Request):
    deps.user(request)
    c = deps.conn(request)
    every = licenses.interval(c)
    rows = c.execute("SELECT * FROM licenses ORDER BY number").fetchall()
    activated = [r for r in rows if r["activated_at"]]
    tablets = [{"row": r, "id": license_id(r["number"]), "online": licenses.is_online(r, every),
                "status": licenses.status(r)} for r in activated]
    # what needs a look first: revoked, offline, low battery; then the most recently seen
    tablets = sorted(tablets, key=lambda i: (0 if i["row"]["state"] == "revoked" else 1 if not i["online"] else 2,
                                             -(i["row"]["last_seen"] or 0)))
    # sign-ins would flood it: they stay in the log (category "access")
    entries = [e for e in logs.grouped(logs.entries(c, logs.Filters(), limit=40)[0]) if e["category"] != "access"][:10]
    builds = c.execute("SELECT state, COUNT(*) FROM builds GROUP BY state").fetchall()
    return deps.render(request, "dashboard.html", first_steps=first_steps(c, deps.user(request), rows),
                       ready=_ready(request, c),
                       devices_total=len(activated),
                       devices_online=sum(1 for i in tablets if i["online"]),
                       tablets=tablets[:8],
                       licenses_total=len(rows),
                       licenses_pending=sum(1 for r in rows if not r["activated_at"]),
                       licenses_revoked=sum(1 for r in rows if r["state"] == "revoked"),
                       commands_pending=c.execute("SELECT COUNT(*) FROM commands WHERE state = 'pending'").fetchone()[0],
                       builds={r[0]: r[1] for r in builds},
                       users_count=c.execute("SELECT COUNT(*) FROM users").fetchone()[0],
                       public_url=db.get_setting(c, "public_url"),
                       key_fingerprint=fingerprint(request.app.state.cfg.keys_dir),
                       live_count=live.count(), entries=entries)


def first_steps(c, u, rows) -> dict | None:
    """The first-steps checklist on the dashboard: what a new instance still needs, each step
    with where to do it. None once everything is done, or after the user hid it."""
    if db.get_setting(c, f"first_steps_hidden:{u['id']}"):
        return None
    done_build = lambda kind: c.execute("SELECT 1 FROM builds WHERE kind = ? AND state = 'done' LIMIT 1", (kind,)).fetchone()
    first = rows[0]["number"] if rows else None
    lic = f"/licenses/{first}" if first else "/licenses?new=1"
    second = bool(u["totp_enabled"]) or bool(c.execute("SELECT 1 FROM passkeys WHERE user_id = ?", (u["id"],)).fetchone())
    steps = [("base", "/images", bool(done_build("base"))),
             ("license", "/licenses?new=1", bool(rows)),
             ("image", lic + "#license" if first else lic, bool(done_build("license"))),
             ("activate", lic + "#activation" if first else lic, any(r["activated_at"] for r in rows)),
             ("secure", "/account#passkeys", second)]
    if u["role"] == "owner":
        steps.append(("backup", "/admin/backup", bool(db.get_setting(c, "backup_key"))))
    items = [{"key": k, "url": url, "done": ok} for k, url, ok in steps]
    n = sum(1 for i in items if i["done"])
    if n == len(items):
        return None
    nxt = next(i for i in items if not i["done"])
    nxt["next"] = True
    return {"items": items, "done": n, "total": len(items)}


def _ready(request: Request, c) -> dict:
    out = readiness.summary(readiness.checks(request.app, c))
    for i in out["items"]:
        if i["args"].get("at"):
            i["args"]["when"] = deps.templates.env.filters["ts"](i["args"]["at"])
    return out


@router.post("/readiness/check")
async def readiness_check(request: Request):
    """Probes the public URL now (the worker does it every 10 minutes) and goes back to the Overview."""
    deps.user(request)
    await deps.form(request)
    await asyncio.to_thread(readiness.probe_fresh, request.app.state.cfg)
    return RedirectResponse("/#ready", status_code=303)


@router.post("/first-steps/hide")
async def first_steps_hide(request: Request):
    u = deps.user(request)
    await deps.form(request)
    db.set_setting(deps.conn(request), f"first_steps_hidden:{u['id']}", "1")
    return RedirectResponse("/", status_code=303)


@router.get("/logs")
@router.get("/audit")
async def log_page(request: Request):
    """The aggregated log: activity and commands, with filters."""
    deps.user(request)
    c = deps.conn(request)
    f = logs.Filters.parse(request.query_params)
    entries, older = logs.entries(c, f)
    entries = logs.grouped(entries)
    return deps.render(request, "logs.html", entries=entries, older=older, f=f,
                       categories=logs.CATEGORIES, users=logs.users(c))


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
    """For Docker's healthcheck and outside monitors: 200 when Citadel works, 503 when it does
    not. Says which part is wrong, nothing more (no versions, paths or numbers: it is public)."""
    return health.response(request.app)
