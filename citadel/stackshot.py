"""Stackshots: a bundle of measurements, screenshots and logs taken by a tablet over 15 s – 5 min.

The tablet (Sentinel's Stackshot) sends a zip on the live channel in chunks, only for a pending
"stackshot" command of its license; it is kept as data/stackshots/<NNNN>/<id>.zip. Citadel
then reads it once and writes <id>.json: the series for the charts, their statistics and the
findings — problems found in the measurements and in the logs, deduplicated (one finding with
a count and a first/last time, not one per line). The report page reads only the json.
"""
import base64
import hashlib
import json
import logging
import re
import time
import sqlite3
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from citadel.protocol import license_id

log = logging.getLogger("citadel.stackshot")

LEVELS = {"quick": 15, "standard": 60, "deep": 300}          # seconds
MAX_BUNDLE = 96 * 1024 * 1024
MAX_CHUNK = 512 * 1024
SUMMARY_VERSION = 2
SEVERITY = {"critical": 0, "warn": 1, "info": 2}

# chunks being received: (license, id) -> state; one process (see worker.py), so memory is enough
_partial: dict[tuple[int, int], dict] = {}
# what a running stackshot is doing, from the tablet: (license, id) -> {"phase", "since", "seconds"}
_phases: dict[tuple[int, int], dict] = {}
PHASES = ("measuring", "collecting", "sending")


def set_phase(number: int, m: dict) -> bool:
    if not isinstance(m.get("id"), int) or m.get("phase") not in PHASES:
        return False
    secs = m.get("seconds") if isinstance(m.get("seconds"), int) else 0
    if len(_phases) > 200:
        _phases.clear()
    _phases[(number, m["id"])] = {"phase": m["phase"], "since": time.time(), "seconds": max(0, min(secs, 3600))}
    return True


def phase(number: int, cmd_id: int) -> dict | None:
    p = _phases.get((number, cmd_id))
    return p | {"elapsed": int(time.time() - p["since"])} if p else None


# ---------------------------------------------------------------- files

def folder(data_dir: Path, number: int) -> Path:
    return data_dir / "stackshots" / license_id(number)


def bundle_path(data_dir: Path, number: int, cmd_id: int) -> Path | None:
    p = folder(data_dir, number) / f"{cmd_id}.zip"
    return p if p.is_file() else None


def summary(data_dir: Path, number: int, cmd_id: int) -> dict | None:
    p = folder(data_dir, number) / f"{cmd_id}.json"
    try:
        s = json.loads(p.read_text())
    except (OSError, ValueError):
        s = None
    if (s is None or s.get("version") != SUMMARY_VERSION) and (b := bundle_path(data_dir, number, cmd_id)):
        try:
            s = write_summary(b)                  # missing, or the analysis improved since: read the bundle again
        except Exception:                         # noqa: BLE001
            log.exception("stackshot %s: analysis failed", cmd_id)
    return s


def delete(data_dir: Path, number: int, cmd_id: int) -> None:
    for ext in ("zip", "json"):
        (folder(data_dir, number) / f"{cmd_id}.{ext}").unlink(missing_ok=True)


def screen(data_dir: Path, number: int, cmd_id: int, name: str) -> bytes | None:
    """One screenshot from the bundle (screens/NN-SSSs.jpg)."""
    b = bundle_path(data_dir, number, cmd_id)
    if b is None or not re.fullmatch(r"\d{2}-\d{3}s\.jpg", name):
        return None
    try:
        with zipfile.ZipFile(b) as z:
            return z.read(f"screens/{name}")
    except (KeyError, zipfile.BadZipFile, OSError):
        return None


# ---------------------------------------------------------------- receiving

