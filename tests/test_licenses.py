import pytest
from starlette.websockets import WebSocketDisconnect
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
                            "evil_field": "x" * 10, "storage_total": True})
    assert r.status_code == 200 and state["state"] == "active" and state["interval"] == 300
    assert state["commands"] == []
    page = owner_client.get(f"/licenses/{n}").text
    assert "64%" in page and "Online" in page and "evil_field" not in page and "xxxxxxxxxx" not in page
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


def test_pin_and_maintenance_reach_the_device(cfg, owner_client, app):
    import hashlib
    from citadel.protocol import unb64u
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    _, state = dev.checkin()
    assert "pin" not in state and "maintenance" not in state
    page = owner_client.get(f"/licenses/{n}").text
    csrf = csrf_of(page)
    r = owner_client.post(f"/licenses/{n}/pin", data={"csrf": csrf, "pin": "12345", "pin2": "12345"})
    assert "pin_invalid" in r.headers["location"]
    r = owner_client.post(f"/licenses/{n}/pin", data={"csrf": csrf, "pin": "123456", "pin2": "123457"})
    assert "pin_mismatch" in r.headers["location"]
    r = owner_client.post(f"/licenses/{n}/pin", data={"csrf": csrf, "pin": "246810", "pin2": "246810"})
    assert "pin_saved" in r.headers["location"]
    _, state = dev.checkin()
    pin = state["pin"]
    assert hashlib.pbkdf2_hmac("sha256", b"246810", unb64u(pin["salt"]), pin["iter"]) == unb64u(pin["hash"])
    assert "246810" not in str(state)
    assert owner_client.post(f"/licenses/{n}/maintenance", data={"csrf": csrf, "minutes": "7"}).status_code == 400
    owner_client.post(f"/licenses/{n}/maintenance", data={"csrf": csrf, "minutes": "60", "adb": "1"})
    _, state = dev.checkin({"maintenance_until": 0, "maintenance_id": 0, "pin_set": True})
    assert state["maintenance"] == {"id": 1, "minutes": 60, "adb": True, "adb_wifi": False}
    assert "the tablet gets it" in owner_client.get(f"/licenses/{n}").text
    dev.checkin({"maintenance_until": 1_900_000_000, "maintenance_id": 1, "pin_set": True})
    page = owner_client.get(f"/licenses/{n}").text
    assert "On until" in page and "the tablet gets it" not in page
    owner_client.post(f"/licenses/{n}/maintenance/end", data={"csrf": csrf})
    _, state = dev.checkin()
    assert state["maintenance"] == {"id": 2, "minutes": 0, "adb": False, "adb_wifi": False}
    audit = owner_client.get("/audit").text
    assert "license.pin_set" in audit and "license.maintenance_started" in audit and "license.maintenance_ended" in audit


def test_kiosk_reaches_the_device(cfg, owner_client, app):
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    _, state = dev.checkin()
    assert state["kiosk"] == {"mode": "off", "url": "", "restart": 0}
    csrf = csrf_of(owner_client.get(f"/licenses/{n}").text)
    assert owner_client.post(f"/licenses/{n}/kiosk", data={"csrf": csrf, "mode": "full"}).status_code == 400
    r = owner_client.post(f"/licenses/{n}/kiosk", data={"csrf": csrf, "mode": "fixed", "url": ""})
    assert "kiosk_url_missing" in r.headers["location"]
    r = owner_client.post(f"/licenses/{n}/kiosk", data={"csrf": csrf, "mode": "fixed", "url": "javascript:alert(1)"})
    assert "kiosk_url_invalid" in r.headers["location"]
    assert owner_client.post(f"/licenses/{n}/kiosk/restart", data={"csrf": csrf}).status_code == 400   # kiosk off
    r = owner_client.post(f"/licenses/{n}/kiosk", data={"csrf": csrf, "mode": "fixed", "url": "https://example.org/menu"})
    assert "kiosk_saved" in r.headers["location"]
    owner_client.post(f"/licenses/{n}/kiosk/restart", data={"csrf": csrf})
    _, state = dev.checkin({"kiosk": "off", "kiosk_restart": 0})
    assert state["kiosk"] == {"mode": "fixed", "url": "https://example.org/menu", "restart": 1}
    page = owner_client.get(f"/licenses/{n}").text
    assert "Restart waiting for the tablet" in page
    dev.checkin({"kiosk": "suspended", "kiosk_restart": 1})
    page = owner_client.get(f"/licenses/{n}").text
    assert "suspended by maintenance" in page and "Restart waiting" not in page and "Change sent" not in page
    # off keeps the address for later
    owner_client.post(f"/licenses/{n}/kiosk", data={"csrf": csrf, "mode": "off", "url": "https://example.org/menu"})
    _, state = dev.checkin()
    assert state["kiosk"]["mode"] == "off" and state["kiosk"]["url"] == "https://example.org/menu"
    assert "license.kiosk_set" in owner_client.get("/audit").text


