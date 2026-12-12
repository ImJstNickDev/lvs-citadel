"""Alerts to the Owner's phone through ntfy (https://ntfy.sh or a self-hosted server).

Off by default. The Owner turns them on under Admin → Alerts with the topic's URL and, if the
topic is protected, an access token or a user and password: that is enough. Every event is on
by default except "back online"; each can be turned off.

The worker calls `check()` every minute. A condition (a tablet offline, low disk, the public
URL unreachable…) is sent once when it starts and once when it clears, never repeated while
it lasts; events (a failed build, import or backup, failed activations) are sent once each.
Every message sent, or failed, is kept in `alerts_sent` (the last 200). What is noted in
`alert_state` is updated even while alerts are off, so turning them on sends nothing old.
"""
import base64
import json
import logging
import shutil
import sqlite3
import ssl
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from citadel import db, licenses
from citadel.config import Config
from citadel.i18n import translator
from citadel.protocol import license_id

log = logging.getLogger("citadel.alerts")

EVENTS = ("tablet_offline", "tablet_online", "battery_low", "revoked_checkin", "build_failed", "backup_failed",
          "disk_low", "url_unreachable", "activation_failed")
BATTERY_LOW = 15
DEFAULT_OFF = {"tablet_online"}
OFFLINE_MINUTES = (15, 30, 60, 180, 720, 1440)
DEFAULT_OFFLINE = 60
DISK_LOW = 5 * 2**30
ACTIVATION_BURST = 5           # failed activation attempts in 10 minutes
TIMEOUT = 15
KEEP = 200
PRIORITY = {"battery_low": 3, "revoked_checkin": 5, "tablet_offline": 4, "tablet_online": 2, "build_failed": 3, "backup_failed": 4, "disk_low": 4,
            "url_unreachable": 4, "activation_failed": 4, "test": 3}
TAGS = {"battery_low": "battery", "revoked_checkin": "rotating_light", "tablet_offline": "red_circle", "tablet_online": "green_circle", "build_failed": "x",
        "backup_failed": "floppy_disk", "disk_low": "warning", "url_unreachable": "globe_with_meridians",
        "activation_failed": "lock", "test": "bell"}


class AlertError(RuntimeError):
    pass


# --- settings -----------------------------------------------------------------------------

def settings(conn: sqlite3.Connection) -> dict:
    raw = db.get_setting(conn, "alerts", "") or ""
    try:
        s = json.loads(raw) if raw else {}
    except ValueError:
        s = {}
    events = s.get("events")
    return {"enabled": bool(s.get("enabled")), "url": str(s.get("url") or ""),
            "auth": s.get("auth") if s.get("auth") in ("none", "token", "basic") else "none",
            "token": str(s.get("token") or ""), "user": str(s.get("user") or ""), "password": str(s.get("password") or ""),
            "events": [e for e in events if e in EVENTS] if isinstance(events, list)
            else [e for e in EVENTS if e not in DEFAULT_OFF],
            "offline_minutes": s.get("offline_minutes") if s.get("offline_minutes") in OFFLINE_MINUTES else DEFAULT_OFFLINE}


def save(conn: sqlite3.Connection, s: dict) -> None:
    db.set_setting(conn, "alerts", json.dumps(s))


def topic_url(url: str) -> tuple[str, str] | None:
    """"https://ntfy.sh/lvs-alerts" → ("https://ntfy.sh", "lvs-alerts"); None if it is not one."""
    try:
        u = urlsplit(url.strip())
    except ValueError:
        return None
    parts = [p for p in u.path.split("/") if p]
    if u.scheme not in ("https", "http") or not u.hostname or not parts or u.query or u.fragment:
        return None
    topic = parts[-1]
    if not all(c.isalnum() or c in "-_" for c in topic) or len(topic) > 64:
        return None
    base = f"{u.scheme}://{u.netloc}" + ("/" + "/".join(parts[:-1]) if len(parts) > 1 else "")
    return base, topic


# --- sending ------------------------------------------------------------------------------

