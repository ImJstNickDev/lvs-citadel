"""Backups: encryption, tampering, restore into a new instance, tablets that are ahead."""
import pytest

from citadel import backup, db
from citadel.config import Config
from citadel.instance_keys import fingerprint
from citadel.web.app import create_app
from tests.conftest import client_for, csrf_of, setup_code, PASSWORD
from tests.test_licenses import device_for, new_license, secret_of

PASS = "a long backup passphrase"


def _conn(cfg):
    return db.connect(cfg.db_path)


def _instance_with_tablet(cfg, owner_client, app):
    n = new_license(owner_client)
    dev = device_for(owner_client, n, client_for(app))
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    (cfg.apps_dir / "org.example").mkdir(parents=True)
    (cfg.apps_dir / "org.example" / "1.apk").write_bytes(b"apk" * 1000)
    (cfg.os_dir / "2026.12.8").mkdir(parents=True)
    (cfg.os_dir / "2026.12.8" / "release.json").write_text("{}")
    (cfg.os_dir / "2026.12.8" / "system.img").write_bytes(b"big")
    return n, dev


def test_backup_roundtrip_and_tampering(cfg, owner_client, app):
    _instance_with_tablet(cfg, owner_client, app)
    c = _conn(cfg)
    with pytest.raises(backup.BackupError, match="no_passphrase"):
        backup.create(cfg, c)
    with pytest.raises(backup.BackupError, match="passphrase_short"):
        backup.set_passphrase(c, "short", "owner")
    backup.set_passphrase(c, PASS, "owner")
    path = backup.create(cfg, c)
    m = backup.verify(path, PASS)
    assert m["licenses"] == 1 and m["apps"] == 1 and m["releases"] == ["2026.12.8"] and m["instance"] == "Test"
    with pytest.raises(backup.BackupError, match="wrong_passphrase"):
        backup.verify(path, "another passphrase!!")
    raw = path.read_bytes()
    bad = path.with_name("citadel-20990101-000000-manual.lvsbak")
    bad.write_bytes(raw[:-10] + bytes([raw[-10] ^ 1]) + raw[-9:])          # one bit in the last chunk
    with pytest.raises(backup.BackupError, match="damaged|truncated"):
        backup.verify(bad, PASS)
    bad.write_bytes(raw[: len(raw) // 2])                                      # cut off
    with pytest.raises(backup.BackupError, match="truncated|damaged"):
        backup.verify(bad, PASS)
    bad.write_bytes(b"not a backup")
    with pytest.raises(backup.BackupError, match="not_a_backup"):
        backup.verify(bad, PASS)
    # nothing secret in the clear: the file does not contain the instance key's PEM
    assert b"PRIVATE KEY" not in raw and b"citadel.sqlite3" not in raw
    c.close()


def test_restore_into_a_new_instance(cfg, owner_client, app, tmp_path_factory):
    n, dev = _instance_with_tablet(cfg, owner_client, app)
    dev.checkin({"battery": 50})
    c = _conn(cfg)
    backup.set_passphrase(c, PASS, "owner")
    path = backup.create(cfg, c)
    last_cmd = c.execute("SELECT COALESCE(MAX(id), 0) FROM commands").fetchone()[0]
    # after the backup: the tablet moves on (a state change), then the server is lost
    csrf = csrf_of(owner_client.get(f"/licenses/{n}").text)
    owner_client.post(f"/licenses/{n}/command/reboot", data={"csrf": csrf})
    owner_client.post(f"/licenses/{n}/revoke", data={"csrf": csrf})
    dev.checkin({})
    ahead = dev.state_seq
    c.close()

    new = Config(data_dir=tmp_path_factory.mktemp("new"), port=8000, host="127.0.0.1", public_url="", trusted_proxies="*")
    app2 = create_app(new)
    web = client_for(app2)
    # restore from the setup wizard of the new instance
    assert web.post("/setup/code", data={"code": setup_code(new)}).status_code == 303
    r = web.post("/setup/restore", data={"passphrase": "wrong passphrase!!"}, files={"file": ("b.lvsbak", path.read_bytes())})
    assert r.status_code == 400 and "Wrong passphrase" in r.text
    r = web.post("/setup/restore", data={"passphrase": PASS}, files={"file": ("b.lvsbak", path.read_bytes())})
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert fingerprint(new.keys_dir) == fingerprint(cfg.keys_dir)
    assert (new.apps_dir / "org.example" / "1.apk").exists() and not (new.os_dir / "2026.12.8").exists()
    c2 = db.connect(new.db_path)
    assert c2.execute("SELECT COUNT(*) FROM licenses").fetchone()[0] == 1
    seq = c2.execute("SELECT seq FROM sqlite_sequence WHERE name = 'commands'").fetchone()[0]
    assert seq >= backup.COMMAND_JUMP > last_cmd
    restored = c2.execute("SELECT value FROM settings WHERE key = 'restored'").fetchone()[0]
    assert "2026.12.8" in restored
    c2.close()
    # the old accounts work
    r = web.post("/login", data={"username": "owner", "password": PASSWORD})
    assert r.status_code == 303
    # the tablet is ahead of the restored state: it reports its counters and gets a state it accepts
    dev.client = client_for(app2)
    r, state = dev.checkin({"state_seq": ahead})
    assert r.status_code == 200 and state["seq"] >= ahead
    # a new command gets an id the tablet has not seen
    csrf = csrf_of(web.get(f"/licenses/{n}").text)
    web.post(f"/licenses/{n}/command/reboot", data={"csrf": csrf})
    _, state = dev.checkin({"state_seq": dev.state_seq})
    assert state["commands"] and state["commands"][0]["id"] > backup.COMMAND_JUMP
    page = web.get("/admin/backup").text
    assert "restored from the backup" in page and "2026.12.8" in page


def test_backup_page_and_nightly(cfg, owner_client):
    page = owner_client.get("/admin/backup").text
    assert "No backups yet" in page
    csrf = csrf_of(page)
    r = owner_client.post("/admin/backup/passphrase", data={"csrf": csrf, "passphrase": PASS, "passphrase2": PASS + "x"})
    assert "passphrase_mismatch" in r.headers["location"]
    owner_client.post("/admin/backup/passphrase", data={"csrf": csrf, "passphrase": PASS, "passphrase2": PASS})
    r = owner_client.post("/admin/backup/create", data={"csrf": csrf})
    assert "backup.created" in r.headers["location"]
    name = backup.listing(cfg)[0]["name"]
    r = owner_client.get(f"/admin/backup/file/{name}")
    assert r.status_code == 200 and r.content.startswith(backup.MAGIC)
    assert owner_client.get("/admin/backup/file/..%2Fdb%2Fcitadel.sqlite3").status_code == 404
    # test restore of an uploaded file, nothing changes
    r = owner_client.post("/admin/backup/verify", data={"csrf": csrf, "passphrase": PASS}, files={"file": (name, r.content)})
    assert r.status_code == 200 and "opens correctly" in r.text
    # nightly: due once a day after 03:00, keeps the newest N nightly ones
    from datetime import datetime
    import time
    c = _conn(cfg)
    assert backup.nightly_due(c, datetime(2026, 12, 10, 3, 5)) and not backup.nightly_due(c, datetime(2026, 12, 10, 2, 0))
    backup.set_keep(c, 3)
    for _ in range(5):
        backup.run_nightly(cfg, c)
        db.set_setting(c, "backup_nightly_day", "")
        time.sleep(1.01)
    kinds = [b["kind"] for b in backup.listing(cfg)]
    assert kinds.count("nightly") == 3 and kinds.count("manual") == 1
    backup.set_keep(c, 0)
    assert not backup.nightly_due(c, datetime(2026, 12, 10, 4, 0))
    c.close()


def test_tablet_ahead_of_command_numbers(cfg, owner_client, app):
    """The tablet ran commands of another Citadel (a restored copy) with higher numbers: the
    pending ones here would be skipped, so they are sent again with a higher number."""
    n, dev = _instance_with_tablet(cfg, owner_client, app)
    csrf = csrf_of(owner_client.get(f"/licenses/{n}").text)
    owner_client.post(f"/licenses/{n}/command/reboot", data={"csrf": csrf})
    c = _conn(cfg)
    old = c.execute("SELECT id FROM commands WHERE type = 'reboot'").fetchone()[0]
    r, state = dev.checkin({"cmd_last": 1_000_005})
    assert r.status_code == 200 and [x["id"] for x in state["commands"]] == [1_000_006]
    assert c.execute("SELECT state FROM commands WHERE id = ?", (old,)).fetchone()[0] == "expired"
    # nothing to do the second time; new commands start above
    _, state = dev.checkin({"cmd_last": 1_000_005})
    assert [x["id"] for x in state["commands"]] == [1_000_006]
    owner_client.post(f"/licenses/{n}/command/shutdown", data={"csrf": csrf})
    assert c.execute("SELECT MAX(id) FROM commands").fetchone()[0] == 1_000_007
    # a command the tablet has taken and is still running (no result yet) is left alone
    _, state = dev.checkin({"cmd_last": 1_000_007})
    assert [x["id"] for x in state["commands"]] == [1_000_006, 1_000_007]
    c.close()