def test_commands_reach_the_device_once(cfg, owner_client, app):
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    csrf = csrf_of(owner_client.get(f"/licenses/{n}").text)
    # not before activation
    assert owner_client.post(f"/licenses/{n}/command/reboot", data={"csrf": csrf}).status_code == 403
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    _, state = dev.checkin()
    assert state["commands"] == []
    assert owner_client.post(f"/licenses/{n}/command/format_disk", data={"csrf": csrf}).status_code == 404
    bad = [("brightness", {"percent": "101"}, "percent_invalid"), ("timezone", {"tz": "Mars/Base"}, "timezone_invalid"),
           ("wifi_add", {"ssid": "Office", "password": "short"}, "wifi_password_invalid"),
           ("citadel_url", {"url": "https://citadel.example.org/path"}, "url_invalid"), ("screen_timeout", {"seconds": "7"}, "timeout_invalid"),
           ("message", {"text": ""}, "message_invalid")]
    for kind, form, err in bad:
        r = owner_client.post(f"/licenses/{n}/command/{kind}", data={"csrf": csrf, **form})
        assert err in r.headers["location"], kind
    owner_client.post(f"/licenses/{n}/command/message", data={"csrf": csrf, "text": "Ciao"})
    owner_client.post(f"/licenses/{n}/command/wifi_add", data={"csrf": csrf, "ssid": "Office", "password": "secret-pass", "hidden": "1"})
    owner_client.post(f"/licenses/{n}/command/timezone", data={"csrf": csrf, "tz": "Europe/Rome"})
    _, state = dev.checkin()
    cmds = state["commands"]
    assert [c["type"] for c in cmds] == ["message", "wifi_add", "timezone"]
    assert cmds[1]["args"] == {"ssid": "Office", "password": "secret-pass", "hidden": True}
    ids = [c["id"] for c in cmds]
    # results: ok, failed; the third not reported yet is sent again
    _, state = dev.checkin(extra={"results": [{"id": ids[0], "ok": True}, {"id": ids[1], "ok": False, "error": "no such network"},
                                             {"id": 999999, "ok": True}]})
    assert [c["id"] for c in state["commands"]] == [ids[2]]
    page = owner_client.get(f"/licenses/{n}").text
    assert "no such network" in page and "secret-pass" not in page and "Pending" in page
    # another license cannot report on these
    import sqlite3
    conn = sqlite3.connect(cfg.db_path)
    assert conn.execute("SELECT args FROM commands WHERE id = ?", (ids[1],)).fetchone()[0].count("secret-pass") == 0
    conn.execute("UPDATE commands SET created_at = created_at - 8 * 86400 WHERE id = ?", (ids[2],))
    conn.commit()
    _, state = dev.checkin()
    assert state["commands"] == []
    assert "Expired" in owner_client.get(f"/licenses/{n}").text
    log = owner_client.get("/logs?category=commands").text        # commands are in the aggregated log
    assert all(f"#{i}" in log for i in ids) and "secret-pass" not in log


