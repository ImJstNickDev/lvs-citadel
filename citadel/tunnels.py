"""adb tunnels (M7): an Owner creates a tunnel for a tablet in maintenance with wireless
debugging; the LVS installer on a PC uses its token to reach the tablet's adbd through
Citadel and the tablet's live channel.

A tunnel lasts the chosen time (or until closed), never longer than the tablet's maintenance
(the tablet drops it when maintenance ends), and its connections are closed after IDLE
seconds without traffic. Closing a tunnel from the page closes its connections at once."""
import asyncio
import hashlib
import secrets
import sqlite3

from citadel import db

DURATIONS = (10, 30, 60, 0)      # minutes; 0 = until closed
IDLE = 6 * 3600
MAX_CONNECTIONS = 2              # per tablet


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create(conn: sqlite3.Connection, number: int, username: str, minutes: int) -> tuple[int, str]:
    token = "lvt_" + secrets.token_urlsafe(24)
    now = db.now()
    cur = conn.execute("INSERT INTO tunnels (license, token_hash, username, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                       (number, _hash(token), username, now, now + minutes * 60 if minutes else None))
    return int(cur.lastrowid or 0), token


_OPEN = "closed_at IS NULL AND (expires_at IS NULL OR expires_at > ?)"


def lookup(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return conn.execute(f"SELECT * FROM tunnels WHERE token_hash = ? AND {_OPEN}", (_hash(token), db.now())).fetchone()


def is_open(conn: sqlite3.Connection, tunnel_id: int) -> bool:
    return conn.execute(f"SELECT 1 FROM tunnels WHERE id = ? AND {_OPEN}", (tunnel_id, db.now())).fetchone() is not None


def active(conn: sqlite3.Connection, number: int) -> list[dict]:
    rows = conn.execute(f"SELECT * FROM tunnels WHERE license = ? AND {_OPEN} ORDER BY id DESC",
                        (number, db.now())).fetchall()
    return [dict(r) | {"connections": len(_events.get(r["id"], ()))} for r in rows]


def touch(conn: sqlite3.Connection, tunnel_id: int) -> None:
    conn.execute("UPDATE tunnels SET last_used = ? WHERE id = ?", (db.now(), tunnel_id))


def close(conn: sqlite3.Connection, number: int, tunnel_id: int | None = None) -> int:
    """Closes one tunnel (or all of the license) and kicks its connections."""
    where, args = "license = ? AND closed_at IS NULL", [number]
    if tunnel_id is not None:
        where += " AND id = ?"
        args.append(tunnel_id)
    ids = [r[0] for r in conn.execute(f"SELECT id FROM tunnels WHERE {where}", args)]
    conn.execute(f"UPDATE tunnels SET closed_at = ? WHERE {where}", (db.now(), *args))
    for i in ids:
        for ev in list(_events.get(i, ())):
            ev.set()
    return len(ids)


# connections now open, per tunnel: setting the event closes the connection
_events: dict[int, set[asyncio.Event]] = {}


def register(tunnel_id: int) -> asyncio.Event:
    ev = asyncio.Event()
    _events.setdefault(tunnel_id, set()).add(ev)
    return ev


def unregister(tunnel_id: int, ev: asyncio.Event) -> None:
    s = _events.get(tunnel_id)
    if s is not None:
        s.discard(ev)
        if not s:
            del _events[tunnel_id]