def receive(conn: sqlite3.Connection, data_dir: Path, number: int, m: dict) -> bool:
    """One chunk from the live channel. True when the bundle is complete and stored."""
    cmd_id, n, data = m.get("id"), m.get("n"), m.get("data")
    if not isinstance(cmd_id, int) or not isinstance(n, int) or not isinstance(data, str) \
            or len(data) > MAX_CHUNK * 4 // 3 + 8:
        return False
    key = (number, cmd_id)
    st = _partial.get(key)
    if n == 0:
        _drop(key)
        row = conn.execute("SELECT id FROM commands WHERE id = ? AND license = ? AND type = 'stackshot' "
                           "AND state = 'pending'", (cmd_id, number)).fetchone()
        if row is None or bundle_path(data_dir, number, cmd_id):
            return False
        d = folder(data_dir, number)
        d.mkdir(parents=True, exist_ok=True)
        st = {"n": 0, "size": 0, "sha": hashlib.sha256(), "path": d / f"{cmd_id}.part"}
        st["path"].write_bytes(b"")
        _partial[key] = st
    if st is None or n != st["n"]:
        _drop(key)
        return False
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        _drop(key)
        return False
    st["size"] += len(raw)
    if st["size"] > MAX_BUNDLE:
        _drop(key)
        return False
    st["sha"].update(raw)
    with st["path"].open("ab") as f:
        f.write(raw)
    st["n"] += 1
    if not m.get("last"):
        return False
    _partial.pop(key, None)
    _phases.pop(key, None)
    if m.get("size") != st["size"] or m.get("sha256") != st["sha"].hexdigest():
        st["path"].unlink(missing_ok=True)
        log.warning("stackshot %s of %s: size or checksum differ, dropped", cmd_id, number)
        return False
    final = st["path"].with_suffix(".zip")
    st["path"].replace(final)
    try:
        write_summary(final)
    except Exception:                          # noqa: BLE001 - keep the bundle even if the analysis fails
        log.exception("stackshot %s of %s: analysis failed", cmd_id, number)
    log.info("stackshot %s of %s stored (%d KB)", cmd_id, number, st["size"] // 1024)
    return True


def _drop(key) -> None:
    st = _partial.pop(key, None)
    if st:
        st["path"].unlink(missing_ok=True)


# ---------------------------------------------------------------- analysis

def write_summary(bundle: Path) -> dict:
    s = analyze(bundle)
    tmp = bundle.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(s, separators=(",", ":")))
    tmp.replace(bundle.with_suffix(".json"))
    return s


class _Findings:
    """Problems deduplicated by key: one entry with a count, first and last time, examples."""

    def __init__(self):
        self.items: dict[str, dict] = {}

    def add(self, key: str, severity: str, kind: str, at: str = "", example: str = "", src: str = "", **params) -> None:
        """[src]: where it was seen. The same crash is in logcat, in the events and in a report:
        the count is the highest of the sources, not their sum."""
        f = self.items.get(key)
        if f is None:
            f = self.items[key] = {"key": key, "severity": severity, "kind": kind, "count": 0, "first": at,
                                   "last": at, "examples": [], "params": dict(params), "_src": {}}
        f["_src"][src] = f["_src"].get(src, 0) + 1
        f["count"] = max(f["_src"].values())
        if at:
            f["first"] = min(f["first"] or at, at)
            f["last"] = max(f["last"] or at, at)
        if SEVERITY[severity] < SEVERITY[f["severity"]]:
            f["severity"] = severity
        for k, v in params.items():          # keep the worst value: max_* the highest, min_* the lowest
            old = f["params"].get(k)
            if isinstance(v, (int, float)) and isinstance(old, (int, float)):
                f["params"][k] = max(old, v) if k.startswith("max") else min(old, v) if k.startswith("min") else v
        if example and len(f["examples"]) < 3 and example not in f["examples"]:
            f["examples"].append(example[:1500])

    def sorted(self) -> list[dict]:
        out = [{k: v for k, v in f.items() if k != "_src"} for f in self.items.values()]
        return sorted(out, key=lambda f: (SEVERITY[f["severity"]], -f["count"], f["first"]))


def analyze(bundle: Path) -> dict:
    with zipfile.ZipFile(bundle) as z:
        names = z.namelist()
        manifest = json.loads(z.read("manifest.json")) if "manifest.json" in names else {}
        samples = []
        if "samples.jsonl" in names:
            for line in z.read("samples.jsonl").decode("utf-8", "replace").splitlines():
                try:
                    samples.append(json.loads(line))
                except ValueError:
                    pass
        texts = {n: z.read(n).decode("utf-8", "replace") for n in names
                 if n.endswith(".txt") and not n.startswith("dumpsys/")}
        files = [{"name": i.filename, "size": i.file_size} for i in z.infolist()]
    tz = _tz((manifest.get("status") or {}).get("timezone"))
    started = manifest.get("started") or (samples[0].get("ts", 0) if samples else 0)
    f = _Findings()
    series, stats, apps, gaps = _measurements(samples, started, tz, f)
    for name in ("logcat.txt", "logcat-sentinel.txt"):
        if name in texts:
            _logcat(texts[name], f)
    if "events.txt" in texts:
        _events(texts["events.txt"], f)
    if "dropbox.txt" in texts:
        _dropbox(texts["dropbox.txt"], f, tz)
    screens = [{"name": n.split("/", 1)[1], "t": int(n.split("-")[1][:3])} for n in names
               if re.fullmatch(r"screens/\d{2}-\d{3}s\.jpg", n)]
    findings = f.sorted()
    return {"version": SUMMARY_VERSION, "level": manifest.get("level"), "seconds": manifest.get("seconds"),
            "started": started, "ended": manifest.get("ended"), "full": manifest.get("full", False),
            "lvs_logs": manifest.get("lvs_logs", False), "device": manifest.get("device") or {},
            "status": manifest.get("status") or {}, "timezone": str(tz), "samples": len(samples), "gaps": gaps,
            "series": series, "stats": stats, "apps": apps, "findings": findings,
            "counts": {s: sum(1 for x in findings if x["severity"] == s) for s in SEVERITY},
            "screens": screens, "files": files}


