"""FastAPI application factory."""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from citadel import config as config_mod, db
from citadel.instance_keys import ensure_key
from citadel.security import new_setup_code, token_hash
from citadel.web import deps

log = logging.getLogger("citadel")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
OPEN_PATHS = ("/setup", "/static/", "/healthz", "/lang/", "/api/")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def issue_setup_code(conn) -> str:
    """New one-time setup code (replaces any previous one). Only while no user exists."""
    code = new_setup_code()
    conn.execute("INSERT OR REPLACE INTO setup (id, code_hash, created_at) VALUES (1, ?, ?)",
                 (token_hash(code), db.now()))
    return code


def announce_setup_code(cfg: config_mod.Config) -> None:
    conn = db.connect(cfg.db_path)
    try:
        if db.has_users(conn):
            return
        code = issue_setup_code(conn)
    finally:
        conn.close()
    bar = "=" * 64
    log.warning("\n%s\n LVS Citadel is not set up yet.\n Open the web interface and enter this one-time setup code:\n\n     %s\n\n A new code is generated at every start until the Owner exists.\n%s",
                bar, code, bar)


def ensure_instance_key(cfg: config_mod.Config) -> None:
    """Instances set up before the key type changed (0.1.0, Ed25519) get their P-256 key now."""
    conn = db.connect(cfg.db_path)
    try:
        if db.has_users(conn):
            ensure_key(cfg.keys_dir)
    finally:
        conn.close()


def origin_ok(request: Request) -> bool:
    expected = (request.url.scheme, request.url.netloc)
    for header in ("origin", "referer"):
        value = request.headers.get(header)
        if value:
            u = urlsplit(value)
            return (u.scheme, u.netloc) == expected
    return False


async def _retention_loop(cfg: config_mod.Config) -> None:
    """The retention policy, at start and then every hour (citadel.retention)."""
    from citadel import retention

    def once():
        c = db.connect(cfg.db_path)
        try:
            gone = retention.apply(c, cfg.data_dir)
            if any(gone.values()):
                log.info("retention: %s", gone)
        finally:
            c.close()

    while True:
        try:
            await asyncio.to_thread(once)
        except Exception:       # never stop the loop for one bad pass
            log.exception("retention pass failed")
        await asyncio.sleep(3600)


def create_app(cfg: config_mod.Config | None = None) -> FastAPI:
    cfg = cfg or config_mod.load()
    db.migrate(cfg.db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        announce_setup_code(cfg)
        ensure_instance_key(cfg)
        task = asyncio.create_task(_retention_loop(cfg))
        from citadel.worker import Worker
        app.state.worker = Worker(cfg).start()      # builds and nightly backups, in this process
        yield
        task.cancel()
        await asyncio.to_thread(app.state.worker.shutdown)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.cfg = cfg
    app.state.worker = None
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    @app.middleware("http")
    async def per_request(request: Request, call_next):
        # The device API carries no cookies and authenticates every request with a signature.
        if request.method not in SAFE_METHODS and not request.url.path.startswith("/api/") and not origin_ok(request):
            return PlainTextResponse("Cross-origin request refused", status_code=403)
        request.state.db = db.connect(cfg.db_path)
        try:
            path = request.url.path
            if not path.startswith(OPEN_PATHS) and not db.has_users(request.state.db):
                return RedirectResponse("/setup", status_code=303)
            response = await call_next(request)
        finally:
            request.state.db.close()
        response.headers.setdefault("Content-Security-Policy", CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "public, max-age=3600")
        else:
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(deps.LoginRequired)
    async def _login_required(request: Request, exc):
        return deps.login_redirect(request)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException):
        if exc.status_code in (403, 404) and hasattr(request.state, "db"):
            return deps.render(request, "error.html", status=exc.status_code, code=exc.status_code)
        return PlainTextResponse(str(exc.detail), status_code=exc.status_code)

    from citadel.web import (routes_account, routes_admin, routes_api, routes_auth, routes_connect, routes_fleet, routes_images,
                             routes_licenses, routes_main, routes_search, routes_setup)
    for module in (routes_setup, routes_auth, routes_account, routes_connect, routes_admin, routes_licenses, routes_fleet,
                   routes_search, routes_images, routes_api, routes_main):
        app.include_router(module.router)
    return app