def test_apps_inventory_and_install(cfg, owner_client, app):
    import hashlib
    from tests.apkfactory import apk as make_apk
    from tests.test_imaging import upload
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    data = make_apk("org.example.kiosk", 7, "7.0")
    upload(owner_client, data)
    page = owner_client.get(f"/licenses/{n}").text
    assert "Sentinel 0.7" in page and "org.example.kiosk:7" in page
    inv = [{"p": "org.example.kiosk", "v": 6, "n": "6.0", "l": "Kiosk", "e": True, "s": False, "b": True, "x": "dropped"},
           {"p": "not a package", "v": 1}]
    dev.checkin(extra={"apps": inv})
    page = owner_client.get(f"/licenses/{n}").text
    assert "Kiosk" in page and "not a package" not in page and "Allow uninstall" in page
    csrf = csrf_of(page)
    r = owner_client.post(f"/licenses/{n}/command/app_install", data={"csrf": csrf, "ref": "org.example.kiosk:99"})
    assert "app_unknown" in r.headers["location"] and r.headers["location"].endswith("#apps")
    r = owner_client.post(f"/licenses/{n}/command/app_permission",
                          data={"csrf": csrf, "package": "org.example.kiosk", "permission": "android.permission.CAMERA", "state": "maybe"})
    assert "permission_invalid" in r.headers["location"]
    owner_client.post(f"/licenses/{n}/command/app_install", data={"csrf": csrf, "ref": "org.example.kiosk:7"})
    owner_client.post(f"/licenses/{n}/command/app_disable", data={"csrf": csrf, "package": "org.example.kiosk"})
    _, state = dev.checkin()
    inst, dis = state["commands"]
    assert dis == {"id": dis["id"], "type": "app_disable", "args": {"package": "org.example.kiosk"}}
    a = inst["args"]
    assert a["sha256"] == hashlib.sha256(data).hexdigest() and a["size"] == len(data) and a["version_code"] == 7
    # only with the right token
    r = api.get(a["url"])
    assert r.status_code == 200 and r.content == data
    assert api.get(a["url"].replace("t=", "t=x")).status_code == 403
    assert api.get(a["url"].replace("/7.apk", "/8.apk")).status_code == 403
    other = new_license(owner_client)
    assert api.get(a["url"].replace(f"/{n:04d}/", f"/{int(other):04d}/")).status_code == 403


def test_shell_owner_only_with_output(cfg, owner_client, app):
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    page = owner_client.get(f"/licenses/{n}").text
    csrf = csrf_of(page)
    assert "command/shell" in page
    r = owner_client.post(f"/licenses/{n}/command/shell", data={"csrf": csrf, "cmd": "id", "timeout": "500"})
    assert "shell_invalid" in r.headers["location"]
    owner_client.post(f"/licenses/{n}/command/shell", data={"csrf": csrf, "cmd": "echo <b>hi</b>", "timeout": "10"})
    _, state = dev.checkin()
    (cmd,) = state["commands"]
    assert cmd["args"] == {"cmd": "echo <b>hi</b>", "timeout": 10}
    dev.checkin(extra={"results": [{"id": cmd["id"], "ok": True, "output": "<b>hi</b>\n", "exit": 0}]})
    page = owner_client.get(f"/licenses/{n}").text
    assert "&lt;b&gt;hi&lt;/b&gt;" in page and "exit 0" in page
    admin = client_for(app)
    login(admin, "alice", create_admin(owner_client))
    page = admin.get(f"/licenses/{n}").text
    assert "command/shell" not in page
    assert admin.post(f"/licenses/{n}/command/shell", data={"csrf": csrf_of(page), "cmd": "id"}).status_code == 403


