"""Is this instance ready to install and run tablets? The checks behind the Overview's
"Instance ready?" card: what /healthz cannot see (the public URL as the tablets reach it, an
OS release, LVS Sentinel, wallpapers, backups), plus its disk and worker checks.

Each check is {"key", "level": "ok" | "warn" | "fail", "state", "args": {…}, "url": where to
fix it}. The public URL is probed by the worker every PROBE_EVERY seconds (and on demand), so
the page never waits for the network.
"""
import json
import ssl
import time
import urllib.error
import urllib.request

from citadel import backup, db, licenses
from citadel.imaging import catalog, wallpaper

PROBE_EVERY = 600
PROBE_TIMEOUT = 6
BACKUP_STALE = 2 * 86_400       # the nightly backup runs every day: two days without one is a problem


def _is_health(raw: bytes) -> bool:
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return False
    return isinstance(body, dict) and "status" in body


def probe(url: str) -> dict:
    """GET <url>/healthz as a tablet would: valid TLS, a Citadel answering. Never raises."""
    out = {"at": int(time.time()), "url": url, "ok": False, "reason": ""}
    try:
        req = urllib.request.Request(url.rstrip("/") + "/healthz", headers={"User-Agent": "LVS-Citadel-probe"})
        with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT, context=ssl.create_default_context()) as r:
            out["ok"] = _is_health(r.read(4096))
        out["reason"] = "" if out["ok"] else "not_citadel"
    except urllib.error.HTTPError as e:
        # 503 from /healthz is still Citadel answering: the other checks say what is wrong
        out["ok"] = e.code == 503 and _is_health(e.read(4096))
        out["reason"] = "" if out["ok"] else "not_citadel"
    except urllib.error.URLError as e:
        out["reason"] = "tls" if isinstance(e.reason, ssl.SSLError) else "unreachable"
    except ssl.SSLError:
        out["reason"] = "tls"
    except (OSError, ValueError):
        out["reason"] = "unreachable"
    return out


def probe_now(conn, cfg) -> dict:
    """Probes the current public URL and keeps the answer for the Overview."""
    url = licenses.citadel_url(cfg, conn) or ""
    if url and not licenses.local_url(url) and url.startswith("https://"):
        result = probe(url)
    else:
        result = {"at": int(time.time()), "url": url, "ok": False, "reason": "skipped"}
    db.set_setting(conn, "url_probe", json.dumps(result))
    return result


def probe_fresh(cfg) -> dict:
    """probe_now with a connection of its own, for a thread (sqlite connections stay in theirs)."""
    conn = db.connect(cfg.db_path)
    try:
        return probe_now(conn, cfg)
    finally:
        conn.close()


def probe_due(conn, cfg) -> bool:
    last = _last_probe(conn)
    return last is None or last.get("url") != (licenses.citadel_url(cfg, conn) or "") \
        or time.time() - last.get("at", 0) > PROBE_EVERY


def _last_probe(conn) -> dict | None:
    try:
        return json.loads(db.get_setting(conn, "url_probe") or "null")
    except ValueError:
        return None


def _url_check(conn, cfg) -> dict:
    url = licenses.citadel_url(cfg, conn) or ""
    c = {"key": "url", "url": "/admin/instance", "args": {"url": url or "—"}}
    if not url:
        return {**c, "level": "fail", "state": "missing"}
    if licenses.local_url(url):
        return {**c, "level": "warn", "state": "local"}
    if not url.startswith("https://"):
        return {**c, "level": "fail", "state": "http"}
    last = _last_probe(conn)
    if not last or last.get("url") != url or last.get("reason") == "skipped":
        return {**c, "level": "warn", "state": "pending"}
    if last.get("ok"):
        return {**c, "level": "ok", "state": "ok"}
    return {**c, "level": "fail", "state": last.get("reason") or "unreachable"}


def _backup_check(conn) -> dict:
    c = {"key": "backup", "url": "/admin/backup", "args": {}}
    if not backup.key_info(conn):
        return {**c, "level": "fail", "state": "off"}
    try:
        err = json.loads(db.get_setting(conn, "backup_error") or "null")
        last = json.loads(db.get_setting(conn, "backup_last") or "null")
    except ValueError:
        err, last = None, None
    if err:
        return {**c, "level": "fail", "state": "failed", "args": {"error": err.get("error", "")}}
    if not last:
        return {**c, "level": "warn", "state": "none"}
    stale = time.time() - int(last.get("at", 0)) > BACKUP_STALE
    return {**c, "level": "warn" if stale else "ok", "state": "stale" if stale else "ok",
            "args": {"at": int(last.get("at", 0))}}


def checks(app, conn) -> list[dict]:
    from citadel.web import health  # the web package imports this module

    cfg = app.state.cfg
    out = [_url_check(conn, cfg)]

    rels = catalog.releases(cfg.os_dir)
    good = [r for r in rels if not r.problem]
    if not good:
        out.append({"key": "release", "level": "fail", "state": "none", "url": "/images#releases", "args": {}})
    else:
        newest = good[0]
        bad = [r.name for r in rels if r.problem]
        out.append({"key": "release", "level": "warn" if bad else "ok", "state": "problem" if bad else "ok",
                    "url": "/images#releases", "args": {"release": newest.name, "bad": ", ".join(bad)}})
        base = conn.execute("SELECT 1 FROM builds WHERE kind = 'base' AND release = ? AND state = 'done' LIMIT 1",
                            (newest.name,)).fetchone()
        out.append({"key": "base", "level": "ok" if base else "warn", "state": "ok" if base else "missing",
                    "url": "/images#releases", "args": {"release": newest.name}})

    sentinel = catalog.latest(catalog.apps(cfg.apps_dir)).get(catalog.SENTINEL)
    out.append({"key": "sentinel", "level": "ok" if sentinel else "fail", "state": "ok" if sentinel else "missing",
                "url": "/apps", "args": {"version": sentinel.version_name if sentinel else ""}})

    try:
        spec = wallpaper.load(cfg.branding_dir)
        out.append({"key": "branding", "level": "ok" if spec else "warn", "state": "ok" if spec else "missing",
                    "url": "/images#branding", "args": {}})
    except wallpaper.BrandingError as e:
        out.append({"key": "branding", "level": "fail", "state": "invalid", "url": "/images#branding",
                    "args": {"error": str(e)}})

    out.append(_backup_check(conn))

    service = health.checks(app)["checks"]
    disk = service.get("disk", "fail")
    out.append({"key": "disk", "level": {"ok": "ok", "low": "warn"}.get(disk, "fail"), "state": disk,
                "url": "/admin/instance", "args": {}})
    worker = service.get("worker", "fail")
    out.append({"key": "worker", "level": "ok" if worker == "ok" else "fail", "state": worker,
                "url": "/admin/instance", "args": {}})
    return out


def summary(items: list[dict]) -> dict:
    """Problems first; level "ok" when every check passed."""
    order = {"fail": 0, "warn": 1, "ok": 2}
    items = sorted(items, key=lambda i: order[i["level"]])
    levels = {i["level"] for i in items}
    return {"items": items, "level": "fail" if "fail" in levels else "warn" if "warn" in levels else "ok",
            "ok": sum(1 for i in items if i["level"] == "ok"), "total": len(items)}
