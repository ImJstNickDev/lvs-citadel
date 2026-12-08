import json
import re

from citadel import db
from citadel.protocol import parse_qr, qr_text
from tests.conftest import client_for, csrf_of
from tests.device import Device
from tests.test_roles import create_admin
from tests.test_auth import login


def new_license(c, number="", label="Reception"):
    csrf = csrf_of(c.get("/licenses").text)
    r = c.post("/licenses", data={"csrf": csrf, "number": number, "label": label, "notes": ""})
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def secret_of(cfg, number):
    conn = db.connect(cfg.db_path)
    try:
        return conn.execute("SELECT activation_secret FROM licenses WHERE number = ?", (number,)).fetchone()[0]
    finally:
        conn.close()


def device_for(c, number, api):
    doc = c.get(f"/licenses/{number}/lvs.json").json()
    return Device(api, doc)


def test_create_and_numbering(owner_client):
    assert new_license(owner_client) == 1
    assert new_license(owner_client, "7") == 7
    assert new_license(owner_client) == 8
    csrf = csrf_of(owner_client.get("/licenses").text)
    for number in ("7", "0", "10000", "abc"):
        assert owner_client.post("/licenses", data={"csrf": csrf, "number": number}).status_code == 400
    page = owner_client.get("/licenses/1")
    assert "<svg" in page.text and "0001" in page.text
    assert owner_client.get("/licenses/1/print").status_code == 200
    assert owner_client.get("/licenses/99").status_code == 404


def test_qr_format():
    text = qr_text(12, "ABCDEFGHJKLMNPQRSTUVWXYZ23")
    assert text == "LVS1:0012:ABCDEFGHJKLMNPQRSTUVWXYZ23"
    assert parse_qr(text.lower()) == (12, "ABCDEFGHJKLMNPQRSTUVWXYZ23")
    assert parse_qr("LVS1:12:ABC") is None


def test_license_document_is_signed(cfg, owner_client, app):
    n = new_license(owner_client)
    dev = device_for(owner_client, n, client_for(app))
    assert dev.license == "0001"
    payload = dev.open(dev.document["license"], "license")
    assert payload["url"] == "http://testserver" and payload["name"] == "Test"
    # tampering is detected
    doc = json.loads(json.dumps(dev.document))
    doc["license"]["p"] = doc["license"]["p"][:-4] + "AAAA"
    try:
        Device(client_for(app), doc)
        raise AssertionError("tampered document accepted")
    except Exception as e:
        assert not isinstance(e, AssertionError)


def test_activation_and_checkin(cfg, owner_client, app):
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    secret = secret_of(cfg, n)
    assert dev.activate("WRONGWRONGWRONGWRONGWRONG2").status_code == 403
    r = dev.activate(secret.lower())
    assert r.status_code == 200, r.text
    assert len(dev.unlock_secret) == 32
    # the code is single use
    other = device_for(owner_client, n, api)
    assert other.activate(secret).status_code == 403
    # check-in
    r, state = dev.checkin({"battery": 64, "charging": False, "sentinel": "0.1.0", "uptime": 3600,
                            "evil": "x" * 10, "storage_total": True})
    assert r.status_code == 200 and state["state"] == "active" and state["interval"] == 300
    assert state["commands"] == []
    page = owner_client.get(f"/licenses/{n}").text
    assert "64%" in page and "Online" in page and "evil" not in page
    assert "1 of 1 online" in owner_client.get("/devices").text
    assert "device.activated" in owner_client.get("/audit").text


def test_checkin_security(cfg, owner_client, app):
    from cryptography.hazmat.primitives.asymmetric import ec
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    assert dev.checkin()[0].status_code == 200
    r, _ = dev.checkin(seq=dev.seq)                               # replay of the same counter
    assert r.status_code == 409 and r.json() == {"error": "stale_seq", "last": dev.seq}
    r, _ = dev.post("/api/v1/checkin", {}, key=ec.generate_private_key(ec.SECP256R1()))   # wrong key
    assert r.status_code == 401
    r = api.post("/api/v1/checkin", content=b"{}", headers={"X-LVS-License": dev.license, "X-LVS-Seq": "99",
                                                           "X-LVS-Signature": "AAAA"})
    assert r.status_code == 401
    assert api.post("/api/v1/checkin", content=b"{}").status_code == 400
    assert api.post("/api/v1/checkin", content=b"x" * 70000, headers={"X-LVS-License": "0001"}).status_code == 413
    # not activated license
    n2 = new_license(owner_client)
    dev2 = device_for(owner_client, n2, api)
    assert dev2.checkin()[0].status_code == 401


def test_reactivation_replaces_the_device(cfg, owner_client, app):
    n = new_license(owner_client)
    api = client_for(app)
    old = device_for(owner_client, n, api)
    assert old.activate(secret_of(cfg, n)).status_code == 200
    page = owner_client.get(f"/licenses/{n}")
    owner_client.post(f"/licenses/{n}/activation", data={"csrf": csrf_of(page.text)})
    assert old.checkin()[0].status_code == 200                    # still works until the new one activates
    new = device_for(owner_client, n, api)
    assert new.activate(secret_of(cfg, n)).status_code == 200
    assert old.checkin()[0].status_code == 401
    assert new.checkin()[0].status_code == 200
    assert "2 activations" in owner_client.get(f"/licenses/{n}").text


def test_activation_throttling(cfg, owner_client, app):
    n = new_license(owner_client)
    dev = device_for(owner_client, n, client_for(app))
    for _ in range(10):
        dev.activate("WRONGWRONGWRONGWRONGWRONG2")
    assert dev.activate(secret_of(cfg, n)).status_code == 429


def test_delete_only_before_activation(cfg, owner_client, app):
    a, b = new_license(owner_client), new_license(owner_client)
    dev = device_for(owner_client, b, client_for(app))
    dev.activate(secret_of(cfg, b))
    csrf = csrf_of(owner_client.get("/licenses").text)
    assert owner_client.post(f"/licenses/{b}/delete", data={"csrf": csrf}).status_code == 403
    assert owner_client.post(f"/licenses/{a}/delete", data={"csrf": csrf}).status_code == 303
    assert owner_client.get(f"/licenses/{a}").status_code == 404


def test_admin_manages_licenses_and_notice_is_restricted(app, owner_client):
    temp = create_admin(owner_client)
    a = client_for(app)
    login(a, "alice", temp)
    assert new_license(a) == 1
    page = a.get("/licenses/1?notice=Your+account+is+locked").text
    assert "Your account is locked" not in page
    assert "Saved." in a.get("/licenses/1?notice=common.saved").text


def test_api_needs_no_origin_but_ui_does(owner_client, app):
    from fastapi.testclient import TestClient
    bare = TestClient(app, base_url="http://testserver", follow_redirects=False)
    assert bare.post("/api/v1/checkin", content=b"{}").status_code == 400      # reached the API
    assert bare.post("/licenses", data={}).status_code == 403