def test_live_channel(cfg, owner_client, app):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from citadel import live
    from citadel.protocol import b64u, unb64u
    from citadel.web.routes_api import live_signing
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    lic = dev.license
    # wrong key: refused
    with api.websocket_connect("/api/v1/live") as ws:
        hello = ws.receive_json()
        other = ec.generate_private_key(ec.SECP256R1())
        sig = other.sign(live_signing(lic, unb64u(hello["nonce"])), ec.ECDSA(hashes.SHA256()))
        ws.send_json({"t": "auth", "license": lic, "sig": b64u(sig)})
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_json()
        assert e.value.code == 4401
    assert not live.connected(n)
    with api.websocket_connect("/api/v1/live") as ws:
        hello = ws.receive_json()
        assert hello["heartbeat"] == live.HEARTBEAT
        sig = dev.key.sign(live_signing(lic, unb64u(hello["nonce"])), ec.ECDSA(hashes.SHA256()))
        ws.send_json({"t": "auth", "license": lic, "sig": b64u(sig)})
        assert ws.receive_json() == {"t": "ok"}
        assert live.connected(n)
        # opening the page asks for live status; a command wakes the tablet
        page = owner_client.get(f"/licenses/{n}").text
        assert ws.receive_json()["t"] == "live"
        owner_client.post(f"/licenses/{n}/command/message", data={"csrf": csrf_of(page), "text": "Ciao"})
        assert ws.receive_json() == {"t": "sync"}
        ws.send_json({"t": "status", "status": {"battery": 42, "evil_field": 1}})
        ws.send_json({"t": "hb"})
        import time
        for _ in range(50):
            if "42%" in owner_client.get(f"/licenses/{n}/live/device").text:
                break
            time.sleep(0.05)
        part = owner_client.get(f"/licenses/{n}/live/device").text
        assert "42%" in part and "evil_field" not in part and "<html" not in part
        assert "Ciao" in owner_client.get(f"/licenses/{n}/live/commands").text
    assert owner_client.get(f"/licenses/{n}/live/nothing").status_code == 404


def _live_device(api, dev):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    from citadel.protocol import b64u, unb64u
    from citadel.web.routes_api import live_signing
    ws = api.websocket_connect("/api/v1/live").__enter__()
    hello = ws.receive_json()
    sig = dev.key.sign(live_signing(dev.license, unb64u(hello["nonce"])), ec.ECDSA(hashes.SHA256()))
    ws.send_json({"t": "auth", "license": dev.license, "sig": b64u(sig)})
    assert ws.receive_json() == {"t": "ok"}
    return ws


def test_terminal_through_the_live_channel(cfg, owner_client, app):
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    page = owner_client.get(f"/licenses/{n}").text
    assert 'data-terminal="/licenses/' in page
    origin = {"origin": "http://testserver"}
    # from another site: refused before accepting
    with pytest.raises(WebSocketDisconnect):
        with owner_client.websocket_connect(f"/licenses/{n}/terminal", headers={"origin": "https://evil.example"}) as b:
            b.receive_json()
    # tablet offline
    with owner_client.websocket_connect(f"/licenses/{n}/terminal", headers=origin) as b:
        assert b.receive_json() == {"t": "error", "msg": "offline"}
    tab = _live_device(api, dev)
    try:
        with owner_client.websocket_connect(f"/licenses/{n}/terminal", headers=origin) as b:
            m = tab.receive_json()
            while m["t"] != "shell_open":
                m = tab.receive_json()
            auth = dev.open(m["auth"], "shell")              # signed by the instance key
            assert auth["sid"] == m["sid"] and auth["license"] == dev.license
            b.send_json({"t": "in", "data": "id\n"})
            assert tab.receive_json() == {"t": "shell_in", "sid": m["sid"], "data": "id\n"}
            tab.send_json({"t": "shell_out", "sid": m["sid"], "data": "uid=10170\n"})
            tab.send_json({"t": "shell_out", "sid": "someone-else", "data": "leak"})
            assert b.receive_json() == {"t": "shell_out", "data": "uid=10170\n"}
            b.send_json({"t": "interrupt"})
            assert tab.receive_json() == {"t": "shell_restart", "sid": m["sid"]}
        assert tab.receive_json() == {"t": "shell_close", "sid": m["sid"]}
    finally:
        tab.__exit__(None, None, None)
    log = owner_client.get("/audit").text
    assert "license.terminal_input" in log and "license.terminal_opened" in log
    # an Admin cannot open it
    admin = client_for(app)
    login(admin, "alice", create_admin(owner_client))
    assert 'data-terminal=' not in admin.get(f"/licenses/{n}").text
    with pytest.raises(WebSocketDisconnect):
        with admin.websocket_connect(f"/licenses/{n}/terminal", headers=origin) as b:
            b.receive_json()


