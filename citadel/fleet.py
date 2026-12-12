"""Labels on licenses and actions sent to several tablets at once (the Tablets page).

A label has a name and one of a few colours; a license has any number of them. An action
("batch") is one of the tablet's usual commands, or a kiosk or maintenance change, applied to
the selected tablets the same way the license page does it, and followed tablet by tablet.
"""
import json
import sqlite3

from citadel import commands, db, licenses
from citadel.commands import Invalid
from citadel.imaging import catalog
from citadel.protocol import license_id

COLORS = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "gray")
TAG_MAX = 40
TAGS_MAX = 100

COMMAND_ACTIONS = ("reboot", "shutdown", "message", "brightness", "volume", "screen_timeout", "timezone", "wifi_add",
                   "app_install", "app_uninstall")
ACTIONS = COMMAND_ACTIONS + ("kiosk", "maintenance")
MAX_TABLETS = 1000


# --- labels -------------------------------------------------------------------------------

def tags(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("""SELECT t.id, t.name, t.color, COUNT(lt.license) AS n FROM tags t
                           LEFT JOIN license_tags lt ON lt.tag = t.id GROUP BY t.id ORDER BY t.name COLLATE NOCASE""").fetchall()
    return [dict(r) for r in rows]


def tags_by_license(conn: sqlite3.Connection) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {}
    for r in conn.execute("""SELECT lt.license, t.id, t.name, t.color FROM license_tags lt JOIN tags t ON t.id = lt.tag
                             ORDER BY t.name COLLATE NOCASE"""):
        out.setdefault(r["license"], []).append({"id": r["id"], "name": r["name"], "color": r["color"]})
    return out


def tags_of(conn: sqlite3.Connection, number: int) -> list[dict]:
    return tags_by_license(conn).get(number, [])


def _name(name) -> str:
    n = " ".join(str(name or "").split())
    if not 1 <= len(n) <= TAG_MAX:
        raise Invalid("tags.name_invalid")
    return n


def _color(color) -> str:
    if color not in COLORS:
        raise Invalid("tags.color_invalid")
    return color


def create_tag(conn: sqlite3.Connection, name, color) -> int:
    n, c = _name(name), _color(color)
    if conn.execute("SELECT COUNT(*) FROM tags").fetchone()[0] >= TAGS_MAX:
        raise Invalid("tags.too_many")
    if conn.execute("SELECT 1 FROM tags WHERE name = ?", (n,)).fetchone():
        raise Invalid("tags.exists")
    return conn.execute("INSERT INTO tags (name, color, created_at) VALUES (?, ?, ?)", (n, c, db.now())).lastrowid or 0


def update_tag(conn: sqlite3.Connection, tag_id: int, name, color) -> None:
    n, c = _name(name), _color(color)
    if conn.execute("SELECT 1 FROM tags WHERE name = ? AND id != ?", (n, tag_id)).fetchone():
        raise Invalid("tags.exists")
    conn.execute("UPDATE tags SET name = ?, color = ? WHERE id = ?", (n, c, tag_id))


def delete_tag(conn: sqlite3.Connection, tag_id: int) -> None:
    conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))


def tag_name(conn: sqlite3.Connection, tag_id: int) -> str | None:
    r = conn.execute("SELECT name FROM tags WHERE id = ?", (tag_id,)).fetchone()
    return r["name"] if r else None


def _known(conn: sqlite3.Connection, ids) -> list[int]:
    have = {r["id"] for r in conn.execute("SELECT id FROM tags")}
    return sorted({int(i) for i in ids if str(i).isdigit() and int(i) in have})


def change_tags(conn: sqlite3.Connection, numbers: list[int], add, remove) -> tuple[list[int], list[int]]:
    """Adds and removes labels on several licenses; returns the label ids added and removed."""
    add, remove = _known(conn, add), _known(conn, remove)
    conn.execute("BEGIN")
    try:
        for n in numbers:
            for t in add:
                conn.execute("INSERT OR IGNORE INTO license_tags (license, tag) VALUES (?, ?)", (n, t))
            for t in remove:
                conn.execute("DELETE FROM license_tags WHERE license = ? AND tag = ?", (n, t))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return add, remove


def set_tags(conn: sqlite3.Connection, number: int, ids) -> list[int]:
    """The labels of one license, all at once (its page)."""
    keep = _known(conn, ids)
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM license_tags WHERE license = ?", (number,))
        for t in keep:
            conn.execute("INSERT INTO license_tags (license, tag) VALUES (?, ?)", (number, t))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return keep