def _tz(name):
    try:
        return ZoneInfo(name) if isinstance(name, str) and name else timezone.utc
    except Exception:            # noqa: BLE001 - unknown zone: UTC
        return timezone.utc


def _clock(ts_ms, tz) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz).strftime("%H:%M:%S")


def _stat(values: list) -> dict | None:
    v = [x for x in values if x is not None]
    if not v:
        return None
    s = sorted(v)
    return {"min": round(s[0], 1), "max": round(s[-1], 1), "avg": round(sum(s) / len(s), 1),
            "p95": round(s[min(len(s) - 1, int(len(s) * .95))], 1), "last": round(v[-1], 1)}


def _measurements(samples: list[dict], started, tz, f: _Findings):
    t = [round(s.get("t", 0) / 1000, 2) for s in samples]
    clock = [_clock(s.get("ts", started), tz) for s in samples]
    ser: dict[str, list] = {k: [] for k in ("cpu", "mem", "psi_cpu", "psi_mem", "psi_io", "bat_temp", "zone_max",
                                             "current", "rx", "tx", "rssi", "thermal")}
    prev = None
    for i, s in enumerate(samples):
        sysd = s.get("sys") or {}
        cpu = sysd.get("cpu")
        pct = None
        if isinstance(cpu, list) and len(cpu) >= 5 and prev and isinstance(prev.get("cpu"), list):
            # /proc/stat (where SELinux lets LVS Logs read it): user nice system idle iowait ...
            tot = sum(cpu) - sum(prev["cpu"])
            idle = (cpu[3] + cpu[4]) - (prev["cpu"][3] + prev["cpu"][4])
            pct = max(0.0, min(100.0, 100 * (tot - idle) / tot)) if tot > 0 else None
        elif _cores_ok(s.get("cores")) and i and _cores_ok(samples[i - 1].get("cores")):
            # [[active, total] per core] from Android's HardwarePropertiesManager (ms)
            a = sum(c[0] for c in s["cores"]) - sum(c[0] for c in samples[i - 1]["cores"])
            tot = sum(c[1] for c in s["cores"]) - sum(c[1] for c in samples[i - 1]["cores"])
            pct = max(0.0, min(100.0, 100 * a / tot)) if tot > 0 else None
        ser["cpu"].append(pct)
        mem = s.get("mem") or {}
        avail, total = mem.get("avail"), mem.get("total")
        ser["mem"].append(round(avail / total * 100, 1) if avail and total else None)
        psi = sysd.get("psi") or {}
        ser["psi_cpu"].append(psi.get("cpu"))
        ser["psi_mem"].append(psi.get("memory"))
        ser["psi_io"].append(psi.get("io"))
        bat = s.get("bat") or {}
        ser["bat_temp"].append(bat.get("temp"))
        zones = {k: v for k, v in ((sysd.get("thermal") or {}) | (s.get("temps") or {})).items()
                 if isinstance(v, (int, float)) and 0 < v < 150}
        ser["zone_max"].append(max(zones.values()) if zones else None)
        ua = bat.get("ua")
        ser["current"].append(round(ua / 1000) if isinstance(ua, int) and 0 < abs(ua) < 10_000_000 else None)
        net = s.get("net") or {}
        rx = tx = None
        pnet = (samples[i - 1].get("net") or {}) if i else {}
        if isinstance(net.get("rx"), int) and isinstance(pnet.get("rx"), int):
            dt = max(0.1, (s.get("t", 0) - samples[i - 1].get("t", 0)) / 1000)
            rx = round(max(0, net["rx"] - pnet["rx"]) / dt / 1024, 1)
            tx = round(max(0, net.get("tx", 0) - pnet.get("tx", 0)) / dt / 1024, 1)
        ser["rx"].append(rx)
        ser["tx"].append(tx)
        ser["rssi"].append(net.get("rssi") if isinstance(net.get("rssi"), int) and -127 < net["rssi"] < 0 else None)
        ser["thermal"].append(s.get("thermal"))
        prev = sysd

        at = clock[i]
        if pct is not None and pct >= 90:
            f.add("cpu_high", "warn", "cpu_high", at, max_pct=round(pct))
        if mem.get("low") or (avail and total and avail / total < .05):
            f.add("mem_low", "critical", "mem_low", at, min_mb=round((avail or 0) / 2**20))
        elif avail and total and avail / total < .12:
            f.add("mem_tight", "warn", "mem_tight", at, min_pct=round(avail / total * 100))
        if (psi.get("memory") or 0) >= 10:
            f.add("psi_mem", "warn", "psi_mem", at, max_pct=psi["memory"])
        if (psi.get("io") or 0) >= 25:
            f.add("psi_io", "warn", "psi_io", at, max_pct=psi["io"])
        if (psi.get("cpu") or 0) >= 60:
            f.add("psi_cpu", "warn", "psi_cpu", at, max_pct=psi["cpu"])
        th = s.get("thermal") or 0
        if th >= 2:
            f.add("thermal", "critical" if th >= 4 else "warn", "thermal", at, max_status=th)
        bt = bat.get("temp") or 0
        if bt >= 45:
            f.add("bat_hot", "critical" if bt >= 50 else "warn", "bat_hot", at, max_c=bt)
        for zone, v in zones.items():
            if v >= 85:
                f.add(f"zone_hot:{zone}", "critical" if v >= 95 else "warn", "zone_hot", at, zone=zone, max_c=v)
        if ser["rssi"][-1] is not None and ser["rssi"][-1] <= -78:
            f.add("wifi_weak", "warn", "wifi_weak", at, min_dbm=ser["rssi"][-1])
        if net and not net.get("validated"):
            f.add("no_internet", "warn", "no_internet", at)
        if isinstance(bat.get("level"), int) and 0 <= bat["level"] <= 10 and not bat.get("plugged"):
            f.add("bat_low", "warn", "bat_low", at, min_pct=bat["level"])
    # the sampler was not scheduled for a while: the system was stalled (or asleep)
    gaps = []
    for i in range(1, len(samples)):
        gap = (samples[i].get("t", 0) - samples[i - 1].get("t", 0)) / 1000
        if gap >= 1.5:
            gaps.append({"t": t[i - 1], "seconds": round(gap, 1)})
            f.add("stall", "critical" if gap >= 5 else "warn", "stall", clock[i - 1], max_s=round(gap, 1))
    # foreground apps, as spans
    apps: list[dict] = []
    for i, s in enumerate(samples):
        top = s.get("top") or ""
        if s.get("screen") is False:
            top = "screen_off"
        if apps and apps[-1]["app"] == top:
            apps[-1]["to"] = t[i]
        else:
            if apps:
                apps[-1]["to"] = t[i]
            apps.append({"app": top, "from": t[i], "to": t[i]})
    stats = {k: _stat(v) for k, v in ser.items()}
    series = {"t": t, **{k: [None if x is None else round(x, 1) for x in v] for k, v in ser.items() if stats[k]}}
    return series, {k: v for k, v in stats.items() if v}, apps, gaps


