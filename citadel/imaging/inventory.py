"""Which image each tablet runs, and which archives can go.

**Installed image.** Images built since 0.5 carry their build number in the signed lvs.json;
Sentinel 0.11 reports it as `image_build`, so the match is exact. Older images (or an older
Sentinel) only report the system build, "LvOS 1 (<release>)": then the newest finished
build of that license for that release is the probable one.

**Cleanup.** Kept: for each license its newest finished image and the one on the tablet;
the base archive of the newest release and of every release a kept image uses; anything
queued or running. Everything else (older images, failed builds, unused base archives)
can be removed: the archive file and its row, with an entry in the log.
"""
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from citadel import db, licenses
from citadel.config import Config
from citadel.imaging import catalog

_RELEASE_IN_BUILD = re.compile(r"\(([^()\s]+)\)\s*$")


def reported_release(build: str | None) -> str | None:
    """"LvOS 1 (2026.12.8)" → "2026.12.8"."""
    m = _RELEASE_IN_BUILD.search(build or "")
    return m.group(1) if m else None


def installed(conn: sqlite3.Connection, row: sqlite3.Row) -> dict | None:
    """What the license's tablet runs: {"build": id or None, "release": str, "exact": bool}."""
    st = licenses.status(row)
    info = licenses.device_info(row)
    build_id = st.get("image_build")
    if isinstance(build_id, int) and build_id > 0:
        b = conn.execute("SELECT id, release FROM builds WHERE id = ? AND license = ?",
                         (build_id, row["number"])).fetchone()
        return {"build": build_id, "release": b["release"] if b else reported_release(st.get("build")),
                "exact": True, "known": b is not None}
    release = reported_release(st.get("build") or info.get("build"))
    if not release:
        return None
    b = conn.execute("SELECT id FROM builds WHERE license = ? AND kind = 'license' AND release = ? AND state = 'done' "
                     "ORDER BY id DESC LIMIT 1", (row["number"], release)).fetchone()
    return {"build": b["id"] if b else None, "release": release, "exact": False, "known": b is not None}


def installed_all(conn: sqlite3.Connection) -> dict[int, dict]:
    out = {}
    for row in conn.execute("SELECT * FROM licenses WHERE status IS NOT NULL OR device_info IS NOT NULL"):
        got = installed(conn, row)
        if got:
            out[row["number"]] = got
    return out


@dataclass
class Plan:
    remove: list[dict] = field(default_factory=list)     # {"row", "path", "bytes", "why"}
    kept_bytes: int = 0

    @property
    def bytes(self) -> int:
        return sum(i["bytes"] for i in self.remove)


def _size(path: Path | None) -> int:
    try:
        return path.stat().st_size if path else 0
    except OSError:
        return 0


def _path(cfg: Config, row) -> Path | None:
    if not row["file"]:
        return None
    root = cfg.builds_dir.resolve()
    p = (root / row["file"]).resolve()
    return p if root in p.parents else None


def plan(cfg: Config, conn: sqlite3.Connection) -> Plan:
    rows = conn.execute("SELECT * FROM builds ORDER BY id DESC").fetchall()
    on_tablets = {v["build"] for v in installed_all(conn).values() if v["build"]}
    keep: set[int] = set()
    newest_per_license: set[int] = set()
    for r in rows:
        if r["state"] in ("queued", "running"):
            keep.add(r["id"])
        elif r["kind"] == "license" and r["state"] == "done" and r["license"] not in newest_per_license:
            newest_per_license.add(r["license"])
            keep.add(r["id"])
    keep |= on_tablets
    rels = [r for r in catalog.releases(cfg.os_dir) if not r.problem]
    needed = {r["release"] for r in rows if r["id"] in keep and r["kind"] == "license"}
    if rels:
        needed.add(rels[0].name)                            # the newest release: next images use it
    newest_base: set[str] = set()
    for r in rows:
        if r["kind"] == "base" and r["state"] == "done" and r["release"] in needed and r["release"] not in newest_base:
            newest_base.add(r["release"])
            keep.add(r["id"])
    out = Plan()
    for r in rows:
        path = _path(cfg, r)
        size = _size(path)
        if r["id"] in keep:
            out.kept_bytes += size
            continue
        if r["state"] == "failed":
            why = "failed"
        elif r["kind"] == "base":
            why = "superseded" if r["release"] in newest_base else "base_unused"
        else:
            why = "superseded"
        out.remove.append({"row": r, "path": path, "bytes": size, "why": why})
    return out


def clean(cfg: Config, conn: sqlite3.Connection, user=None, ip: str | None = None) -> tuple[int, int]:
    """Applies the plan computed now (not one shown earlier). Returns (builds, bytes) removed."""
    p = plan(cfg, conn)
    for item in p.remove:
        r = item["row"]
        if item["path"]:
            item["path"].unlink(missing_ok=True)
        conn.execute("DELETE FROM builds WHERE id = ? AND state NOT IN ('queued', 'running')", (r["id"],))
    if p.remove:
        db.audit(conn, "image.cleaned", user=user, ip=ip,
                 detail=f"{len(p.remove)} builds, {p.bytes // 2**20} MB: "
                        + ", ".join(f"#{i['row']['id']}" for i in p.remove)[:400])
    return len(p.remove), p.bytes
