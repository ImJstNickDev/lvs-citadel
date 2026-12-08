import re

from tests.conftest import client_for, csrf_of
from tests.test_auth import login


def create_admin(owner_client, name="alice"):
    csrf = csrf_of(owner_client.get("/admin/users").text)
    r = owner_client.post("/admin/users", data={"csrf": csrf, "username": name})
    assert r.status_code == 200
    return re.search(r'class="mono big-secret">([^<]+)<', r.text).group(1)


def test_admin_cannot_administer_the_instance(app, owner_client):
    temp = create_admin(owner_client)
    a = client_for(app)
    assert login(a, "alice", temp).status_code == 303
    for path in ("/", "/audit", "/account"):
        assert a.get(path).status_code == 200, path
    assert "Administration" not in a.get("/").text
    for path in ("/admin/users", "/admin/instance"):
        assert a.get(path).status_code == 403, path
    csrf = csrf_of(a.get("/account").text)
    assert a.post("/admin/users", data={"csrf": csrf, "username": "mallory"}).status_code == 403
    assert a.post("/admin/instance", data={"csrf": csrf, "instance_name": "x", "public_url": "http://x"}).status_code == 403


def test_owner_is_protected(cfg, owner_client):
    csrf = csrf_of(owner_client.get("/admin/users").text)
    for action in ("disable", "delete", "reset-password", "reset-2fa"):
        assert owner_client.post(f"/admin/users/1/{action}", data={"csrf": csrf}).status_code == 403


def test_disable_and_reset(app, owner_client):
    temp = create_admin(owner_client, "bob")
    b = client_for(app)
    login(b, "bob", temp)
    assert b.get("/").status_code == 200
    csrf = csrf_of(owner_client.get("/admin/users").text)
    owner_client.post("/admin/users/2/disable", data={"csrf": csrf})
    assert b.get("/").status_code == 303                                   # session killed
    assert login(client_for(app), "bob", temp).status_code == 400          # cannot sign in
    owner_client.post("/admin/users/2/enable", data={"csrf": csrf})
    r = owner_client.post("/admin/users/2/reset-password", data={"csrf": csrf})
    new = re.search(r'class="mono big-secret">([^<]+)<', r.text).group(1)
    assert login(client_for(app), "bob", temp).status_code == 400
    assert login(client_for(app), "bob", new).status_code == 303
    assert "user.reset-password" in owner_client.get("/audit").text


def test_single_owner_and_duplicate_names(owner_client):
    csrf = csrf_of(owner_client.get("/admin/users").text)
    assert owner_client.post("/admin/users", data={"csrf": csrf, "username": "OWNER"}).status_code == 400


def test_instance_settings(owner_client):
    csrf = csrf_of(owner_client.get("/admin/instance").text)
    assert owner_client.post("/admin/instance", data={"csrf": csrf, "instance_name": "N", "public_url": "nope"}).status_code == 400
    r = owner_client.post("/admin/instance", data={"csrf": csrf, "instance_name": "New name", "public_url": "https://c.example.com"})
    assert r.status_code == 303
    assert "New name" in owner_client.get("/").text


def test_language(app, owner_client):
    c = client_for(app)
    c.cookies.set("citadel_lang", "it")
    assert "Accedi" in c.get("/login").text
    assert "Sign in" in client_for(app).get("/login", headers={"Accept-Language": "en-US"}).text
    assert "Accedi" in client_for(app).get("/login", headers={"Accept-Language": "it-IT,it;q=0.9"}).text
