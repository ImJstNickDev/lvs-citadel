"""OS releases added from the panel: a package uploaded in pieces (resumable) or downloaded from
a URL, checked and moved into data/os/ by the worker."""
import json
import shutil
import threading
import zipfile
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler

import pytest

from citadel import db
from citadel.imaging import builder, catalog, importer, sparse
from tests.conftest import client_for, csrf_of
from tests.test_auth import login
from tests.test_imaging import add_release, needs_e2fs
from tests.test_roles import create_admin


def package(cfg, tmp_path, name="2026.12.9", top=None):
    """A release made like the test ones, moved out of data/os/ and zipped."""
    folder = add_release(cfg, name)
    src = tmp_path / "src" / name
    src.parent.mkdir(exist_ok=True)
    shutil.move(folder, src)
    out = tmp_path / f"lvsos-{name}.zip"
    importer.pack(src, out)
    if top:                                   # the same files inside one folder
        moved = tmp_path / f"top-{name}.zip"
        with zipfile.ZipFile(out) as a, zipfile.ZipFile(moved, "w") as b:
            for i in a.infolist():
                b.writestr(f"{top}/{i.filename}", a.read(i))
        out = moved
    return src, out


def run_imports(cfg):
    conn = db.connect(cfg.db_path)
    try:
        while (row := importer.claim_next(conn)) is not None:
            importer.run(cfg, conn, row)
        return conn.execute("SELECT * FROM imports ORDER BY id DESC").fetchall()
    finally:
        conn.close()


def headers(c, page="/images"):
    return {"X-CSRF-Token": csrf_of(c.get(page).text)}


def upload(c, data: bytes, name: str, chunk: int, stop_at: int | None = None) -> int:
    h = headers(c)
    r = c.post("/images/releases/uploads", json={"name": name, "size": len(data)}, headers=h)
    assert r.status_code == 200, r.text
    iid, offset = r.json()["id"], r.json()["offset"]
    while offset < len(data) and (stop_at is None or offset < stop_at):
        r = c.put(f"/images/releases/uploads/{iid}?offset={offset}", content=data[offset:offset + chunk],
                  headers={**h, "Content-Type": "application/octet-stream"})
        assert r.status_code == 200, r.text
        offset = r.json()["offset"]
    return iid


@needs_e2fs
def test_upload_resume_and_import(cfg, owner_client, tmp_path):
    c = owner_client
    src, pkg = package(cfg, tmp_path)
    data = pkg.read_bytes()
    h = headers(c)

    iid = upload(c, data, pkg.name, chunk=4_000, stop_at=6_000)        # stops half way (page closed)
    page = c.get("/images").text
    assert "choose the same file to resume" in page and "uploading" in page
    # choosing the same file again resumes the same upload where it stopped
    r = c.post("/images/releases/uploads", json={"name": pkg.name, "size": len(data)}, headers=h)
    assert r.json()["id"] == iid and r.json()["offset"] == 8_000
    # a piece sent for the wrong offset is refused with the right one
    r = c.put(f"/images/releases/uploads/{iid}?offset=0", content=b"x", headers=h)
    assert r.status_code == 409 and r.json()["offset"] == 8_000
    assert c.post(f"/images/releases/uploads/{iid}/finish", headers=h).status_code == 409    # incomplete
    assert upload(c, data, pkg.name, chunk=4_000) == iid
    r = c.post(f"/images/releases/uploads/{iid}/finish", headers=h)
    assert r.status_code == 200 and r.json()["state"] == "queued"
    assert c.get(f"/images/releases/imports/{iid}/state").json()["state"] == "queued"

    row = run_imports(cfg)[0]
    assert row["state"] == "done", row["error"]
    assert row["release"] == "2026.12.9"
    rel = catalog.release(cfg.os_dir, "2026.12.9")
    assert rel is not None and not rel.problem
    assert (cfg.os_dir / "2026.12.9" / "system.img").read_bytes() == (src / "system.img").read_bytes()
    assert not importer.staging_file(cfg, iid).exists()
    assert not any(p.name.startswith(".import-") for p in cfg.os_dir.iterdir())
    assert builder._hash_known(cfg, rel.system.path)                    # the first build reads nothing again
    page = c.get("/images").text
    assert "imported" in page and "2026.12.9" in page
    assert "OS release imported" in c.get("/logs").text

    # the same release again: never replaced
    iid = upload(c, data, pkg.name, chunk=len(data))
    c.post(f"/images/releases/uploads/{iid}/finish", headers=h)
    row = run_imports(cfg)[0]
    assert row["state"] == "failed" and "already exists" in row["error"]


