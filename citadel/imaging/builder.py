"""Image builds (worker side) and the `.lvsimg` archives.

* **base** build: `base-<release>.lvsimg` holds every partition of an OS release.
* **license** build: copies the release's `system`, writes LVS Sentinel, the signed license
  (`lvs.json`), the device profile, the chosen apps and the device-ID wallpapers with
  debugfs, checks the result, and keeps only a sparse delta against the base:
  `<license>-<build>.lvsimg`. The chosen apps are preinstalled system apps
  (`/product/app/<package>/`, native libraries pre-extracted): nothing is installed on the
  tablet at setup, and updates go to /data as for any system app.

Each archive is a zip with `manifest.json` = {"p": payload, "s": signature, "key": SPKI}
signed by the instance key (payload type `lvsimg`), next to the images it lists.
"""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import zipfile
from pathlib import Path

from citadel import db, licenses
from citadel.config import Config
from citadel.imaging import apk, catalog, ext4, sparse, wallpaper
from citadel.instance_keys import fingerprint, public_spki, sign
from citadel.protocol import b64u, license_id

SENTINEL_APK = "/system/system_ext/priv-app/LvsSentinel/LvsSentinel.apk"
LVS_ETC = "/system/product/etc/lvs"
APP_DIR = "/system/product/app"
MEDIA_DIR = "/system/product/media/lvs"
DEVICE_WALLPAPERS = {"home": "wallpaper.png", "lock": "lockscreen.png"}
DEVICE_MEDIA = "/product/media/lvs"          # the same folder as seen on the running device


class BuildError(RuntimeError):
    pass


# --- queue ------------------------------------------------------------------------------

def queue(conn: sqlite3.Connection, kind: str, release: str, username: str,
          license_number: int | None = None, apps: list[str] | None = None) -> int:
    cur = conn.execute(
        "INSERT INTO builds (kind, license, release, apps, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?)",
        (kind, license_number, release, json.dumps(apps or []), db.now(), username))
    return cur.lastrowid


def claim_next(conn: sqlite3.Connection) -> sqlite3.Row | None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM builds WHERE state = 'queued' ORDER BY id LIMIT 1").fetchone()
        if row:
            conn.execute("UPDATE builds SET state = 'running', started_at = ? WHERE id = ?", (db.now(), row["id"]))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return row


def fail_interrupted(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE builds SET state = 'failed', error = 'interrupted (worker restarted)', finished_at = ? "
                 "WHERE state = 'running'", (db.now(),))


def run(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    try:
        result = (build_base if row["kind"] == "base" else build_license)(cfg, conn, row)
        conn.execute("UPDATE builds SET state = 'done', finished_at = ?, file = ?, bytes = ?, sha256 = ?, "
                     "target_sha256 = ?, error = NULL WHERE id = ?",
                     (db.now(), result["file"], result["bytes"], result["sha256"], result.get("target_sha256"), row["id"]))
        db.audit(conn, "image.built", target=license_id(row["license"]) if row["license"] else row["release"],
                 detail=f"build {row['id']}")
    except Exception as e:  # noqa: BLE001 - every failure is recorded on the build
        conn.execute("UPDATE builds SET state = 'failed', finished_at = ?, error = ? WHERE id = ?",
                     (db.now(), (str(e) or e.__class__.__name__)[:500], row["id"]))
        db.audit(conn, "image.failed", target=license_id(row["license"]) if row["license"] else row["release"],
                 detail=f"build {row['id']}: {str(e)[:200]}")


# --- helpers ----------------------------------------------------------------------------

def _hash_cached(cfg: Config, path: Path) -> str:
    """SHA-256 of a large release image, cached by size and mtime."""
    cache_file = cfg.builds_dir / "hash-cache.json"
    try:
        cache = json.loads(cache_file.read_text())
    except (OSError, json.JSONDecodeError):
        cache = {}
    st = path.stat()
    key = str(path.resolve())
    hit = cache.get(key)
    if hit and hit["size"] == st.st_size and hit["mtime_ns"] == st.st_mtime_ns:
        return hit["sha256"]
    digest = sparse.sha256_file(path)
    cache[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}
    cfg.builds_dir.mkdir(parents=True, exist_ok=True)
    tmp = cache_file.with_name(cache_file.name + ".tmp")
    tmp.write_text(json.dumps(cache, indent=1))
    os.replace(tmp, cache_file)
    return digest


def _check_release(cfg: Config, rel: catalog.Release, partitions: list[catalog.Partition]) -> None:
    if rel.problem:
        raise BuildError(rel.problem)
    for p in partitions:
        if _hash_cached(cfg, p.path) != p.sha256:
            raise BuildError(f"{p.path.name}: SHA-256 differs from release.json")


def _manifest(cfg: Config, payload: dict) -> bytes:
    env = sign(cfg.keys_dir, payload)
    return (json.dumps({**env, "key": b64u(public_spki(cfg.keys_dir))}, indent=1) + "\n").encode()


def _workdir(cfg: Config, build_id: int) -> Path:
    base = cfg.builds_dir / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"build-{build_id}-", dir=base))


