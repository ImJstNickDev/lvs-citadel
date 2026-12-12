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
import io
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from citadel import db, licenses
from citadel.config import Config
from citadel.imaging import apk, catalog, ext4, pdeflate, sparse, wallpaper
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


log = logging.getLogger("citadel.builder")


class Progress:
    """What a running build is doing, for its page: the phase, its detail (a partition) and the
    overall fraction. The plan is a list of (phase, weight); weights are relative work, in
    "bytes read" equivalents, so that the fraction moves at a steady pace and gives an ETA."""

    def __init__(self, plan: list[tuple[str, str, float]]):
        self.plan = [(name, detail, max(float(w), 1.0)) for name, detail, w in plan]
        self.total = sum(w for _, _, w in self.plan) or 1.0
        self.index, self.part, self.done = -1, 0.0, 0.0
        self.started = time.time()
        self.phase_started = self.started
        self.lock = threading.Lock()
        self.ahead: dict[str, float] = {}

    def start(self, name: str, detail: str = "") -> None:
        """Moves to the next phase of the plan called name (and detail)."""
        with self.lock:
            now = time.time()
            if self.index >= 0:
                n, d, w = self.plan[self.index]
                self.done += w
                log.info("build phase %s%s: %.1f s", n, f" {d}" if d else "", now - self.phase_started)
            nxt = next(i for i in range(self.index + 1, len(self.plan))
                       if self.plan[i][0] == name and (not detail or self.plan[i][1] == detail))
            for i in range(self.index + 1, nxt):        # skipped phases count as done
                self.done += self.plan[i][2]
            self.index, self.part, self.phase_started = nxt, min(1.0, self.ahead.pop(name, 0.0)), now

    def bytes(self, total: int):
        """A callback for on_bytes(n) that fills the current phase over total bytes."""
        total = max(total, 1)

        def cb(n: int) -> None:
            with self.lock:
                self.part = min(1.0, self.part + n / total)
        return cb

    def bytes_for(self, name: str, total: int):
        """Like bytes(), for work that runs ahead of its own phase (on another thread): what is
        done before the phase starts counts once it does."""
        total = max(total, 1)

        def cb(n: int) -> None:
            with self.lock:
                if 0 <= self.index < len(self.plan) and self.plan[self.index][0] == name:
                    self.part = min(1.0, self.part + n / total)
                else:
                    self.ahead[name] = self.ahead.get(name, 0.0) + n / total
        return cb

    def finish(self) -> None:
        with self.lock:
            if self.index >= 0:
                n, d, _ = self.plan[self.index]
                log.info("build phase %s%s: %.1f s", n, f" {d}" if d else "", time.time() - self.phase_started)
            self.index, self.done, self.part = len(self.plan), self.total, 0.0

    def snapshot(self) -> dict:
        with self.lock:
            if self.index < 0:
                name, detail, frac = "start", "", 0.0
            elif self.index >= len(self.plan):
                name, detail, frac = "done", "", 1.0
            else:
                name, detail, w = self.plan[self.index]
                frac = (self.done + w * self.part) / self.total
            elapsed = time.time() - self.started
            eta = int(elapsed / frac - elapsed) if frac > 0.03 and name != "done" else None
            return {"phase": name, "detail": detail, "fraction": round(min(frac, 1.0), 4),
                    "elapsed": int(elapsed), "eta": eta}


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


def run(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row, on_progress=None) -> None:
    """Runs a claimed build; on_progress(Progress) as soon as its plan is known."""
    try:
        result = (build_base if row["kind"] == "base" else build_license)(cfg, conn, row, on_progress or (lambda p: None))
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

