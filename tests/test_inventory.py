"""Which image each tablet runs, and the cleanup of old builds."""
import json

from citadel import db
from citadel.imaging import inventory
from tests.conftest import client_for, csrf_of
from tests.test_auth import login
from tests.test_licenses import new_license
from tests.test_roles import create_admin


def add_build(cfg, conn, kind, release, license=None, state="done", size=1000):
    cur = conn.execute("INSERT INTO builds (kind, license, release, apps, state, created_at) VALUES (?, ?, ?, '[]', ?, ?)",
                       (kind, license, release, state, db.now()))
    bid = cur.lastrowid
    if state == "done":
        rel = f"base/base-{release}-{bid}.lvsimg" if kind == "base" else f"licenses/{license:04d}/{license:04d}-{bid}.lvsimg"
        p = cfg.builds_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
        conn.execute("UPDATE builds SET file = ?, bytes = ? WHERE id = ?", (rel, size, bid))
    return bid


def report(conn, number, **status):
    conn.execute("UPDATE licenses SET status = ?, device_info = ? WHERE number = ?",
                 (json.dumps(status), json.dumps({"build": status.get("build", "")}), number))


def test_installed_image(cfg, owner_client):
    c = owner_client
    n = new_license(c)
    conn = db.connect(cfg.db_path)
    try:
        b1 = add_build(cfg, conn, "license", "2026.12.1", n)
        b2 = add_build(cfg, conn, "license", "2026.12.2", n)
        b3 = add_build(cfg, conn, "license", "2026.12.2", n)
        row = lambda: conn.execute("SELECT * FROM licenses WHERE number = ?", (n,)).fetchone()
        assert inventory.installed(conn, row()) is None
        # an older Sentinel: only the release, the newest image of it is the probable one
        report(conn, n, build="LvOS 1 (2026.12.2)")
        assert inventory.installed(conn, row()) == {"build": b3, "release": "2026.12.2", "exact": False, "known": True}
        # Sentinel 0.11 reports the image's number
        report(conn, n, build="LvOS 1 (2026.12.2)", image_build=b2)
        assert inventory.installed(conn, row()) == {"build": b2, "release": "2026.12.2", "exact": True, "known": True}
        report(conn, n, build="LvOS 1 (2026.12.0)")
        assert inventory.installed(conn, row())["known"] is False
        report(conn, n, build="LvOS 1 (2026.12.1)", image_build=b1)
    finally:
        conn.close()
    page = c.get(f"/licenses/{n}").text
    assert "On the tablet:" in page and f"image #{b1}" in page and "reported by the tablet" in page
    assert f"A newer image is ready: #{b3}" in page
    assert c.get("/images").text.count("on the tablet") >= 1


def test_status_accepts_image_build():
    from citadel.web.routes_api import STATUS_FIELDS
    assert STATUS_FIELDS["image_build"] is int


def test_cleanup(cfg, owner_client, app):
    c = owner_client
    a, b = new_license(c), new_license(c)
    conn = db.connect(cfg.db_path)
    try:
        base1 = add_build(cfg, conn, "base", "2026.12.1", size=5000)
        base2_old = add_build(cfg, conn, "base", "2026.12.2", size=5000)
        base2 = add_build(cfg, conn, "base", "2026.12.2", size=5000)
        a_old = add_build(cfg, conn, "license", "2026.12.1", a)           # on tablet a: kept, with its base
        a_mid = add_build(cfg, conn, "license", "2026.12.2", a)
        a_new = add_build(cfg, conn, "license", "2026.12.2", a)
        b_failed = add_build(cfg, conn, "license", "2026.12.2", b, state="failed")
        b_new = add_build(cfg, conn, "license", "2026.12.2", b)
        queued = add_build(cfg, conn, "license", "2026.12.2", b, state="queued")
        report(conn, a, build="LvOS 1 (2026.12.1)", image_build=a_old)
        p = inventory.plan(cfg, conn)
        gone = {i["row"]["id"]: i["why"] for i in p.remove}
        assert gone == {a_mid: "superseded", b_failed: "failed", base2_old: "superseded"}
        assert p.bytes == 6000
        kept = {base1, base2, a_old, a_new, b_new, queued}
        assert not kept & set(gone)
    finally:
        conn.close()

    page = c.get("/images").text
    assert "Free 6.0 KB" in page
    # admins see the plan, only the Owner applies it
    temp = create_admin(c)
    adm = client_for(app)
    login(adm, "alice", temp)
    assert "Free 6.0 KB" not in adm.get("/images").text
    assert adm.post("/images/cleanup", data={"csrf": csrf_of(adm.get("/images").text)}).status_code == 403

    r = c.post("/images/cleanup", data={"csrf": csrf_of(page)})
    assert r.headers["location"].startswith("/images?notice=image.cleaned&n=3")
    assert "Removed 3 builds, 6.0 KB freed." in c.get(r.headers["location"]).text
    conn = db.connect(cfg.db_path)
    try:
        left = {r[0] for r in conn.execute("SELECT id FROM builds")}
        assert left == kept
        assert not (cfg.builds_dir / "base" / f"base-2026.12.2-{base2_old}.lvsimg").exists()
        assert (cfg.builds_dir / "base" / f"base-2026.12.1-{base1}.lvsimg").exists()
    finally:
        conn.close()
    assert "Old builds removed" in c.get("/logs").text
    assert "Nothing to remove." in c.get("/images").text
