"""Request helpers: database, sessions, roles, CSRF and template rendering."""
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

from citadel import __version__
from citadel.db import get_setting, now
from citadel.i18n import LANGS, pick_locale, translator, known
from citadel.security import new_token, token_hash

SESSION_COOKIE = "citadel_session"
SESSION_TTL = 12 * 3600          # sliding: renewed on use
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["ts"] = lambda t: datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M") if t else "—"
templates.env.filters["gb"] = lambda b: f"{b / 1e9:.1f} GB" if isinstance(b, (int, float)) else "—"


def _duration(seconds) -> str:
    if not isinstance(seconds, int) or seconds < 0:
        return "—"
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    return f"{d}d {h}h" if d else f"{h}h {rem // 60}m"


templates.env.filters["duration"] = _duration


class LoginRequired(Exception):
    pass


def conn(request: Request) -> sqlite3.Connection:
    return request.state.db


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def secure(request: Request) -> bool:
    return request.url.scheme == "https"


def public_origin(request: Request) -> str:
    url = get_setting(conn(request), "public_url") or str(request.base_url).rstrip("/")
    return url.rstrip("/")


# --- sessions -------------------------------------------------------------------------

def create_session(request: Request, response, user_id: int, mfa_pending: bool = False) -> None:
    token = new_token()
    t = now()
    conn(request).execute(
        "INSERT INTO sessions (token_hash, user_id, csrf, mfa_pending, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
        (token_hash(token), user_id, new_token(), int(mfa_pending), t, t + SESSION_TTL),
    )
    response.set_cookie(SESSION_COOKIE, token, httponly=True, samesite="lax", secure=secure(request),
                        max_age=SESSION_TTL, path="/")


def end_session(request: Request, response) -> None:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        conn(request).execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))
    response.delete_cookie(SESSION_COOKIE, path="/")


def session(request: Request):
    """The session row joined with its user, or None. Cached per request."""
    if hasattr(request.state, "session"):
        return request.state.session
    row = None
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        c = conn(request)
        t = now()
        row = c.execute(
            """SELECT s.token_hash, s.csrf, s.mfa_pending, s.expires_at, u.* FROM sessions s
               JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?""",
            (token_hash(token),),
        ).fetchone()
        if row and (row["expires_at"] < t or row["disabled"]):
            c.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
            row = None
        elif row and row["expires_at"] - t < SESSION_TTL - 300:   # renew at most every 5 min
            c.execute("UPDATE sessions SET expires_at = ? WHERE token_hash = ?", (t + SESSION_TTL, row["token_hash"]))
    request.state.session = row
    return row


def user(request: Request):
    s = session(request)
    if s is None or s["mfa_pending"]:
        raise LoginRequired()
    return s


def owner(request: Request):
    u = user(request)
    if u["role"] != "owner":
        raise HTTPException(status_code=403)
    return u


def login_redirect(request: Request) -> RedirectResponse:
    target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(target)}", status_code=303)


def safe_next(value: str | None) -> str:
    return value if value and value.startswith("/") and not value.startswith("//") else "/"


async def form(request: Request, *, csrf: bool = True) -> dict:
    data = dict(await request.form())
    if csrf:
        s = session(request)
        if s is None or data.get("csrf") != s["csrf"]:
            raise HTTPException(status_code=403, detail="CSRF")
    return data


def check_csrf_header(request: Request) -> None:
    s = session(request)
    if s is None or request.headers.get("x-csrf-token") != s["csrf"]:
        raise HTTPException(status_code=403, detail="CSRF")


# --- rendering ------------------------------------------------------------------------

def locale(request: Request) -> str:
    s = getattr(request.state, "session", None)
    pref = s["locale"] if s is not None else None
    return pick_locale(pref or request.cookies.get("citadel_lang"), request.headers.get("accept-language"))


def render(request: Request, template: str, status: int = 200, **ctx):
    lang = locale(request)
    s = session(request)
    c = conn(request)
    base = {
        "request": request,
        "t": translator(lang),
        "lang": lang,
        "langs": LANGS,
        "user": s if s is not None and not s["mfa_pending"] else None,
        "csrf": s["csrf"] if s is not None else "",
        "version": __version__,
        "instance_name": get_setting(c, "instance_name") or "LVS Citadel",
    }
    base.update(ctx)
    for key in ("notice", "error"):              # only catalog keys: no arbitrary text via ?notice=
        if base.get(key) and not known(base[key]):
            base[key] = None
    return templates.TemplateResponse(request, template, base, status_code=status)