def _hash_cache(cfg: Config) -> dict:
    try:
        return json.loads((cfg.builds_dir / "hash-cache.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _hash_known(cfg: Config, path: Path) -> bool:
    """Is the SHA-256 of this release image already cached (no 4 GB read)?"""
    st = path.stat()
    hit = _hash_cache(cfg).get(str(path.resolve()))
    return bool(hit and hit["size"] == st.st_size and hit["mtime_ns"] == st.st_mtime_ns)


def _hash_cached(cfg: Config, path: Path, on_bytes=None) -> str:
    """SHA-256 of a large release image, cached by size and mtime."""
    st = path.stat()
    hit = _hash_cache(cfg).get(str(path.resolve()))
    if hit and hit["size"] == st.st_size and hit["mtime_ns"] == st.st_mtime_ns:
        return hit["sha256"]
    digest = sparse.sha256_file(path, on_bytes)
    _remember_hash(cfg, path, st, digest)
    return digest


def _remember_hash(cfg: Config, path: Path, st: os.stat_result, digest: str) -> None:
    cache_file = cfg.builds_dir / "hash-cache.json"
    cache = _hash_cache(cfg)
    cache[str(path.resolve())] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}
    cfg.builds_dir.mkdir(parents=True, exist_ok=True)
    tmp = cache_file.with_name(cache_file.name + ".tmp")
    tmp.write_text(json.dumps(cache, indent=1))
    os.replace(tmp, cache_file)


def _check_release(cfg: Config, rel: catalog.Release, partitions: list[catalog.Partition],
                   progress: Progress | None = None) -> None:
    if rel.problem:
        raise BuildError(rel.problem)
    for p in partitions:
        cb = None
        if progress and not _hash_known(cfg, p.path):
            progress.start("verify", p.name)
            cb = progress.bytes(p.bytes)
        if _hash_cached(cfg, p.path, cb) != p.sha256:
            raise BuildError(f"{p.path.name}: SHA-256 differs from release.json")


def _manifest(cfg: Config, payload: dict) -> bytes:
    env = sign(cfg.keys_dir, payload)
    return (json.dumps({**env, "key": b64u(public_spki(cfg.keys_dir))}, indent=1) + "\n").encode()


def _workdir(cfg: Config, build_id: int) -> Path:
    base = cfg.builds_dir / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"build-{build_id}-", dir=base))


class _HashingFile(io.RawIOBase):
    """The archive's file, hashed as it is written. It cannot seek, so zipfile streams: sizes and
    CRC follow each entry (data descriptors, read by any unzip) instead of being written back
    into its header, and the archive's SHA-256 needs no second read of 1.7 GB."""

    def __init__(self, path: Path):
        self.f = open(path, "wb")
        self.h = hashlib.sha256()
        self.pos = 0

    def writable(self) -> bool:
        return True

    def write(self, b) -> int:
        n = self.f.write(b)
        self.h.update(b)
        self.pos += n
        return n

    def tell(self) -> int:
        return self.pos

    def seekable(self) -> bool:
        return False

    def seek(self, *_):
        raise io.UnsupportedOperation("seek")

    def flush(self) -> None:
        self.f.flush()

    def close(self) -> None:
        if not self.closed:
            super().close()                     # flushes first
            self.f.close()


def _publish(cfg: Config, tmp_zip: Path, final: Path, sha256: str) -> dict:
    """Move the finished archive into builds/; `file` is relative to the builds folder."""
    final.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp_zip, final)
    return {"file": str(final.relative_to(cfg.builds_dir)), "bytes": final.stat().st_size, "sha256": sha256}


def _info(name: str) -> zipfile.ZipInfo:
    """Fixed date, deflated (partition images compress well: free space is zeros)."""
    zi = zipfile.ZipInfo(name, (2009, 1, 1, 0, 0, 0))
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = 0o644 << 16
    return zi


# --- base -------------------------------------------------------------------------------

# relative cost of each step, per byte of the partition it reads (measured on the reference
# release, see Progress): hashing is fast, deflating is the slow part of a base archive
VERIFY_COST, DEFLATE_COST = 0.25, 1.0


