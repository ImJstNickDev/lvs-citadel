"""Parallel deflate for the large entries of `.lvsimg` archives (the way pigz does it).

The data is cut into fixed 4 MB pieces; each is deflated on its own thread (zlib releases the
GIL), primed with the 32 KB before it and closed with a sync flush, so the pieces join into one
valid deflate stream, ended by an empty final block. The result depends only on the data and
the level, not on the number of threads.

The pieces are deflated with ISA-L (Intel's igzip, python `isal`) at level 3: about 6× faster
than zlib at level 6 for archives about 8 % larger (a 4 GB system: 15 s -> 2.4 s on 8 threads).
Without it, zlib at level 6. Either way the output is plain deflate any unzip reads.
"""
import hashlib
import mmap
import os
import zlib

try:                                        # ISA-L: same API as zlib, much faster
    from isal import isal_zlib as _zlib
    LEVEL = 3
    crc32, crc32_combine = _zlib.crc32, _zlib.crc32_combine
except ImportError:                         # pragma: no cover - the image always has it
    _zlib = zlib
    LEVEL = 6
    crc32 = zlib.crc32

    def crc32_combine(crc1: int, crc2: int, len2: int) -> int:
        """zlib's crc32_combine (GF(2) matrices): CRC of A+B from CRC(A), CRC(B), len(B)."""
        def times(mat, vec):
            out, i = 0, 0
            while vec:
                if vec & 1:
                    out ^= mat[i]
                vec >>= 1
                i += 1
            return out

        def square(mat):
            return [times(mat, mat[n]) for n in range(32)]

        if len2 <= 0:
            return crc1
        odd = [0xEDB88320] + [1 << n for n in range(31)]
        even = square(odd)
        odd = square(even)
        while True:
            even = square(odd)
            if len2 & 1:
                crc1 = times(even, crc1)
            len2 >>= 1
            if not len2:
                break
            odd = square(even)
            if len2 & 1:
                crc1 = times(odd, crc1)
            len2 >>= 1
            if not len2:
                break
        return crc1 ^ crc2
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

PIECE = 4 * 1024 * 1024
DICT = 32 * 1024


def workers() -> int:
    # measured on 24 cores, base archive: 4 threads 4.2 s, 8 3.4 s, 16 3.1 s, 24 3.2 s
    return max(1, min(os.cpu_count() or 1, 16))


def _piece(level: int, data: bytes, zdict: bytes) -> bytes:
    c = _zlib.compressobj(level, _zlib.DEFLATED, -15, zdict=zdict) if zdict else \
        _zlib.compressobj(level, _zlib.DEFLATED, -15)
    return c.compress(data) + c.flush(_zlib.Z_SYNC_FLUSH)


def _piece_crc(level: int, data, zdict) -> tuple[bytes, int]:
    return _piece(level, data, zdict), crc32(data)


class ParallelDeflate:
    """Stands in for zlib.compressobj(level, DEFLATED, -15): compress(data) returns the
    finished output so far (in order), flush() the rest and the end of the stream."""

    def __init__(self, pool: ThreadPoolExecutor, threads: int, level: int = LEVEL):
        self.pool, self.level = pool, level
        self.limit = threads * 2                # pieces in flight: bounds memory to ~16 per thread
        self.pending: deque = deque()
        self.buf = b""
        self.tail = b""

    def _submit(self, data) -> None:
        self.pending.append(self.pool.submit(_piece, self.level, data, self.tail))
        self.tail = bytes(data[-DICT:])

    def _ready(self, wait: bool) -> bytes:
        out = []
        while self.pending and (wait or len(self.pending) > self.limit or self.pending[0].done()):
            out.append(self.pending.popleft().result())
        return b"".join(out)

    def compress(self, data) -> bytes:
        data = self.buf + bytes(data) if self.buf else bytes(data)
        view, i = memoryview(data), 0
        while len(data) - i >= PIECE:
            self._submit(view[i:i + PIECE])      # a view: no copy; it keeps data alive
            i += PIECE
        self.buf = data[i:]
        return self._ready(False)

    def flush(self) -> bytes:
        if self.buf:
            self._submit(self.buf)
            self.buf = b""
        return self._ready(True) + zlib.compressobj(6, zlib.DEFLATED, -15).flush()   # the empty final block


_ENTRY_PARTS = ("_crc", "_file_size", "_compress_size", "_fileobj")


class Deflater:
    """One archive's thread pools: open_entry() for entries written piece by piece, add_file()
    for files on disk."""

    def __init__(self, pool: ThreadPoolExecutor, hasher: ThreadPoolExecutor, threads: int):
        self.pool, self.hasher, self.threads = pool, hasher, threads

    @contextmanager
    def open_entry(self, z, info):
        with z.open(info, "w", force_zip64=True) as dst:
            # zipfile's entry writer calls its compressor's compress()/flush(): swap in the
            # parallel one; with a zipfile that works otherwise, it simply stays serial
            if self.threads > 1 and getattr(dst, "_compressor", None) is not None:
                dst._compressor = ParallelDeflate(self.pool, self.threads)
            yield dst

    def add_file(self, z, info, path, on_bytes=None) -> str:
        """Adds a file as a deflated entry; returns its SHA-256. The file is mapped, not read;
        the pool deflates and checksums (CRC-32) the pieces, another thread hashes it whole."""
        h = hashlib.sha256()
        size = os.path.getsize(path)
        with open(path, "rb") as f, z.open(info, "w", force_zip64=True) as dst:
            if size == 0:
                return h.hexdigest()
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                view = memoryview(mm)
                try:
                    hashing = self.hasher.submit(_hash_view, h, view)
                    if all(hasattr(dst, a) for a in _ENTRY_PARTS):
                        self._deflate_raw(dst, view, on_bytes)
                    else:                       # pragma: no cover - another zipfile: serial
                        for i in range(0, size, PIECE):
                            dst.write(view[i:i + PIECE])
                            if on_bytes:
                                on_bytes(min(PIECE, size - i))
                    hashing.result()
                finally:
                    view.release()
        return h.hexdigest()

    def _deflate_raw(self, dst, view, on_bytes) -> None:
        """Writes the pieces' deflate output straight into the entry and sets the sizes and the
        CRC that zipfile would otherwise compute over the whole file on this thread. zipfile's
        own compressor, never fed, ends the stream with an empty final block on close."""
        pending: deque = deque()
        crc, limit = 0, self.threads * 2

        def collect() -> None:
            nonlocal crc
            fut, n = pending.popleft()
            out, c = fut.result()
            dst._fileobj.write(out)
            dst._compress_size += len(out)
            dst._file_size += n
            crc = crc32_combine(crc, c, n)
            if on_bytes:
                on_bytes(n)

        for i in range(0, len(view), PIECE):
            piece = view[i:i + PIECE]
            pending.append((self.pool.submit(_piece_crc, LEVEL, piece, view[max(0, i - DICT):i]), len(piece)))
            while pending and (len(pending) > limit or pending[0][0].done()):
                collect()
        while pending:
            collect()
        dst._crc = crc


def _hash_view(h, view) -> None:
    for i in range(0, len(view), 64 << 20):
        h.update(view[i:i + (64 << 20)])


@contextmanager
def deflating():
    """Thread pools for one archive; yields a Deflater."""
    n = workers()
    with ThreadPoolExecutor(max_workers=n, thread_name_prefix="deflate") as pool, \
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="archive-hash") as hasher:
        yield Deflater(pool, hasher, n)
