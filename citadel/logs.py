"""The aggregated log: the audit log and the commands sent to the tablets in one timeline,
filtered by category, license, user and text. Used by the Log page, the license page
and the dashboard."""
import json
import sqlite3
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from citadel.protocol import license_id

CATEGORIES = ("commands", "devices", "licenses", "images", "access")
# category of an audit action, by prefix (first match wins)
_PREFIXES = (
    ("license.terminal_", "commands"),
    ("license.screen_", "commands"),
    ("license.files_", "commands"),
    ("fleet.action", "commands"),
    ("fleet.", "devices"),
    ("device.", "devices"),
    ("license.", "licenses"),
    ("image.", "images"),
    ("app.", "images"),
    ("release.", "images"),
    ("branding.", "images"),
    ("login", "access"),
    ("account.", "access"),
    ("user.", "access"),
    ("instance.", "access"),
    ("backup.", "access"),
    ("alerts.", "access"),
)
PAGE = 60


def category(action: str) -> str:
    for prefix, cat in _PREFIXES:
        if action.startswith(prefix):
            return cat
    return "access"


@dataclass(frozen=True)
class Filters:
    category: str = ""          # one of CATEGORIES, or "" for all
    license: int | None = None
    user: str = ""
    q: str = ""
    before: int | None = None   # timestamp cursor: only entries strictly older

    @classmethod
    def parse(cls, params) -> "Filters":
        cat = params.get("category", "")
        lic = (params.get("license") or "").strip().lstrip("0")
        before = (params.get("before") or "").strip()
        return cls(category=cat if cat in CATEGORIES else "",
                   license=int(lic) if lic.isdigit() and 0 < int(lic) < 10000 else None,
                   user=(params.get("user") or "").strip()[:64],
                   q=(params.get("q") or "").strip()[:100],
                   before=int(before) if before.isdigit() else None)

    def query(self, **change) -> str:
        """Query string of these filters with some changed (for links)."""
        d = {"category": self.category, "license": self.license or "", "user": self.user, "q": self.q,
             "before": self.before or ""} | change
        return urlencode({k: v for k, v in d.items() if v not in ("", None)})

    @property
    def active(self) -> bool:
        return bool(self.category or self.license or self.user or self.q)


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _audit(conn, f: Filters, limit: int) -> list[dict]:
    if f.category == "commands":
        where, args = ["action LIKE 'license.terminal_%'"], []
    else:
        where, args = ["action != 'license.command'"], []        # commands come from their own table
    if f.before:
        where.append("ts < ?"); args.append(f.before)
    if f.license:
        where.append("target = ?"); args.append(license_id(f.license))
    if f.user:
        where.append("username = ?"); args.append(f.user)
    if f.q:
        where.append("(" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in ("action", "detail", "target", "username", "ip")) + ")")
        args += [_like(f.q)] * 5
    if f.category and f.category != "commands":
        prefixes = [p for p, c in _PREFIXES if c == f.category]
        where.append("(" + " OR ".join("action LIKE ?" for _ in prefixes) + ")")
        args += [p + "%" for p in prefixes]
        if f.category == "licenses":
            where.append("action NOT LIKE 'license.terminal_%'")
    rows = conn.execute(f"SELECT * FROM audit WHERE {' AND '.join(where)} ORDER BY ts DESC, id DESC LIMIT ?",
                        (*args, limit)).fetchall()
    out = []
    for r in rows:
        t = r["target"] or ""
        out.append({"src": "audit", "id": r["id"], "ts": r["ts"], "category": category(r["action"]),
                    "action": r["action"], "actor": r["username"],
                    "license": int(t) if t.isdigit() and len(t) == 4 else None, "target": r["target"],
                    "detail": r["detail"], "ip": r["ip"], "cmd": None})
    return out


def _commands(conn, f: Filters, limit: int) -> list[dict]:
    if f.category and f.category != "commands":
        return []
    where, args = ["type NOT IN ('wifi_scan')"], []          # commands.QUIET_KINDS
    if f.before:
        where.append("created_at < ?"); args.append(f.before)
    if f.license:
        where.append("license = ?"); args.append(f.license)
    if f.user:
        where.append("created_by = ?"); args.append(f.user)
    if f.q:
        where.append("(" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in ("type", "args", "result", "output")) + ")")
        args += [_like(f.q)] * 4
    rows = conn.execute(f"SELECT * FROM commands WHERE {' AND '.join(where)} ORDER BY created_at DESC, id DESC LIMIT ?",
                        (*args, limit)).fetchall()
    return [{"src": "command", "id": r["id"], "ts": r["created_at"], "category": "commands",
             "action": "command." + r["type"], "actor": r["created_by"], "license": r["license"],
             "target": license_id(r["license"]), "detail": None, "ip": None,
             "cmd": dict(r) | {"args": json.loads(r["args"])}} for r in rows]


def _merge(conn, f: Filters, limit: int) -> list[dict]:
    return sorted(_audit(conn, f, limit) + _commands(conn, f, limit),
                  key=lambda e: (e["ts"], e["src"] == "command", e["id"]), reverse=True)


def entries(conn: sqlite3.Connection, f: Filters, limit: int = PAGE) -> tuple[list[dict], int | None]:
    """Newest first. Returns the entries and the cursor of the next page (None at the end).
    A page never splits entries of the same second, so following the cursor loses none."""
    merged = _merge(conn, f, limit + 1)
    if len(merged) <= limit:
        return merged, None
    page = merged[:limit]
    last = page[-1]["ts"]
    if merged[limit]["ts"] == last:
        same = [e for e in _merge(conn, replace(f, before=last + 1), 10_000) if e["ts"] == last]
        page = [e for e in page if e["ts"] != last] + same
    return page, last


def grouped(entries: list[dict]) -> list[dict]:
    """Consecutive lines typed in the same terminal become one entry (newest first)."""
    out: list[dict] = []
    for e in entries:
        prev = out[-1] if out else None
        if (e["action"] == "license.terminal_input" and prev is not None and prev["action"] == "license.terminal_input"
                and prev["actor"] == e["actor"] and prev["license"] == e["license"] and prev["ts"] - e["ts"] < 1800):
            prev["lines"].insert(0, e["detail"] or "")
            prev["first_ts"] = e["ts"]
            continue
        if e["action"] == "license.terminal_input":
            e = e | {"lines": [e["detail"] or ""], "first_ts": e["ts"]}
        out.append(e)
    return out


def users(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute("SELECT username FROM audit WHERE username IS NOT NULL UNION "
                        "SELECT created_by FROM commands WHERE created_by IS NOT NULL ORDER BY 1").fetchall()
    return [r[0] for r in rows]