def build_base(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row, on_progress) -> dict:
    rel = catalog.release(cfg.os_dir, row["release"])
    if rel is None:
        raise BuildError("unknown OS release")
    # no separate verification pass: archiving hashes every partition anyway (one read, not two)
    if rel.problem:
        raise BuildError(rel.problem)
    progress = Progress([("archive", p.name, p.bytes * DEFLATE_COST) for p in rel.partitions])
    on_progress(progress)
    work = _workdir(cfg, row["id"])
    try:
        tmp_zip = work / "base.lvsimg"
        entries = []
        out = _HashingFile(tmp_zip)
        with out, zipfile.ZipFile(out, "w", allowZip64=True) as z, pdeflate.deflating() as deflater:
            for p in rel.partitions:
                name = f"{p.name}.img"
                progress.start("archive", p.name)
                st = p.path.stat()
                digest = deflater.add_file(z, _info(name), p.path, progress.bytes(p.bytes))
                if digest != p.sha256:
                    raise BuildError(f"{p.path.name}: SHA-256 differs from release.json")
                _remember_hash(cfg, p.path, st, p.sha256)      # license builds need not hash it again
                entries.append({"name": p.name, "file": name, "bytes": p.bytes, "sha256": p.sha256})
            payload = {"t": "lvsimg", "v": 1, "kind": "base", "release": rel.name, "device": rel.device,
                       "product": rel.product, "partitions": entries, "created": db.now(),
                       "instance": fingerprint(cfg.keys_dir)}
            z.writestr(_info("manifest.json"), _manifest(cfg, payload))
        progress.finish()
        return _publish(cfg, tmp_zip, cfg.builds_dir / "base" / f"base-{rel.name}.lvsimg", out.h.hexdigest())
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


# a license build's steps, as fractions of the system partition's size (see Progress), measured
# on the reference release (4 GB system, 113 MB delta). With the metadata image: prepare 0.1 s,
# write 0.2 s, delta 0.15 s, archive 0.1 s while the 4 GB hash (~1.0 s) runs alongside. With a
# full copy (no holes): copy 1.6 s without reflinks, write 1.0 s, delta + hash 1.1 s.
OVERLAY = True          # metadata-only image instead of a full copy (tests turn it off to compare)
LICENSE_PLAN = (("prepare", 0.014), ("write", 0.028), ("delta", 0.02), ("archive", 0.014), ("check", 0.003),
                ("hash", 0.08))
LICENSE_PLAN_COPY = (("prepare", 0.03), ("copy", 0.22), ("write", 0.06), ("check", 0.03),
                     ("delta", 0.28), ("archive", 0.14))


