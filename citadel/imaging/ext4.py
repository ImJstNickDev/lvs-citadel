"""Write and remove files in an ext4 image with debugfs: no mount, no privileges (prototype P4).

Written files, created directories and their parents get fixed owner, mode, timestamps and
SELinux label, and E2FSPROGS_FAKE_TIME pins the superblock times, so the same inputs give a
byte-identical image.
"""
import hashlib
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

FIXED_TIME = "20090101000000"
FAKE_TIME = "1230768000"           # the same instant, for the superblock
SYSTEM_FILE = b"u:object_r:system_file:s0\x00"
SAFE = re.compile(r"^/[A-Za-z0-9._/-]+$")


class Ext4Error(RuntimeError):
    pass


@dataclass(frozen=True)
class Entry:
    path: str          # absolute path inside the image, e.g. /system/product/etc/lvs/lvs.json
    source: Path       # file on the host
    mode: int = 0o644
    label: str = "u:object_r:system_file:s0"    # SELinux label (file_contexts of the path)


def _env() -> dict:
    return {**os.environ, "E2FSPROGS_FAKE_TIME": FAKE_TIME, "LC_ALL": "C"}


def _debugfs(image: Path, *args: str, write: bool = False, script: str | None = None) -> subprocess.CompletedProcess:
    cmd = ["debugfs"] + (["-w"] if write else []) + list(args) + [str(image)]
    return subprocess.run(cmd, input=script, capture_output=True, env=_env(), check=False,
                          text=script is not None)


def exists(image: Path, path: str) -> bool:
    r = _debugfs(image, "-R", f"stat {path}")
    return r.returncode == 0 and b"File not found" not in r.stderr and r.stdout.strip() != b""


def _script_output(image: Path, commands: list[str]) -> dict[str, bytes]:
    """Runs read-only commands in one debugfs (one opening of the image) and splits stdout by
    command: in a script debugfs echoes each one as "debugfs: <command>"."""
    r = _debugfs(image, "-f", "-", script="\n".join(commands) + "\n")
    out: dict[str, bytes] = {}
    current = None
    data = r.stdout.encode() if isinstance(r.stdout, str) else r.stdout     # text mode with a script
    for line in data.splitlines(keepends=True):
        if line.startswith(b"debugfs: "):
            current = line[9:].rstrip(b"\n").decode()
            out[current] = b""
        elif current is not None:
            out[current] += line
    return out


def exists_many(image: Path, paths: list[str]) -> dict[str, bool]:
    for p in paths:
        if not SAFE.match(p):
            raise Ext4Error(f"unsupported path {p!r}")
    out = _script_output(image, [f"stat {p}" for p in paths])
    return {p: b"Inode:" in out.get(f"stat {p}", b"") for p in paths}


def read(image: Path, path: str) -> bytes:
    r = _debugfs(image, "-R", f"cat {path}")
    if r.returncode != 0 or (not r.stdout and b"File not found" in r.stderr):
        raise Ext4Error(f"cannot read {path}")
    return r.stdout


def write_files(image: Path, entries: list[Entry], workdir: Path) -> None:
    for e in entries:
        if not SAFE.match(e.path) or not SAFE.match(str(e.source.resolve())):
            raise Ext4Error(f"unsupported path {e.path!r}")
    labels: dict[str, Path] = {}

    def label_file(name: str) -> Path:
        if name not in labels:
            if not re.match(r"^u:object_r:[a-z0-9_]+:s0$", name):
                raise Ext4Error(f"unsupported label {name!r}")
            f = workdir / f"selinux-{len(labels)}"
            f.write_bytes(name.encode() + b"\x00")
            labels[name] = f
        return labels[name]

    def meta(path: str, mode: int, label: str = SYSTEM_FILE.rstrip(b"\x00").decode()) -> list[str]:
        lines = [f"sif {path} mode 0{mode:o}", f"sif {path} uid 0", f"sif {path} gid 0"]
        lines += [f"sif {path} {f} {FIXED_TIME}" for f in ("atime", "mtime", "ctime", "crtime")]
        return lines + [f"ea_set -f {label_file(label)} {path} security.selinux"]

    wanted = set()
    for e in entries:
        wanted.add(e.path)
        wanted.update(str(d) for d in PurePosixPath(e.path).parents if str(d) not in ("/", "/system"))
    present = exists_many(image, sorted(wanted))           # one debugfs instead of one per path

    script, made, created, parents = [], set(), set(), set()
    for e in sorted(entries, key=lambda x: x.path):
        p = PurePosixPath(e.path)
        missing = []
        for d in reversed(p.parents):
            if str(d) in ("/", "/system") or str(d) in made:
                continue
            if not present[str(d)]:
                missing.append(str(d))
            made.add(str(d))
        for d in missing:
            script += [f"mkdir {d}"] + meta(d, 0o40755)
            created.add(d)
        parents.add(str(p.parent))
        if present[e.path]:
            script.append(f"rm {e.path}")
        script.append(f"write {e.source.resolve()} {e.path}")
        script += meta(e.path, 0o100000 | e.mode, e.label)
    for d in sorted(parents | {str(PurePosixPath(c).parent) for c in created}):
        if d != "/":
            script += [f"sif {d} {f} {FIXED_TIME}" for f in ("atime", "mtime", "ctime")]
    r = _debugfs(image, "-f", "-", write=True, script="\n".join(script) + "\n")
    errors = [line for line in r.stderr.splitlines() if line and not line.startswith("debugfs ")]
    if r.returncode != 0 or errors:
        raise Ext4Error("debugfs: " + "; ".join(errors[:5]))