# processes the stackshot itself starts (dumpsys, logcat through LVS Logs): their end is not a finding
_OWN_PROCESSES = {"dumpsys", "logcat", "sh"}


def _cores_ok(c) -> bool:
    return isinstance(c, list) and bool(c) and all(isinstance(x, list) and len(x) == 2 for x in c)


_LINE = re.compile(r"^(\d\d-\d\d) (\d\d:\d\d:\d\d)\.\d+\s+(\d+)\s+(\d+)\s+([VDIWEF])\s+(.*?)\s*: (.*)$")
_NUM = re.compile(r"0x[0-9a-fA-F]+|\b\d+\b")
MAX_ERROR_GROUPS = 25


def _norm(msg: str) -> str:
    return _NUM.sub("#", msg)[:160]


def _logcat(text: str, f: _Findings) -> None:
    lines = text.splitlines()
    skip = -1                               # lines already part of a crash block
    for i, line in enumerate(lines):
        m = _LINE.match(line)
        if not m or i <= skip:
            continue
        _, at, _pid, _tid, level, tag, msg = m.groups()
        if tag == "AndroidRuntime" and msg.startswith("FATAL EXCEPTION"):
            proc, exc, block = "?", "?", [msg]
            for j, nxt in enumerate(lines[i + 1:i + 60], i + 1):
                mm = _LINE.match(nxt)
                if not mm or mm.group(6) != "AndroidRuntime" or mm.group(7).startswith("FATAL EXCEPTION"):
                    break
                skip = j
                block.append(mm.group(7))
                if mm.group(7).startswith("Process: "):
                    proc = mm.group(7)[9:].split(",")[0]
                elif exc == "?" and re.match(r"^[\w.$]+(Exception|Error)\b", mm.group(7)):
                    exc = mm.group(7).split(":")[0]
            f.add(f"crash:{proc}", "critical", "crash", at, "\n".join(block[:14]), app=proc, error=exc)
        elif tag == "ActivityManager" and msg.startswith("ANR in "):
            app = msg[7:].split(" ")[0]
            block = [msg] + [mm.group(7) for nxt in lines[i + 1:i + 8] if (mm := _LINE.match(nxt)) and mm.group(6) == tag]
            f.add(f"anr:{app}", "critical", "anr", at, "\n".join(block), app=app)
        elif tag in ("libc", "DEBUG") and "Fatal signal" in msg:
            app = re.search(r"\(([^)]+)\), pid", msg)
            name = app.group(1) if app else "?"
            f.add(f"native:{name}", "critical", "native_crash", at, msg, app=name)
        elif tag == "Watchdog" and ("Blocked in" in msg or "WATCHDOG KILLING" in msg):
            f.add("watchdog", "critical", "watchdog", at, msg)
        elif tag in ("lowmemorykiller", "lmkd") and "kill" in msg.lower():
            proc = re.search(r"'([^']+)'", msg)
            name = proc.group(1) if proc else "?"
            f.add(f"lmk:{name}", "warn", "lmk", at, msg, app=name)
        elif level in ("E", "F"):
            f.add(f"err:{tag}: {_norm(msg)}", "info", "log_error", at, f"{tag}: {msg}", tag=tag, text=msg[:200])
    # repeated errors are a warning; only the most frequent groups are kept
    errs = [x for x in f.items.values() if x["kind"] == "log_error"]
    for x in errs:
        if x["count"] >= 20:
            x["severity"] = "warn"
    for x in sorted(errs, key=lambda x: -x["count"])[MAX_ERROR_GROUPS:]:
        f.items.pop(x["key"], None)


