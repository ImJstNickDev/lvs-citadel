import hashlib
import json
import os
import shutil
import subprocess
import zipfile
import zlib
from pathlib import Path

import pytest
from PIL import Image

from citadel import __version__, db
from citadel.imaging import apk, builder, catalog, ext4, sparse, wallpaper
from citadel.protocol import unb64u
from tests.apkfactory import apk as make_apk
from tests.conftest import csrf_of
from tests.test_licenses import new_license

needs_e2fs = pytest.mark.skipif(not (shutil.which("debugfs") and shutil.which("mke2fs")), reason="e2fsprogs missing")


def make_ext4(path: Path, size_mb: int = 16, props: str = "ro.example=1\n") -> None:
    root = path.parent / "root"
    for d in ("system/product/etc", "system/product/media", "system/system_ext/priv-app", "system/etc"):
        (root / d).mkdir(parents=True, exist_ok=True)
    (root / "system/product/etc/build.prop").write_text(props)
    env = {**os.environ, "E2FSPROGS_FAKE_TIME": ext4.FAKE_TIME}
    subprocess.run(["mke2fs", "-q", "-t", "ext4", "-b", "4096", "-U", "clear",
                    "-E", "hash_seed=00000000-0000-0000-0000-000000000000",
                    "-d", str(root), str(path), f"{size_mb}M"], check=True, env=env)
    shutil.rmtree(root)


# --- units ----------------------------------------------------------------------------

def test_apk_manifest(tmp_path):
    f = tmp_path / "a.apk"
    f.write_bytes(make_apk("org.example.app", 42, "4.2"))
    assert apk.read(f) == apk.ApkInfo("org.example.app", 42, "4.2")
    bad = tmp_path / "bad.apk"
    bad.write_bytes(b"not a zip")
    with pytest.raises(apk.ApkError):
        apk.read(bad)


def test_sparse_delta_roundtrip(tmp_path):
    base = bytearray(os.urandom(4096 * 64))
    target = bytearray(base)
    target[4096 * 3:4096 * 5] = os.urandom(8192)            # RAW run
    target[4096 * 10:4096 * 13] = b"\xab\xcd\xef\x01" * 3072  # FILL run
    target[-1] ^= 0xFF                                         # last block
    (tmp_path / "base").write_bytes(base)
    (tmp_path / "target").write_bytes(target)
    stats = sparse.make_delta(tmp_path / "base", tmp_path / "target", tmp_path / "delta")
    assert stats["changed_blocks"] == 6 and stats["raw_blocks"] == 3
    shutil.copyfile(tmp_path / "base", tmp_path / "out")
    sparse.apply_delta(tmp_path / "out", tmp_path / "delta")
    assert (tmp_path / "out").read_bytes() == bytes(target)
    (tmp_path / "delta").write_bytes((tmp_path / "delta").read_bytes()[:-10])
    with pytest.raises(sparse.SparseError):
        list(sparse.chunks(tmp_path / "delta"))


@needs_e2fs
def test_ext4_write_is_checked_and_reproducible(tmp_path):
    make_ext4(tmp_path / "base.img")
    payload = tmp_path / "payload.bin"
    payload.write_bytes(os.urandom(50_000))
    entries = [ext4.Entry("/system/product/app/x/x.apk", payload),
               ext4.Entry("/system/product/etc/build.prop", payload)]       # replaces an existing file
    hashes = []
    for name in ("a.img", "b.img"):
        img = tmp_path / name
        shutil.copyfile(tmp_path / "base.img", img)
        work = tmp_path / f"w-{name}"
        work.mkdir()
        ext4.write_files(img, entries, work)
        ext4.fsck(img)
        ext4.verify(img, entries)
        hashes.append(sparse.sha256_file(img))
    assert hashes[0] == hashes[1]
    assert ext4.read(tmp_path / "a.img", "/system/product/app/x/x.apk") == payload.read_bytes()
    with pytest.raises(ext4.Ext4Error):
        ext4.write_files(tmp_path / "a.img", [ext4.Entry("/system/bad name", payload)], tmp_path)