def _publish(cfg: Config, tmp_zip: Path, final: Path) -> dict:
    """Move the finished archive into builds/; `file` is relative to the builds folder."""
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp_zip, final)
    return {"file": str(final.relative_to(cfg.builds_dir)), "bytes": final.stat().st_size,
            "sha256": sparse.sha256_file(final)}


def _info(name: str) -> zipfile.ZipInfo:
    """Fixed date, deflated (partition images compress well: free space is zeros)."""
    zi = zipfile.ZipInfo(name, (2009, 1, 1, 0, 0, 0))
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    return zi


# --- base -------------------------------------------------------------------------------

def build_base(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    rel = catalog.release(cfg.os_dir, row["release"])
    if rel is None:
        raise BuildError("unknown OS release")
    _check_release(cfg, rel, list(rel.partitions))
    work = _workdir(cfg, row["id"])
    try:
        tmp_zip = work / "base.lvsimg"
        entries = []
        with zipfile.ZipFile(tmp_zip, "w", allowZip64=True) as z:
            for p in rel.partitions:
                name = f"{p.name}.img"
                digest = hashlib.sha256()
                with open(p.path, "rb") as src, z.open(_info(name), "w", force_zip64=True) as dst:
                    while chunk := src.read(sparse.WINDOW):
                        digest.update(chunk)
                        dst.write(chunk)
                if digest.hexdigest() != p.sha256:
                    raise BuildError(f"{p.path.name} changed while archiving")
                entries.append({"name": p.name, "file": name, "bytes": p.bytes, "sha256": p.sha256})
            payload = {"t": "lvsimg", "v": 1, "kind": "base", "release": rel.name, "device": rel.device,
                       "product": rel.product, "partitions": entries, "created": db.now(),
                       "instance": fingerprint(cfg.keys_dir)}
            z.writestr(_info("manifest.json"), _manifest(cfg, payload))
        return _publish(cfg, tmp_zip, cfg.builds_dir / "base" / f"base-{rel.name}.lvsimg")
    finally:
        shutil.rmtree(work, ignore_errors=True)


# --- license ----------------------------------------------------------------------------

def _resolve_apps(cfg: Config, refs: list[str]) -> tuple[catalog.App, list[catalog.App]]:
    sentinel, others = None, []
    for ref in refs:
        app = catalog.find(cfg.apps_dir, ref)
        if app is None:
            raise BuildError(f"app {ref} is no longer in the catalogue")
        if app.package == catalog.SENTINEL:
            sentinel = app
        else:
            others.append(app)
    if sentinel is None:
        raise BuildError("LVS Sentinel is missing")
    if len({a.package for a in others}) != len(others):
        raise BuildError("an app was chosen twice")
    return sentinel, others


def build_license(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    rel = catalog.release(cfg.os_dir, row["release"])
    if rel is None:
        raise BuildError("unknown OS release")
    number = row["license"]
    if licenses.get(conn, number) is None:
        raise BuildError("license deleted")
    lid = license_id(number)
    sentinel, apps = _resolve_apps(cfg, json.loads(row["apps"]))
    base = rel.system
    _check_release(cfg, rel, [base])
    url = licenses.citadel_url(cfg, conn)
    if rel.variant != "dev" and licenses.local_url(url):
        raise BuildError(f"closed release with a local Citadel URL ({url or 'none'}): the tablet could never activate")
    work = _workdir(cfg, row["id"])
    try:
        files: list[ext4.Entry] = [ext4.Entry(SENTINEL_APK, sentinel.path)]
        doc = work / "lvs.json"
        doc.write_text(json.dumps(licenses.document(cfg, conn, number), indent=1) + "\n")
        files.append(ext4.Entry(f"{LVS_ETC}/lvs.json", doc))
        profile = dict(rel.profile or {})
        spec = wallpaper.load(cfg.branding_dir)
        if spec:
            walls = {}
            for kind, name in DEVICE_WALLPAPERS.items():
                if kind in spec:
                    f = work / name
                    f.write_bytes(wallpaper.render(cfg.branding_dir, spec, kind, lid))
                    files.append(ext4.Entry(f"{MEDIA_DIR}/{name}", f))
                    walls[kind] = f"{DEVICE_MEDIA}/{name}"
            profile["wallpaper"] = walls
        if profile:
            pf = work / "profile.json"
            pf.write_text(json.dumps(profile, indent=1, sort_keys=True) + "\n")
            files.append(ext4.Entry(f"{LVS_ETC}/profile.json", pf))
        for app in apps:
            home = f"{APP_DIR}/{app.package}"
            files.append(ext4.Entry(f"{home}/{app.package}.apk", app.path))
            libs = work / "libs" / app.package
            isa = apk.extract_native_libs(app.path, libs)
            if isa:
                files += [ext4.Entry(f"{home}/lib/{isa}/{f.name}", f) for f in sorted(libs.iterdir())]

        target = work / "system.img"
        subprocess.run(["cp", "--reflink=auto", str(base.path), str(target)], check=True)
        target.chmod(0o600)
        ext4.write_files(target, files, work)
        ext4.fsck(target)
        ext4.verify(target, files)
        target_sha = sparse.sha256_file(target)
        delta = work / "system.delta.simg"
        stats = sparse.make_delta(base.path, target, delta)
        target.unlink()

        payload = {"t": "lvsimg", "v": 1, "kind": "license", "license": lid, "build": row["id"],
                   "release": rel.name, "device": rel.device, "product": rel.product,
                   "base": {"partition": "system", "sha256": base.sha256, "bytes": base.bytes},
                   "delta": {"file": "system.delta.simg", "bytes": delta.stat().st_size,
                             "sha256": sparse.sha256_file(delta), **stats},
                   "system_sha256": target_sha,
                   "citadel_url": url, "variant": rel.variant,
                   "sentinel": f"{sentinel.version_name} ({sentinel.version_code})",
                   "apps": [{"package": a.package, "version": a.version_name, "code": a.version_code} for a in apps],
                   "created": db.now(), "instance": fingerprint(cfg.keys_dir)}
        tmp_zip = work / "license.lvsimg"
        with zipfile.ZipFile(tmp_zip, "w", allowZip64=True) as z:
            with open(delta, "rb") as src, z.open(_info("system.delta.simg"), "w", force_zip64=True) as dst:
                shutil.copyfileobj(src, dst, sparse.WINDOW)
            z.writestr(_info("manifest.json"), _manifest(cfg, payload))
        result = _publish(cfg, tmp_zip, cfg.builds_dir / "licenses" / lid / f"{lid}-{row['id']}.lvsimg")
        result["target_sha256"] = target_sha
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)
