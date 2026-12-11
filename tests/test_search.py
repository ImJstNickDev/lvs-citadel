"""Global search (Ctrl+K) and the first-steps checklist on the dashboard."""
import sqlite3

from tests.conftest import client_for, csrf_of
from tests.test_auth import login
from tests.test_licenses import device_for, new_license, secret_of
from tests.test_roles import create_admin


def _groups(c, q=""):
    r = c.get("/search", params={"q": q})
    assert r.status_code == 200
    return {g["key"]: g["items"] for g in r.json()["groups"]}


def test_search(app, cfg, owner_client):
    assert client_for(app).get("/search?q=x").status_code in (302, 303)       # signed in only
    a = new_license(owner_client, label="Sala riunioni")
    b = new_license(owner_client, label="Reception")
    dev = device_for(owner_client, b, client_for(app))
    dev.activate(secret_of(cfg, b))
    csrf = csrf_of(owner_client.get("/devices").text)
    owner_client.post("/tags", data={"csrf": csrf, "name": "Piano terra", "color": "green", "apply": str(b)})

    # by number, with or without zeros; the exact one first
    g = _groups(owner_client, "2")
    assert g["tablets"][0]["url"] == f"/licenses/{b}"
    assert _groups(owner_client, "0001")["tablets"][0]["url"] == f"/licenses/{a}"
    # by name, label, model: every word must match
    assert [i["url"] for i in _groups(owner_client, "sala riun")["tablets"]] == [f"/licenses/{a}"]
    assert [i["url"] for i in _groups(owner_client, "piano")["tablets"]] == [f"/licenses/{b}"]
    assert _groups(owner_client, "piano")["tags"][0]["url"].startswith("/devices#tag-")
    assert "tablets" not in _groups(owner_client, "sala reception")
    # pages and actions, in the user's language; the log search carries the words
    g = _groups(owner_client, "backup")
    assert any(i["url"] == "/admin/backup" for i in g["pages"])
    assert any(i["url"] == "/logs?q=backup" for i in g["actions"])
    # empty: recently seen tablets and every page
    g = _groups(owner_client)
    assert [i["url"] for i in g["tablets"]] == [f"/licenses/{b}"] and len(g["pages"]) == 10
    # an admin sees no Owner pages nor users
    temp = create_admin(owner_client)
    adm = client_for(app)
    login(adm, "alice", temp)
    g = _groups(adm, "a")
    assert "users" not in g and not any(i["url"].startswith("/admin") for i in g.get("pages", []))
    assert "users" in _groups(owner_client, "alice")
    # the palette is on every page, the "new license" action opens its dialog
    page = owner_client.get("/devices").text
    assert 'id="palette"' in page and "palette.js" in page
    assert "data-open-now" in owner_client.get("/licenses?new=1").text


def test_first_steps(app, cfg, owner_client):
    page = owner_client.get("/").text
    assert 'class="card first-steps"' in page and "0/6" in page
    n = new_license(owner_client)
    page = owner_client.get("/").text
    assert "1/6" in page and f'href="/licenses/{n}#activation"' in page
    conn = sqlite3.connect(cfg.db_path)
    conn.execute("INSERT INTO settings (key, value) VALUES ('backup_key', '{}')")
    conn.commit()
    assert "2/6" in owner_client.get("/").text
    # an admin has no backup step
    temp = create_admin(owner_client)
    adm = client_for(app)
    login(adm, "alice", temp)
    assert "1/5" in adm.get("/").text
    # hidden per user
    owner_client.post("/first-steps/hide", data={"csrf": csrf_of(page)})
    assert "first-steps" not in owner_client.get("/").text
    assert "first-steps" in adm.get("/").text
    conn.close()
