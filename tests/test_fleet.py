"""Labels and actions on several tablets: the Tablets page, the batch page and its state."""
import sqlite3

from tests.conftest import client_for, csrf_of
from tests.test_licenses import device_for, new_license, secret_of


def _fleet(cfg, owner_client, app, count=3):
    """Licenses 1..count activated (each with its Device), plus one never activated."""
    api = client_for(app)
    devs = {}
    for _ in range(count):
        n = new_license(owner_client)
        dev = device_for(owner_client, n, api)
        assert dev.activate(secret_of(cfg, n)).status_code == 200
        devs[n] = dev
    spare = new_license(owner_client, label="Spare")
    return devs, spare


def _tag_ids(cfg):
    conn = sqlite3.connect(cfg.db_path)
    try:
        return {name: tid for tid, name in conn.execute("SELECT id, name FROM tags")}
    finally:
        conn.close()


def test_labels(cfg, owner_client, app):
    devs, _ = _fleet(cfg, owner_client, app)
    a, b, c = sorted(devs)
    page = owner_client.get("/devices").text
    csrf = csrf_of(page)
    assert 'class="tablet-pick"' in page and "fleet.js" in page
    # create: checked name and colour, unique without case, put on the selection at once
    r = owner_client.post("/tags", data={"csrf": csrf, "name": "  Sala   2 ", "color": "blue", "apply": f"{a},{b}", "next": "/devices"})
    assert r.headers["location"] == "/devices?notice=tags.created"
    for bad, err in (({"name": "", "color": "blue"}, "name_invalid"), ({"name": "x" * 41, "color": "blue"}, "name_invalid"),
                     ({"name": "Ok", "color": "pink"}, "color_invalid"), ({"name": "sala 2", "color": "red"}, "exists")):
        assert err in owner_client.post("/tags", data={"csrf": csrf, **bad}).headers["location"]
    owner_client.post("/tags", data={"csrf": csrf, "name": "Bar", "color": "red"})
    ids = _tag_ids(cfg)
    assert set(ids) == {"Sala 2", "Bar"}
    sala, bar = ids["Sala 2"], ids["Bar"]
    page = owner_client.get("/devices").text
    assert page.count('class="tag c-blue"') == 2 and f'data-tags="{sala}"' in page

    # on the selection: add one, remove another; unknown ids are ignored
    r = owner_client.post("/devices/tags", data={"csrf": csrf, "n": [str(b), str(c)], "add": [str(bar), "999"], "remove": [str(sala)]})
    assert r.headers["location"] == "/devices?notice=tags.applied"
    conn = sqlite3.connect(cfg.db_path)
    pairs = set(conn.execute("SELECT license, tag FROM license_tags"))
    assert pairs == {(a, sala), (b, bar), (c, bar)}
    assert "fleet.none_selected" in owner_client.post("/devices/tags", data={"csrf": csrf, "add": str(bar)}).headers["location"]

    # from the license page: all at once
    lp = owner_client.get(f"/licenses/{a}").text
    assert 'id="dlg-lic-tags"' in lp and "Sala 2" in lp
    owner_client.post(f"/licenses/{a}/tags", data={"csrf": csrf, "tag": [str(bar)]})
    assert set(conn.execute("SELECT tag FROM license_tags WHERE license = ?", (a,))) == {(bar,)}
    assert owner_client.post("/licenses/9999/tags", data={"csrf": csrf}).status_code == 404
    assert "Bar" in owner_client.get("/licenses").text

    # rename and recolour, then delete: gone from every tablet
    owner_client.post(f"/tags/{bar}", data={"csrf": csrf, "name": "Bancone", "color": "green"})
    assert "exists" in owner_client.post(f"/tags/{bar}", data={"csrf": csrf, "name": "SALA 2", "color": "green"}).headers["location"]
    assert 'class="tag c-green"' in owner_client.get("/devices").text
    owner_client.post(f"/tags/{bar}/delete", data={"csrf": csrf})
    assert conn.execute("SELECT COUNT(*) FROM license_tags WHERE tag = ?", (bar,)).fetchone()[0] == 0
    assert owner_client.post(f"/tags/{bar}/delete", data={"csrf": csrf}).status_code == 404
    audit = [r[0] for r in conn.execute("SELECT action FROM audit")]
    for action in ("fleet.tag_created", "fleet.tags_changed", "license.tags_set", "fleet.tag_changed", "fleet.tag_deleted"):
        assert action in audit, action
    conn.close()
    # without the CSRF token: refused
    assert owner_client.post("/tags", data={"name": "X", "color": "red"}).status_code == 403


