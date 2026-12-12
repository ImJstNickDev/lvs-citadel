"""The Overview's "Instance ready?" card: the public URL as tablets reach it, release, base
archive, Sentinel, wallpapers, backups, disk, worker."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from citadel import db, readiness
from citadel.imaging import catalog
from tests.apkfactory import apk as make_apk
from tests.conftest import csrf_of
from tests.test_imaging import add_branding, add_release, needs_e2fs, run_worker, upload


@pytest.fixture
def server():
    """A tiny HTTP server answering /healthz with whatever the test sets."""
    answer = {"code": 200, "body": b'{"status": "ok"}'}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(answer["code"])
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(answer["body"])

        def log_message(self, format, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", answer
    httpd.shutdown()


def test_probe(server):
    url, answer = server
    assert readiness.probe(url)["ok"]
    answer.update(code=503, body=b'{"status": "fail"}')       # Citadel answering, something else is wrong
    assert readiness.probe(url)["ok"]
    answer.update(code=200, body=b"<html>proxy page</html>")
    assert readiness.probe(url)["reason"] == "not_citadel"
    answer.update(code=502, body=b"Bad Gateway")
    assert readiness.probe(url)["reason"] == "not_citadel"
    assert readiness.probe("http://127.0.0.1:1")["reason"] == "unreachable"


def _set(cfg, key, value):
    conn = db.connect(cfg.db_path)
    db.set_setting(conn, key, value)
    conn.close()


def test_card_on_a_new_instance(cfg, owner_client, monkeypatch):
    c = owner_client
    page = c.get("/").text
    assert 'id="ready"' in page and 'data-ready="fail"' in page
    for key in ("url", "release", "sentinel", "branding", "backup"):
        assert f'data-check="{key}"' in page
    assert "is not HTTPS" in page                        # the test instance is http://testserver
    assert "no image can be built" in page and "Not in the app catalogue" in page
    assert "No passphrase yet" in page and 'href="/admin/backup"' in page

    # an HTTPS URL: unknown until probed, then what the probe found
    _set(cfg, "public_url", "https://citadel.example.org")
    assert "not checked yet" in c.get("/").text
    monkeypatch.setattr(readiness, "probe", lambda url: {"at": 1, "url": url, "ok": False, "reason": "tls"})
    r = c.post("/readiness/check", data={"csrf": csrf_of(page)})
    assert r.status_code == 303 and r.headers["location"] == "/#ready"
    assert "the certificate is not valid" in c.get("/").text
    monkeypatch.setattr(readiness, "probe", lambda url: {"at": 1, "url": url, "ok": True, "reason": ""})
    c.post("/readiness/check", data={"csrf": csrf_of(page)})
    assert "answers with a valid certificate" in c.get("/").text

    # a URL on this machine is only for development releases
    _set(cfg, "public_url", "http://127.0.0.1:18080")
    assert "only development releases can reach it" in c.get("/").text


def test_probe_due(cfg, owner_client):
    conn = db.connect(cfg.db_path)
    try:
        db.set_setting(conn, "public_url", "https://citadel.example.org")
        assert readiness.probe_due(conn, cfg)
        db.set_setting(conn, "url_probe", json.dumps({"at": 2**40, "url": "https://citadel.example.org", "ok": True}))
        assert not readiness.probe_due(conn, cfg)
        db.set_setting(conn, "public_url", "https://other.example.org")        # changed: probe again
        assert readiness.probe_due(conn, cfg)
        db.set_setting(conn, "public_url", "http://127.0.0.1:18080")
        assert readiness.probe_now(conn, cfg)["reason"] == "skipped"            # never probes a local URL
    finally:
        conn.close()


@needs_e2fs
def test_card_when_images_are_ready(cfg, owner_client):
    c = owner_client
    rel = add_release(cfg)
    upload(c, make_apk(catalog.SENTINEL, 20, "0.2.0"))
    add_branding(cfg)
    page = c.get("/").text
    assert f"Not built yet for {rel.name}" in page and "0.2.0 in the app catalogue" in page
    assert "every image gets the tablet" in page
    c.post(f"/images/{rel.name}/base", data={"csrf": csrf_of(page)})
    run_worker(cfg)
    assert f"Built for {rel.name}" in c.get("/").text
    (cfg.branding_dir / "branding.json").write_text("{not json")
    assert "wallpaper settings have an error" in c.get("/").text
