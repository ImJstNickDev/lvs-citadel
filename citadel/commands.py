"""System commands for a tablet (design §6, M5). Queued here, sent in the signed state of every
check-in until the tablet reports a result, acted on once per id. See docs/protocol.md."""
import base64
import hashlib
import hmac
import ipaddress
import json
import re
import sqlite3
import zoneinfo

from citadel import db
from citadel.imaging import catalog
from citadel.protocol import license_id

EXPIRY = 7 * 86_400           # a command not picked up within a week is dropped
SCREEN_TIMEOUTS = (15, 30, 60, 120, 300, 600, 1800)
_URL_RE = re.compile(r"^(https://[^\s/:]{1,253}|http://(127\.0\.0\.1|localhost))(:\d{1,5})?$")   # no path (Sentinel)
APP_KINDS = ("app_install", "app_uninstall", "app_enable", "app_disable", "app_open", "app_stop",
             "app_permission", "app_block_uninstall", "app_allow_uninstall")
KINDS = ("reboot", "shutdown", "message", "brightness", "volume", "screen_timeout", "timezone",
         "wifi_add", "wifi_remove", "wifi_update", "bt_name", "citadel_url", "shell", "logcat", "screenshot", "wifi_scan",
         "stackshot") + APP_KINDS
# asked by a page and read back by it (the Wi-Fi dialog): not in the history, only the last one kept
QUIET_KINDS = ("wifi_scan",)
WIFI_SECURITY = ("", "open", "psk", "sae", "owe")
OWNER_ONLY = ("shell",)
# shown in the Settings tab of a license (the others are actions or diagnostics)
SETTING_KINDS = ("brightness", "volume", "screen_timeout", "timezone", "wifi_add", "wifi_remove", "wifi_update", "bt_name",
                 "citadel_url")
_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_EXCLUDE_RE = re.compile(r"^[A-Za-z0-9*.-]{1,253}$")
MAX_OUTPUT = 64 * 1024            # logcat; a shell command sends at most 16 KB
LOGCAT_LEVELS = ("V", "D", "I", "W", "E", "F")
LOGCAT_LINES = (100, 300, 1000, 3000)
PERMISSION_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")
PERMISSION_STATES = ("grant", "deny", "default")


class Invalid(ValueError):
    """Bad arguments; the message is an i18n key."""


def _text(v, low: int, high: int, key: str) -> str:
    v = (v or "").strip()
    if not low <= len(v.encode()) <= high or any(ord(ch) < 32 and ch != "\n" for ch in v):
        raise Invalid(key)
    return v


def _percent(v) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise Invalid("command.percent_invalid") from None
    if not 0 <= n <= 100:
        raise Invalid("command.percent_invalid")
    return n