_EVENT = re.compile(r"^(\d\d-\d\d) (\d\d:\d\d:\d\d)\.\d+\s+\d+\s+\d+\s+I\s+(\w+)\s*: \[(.*)\]$")


def _events(text: str, f: _Findings) -> None:
    for line in text.splitlines():
        m = _EVENT.match(line)
        if not m:
            continue
        _, at, tag, body = m.groups()
        parts = [p.strip() for p in body.split(",")]
        if tag == "am_kill" and len(parts) >= 5 and parts[2] not in _OWN_PROCESSES:
            # [user, pid, process, oom adj, reason, ...]
            reason = parts[4]
            visible = parts[3].lstrip("-").isdigit() and int(parts[3]) <= 200     # foreground or visible
            f.add(f"kill:{parts[2]}", "warn" if visible else "info", "kill", at, line, app=parts[2], reason=reason)
        elif tag == "am_low_memory":
            f.add("low_memory_event", "warn", "low_memory_event", at, line)
        elif tag == "am_crash" and len(parts) >= 3:
            f.add(f"crash:{parts[2]}", "critical", "crash", at, line, "events", app=parts[2],
                  error=parts[4] if len(parts) > 4 else "")
        elif tag == "am_anr" and len(parts) >= 3:
            f.add(f"anr:{parts[2]}", "critical", "anr", at, line, "events", app=parts[2])


def _dropbox(text: str, f: _Findings, tz) -> None:
    for block in text.split("===== ")[1:]:
        head, _, body = block.partition("\n")
        tag, _, ts = head.partition(" ")
        at = _clock(int(ts), tz) if ts.strip().isdigit() else ""
        proc = re.search(r"^Process: (\S+)", body, re.M)
        app = proc.group(1) if proc else tag
        kind = "anr" if "anr" in tag else "watchdog" if "watchdog" in tag else \
            "native_crash" if "native" in tag or "TOMBSTONE" in tag else "restart" if "RESTART" in tag else "crash"
        # the same crash also appears in logcat: one finding, the report as an example
        key = {"crash": f"crash:{app}", "anr": f"anr:{app}", "native_crash": f"native:{app}"}.get(kind, f"dropbox:{tag}:{app}")
        f.add(key, "critical", kind, at, body[:1500], "dropbox", app=app, report=tag)
