"""Android sparse images used as deltas (prototype P4).

A delta is a standard sparse image (v1.0) covering the whole partition: blocks equal to the
base are DONT_CARE (fastboot and the bootloader skip them), changed blocks are RAW, or FILL
when a block is one repeated 32-bit word. Flashing BASE then DELTA leaves the partition
byte-identical to TARGET.
"""
import hashlib
import mmap
import os
import queue
import struct
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAGIC = 0xED26FF3A
RAW, FILL, DONT_CARE, CRC32 = 0xCAC1, 0xCAC2, 0xCAC3, 0xCAC4
BLK = 4096
WINDOW = 16 * 1024 * 1024


class SparseError(ValueError):
    pass


def sha256_file(path: Path, on_bytes=None) -> str:
    """SHA-256 of a file; on_bytes(n) after each block read (build progress)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(WINDOW):
            h.update(chunk)
            if on_bytes:
                on_bytes(len(chunk))
    return h.hexdigest()


def data_extents(path: Path) -> list[tuple[int, int]]:
    """The parts of a sparse file that hold data, as (start, end) byte ranges rounded out to
    whole blocks (SEEK_DATA / SEEK_HOLE)."""
    out: list[tuple[int, int]] = []
    size = os.path.getsize(path)
    fd = os.open(path, os.O_RDONLY)
    try:
        pos = 0
        while pos < size:
            try:
                start = os.lseek(fd, pos, os.SEEK_DATA)
            except OSError:                       # ENXIO: only a hole after pos
                break
            end = os.lseek(fd, start, os.SEEK_HOLE)
            start, end = start - start % BLK, min(size, -(-end // BLK) * BLK)
            if out and start <= out[-1][1]:
                out[-1] = (out[-1][0], max(out[-1][1], end))
            else:
                out.append((start, end))
            pos = end
    finally:
        os.close(fd)
    return out


def _windows(base: Path, target: Path, overlay: list[tuple[int, int]] | None = None):
    """(base, target) windows, read ahead on a thread so the disk works while we compare.
    With overlay (data_extents of a sparse target) the target is the base with those ranges
    of the target file laid over it: only they are read from the target."""
    q: queue.Queue = queue.Queue(maxsize=4)
    stop = threading.Event()

    def reader() -> None:
        try:
            with open(base, "rb") as fb, open(target, "rb") as ft:
                off, ei = 0, 0
                while not stop.is_set():
                    if overlay is None:
                        b = ft.read(WINDOW)
                        if not b:
                            break
                        q.put((fb.read(len(b)), b))
                        continue
                    a = fb.read(WINDOW)
                    if not a:
                        break
                    end, buf = off + len(a), None
                    while ei < len(overlay) and overlay[ei][0] < end:
                        s, e = max(overlay[ei][0], off), min(overlay[ei][1], end)
                        if s < e:
                            ft.seek(s)
                            data = ft.read(e - s)
                            if len(data) != e - s:
                                raise SparseError("the target is shorter than the base")
                            buf = buf if buf is not None else bytearray(a)
                            buf[s - off:e - off] = data
                        if overlay[ei][1] > end:
                            break
                        ei += 1
                    q.put((a, a if buf is None else bytes(buf)))
                    off = end
            q.put(None)
        except BaseException as e:  # noqa: BLE001 - handed to the consumer
            q.put(e)

    t = threading.Thread(target=reader, name="delta-read", daemon=True)
    t.start()
    try:
        while (item := q.get()) is not None:
            if isinstance(item, BaseException):
                raise item
            yield item
    finally:
        stop.set()
        while t.is_alive():                    # unblock a reader waiting on a full queue
            try:
                q.get_nowait()
            except queue.Empty:
                t.join(0.05)


def _changed_runs(base: Path, target: Path, size: int, on_bytes=None, target_hash=None, overlay=None):
    """Yield (first_block, [blocks]) for runs of consecutive changed blocks. target_hash, a
    hashlib object, gets the target's bytes on a thread of its own (one read for both)."""
    run_start, run = None, []
    hasher = ThreadPoolExecutor(max_workers=1, thread_name_prefix="delta-hash") if target_hash else None
    hashing: deque = deque()
    try:
        off = 0
        for a, b in _windows(base, target, overlay):
            if hasher:
                hashing.append(hasher.submit(target_hash.update, b))   # one worker: in order
                if len(hashing) > 4:                    # bounds memory if hashing falls behind
                    hashing.popleft().result()
            if a is not b and a != b:
                for i in range(0, len(b), BLK):
                    if a[i:i + BLK] != b[i:i + BLK]:
                        blk = (off + i) // BLK
                        if run_start is not None and run_start + len(run) == blk:
                            run.append(b[i:i + BLK])
                        else:
                            if run:
                                yield run_start, run
                            run_start, run = blk, [b[i:i + BLK]]
            off += len(b)
            if on_bytes:
                on_bytes(len(b))
        if off != size:
            raise SparseError("the target changed size while reading")
        for f in hashing:
            f.result()
    finally:
        if hasher:
            hasher.shutdown(wait=True)
    if run:
        yield run_start, run


