import pyotp

from citadel import db
from tests.conftest import ORIGIN, PASSWORD, client_for, csrf_of


def login(client, username="owner", password=PASSWORD):
    return client.post("/login", data={"username": username, "password": password, "next": "/"})


def test_login_logout(app, owner_client):
    c = client_for(app)
    assert c.get("/").headers["location"].startswith("/login")
    assert login(c, password="wrong password!").status_code == 400
    r = login(c)
    assert r.status_code == 303
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    page = c.get("/")
    assert page.status_code == 200
    assert c.post("/logout", data={}).status_code == 403            # CSRF required
    assert c.post("/logout", data={"csrf": csrf_of(page.text)}).status_code == 303
    assert c.get("/").status_code == 303


def test_next_must_be_local(app, owner_client):
    c = client_for(app)
    r = c.post("/login", data={"username": "owner", "password": PASSWORD, "next": "//evil.example/x"})
    assert r.headers["location"] == "/"


def test_login_throttling(app, owner_client):
    c = client_for(app)
    for _ in range(10):
        login(c, password="wrong password!")
    assert login(c).status_code == 429


def test_totp_flow(cfg, app, owner_client):
    csrf = csrf_of(owner_client.get("/account").text)
    owner_client.post("/account/totp/start", data={"csrf": csrf})
    conn = db.connect(cfg.db_path)
    secret = conn.execute("SELECT totp_secret FROM users WHERE username = 'owner'").fetchone()[0]
    assert "<svg" in owner_client.get("/account").text
    assert owner_client.post("/account/totp/confirm", data={"csrf": csrf, "code": "000000"}).status_code == 400
    r = owner_client.post("/account/totp/confirm", data={"csrf": csrf, "code": pyotp.TOTP(secret).now()})
    assert r.status_code == 303

    c = client_for(app)
    r = login(c)
    assert r.headers["location"].startswith("/login/totp")
    assert c.get("/").status_code == 303                       # half-signed-in is not signed in
    assert c.post("/login/totp", data={"code": "000000", "next": "/"}).status_code == 400
    r = c.post("/login/totp", data={"code": pyotp.TOTP(secret).now(), "next": "/"})
    assert r.status_code == 303 and c.get("/").status_code == 200

    # turning it off needs the password
    assert owner_client.post("/account/totp/disable", data={"csrf": csrf, "current": "nope"}).status_code == 400
    assert owner_client.post("/account/totp/disable", data={"csrf": csrf, "current": PASSWORD}).status_code == 303
    assert login(client_for(app)).headers["location"] == "/"


def test_password_change_signs_out_other_sessions(app, owner_client):
    other = client_for(app)
    login(other)
    assert other.get("/").status_code == 200
    csrf = csrf_of(owner_client.get("/account").text)
    new = "another long password"
    r = owner_client.post("/account/password", data={"csrf": csrf, "current": PASSWORD, "password": new, "password2": new})
    assert r.status_code == 303
    assert owner_client.get("/").status_code == 200
    assert other.get("/").status_code == 303
    assert login(client_for(app), password=new).status_code == 303


def test_passkey_endpoints(owner_client):
    csrf = csrf_of(owner_client.get("/account").text)
    assert owner_client.post("/account/passkeys/options").status_code == 403      # CSRF header required
    r = owner_client.post("/account/passkeys/options", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200
    opts = r.json()
    assert opts["rp"]["id"] == "testserver" and opts["challenge"]
    assert opts["authenticatorSelection"]["userVerification"] == "required"
    bad = owner_client.post("/account/passkeys/verify", headers={"X-CSRF-Token": csrf},
                            json={"credential": {"id": "x"}, "name": "k"})
    assert bad.status_code == 400
    r = owner_client.post("/login/passkey/options")
    assert r.status_code == 200 and r.json()["challenge"]
    assert owner_client.post("/login/passkey/verify", json={"credential": {"id": "AAAA", "rawId": "AAAA"}}).status_code == 400


def test_security_headers(owner_client):
    r = owner_client.get("/")
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