@needs_e2fs
def test_ext4_remove(tmp_path):
    make_ext4(tmp_path / "base.img")
    img = tmp_path / "a.img"
    shutil.copyfile(tmp_path / "base.img", img)
    payload = tmp_path / "payload.bin"
    payload.write_bytes(b"x" * 1000)
    work = tmp_path / "w"
    work.mkdir()
    tree = ["/system/priv-app/Old/Old.apk", "/system/priv-app/Old/oat/arm64/Old.odex",
            "/system/etc/permissions/old.xml", "/system/etc/permissions/keep.xml"]
    ext4.write_files(img, [ext4.Entry(p, payload) for p in tree], work)
    ext4.remove(img, ["/system/priv-app/Old", "/system/etc/permissions/old.xml"])
    ext4.fsck(img)
    assert not ext4.exists(img, "/system/priv-app/Old")
    assert not ext4.exists(img, "/system/etc/permissions/old.xml")
    assert ext4.read(img, "/system/etc/permissions/keep.xml") == payload.read_bytes()
    with pytest.raises(ext4.Ext4Error):
        ext4.remove(img, ["/system/priv-app/Old"])                     # already gone
    with pytest.raises(ext4.Ext4Error):
        ext4.remove(img, ["/system/etc"])                             # top-level folders are refused


def test_extract_native_libs(tmp_path):
    f = tmp_path / "a.apk"
    f.write_bytes(make_apk("org.example.app", 1, files={
        "lib/arm64-v8a/libapp.so": b"64", "lib/armeabi-v7a/libapp.so": b"32", "lib/x86_64/libapp.so": b"x"}))
    assert apk.extract_native_libs(f, tmp_path / "libs") == "arm64"
    assert [p.name for p in (tmp_path / "libs").iterdir()] == ["libapp.so"]
    assert (tmp_path / "libs" / "libapp.so").read_bytes() == b"64"
    f.write_bytes(make_apk("org.example.app", 1, files={"lib/armeabi-v7a/libold.so": b"32"}))
    assert apk.extract_native_libs(f, tmp_path / "libs32") == "arm"
    f.write_bytes(make_apk("org.example.app", 1))
    assert apk.extract_native_libs(f, tmp_path / "none") is None and not (tmp_path / "none").exists()


def test_libs_in_place(tmp_path):
    f = tmp_path / "a.apk"
    so = {"lib/arm64-v8a/libapp.so": b"64" * 5000, "lib/arm64-v8a/libb.so": b"b" * 10, "lib/armeabi-v7a/libapp.so": b"32"}
    f.write_bytes(make_apk("org.example.app", 1, extract_libs=False, stored=so))
    assert apk.read(f).package == "org.example.app"            # the extra element does not disturb
    assert apk.libs_in_place(f) == "arm64"
    with zipfile.ZipFile(f) as z:                               # and the libraries really are aligned
        for i in z.infolist():
            if i.filename.endswith(".so"):
                assert z.read(i) == so[i.filename]
    # any condition missing: extracted as before
    f.write_bytes(make_apk("org.example.app", 1, extract_libs=True, stored=so))
    assert apk.libs_in_place(f) is None
    f.write_bytes(make_apk("org.example.app", 1, stored=so))                   # no attribute: extracted
    assert apk.libs_in_place(f) is None
    f.write_bytes(make_apk("org.example.app", 1, extract_libs=False, files=so))    # compressed
    assert apk.libs_in_place(f) is None
    f.write_bytes(make_apk("org.example.app", 1, extract_libs=False, stored=so, align=4))   # not page-aligned
    assert apk.libs_in_place(f) is None
    f.write_bytes(make_apk("org.example.app", 1, extract_libs=False))         # no libraries
    assert apk.libs_in_place(f) is None


def test_wallpaper_render(tmp_path):
    Image.new("RGB", (320, 200), (0, 0, 0)).save(tmp_path / "home.png")
    (tmp_path / "branding.json").write_text(json.dumps({"v": 1, "home": {
        "template": "home.png", "text": "#{license}", "x": 160, "y": 100, "size": 20, "fill": [255, 255, 255],
        "tracking": 2, "align": "center"}}))
    spec = wallpaper.load(tmp_path)
    a = wallpaper.render(tmp_path, spec, "home", "0001")
    b = wallpaper.render(tmp_path, spec, "home", "0002")
    assert a != b and a == wallpaper.render(tmp_path, spec, "home", "0001")
    (tmp_path / "branding.json").write_text(json.dumps({"v": 1, "home": {"template": "missing.png"}}))
    with pytest.raises(wallpaper.BrandingError):
        wallpaper.load(tmp_path)


# --- end to end -----------------------------------------------------------------------

