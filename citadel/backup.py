"""Encrypted backups of a Citadel instance and their restore.

What goes in: the database (a consistent copy), the instance key, the app catalogue, branding,
screenshots and anything else in the data folder, except LvOS releases (os/), generated images
(builds/) and backups themselves: releases are re-imported and images rebuilt. The manifest
lists the releases that were there, so a restored instance says which ones are missing.

File (.lvsbak):
    b"LVSBAK1\\n" | 2-byte header length | header JSON (kdf parameters, salt, nonce prefix, created, kind)
    then chunks: 4-byte length (high bit = last chunk) | AES-256-GCM(1 MiB of a tar.gz)
    nonce = prefix (8 bytes) + chunk counter (4 bytes); additional data = header + last-chunk flag,
    so chunks cannot be reordered, dropped or cut off.
The key is scrypt(passphrase, salt). The Owner chooses the passphrase once; Citadel keeps the
derived key (setting "backup_key") so that the nightly backup runs unattended, and the same
passphrase opens every backup made with it.

Restore puts the files in place, keeps what was there in pre-restore-<time>/, and moves the
command counter far ahead (tablets ignore command ids they have already seen). The state, the
maintenance and kiosk counters catch up with each tablet at its next check-in (routes_api).
"""
import base64
import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import struct
import tarfile
import tempfile
import time
from datetime import datetime
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from citadel import __version__, db
from citadel.config import Config

MAGIC = b"LVSBAK1\n"
FORMAT = 1
CHUNK = 1 << 20
LAST = 0x80000000
SCRYPT = {"n": 1 << 15, "r": 8, "p": 1}
SKIP = {"os", "builds", "backups", "uploads", "staging"}          # not backed up (see the module docstring)
KEEP_CHOICES = (0, 3, 7, 14, 30)
KEEP_DEFAULT = 7
NIGHTLY_HOUR = 3                                       # local time of the server
MIN_PASSPHRASE = 12
_CHECK = b"LVS backup key check"           # encrypted in the header: tells a wrong passphrase from damage
_CHECK_NONCE = b"\xff\xff\xff\xff"           # counter value no chunk uses
COMMAND_JUMP = 1_000_000
_NAME_RE = re.compile(r"^citadel-\d{8}-\d{6}-(nightly|manual)\.lvsbak$")


class BackupError(Exception):
    """A backup that cannot be made, read or restored; the message is an i18n key."""


# ---------- passphrase and settings ----------