def send(conn: sqlite3.Connection, s: dict, event: str, title: str, message: str, click: str = "") -> None:
    """Publishes one message (JSON to the server, so any language works). Raises AlertError."""
    t = topic_url(s["url"])
    if t is None:
        raise AlertError("invalid topic URL")
    base, topic = t
    body = {"topic": topic, "title": title[:200], "message": message[:2000], "priority": PRIORITY.get(event, 3),
            "tags": [TAGS.get(event, "bell")]}
    if click.startswith("https://"):
        body["click"] = click
    headers = {"Content-Type": "application/json", "User-Agent": "LVS-Citadel"}
    if s["auth"] == "token" and s["token"]:
        headers["Authorization"] = f"Bearer {s['token']}"
    elif s["auth"] == "basic" and s["user"]:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{s['user']}:{s['password']}".encode()).decode()
    req = urllib.request.Request(base + "/", data=json.dumps(body).encode(), headers=headers, method="POST")
    error = None
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ssl.create_default_context()) as r:
            r.read(4096)
    except urllib.error.HTTPError as e:
        error = {401: "unauthorized: check the token or the user and password",
                 403: "forbidden: this account cannot publish to the topic",
                 429: "too many messages (ntfy rate limit)"}.get(e.code, f"HTTP {e.code}")
    except (OSError, ValueError) as e:
        error = f"not reachable: {getattr(e, 'reason', e)}"
    conn.execute("INSERT INTO alerts_sent (ts, event, title, ok, error) VALUES (?, ?, ?, ?, ?)",
                 (db.now(), event, title[:200], 0 if error else 1, error))
    conn.execute("DELETE FROM alerts_sent WHERE id <= (SELECT MAX(id) FROM alerts_sent) - ?", (KEEP,))
    if error:
        log.warning("alert %s not sent: %s", event, error)
        raise AlertError(error)


def recent(conn: sqlite3.Connection, limit: int = 10) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM alerts_sent ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


# --- what to say ---------------------------------------------------------------------------