@needs_e2fs
def test_bad_packages(cfg, owner_client, tmp_path):
    c = owner_client
    h = headers(c)
    # inside one top folder: accepted
    _, pkg = package(cfg, tmp_path, "2026.12.10", top="2026.12.10")
    c.post(f"/images/releases/uploads/{upload(c, pkg.read_bytes(), pkg.name, 1 << 20)}/finish", headers=h)
    assert run_imports(cfg)[0]["state"] == "done"

    # a partition that does not match release.json
    src, pkg = package(cfg, tmp_path, "2026.12.11")
    meta = json.loads((src / "release.json").read_text())
    meta["partitions"][0]["sha256"] = "0" * 64
    (src / "release.json").write_text(json.dumps(meta))
    importer.pack(src, pkg)
    c.post(f"/images/releases/uploads/{upload(c, pkg.read_bytes(), pkg.name, 1 << 20)}/finish", headers=h)
    row = run_imports(cfg)[0]
    assert row["state"] == "failed" and "SHA-256 differs" in row["error"]
    assert catalog.release(cfg.os_dir, "2026.12.11") is None

    # not a release package
    junk = tmp_path / "junk.zip"
    with zipfile.ZipFile(junk, "w") as z:
        z.writestr("readme.txt", "hello")
    c.post(f"/images/releases/uploads/{upload(c, junk.read_bytes(), 'junk.zip', 1 << 20)}/finish", headers=h)
    row = run_imports(cfg)[0]
    assert row["state"] == "failed" and "release.json is missing" in row["error"]

    # refused before any byte: not a zip, too large
    assert c.post("/images/releases/uploads", json={"name": "x.img", "size": 10}, headers=h).status_code == 400
    assert c.post("/images/releases/uploads", json={"name": "x.zip", "size": 1 << 40}, headers=h).status_code == 400

    # cancelling an upload removes what was received
    iid = upload(c, b"0123456789", "cancel.zip", 4, stop_at=4)
    assert importer.staging_file(cfg, iid).exists()
    c.post(f"/images/releases/imports/{iid}/delete", data={"csrf": csrf_of(c.get('/images').text)})
    assert not importer.staging_file(cfg, iid).exists()
    assert c.get(f"/images/releases/imports/{iid}/state").status_code == 404


@needs_e2fs
def test_download_from_a_url(cfg, owner_client, tmp_path):
    c = owner_client
    _, pkg = package(cfg, tmp_path, "2026.12.12")
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        csrf = csrf_of(c.get("/images").text)
        # only HTTPS from the form
        r = c.post("/images/releases/fetch", data={"csrf": csrf, "url": f"http://127.0.0.1:{httpd.server_port}/{pkg.name}"})
        assert r.headers["location"].startswith("/images?error=release.url_invalid")
        r = c.post("/images/releases/fetch", data={"csrf": csrf, "url": "https://example.org/x.zip", "sha256": "abc"})
        assert "error=release.sha_invalid" in r.headers["location"]
        # the worker's download itself (the test server is plain HTTP)
        conn = db.connect(cfg.db_path)
        url = f"http://127.0.0.1:{httpd.server_port}/{pkg.name}"
        conn.execute("INSERT INTO imports (source, url, expect_sha256, state, created_at, created_by) "
                     "VALUES ('url', ?, ?, 'queued', 1, 'owner')", (url, sparse.sha256_file(pkg)))
        conn.execute("INSERT INTO imports (source, url, expect_sha256, state, created_at, created_by) "
                     "VALUES ('url', ?, ?, 'queued', 1, 'owner')", (url, "f" * 64))
        conn.close()
        rows = run_imports(cfg)
        assert rows[1]["state"] == "done" and rows[1]["release"] == "2026.12.12"
        assert rows[0]["state"] == "failed" and "SHA-256 differs from the one given" in rows[0]["error"]
    finally:
        httpd.shutdown()


def test_only_the_owner_adds_releases(app, owner_client):
    temp = create_admin(owner_client)
    a = client_for(app)
    login(a, "alice", temp)
    page = a.get("/images").text
    assert "release-add" not in page
    h = {"X-CSRF-Token": csrf_of(page)}
    assert a.post("/images/releases/uploads", json={"name": "x.zip", "size": 10}, headers=h).status_code == 403
    assert a.post("/images/releases/fetch", data={"csrf": csrf_of(page), "url": "https://x.org/a.zip"}).status_code == 403
    # and without the CSRF header, not even the Owner
    assert owner_client.post("/images/releases/uploads", json={"name": "x.zip", "size": 10}).status_code in (400, 403)


def test_stale_uploads_are_dropped(cfg, owner_client):
    conn = db.connect(cfg.db_path)
    try:
        iid = importer.start_upload(cfg, conn, "old.zip", 100, "owner")
        conn.execute("UPDATE imports SET created_at = 1 WHERE id = ?", (iid,))
        importer.drop_stale(cfg, conn)
        row = conn.execute("SELECT * FROM imports WHERE id = ?", (iid,)).fetchone()
        assert row["state"] == "failed" and not importer.staging_file(cfg, iid).exists()
    finally:
        conn.close()


@pytest.mark.parametrize("bad", ["../evil", "/abs"])
def test_unsafe_paths(tmp_path, bad):
    z = tmp_path / "p.zip"
    with zipfile.ZipFile(z, "w") as w:
        w.writestr("release.json", "{}")
        w.writestr(bad, "x")
    with zipfile.ZipFile(z) as r, pytest.raises(importer.PackageError):
        importer._read_meta(r)