def build_license(cfg: Config, conn: sqlite3.Connection, row: sqlite3.Row, on_progress) -> dict:
    rel = catalog.release(cfg.os_dir, row["release"])
    if rel is None:
        raise BuildError("unknown OS release")
    number = row["license"]
    if licenses.get(conn, number) is None:
        raise BuildError("license deleted")
    lid = license_id(number)
    sentinel, apps = _resolve_apps(cfg, json.loads(row["apps"]))
    base = rel.system
    url = licenses.citadel_url(cfg, conn)
    if rel.variant != "dev" and licenses.local_url(url):
        raise BuildError(f"closed release with a local Citadel URL ({url or 'none'}): the tablet could never activate")
    work = _workdir(cfg, row["id"])
    target = work / "system.img"
    copying, hashing, checking, stop = None, None, None, threading.Event()
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="license-check")
    try:
        # the files go into a metadata-only image of the base (a few MB in 20 ms: no 4 GB copy,
        # nothing for the disk to write); where holes are not kept, into a full copy
        overlay = OVERLAY and ext4.metadata_image(base.path, target)
        plan = LICENSE_PLAN if overlay else LICENSE_PLAN_COPY
        progress = Progress(([("verify", "system", base.bytes * VERIFY_COST)] if not _hash_known(cfg, base.path) else [])
                            + [(name, "", base.bytes * w) for name, w in plan])
        on_progress(progress)
        _check_release(cfg, rel, [base], progress)
        if not overlay:     # the copy (instant with reflinks) runs while the files are prepared
            copying = subprocess.Popen(["cp", "--reflink=auto", str(base.path), str(target)],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        progress.start("prepare")
        files: list[ext4.Entry] = [ext4.Entry(SENTINEL_APK, sentinel.path)]
        doc = work / "lvs.json"
        doc.write_text(json.dumps(licenses.document(cfg, conn, number, {"id": row["id"], "release": rel.name}), indent=1) + "\n")
        files.append(ext4.Entry(f"{LVS_ETC}/lvs.json", doc))
        profile = dict(rel.profile or {})
        spec = wallpaper.load(cfg.branding_dir)
        if spec:
            walls, rendering = {}, []
            for kind, name in DEVICE_WALLPAPERS.items():
                if kind in spec:            # rendered on the pool while the libraries are extracted
                    f = work / name
                    rendering.append(pool.submit(lambda f=f, kind=kind: f.write_bytes(
                        wallpaper.render(cfg.branding_dir, spec, kind, lid))))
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
            if cfg.embedded_native_libs and apk.libs_in_place(app.path):
                continue                    # loaded from the APK: no second copy (see Config)
            libs = work / "libs" / app.package
            isa = apk.extract_native_libs(app.path, libs)
            if isa:
                files += [ext4.Entry(f"{home}/lib/{isa}/{f.name}", f) for f in sorted(libs.iterdir())]
        if spec:
            for r in rendering:
                r.result()

        if copying:
            progress.start("copy")
            _, err = copying.communicate()
            if copying.returncode != 0:
                raise BuildError("copying the system image failed: " + err.decode(errors="replace").strip()[-200:])
        target.chmod(0o600)
        progress.start("write")
        ext4.write_files(target, files, work)
        target_hash = hashlib.sha256()
        delta = work / "system.delta.simg"
        if overlay:
            # what changed is known (the blocks the image holds); the new system's 4 GB hash, the
            # one long step left, runs alongside the checks, the delta and the compression
            extents = sparse.data_extents(target)
            hashing = pool.submit(sparse.overlay_hash, base.path, target, extents, target_hash,
                                  progress.bytes_for("hash", base.bytes), stop)
            # fsck and reading the files back only read the image: alongside too
            checking = pool.submit(lambda: (ext4.fsck(target), ext4.verify(target, files)))
            progress.start("delta")
            stats = sparse.make_delta(base.path, target, delta, overlay=extents)
        else:
            progress.start("check")
            ext4.fsck(target)
            ext4.verify(target, files)
            progress.start("delta")
            stats = sparse.make_delta(base.path, target, delta, progress.bytes(base.bytes), target_hash)
            target.unlink()
        progress.start("archive")
        tmp_zip = work / "license.lvsimg"
        out = _HashingFile(tmp_zip)
        z = zipfile.ZipFile(out, "w", allowZip64=True)
        try:
            with pdeflate.deflating() as deflater:
                delta_sha = deflater.add_file(z, _info("system.delta.simg"), delta)
            if hashing:
                progress.start("check")
                checking.result()
                progress.start("hash")
                hashing.result()
            target_sha = target_hash.hexdigest()
            payload = {"t": "lvsimg", "v": 1, "kind": "license", "license": lid, "build": row["id"],
                       "release": rel.name, "device": rel.device, "product": rel.product,
                       "base": {"partition": "system", "sha256": base.sha256, "bytes": base.bytes},
                       "delta": {"file": "system.delta.simg", "bytes": delta.stat().st_size,
                                 "sha256": delta_sha, **stats},
                       "system_sha256": target_sha,
                       "citadel_url": url, "variant": rel.variant,
                       "sentinel": f"{sentinel.version_name} ({sentinel.version_code})",
                       "apps": [{"package": a.package, "version": a.version_name, "code": a.version_code} for a in apps],
                       "created": db.now(), "instance": fingerprint(cfg.keys_dir)}
            z.writestr(_info("manifest.json"), _manifest(cfg, payload))
        finally:
            z.close()
            out.close()
        progress.finish()
        result = _publish(cfg, tmp_zip, cfg.builds_dir / "licenses" / lid / f"{lid}-{row['id']}.lvsimg",
                          out.h.hexdigest())
        result["target_sha256"] = target_sha
        return result
    finally:
        if copying and copying.poll() is None:
            copying.kill()
            copying.wait()
        stop.set()                      # a failed build: the hash stops at its next window
        pool.shutdown(wait=True)
        shutil.rmtree(work, ignore_errors=True)