def _owner_locale(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT locale FROM users WHERE role = 'owner' AND locale IS NOT NULL ORDER BY id LIMIT 1").fetchone()
    return row[0] if row else "en"


def _link(conn: sqlite3.Connection, cfg: Config, path: str) -> str:
    base = licenses.citadel_url(cfg, conn).rstrip("/")
    return base + path if base.startswith("https://") else ""


def _condition(conn: sqlite3.Connection, key: str, active: bool) -> str | None:
    """"start" when a condition begins, "end" when it clears, None otherwise."""
    row = conn.execute("SELECT since FROM alert_state WHERE key = ?", (key,)).fetchone()
    if active and row is None:
        conn.execute("INSERT INTO alert_state (key, since, sent_at) VALUES (?, ?, ?)", (key, db.now(), db.now()))
        return "start"
    if not active and row is not None:
        conn.execute("DELETE FROM alert_state WHERE key = ?", (key,))
        return "end"
    return None


def pending(cfg: Config, conn: sqlite3.Connection, s: dict) -> list[tuple[str, str, str, str]]:
    """The messages due now: [(event, title, message, link)]. Updates the conditions' state."""
    t = translator(_owner_locale(conn))
    name = db.get_setting(conn, "instance_name", "LVS Citadel") or "LVS Citadel"
    on = set(s["events"])
    out = []

    # tablets offline for longer than the chosen time (activated, not revoked)
    limit = s["offline_minutes"] * 60
    every = licenses.interval(conn)
    for r in conn.execute("SELECT * FROM licenses WHERE activated_at IS NOT NULL AND state = 'active'"):
        lid = license_id(r["number"])
        away = not licenses.is_online(r, every) and r["last_seen"] and db.now() - r["last_seen"] > limit
        change = _condition(conn, f"offline:{r['number']}", bool(away))
        label = f"{lid}{' · ' + r['label'] if r['label'] else ''}"
        if change == "start" and "tablet_offline" in on:
            out.append(("tablet_offline", t("alert.offline_title", tablet=label),
                        t("alert.offline_body", minutes=s["offline_minutes"], name=name), _link(conn, cfg, f"/licenses/{r['number']}")))
        elif change == "end" and "tablet_online" in on:
            out.append(("tablet_online", t("alert.online_title", tablet=label), t("alert.online_body", name=name),
                        _link(conn, cfg, f"/licenses/{r['number']}")))

    # low battery (online, not charging) and a revoked tablet still in touch
    for r in conn.execute("SELECT * FROM licenses WHERE activated_at IS NOT NULL").fetchall():
        lid = license_id(r["number"])
        label = f"{lid}{' · ' + r['label'] if r['label'] else ''}"
        link = _link(conn, cfg, f"/licenses/{r['number']}")
        st = licenses.status(r)
        online = licenses.is_online(r, every)
        battery = st.get("battery")
        low = r["state"] == "active" and online and isinstance(battery, int) and battery < BATTERY_LOW \
            and not st.get("charging")
        if _condition(conn, f"battery:{r['number']}", low) == "start" and "battery_low" in on:
            out.append(("battery_low", t("alert.battery_title", tablet=label), t("alert.battery_body", n=battery), link))
        seen = r["state"] == "revoked" and bool(r["last_seen"]) and db.now() - r["last_seen"] < 2 * every + 60
        if _condition(conn, f"revoked:{r['number']}", seen) == "start" and "revoked_checkin" in on:
            out.append(("revoked_checkin", t("alert.revoked_title", tablet=label), t("alert.revoked_body", ip=r["last_ip"] or "?"),
                        link))

    # failed builds and release imports of the last day, each sent once (noted even while off)
    day = db.now() - 86_400
    conn.execute("DELETE FROM alert_state WHERE (key LIKE 'build:%' OR key LIKE 'import:%') AND since < ?",
                 (day - 86_400,))
    for b in conn.execute("SELECT * FROM builds WHERE state = 'failed' AND finished_at > ? ORDER BY id", (day,)).fetchall():
        if _condition(conn, f"build:{b['id']}", True) == "start" and "build_failed" in on:
            what = license_id(b["license"]) if b["license"] else t("alert.base_of", release=b["release"])
            out.append(("build_failed", t("alert.build_title", what=what), (b["error"] or "")[:300],
                        _link(conn, cfg, f"/licenses/{b['license']}#image" if b["license"] else "/images#releases")))
    for i in conn.execute("SELECT * FROM imports WHERE state = 'failed' AND finished_at > ? ORDER BY id", (day,)).fetchall():
        if _condition(conn, f"import:{i['id']}", True) == "start" and "build_failed" in on:
            out.append(("build_failed", t("alert.import_title", name=i["filename"] or i["url"] or f"#{i['id']}"),
                        (i["error"] or "")[:300], _link(conn, cfg, "/images#releases")))

    # nightly backup failed (sent once per failure)
    raw = db.get_setting(conn, "backup_error", "") or ""
    try:
        err = json.loads(raw) if raw else None
    except ValueError:
        err = None
    change = _condition(conn, "backup", bool(err))
    if change == "start" and "backup_failed" in on:
        out.append(("backup_failed", t("alert.backup_title", name=name), str(err.get("error", ""))[:300] if err else "",
                    _link(conn, cfg, "/admin/backup")))

    # low disk
    try:
        free = shutil.disk_usage(cfg.data_dir).free
    except OSError:
        free = None
    change = _condition(conn, "disk", free is not None and free < DISK_LOW)
    if change == "start" and "disk_low" in on:
        out.append(("disk_low", t("alert.disk_title", name=name), t("alert.disk_body", gb=f"{(free or 0) / 2**30:.1f}"),
                    _link(conn, cfg, "/images#builds")))

    # public URL not reachable (the readiness probe, every 10 minutes)
    try:
        probe = json.loads(db.get_setting(conn, "url_probe", "") or "{}")
    except ValueError:
        probe = {}
    bad = bool(probe) and not probe.get("ok") and probe.get("reason") not in (None, "skipped", "local")
    change = _condition(conn, "url", bad)
    if change == "start" and "url_unreachable" in on:
        out.append(("url_unreachable", t("alert.url_title", name=name), t("alert.url_body", url=probe.get("url", "")),
                    _link(conn, cfg, "/#ready")))

    # bursts of wrong activation codes (someone guessing, or a mistyped sheet)
    burst = conn.execute("SELECT COUNT(*) FROM audit WHERE action = 'device.activation_failed' AND ts > ?",
                         (db.now() - 600,)).fetchone()[0]
    change = _condition(conn, "activations", burst >= ACTIVATION_BURST)
    if change == "start" and "activation_failed" in on:
        out.append(("activation_failed", t("alert.activation_title", name=name), t("alert.activation_body", n=burst),
                    _link(conn, cfg, "/logs")))
    return out


def check(cfg: Config, conn: sqlite3.Connection) -> int:
    """Sends what is due; returns how many were sent. Conditions are tracked even while the
    alerts are off, so turning them on does not send what started long ago."""
    s = settings(conn)
    due = pending(cfg, conn, s)
    if not s["enabled"] or not s["url"]:
        return 0
    sent = 0
    for event, title, message, link in due[:20]:          # never a flood
        try:
            send(conn, s, event, title, message, link)
            sent += 1
        except AlertError:
            pass
    return sent