def test_adb_tunnel(cfg, owner_client, app):
    from citadel import tunnels
    from citadel.protocol import b64u, unb64u
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    csrf = csrf_of(owner_client.get(f"/licenses/{n}").text)
    # not in maintenance: no tunnel
    r = owner_client.post(f"/licenses/{n}/tunnel", data={"csrf": csrf, "minutes": "10"})
    assert "tunnel_needs_maintenance" in r.headers["location"]
    dev.checkin(status={"maintenance_until": -1, "adb_wifi": "10.0.0.5:40000"})
    assert "tunnel.invalid" in owner_client.post(f"/licenses/{n}/tunnel", data={"csrf": csrf, "minutes": "5"}).headers["location"]
    page = owner_client.post(f"/licenses/{n}/tunnel", data={"csrf": csrf, "minutes": "0"}).text
    token = re.search(r"--token (lvt_[\w-]+)", page).group(1)
    with pytest.raises(WebSocketDisconnect):                         # wrong token
        with api.websocket_connect("/api/v1/tunnel", headers={"authorization": "Bearer lvt_nope"}) as w:
            w.receive_bytes()
    bearer = {"authorization": f"Bearer {token}"}
    tab = _live_device(api, dev)
    try:
        with api.websocket_connect("/api/v1/tunnel", headers=bearer) as pc:
            m = tab.receive_json()
            while m["t"] != "tun_open":
                m = tab.receive_json()
            auth = dev.open(m["auth"], "tunnel")
            assert auth["sid"] == m["sid"] and auth["license"] == dev.license
            tab.send_json({"t": "tun_ok", "sid": m["sid"]})
            pc.send_bytes(b"CNXN\x00\x01")
            assert unb64u(tab.receive_json()["data"]) == b"CNXN\x00\x01"
            tab.send_json({"t": "tun_data", "sid": m["sid"], "data": b64u(b"OKAY")})
            assert pc.receive_bytes() == b"OKAY"
            c = db.connect(cfg.db_path)
            assert tunnels.active(c, n)[0]["connections"] == 1 and tunnels.active(c, n)[0]["expires_at"] is None
            c.close()
            # closed from the page: the connection drops
            tid = tunnels.active(db.connect(cfg.db_path), n)[0]["id"]
            assert owner_client.post(f"/licenses/{n}/tunnel/{tid}/close", data={"csrf": csrf}).status_code == 303
            with pytest.raises(WebSocketDisconnect):
                pc.receive_bytes()
        m = tab.receive_json()
        while m["t"] != "tun_close":
            m = tab.receive_json()
    finally:
        tab.__exit__(None, None, None)
    with pytest.raises(WebSocketDisconnect):                         # closed token no longer works
        with api.websocket_connect("/api/v1/tunnel", headers=bearer) as w:
            w.receive_bytes()
    log = owner_client.get("/logs").text
    assert "license.tunnel_opened" in log or "Tunnel adb aperto" in log or "adb tunnel opened" in log