def overlay_hash(base: Path, target: Path, overlay: list[tuple[int, int]], h, on_bytes=None,
                 stop: threading.Event | None = None) -> None:
    """Feeds h the target as it would be on the tablet: the base with the overlay laid over it.
    The base is mapped, not read: the hash runs straight on the page cache, no copies."""
    size = os.path.getsize(base)
    with open(base, "rb") as fb, open(target, "rb") as ft, \
            mmap.mmap(fb.fileno(), 0, access=mmap.ACCESS_READ) as mb:
        view = memoryview(mb)
        try:
            pos = 0
            for s, e in [*overlay, (size, size)]:
                while pos < s:                       # the base, in windows (progress, stop)
                    if stop is not None and stop.is_set():
                        raise SparseError("stopped")
                    n = min(WINDOW * 4, s - pos)
                    h.update(view[pos:pos + n])
                    pos += n
                    if on_bytes:
                        on_bytes(n)
                if s < e:
                    ft.seek(s)
                    data = ft.read(e - s)
                    if len(data) != e - s:
                        raise SparseError("the target is shorter than the base")
                    h.update(data)
                    pos = e
                    if on_bytes:
                        on_bytes(e - s)
        finally:
            view.release()


def _overlay_runs(base: Path, target: Path, overlay: list[tuple[int, int]]):
    """(first_block, [blocks]) for runs of changed blocks, reading only the overlay's ranges."""
    run_start, run = None, []
    with open(base, "rb") as fb, open(target, "rb") as ft:
        for s, e in overlay:
            for off in range(s, e, WINDOW):
                n = min(WINDOW, e - off)
                fb.seek(off)
                ft.seek(off)
                a, b = fb.read(n), ft.read(n)
                if len(a) != n or len(b) != n:
                    raise SparseError("the target is shorter than the base")
                if a == b:
                    continue
                for i in range(0, n, BLK):
                    if a[i:i + BLK] != b[i:i + BLK]:
                        blk = (off + i) // BLK
                        if run_start is not None and run_start + len(run) == blk:
                            run.append(b[i:i + BLK])
                        else:
                            if run:
                                yield run_start, run
                            run_start, run = blk, [b[i:i + BLK]]
    if run:
        yield run_start, run


def _fill_word(block: bytes) -> bytes | None:
    w = block[:4]
    return w if block == w * (BLK // 4) else None


def make_delta(base: Path, target: Path, out: Path, on_bytes=None, target_hash=None, overlay=None) -> dict:
    """Writes the delta; target_hash (hashlib object), if given, ends up with the target's hash.
    overlay: see _windows (the target is a sparse file holding only what differs)."""
    size = os.path.getsize(target)
    if size != os.path.getsize(base) or size % BLK:
        raise SparseError("base and target must have the same size, a multiple of 4096")
    total = size // BLK
    chunks, cursor, raw_blocks = [], 0, 0
    if overlay is not None and target_hash is None:      # only the overlay can differ
        runs = _overlay_runs(base, target, overlay)
    else:
        runs = _changed_runs(base, target, size, on_bytes, target_hash, overlay)
    for start, blocks in runs:
        if start > cursor:
            chunks.append((DONT_CARE, start - cursor, b""))
        i = 0
        while i < len(blocks):
            w = _fill_word(blocks[i])
            j = i + 1
            if w is not None:
                while j < len(blocks) and blocks[j] == blocks[i]:
                    j += 1
                chunks.append((FILL, j - i, w))
            else:
                while j < len(blocks) and _fill_word(blocks[j]) is None:
                    j += 1
                chunks.append((RAW, j - i, b"".join(blocks[i:j])))
                raw_blocks += j - i
            i = j
        cursor = start + len(blocks)
    if cursor < total:
        chunks.append((DONT_CARE, total - cursor, b""))
    tmp = out.with_name(out.name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(struct.pack("<IHHHHIIII", MAGIC, 1, 0, 28, 12, BLK, total, len(chunks), 0))
        for ctype, nblk, data in chunks:
            f.write(struct.pack("<HHII", ctype, 0, nblk, 12 + len(data)))
            f.write(data)
    os.replace(tmp, out)
    return {"chunks": len(chunks), "changed_blocks": sum(n for t, n, _ in chunks if t != DONT_CARE),
            "raw_blocks": raw_blocks}


def chunks(path: Path):
    """Yield (first_block, type, blocks, data) for each chunk; validates the structure."""
    with open(path, "rb") as f:
        head = f.read(28)
        if len(head) != 28:
            raise SparseError("not a sparse image")
        magic, major, _, fhs, chs, blk, total, count, _ = struct.unpack("<IHHHHIIII", head)
        if magic != MAGIC or major != 1 or fhs != 28 or chs != 12 or blk != BLK:
            raise SparseError("not a supported sparse image")
        pos = 0
        for _ in range(count):
            hdr = f.read(12)
            if len(hdr) != 12:
                raise SparseError("truncated sparse image")
            ctype, _, nblk, tsz = struct.unpack("<HHII", hdr)
            data = f.read(tsz - 12)
            if len(data) != tsz - 12 or (ctype == RAW and len(data) != nblk * BLK) or \
                    (ctype == FILL and len(data) != 4) or ctype not in (RAW, FILL, DONT_CARE, CRC32):
                raise SparseError("corrupt sparse chunk")
            yield pos, ctype, nblk, data
            if ctype != CRC32:
                pos += nblk
        if pos != total:
            raise SparseError("chunks do not cover the partition")


def apply_delta(image: Path, delta: Path) -> None:
    """Write DELTA onto IMAGE in place (verification and tests)."""
    with open(image, "r+b") as f:
        for pos, ctype, nblk, data in chunks(delta):
            if ctype == RAW:
                f.seek(pos * BLK)
                f.write(data)
            elif ctype == FILL:
                f.seek(pos * BLK)
                f.write(data * (nblk * BLK // 4))
