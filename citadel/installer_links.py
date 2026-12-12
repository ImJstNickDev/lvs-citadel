"""lvs-installer signs in with a code, like a TV app.

The installer asks for a link and shows its short code; a signed-in user opens `/connect`,
types the code and confirms what is asking. The installer, polling with its secret device
code, then receives a token once. The token only lists images and downloads them; it
expires after TOKEN_DAYS, stops working when its user is disabled, and the user can revoke
it from *Your account*. Only hashes of the device code and of the token are stored.
"""
import secrets
import sqlite3

from citadel import db
from citadel.security import SETUP_ALPHABET, new_token, token_hash

CODE_TTL = 10 * 60               # time to type the code
TOKEN_DAYS = 30
POLL_INTERVAL = 3                # seconds the installer waits between polls
MAX_PENDING_PER_IP = 5
TOKEN_PREFIX = "lvi_"


def new_user_code() -> str:
    raw = "".join(secrets.choice(SETUP_ALPHABET) for _ in range(8))   # 40 bits, valid 10 minutes, throttled
    return raw[:4] + "-" + raw[4:]


def normalize(code: str) -> str:
    raw = "".join(ch for ch in (code or "").upper() if ch.isalnum())
    return raw[:4] + "-" + raw[4:] if len(raw) == 8 else raw


def _cleanup(conn: sqlite3.Connection) -> None:
    """Codes never used are forgotten a day after they expire; ended tokens after 90 days."""
    t = db.now()
    conn.execute("DELETE FROM installer_links WHERE state IN ('pending', 'approved', 'denied') AND code_expires < ?",
                 (t - 86400,))
    conn.execute("DELETE FROM installer_links WHERE state IN ('active', 'revoked') AND token_expires < ?",
                 (t - 90 * 86400,))


def start(conn: sqlite3.Connection, client: str, ip: str | None) -> dict | None:
    """A new link for an installer. None when this address already has too many open codes."""
    _cleanup(conn)
    t = db.now()
    open_here = conn.execute("SELECT COUNT(*) FROM installer_links WHERE state = 'pending' AND code_expires > ? "
                             "AND ip IS ?", (t, ip)).fetchone()[0]
    if open_here >= MAX_PENDING_PER_IP:
        return None
    device_code = new_token()
    code = new_user_code()
    while conn.execute("SELECT 1 FROM installer_links WHERE user_code = ?", (code,)).fetchone():
        code = new_user_code()
    conn.execute("INSERT INTO installer_links (user_code, device_hash, client, ip, created_at, code_expires) "
                 "VALUES (?, ?, ?, ?, ?, ?)", (code, token_hash(device_code), client[:200], ip, t, t + CODE_TTL))
    return {"user_code": code, "device_code": device_code, "expires_in": CODE_TTL, "interval": POLL_INTERVAL}


def pending(conn: sqlite3.Connection, code: str) -> sqlite3.Row | None:
    """The link waiting for this code, if it is still valid."""
    return conn.execute("SELECT * FROM installer_links WHERE user_code = ? AND state = 'pending' AND code_expires > ?",
                        (normalize(code), db.now())).fetchone()


def decide(conn: sqlite3.Connection, link_id: int, user, allow: bool) -> bool:
    t = db.now()
    cur = conn.execute("UPDATE installer_links SET state = ?, user_id = ?, approved_at = ? "
                       "WHERE id = ? AND state = 'pending' AND code_expires > ?",
                       ("approved" if allow else "denied", user["id"], t, link_id, t))
    return cur.rowcount == 1


def poll(conn: sqlite3.Connection, device_code: str) -> tuple[str, dict | None]:
    """("pending" | "denied" | "expired" | "ok", token info). The token is handed out once."""
    row = conn.execute("SELECT l.*, u.username FROM installer_links l LEFT JOIN users u ON u.id = l.user_id "
                       "WHERE l.device_hash = ?", (token_hash(device_code or ""),)).fetchone()
    t = db.now()
    if row is None:
        return "expired", None
    if row["state"] == "denied":
        return "denied", None
    if row["state"] == "pending":
        return ("pending", None) if row["code_expires"] > t else ("expired", None)
    if row["state"] != "approved":
        return "expired", None          # already handed out: a second poll gets nothing
    token = TOKEN_PREFIX + new_token()
    expires = t + TOKEN_DAYS * 86400
    cur = conn.execute("UPDATE installer_links SET state = 'active', token_hash = ?, token_expires = ? "
                       "WHERE id = ? AND state = 'approved'", (token_hash(token), expires, row["id"]))
    if cur.rowcount != 1:
        return "expired", None
    return "ok", {"token": token, "expires_at": expires, "user": row["username"], "id": row["id"]}


def lookup(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    """The active link of a token, with its user (not disabled)."""
    if not token.startswith(TOKEN_PREFIX):
        return None
    return conn.execute("""SELECT l.*, u.username, u.role FROM installer_links l JOIN users u ON u.id = l.user_id
                           WHERE l.token_hash = ? AND l.state = 'active' AND l.token_expires > ? AND NOT u.disabled""",
                        (token_hash(token), db.now())).fetchone()


def touch(conn: sqlite3.Connection, link_id: int, ip: str | None) -> None:
    conn.execute("UPDATE installer_links SET last_used = ?, last_ip = ? WHERE id = ?", (db.now(), ip, link_id))


def of_user(conn: sqlite3.Connection, user_id: int) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM installer_links WHERE user_id = ? AND state = 'active' AND token_expires > ? "
                        "ORDER BY COALESCE(last_used, approved_at) DESC", (user_id, db.now())).fetchall()


def revoke(conn: sqlite3.Connection, link_id: int, user_id: int | None = None) -> bool:
    """Ends a token (only the user's own when user_id is given)."""
    sql = "UPDATE installer_links SET state = 'revoked' WHERE id = ? AND state = 'active'"
    args: tuple = (link_id,)
    if user_id is not None:
        sql += " AND user_id = ?"
        args += (user_id,)
    return conn.execute(sql, args).rowcount == 1


def _pick(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "release": row["release"], "bytes": row["bytes"], "sha256": row["sha256"],
            "file": row["file"], "finished_at": row["finished_at"]}


def images(conn: sqlite3.Connection) -> dict:
    """What an installer can download: for each license its newest finished image with the
    base archive of the same release; and the newest base archive of every release."""
    bases: dict[str, dict] = {}
    for r in conn.execute("SELECT * FROM builds WHERE kind = 'base' AND state = 'done' AND file IS NOT NULL "
                          "ORDER BY id DESC"):
        bases.setdefault(r["release"], _pick(r))
    out, seen = [], set()
    for r in conn.execute("""SELECT b.*, l.label, l.state AS license_state FROM builds b
                             JOIN licenses l ON l.number = b.license
                             WHERE b.kind = 'license' AND b.state = 'done' AND b.file IS NOT NULL
                             ORDER BY b.id DESC"""):
        if r["license"] in seen:
            continue
        seen.add(r["license"])
        out.append({"license": f"{r['license']:04d}", "label": r["label"] or "",
                    "revoked": r["license_state"] == "revoked", "image": _pick(r), "base": bases.get(r["release"])})
    out.sort(key=lambda i: i["license"])
    return {"licenses": out, "bases": sorted(bases.values(), key=lambda b: b["id"], reverse=True)}
