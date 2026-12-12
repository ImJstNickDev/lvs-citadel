"""OS releases added from the panel instead of copying folders into data/os/.

A **release package** is a zip of a release folder: `release.json`, the profile it names and
every partition image (at the root of the zip, or inside one top folder). `citadel
pack-release <folder>` makes one; any zip tool does too.

An import is a row of `imports`: uploaded in pieces by the browser into data/staging/ (state
"uploading", resumable), or downloaded by the worker from an HTTPS URL; then the worker checks
the package (release.json, free space, every partition's SHA-256 while it extracts it) and
moves the folder into data/os/<release>/ in one rename. A release that already exists is never
replaced. The hashes it computed fill the builder's cache, so the first build does not read the
images again.
"""
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import ssl
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

from citadel import db
from citadel.config import Config
from citadel.imaging import builder, catalog

log = logging.getLogger("citadel.importer")
CHUNK_MAX = 16 * 2**20             # one upload request
PACKAGE_MAX = 32 * 2**30           # a release package, compressed
SPACE_MARGIN = 2**30               # left free after extracting
STALE_UPLOAD = 2 * 86_400          # unfinished uploads are dropped after this
DOWNLOAD_TIMEOUT = 60
READ = 8 * 2**20


class PackageError(RuntimeError):
    pass


def staging_file(cfg: Config, import_id: int) -> Path:
    return cfg.staging_dir / f"import-{int(import_id)}.zip"


# --- packing ----------------------------------------------------------------------------

def pack(folder: Path, out: Path) -> Path:
    """Zips a release folder into a package Citadel can import (images deflated)."""
    meta = json.loads((folder / "release.json").read_text())
    names = ["release.json"] + ([meta["profile"]] if meta.get("profile") else []) \
        + [p["file"] for p in meta["partitions"]]
    tmp = out.with_name(out.name + ".tmp")
    with zipfile.ZipFile(tmp, "w", allowZip64=True) as z:
        for name in names:
            with open(folder / name, "rb") as src, z.open(builder._info(name), "w", force_zip64=True) as dst:
                shutil.copyfileobj(src, dst, READ)
    os.replace(tmp, out)
    return out


# --- the job (worker side) --------------------------------------------------------------

def claim_next(conn: sqlite3.Connection) -> sqlite3.Row | None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM imports WHERE state = 'queued' ORDER BY id LIMIT 1").fetchone()
        if row:
            conn.execute("UPDATE imports SET state = 'running', started_at = ? WHERE id = ?", (db.now(), row["id"]))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return row


def fail_interrupted(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE imports SET state = 'failed', error = 'interrupted (worker restarted)', finished_at = ? "
                 "WHERE state = 'running'", (db.now(),))


def drop_stale(cfg: Config, conn: sqlite3.Connection) -> None:
    """Uploads left unfinished for days: their partial file goes, the row says why."""
    rows = conn.execute("SELECT id FROM imports WHERE state = 'uploading' AND created_at < ?",
                        (db.now() - STALE_UPLOAD,)).fetchall()
    for r in rows:
        staging_file(cfg, r["id"]).unlink(missing_ok=True)
        conn.execute("UPDATE imports SET state = 'failed', error = 'upload not finished in time', finished_at = ? "
                     "WHERE id = ?", (db.now(), r["id"]))


def run(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row, on_progress=None) -> None:
    try:
        name = _import(cfg, conn, row, on_progress or (lambda p: None))
        conn.execute("UPDATE imports SET state = 'done', release = ?, finished_at = ?, error = NULL WHERE id = ?",
                     (name, db.now(), row["id"]))
        db.audit(conn, "release.imported", target=name,
                 detail=f"import {row['id']} ({row['source']}) by {row['created_by'] or '?'}")
    except Exception as e:  # noqa: BLE001 - every failure is recorded on the import
        log.warning("import %s failed: %s", row["id"], e)
        conn.execute("UPDATE imports SET state = 'failed', error = ?, finished_at = ? WHERE id = ?",
                     ((str(e) or e.__class__.__name__)[:500], db.now(), row["id"]))
    finally:
        staging_file(cfg, row["id"]).unlink(missing_ok=True)


