"""Stackshots: the bundle arrives in chunks for a pending command, is analysed, deduplicated and shown."""
import base64
import hashlib
import io
import json
import zipfile

from citadel import commands, db, stackshot
from tests.conftest import client_for, csrf_of
from tests.test_licenses import device_for, new_license, secret_of

JPEG = b"\xff\xd8\xff\xe0" + b"x" * 200


def bundle(samples: list[dict], logcat: str = "", events: str = "", dropbox: str = "") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps({"format": 1, "level": "quick", "seconds": 15, "started": samples[0]["ts"],
                                                "ended": samples[-1]["ts"], "full": True, "lvs_logs": True,
                                                "device": {"model": "TB-8505F", "sentinel": "0.9.11"},
                                                "status": {"timezone": "Europe/Rome"}}))
        z.writestr("samples.jsonl", "\n".join(json.dumps(s) for s in samples))
        z.writestr("screens/00-000s.jpg", JPEG)
        z.writestr("logcat.txt", logcat)
        z.writestr("events.txt", events)
        z.writestr("dropbox.txt", dropbox)
        z.writestr("dumpsys/meminfo.txt", "x")
    return buf.getvalue()


def samples(n=30):
    out, cpu = [], [100, 0, 50, 1000, 10, 0, 0, 0]
    for i in range(n):
        t = i * 500 + (4000 if i >= 20 else 0)               # a 4.5 s hole after sample 19
        busy = 95 if 5 <= i < 10 else 20                      # CPU above 90% for 5 samples
        cpu = [cpu[0] + busy, 0, cpu[2], cpu[3] + (100 - busy), cpu[4], 0, 0, 0]
        out.append({"t": t, "ts": 1_796_900_000_000 + t, "bat": {"level": 80, "temp": 31.5, "ua": -400000, "plugged": 0},
                    "thermal": 0, "mem": {"avail": 300 * 2**20, "total": 3 * 2**30, "low": False},
                    "net": {"rx": i * 10240, "tx": i * 1024, "validated": True, "rssi": -82 if i == 3 else -55},
                    "screen": True, "top": "org.fossify.home.lvs" if i < 15 else "com.example.app",
                    "sys": {"cpu": cpu, "psi": {"cpu": 1.0, "memory": 0.0, "io": 0.5}, "thermal": {"cpu-0": 48.0}}})
    return out


LOGCAT = """12-10 15:02:03.100  1234  1234 E AndroidRuntime: FATAL EXCEPTION: main
12-10 15:02:03.100  1234  1234 E AndroidRuntime: Process: com.example.app, PID: 1234
12-10 15:02:03.100  1234  1234 E AndroidRuntime: java.lang.IllegalStateException: boom
12-10 15:02:03.100  1234  1234 E AndroidRuntime: 	at com.example.Main.run(Main.java:10)
""" + "".join(f"12-10 15:02:{10 + i:02d}.000   900   901 E Wifi    : scan failed code {i}\n" for i in range(25)) + \
    "12-10 15:02:40.000   500   520 E ActivityManager: ANR in com.example.slow (com.example.slow/.Main)\n"
EVENTS = "12-10 15:02:03.200  1000  1100 I am_crash: [1234,0,com.example.app,1,java.lang.IllegalStateException,boom,Main.java,10]\n"
DROPBOX = "===== data_app_crash 1796900003000\nProcess: com.example.app\nFlags: 0x0\njava.lang.IllegalStateException: boom\n"


def _send(cfg, number, cmd_id, data: bytes, chunk=4096, tamper=False):
    c = db.connect(cfg.db_path)
    try:
        done = False
        parts = [data[i:i + chunk] for i in range(0, len(data), chunk)]
        for n, p in enumerate(parts):
            last = n == len(parts) - 1
            m = {"t": "stackshot", "id": cmd_id, "n": n, "last": last, "data": base64.b64encode(p).decode()}
            if last:
                m |= {"size": len(data), "sha256": hashlib.sha256(data + (b"x" if tamper else b"")).hexdigest()}
            done = stackshot.receive(c, cfg.data_dir, number, m)
        return done
    finally:
        c.close()