# --- actions on several tablets ---------------------------------------------------------------

def numbers_of(values) -> list[int]:
    out = sorted({int(v) for v in values if str(v).isdigit()})
    if not out:
        raise Invalid("fleet.none_selected")
    if len(out) > MAX_TABLETS:
        raise Invalid("fleet.too_many")
    return out


def prepare(apps_dir, kind: str, form) -> tuple[dict, "catalog.App | None"]:
    """The action's arguments, checked once for every tablet. Raises Invalid."""
    if kind not in ACTIONS:
        raise Invalid("fleet.unknown")
    if kind == "app_install":
        app = catalog.find(apps_dir, form.get("ref") or "")
        if app is None:
            raise Invalid("command.app_unknown")
        return {"ref": app.ref}, app
    if kind == "kiosk":
        mode, url = form.get("mode") or "", (form.get("url") or "").strip()
        if mode not in licenses.KIOSK_MODES:
            raise Invalid("fleet.unknown")
        if url and not licenses.KIOSK_URL_RE.match(url):
            raise Invalid("license.kiosk_url_invalid")
        if mode != "off" and not url:
            raise Invalid("license.kiosk_url_missing")
        return {"mode": mode, "url": url}, None
    if kind == "maintenance":
        raw = form.get("minutes") or ""
        minutes = int(raw) if raw.lstrip("-").isdigit() else None
        if minutes not in licenses.MAINT_MINUTES + (0,):
            raise Invalid("fleet.unknown")
        return {"minutes": minutes, "adb": form.get("adb") == "1" and minutes != 0,
                "adb_wifi": form.get("adb_wifi") == "1" and minutes != 0}, None
    return commands.validate(kind, form), None


def summary(kind: str, args: dict) -> str:
    if kind == "kiosk":
        return f"{args['mode']} {args['url']}".strip()
    if kind == "maintenance":
        if args["minutes"] == 0:
            return "end"
        s = "∞" if args["minutes"] < 0 else f"{args['minutes']} min"
        return s + (" + USB debugging" if args["adb"] else "") + (" + wireless debugging" if args["adb_wifi"] else "")
    if kind == "app_install":
        return args["ref"]
    return commands.summary(kind, args)


def run(conn: sqlite3.Connection, kind: str, args: dict, app, numbers: list[int], user) -> tuple[int, list[dict]]:
    """Creates the batch and applies it to each tablet (revoked or not activated ones are skipped).
    Returns the batch id and, per tablet, {"number", "command", "skipped"}."""
    done: list[dict] = []
    username = user["username"] if user is not None else None
    conn.execute("BEGIN")
    try:
        bid = conn.execute("INSERT INTO batches (kind, summary, created_by, created_at) VALUES (?, ?, ?, ?)",
                           (kind, summary(kind, args), username, db.now())).lastrowid or 0
        for n in numbers:
            row = licenses.get(conn, n)
            if row is None:
                continue
            skip = "not_activated" if not row["activated_at"] else "revoked" if row["state"] == "revoked" else None
            cid = expect = None
            if skip is None:
                if kind in COMMAND_ACTIONS:
                    a = commands.install_args(app, row) if kind == "app_install" else dict(args)
                    cid = commands.queue(conn, n, kind, a, username)
                elif kind == "kiosk":
                    licenses.set_kiosk(conn, n, args["mode"], args["url"])
                    expect = args["mode"]
                else:
                    licenses.request_maintenance(conn, n, args["minutes"], args["adb"], args["adb_wifi"])
                    expect = str(row["maint_id"] + 1)
            conn.execute("INSERT INTO batch_items (batch, license, command, expect, seen_seq, note) VALUES (?, ?, ?, ?, ?, ?)",
                         (bid, n, cid, expect, row["last_req_seq"], skip))
            done.append({"number": n, "command": cid, "skipped": skip})
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return bid, done


# batch_items: command = the queued command (command actions); expect = what the tablet must report
# (kiosk: the mode, maintenance: the request id); seen_seq = its last check-in when sent, so only
# a later one counts; note = why it was skipped (not_activated, revoked).

def _reports(kind: str, expect: str | None, st: dict) -> bool:
    """Whether the tablet's own status shows the kiosk mode or maintenance request applied."""
    if expect is None:
        return False
    if kind == "kiosk":
        return st.get("kiosk") == expect or (expect == "fixed" and st.get("kiosk") == "suspended")
    return int(st.get("maintenance_id") or 0) >= int(expect)


