"""Licenses: one license per device. Numbering, activation codes, the signed license document."""
import hashlib
import json
import re
import secrets
import sqlite3
from urllib.parse import urlsplit

from citadel import db
from citadel.config import Config
from citadel.instance_keys import public_spki, fingerprint, sign
from citadel.protocol import LICENSE_MAX, b64u, license_id, new_activation_secret, unlock_code

DEFAULT_INTERVAL = 300      # seconds between check-ins (design §5)
LABEL_MAX, NOTES_MAX = 80, 2000
PIN_RE = re.compile(r"^\d{6,12}$")
PIN_ITER = 100_000          # PBKDF2-HMAC-SHA256, checked by Sentinel on the tablet
MAINT_MINUTES = (15, 60, 1440, -1)      # -1: until ended by hand
KIOSK_MODES = ("off", "shortcut", "fixed")
KIOSK_URL_RE = re.compile(r"^https?://[^\s]{1,2000}$")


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


def set_pin(conn: sqlite3.Connection, number: int, pin: str) -> None:
    """Only a salted hash is kept, here and on the tablet."""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), salt, PIN_ITER)
    conn.execute("UPDATE licenses SET pin_salt = ?, pin_hash = ?, pin_iter = ?, pin_set_at = ? WHERE number = ?",
                 (salt, digest, PIN_ITER, db.now(), number))


def request_maintenance(conn: sqlite3.Connection, number: int, minutes: int, adb: bool, adb_wifi: bool = False) -> None:
    """A new request id: the tablet starts (or, with minutes = 0, ends) maintenance once per id."""
    conn.execute("UPDATE licenses SET maint_id = maint_id + 1, maint_minutes = ?, maint_adb = ?, maint_adb_wifi = ?, "
                 "maint_at = ? WHERE number = ?", (minutes, int(adb), int(adb_wifi), db.now(), number))


def set_kiosk(conn: sqlite3.Connection, number: int, mode: str, url: str) -> None:
    conn.execute("UPDATE licenses SET kiosk_mode = ?, kiosk_url = ? WHERE number = ?", (mode, url, number))


def restart_kiosk(conn: sqlite3.Connection, number: int) -> None:
    """A new restart id: the tablet reopens the kiosk app once per id."""
    conn.execute("UPDATE licenses SET kiosk_restart = kiosk_restart + 1 WHERE number = ?", (number,))


def set_state(conn: sqlite3.Connection, number: int, state: str) -> None:
    """Revoke or unlock: a new, higher state seq, so older signed states (and unlock QR codes or
    codes) cannot be replayed."""
    conn.execute("UPDATE licenses SET state = ?, state_seq = state_seq + 1, "
                 "unlocked_at = CASE WHEN ? = 'active' THEN ? ELSE unlocked_at END WHERE number = ?",
                 (state, state, db.now(), number))


def offline_unlock(cfg: Config, row: sqlite3.Row) -> tuple[str, str]:
    """QR text (the signed "active" state) and typed code for the license's current state seq."""
    lic = license_id(row["number"])
    payload = {"t": "unlock", "license": lic, "instance": fingerprint(cfg.keys_dir), "state": "active",
               "seq": row["state_seq"], "issued": db.now()}
    env = sign(cfg.keys_dir, payload)
    return f"LVSU1:{env['p']}.{env['s']}", unlock_code(row["unlock_secret"], lic, row["state_seq"])


def device_policy(row: sqlite3.Row) -> dict:
    """PIN hash, the last maintenance request and the kiosk, part of every signed state."""
    out = {}
    if row["pin_hash"]:
        out["pin"] = {"salt": b64u(row["pin_salt"]), "hash": b64u(row["pin_hash"]), "iter": row["pin_iter"]}
    if row["maint_id"]:
        out["maintenance"] = {"id": row["maint_id"], "minutes": row["maint_minutes"], "adb": bool(row["maint_adb"]),
                              "adb_wifi": bool(row["maint_adb_wifi"])}
    out["kiosk"] = {"mode": row["kiosk_mode"], "url": row["kiosk_url"], "restart": row["kiosk_restart"]}
    return out


def is_online(row: sqlite3.Row, every: int) -> bool:
    from citadel import live
    if live.connected(row["number"]):
        return True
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


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def local_url(url: str) -> bool:
    """True when a tablet can reach this Citadel only over `adb reverse` (or not at all):
    no public URL, or one on this machine. Only a development release, with USB debugging
    open, can use it; a closed release could never activate."""
    try:
        host = urlsplit(url or "").hostname
    except ValueError:
        return True
    return not host or host in LOCAL_HOSTS or host.startswith("127.")


def citadel_url(cfg: Config, conn: sqlite3.Connection) -> str:
    """The URL written into images: the tablets' way to this instance."""
    return db.get_setting(conn, "public_url", cfg.public_url)


def document(cfg: Config, conn: sqlite3.Connection, number: int, build: dict | None = None) -> dict:
    """`lvs.json`, written into the device image under /system/product/etc/lvs/.

    The license payload is signed by the instance key; Sentinel checks that the key in
    the file matches the payload's fingerprint and that the signature is valid. In an image,
    `image` names the build, so Citadel knows exactly which image each tablet runs.
    """
    payload = {
        "t": "license", "v": 1,
        "license": license_id(number),
        "instance": fingerprint(cfg.keys_dir),
        "name": db.get_setting(conn, "instance_name", "LVS Citadel"),
        "url": citadel_url(cfg, conn),
        "issued": db.now(),
    }
    if build:                     # the image it ships in (since 0.5): {"id", "release"}, reported by Sentinel
        payload["image"] = build
    return {"v": 1, "instance_key": b64u(public_spki(cfg.keys_dir)), "license": sign(cfg.keys_dir, payload)}