def validate(kind: str, form: dict) -> dict:
    """The arguments of a command from the web form, checked. Raises Invalid, or KeyError for
    an unknown command."""
    if kind in ("reboot", "shutdown", "screenshot", "wifi_scan"):
        return {}
    if kind == "stackshot":
        from citadel.stackshot import LEVELS
        if form.get("level") not in LEVELS:
            raise Invalid("stackshot.invalid")
        return {"level": form["level"]}          # "full" is added by the route for the Owner
    if kind == "logcat":
        lines, level = form.get("lines") or "", form.get("level") or ""
        if not lines.isdigit() or int(lines) not in LOGCAT_LINES or level not in LOGCAT_LEVELS:
            raise Invalid("command.logcat_invalid")
        grep = (form.get("filter") or "").strip()
        if len(grep) > 100 or any(ord(ch) < 32 for ch in grep):
            raise Invalid("command.logcat_invalid")
        out = {"lines": int(lines), "level": level, "filter": grep}
        if form.get("full") == "1":       # every app's lines, through LVS Logs (Owner only)
            out["full"] = True
        return out
    if kind == "message":
        return {"text": _text(form.get("text"), 1, 500, "command.message_invalid")}
    if kind in ("brightness", "volume"):
        return {"percent": _percent(form.get("percent"))}
    if kind == "screen_timeout":
        raw = form.get("seconds") or ""
        if not raw.isdigit() or int(raw) not in SCREEN_TIMEOUTS:
            raise Invalid("command.timeout_invalid")
        return {"seconds": int(raw)}
    if kind == "timezone":
        tz = (form.get("tz") or "").strip()
        if tz not in zoneinfo.available_timezones():
            raise Invalid("command.timezone_invalid")
        return {"tz": tz}
    if kind == "wifi_add":
        ssid = _text(form.get("ssid"), 1, 32, "command.ssid_invalid")
        password = form.get("password") or ""
        security = form.get("security") or ""
        if security not in WIFI_SECURITY:
            raise Invalid("command.wifi_security_invalid")
        if security in ("open", "owe"):
            password = ""
        elif (password or security in ("psk", "sae")) and not 8 <= len(password) <= 63:
            raise Invalid("command.wifi_password_invalid")
        out = {"ssid": ssid, "password": password, "hidden": form.get("hidden") == "1"}
        if security:
            out["security"] = security
        return out
    if kind == "wifi_remove":
        return {"ssid": _text(form.get("ssid"), 1, 32, "command.ssid_invalid")}
    if kind == "wifi_update":
        return _wifi_update(form)
    if kind == "bt_name":
        return {"name": _text(form.get("name"), 1, 60, "command.name_invalid")}
    if kind in APP_KINDS and kind != "app_install":
        package = (form.get("package") or "").strip()
        if not catalog.PACKAGE_RE.match(package) or len(package) > 200:
            raise Invalid("command.package_invalid")
        if kind != "app_permission":
            return {"package": package}
        permission, state = (form.get("permission") or "").strip(), form.get("state") or ""
        if not PERMISSION_RE.match(permission) or len(permission) > 200 or state not in PERMISSION_STATES:
            raise Invalid("command.permission_invalid")
        return {"package": package, "permission": permission, "state": state}
    if kind == "shell":
        cmd = (form.get("cmd") or "").strip()
        if not 1 <= len(cmd.encode()) <= 2000 or "\x00" in cmd:
            raise Invalid("command.shell_invalid")
        try:
            timeout = int(form.get("timeout") or 30)
        except ValueError:
            raise Invalid("command.shell_invalid") from None
        if not 1 <= timeout <= 120:
            raise Invalid("command.shell_invalid")
        return {"cmd": cmd, "timeout": timeout}
    if kind == "citadel_url":
        url = (form.get("url") or "").strip().rstrip("/")
        if not _URL_RE.match(url):
            raise Invalid("command.url_invalid")
        return {"url": url}
    raise KeyError(kind)


def apk_token(unlock_secret: bytes, number: int, package: str, version_code: int) -> str:
    """Lets only this tablet download this APK (the device knows unlock_secret too)."""
    mac = hmac.new(unlock_secret, f"LVS-apk:{license_id(number)}:{package}:{version_code}".encode(), hashlib.sha256)
    return base64.urlsafe_b64encode(mac.digest()).rstrip(b"=").decode()


def install_args(app: catalog.App, row) -> dict:
    """app_install: the tablet downloads `url` from its Citadel, checks size and SHA-256, installs."""
    token = apk_token(row["unlock_secret"], row["number"], app.package, app.version_code)
    return {"package": app.package, "version_code": app.version_code, "version_name": app.version_name,
            "sha256": app.sha256, "size": app.bytes,
            "url": f"/api/v1/apps/{license_id(row['number'])}/{app.package}/{app.version_code}.apk?t={token}"}


def queue(conn: sqlite3.Connection, number: int, kind: str, args: dict, user: str | None) -> int:
    if kind in QUIET_KINDS:      # only the latest one matters
        conn.execute("DELETE FROM commands WHERE license = ? AND type = ? AND state != 'pending'", (number, kind))
    cur = conn.execute("INSERT INTO commands (license, type, args, created_by, created_at) VALUES (?, ?, ?, ?, ?)",
                       (number, kind, json.dumps(args), user, db.now()))
    return cur.lastrowid or 0


def pending(conn: sqlite3.Connection, number: int) -> list[dict]:
    """For the signed state: what the tablet has not reported on yet, oldest first."""
    conn.execute("UPDATE commands SET state = 'expired', done_at = ? WHERE license = ? AND state = 'pending' "
                 "AND created_at < ?", (db.now(), number, db.now() - EXPIRY))
    rows = conn.execute("SELECT id, type, args FROM commands WHERE license = ? AND state = 'pending' ORDER BY id",
                        (number,)).fetchall()
    return [{"id": r["id"], "type": r["type"], "args": json.loads(r["args"])} for r in rows]


