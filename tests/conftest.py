import re

import pytest
from fastapi.testclient import TestClient

from citadel import db
from citadel.config import Config
from citadel.web.app import create_app, issue_setup_code

ORIGIN = "http://testserver"
PASSWORD = "correct horse battery"


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path, port=8000, host="127.0.0.1", public_url="", trusted_proxies="*")


@pytest.fixture
def app(cfg):
    return create_app(cfg)


def client_for(app):
    return TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}, follow_redirects=False)


@pytest.fixture
def client(app):
    return client_for(app)


def setup_code(cfg) -> str:
    conn = db.connect(cfg.db_path)
    try:
        return issue_setup_code(conn)
    finally:
        conn.close()


def csrf_of(html: str) -> str:
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


@pytest.fixture
def owner_client(cfg, client):
    """A client signed in as the Owner of a freshly set-up instance."""
    r = client.post("/setup/code", data={"code": setup_code(cfg)})
    assert r.status_code == 303
    r = client.post("/setup/finish", data={
        "instance_name": "Test", "public_url": ORIGIN, "username": "owner",
        "password": PASSWORD, "password2": PASSWORD, "locale": "en"})
    assert r.status_code == 303, r.text
    return client