def _derive(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(passphrase.encode())


def set_passphrase(conn: sqlite3.Connection, passphrase: str, username: str) -> None:
    if len(passphrase) < MIN_PASSPHRASE:
        raise BackupError("backup.passphrase_short")
    salt = secrets.token_bytes(16)
    key = _derive(passphrase, salt, **SCRYPT)
    db.set_setting(conn, "backup_key", json.dumps({
        "salt": _b64(salt), "key": _b64(key), **SCRYPT, "set_at": db.now(), "set_by": username}))


def key_info(conn: sqlite3.Connection) -> dict | None:
    raw = db.get_setting(conn, "backup_key")
    return json.loads(raw) if raw else None


def keep(conn: sqlite3.Connection) -> int:
    v = db.get_setting(conn, "backup_keep")
    return int(v) if v is not None and v.isdigit() else KEEP_DEFAULT


def set_keep(conn: sqlite3.Connection, n: int) -> None:
    if n not in KEEP_CHOICES:
        raise BackupError("backup.keep_invalid")
    db.set_setting(conn, "backup_keep", str(n))


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


# ---------- encrypted stream ----------

class _Writer(io.RawIOBase):
    """File-like target for tarfile: encrypts 1 MiB chunks to [out]."""

    def __init__(self, out, key: bytes, header: bytes, prefix: bytes):
        self.out, self.aes, self.header, self.prefix = out, AESGCM(key), header, prefix
        self.buf = bytearray()
        self.n = 0

    def writable(self):
        return True

    def write(self, b):
        self.buf += b
        while len(self.buf) > CHUNK:            # keep at least one byte for the last chunk
            self._emit(bytes(self.buf[:CHUNK]), last=False)
            del self.buf[:CHUNK]
        return len(b)

    def _emit(self, plain: bytes, last: bool):
        nonce = self.prefix + struct.pack(">I", self.n)
        ct = self.aes.encrypt(nonce, plain, self.header + (b"\x01" if last else b"\x00"))
        self.out.write(struct.pack(">I", len(ct) | (LAST if last else 0)) + ct)
        self.n += 1

    def finish(self):
        self._emit(bytes(self.buf), last=True)
        self.buf.clear()


class _Reader(io.RawIOBase):
    """File-like source for tarfile: decrypts the chunks of [src]; checks that nothing is missing."""

    def __init__(self, src, key: bytes, header: bytes, prefix: bytes):
        self.src, self.aes, self.header, self.prefix = src, AESGCM(key), header, prefix
        self.buf = b""
        self.n = 0
        self.done = False

    def readable(self):
        return True

    def _next(self) -> bool:
        if self.done:
            return False
        raw = self.src.read(4)
        if len(raw) < 4:
            raise BackupError("backup.truncated")
        size = struct.unpack(">I", raw)[0]
        last = bool(size & LAST)
        size &= ~LAST
        ct = self.src.read(size)
        if len(ct) < size:
            raise BackupError("backup.truncated")
        try:
            plain = self.aes.decrypt(self.prefix + struct.pack(">I", self.n), ct, self.header + (b"\x01" if last else b"\x00"))
        except InvalidTag:
            raise BackupError("backup.damaged") from None
        self.n += 1
        self.buf += plain
        if last:
            self.done = True
            if self.src.read(1):
                raise BackupError("backup.damaged")
        return True

    def readinto(self, b):
        while not self.buf and self._next():
            pass
        n = min(len(b), len(self.buf))
        b[:n] = self.buf[:n]
        self.buf = self.buf[n:]
        return n

    def drain(self):
        """Reads to the end, so that a cut or altered tail is noticed."""
        while self._next():
            self.buf = b""


def read_header(f) -> tuple[dict, bytes]:
    if f.read(len(MAGIC)) != MAGIC:
        raise BackupError("backup.not_a_backup")
    size = struct.unpack(">H", f.read(2))[0]
    raw = f.read(size)
    try:
        h = json.loads(raw)
    except ValueError:
        raise BackupError("backup.not_a_backup") from None
    if h.get("format") != FORMAT:
        raise BackupError("backup.format_unknown")
    return h, MAGIC + struct.pack(">H", size) + raw


def _key_for(h: dict, passphrase: str | None, conn_key: dict | None) -> bytes:
    if conn_key and conn_key["salt"] == h["salt"] and passphrase is None:
        return base64.b64decode(conn_key["key"])
    if passphrase is None:
        raise BackupError("backup.passphrase_needed")
    return _derive(passphrase, base64.b64decode(h["salt"]), h["n"], h["r"], h["p"])


# ---------- create ----------

def backups_dir(cfg: Config) -> Path:
    return cfg.data_dir / "backups"


def create(cfg: Config, conn: sqlite3.Connection, kind: str = "manual") -> Path:
    """Writes a backup to data/backups/ and reads it back (a backup that does not open is no backup)."""
    info = key_info(conn)
    if info is None:
        raise BackupError("backup.no_passphrase")
    out_dir = backups_dir(cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = out_dir / f"citadel-{stamp}-{kind}.lvsbak"
    prefix = secrets.token_bytes(8)
    key = base64.b64decode(info["key"])
    check = AESGCM(key).encrypt(prefix + _CHECK_NONCE, _CHECK, b"")
    header_json = json.dumps({"format": FORMAT, "kdf": "scrypt", "n": info["n"], "r": info["r"], "p": info["p"],
                              "salt": info["salt"], "nonce": _b64(prefix), "check": _b64(check), "chunk": CHUNK, "kind": kind,
                              "created": db.now(), "citadel": __version__}).encode()
    header = MAGIC + struct.pack(">H", len(header_json)) + header_json
    tmp = path.with_suffix(".part")
    with tempfile.TemporaryDirectory(dir=out_dir) as work:
        snap = Path(work) / "citadel.sqlite3"
        dst = sqlite3.connect(snap)
        try:
            conn.backup(dst)                     # consistent copy while Citadel keeps running
        finally:
            dst.close()
        manifest = _manifest(cfg, conn, kind)
        with open(tmp, "wb") as f:
            f.write(header)
            w = _Writer(f, key, header, prefix)
            with tarfile.open(fileobj=w, mode="w|gz", format=tarfile.PAX_FORMAT) as tar:
                _add_bytes(tar, "manifest.json", json.dumps(manifest, indent=1).encode())
                tar.add(snap, "db/citadel.sqlite3")
                for item in sorted(cfg.data_dir.iterdir()):
                    if item.name in SKIP or item.name == "db" or item.name.startswith(("pre-restore-", ".")):
                        continue
                    tar.add(item, item.name, filter=_regular_only)
            w.finish()
            f.flush()
            os.fsync(f.fileno())
    try:
        verify(tmp, conn_key=info)
    except BackupError:
        tmp.unlink(missing_ok=True)
        raise
    tmp.rename(path)
    db.set_setting(conn, "backup_last", json.dumps({"at": db.now(), "kind": kind, "file": path.name,
                                                    "size": path.stat().st_size}))
    return path


def _regular_only(ti: tarfile.TarInfo):
    return ti if ti.isfile() or ti.isdir() else None


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    ti = tarfile.TarInfo(name)
    ti.size, ti.mtime, ti.mode = len(data), int(time.time()), 0o600
    tar.addfile(ti, io.BytesIO(data))


def _manifest(cfg: Config, conn: sqlite3.Connection, kind: str) -> dict:
    releases = []
    if cfg.os_dir.is_dir():
        for d in sorted(cfg.os_dir.iterdir()):
            if (d / "release.json").is_file():
                releases.append(d.name)
    count = lambda sql: conn.execute(sql).fetchone()[0]
    return {"format": FORMAT, "kind": kind, "created": db.now(), "citadel": __version__,
            "instance": db.get_setting(conn, "instance_name") or "", "url": db.get_setting(conn, "public_url") or "",
            "releases": releases, "licenses": count("SELECT COUNT(*) FROM licenses"),
            "users": count("SELECT COUNT(*) FROM users"),
            "apps": sum(1 for _ in cfg.apps_dir.glob("*/*.apk")) if cfg.apps_dir.is_dir() else 0}


# ---------- list, prune ----------

def listing(cfg: Config) -> list[dict]:
    out = []
    d = backups_dir(cfg)
    if not d.is_dir():
        return out
    for p in sorted(d.glob("citadel-*.lvsbak"), reverse=True):
        if not _NAME_RE.match(p.name):
            continue
        try:
            with open(p, "rb") as f:
                h, _ = read_header(f)
        except (BackupError, OSError, struct.error):
            continue
        out.append({"name": p.name, "size": p.stat().st_size, "created": h.get("created"), "kind": h.get("kind"),
                    "citadel": h.get("citadel")})
    return out


def path_of(cfg: Config, name: str) -> Path | None:
    if not _NAME_RE.match(name):
        return None
    p = backups_dir(cfg) / name
    return p if p.is_file() else None


def prune(cfg: Config, conn: sqlite3.Connection) -> int:
    """Keeps the newest [keep] nightly backups; manual ones stay until deleted."""
    n = keep(conn)
    nightly = [b for b in listing(cfg) if b["kind"] == "nightly"]
    gone = 0
    for b in nightly[max(n, 1):]:
        (backups_dir(cfg) / b["name"]).unlink(missing_ok=True)
        gone += 1
    return gone


def nightly_due(conn: sqlite3.Connection, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    if keep(conn) == 0 or key_info(conn) is None or now.hour < NIGHTLY_HOUR:
        return False
    last = db.get_setting(conn, "backup_nightly_day")
    return last != now.strftime("%Y-%m-%d")


def run_nightly(cfg: Config, conn: sqlite3.Connection) -> Path:
    db.set_setting(conn, "backup_nightly_day", datetime.now().strftime("%Y-%m-%d"))   # once a day, even if it fails
    try:
        path = create(cfg, conn, "nightly")
    except Exception as e:
        db.set_setting(conn, "backup_error", json.dumps({"at": db.now(), "error": str(e)}))
        db.audit(conn, "backup.failed", detail=f"nightly: {e}")
        raise
    db.set_setting(conn, "backup_error", "")
    prune(cfg, conn)
    db.audit(conn, "backup.created", target=path.name, detail="nightly")
    return path


# ---------- verify, restore ----------

def _open_tar(path: Path, passphrase: str | None, conn_key: dict | None):
    if not Path(path).is_file():
        raise BackupError("backup.no_file")
    f = open(path, "rb")
    try:
        h, header = read_header(f)
        key = _key_for(h, passphrase, conn_key)
        prefix = base64.b64decode(h["nonce"])
        try:
            if AESGCM(key).decrypt(prefix + _CHECK_NONCE, base64.b64decode(h["check"]), b"") != _CHECK:
                raise InvalidTag
        except (InvalidTag, KeyError, ValueError):
            raise BackupError("backup.wrong_passphrase") from None
        r = _Reader(f, key, header, prefix)
        return f, r, h
    except Exception:
        f.close()
        raise


def _safe_name(name: str) -> bool:
    parts = Path(name).parts
    return bool(parts) and not Path(name).is_absolute() and ".." not in parts and parts[0] not in SKIP


def extract(path: Path, dest: Path, passphrase: str | None = None, conn_key: dict | None = None) -> dict:
    """Decrypts and unpacks into [dest]; returns the manifest. Checks every chunk and the database."""
    f, r, h = _open_tar(path, passphrase, conn_key)
    manifest = None
    try:
        with tarfile.open(fileobj=r, mode="r|gz") as tar:
            for m in tar:
                if not (m.isfile() or m.isdir()) or not _safe_name(m.name):
                    raise BackupError("backup.damaged")
                if m.name == "manifest.json":
                    manifest = json.loads(tar.extractfile(m).read())
                    continue
                tar.extract(m, dest, filter="data")
        r.drain()
    except (tarfile.TarError, EOFError, OSError, ValueError) as e:
        raise BackupError("backup.damaged") from e
    finally:
        f.close()
    if not manifest or manifest.get("format") != FORMAT or not (dest / "db" / "citadel.sqlite3").is_file():
        raise BackupError("backup.damaged")
    c = sqlite3.connect(dest / "db" / "citadel.sqlite3")
    try:
        if c.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("backup.damaged")
    finally:
        c.close()
    return manifest


def verify(path: Path, passphrase: str | None = None, conn_key: dict | None = None) -> dict:
    """A full test restore into a temporary folder; the manifest when everything opens."""
    with tempfile.TemporaryDirectory(dir=path.parent) as work:
        return extract(path, Path(work), passphrase, conn_key)


def restore(cfg: Config, path: Path, passphrase: str) -> dict:
    """Replaces the instance's data with the backup. Citadel must not be serving other requests
    (a new instance during setup, or stopped for `citadel restore`). Returns the manifest plus
    the releases to re-import and where the previous data went."""
    data = cfg.data_dir
    data.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    staging = data / f".restore-{stamp}"
    staging.mkdir()
    try:
        manifest = extract(path, staging, passphrase)
        missing = [r for r in manifest.get("releases", []) if not (cfg.os_dir / r / "release.json").is_file()]
        _fix_db(staging / "db" / "citadel.sqlite3", manifest, missing)
        old = data / f"pre-restore-{stamp}"
        old.mkdir()
        for item in sorted(staging.iterdir()):
            target = data / item.name
            if target.exists():
                target.rename(old / item.name)
            item.rename(target)
        if not any(old.iterdir()):
            old.rmdir()
            old = None
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if (data / "keys").is_dir():
        os.chmod(data / "keys", 0o700)
    db.migrate(cfg.db_path)                 # a backup from an older Citadel
    from citadel import instance_keys
    instance_keys.clear_cache()
    return manifest | {"missing_releases": missing, "previous": old.name if old else None}


def _fix_db(path: Path, manifest: dict, missing: list[str]) -> None:
    c = sqlite3.connect(path, isolation_level=None)
    try:
        c.execute("BEGIN")
        # tablets act on a command id once: new ids start well past any id issued after the backup
        for table in ("commands", "tunnels"):
            row = c.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
            jump = ((row[0] if row else 0) // COMMAND_JUMP + 1) * COMMAND_JUMP
            if row:
                c.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (jump, table))
            else:
                c.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, jump))
        # what was waiting for a tablet when the backup was made may have run since: not sent again
        c.execute("UPDATE commands SET state = 'expired', done_at = ? WHERE state = 'pending'", (db.now(),))
        c.execute("DELETE FROM webauthn_challenges")
        c.execute("DELETE FROM auth_failures")
        c.execute("INSERT INTO settings (key, value) VALUES ('restored', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                  (json.dumps({"at": db.now(), "created": manifest.get("created"), "citadel": manifest.get("citadel"),
                               "missing_releases": missing}),))
        c.execute("COMMIT")
    finally:
        c.close()
