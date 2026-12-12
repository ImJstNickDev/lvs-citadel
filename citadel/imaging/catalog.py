"""OS releases (`data/os/`) and the APK catalogue (`data/apps/`).

An OS release is a folder `data/os/<release>/` with the partition images and `release.json`:

    {"v": 1, "release": "2026.12.1", "device": "TB-8505F", "product": "akita_row_wifi",
     "notes": "...", "profile": "profile.json",
     "partitions": [{"name": "vbmeta", "file": "vbmeta.img", "sha256": "..."}, ...]}

`partitions` is in flashing order and must contain `system` (the base of every license
image). `profile` (optional) is the device profile LVS Sentinel applies after setup.
"""
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from citadel.imaging import apk, ext4

SENTINEL = "org.lvs.sentinel"
RELEASE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PARTITION_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")


class CatalogError(ValueError):
    pass


@dataclass(frozen=True)
class Partition:
    name: str
    path: Path
    sha256: str

    @property
    def bytes(self) -> int:
        return self.path.stat().st_size if self.path.exists() else 0


@dataclass(frozen=True)
class Release:
    name: str
    dir: Path
    device: str
    product: str
    notes: str
    partitions: tuple[Partition, ...]
    profile: dict | None
    problem: str | None = None

    @property
    def system(self) -> Partition:
        return next(p for p in self.partitions if p.name == "system")

    @property
    def variant(self) -> str:
        """"dev" (open USB debugging, for a development Citadel reached over `adb reverse`) or
        "closed" (every delivered tablet). Read from `ro.lvs.variant` in the system image;
        a release without it counts as closed."""
        return _variant(self.system.path)


def _load_release(d: Path) -> Release:
    try:
        meta = json.loads((d / "release.json").read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise CatalogError(f"release.json: {e}") from e
    name = meta.get("release", "")
    if not RELEASE_RE.match(str(name)) or name != d.name:
        raise CatalogError("release name must match its folder")
    parts, seen = [], set()
    for p in meta.get("partitions", []):
        pname, pfile, psha = p.get("name", ""), p.get("file", ""), p.get("sha256", "")
        if not PARTITION_RE.match(pname) or not FILE_RE.match(pfile) or not SHA_RE.match(psha) or pname in seen:
            raise CatalogError(f"invalid partition entry {pname!r}")
        seen.add(pname)
        parts.append(Partition(pname, d / pfile, psha))
    if "system" not in seen:
        raise CatalogError("no system partition")
    profile = None
    if meta.get("profile"):
        if not FILE_RE.match(meta["profile"]):
            raise CatalogError("invalid profile file name")
        try:
            profile = json.loads((d / meta["profile"]).read_text())
        except (OSError, json.JSONDecodeError) as e:
            raise CatalogError(f"profile: {e}") from e
    missing = [p.path.name for p in parts if not p.path.is_file()]
    return Release(name, d, str(meta.get("device", "")), str(meta.get("product", "")), str(meta.get("notes", "")),
                   tuple(parts), profile, f"missing: {', '.join(missing)}" if missing else None)


_VARIANTS: dict[tuple, str] = {}
VARIANT_PROP = "/system/product/etc/build.prop"


def _variant(image: Path) -> str:
    try:
        st = image.stat()
    except OSError:
        return "closed"
    key = (str(image), st.st_size, st.st_mtime_ns)
    if key not in _VARIANTS:
        try:
            props = ext4.read(image, VARIANT_PROP).decode(errors="replace")
        except (ext4.Ext4Error, OSError):
            props = ""
        m = re.search(r"^ro\.lvs\.variant=(\w+)\s*$", props, re.MULTILINE)
        _VARIANTS[key] = "dev" if m and m.group(1) == "dev" else "closed"
    return _VARIANTS[key]


def releases(os_dir: Path) -> list[Release]:
    out = []
    if not os_dir.is_dir():
        return out
    for d in sorted(os_dir.iterdir(), reverse=True):
        if not d.is_dir() or not (d / "release.json").is_file():
            continue
        try:
            out.append(_load_release(d))
        except CatalogError as e:
            out.append(Release(d.name, d, "", "", "", (), None, str(e)))
    return out


def release(os_dir: Path, name: str) -> Release | None:
    if not RELEASE_RE.match(name or ""):
        return None
    d = os_dir / name
    if not (d / "release.json").is_file():
        return None
    try:
        return _load_release(d)
    except CatalogError:
        return None


# --- apps ---------------------------------------------------------------------------------

@dataclass(frozen=True)
class App:
    package: str
    version_code: int
    version_name: str
    path: Path
    sha256: str
    added: int
    added_by: str

    @property
    def ref(self) -> str:
        return f"{self.package}:{self.version_code}"

    @property
    def bytes(self) -> int:
        return self.path.stat().st_size


def apps(apps_dir: Path) -> list[App]:
    """All APKs in the catalogue, by package then newest version first."""
    out = []
    if not apps_dir.is_dir():
        return out
    for meta in sorted(apps_dir.glob("*/*.json")):
        try:
            m = json.loads(meta.read_text())
            a = App(m["package"], int(m["version_code"]), m.get("version_name", ""), meta.with_suffix(".apk"),
                    m["sha256"], int(m.get("added", 0)), m.get("added_by", ""))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if a.path.is_file() and PACKAGE_RE.match(a.package) and meta.parent.name == a.package:
            out.append(a)
    out.sort(key=lambda a: (a.package != SENTINEL, a.package, -a.version_code))
    return out


def latest(apps_list: list[App]) -> dict[str, App]:
    out: dict[str, App] = {}
    for a in apps_list:
        if a.package not in out or a.version_code > out[a.package].version_code:
            out[a.package] = a
    return out


def find(apps_dir: Path, ref: str) -> App | None:
    return next((a for a in apps(apps_dir) if a.ref == ref), None)


def add_apk(apps_dir: Path, upload: Path, sha256: str, now: int, username: str) -> App:
    info = apk.read(upload)
    if not PACKAGE_RE.match(info.package):
        raise CatalogError("invalid package name")
    d = apps_dir / info.package
    target = d / f"{info.version_code}.apk"
    if target.exists():
        raise CatalogError("this version is already in the catalogue")
    d.mkdir(parents=True, exist_ok=True)
    shutil.move(upload, target)
    meta = {"package": info.package, "version_code": info.version_code, "version_name": info.version_name,
            "sha256": sha256, "added": now, "added_by": username}
    target.with_suffix(".json").write_text(json.dumps(meta, indent=1) + "\n")
    return App(info.package, info.version_code, info.version_name, target, sha256, now, username)


def remove(app: App) -> None:
    app.path.with_suffix(".json").unlink(missing_ok=True)
    app.path.unlink(missing_ok=True)
    try:
        app.path.parent.rmdir()
    except OSError:
        pass