_COMMAND_STATE = {"pending": "waiting", "done": "done", "failed": "failed", "expired": "expired"}


def progress(conn: sqlite3.Connection, bid: int) -> dict | None:
    """The batch and, per tablet, where it is: waiting, done, failed, expired or skipped."""
    b = conn.execute("SELECT * FROM batches WHERE id = ?", (bid,)).fetchone()
    if b is None:
        return None
    rows = conn.execute("""SELECT i.license, i.command, i.note, i.expect, i.seen_seq, l.label, l.last_seen, l.number,
                                  l.last_req_seq, l.status,
                                  c.state AS cstate, c.result AS cresult, c.done_at AS cdone
                           FROM batch_items i JOIN licenses l ON l.number = i.license
                           LEFT JOIN commands c ON c.id = i.command
                           WHERE i.batch = ? ORDER BY i.license""", (bid,)).fetchall()
    every = licenses.interval(conn)
    items, counts = [], {"waiting": 0, "done": 0, "failed": 0, "expired": 0, "skipped": 0}
    for r in rows:
        if r["note"]:
            state, detail, at = "skipped", r["note"], None
        elif b["kind"] in COMMAND_ACTIONS:
            state = _COMMAND_STATE.get(r["cstate"] or "expired", "waiting")
            detail, at = r["cresult"] or "", r["cdone"]
        else:
            # kiosk and maintenance travel in the signed state: applied once a later check-in reports them
            later = (r["last_req_seq"] or 0) > (r["seen_seq"] or 0)
            ok = later and _reports(b["kind"], r["expect"], json.loads(r["status"]) if r["status"] else {})
            state, detail, at = ("done", "", r["last_seen"]) if ok else ("waiting", "", None)
        counts[state] += 1
        items.append({"number": r["license"], "id": license_id(r["license"]), "label": r["label"] or "",
                      "online": licenses.is_online(r, every), "state": state, "detail": detail, "at": at,
                      "command": r["command"]})
    total = len(items)
    return {"id": b["id"], "kind": b["kind"], "summary": b["summary"], "by": b["created_by"], "at": b["created_at"],
            "items": items, "counts": counts, "total": total, "finished": total - counts["waiting"]}


def recent(conn: sqlite3.Connection, limit: int = 6) -> list[dict]:
    out = []
    for b in conn.execute("SELECT id FROM batches ORDER BY id DESC LIMIT ?", (limit,)).fetchall():
        p = progress(conn, b["id"])
        if p is not None:
            p.pop("items")
            out.append(p)
    return out


# --- app versions across the fleet ----------------------------------------------------------

def app_versions(conn: sqlite3.Connection, apps_dir) -> dict:
    """For every app of the catalogue, its version on each active tablet (from the inventory
    Sentinel sends): "ok" (the catalogue's newest or later), "old", "pending" (an install of
    the newest is queued) or missing. `outdated` lists, per package, the tablets to update."""
    latest = catalog.latest(catalog.apps(apps_dir))
    pkgs = sorted(latest, key=lambda p: (p != catalog.SENTINEL, p))
    queued: set[tuple[int, str, int]] = set()
    for r in conn.execute("SELECT license, args FROM commands WHERE type = 'app_install' AND state = 'pending'"):
        a = json.loads(r["args"])
        queued.add((r["license"], a.get("package"), a.get("version_code")))
    tablets, outdated, labels = [], {p: [] for p in pkgs}, {}
    for r in conn.execute("SELECT number, label, apps, apps_at FROM licenses WHERE state = 'active' "
                          "AND activated_at IS NOT NULL ORDER BY number"):
        inv = {a.get("p"): a for a in json.loads(r["apps"] or "[]") if isinstance(a, dict)}
        cells = {}
        for p in pkgs:
            have, want = inv.get(p), latest[p]
            if have is None:
                cells[p] = None
                continue
            code = int(have.get("v") or 0)
            state = "ok" if code >= want.version_code else \
                "pending" if (r["number"], p, want.version_code) in queued else "old"
            cells[p] = {"code": code, "name": have.get("n") or str(code), "state": state}
            labels.setdefault(p, str(have.get("l") or "")[:40])
            if state == "old":
                outdated[p].append({"number": r["number"], "label": r["label"], "name": cells[p]["name"]})
        tablets.append({"number": r["number"], "label": r["label"], "cells": cells, "known": r["apps"] is not None,
                        "at": r["apps_at"]})
    return {"apps": [latest[p] for p in pkgs], "tablets": tablets, "labels": labels,
            "outdated": {p: v for p, v in outdated.items() if v}}