def test_analysis_deduplicates(tmp_path):
    p = tmp_path / "1.zip"
    p.write_bytes(bundle(samples(), LOGCAT, EVENTS, DROPBOX))
    s = stackshot.analyze(p)
    kinds = {f["key"]: f for f in s["findings"]}
    # one crash seen in logcat, events and dropbox: one finding, counted once
    assert kinds["crash:com.example.app"]["count"] == 1 and kinds["crash:com.example.app"]["severity"] == "critical"
    assert kinds["crash:com.example.app"]["params"]["error"] == "java.lang.IllegalStateException"
    assert "anr:com.example.slow" in kinds
    # 25 lines that differ only in numbers: one warning with a count
    wifi = [f for f in s["findings"] if f["kind"] == "log_error"]
    assert len(wifi) == 1 and wifi[0]["count"] == 25 and wifi[0]["severity"] == "warn"
    assert kinds["cpu_high"]["count"] == 5 and kinds["cpu_high"]["params"]["max_pct"] == 95
    assert kinds["stall"]["params"]["max_s"] == 4.5 and kinds["wifi_weak"]["params"]["min_dbm"] == -82
    assert kinds["mem_tight"]["count"] == 30
    assert s["findings"][0]["severity"] == "critical"
    assert [a["app"] for a in s["apps"]] == ["org.fossify.home.lvs", "com.example.app"]
    assert s["series"]["cpu"][7] == 95.0 and s["stats"]["rx"]["max"] > 0
    assert s["screens"] == [{"name": "00-000s.jpg", "t": 0}] and s["timezone"] == "Europe/Rome"


def test_bundle_upload_report_and_download(cfg, owner_client, app):
    n = new_license(owner_client)
    dev = device_for(owner_client, n, client_for(app))
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    page = owner_client.get(f"/licenses/{n}").text
    csrf = csrf_of(page)
    assert f'action="/licenses/{n}/command/stackshot"' in page
    r = owner_client.post(f"/licenses/{n}/command/stackshot", data={"csrf": csrf, "level": "nope"})
    assert "stackshot.invalid" in r.headers["location"]
    owner_client.post(f"/licenses/{n}/command/stackshot", data={"csrf": csrf, "level": "quick"})
    r = owner_client.post(f"/licenses/{n}/command/stackshot", data={"csrf": csrf, "level": "quick"})
    assert "stackshot.busy" in r.headers["location"]                 # one at a time
    c = db.connect(cfg.db_path)
    cmd = c.execute("SELECT id, args FROM commands WHERE type = 'stackshot'").fetchone()
    assert json.loads(cmd["args"]) == {"level": "quick", "full": True}   # the Owner gets the full bundle
    data = bundle(samples(), LOGCAT, EVENTS, DROPBOX)
    # wrong checksum: dropped
    assert not _send(cfg, n, cmd["id"], data, tamper=True)
    assert stackshot.bundle_path(cfg.data_dir, n, cmd["id"]) is None
    # another license's command id is refused
    assert not _send(cfg, 99, cmd["id"], data)
    assert _send(cfg, n, cmd["id"], data)
    commands.record_results(c, n, [{"id": cmd["id"], "ok": True}])
    c.close()
    rows = owner_client.get(f"/licenses/{n}/live/stackshots").text
    assert "critical" in rows and f"/stackshots/{cmd['id']}.zip" in rows
    report = owner_client.get(f"/licenses/{n}/stackshots/{cmd['id']}").text
    assert "Crash: com.example.app" in report and "App not responding: com.example.slow" in report
    assert "×25" in report and "data-ss-charts" in report
    r = owner_client.get(f"/licenses/{n}/stackshots/{cmd['id']}.zip")
    assert r.status_code == 200 and r.content == data
    assert owner_client.get(f"/licenses/{n}/stackshots/{cmd['id']}/screens/00-000s.jpg").content == JPEG
    assert owner_client.get(f"/licenses/{n}/stackshots/{cmd['id']}/screens/..%2Fmanifest.json").status_code == 404
    # a second bundle for the same command is refused
    assert not _send(cfg, n, cmd["id"], data)
