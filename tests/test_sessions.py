"""Active sessions: listed with browser and address, ended one by one or all but this one,
signed out by the Owner; an ended session also closes terminals and remote screens."""
import asyncio
import re
import sqlite3

from citadel.web import deps
from citadel.web.routes_account import describe
from tests.conftest import client_for, csrf_of
from tests.test_auth import login
from tests.test_roles import create_admin

FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/18.0 Mobile/15E148 Safari/604.1")


def test_describe():
    assert describe(FIREFOX) == {"browser": "Firefox 140", "system": "Linux", "mobile": False}
    assert describe(IPHONE) == {"browser": "Safari 18", "system": "iOS", "mobile": True}
    edge = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0 Safari/537.36 Edg/141.0"
    assert describe(edge)["browser"] == "Edge 141"
    assert describe(None) == {"browser": "", "system": "", "mobile": False}


def test_sessions_listed_and_ended(app, cfg, owner_client):
    phone = client_for(app)
    phone.headers["user-agent"] = IPHONE
    assert login(phone).status_code == 303
    laptop = client_for(app)
    laptop.headers["user-agent"] = FIREFOX
    assert login(laptop).status_code == 303

    page = owner_client.get("/account").text
    assert "Safari 18 · iOS" in page and "Firefox 140 · Linux" in page
    assert page.count('class="session-ico"') == 3
    sids = re.findall(r'action="/account/sessions/([0-9a-f]+)/end"', page)
    assert len(sids) == 2                       # not this one: that is "Sign out"
    conn = sqlite3.connect(cfg.db_path)
    phone_sid = conn.execute("SELECT sid FROM sessions WHERE user_agent = ?", (IPHONE,)).fetchone()[0]
    csrf = csrf_of(page)

    r = owner_client.post(f"/account/sessions/{phone_sid}/end", data={"csrf": csrf})
    assert r.headers["location"].startswith("/account?notice=account.session_ended")
    assert phone.get("/").headers["location"].startswith("/login")
    assert laptop.get("/").status_code == 200
    # someone else's session, an unknown one, or this one: not found
    mine = conn.execute("SELECT sid FROM sessions WHERE user_agent = ?", (FIREFOX,)).fetchone()[0]
    temp = create_admin(owner_client)
    alice = client_for(app)
    login(alice, "alice", temp)
    assert alice.post(f"/account/sessions/{mine}/end", data={"csrf": csrf_of(alice.get("/account").text)}).status_code == 404
    assert owner_client.post("/account/sessions/nope/end", data={"csrf": csrf}).status_code == 404
    current = conn.execute("SELECT sid FROM sessions WHERE csrf = ?", (csrf,)).fetchone()[0]
    assert owner_client.post(f"/account/sessions/{current}/end", data={"csrf": csrf}).status_code == 404

    # all but this one
    owner_client.post("/account/sessions/end-others", data={"csrf": csrf})
    assert laptop.get("/").headers["location"].startswith("/login")
    assert owner_client.get("/").status_code == 200
    assert alice.get("/").status_code == 200    # other users are not touched

    # the Owner signs an admin out everywhere
    admin_id = conn.execute("SELECT id FROM users WHERE username = 'alice'").fetchone()[0]
    users = owner_client.get("/admin/users").text
    assert f'/admin/users/{admin_id}/sign-out' in users
    owner_client.post(f"/admin/users/{admin_id}/sign-out", data={"csrf": csrf})
    assert alice.get("/").headers["location"].startswith("/login")
    actions = [r[0] for r in conn.execute("SELECT action FROM audit")]
    for a in ("account.session_ended", "account.sessions_ended", "user.sign-out"):
        assert a in actions, a
    conn.close()


def test_open_channels_close_with_the_session(app, cfg, owner_client):
    conn = sqlite3.connect(cfg.db_path)
    token = conn.execute("SELECT token_hash FROM sessions").fetchone()[0]
    conn.close()

    async def check():
        waiter = asyncio.create_task(deps.session_gone(cfg.db_path, token, every=0.02))
        await asyncio.sleep(0.1)
        assert not waiter.done()                # still signed in: keeps going
        c = sqlite3.connect(cfg.db_path)
        c.execute("DELETE FROM sessions WHERE token_hash = ?", (token,))
        c.commit()
        c.close()
        await asyncio.wait_for(waiter, 1)       # ended: returns
    asyncio.run(check())
