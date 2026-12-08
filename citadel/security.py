"""Passwords, tokens, setup code, TOTP and login throttling."""
import base64
import hashlib
import hmac
import secrets
import sqlite3

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from citadel.db import now

_ph = PasswordHasher()  # Argon2id with library defaults (RFC 9106 low-memory profile)
MIN_PASSWORD = 12
SETUP_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(stored: str, password: str) -> bool:
    try:
        return _ph.verify(stored, password)
    except (VerificationError, InvalidHashError):
        return False


DUMMY_HASH = hash_password(secrets.token_urlsafe(16))  # constant-time-ish path for unknown users


def new_token() -> str:
    return secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_setup_code() -> str:
    raw = "".join(secrets.choice(SETUP_ALPHABET) for _ in range(16))  # 80 bits
    return "-".join(raw[i:i + 4] for i in range(0, 16, 4))


def normalize_setup_code(code: str) -> str:
    raw = "".join(c for c in code.upper() if c.isalnum())
    return "-".join(raw[i:i + 4] for i in range(0, len(raw), 4))


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


# --- TOTP -----------------------------------------------------------------------------

def new_totp_secret() -> str:
    return pyotp.random_base32()


def totp_uri(secret: str, username: str, issuer: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name=issuer)


def verify_totp(secret: str, code: str) -> bool:
    code = "".join(c for c in code if c.isdigit())
    return len(code) == 6 and pyotp.TOTP(secret).verify(code, valid_window=1)


# --- throttling -----------------------------------------------------------------------

WINDOW = 15 * 60
MAX_FAILURES = 10


def throttled(conn: sqlite3.Connection, *keys: str) -> bool:
    t = now()
    for key in keys:
        row = conn.execute("SELECT count, window_start FROM auth_failures WHERE key = ?", (key,)).fetchone()
        if row and t - row["window_start"] < WINDOW and row["count"] >= MAX_FAILURES:
            return True
    return False


def record_failure(conn: sqlite3.Connection, *keys: str) -> None:
    t = now()
    for key in keys:
        row = conn.execute("SELECT count, window_start FROM auth_failures WHERE key = ?", (key,)).fetchone()
        if row and t - row["window_start"] < WINDOW:
            conn.execute("UPDATE auth_failures SET count = count + 1 WHERE key = ?", (key,))
        else:
            conn.execute("INSERT OR REPLACE INTO auth_failures (key, count, window_start) VALUES (?, 1, ?)", (key, t))


def clear_failures(conn: sqlite3.Connection, *keys: str) -> None:
    for key in keys:
        conn.execute("DELETE FROM auth_failures WHERE key = ?", (key,))


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