def add_release(cfg, name="2026.12.1", variant=None):
    d = cfg.os_dir / name
    d.mkdir(parents=True)
    make_ext4(d / "system.img", props="ro.example=1\n" + (f"ro.lvs.variant={variant}\n" if variant else ""))
    (d / "vbmeta.img").write_bytes(b"\x01" * 4096)
    (d / "profile.json").write_text(json.dumps({"v": 1, "device_name": "LVS Tablet {license}"}))
    parts = [{"name": n, "file": f"{n}.img", "sha256": sparse.sha256_file(d / f"{n}.img")} for n in ("vbmeta", "system")]
    (d / "release.json").write_text(json.dumps({"v": 1, "release": name, "device": "TB-8505F",
                                                "product": "akita_row_wifi", "profile": "profile.json",
                                                "partitions": parts}))
    return d


def add_branding(cfg) -> None:
    d = cfg.branding_dir
    d.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 200)).save(d / "home.png")
    (d / "branding.json").write_text(json.dumps({"v": 1, "home": {
        "template": "home.png", "text": "#{license}", "x": 10, "y": 10, "size": 12}}))


def upload(c, data: bytes, name="app.apk"):
    csrf = csrf_of(c.get("/apps").text)
    return c.post("/apps", data={"csrf": csrf}, files={"apk": (name, data, "application/vnd.android.package-archive")})


def run_worker(cfg):
    conn = db.connect(cfg.db_path)
    try:
        while (row := builder.claim_next(conn)) is not None:
            builder.run(cfg, conn, row)
        return conn.execute("SELECT * FROM builds ORDER BY id DESC").fetchall()
    finally:
        conn.close()