def _is_dir(image: Path, path: str) -> bool:
    r = _debugfs(image, "-R", f"stat {path}")
    if r.returncode != 0 or b"File not found" in r.stderr or not r.stdout.strip():
        raise Ext4Error(f"{path} not found")
    return b"Type: directory" in r.stdout


def _children(image: Path, path: str) -> list[str]:
    r = _debugfs(image, "-R", f"ls -p {path}")
    out = []
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        parts = line.strip().split("/")       # /inode/mode/uid/gid/name/size/
        if len(parts) >= 7 and parts[5] not in (".", ".."):
            out.append(f"{path.rstrip('/')}/{parts[5]}")
    return out


def remove(image: Path, paths: list[str]) -> None:
    """Deletes files and whole directory trees. Parents keep the fixed timestamps."""
    script, parents = [], set()

    def rm(path: str) -> None:
        if not SAFE.match(path):
            raise Ext4Error(f"unsupported path {path!r}")
        if _is_dir(image, path):
            for child in _children(image, path):
                rm(child)
            script.append(f"rmdir {path}")
        else:
            script.append(f"rm {path}")

    for p in sorted(paths):
        if str(PurePosixPath(p).parent) in ("/", "/system"):
            raise Ext4Error(f"refusing to remove {p}")
        rm(p)
        parents.add(str(PurePosixPath(p).parent))
    for d in sorted(parents):
        script += [f"sif {d} {f} {FIXED_TIME}" for f in ("atime", "mtime", "ctime")]
    r = _debugfs(image, "-f", "-", write=True, script="\n".join(script) + "\n")
    errors = [line for line in r.stderr.splitlines() if line and not line.startswith("debugfs ")]
    if r.returncode != 0 or errors:
        raise Ext4Error("debugfs: " + "; ".join(errors[:5]))
    for p in paths:
        if exists(image, p):
            raise Ext4Error(f"{p} still present after removal")


def metadata_image(image: Path, out: Path) -> bool:
    """A sparse copy of image holding only its metadata (e2image -r): inodes, directories,
    bitmaps, extent trees; file contents are holes. debugfs writes into it as into a full
    copy, without 4 GB copied. False if it cannot be made, or the folder keeps no holes."""
    r = subprocess.run(["e2image", "-r", str(image), str(out)], capture_output=True, env=_env(), check=False)
    if r.returncode != 0 or not out.exists() or out.stat().st_size != image.stat().st_size:
        out.unlink(missing_ok=True)
        return False
    from citadel.imaging.sparse import data_extents      # (sparse imports nothing from here)
    allocated = out.stat().st_blocks * 512
    extents = data_extents(out)
    # holes must exist and SEEK_DATA must report them (else holes would read as data)
    if allocated > image.stat().st_size // 4 or sum(e - s for s, e in extents) > max(allocated * 2, 64 << 20):
        out.unlink(missing_ok=True)
        return False
    # e2image keeps the used inodes but zeroes the rest of the inode tables, and leaves out
    # tables of empty groups: debugfs would then write those zeros back around a new inode.
    # The base's own bytes go in, every block it kept and every inode table whole, so that the
    # blocks debugfs touches are exactly as in a full copy.
    tables = _inode_tables(image)
    if tables is None:
        out.unlink(missing_ok=True)
        return False
    with open(image, "rb") as src, open(out, "r+b") as dst:
        for start, end in _merge(extents + tables):
            for off in range(start, end, 16 << 20):
                n = min(16 << 20, end - off)
                src.seek(off)
                dst.seek(off)
                dst.write(src.read(n))
    return True


def _inode_tables(image: Path) -> list[tuple[int, int]] | None:
    """Byte ranges of every group's inode table (dumpe2fs), None if they cannot be read."""
    r = subprocess.run(["dumpe2fs", str(image)], capture_output=True, text=True, env=_env(), check=False)
    size = re.search(r"^Block size:\s+(\d+)", r.stdout, re.M)
    found = re.findall(r"Inode table at (\d+)-(\d+)", r.stdout)
    if r.returncode != 0 or not size or not found:
        return None
    bs = int(size.group(1))
    return [(int(a) * bs, (int(b) + 1) * bs) for a, b in found]


def _merge(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def fsck(image: Path) -> None:
    r = subprocess.run(["e2fsck", "-fn", str(image)], capture_output=True, text=True, env=_env(), check=False)
    if r.returncode != 0:
        raise Ext4Error("e2fsck: " + (r.stdout + r.stderr).strip()[-500:])


def verify(image: Path, entries: list[Entry]) -> None:
    """Every entry reads back identical (all dumped by one debugfs)."""
    with tempfile.TemporaryDirectory(prefix="ext4-verify-") as d:
        _script_output(image, [f"dump {e.path} {d}/{i}" for i, e in enumerate(entries)])
        for i, e in enumerate(entries):
            got_file = Path(d) / str(i)
            if not got_file.exists():
                raise Ext4Error(f"cannot read {e.path}")
            if _sha256(got_file) != _sha256(e.source):
                raise Ext4Error(f"{e.path}: content differs after write")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()