def test_diagnostics_screenshot_logcat_history(cfg, owner_client, app):
    import base64, time as _t
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    page = owner_client.get(f"/licenses/{n}")
    csrf = csrf_of(page.text)
    assert owner_client.post(f"/licenses/{n}/command/logcat", data={"csrf": csrf, "lines": "7", "level": "W"}).status_code == 303
    assert "command.logcat_invalid" in owner_client.post(f"/licenses/{n}/command/logcat",
                                                         data={"csrf": csrf, "lines": "7", "level": "W"}).headers["location"]
    owner_client.post(f"/licenses/{n}/command/logcat", data={"csrf": csrf, "lines": "300", "level": "E", "filter": "LVS"})
    owner_client.post(f"/licenses/{n}/command/screenshot", data={"csrf": csrf})
    # the full log (all apps, through LVS Logs) is for the Owner only
    admin = client_for(app)
    login(admin, "alice", create_admin(owner_client))
    acsrf = csrf_of(admin.get(f"/licenses/{n}").text)
    assert admin.post(f"/licenses/{n}/command/logcat", data={"csrf": acsrf, "lines": "100", "level": "W", "full": "1"}).status_code == 403
    assert admin.post(f"/licenses/{n}/command/logcat", data={"csrf": acsrf, "lines": "100", "level": "W"}).status_code == 303
    _, state = dev.checkin(status={"battery": 80, "charging": True, "storage_free": 5, "storage_total": 9})
    kinds = {c["type"]: c for c in state["commands"]}
    logcats = [c["args"] for c in state["commands"] if c["type"] == "logcat"]
    assert {"lines": 300, "level": "E", "filter": "LVS"} in logcats and {"lines": 100, "level": "W", "filter": ""} in logcats
    shot = kinds["screenshot"]["id"]
    jpeg = b"\xff\xd8\xff\xe0" + b"x" * 100
    tab = _live_device(api, dev)
    try:
        tab.send_json({"t": "screenshot", "id": shot, "data": base64.b64encode(b"not a jpeg").decode()})
        tab.send_json({"t": "screenshot", "id": kinds["logcat"]["id"], "data": base64.b64encode(jpeg).decode()})
        tab.send_json({"t": "screenshot", "id": shot, "data": base64.b64encode(jpeg).decode()})
        tab.send_json({"t": "hb"})
        _t.sleep(0.3)
    finally:
        tab.__exit__(None, None, None)
    assert owner_client.get(f"/licenses/{n}/screens/{shot}.jpg").content == jpeg
    assert owner_client.get(f"/licenses/{n}/screens/{kinds['logcat']['id']}.jpg").status_code == 404
    dev.checkin(extra={"results": [{"id": shot, "ok": True}, {"id": kinds["logcat"]["id"], "ok": True, "output": "E LVS: boom", "exit": 0}]})
    page = owner_client.get(f"/licenses/{n}").text
    assert f"/screens/{shot}.jpg" in page and "E LVS: boom" in page
    assert client_for(app).get(f"/licenses/{n}/screens/{shot}.jpg").status_code in (302, 303, 401)
    # status history: one sample per 5 minutes
    import sqlite3
    conn = sqlite3.connect(cfg.db_path)
    assert conn.execute("SELECT COUNT(*) FROM samples WHERE license = ?", (n,)).fetchone()[0] == 1
    conn.execute("UPDATE samples SET ts = ts - 3600 WHERE license = ?", (n,)); conn.commit()
    dev.checkin(status={"battery": 60, "charging": False})
    assert conn.execute("SELECT COUNT(*) FROM samples WHERE license = ?", (n,)).fetchone()[0] == 2
    assert 'class="chart"' in owner_client.get(f"/licenses/{n}").text
    for r in ("30d", "1y", "all", "bogus"):
        assert 'class="chart"' in owner_client.get(f"/licenses/{n}?battery={r}").text

    # retention: default keeps everything
    from citadel import retention
    c = db.connect(cfg.db_path)
    assert retention.load(c).keeps_all and retention.apply(c, cfg.data_dir) == {"screens": 0, "samples": 0, "commands": 0, "audit": 0}
    # keep the screenshot, then a policy of 7 days for everything with the clock 30 days ahead
    assert owner_client.post(f"/licenses/{n}/screens/{shot}/keep", data={"csrf": csrf, "keep": "1"}).status_code == 303
    assert c.execute("SELECT keep FROM commands WHERE id = ?", (shot,)).fetchone()[0] == 1
    admin_csrf = csrf_of(owner_client.get("/admin/instance").text)
    assert owner_client.post("/admin/instance/retention", data={"csrf": admin_csrf, "screens_days": "3",
                             "samples_days": "0", "commands_days": "0", "audit_days": "0", "screens_mb": "0"}).status_code == 400
    assert owner_client.post("/admin/instance/retention", data={"csrf": admin_csrf, "screens_days": "7", "samples_days": "7",
                             "commands_days": "7", "audit_days": "7", "screens_mb": "100"}).status_code == 303
    assert "instance.retention" in [r[0] for r in c.execute("SELECT action FROM audit")]
    later = db.now() + 30 * 86_400
    gone = retention.apply(c, cfg.data_dir, now=later)
    assert gone["samples"] == 2 and gone["audit"] > 0 and gone["commands"] == 1
    assert owner_client.get(f"/licenses/{n}/screens/{shot}.jpg").content == jpeg          # kept
    owner_client.post(f"/licenses/{n}/screens/{shot}/keep", data={"csrf": csrf, "keep": "0"})
    assert retention.apply(c, cfg.data_dir, now=later)["commands"] == 1
    assert owner_client.get(f"/licenses/{n}/screens/{shot}.jpg").status_code == 404
    c.close()