def _import(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row, on_progress) -> str:
    package = staging_file(cfg, row["id"])
    if row["source"] == "url":
        progress = builder.Progress([("download", "", 1)])
        on_progress(progress)
        progress.start("download")
        _download(cfg, conn, row, package, progress)
    elif not package.is_file() or package.stat().st_size != row["bytes"]:
        raise PackageError("the upload is incomplete")

    with zipfile.ZipFile(package) as z:
        prefix, meta = _read_meta(z)
        name = str(meta.get("release", ""))
        if not catalog.RELEASE_RE.match(name):
            raise PackageError("release.json: invalid release name")
        if (cfg.os_dir / name).exists():
            raise PackageError(f"release {name} already exists")
        files: list[tuple[str, str | None]] = [("release.json", None)]
        if meta.get("profile"):
            files.append((str(meta["profile"]), None))
        for p in meta.get("partitions") or []:
            if not catalog.FILE_RE.match(str(p.get("file", ""))) or not catalog.SHA_RE.match(str(p.get("sha256", ""))):
                raise PackageError(f"release.json: invalid partition entry {p.get('name')!r}")
            files.append((p["file"], p["sha256"]))
        infos = {}
        for f, _ in files:
            if not catalog.FILE_RE.match(f):
                raise PackageError(f"release.json: invalid file name {f!r}")
            try:
                infos[f] = z.getinfo(prefix + f)
            except KeyError:
                raise PackageError(f"{f} is missing from the package") from None
        need = sum(i.file_size for i in infos.values())
        cfg.os_dir.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(cfg.os_dir).free
        if free < need + SPACE_MARGIN:
            raise PackageError(f"not enough space: the release needs {need // 2**20} MB, {free // 2**20} MB are free")

        progress = builder.Progress([("extract", f, infos[f].file_size) for f, _ in files])
        on_progress(progress)
        work = cfg.os_dir / f".import-{row['id']}"
        shutil.rmtree(work, ignore_errors=True)
        target = work / name
        target.mkdir(parents=True)
        try:
            hashes = {}
            for f, want in files:
                progress.start("extract", f)
                advance = progress.bytes(infos[f].file_size)
                h = hashlib.sha256()
                with z.open(infos[f]) as src, open(target / f, "wb") as dst:
                    while chunk := src.read(READ):
                        h.update(chunk)
                        dst.write(chunk)
                        advance(len(chunk))
                if want and h.hexdigest() != want:
                    raise PackageError(f"{f}: SHA-256 differs from release.json")
                hashes[f] = h.hexdigest()
            try:
                rel = catalog._load_release(target)           # the same checks as a copied folder
            except catalog.CatalogError as e:
                raise PackageError(f"release.json: {e}") from None
            if rel.problem:
                raise PackageError(rel.problem)
            os.rename(target, cfg.os_dir / name)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        progress.finish()
    _remember_hashes(cfg, cfg.os_dir / name, {f: hashes[f] for f, want in files if want})
    return name


def _read_meta(z: zipfile.ZipFile) -> tuple[str, dict]:
    """release.json at the root of the package, or in its only top folder."""
    names = [n for n in z.namelist() if not n.endswith("/")]
    for n in names:
        p = PurePosixPath(n)
        if p.is_absolute() or ".." in p.parts:
            raise PackageError("the package has unsafe paths")
    if "release.json" in names:
        prefix = ""
    else:
        tops = {PurePosixPath(n).parts[0] for n in names}
        if len(tops) != 1 or f"{next(iter(tops))}/release.json" not in names:
            raise PackageError("release.json is missing from the package")
        prefix = next(iter(tops)) + "/"
    try:
        meta = json.loads(z.read(prefix + "release.json"))
    except (ValueError, KeyError) as e:
        raise PackageError(f"release.json: {e}") from None
    if not isinstance(meta, dict):
        raise PackageError("release.json: not an object")
    return prefix, meta


def _download(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row, out: Path, progress) -> None:
    cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(row["url"], headers={"User-Agent": "LVS-Citadel"})
    h = hashlib.sha256()
    try:
        r = urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT, context=ssl.create_default_context())
    except OSError as e:
        raise PackageError(f"download failed: {getattr(e, 'reason', e)}") from None
    with r, open(out, "wb") as f:
        size = int(r.headers.get("Content-Length") or 0)
        if size > PACKAGE_MAX:
            raise PackageError("the package is too large")
        if size:
            conn.execute("UPDATE imports SET bytes = ? WHERE id = ?", (size, row["id"]))
        advance = progress.bytes(size or 2**30)
        got = 0
        while chunk := r.read(READ):
            got += len(chunk)
            if got > PACKAGE_MAX:
                raise PackageError("the package is too large")
            h.update(chunk)
            f.write(chunk)
            advance(len(chunk))
    conn.execute("UPDATE imports SET received = ?, bytes = ? WHERE id = ?", (got, got, row["id"]))
    if row["expect_sha256"] and h.hexdigest() != row["expect_sha256"]:
        raise PackageError("the downloaded package's SHA-256 differs from the one given")


def _remember_hashes(cfg: Config, folder: Path, hashes: dict) -> None:
    cache_file = cfg.builds_dir / "hash-cache.json"
    cache = builder._hash_cache(cfg)
    for f, digest in hashes.items():
        p = folder / f
        st = p.stat()
        cache[str(p.resolve())] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}
    cfg.builds_dir.mkdir(parents=True, exist_ok=True)
    tmp = cache_file.with_name(cache_file.name + ".tmp")
    tmp.write_text(json.dumps(cache, indent=1))
    os.replace(tmp, cache_file)


# --- uploads (web side) -----------------------------------------------------------------

def start_upload(cfg: Config, conn: sqlite3.Connection, filename: str, size: int, username: str) -> int:
    cur = conn.execute("INSERT INTO imports (source, filename, bytes, created_at, created_by) VALUES "
                       "('upload', ?, ?, ?, ?)", (filename[:200], size, db.now(), username))
    new_id = int(cur.lastrowid or 0)
    cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    staging_file(cfg, new_id).write_bytes(b"")
    return new_id


def resumable(conn: sqlite3.Connection, filename: str, size: int) -> sqlite3.Row | None:
    """An unfinished upload of the same file, to continue instead of starting again."""
    return conn.execute("SELECT * FROM imports WHERE state = 'uploading' AND filename = ? AND bytes = ? "
                        "ORDER BY id DESC LIMIT 1", (filename[:200], size)).fetchone()


def received(cfg: Config, import_id: int) -> int:
    f = staging_file(cfg, import_id)
    return f.stat().st_size if f.is_file() else 0
