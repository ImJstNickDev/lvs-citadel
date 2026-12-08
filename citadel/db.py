"""SQLite storage: one connection per request, schema migrations, settings, audit log."""
import sqlite3
import time
from pathlib import Path

MIGRATIONS = [
    # 1: users, sessions, settings, audit, first-run setup
    """
    CREATE TABLE users (
        id INTEGER PRIMARY KEY,
        username TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK (role IN ('owner', 'admin')),
        totp_secret TEXT,
        totp_enabled INTEGER NOT NULL DEFAULT 0,
        locale TEXT,
        disabled INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL
    );
    CREATE UNIQUE INDEX one_owner ON users(role) WHERE role = 'owner';
    CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        csrf TEXT NOT NULL,
        mfa_pending INTEGER NOT NULL DEFAULT 0,
        created_at INTEGER NOT NULL,
        expires_at INTEGER NOT NULL
    );
    CREATE TABLE passkeys (
        id INTEGER PRIMARY KEY,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        credential_id BLOB NOT NULL UNIQUE,
        public_key BLOB NOT NULL,
        sign_count INTEGER NOT NULL DEFAULT 0,
        name TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        last_used INTEGER
    );
    CREATE TABLE webauthn_challenges (
        token_hash TEXT PRIMARY KEY,
        challenge BLOB NOT NULL,
        user_id INTEGER,
        purpose TEXT NOT NULL,
        expires_at INTEGER NOT NULL
    );
    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE audit (
        id INTEGER PRIMARY KEY,
        ts INTEGER NOT NULL,
        user_id INTEGER,
        username TEXT,
        action TEXT NOT NULL,
        target TEXT,
        detail TEXT,
        ip TEXT
    );
    CREATE TABLE auth_failures (key TEXT PRIMARY KEY, count INTEGER NOT NULL, window_start INTEGER NOT NULL);
    CREATE TABLE setup (id INTEGER PRIMARY KEY CHECK (id = 1), code_hash TEXT NOT NULL, created_at INTEGER NOT NULL);
    """,
    # 2: licenses (one license = one device) and device state
    """
    CREATE TABLE licenses (
        number INTEGER PRIMARY KEY CHECK (number BETWEEN 1 AND 9999),
        label TEXT NOT NULL DEFAULT '',
        notes TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'revoked')),
        state_seq INTEGER NOT NULL DEFAULT 1,
        activation_secret TEXT,
        activation_created INTEGER,
        device_key BLOB,
        unlock_secret BLOB,
        activated_at INTEGER,
        activations INTEGER NOT NULL DEFAULT 0,
        last_req_seq INTEGER NOT NULL DEFAULT 0,
        last_seen INTEGER,
        last_ip TEXT,
        device_info TEXT,
        status TEXT,
        created_at INTEGER NOT NULL,
        created_by TEXT
    );
    """,
]


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)  # autocommit; explicit BEGIN when needed
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def migrate(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
            conn.execute("BEGIN")
            for stmt in [s for s in sql.split(";") if s.strip()]:
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version = {i}")
            conn.execute("COMMIT")
    finally:
        conn.close()


def now() -> int:
    return int(time.time())


def get_setting(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def has_users(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def audit(conn: sqlite3.Connection, action: str, *, user=None, target: str | None = None,
          detail: str | None = None, ip: str | None = None) -> None:
    conn.execute(
        "INSERT INTO audit (ts, user_id, username, action, target, detail, ip) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now(), user["id"] if user else None, user["username"] if user else None, action, target, detail, ip),
    )
