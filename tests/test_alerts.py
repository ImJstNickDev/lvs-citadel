"""ntfy alerts: off by default, URL (+ credentials) is enough, each problem sent once."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from citadel import alerts, db
from tests.conftest import csrf_of
from tests.test_licenses import new_license


class Ntfy:
    """A fake ntfy server: keeps what was published; `status` is what it answers."""

    def __init__(self):
        self.got, self.status = [], 200
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.got.append({"path": self.path, "auth": self.headers.get("Authorization"), **json.loads(body)})
                self.send_response(outer.status)
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, format, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/lvs-test"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()


@pytest.fixture
def ntfy():
    n = Ntfy()
    yield n
    n.httpd.shutdown()


def save(c, **form):
    data = {"csrf": csrf_of(c.get("/admin/alerts").text), "auth": "none", "offline_minutes": "60",
            **{f"ev_{e}": "1" for e in alerts.EVENTS if e != "tablet_online"}, **form}
    return c.post("/admin/alerts", data=data)


def test_settings_and_test_message(cfg, owner_client, ntfy):
    c = owner_client
    page = c.get("/admin/alerts").text
    assert "Alerts are off" in page
    conn = db.connect(cfg.db_path)
    s = alerts.settings(conn)
    conn.close()
    assert not s["enabled"] and set(s["events"]) == set(alerts.EVENTS) - {"tablet_online"}

    assert "error=alerts.url_invalid" in save(c, enabled="1", url="not a url").headers["location"]
    assert "error=alerts.auth_missing" in save(c, enabled="1", url=ntfy.url, auth="token").headers["location"]
    assert save(c, enabled="1", url=ntfy.url, auth="token", token="tk_secret").headers["location"].endswith("notice=common.saved")
    assert save(c, enabled="1", url=ntfy.url, auth="token", token="").status_code == 303      # empty keeps the token
    page = c.get("/admin/alerts").text
    assert "Alerts are on" in page and "tk_secret" not in page

    r = c.post("/admin/alerts/test", data={"csrf": csrf_of(page)})
    assert r.headers["location"].endswith("notice=alerts.test_sent#test")
    m = ntfy.got[-1]
    assert m["path"] == "/" and m["topic"] == "lvs-test" and m["title"] == "LVS Citadel: test"
    assert m["auth"] == "Bearer tk_secret" and m["tags"] == ["bell"]

    save(c, enabled="1", url=ntfy.url, auth="basic", user="me", password="pw")
    ntfy.status = 401
    r = c.post("/admin/alerts/test", data={"csrf": csrf_of(page)})
    assert "test_error=unauthorized" in r.headers["location"]
    assert ntfy.got[-1]["auth"].startswith("Basic ")
    page = c.get("/admin/alerts").text
    assert "Last messages" in page and "unauthorized" in page
    assert "Alert settings changed" in c.get("/logs").text


def test_each_problem_once(cfg, owner_client, ntfy):
    c = owner_client
    n = new_license(c, label="Reception")
    conn = db.connect(cfg.db_path)
    try:
        conn.execute("UPDATE licenses SET activated_at = 1, last_seen = ? WHERE number = ?", (db.now() - 7200, n))
        # off: nothing sent, but the condition is noted (turning alerts on later sends nothing old)
        assert alerts.check(cfg, conn) == 0
        save(c, enabled="1", url=ntfy.url)
        assert alerts.check(cfg, conn) == 0 and ntfy.got == []

        # back, then gone again: one alert, not repeated
        conn.execute("UPDATE licenses SET last_seen = ? WHERE number = ?", (db.now(), n))
        assert alerts.check(cfg, conn) == 0                          # "back online" is off by default
        conn.execute("UPDATE licenses SET last_seen = ? WHERE number = ?", (db.now() - 7200, n))
        assert alerts.check(cfg, conn) == 1
        assert alerts.check(cfg, conn) == 0
        m = ntfy.got[-1]
        assert m["title"] == f"Tablet {n:04d} · Reception offline" and m["priority"] == 4
        assert "click" not in m                                     # only https links (the test origin is http)

        # a failed build after the last check
        conn.execute("INSERT INTO builds (kind, license, release, state, error, created_at, finished_at) "
                     "VALUES ('license', ?, '2026.12.9', 'failed', 'no space', ?, ?)", (n, db.now(), db.now() + 1))
        assert alerts.check(cfg, conn) == 1
        assert ntfy.got[-1]["title"] == f"Image for {n:04d} failed" and ntfy.got[-1]["message"] == "no space"

        # the nightly backup fails
        db.set_setting(conn, "backup_error", json.dumps({"at": db.now(), "error": "disk full"}))
        assert alerts.check(cfg, conn) == 1 and "nightly backup failed" in ntfy.got[-1]["title"]
        assert alerts.check(cfg, conn) == 0

        # wrong activation codes, a burst
        for _ in range(5):
            db.audit(conn, "device.activation_failed", target=f"{n:04d}")
        assert alerts.check(cfg, conn) == 1 and "5 failed activations" in ntfy.got[-1]["message"]

        # battery low while online, then a revoked tablet that calls home
        conn.execute("UPDATE licenses SET last_seen = ?, status = ? WHERE number = ?",
                     (db.now(), json.dumps({"battery": 9, "charging": False}), n))
        assert alerts.check(cfg, conn) == 1 and ntfy.got[-1]["title"] == f"Tablet {n:04d} · Reception: battery low"
        conn.execute("UPDATE licenses SET state = 'revoked', last_ip = '203.0.113.9' WHERE number = ?", (n,))
        assert alerts.check(cfg, conn) == 1 and ntfy.got[-1]["priority"] == 5 and "203.0.113.9" in ntfy.got[-1]["message"]
        assert alerts.check(cfg, conn) == 0

        # an event turned off is not sent
        save(c, enabled="1", url=ntfy.url, ev_build_failed="")
        conn.execute("INSERT INTO builds (kind, license, release, state, error, created_at, finished_at) "
                     "VALUES ('license', ?, '2026.12.9', 'failed', 'x', ?, ?)", (n, db.now(), db.now() + 1))
        assert alerts.check(cfg, conn) == 0
    finally:
        conn.close()


def test_topic_url():
    assert alerts.topic_url("https://ntfy.sh/lvs-alerts") == ("https://ntfy.sh", "lvs-alerts")
    assert alerts.topic_url("https://example.org/ntfy/lvs_1") == ("https://example.org/ntfy", "lvs_1")
    for bad in ("", "ntfy.sh/x", "https://ntfy.sh/", "https://ntfy.sh/a b", "https://ntfy.sh/x?y=1", "ftp://h/x"):
        assert alerts.topic_url(bad) is None


def test_only_the_owner(app, owner_client):
    from tests.conftest import client_for
    from tests.test_auth import login
    from tests.test_roles import create_admin
    temp = create_admin(owner_client)
    a = client_for(app)
    login(a, "alice", temp)
    assert a.get("/admin/alerts").status_code == 403
