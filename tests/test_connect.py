"""lvs-installer signs in with a code typed at /connect and gets a download-only token."""
from citadel import db, installer_links
from tests.conftest import client_for, csrf_of
from tests.test_inventory import add_build
from tests.test_licenses import new_license


def link(client):
    r = client.post("/api/installer/link", json={"client": "lvs-installer 0.5.0 (linux/amd64, pc-lab)"})
    assert r.status_code == 200, r.text
    return r.json()


def approve(owner_client, code, decision="allow"):
    r = owner_client.post("/connect", data={"csrf": csrf_of(owner_client.get("/connect").text), "code": code.lower()})
    assert r.status_code == 200 and "pc-lab" in r.text, r.text
    return owner_client.post("/connect/confirm", data={"csrf": csrf_of(r.text), "code": code, "decision": decision})


def test_code_flow_and_downloads(app, cfg, owner_client):
    number = new_license(owner_client)
    conn = db.connect(cfg.db_path)
    base = add_build(cfg, conn, "base", "2026.12.8", size=5000)
    image = add_build(cfg, conn, "license", "2026.12.8", license=number, size=300)
    conn.close()

    inst = client_for(app)
    inst.headers.pop("Origin")
    lk = link(inst)
    assert lk["verification_uri"].endswith("/connect") and lk["user_code"] in lk["verification_uri_complete"]
    r = inst.post("/api/installer/token", json={"device_code": lk["device_code"]})
    assert r.status_code == 428 and r.json()["error"] == "pending"

    # the page needs a signed-in user
    assert client_for(app).get(f"/connect?code={lk['user_code']}").headers["location"].startswith("/login")
    assert lk["user_code"] in owner_client.get(f"/connect?code={lk['user_code']}").text
    r = approve(owner_client, lk["user_code"])
    assert r.status_code == 200 and "/account#installers" in r.text

    r = inst.post("/api/installer/token", json={"device_code": lk["device_code"]})
    assert r.status_code == 200, r.text
    token = r.json()["token"]
    assert token.startswith("lvi_") and r.json()["user"] == "owner"
    # handed out once
    assert inst.post("/api/installer/token", json={"device_code": lk["device_code"]}).status_code == 400

    auth = {"Authorization": f"Bearer {token}"}
    assert inst.get("/api/installer/images").status_code == 401
    data = inst.get("/api/installer/images", headers=auth).json()
    (lic,) = data["licenses"]
    assert lic["license"] == f"{number:04d}" and lic["image"]["id"] == image and lic["base"]["id"] == base
    r = inst.get(f"/api/installer/builds/{base}", headers=auth)
    assert r.status_code == 200 and len(r.content) == 5000
    r = inst.get(f"/api/installer/builds/{base}", headers=auth | {"Range": "bytes=4000-"})
    assert r.status_code == 206 and len(r.content) == 1000
    assert inst.get("/api/installer/builds/999", headers=auth).status_code == 404

    # listed on the account page, and revocable there
    page = owner_client.get("/account").text
    assert "pc-lab" in page
    conn = db.connect(cfg.db_path)
    link_id = conn.execute("SELECT id FROM installer_links WHERE state = 'active'").fetchone()[0]
    assert conn.execute("SELECT COUNT(*) FROM audit WHERE action = 'image.downloaded'").fetchone()[0] == 1
    conn.close()
    r = owner_client.post(f"/account/installers/{link_id}/revoke", data={"csrf": csrf_of(page)})
    assert r.status_code == 303
    assert inst.get("/api/installer/me", headers=auth).status_code == 401


def test_refused_wrong_and_logout(app, cfg, owner_client):
    inst = client_for(app)
    lk = link(inst)
    r = owner_client.post("/connect", data={"csrf": csrf_of(owner_client.get("/connect").text), "code": "AAAA-AAAA"})
    assert r.status_code == 400
    approve(owner_client, lk["user_code"], "deny")
    assert inst.post("/api/installer/token", json={"device_code": lk["device_code"]}).json()["error"] == "denied"

    lk = link(inst)
    approve(owner_client, lk["user_code"])
    token = inst.post("/api/installer/token", json={"device_code": lk["device_code"]}).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    assert inst.get("/api/installer/me", headers=auth).json()["user"] == "owner"
    assert inst.post("/api/installer/logout", headers=auth).status_code == 200
    assert inst.get("/api/installer/images", headers=auth).status_code == 401


def test_expired_code_and_limits(app, cfg, owner_client):
    inst = client_for(app)
    lk = link(inst)
    conn = db.connect(cfg.db_path)
    conn.execute("UPDATE installer_links SET code_expires = ?", (db.now() - 1,))
    conn.close()
    assert inst.post("/api/installer/token", json={"device_code": lk["device_code"]}).json()["error"] == "expired"
    r = owner_client.post("/connect", data={"csrf": csrf_of(owner_client.get("/connect").text), "code": lk["user_code"]})
    assert r.status_code == 400
    for _ in range(installer_links.MAX_PENDING_PER_IP):
        link(inst)
    assert inst.post("/api/installer/link", json={}).status_code == 429
    assert installer_links.normalize("abcd efgh") == "ABCD-EFGH"
