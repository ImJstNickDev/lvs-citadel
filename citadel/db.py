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
    # 3: image builds (base archives per OS release, per-license deltas)
    """
    CREATE TABLE builds (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('base', 'license')),
        license INTEGER REFERENCES licenses(number) ON DELETE CASCADE,
        release TEXT NOT NULL,
        apps TEXT NOT NULL DEFAULT '[]',
        state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued', 'running', 'done', 'failed')),
        error TEXT,
        file TEXT,
        bytes INTEGER,
        sha256 TEXT,
        target_sha256 TEXT,
        created_at INTEGER NOT NULL,
        created_by TEXT,
        started_at INTEGER,
        finished_at INTEGER
    );
    CREATE INDEX builds_license ON builds (license, id);
    CREATE INDEX builds_state ON builds (state, id);
    """,
    # 4: technician PIN (hash only) and maintenance requests, sent to the device in its signed state
    """
    ALTER TABLE licenses ADD COLUMN pin_salt BLOB;
    ALTER TABLE licenses ADD COLUMN pin_hash BLOB;
    ALTER TABLE licenses ADD COLUMN pin_iter INTEGER;
    ALTER TABLE licenses ADD COLUMN pin_set_at INTEGER;
    ALTER TABLE licenses ADD COLUMN maint_id INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE licenses ADD COLUMN maint_minutes INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE licenses ADD COLUMN maint_adb INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE licenses ADD COLUMN maint_at INTEGER;
    """,
    # 5: revocation lock: when a revoked license was last unlocked (offline unlock QR and code)
    """
    ALTER TABLE licenses ADD COLUMN unlocked_at INTEGER;
    """,
    # 6: kiosk (mode off / shortcut / fixed, WebView Kiosk home page) and remote kiosk restarts
    """
    ALTER TABLE licenses ADD COLUMN kiosk_mode TEXT NOT NULL DEFAULT 'off';
    ALTER TABLE licenses ADD COLUMN kiosk_url TEXT NOT NULL DEFAULT '';
    ALTER TABLE licenses ADD COLUMN kiosk_restart INTEGER NOT NULL DEFAULT 0;
    """,
    # 7: system commands (reboot, message, brightness, Wi-Fi…), sent until the tablet reports on them
    """
    CREATE TABLE commands (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        license INTEGER NOT NULL REFERENCES licenses(number) ON DELETE CASCADE,
        type TEXT NOT NULL,
        args TEXT NOT NULL DEFAULT '{}',
        created_by TEXT,
        created_at INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending',
        result TEXT,
        done_at INTEGER
    );
    CREATE INDEX commands_license ON commands (license, state, id);
    ALTER TABLE licenses ADD COLUMN maint_adb_wifi INTEGER NOT NULL DEFAULT 0;
    """,
    # 8: apps on the tablet (inventory sent by Sentinel when it changes)
    """
    ALTER TABLE licenses ADD COLUMN apps TEXT;
    ALTER TABLE licenses ADD COLUMN apps_at INTEGER;
    """,
    # 9: shell command output (M7)
    """
    ALTER TABLE commands ADD COLUMN output TEXT;
    ALTER TABLE commands ADD COLUMN exit_code INTEGER;
    """,
    # 10: diagnostics (M7): screenshot of a command, status history
    """
    ALTER TABLE commands ADD COLUMN attachment TEXT;
    CREATE TABLE samples (
        license INTEGER NOT NULL REFERENCES licenses(number) ON DELETE CASCADE,
        ts INTEGER NOT NULL,
        battery INTEGER NOT NULL,
        charging INTEGER NOT NULL DEFAULT 0,
        storage_free INTEGER
    );
    CREATE INDEX samples_license ON samples (license, ts);
    """,
    # 11: retention policy (M7): screenshots marked to keep
    """
    ALTER TABLE commands ADD COLUMN keep INTEGER NOT NULL DEFAULT 0;
    CREATE INDEX audit_ts ON audit (ts);
    CREATE TABLE tunnels (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        license INTEGER NOT NULL REFERENCES licenses(number) ON DELETE CASCADE,
        token_hash TEXT NOT NULL UNIQUE,
        username TEXT NOT NULL,
        created_at INTEGER NOT NULL,
        expires_at INTEGER,
        last_used INTEGER,
        closed_at INTEGER
    );
    """,
    # 12: labels on licenses, actions sent to several tablets at once
    """
    CREATE TABLE tags (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL UNIQUE COLLATE NOCASE,
        color TEXT NOT NULL,
        created_at INTEGER NOT NULL
    );
    CREATE TABLE license_tags (
        license INTEGER NOT NULL REFERENCES licenses(number) ON DELETE CASCADE,
        tag INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
        PRIMARY KEY (license, tag)
    );
    CREATE INDEX license_tags_tag ON license_tags (tag);
    CREATE TABLE batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL,
        summary TEXT NOT NULL DEFAULT '',
        created_by TEXT,
        created_at INTEGER NOT NULL
    );
    CREATE TABLE batch_items (
        batch INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        license INTEGER NOT NULL REFERENCES licenses(number) ON DELETE CASCADE,
        command INTEGER,
        expect TEXT,
        seen_seq INTEGER,
        note TEXT,
        PRIMARY KEY (batch, license)
    );
    """,
    # 13: sessions shown to their user (device, place, how), revocable one by one
    """
    ALTER TABLE sessions ADD COLUMN sid TEXT;
    ALTER TABLE sessions ADD COLUMN ip TEXT;
    ALTER TABLE sessions ADD COLUMN user_agent TEXT;
    ALTER TABLE sessions ADD COLUMN method TEXT;
    ALTER TABLE sessions ADD COLUMN last_seen INTEGER;
    UPDATE sessions SET sid = lower(hex(randomblob(9))), last_seen = created_at;
    CREATE UNIQUE INDEX sessions_sid ON sessions (sid);
    """,
    # 14: OS releases added from the panel (uploaded in pieces, or downloaded from a URL)
    """
    CREATE TABLE imports (
        id INTEGER PRIMARY KEY,
        source TEXT NOT NULL CHECK (source IN ('upload', 'url')),
        url TEXT,
        expect_sha256 TEXT,
        filename TEXT,
        bytes INTEGER,
        received INTEGER NOT NULL DEFAULT 0,
        release TEXT,
        state TEXT NOT NULL DEFAULT 'uploading'
            CHECK (state IN ('uploading', 'queued', 'running', 'done', 'failed')),
        error TEXT,
        created_at INTEGER NOT NULL,
        created_by TEXT,
        started_at INTEGER,
        finished_at INTEGER
    );
    """,
    # 15: ntfy alerts: conditions currently alerted (sent once until they clear) and what was sent
    """
    CREATE TABLE alert_state (
        key TEXT PRIMARY KEY,
        since INTEGER NOT NULL,
        sent_at INTEGER
    );
    CREATE TABLE alerts_sent (
        id INTEGER PRIMARY KEY,
        ts INTEGER NOT NULL,
        event TEXT NOT NULL,
        title TEXT NOT NULL,
        ok INTEGER NOT NULL,
        error TEXT
    );
    """,
    # 16: lvs-installer signed in with a code typed at /connect; download-only tokens (hash only)
    """
    CREATE TABLE installer_links (
        id INTEGER PRIMARY KEY,
        user_code TEXT NOT NULL UNIQUE,
        device_hash TEXT NOT NULL UNIQUE,
        token_hash TEXT UNIQUE,
        client TEXT NOT NULL DEFAULT '',
        ip TEXT,
        user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
        state TEXT NOT NULL DEFAULT 'pending'
            CHECK (state IN ('pending', 'approved', 'denied', 'active', 'revoked')),
        created_at INTEGER NOT NULL,
        code_expires INTEGER NOT NULL,
        approved_at INTEGER,
        token_expires INTEGER,
        last_used INTEGER,
        last_ip TEXT
    );
    CREATE INDEX installer_links_user ON installer_links (user_id, state);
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