def catch_up(conn: sqlite3.Connection, number: int, last) -> int:
    """The tablet runs only command ids above the last one it ran ([last], from its status). After
    it has worked with another Citadel (a restored copy, a test instance) that may be ahead of this
    one: the pending commands it would skip get a new id, and new ids start above [last].
    Returns how many were renumbered."""
    if not isinstance(last, int) or isinstance(last, bool) or last <= 0:
        return 0
    # only numbers this Citadel never gave out tell that: a pending command with a lower number
    # may simply be running on the tablet (a stackshot, a Wi-Fi change under the failsafe)
    seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'commands'").fetchone()
    if seq is not None and seq[0] >= last:
        return 0
    conn.execute("BEGIN IMMEDIATE")
    try:
        if seq is None:
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('commands', ?)", (last,))
        else:
            conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'commands'", (last,))
        rows = conn.execute("SELECT * FROM commands WHERE license = ? AND state = 'pending' AND id <= ? ORDER BY id",
                            (number, last)).fetchall()
        for r in rows:
            new = conn.execute("INSERT INTO commands (license, type, args, created_by, created_at) VALUES (?, ?, ?, ?, ?)",
                               (number, r["type"], r["args"], r["created_by"], r["created_at"])).lastrowid
            conn.execute("UPDATE commands SET state = 'expired', done_at = ?, result = ? WHERE id = ?",
                         (db.now(), f"sent again as #{new}: the tablet had already run higher command numbers", r["id"]))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)


def record_results(conn: sqlite3.Connection, number: int, results) -> None:
    """Results from a check-in: [{"id", "ok", "error"}]. A Wi-Fi password is not kept afterwards."""
    if not isinstance(results, list):
        return
    for r in results[:50]:
        if not isinstance(r, dict) or not isinstance(r.get("id"), int) or not isinstance(r.get("ok"), bool):
            continue
        err = r.get("error") if isinstance(r.get("error"), str) else None
        row = conn.execute("SELECT args FROM commands WHERE id = ? AND license = ? AND state = 'pending'",
                           (r["id"], number)).fetchone()
        if row is None:
            continue
        args = json.loads(row["args"])
        if args.get("password"):
            args["password"] = "•"
        output = r.get("output") if isinstance(r.get("output"), str) else None
        if output is not None and r.get("truncated") is True:
            output += "\n[…]"
        exit_code = r.get("exit") if isinstance(r.get("exit"), int) and not isinstance(r.get("exit"), bool) else None
        conn.execute("UPDATE commands SET state = ?, result = ?, done_at = ?, args = ?, output = ?, exit_code = ? "
                     "WHERE id = ?", ("done" if r["ok"] else "failed", (err or "")[:300] or None, db.now(),
                                      json.dumps(args), output[:MAX_OUTPUT + 8] if output is not None else None,
                                      exit_code, r["id"]))


def history(conn: sqlite3.Connection, number: int, limit: int = 15) -> list[dict]:
    rows = conn.execute("SELECT * FROM commands WHERE license = ? AND type NOT IN ('wifi_scan') ORDER BY id DESC LIMIT ?",
                        (number, limit)).fetchall()
    return [dict(r) | {"args": json.loads(r["args"])} for r in rows]


def _ipv4(v, key: str) -> ipaddress.IPv4Address:
    try:
        return ipaddress.IPv4Address((v or "").strip())
    except ValueError:
        raise Invalid(key) from None