def manifest_of(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        env = json.loads(z.read("manifest.json"))
    return json.loads(unb64u(env["p"]))


@needs_e2fs
def test_license_image_end_to_end(cfg, owner_client, tmp_path):
    c = owner_client
    number = new_license(c)
    rel = add_release(cfg)
    add_branding(cfg)

    assert "LVS Sentinel" in c.get(f"/licenses/{number}").text       # asks for Sentinel first
    assert upload(c, b"junk").headers["location"] == "/apps?error=app.invalid"
    assert upload(c, make_apk(catalog.SENTINEL, 20, "0.2.0")).headers["location"] == "/apps?notice=app.added"
    assert upload(c, make_apk(catalog.SENTINEL, 20, "0.2.0")).headers["location"] == "/apps?error=app.duplicate"
    upload(c, make_apk("org.example.kiosk", 5, "5.0", os.urandom(20_000),
                       files={"lib/arm64-v8a/libkiosk.so": b"\x7fELF-64", "lib/armeabi-v7a/libkiosk.so": b"\x7fELF"}))
    upload(c, make_apk("org.example.other", 1, "1.0"))
    assert "org.example.kiosk" in c.get("/apps").text

    csrf = csrf_of(c.get(f"/licenses/{number}").text)
    r = c.post(f"/licenses/{number}/builds", data={"csrf": csrf, "release": rel.name, "app": ["org.example.kiosk"]})
    assert r.status_code == 303 and "image.queued" in r.headers["location"]
    page = c.get(f"/licenses/{number}").text
    assert "data-build-live" in page and 'http-equiv="refresh"' not in page
    queued = c.get("/builds/1/state").json()
    assert queued["state"] == "queued" and queued["ahead"] == 0 and "starts next" in queued["label"]
    build = run_worker(cfg)[0]
    assert build["state"] == "done", build["error"]

    archive = cfg.builds_dir / build["file"]
    assert build["sha256"] == sparse.sha256_file(archive) and build["bytes"] == archive.stat().st_size
    m = manifest_of(archive)
    assert m["kind"] == "license" and m["license"] == "0001" and m["release"] == rel.name
    assert [a["package"] for a in m["apps"]] == ["org.example.kiosk"]
    # base + delta reproduces the announced system image, which holds every file
    out = tmp_path / "flashed.img"
    shutil.copyfile(rel / "system.img", out)
    with zipfile.ZipFile(archive) as z:
        (tmp_path / "delta").write_bytes(z.read("system.delta.simg"))
    sparse.apply_delta(out, tmp_path / "delta")
    assert sparse.sha256_file(out) == m["system_sha256"] == build["target_sha256"]
    ext4.fsck(out)
    doc = json.loads(ext4.read(out, "/system/product/etc/lvs/lvs.json"))
    signed = json.loads(unb64u(doc["license"]["p"]))
    assert signed["license"] == "0001"
    assert signed["image"] == {"id": build["id"], "release": build["release"]}     # reported back by Sentinel
    profile = json.loads(ext4.read(out, "/system/product/etc/lvs/profile.json"))
    assert profile["device_name"] == "LVS Tablet {license}"
    assert profile["wallpaper"] == {"home": "/product/media/lvs/wallpaper.png"}
    assert ext4.read(out, "/system/product/media/lvs/wallpaper.png").startswith(b"\x89PNG")
    assert ext4.read(out, "/system/system_ext/priv-app/LvsSentinel/LvsSentinel.apk")[:2] == b"PK"
    # chosen apps are preinstalled system apps, native libraries pre-extracted for the best ABI
    assert ext4.read(out, "/system/product/app/org.example.kiosk/org.example.kiosk.apk")[:2] == b"PK"
    assert ext4.read(out, "/system/product/app/org.example.kiosk/lib/arm64/libkiosk.so") == b"\x7fELF-64"
    assert not ext4.exists(out, "/system/product/app/org.example.kiosk/lib/arm")
    assert not ext4.exists(out, "/system/product/app/org.example.other")

    r = c.get(f"/builds/{build['id']}/download")
    assert r.status_code == 200 and r.content == archive.read_bytes()
    csrf = csrf_of(c.get(f"/licenses/{number}").text)
    assert c.post(f"/builds/{build['id']}/delete", data={"csrf": csrf}).status_code == 303
    assert not archive.exists() and c.get(f"/builds/{build['id']}/download").status_code == 404


@needs_e2fs
def test_base_archive_and_failures(cfg, owner_client):
    c = owner_client
    rel = add_release(cfg)
    csrf = csrf_of(c.get("/images").text)
    assert c.post(f"/images/{rel.name}/base", data={"csrf": csrf}).status_code == 303
    build = run_worker(cfg)[0]
    assert build["state"] == "done", build["error"]
    m = manifest_of(cfg.builds_dir / build["file"])
    assert [p["name"] for p in m["partitions"]] == ["vbmeta", "system"]
    with zipfile.ZipFile(cfg.builds_dir / build["file"]) as z:
        assert z.read("vbmeta.img") == (rel / "vbmeta.img").read_bytes()

    # a release whose image no longer matches release.json is refused
    with open(rel / "vbmeta.img", "r+b") as f:
        f.write(b"\x02")
    c.post(f"/images/{rel.name}/base", data={"csrf": csrf})
    build = run_worker(cfg)[0]
    assert build["state"] == "failed" and "differs" in build["error"]
    assert rel.name in c.get("/images").text

    # a license build without Sentinel in the catalogue is not queued
    number = new_license(c)
    csrf = csrf_of(c.get(f"/licenses/{number}").text)
    r = c.post(f"/licenses/{number}/builds", data={"csrf": csrf, "release": rel.name})
    assert r.headers["location"].endswith("error=image.no_sentinel")


def test_paths_need_login(client):
    for path in ("/images", "/apps", "/builds/1/download", "/branding/home.png"):
        assert client.get(path).status_code in (303, 401, 403)


def test_local_url():
    from citadel.licenses import local_url
    for url in ("", "http://127.0.0.1:18080", "http://localhost:8000", "https://localhost", "http://[::1]:80",
                "http://127.1.2.3", "not a url"):
        assert local_url(url), url
    for url in ("https://citadel.example.org", "http://testserver", "https://10.0.0.5:8443"):
        assert not local_url(url), url


@needs_e2fs
def test_closed_release_needs_a_reachable_url(cfg, owner_client):
    """A closed release (adb off) with a Citadel on this machine could never activate: refused when
    queued and when built; a development release can use it. The image records the URL it carries."""
    c = owner_client
    number = new_license(c)
    closed, dev = add_release(cfg, "2026.12.1", "closed"), add_release(cfg, "2026.12.2", "dev")
    old = add_release(cfg, "2026.12.0")                     # no ro.lvs.variant: counts as closed
    assert catalog.release(cfg.os_dir, closed.name).variant == "closed"
    assert catalog.release(cfg.os_dir, dev.name).variant == "dev"
    assert catalog.release(cfg.os_dir, old.name).variant == "closed"
    upload(c, make_apk(catalog.SENTINEL, 20, "0.2.0"))
    page = c.get(f"/licenses/{number}").text
    assert "data-local-url" not in page and "2026.12.2 · development" in page
    c.post(f"/licenses/{number}/builds", data={"csrf": csrf_of(page), "release": closed.name})
    assert run_worker(cfg)[0]["state"] == "done"            # public URL: fine

    conn = db.connect(cfg.db_path)
    db.set_setting(conn, "public_url", "http://127.0.0.1:18080")
    conn.close()
    page = c.get(f"/licenses/{number}").text
    assert "data-local-url" in page and "http://127.0.0.1:18080" in page
    assert "data-install-stuck" in page                       # that image can no longer activate a new tablet
    csrf = csrf_of(page)
    for rel in (closed, old):
        r = c.post(f"/licenses/{number}/builds", data={"csrf": csrf, "release": rel.name})
        assert r.headers["location"].endswith("error=image.local_url")
    r = c.post(f"/licenses/{number}/builds", data={"csrf": csrf, "release": dev.name})
    assert "image.queued" in r.headers["location"]
    build = run_worker(cfg)[0]
    assert build["state"] == "done", build["error"]
    m = manifest_of(cfg.builds_dir / build["file"])
    assert m["citadel_url"] == "http://127.0.0.1:18080" and m["variant"] == "dev"

    # queued while the URL was public, built after it changed: the worker refuses too
    conn = db.connect(cfg.db_path)
    builder.queue(conn, "license", closed.name, "owner", number, [f"{catalog.SENTINEL}:20"])
    conn.close()
    build = run_worker(cfg)[0]
    assert build["state"] == "failed" and build["error"].startswith("closed release with a local Citadel URL")
    assert "Set the public URL under Administration" in c.get(f"/licenses/{number}").text
    page = c.get(f"/licenses/{number}").text                 # the newest ready image is the dev one
    assert 'id="install"' in page and "data-install-stuck" not in page


@needs_e2fs
def test_install_steps_on_the_license_page(cfg, owner_client):
    """Once an image is ready, the license page shows how to flash it: the installer for the browser's
    system, both archives and the commands with their real file names."""
    c = owner_client
    number = new_license(c)
    rel = add_release(cfg)
    upload(c, make_apk(catalog.SENTINEL, 20, "0.2.0"))
    assert 'id="install"' not in c.get(f"/licenses/{number}").text
    csrf = csrf_of(c.get(f"/licenses/{number}").text)
    c.post(f"/licenses/{number}/builds", data={"csrf": csrf, "release": rel.name})
    dev = run_worker(cfg)[0]
    name = Path(dev["file"]).name
    page = c.get(f"/licenses/{number}", headers={"user-agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"}).text
    assert 'id="install"' in page and "not built yet" in page          # no base archive yet
    assert f"--device {name}" in page and "chmod +x lvs-installer-linux-amd64" in page
    assert f"/releases/download/v{__version__}/lvs-installer-linux-amd64" in page

    c.post(f"/images/{rel.name}/base", data={"csrf": csrf})
    base = run_worker(cfg)[0]
    page = c.get(f"/licenses/{number}", headers={"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}).text
    cmd = f"--base {Path(base['file']).name} --device {name}"
    assert f".\\lvs-installer-windows-amd64.exe flash {cmd}</pre>" in page
    assert f".\\lvs-installer-windows-amd64.exe flash {cmd} --mode new" in page
    assert "chmod" not in page and f'href="/builds/{base["id"]}/download"' in page


def test_build_progress():
    p = builder.Progress([("verify", "system", 100), ("copy", "", 50), ("hash", "", 50)])
    assert p.snapshot()["phase"] == "start" and p.snapshot()["fraction"] == 0
    p.start("copy")                                   # verify skipped (hash cached): counts as done
    assert p.snapshot()["fraction"] == 0.5 and p.snapshot()["phase"] == "copy"
    p.start("hash")
    advance = p.bytes(1000)
    advance(500)
    snap = p.snapshot()
    assert snap["fraction"] == 0.875 and snap["phase"] == "hash"
    advance(5000)                                     # never past its phase
    assert p.snapshot()["fraction"] == 1.0
    p.finish()
    assert p.snapshot() == {**p.snapshot(), "phase": "done", "fraction": 1.0, "eta": None}


def test_build_state_while_running(cfg, owner_client):
    """The state endpoint reads the running build's progress from the worker (one process)."""
    c = owner_client
    conn = db.connect(cfg.db_path)
    first = builder.queue(conn, "base", "2026.12.1", "owner")
    second = builder.queue(conn, "base", "2026.12.1", "owner")
    builder.claim_next(conn)
    conn.close()
    progress = builder.Progress([("archive", "system", 100)])
    progress.start("archive", "system")
    progress.bytes(100)(40)

    class FakeWorker:
        def progress_of(self, build_id):
            return progress.snapshot() if build_id == first else None

    c.app.state.worker = FakeWorker()
    try:
        st = c.get(f"/builds/{first}/state").json()
        assert st["state"] == "running" and st["fraction"] == 0.4 and st["label"] == "Compressing · system"
        st = c.get(f"/builds/{second}/state").json()
        assert st["state"] == "queued" and st["ahead"] == 1 and "1 before it" in st["label"]
    finally:
        c.app.state.worker = None
    assert c.get("/builds/999/state").status_code == 404


def _empty(tmp_path):
    p = tmp_path / "empty.bin"
    p.write_bytes(b"")
    return p


def test_crc32_combine_without_isal():
    from citadel.imaging import pdeflate
    import random
    # the pure-Python fallback, as used when isal is missing
    src = __import__("inspect").getsource(pdeflate)
    ns: dict = {}
    body = src[src.index("    def crc32_combine("):src.index("        return crc1 ^ crc2") + len("        return crc1 ^ crc2")]
    exec(__import__("textwrap").dedent(body), ns)
    rnd = random.Random(3)
    for n1, n2 in ((0, 5), (7, 0), (1, 1), (4096, 4 << 20), (12345, 6789)):
        a, b = rnd.randbytes(n1), rnd.randbytes(n2)
        assert ns["crc32_combine"](zlib.crc32(a), zlib.crc32(b), len(b)) == zlib.crc32(a + b)
    a, b = rnd.randbytes(1000), rnd.randbytes(3000)          # and the one in use
    assert pdeflate.crc32_combine(zlib.crc32(a), zlib.crc32(b), len(b)) == zlib.crc32(a + b)


def test_parallel_deflate_is_valid_and_independent_of_threads(tmp_path, monkeypatch):
    from citadel.imaging import pdeflate
    import random
    rnd = random.Random(7)
    # compressible and incompressible parts, not a multiple of the piece size
    data = (b"\0" * (5 << 20)) + bytes(rnd.getrandbits(8) for _ in range(300_000)) + (b"LVS" * 3_000_000)
    outs = []
    for threads in (2, 5):
        monkeypatch.setattr(pdeflate, "workers", lambda n=threads: n)
        path = tmp_path / f"t{threads}.zip"
        src = tmp_path / "big.bin"
        src.write_bytes(data)
        with zipfile.ZipFile(path, "w", allowZip64=True) as z, pdeflate.deflating() as d:
            with d.open_entry(z, builder._info("big.img")) as dst:
                for i in range(0, len(data), 1 << 20):      # written in odd-sized pieces
                    dst.write(data[i:i + (1 << 20)])
            assert d.add_file(z, builder._info("file.img"), src) == hashlib.sha256(data).hexdigest()
            assert d.add_file(z, builder._info("empty.img"), _empty(tmp_path)) \
                == hashlib.sha256(b"").hexdigest()
        with zipfile.ZipFile(path) as z:
            assert z.testzip() is None and z.read("big.img") == data and z.read("file.img") == data
            assert z.read("empty.img") == b""
            for name in ("big.img", "file.img"):
                info = z.getinfo(name)
                assert info.compress_type == zipfile.ZIP_DEFLATED and info.compress_size < len(data) // 2
                assert info.CRC == zlib.crc32(data)
        outs.append(path.read_bytes())
    assert outs[0] == outs[1]


def test_delta_hashes_the_target_in_the_same_pass(tmp_path):
    import hashlib
    base, target = tmp_path / "base.img", tmp_path / "target.img"
    blob = os.urandom(3 * sparse.WINDOW // 2)
    base.write_bytes(blob)
    changed = bytearray(blob)
    changed[sparse.BLK * 5:sparse.BLK * 6] = b"x" * sparse.BLK
    target.write_bytes(bytes(changed))
    h = hashlib.sha256()
    sparse.make_delta(base, target, tmp_path / "d.simg", target_hash=h)
    assert h.hexdigest() == hashlib.sha256(changed).hexdigest()
    copy = tmp_path / "copy.img"
    copy.write_bytes(blob)
    sparse.apply_delta(copy, tmp_path / "d.simg")
    assert copy.read_bytes() == bytes(changed)


@needs_e2fs
def test_metadata_image_gives_the_same_system_as_a_full_copy(tmp_path):
    # a base whose free blocks hold old data, like a real system image (not zeros)
    base = tmp_path / "base.img"
    base.write_bytes(os.urandom(16 << 20))
    root = tmp_path / "root"
    (root / "system/product/etc").mkdir(parents=True)
    (root / "system/product/etc/build.prop").write_text("ro.example=1\n")
    subprocess.run(["mke2fs", "-q", "-t", "ext4", "-b", "4096", "-E", "nodiscard", "-d", str(root),
                    str(base), "16M"], check=True, env={**os.environ, "E2FSPROGS_FAKE_TIME": ext4.FAKE_TIME})
    payload = tmp_path / "payload.bin"
    payload.write_bytes(os.urandom(300_000) + bytes(40_000))       # ends in zeros (a hole in the file)
    entries = [ext4.Entry("/system/product/app/x/x.apk", payload),
               ext4.Entry("/system/product/etc/build.prop", payload)]
    full, meta = tmp_path / "full.img", tmp_path / "meta.img"
    shutil.copyfile(base, full)
    assert ext4.metadata_image(base, meta)
    assert meta.stat().st_blocks * 512 < base.stat().st_size // 4          # holes, not a copy
    for img in (full, meta):
        (tmp_path / img.stem).mkdir()
        ext4.write_files(img, entries, tmp_path / img.stem)
        ext4.fsck(img)
        ext4.verify(img, entries)
    extents = sparse.data_extents(meta)
    h_full, h_meta, h_alone = hashlib.sha256(), hashlib.sha256(), hashlib.sha256()
    s_full = sparse.make_delta(base, full, tmp_path / "d-full", target_hash=h_full)
    s_meta = sparse.make_delta(base, meta, tmp_path / "d-meta", overlay=extents)     # overlay ranges only
    sparse.overlay_hash(base, meta, extents, h_alone)
    s_both = sparse.make_delta(base, meta, tmp_path / "d-both", target_hash=h_meta, overlay=extents)
    assert h_full.digest() == h_meta.digest() == h_alone.digest() == hashlib.sha256(full.read_bytes()).digest()
    assert s_full == s_meta == s_both and s_full["changed_blocks"] > 0
    assert (tmp_path / "d-full").read_bytes() == (tmp_path / "d-meta").read_bytes() == (tmp_path / "d-both").read_bytes()


@needs_e2fs
def test_embedded_native_libs_switch(cfg, owner_client):
    import dataclasses
    c = owner_client
    number = new_license(c)
    rel = add_release(cfg)
    upload(c, make_apk(catalog.SENTINEL, 20, "0.2.0"))
    upload(c, make_apk("org.example.flutter", 3, "3.0", extract_libs=False,
                       stored={"lib/arm64-v8a/libapp.so": b"\x7fELF" + os.urandom(9000)}))
    lib = "/system/product/app/org.example.flutter/lib/arm64/libapp.so"
    present = []
    for on in (False, True):
        csrf = csrf_of(c.get(f"/licenses/{number}").text)
        c.post(f"/licenses/{number}/builds", data={"csrf": csrf, "release": rel.name, "app": ["org.example.flutter"]})
        build = run_worker(dataclasses.replace(cfg, embedded_native_libs=on))[0]
        assert build["state"] == "done", build["error"]
        flashed = Path(cfg.builds_dir / "flashed.img")
        shutil.copyfile(rel / "system.img", flashed)
        with zipfile.ZipFile(cfg.builds_dir / build["file"]) as z:
            (cfg.builds_dir / "d.simg").write_bytes(z.read("system.delta.simg"))
        with open(flashed, "r+b") as f:
            for first, ctype, nblk, data in sparse.chunks(cfg.builds_dir / "d.simg"):
                if ctype in (sparse.RAW, sparse.FILL):
                    f.seek(first * sparse.BLK)
                    f.write(data if ctype == sparse.RAW else data * (nblk * sparse.BLK // 4))
        present.append(ext4.exists(flashed, lib))
        assert ext4.exists(flashed, "/system/product/app/org.example.flutter/org.example.flutter.apk")
    assert present == [True, False]          # off (the default): extracted; on: only in the APK