def test_live_page_events():
    import asyncio
    from citadel import live

    async def run():
        w = live.subscribe(77)
        other = live.subscribe(77)
        live.notify(77, "commands")
        live.notify(78, "device")                    # another license: not delivered
        assert await asyncio.wait_for(w.queue.get(), 1) == "commands"
        live.unsubscribe(77, w)
        live.notify(77, "device")
        assert w.queue.empty()
        assert await asyncio.wait_for(other.queue.get(), 1) == "commands"
        assert await asyncio.wait_for(other.queue.get(), 1) == "device"
        live.unsubscribe(77, other)
        assert 77 not in live._watchers
    asyncio.run(run())


def test_revoke_and_offline_unlock(cfg, owner_client, app):
    from citadel.protocol import unlock_code
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    _, state = dev.checkin({"state_seq": dev.state_seq})
    seq0 = state["seq"]
    csrf = csrf_of(owner_client.get(f"/licenses/{n}").text)
    assert owner_client.post(f"/licenses/{n}/unlock", data={"csrf": csrf}).status_code == 403   # not revoked
    assert owner_client.post(f"/licenses/{n}/revoke", data={"csrf": csrf}).status_code == 303
    assert owner_client.post(f"/licenses/{n}/revoke", data={"csrf": csrf}).status_code == 403
    _, state = dev.checkin({"state_seq": dev.state_seq})
    assert state["state"] == "revoked" and state["seq"] == seq0 + 1
    assert "Offline unlock" not in owner_client.get(f"/licenses/{n}").text
    assert owner_client.post(f"/licenses/{n}/unlock", data={"csrf": csrf}).status_code == 303
    page = owner_client.get(f"/licenses/{n}").text
    assert "Offline unlock" in page
    # the code shown is the HMAC of the device's unlock secret for the new state
    code = unlock_code(dev.unlock_secret, dev.license, seq0 + 2)
    assert " ".join(code[i:i + 4] for i in range(0, 12, 4)) in page
    # the QR carries a signed "unlock" state for that seq
    from citadel import licenses as L
    from citadel import db as D
    c = D.connect(cfg.db_path)
    text, code2 = L.offline_unlock(cfg, L.get(c, n))
    c.close()
    assert code2 == code
    p, s = text.removeprefix("LVSU1:").split(".")
    payload = dev.open({"p": p, "s": s}, "unlock")
    assert payload["state"] == "active" and payload["seq"] == seq0 + 2 and payload["license"] == dev.license
    # once the tablet reports the new state, the offline unlock goes away
    _, state = dev.checkin({"state_seq": seq0 + 2})
    assert state["state"] == "active"
    assert "Offline unlock" not in owner_client.get(f"/licenses/{n}").text
    audit = owner_client.get("/audit").text
    assert "license.revoked" in audit and "license.unlocked" in audit


