"""Retention policy (M7): how long Citadel keeps screenshots, status history, finished
commands and the audit log. Chosen by the Owner in Administration → Instance; the default
deletes nothing. Screenshots marked "keep" are never deleted by the policy.

Applied by the web process at start and every hour, and after each new screenshot (space)."""
import json
import sqlite3
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from citadel import db, diagnostics, stackshot

DAY = 86_400
SETTING = "retention"
# offered in the form; 0 = keep forever
DAYS = (0, 7, 30, 90, 180, 365, 730, 1095)
SCREENS_MB = (0, 100, 250, 500, 1000, 2000)


@dataclass(frozen=True)
class Policy:
    screens_days: int = 0       # screenshots older than this are deleted
    screens_mb: int = 0         # per tablet: beyond this the oldest screenshots go first
    samples_days: int = 0       # battery and storage history
    commands_days: int = 0      # finished commands (with their output and screenshot)
    audit_days: int = 0         # activity and access log

    @property
    def keeps_all(self) -> bool:
        return not any(asdict(self).values())


def load(conn: sqlite3.Connection) -> Policy:
    try:
        raw = json.loads(db.get_setting(conn, SETTING) or "{}")
    except ValueError:
        raw = {}
    return Policy(**{f.name: int(raw[f.name]) for f in fields(Policy)
                     if isinstance(raw.get(f.name), int) and raw[f.name] >= 0})


def parse(form: dict) -> Policy | None:
    """The policy from the admin form; None if a value is not one of the offered ones."""
    out = {}
    for f in fields(Policy):
        try:
            v = int(form.get(f.name, 0) or 0)
        except ValueError:
            return None
        if v not in (SCREENS_MB if f.name == "screens_mb" else DAYS):
            return None
        out[f.name] = v
    return Policy(**out)


def save(conn: sqlite3.Connection, p: Policy) -> None:
    db.set_setting(conn, SETTING, json.dumps(asdict(p)))


def _drop_screens(conn: sqlite3.Connection, data_dir: Path, rows) -> int:
    n = 0
    for r in rows:
        p = diagnostics.screenshot_path(data_dir, r["license"], r["id"])
        if p is not None:
            p.unlink(missing_ok=True)
        conn.execute("UPDATE commands SET attachment = NULL WHERE id = ?", (r["id"],))
        n += 1
    return n


def apply(conn: sqlite3.Connection, data_dir: Path, now: int | None = None) -> dict:
    """Deletes what the policy no longer keeps. Returns how many items of each kind went."""
    p = load(conn)
    now = now or db.now()
    gone = {"screens": 0, "samples": 0, "commands": 0, "audit": 0}
    if p.keeps_all:
        return gone
    if p.screens_days:
        rows = conn.execute("SELECT id, license FROM commands WHERE attachment IS NOT NULL AND keep = 0 "
                            "AND created_at < ?", (now - p.screens_days * DAY,)).fetchall()
        gone["screens"] += _drop_screens(conn, data_dir, rows)
    if p.screens_mb:
        for (number,) in conn.execute("SELECT DISTINCT license FROM commands WHERE attachment IS NOT NULL").fetchall():
            gone["screens"] += enforce_space(conn, data_dir, number, p)
    if p.samples_days:
        gone["samples"] = conn.execute("DELETE FROM samples WHERE ts < ?", (now - p.samples_days * DAY,)).rowcount
    if p.commands_days:
        cutoff = now - p.commands_days * DAY
        old = conn.execute("SELECT id, license FROM commands WHERE state != 'pending' AND keep = 0 "
                           "AND created_at < ? AND attachment IS NOT NULL", (cutoff,)).fetchall()
        _drop_screens(conn, data_dir, old)
        for r in conn.execute("SELECT id, license FROM commands WHERE type = 'stackshot' AND state != 'pending' "
                              "AND keep = 0 AND created_at < ?", (cutoff,)).fetchall():
            stackshot.delete(data_dir, r["license"], r["id"])
        gone["commands"] = conn.execute("DELETE FROM commands WHERE state != 'pending' AND keep = 0 AND created_at < ?",
                                        (cutoff,)).rowcount
    if p.audit_days:
        gone["audit"] = conn.execute("DELETE FROM audit WHERE ts < ?", (now - p.audit_days * DAY,)).rowcount
    return gone


def enforce_space(conn: sqlite3.Connection, data_dir: Path, number: int, p: Policy | None = None) -> int:
    """Per-tablet space limit for screenshots: the oldest not kept ones go first."""
    p = p or load(conn)
    if not p.screens_mb:
        return 0
    limit = p.screens_mb * 1024 * 1024
    rows = conn.execute("SELECT id, license, keep FROM commands WHERE license = ? AND attachment IS NOT NULL "
                        "ORDER BY id DESC", (number,)).fetchall()
    total, drop = 0, []
    for r in rows:
        path = diagnostics.screenshot_path(data_dir, number, r["id"])
        total += path.stat().st_size if path else 0
        if total > limit and not r["keep"]:
            drop.append(r)
    return _drop_screens(conn, data_dir, drop)


def usage(conn: sqlite3.Connection, data_dir: Path, db_path: Path) -> dict:
    """What Citadel holds now, for the admin page."""
    screens = list((data_dir / "screens").glob("*/*.jpg"))
    first = conn.execute("SELECT MIN(ts) FROM samples").fetchone()[0]
    return {"screens": len(screens), "screens_mb": round(sum(p.stat().st_size for p in screens) / 1e6, 1),
            "samples": conn.execute("SELECT COUNT(*) FROM samples").fetchone()[0], "samples_since": first,
            "commands": conn.execute("SELECT COUNT(*) FROM commands").fetchone()[0],
            "audit": conn.execute("SELECT COUNT(*) FROM audit").fetchone()[0],
            "db_mb": round(db_path.stat().st_size / 1e6, 1) if db_path.exists() else 0}
