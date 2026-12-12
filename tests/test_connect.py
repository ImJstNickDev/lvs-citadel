"""lvs-installer signs in with a code typed at /connect and gets a download-only token."""
from citadel import db, installer_links
from tests.conftest import client_for, csrf_of
from tests.test_inventory import add_build
from tests.test_licenses import new_license, secret_of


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


def test_activation_code_for_the_installer(app, cfg, owner_client):
    number = new_license(owner_client)
    inst = client_for(app)
    inst.headers.pop("Origin")
    lk = link(inst)
    approve(owner_client, lk["user_code"])
    auth = {"Authorization": "Bearer " + inst.post("/api/installer/token", json={"device_code": lk["device_code"]}).json()["token"]}
    url = f"/api/installer/licenses/{number}/activation"

    assert inst.get(url).status_code == 401
    assert inst.get("/api/installer/licenses/999/activation", headers=auth).status_code == 404
    a = inst.get(url, headers=auth).json()
    secret = secret_of(cfg, number)
    assert a["license"] == f"{number:04d}" and not a["activated"] and a["code"].replace(" ", "") == secret
    assert a["qr_text"].endswith(f":{number:04d}:{secret}") and a["qr_svg"].startswith("<svg")

    # once used the code is gone: the installer offers a new one, logged like the license page's button
    conn = db.connect(cfg.db_path)
    conn.execute("UPDATE licenses SET activated_at = ?, activation_secret = NULL WHERE number = ?", (db.now(), number))
    conn.close()
    a = inst.get(url, headers=auth).json()
    assert a["activated"] and a["code"] is None and a["qr_svg"] is None
    a = inst.post(url, headers=auth).json()
    assert a["activated"] and a["code"].replace(" ", "") == secret_of(cfg, number)
    conn = db.connect(cfg.db_path)
    row = conn.execute("SELECT username, detail FROM audit WHERE action = 'license.activation_code'").fetchone()
    conn.execute("UPDATE licenses SET state = 'revoked' WHERE number = ?", (number,))
    conn.close()
    assert tuple(row) == ("owner", "installer")
    assert inst.post(url, headers=auth).status_code == 409
    assert inst.get(url, headers=auth).json()["code"] is None


def test_installer_waits_for_the_activation(app, cfg, owner_client):
    import threading
    import time

    from citadel import live
    number = new_license(owner_client)
    inst = client_for(app)
    inst.headers.pop("Origin")
    lk = link(inst)
    approve(owner_client, lk["user_code"])
    auth = {"Authorization": "Bearer " + inst.post("/api/installer/token", json={"device_code": lk["device_code"]}).json()["token"]}
    url = f"/api/installer/licenses/{number}/activation"

    t0 = time.monotonic()                     # nothing happens: the answer comes after `wait`
    a = inst.get(url + "?wait=1&since=0", headers=auth).json()
    assert not a["activated"] and a["activated_at"] is None and 0.9 < time.monotonic() - t0 < 4

    def activate():                           # the tablet uses the code while the installer waits
        time.sleep(0.4)
        conn = db.connect(cfg.db_path)
        conn.execute("UPDATE licenses SET activated_at = 1234, activation_secret = NULL, device_info = ? "
                     "WHERE number = ?", ('{"model": "TB-8505F", "serial": "HA1X"}', number))
        conn.close()
        live.notify(number, "activation")
    threading.Thread(target=activate).start()
    t0 = time.monotonic()
    a = inst.get(url + "?wait=20&since=0", headers=auth).json()
    assert a["activated_at"] == 1234 and a["device"] == {"model": "TB-8505F", "serial": "HA1X"}
    assert time.monotonic() - t0 < 3          # woken by the notification, not by the 20 s
    # already past `since`: no waiting at all
    t0 = time.monotonic()
    assert inst.get(url + "?wait=20&since=0", headers=auth).json()["activated_at"] == 1234
    assert time.monotonic() - t0 < 1