def _wifi_update(form) -> dict:
    """The settings of a saved network, as Android's "Modify network": all of them each time.
    Android takes DNS servers only with a static IP (with DHCP they come from the network)."""
    out = {"ssid": _text(form.get("ssid"), 1, 32, "command.ssid_invalid")}
    password = form.get("password") or ""
    if password:
        if not 8 <= len(password) <= 63:
            raise Invalid("command.wifi_password_invalid")
        out["password"] = password
    out["hidden"] = form.get("hidden") == "1"
    out["autojoin"] = form.get("autojoin") == "1"
    mac, metered = form.get("mac") or "random", form.get("metered") or "auto"
    if mac not in ("random", "device") or metered not in ("auto", "yes", "no"):
        raise Invalid("command.wifi_option_invalid")
    out["mac"], out["metered"] = mac, metered
    ip = form.get("ip") or "dhcp"
    if ip == "static":
        address = _ipv4(form.get("address"), "command.wifi_address_invalid")
        try:
            prefix = int(form.get("prefix") or "")
        except ValueError:
            raise Invalid("command.wifi_prefix_invalid") from None
        if not 1 <= prefix <= 32:
            raise Invalid("command.wifi_prefix_invalid")
        net = ipaddress.IPv4Network(f"{address}/{prefix}", strict=False)
        if prefix < 31 and address in (net.network_address, net.broadcast_address):
            raise Invalid("command.wifi_address_invalid")
        out |= {"ip": "static", "address": str(address), "prefix": prefix}
        if (form.get("gateway") or "").strip():
            gw = _ipv4(form.get("gateway"), "command.wifi_gateway_invalid")
            if gw not in net or gw == address:
                raise Invalid("command.wifi_gateway_invalid")
            out["gateway"] = str(gw)
        dns = []
        for k in ("dns1", "dns2"):
            v = (form.get(k) or "").strip()
            if v:
                try:
                    dns.append(str(ipaddress.ip_address(v)))
                except ValueError:
                    raise Invalid("command.wifi_dns_invalid") from None
        out["dns"] = dns
    elif ip == "dhcp":
        out["ip"] = "dhcp"
    else:
        raise Invalid("command.wifi_option_invalid")
    proxy = form.get("proxy") or "none"
    out["proxy"] = proxy
    if proxy == "manual":
        host = (form.get("proxy_host") or "").strip()
        if not _HOST_RE.match(host):
            raise Invalid("command.wifi_proxy_invalid")
        try:
            port = int(form.get("proxy_port") or "")
        except ValueError:
            raise Invalid("command.wifi_proxy_invalid") from None
        if not 1 <= port <= 65535:
            raise Invalid("command.wifi_proxy_invalid")
        exclude = [x.strip() for x in (form.get("proxy_exclude") or "").split(",") if x.strip()]
        if len(exclude) > 30 or not all(_EXCLUDE_RE.match(x) for x in exclude):
            raise Invalid("command.wifi_proxy_invalid")
        out |= {"proxy_host": host, "proxy_port": port, "proxy_exclude": ",".join(exclude)}
    elif proxy == "pac":
        pac = (form.get("proxy_pac") or "").strip()
        if not re.match(r"^https?://[^\s]{1,2000}$", pac):
            raise Invalid("command.wifi_proxy_invalid")
        out["proxy_pac"] = pac
    elif proxy != "none":
        raise Invalid("command.wifi_option_invalid")
    return out


def summary(kind: str, args: dict) -> str:
    """Short argument text for the history list (never the Wi-Fi password)."""
    if kind == "message":
        t = args.get("text", "")
        return t if len(t) <= 60 else t[:57] + "…"
    if kind in ("brightness", "volume"):
        return f"{args.get('percent')} %"
    if kind == "logcat":
        return (f"{args.get('lines')} · *:{args.get('level')}" + (f" · {args['filter']}" if args.get("filter") else "")
                + (" · full" if args.get("full") else ""))
    if kind == "stackshot":
        from citadel.stackshot import LEVELS
        s = LEVELS.get(args.get("level"), 0)
        return f"{args.get('level')} · " + (f"{s // 60} min" if s >= 60 else f"{s} s") + ("" if args.get("full") else " · basic")
    if kind == "shell":
        c = args.get("cmd", "")
        return c if len(c) <= 80 else c[:77] + "…"
    if kind == "screen_timeout":
        s = args.get("seconds", 0)
        return f"{s // 60} min" if s >= 60 else f"{s} s"
    if kind == "wifi_add":
        return args.get("ssid", "") + (" 🔒" if args.get("password") else "")
    if kind == "wifi_update":
        ip = f"IP {args['address']}/{args['prefix']}" if args.get("ip") == "static" else "DHCP"
        return f"{args.get('ssid', '')} · {ip}" + (" · proxy" if args.get("proxy", "none") != "none" else "") \
            + (" 🔒" if args.get("password") else "")
    if kind == "app_install":
        return f"{args.get('package')} {args.get('version_name') or ''} ({args.get('version_code')})"
    if kind == "app_permission":
        return f"{args.get('package')} · {args.get('permission', '').rsplit('.', 1)[-1]} → {args.get('state')}"
    if "package" in args:
        return args["package"]
    return args.get("tz") or args.get("ssid") or args.get("name") or args.get("url") or ""
