import stat

from tests.conftest import ORIGIN, PASSWORD, setup_code


def test_everything_redirects_to_setup_before_owner_exists(client):
    for path in ("/", "/login", "/audit", "/admin/users"):
        r = client.get(path)
        assert r.status_code == 303 and r.headers["location"] == "/setup"
    assert client.get("/healthz").status_code in (200, 503)      # answers, never redirects
    assert client.get("/setup").status_code == 200


def test_wrong_code_is_rejected_and_throttled(cfg, client):
    setup_code(cfg)
    r = client.post("/setup/code", data={"code": "AAAA-BBBB-CCCC-DDDD"})
    assert r.status_code == 400
    for _ in range(10):
        client.post("/setup/code", data={"code": "nope"})
    assert client.post("/setup/code", data={"code": setup_code(cfg)}).status_code == 429


def test_finish_requires_the_code_step(cfg, client):
    r = client.post("/setup/finish", data={"instance_name": "x", "public_url": ORIGIN, "username": "a",
                                           "password": PASSWORD, "password2": PASSWORD})
    assert r.status_code == 303 and r.headers["location"] == "/setup"


def test_code_is_normalised(cfg, client):
    code = setup_code(cfg).lower().replace("-", " ")
    assert client.post("/setup/code", data={"code": code}).status_code == 303


def test_full_setup(cfg, owner_client):
    r = owner_client.get("/")
    assert r.status_code == 200 and "Test" in r.text
    key = cfg.keys_dir / "instance-p256.pem"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    # the wizard is closed for good
    assert owner_client.get("/setup").headers["location"] == "/"
    assert owner_client.post("/setup/code", data={"code": "x"}).headers["location"] == "/"
    assert "instance.setup" in owner_client.get("/audit").text


def test_setup_validation(cfg, client):
    client.post("/setup/code", data={"code": setup_code(cfg)})
    base = {"instance_name": "T", "public_url": ORIGIN, "username": "o", "password": PASSWORD, "password2": PASSWORD}
    for field, value in (("public_url", "citadel.example.com"), ("public_url", "https://x.example/path"),
                         ("password", "short"), ("password2", "different password"), ("instance_name", "")):
        r = client.post("/setup/finish", data={**base, field: value})
        assert r.status_code == 400, (field, value)


def test_cross_origin_post_is_refused(cfg, app):
    from fastapi.testclient import TestClient
    evil = TestClient(app, base_url=ORIGIN, headers={"Origin": "https://evil.example"}, follow_redirects=False)
    assert evil.post("/setup/code", data={"code": setup_code(cfg)}).status_code == 403
    bare = TestClient(app, base_url=ORIGIN, follow_redirects=False)
    assert bare.post("/setup/code", data={"code": setup_code(cfg)}).status_code == 403


def test_healthz_and_the_worker_thread(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:                 # runs the lifespan: instance key and worker thread
        r = c.get("/healthz")
        body = r.json()
        assert r.status_code == 200 and body["status"] in ("ok", "low"), body
        assert body["checks"]["database"] == body["checks"]["key"] == body["checks"]["worker"] == "ok"
        assert set(body) == {"status", "checks"} and r.headers["cache-control"] == "no-store"
        app.state.worker.shutdown()
        r = c.get("/healthz")
        assert r.status_code == 503 and r.json()["checks"]["worker"] == "fail"
