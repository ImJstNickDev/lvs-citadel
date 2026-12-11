"""Diagnostics (M7): screenshots sent by the tablets and the status history.

Screenshots arrive on the live channel (already authenticated with the device key), only
for a pending "screenshot" command of that license, and are kept as data/screens/<NNNN>/<id>.jpg.
The status history keeps one sample of battery and storage every SAMPLE_EVERY seconds per
license. How long both are kept is the retention policy (citadel.retention; default: forever)."""
import base64
import sqlite3
from pathlib import Path

from citadel import db
from citadel.protocol import license_id

MAX_SCREEN = 3 * 1024 * 1024        # bytes of JPEG
SAMPLE_EVERY = 300
# chart ranges: name -> hours (None: everything)
RANGES = {"48h": 48, "30d": 720, "1y": 8760, "all": None}


def screens_dir(data_dir: Path, number: int) -> Path:
    return data_dir / "screens" / license_id(number)


def store_screenshot(conn: sqlite3.Connection, data_dir: Path, number: int, cmd_id, data) -> bool:
    """Saves a screenshot for a pending screenshot command of this license. False if refused."""
    if not isinstance(cmd_id, int) or not isinstance(data, str) or len(data) > MAX_SCREEN * 4 // 3 + 8:
        return False
    row = conn.execute("SELECT id FROM commands WHERE id = ? AND license = ? AND type = 'screenshot' "
                       "AND state = 'pending' AND attachment IS NULL", (cmd_id, number)).fetchone()
    if row is None:
        return False
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        return False
    if not raw.startswith(b"\xff\xd8\xff") or len(raw) > MAX_SCREEN:     # JPEG only
        return False
    d = screens_dir(data_dir, number)
    d.mkdir(parents=True, exist_ok=True)
    name = f"{cmd_id}.jpg"
    tmp = d / (name + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(d / name)
    conn.execute("UPDATE commands SET attachment = ? WHERE id = ?", (name, cmd_id))
    from citadel import retention
    retention.enforce_space(conn, data_dir, number)
    return True


def screenshot_path(data_dir: Path, number: int, cmd_id: int) -> Path | None:
    p = screens_dir(data_dir, number) / f"{cmd_id}.jpg"
    return p if p.is_file() else None


def sample(conn: sqlite3.Connection, number: int, status: dict | None) -> None:
    """One sample of the status every SAMPLE_EVERY seconds at most."""
    if not status or not isinstance(status.get("battery"), int):
        return
    t = db.now()
    last = conn.execute("SELECT MAX(ts) FROM samples WHERE license = ?", (number,)).fetchone()[0]
    if last is not None and t - last < SAMPLE_EVERY:
        return
    free = status.get("storage_free") if isinstance(status.get("storage_free"), int) else None
    conn.execute("INSERT INTO samples (license, ts, battery, charging, storage_free) VALUES (?, ?, ?, ?, ?)",
                 (number, t, status["battery"], 1 if status.get("charging") else 0, free))


def history(conn: sqlite3.Connection, number: int, hours: int | None = 48, points: int = 300) -> list[dict]:
    """The samples of the last `hours` (None: all), averaged into at most about `points` buckets."""
    since = db.now() - hours * 3600 if hours else 0
    first = conn.execute("SELECT MIN(ts) FROM samples WHERE license = ? AND ts >= ?", (number, since)).fetchone()[0]
    if first is None:
        return []
    bucket = max(SAMPLE_EVERY, (db.now() - first) // points)
    rows = conn.execute("SELECT MIN(ts) AS ts, ROUND(AVG(battery)) AS battery, MAX(charging) AS charging, "
                        "MIN(storage_free) AS storage_free FROM samples WHERE license = ? AND ts >= ? "
                        "GROUP BY ts / ? ORDER BY ts", (number, since, bucket)).fetchall()
    return [{"ts": r["ts"], "battery": int(r["battery"]), "charging": r["charging"],
             "storage_free": r["storage_free"]} for r in rows]


def battery_chart(rows, hours: int | None = 48, width: int = 600, height: int = 120, rng: str = "48h") -> dict | None:
    """Points of the battery line (SVG, no inline style) and the charging spans."""
    if len(rows) < 2:
        return None
    end = db.now()
    # the chart starts at the first sample when the history is shorter than the range
    start = max(end - hours * 3600, rows[0]["ts"]) if hours else rows[0]["ts"]
    if end <= start:
        return None
    x = lambda ts: round((ts - start) / (end - start) * width, 1)
    y = lambda b: round(height - 4 - (b / 100) * (height - 8), 1)
    points = " ".join(f"{x(r['ts'])},{y(r['battery'])}" for r in rows)
    area = f"{x(rows[0]['ts'])},{height} {points} {x(rows[-1]['ts'])},{height}"
    spans, begin = [], None
    for prev, r in zip(rows, rows[1:]):
        if prev["charging"] and begin is None:
            begin = prev["ts"]
        if begin is not None and (not r["charging"] or r is rows[-1]):
            spans.append((x(begin), max(1.0, x(r["ts"]) - x(begin))))
            begin = None
    return {"points": points, "area": area, "spans": spans, "width": width, "height": height,
            "min": min(r["battery"] for r in rows), "max": max(r["battery"] for r in rows),
            "last": rows[-1]["battery"], "hours": hours, "range": rng, "ranges": list(RANGES),
            "grid": [y(v) for v in (25, 50, 75)]}