def test_action_on_several_tablets(cfg, owner_client, app):
    devs, spare = _fleet(cfg, owner_client, app)
    a, b, c = sorted(devs)
    csrf = csrf_of(owner_client.get("/devices").text)
    # checked once, before anything is queued
    for form, err in (({"kind": "message", "text": "", "n": str(a)}, "message_invalid"), ({"kind": "format", "n": str(a)}, "fleet.unknown"),
                      ({"kind": "reboot"}, "fleet.none_selected"), ({"kind": "brightness", "percent": "300", "n": str(a)}, "percent_invalid"),
                      ({"kind": "maintenance", "minutes": "7", "n": str(a)}, "fleet.unknown"),
                      ({"kind": "kiosk", "mode": "fixed", "url": "", "n": str(a)}, "kiosk_url_missing"),
                      ({"kind": "app_install", "ref": "nope", "n": str(a)}, "app_unknown")):
        r = owner_client.post("/devices/action", data={"csrf": csrf, **form})
        assert r.status_code == 303 and err in r.headers["location"], form
    conn = sqlite3.connect(cfg.db_path)
    assert conn.execute("SELECT COUNT(*) FROM commands").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0

    # a message to three activated tablets and one that never was
    r = owner_client.post("/devices/action", data={"csrf": csrf, "kind": "message", "text": "Chiusura alle 18",
                                                   "n": [str(a), str(b), str(c), str(spare), "x"]})
    assert r.status_code == 303
    page_url = r.headers["location"]
    bid = int(page_url.rsplit("/", 1)[1])
    state = owner_client.get(f"{page_url}/state").json()
    assert state["total"] == 4 and state["counts"] == {"waiting": 3, "done": 0, "failed": 0, "expired": 0, "skipped": 1}
    assert {i["number"]: i["state"] for i in state["items"]}[spare] == "skipped"
    page = owner_client.get(page_url).text
    assert "Chiusura alle 18" in page and 'data-state-url=' in page

    # the tablets get it as usual and answer; the batch follows
    cmds = {}
    for n, dev in devs.items():
        _, st = dev.checkin()
        assert [x["type"] for x in st["commands"]] == ["message"]
        assert st["commands"][0]["args"] == {"text": "Chiusura alle 18"}
        cmds[n] = st["commands"][0]["id"]
    devs[a].checkin(extra={"results": [{"id": cmds[a], "ok": True}]})
    devs[b].checkin(extra={"results": [{"id": cmds[b], "ok": False, "error": "screen off"}]})
    state = owner_client.get(f"{page_url}/state").json()
    assert state["counts"] == {"waiting": 1, "done": 1, "failed": 1, "expired": 0, "skipped": 1} and state["finished"] == 3
    assert {i["number"]: i["detail"] for i in state["items"]}[b] == "screen off"
    devs[c].checkin(extra={"results": [{"id": cmds[c], "ok": True}]})
    assert owner_client.get(f"{page_url}/state").json()["finished"] == 4

    # every tablet's own history has it, plus one entry for the whole action; listed as recent
    audit = conn.execute("SELECT action, target, detail FROM audit WHERE action IN ('license.command', 'fleet.action')").fetchall()
    assert sum(1 for x in audit if x[0] == "license.command" and f"(#{bid})" in x[2]) == 3
    assert any(x[0] == "fleet.action" and x[1] == f"#{bid}" and "3/4" in x[2] for x in audit)
    assert f'href="/devices/actions/{bid}"' in owner_client.get("/devices").text
    assert owner_client.get("/devices/actions/999").status_code == 404

    # kiosk and maintenance travel in the signed state: done at the next check-in after
    r = owner_client.post("/devices/action", data={"csrf": csrf, "kind": "kiosk", "mode": "fixed", "url": "https://example.org/",
                                                   "n": [str(a), str(b)]})
    kurl = r.headers["location"]
    _, st = devs[a].checkin()                     # gets it, has not applied it yet
    assert st["kiosk"]["mode"] == "fixed" and st["kiosk"]["url"] == "https://example.org/"
    assert owner_client.get(f"{kurl}/state").json()["counts"]["done"] == 0
    devs[a].checkin({"kiosk": "fixed"})
    devs[b].checkin({"kiosk": "off"})              # b still says off: waiting
    assert owner_client.get(f"{kurl}/state").json()["counts"] == {"waiting": 1, "done": 1, "failed": 0, "expired": 0, "skipped": 0}
    r = owner_client.post("/devices/action", data={"csrf": csrf, "kind": "maintenance", "minutes": "60", "adb": "1", "n": str(c)})
    murl = r.headers["location"]
    _, st = devs[c].checkin()
    assert st["maintenance"]["minutes"] == 60 and st["maintenance"]["adb"] is True
    mid = st["maintenance"]["id"]
    assert owner_client.get(f"{murl}/state").json()["counts"]["waiting"] == 1
    devs[c].checkin({"maintenance_id": mid, "maintenance_until": 1_900_000_000})
    assert owner_client.get(f"{murl}/state").json()["counts"]["done"] == 1
    # ending it from the Tablets page
    owner_client.post("/devices/action", data={"csrf": csrf, "kind": "maintenance", "minutes": "0", "adb": "1", "n": str(c)})
    _, st = devs[c].checkin()
    assert st["maintenance"] == {"id": mid + 1, "minutes": 0, "adb": False, "adb_wifi": False}
    conn.close()


def test_revoked_tablets_are_skipped(cfg, owner_client, app):
    devs, _ = _fleet(cfg, owner_client, app, count=2)
    a, b = sorted(devs)
    conn = sqlite3.connect(cfg.db_path)
    conn.execute("UPDATE licenses SET state = 'revoked' WHERE number = ?", (b,))
    conn.commit()
    csrf = csrf_of(owner_client.get("/devices").text)
    r = owner_client.post("/devices/action", data={"csrf": csrf, "kind": "reboot", "n": [str(a), str(b)]})
    state = owner_client.get(f"{r.headers['location']}/state").json()
    assert {i["number"]: (i["state"], i["detail"]) for i in state["items"]}[b] == ("skipped", "revoked")
    assert conn.execute("SELECT COUNT(*) FROM commands WHERE license = ?", (b,)).fetchone()[0] == 0
    conn.close()
