"""App versions across the fleet and "update all"."""
import json

from citadel import db
from tests.apkfactory import apk as make_apk
from tests.conftest import csrf_of
from tests.test_imaging import upload
from tests.test_licenses import new_license


def activate(cfg, number, apps):
    conn = db.connect(cfg.db_path)
    try:
        conn.execute("UPDATE licenses SET activated_at = 1, unlock_secret = ?, apps = ?, apps_at = 1 WHERE number = ?",
                     (b"k" * 32, json.dumps(apps) if apps is not None else None, number))
    finally:
        conn.close()


def test_versions_and_update_all(cfg, owner_client):
    c = owner_client
    for code in (1, 2):
        assert upload(c, make_apk("org.example.kiosk", code, f"1.{code}")).status_code == 303
    assert upload(c, make_apk("org.example.notes", 5, "5.0")).status_code == 303
    a, b, d, e = (new_license(c) for _ in range(4))
    activate(cfg, a, [{"p": "org.example.kiosk", "v": 1, "n": "1.1", "l": "Kiosk"}, {"p": "org.example.notes", "v": 4, "n": "4.0"}])
    activate(cfg, b, [{"p": "org.example.kiosk", "v": 2, "n": "1.2"}])
    activate(cfg, d, None)                                     # has not reported its apps yet
    conn = db.connect(cfg.db_path)
    conn.execute("UPDATE licenses SET state = 'revoked' WHERE number = ?", (e,))
    conn.close()

    page = c.get("/apps").text
    assert 'id="versions"' in page and "Update all · 2" in page
    assert "Kiosk<br>" in page                                 # the label the tablets report
    assert 'class="cell old">1.1<' in page and 'class="cell ok">1.2<' in page and 'class="cell unknown">?' in page
    assert f"{e:04d}" not in page.split('id="versions"')[1].split("</section>")[0]

    # one app → its action page
    csrf = csrf_of(page)
    r = c.post("/apps/update", data={"csrf": csrf, "package": "org.example.notes"})
    assert r.status_code == 303 and r.headers["location"].startswith("/devices/actions/")
    page = c.get("/apps").text
    assert 'class="cell pending">4.0<' in page and "Update all · 1" in page

    # all the rest
    r = c.post("/apps/update", data={"csrf": csrf})
    assert r.headers["location"].startswith("/devices/actions/")
    conn = db.connect(cfg.db_path)
    try:
        cmds = conn.execute("SELECT license, args FROM commands WHERE type = 'app_install' ORDER BY id").fetchall()
    finally:
        conn.close()
    sent = [(r["license"], json.loads(r["args"])["package"], json.loads(r["args"])["version_code"]) for r in cmds]
    assert sent == [(a, "org.example.notes", 5), (a, "org.example.kiosk", 2)]
    assert "Every tablet runs the newest version" in c.get("/apps").text
    r = c.post("/apps/update", data={"csrf": csrf})
    assert "notice=app.nothing_to_update" in r.headers["location"]
    assert "Action on several tablets" in c.get("/logs").text
