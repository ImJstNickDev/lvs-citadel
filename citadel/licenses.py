"""Licenses: one license per device. Numbering, activation codes, the signed license document."""
import json
import sqlite3

from citadel import db
from citadel.config import Config
from citadel.instance_keys import public_spki, fingerprint, sign
from citadel.protocol import LICENSE_MAX, b64u, license_id, new_activation_secret

DEFAULT_INTERVAL = 300      # seconds between check-ins (design §5)
LABEL_MAX, NOTES_MAX = 80, 2000


def interval(conn: sqlite3.Connection) -> int:
    return int(db.get_setting(conn, "checkin_interval", str(DEFAULT_INTERVAL)))


def next_number(conn: sqlite3.Connection) -> int | None:
    n = conn.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM licenses").fetchone()[0]
    if n <= LICENSE_MAX:
        return n
    row = conn.execute("""SELECT MIN(n) FROM (SELECT number + 1 AS n FROM licenses)
                          WHERE n <= ? AND n NOT IN (SELECT number FROM licenses)""", (LICENSE_MAX,)).fetchone()
    return row[0]


def get(conn: sqlite3.Connection, number: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM licenses WHERE number = ?", (number,)).fetchone()


def create(conn: sqlite3.Connection, number: int, label: str, notes: str, username: str) -> None:
    conn.execute(
        """INSERT INTO licenses (number, label, notes, activation_secret, activation_created, created_at, created_by)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (number, label, notes, new_activation_secret(), db.now(), db.now(), username))


def new_activation(conn: sqlite3.Connection, number: int) -> None:
    """Issue a new single-use activation code (for a first activation or a re-activation)."""
    conn.execute("UPDATE licenses SET activation_secret = ?, activation_created = ? WHERE number = ?",
                 (new_activation_secret(), db.now(), number))


def is_online(row: sqlite3.Row, every: int) -> bool:
    return bool(row["last_seen"]) and db.now() - row["last_seen"] <= 2 * every + 60


def status(row: sqlite3.Row) -> dict:
    try:
        return json.loads(row["status"]) if row["status"] else {}
    except ValueError:
        return {}


def device_info(row: sqlite3.Row) -> dict:
    try:
        return json.loads(row["device_info"]) if row["device_info"] else {}
    except ValueError:
        return {}


def document(cfg: Config, conn: sqlite3.Connection, number: int) -> dict:
    """`lvs.json`, written into the device image under /system/product/etc/lvs/.

    The license payload is signed by the instance key; Sentinel checks that the key in
    the file matches the payload's fingerprint and that the signature is valid.
    """
    payload = {
        "t": "license", "v": 1,
        "license": license_id(number),
        "instance": fingerprint(cfg.keys_dir),
        "name": db.get_setting(conn, "instance_name", "LVS Citadel"),
        "url": db.get_setting(conn, "public_url", cfg.public_url),
        "issued": db.now(),
    }
    return {"v": 1, "instance_key": b64u(public_spki(cfg.keys_dir)), "license": sign(cfg.keys_dir, payload)}
