"""Is Citadel working? The checks behind /healthz and the Service card of the Instance page."""
import os
import shutil
import time

from fastapi.responses import JSONResponse

from citadel import db
from citadel.instance_keys import key_path

DISK_FAIL = 512 * 2**20       # below this, writes (check-ins, screenshots, builds) start failing
DISK_LOW = 5 * 2**30          # one per-license build needs a few GB


def checks(app) -> dict:
    """Each part: "ok", "low" (works, needs attention) or "fail"; plus details for the admin page."""
    cfg = app.state.cfg
    out, info = {}, {}
    # database: opens, answers, and the data folder can be written
    try:
        c = db.connect(cfg.db_path)
        try:
            c.execute("SELECT 1").fetchone()
        finally:
            c.close()
        probe = cfg.data_dir / ".healthz"
        probe.write_bytes(b"")
        probe.unlink()
        out["database"] = "ok"
    except Exception as e:      # noqa: BLE001 - any failure is the answer
        out["database"] = "fail"
        info["database_error"] = type(e).__name__
    # instance key: without it nothing can be signed for the tablets (made by the first-run setup)
    if key_path(cfg.keys_dir).is_file():
        out["key"] = "ok"
    else:
        try:
            c = db.connect(cfg.db_path)
            try:
                set_up = db.has_users(c)
            finally:
                c.close()
        except Exception:       # noqa: BLE001 - the database check already says what is wrong
            set_up = True
        out["key"] = "fail" if set_up else "ok"
        info["key_pending"] = not set_up
    # background jobs (builds, nightly backup)
    w = getattr(app.state, "worker", None)
    if w is None:
        out["worker"] = "fail"
        info["worker"] = {"alive": False}
    else:
        h = w.health()
        out["worker"] = "ok" if h["ok"] else "fail"
        info["worker"] = h
    # free space where the data lives
    try:
        du = shutil.disk_usage(cfg.data_dir)
        out["disk"] = "fail" if du.free < DISK_FAIL else "low" if du.free < DISK_LOW else "ok"
        info["disk"] = {"free": du.free, "total": du.total}
    except OSError:
        out["disk"] = "fail"
    info["db_size"] = cfg.db_path.stat().st_size if cfg.db_path.exists() else 0
    info["pid"], info["now"] = os.getpid(), int(time.time())
    return {"checks": out, "info": info}


def status_of(result: dict) -> str:
    vals = result["checks"].values()
    return "fail" if "fail" in vals else "low" if "low" in vals else "ok"


def response(app) -> JSONResponse:
    r = checks(app)
    status = status_of(r)
    return JSONResponse({"status": status, "checks": r["checks"]}, status_code=503 if status == "fail" else 200,
                        headers={"Cache-Control": "no-store"})