def test_wifi_update_validation():
    """The settings of a saved network: static IP with gateway in the subnet, DNS only there."""
    from citadel import commands as C
    base = {"ssid": "Office", "mac": "random", "metered": "auto", "autojoin": "1", "proxy": "none"}
    a = C.validate("wifi_update", base | {"ip": "dhcp"})
    assert a == {"ssid": "Office", "hidden": False, "autojoin": True, "mac": "random", "metered": "auto",
                 "ip": "dhcp", "proxy": "none"}
    a = C.validate("wifi_update", base | {"ip": "static", "address": "192.168.1.50", "prefix": "24",
                                          "gateway": "192.168.1.1", "dns1": "1.1.1.1", "dns2": "2606:4700::1111"})
    assert a["address"] == "192.168.1.50" and a["prefix"] == 24 and a["dns"] == ["1.1.1.1", "2606:4700::1111"]
    assert "password" not in a
    for bad in ({"address": "192.168.1.300", "prefix": "24"}, {"address": "192.168.1.0", "prefix": "24"},
                {"address": "192.168.1.50", "prefix": "33"}, {"address": "192.168.1.50", "prefix": "24", "gateway": "10.0.0.1"},
                {"address": "192.168.1.50", "prefix": "24", "gateway": "192.168.1.50"},
                {"address": "192.168.1.50", "prefix": "24", "dns1": "dns.google"}):
        with pytest.raises(C.Invalid):
            C.validate("wifi_update", base | {"ip": "static"} | bad)
    a = C.validate("wifi_update", base | {"ip": "dhcp", "proxy": "manual", "proxy_host": "proxy.lan", "proxy_port": "3128",
                                          "proxy_exclude": "example.com, *.local", "password": "12345678"})
    assert a["proxy_exclude"] == "example.com,*.local" and a["password"] == "12345678"
    assert "🔒" in C.summary("wifi_update", a) and "12345678" not in C.summary("wifi_update", a)
    for bad in ({"proxy": "manual", "proxy_host": "bad host", "proxy_port": "1"}, {"proxy": "pac", "proxy_pac": "ftp://x"},
                {"mac": "other"}, {"password": "short"}):
        with pytest.raises(C.Invalid):
            C.validate("wifi_update", base | {"ip": "dhcp"} | bad)


def test_several_licenses_and_the_qr_sheet(cfg, owner_client):
    c = owner_client
    new_license(c, "3")
    csrf = csrf_of(c.get("/licenses").text)
    r = c.post("/licenses", data={"csrf": csrf, "number": "2", "label": "Room {n}", "notes": "B wing", "count": "4"})
    assert r.status_code == 303
    loc = r.headers["location"]
    assert "sheet=2-6" in loc                                   # 3 is taken: 2, 4, 5, 6
    page = c.get(loc).text
    assert "4 licenses created, 0002 to 0006." in page and "/licenses/sheet?n=2-6" in page
    conn = db.connect(cfg.db_path)
    try:
        rows = conn.execute("SELECT number, label, notes FROM licenses WHERE number != 3 ORDER BY number").fetchall()
    finally:
        conn.close()
    assert [tuple(r) for r in rows] == [(2, "Room 1", "B wing"), (4, "Room 2", "B wing"), (5, "Room 3", "B wing"),
                                        (6, "Room 4", "B wing")]

    sheet = c.get("/licenses/sheet?n=2-6").text
    assert sheet.count('class="tile"') == 5 and sheet.count('class="page"') == 1     # 2-6 includes 3
    assert "Room 4" in sheet and "<svg" in sheet and "A4 pages: 1" in sheet
    assert c.get("/licenses/sheet?pending=1").text.count('class="tile"') == 5
    assert "Print codes (5)" in c.get("/licenses").text
    assert "Activation codes printed" in c.get("/logs").text
    assert c.get("/licenses/sheet?n=abc,9-x").text.count('class="tile"') == 0

    # checked: count, not enough free numbers
    for count, err in (("0", "Choose between 1 and 100"), ("101", "Choose between 1 and 100")):
        assert err in c.post("/licenses", data={"csrf": csrf, "number": "", "label": "", "notes": "", "count": count}).text
    r = c.post("/licenses", data={"csrf": csrf, "number": "9998", "label": "", "notes": "", "count": "3"})
    assert r.status_code == 400 and "Not enough free numbers" in r.text
