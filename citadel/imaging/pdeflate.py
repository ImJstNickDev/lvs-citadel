"""Parallel deflate for the large entries of `.lvsimg` archives (the way pigz does it).

The data is cut into fixed 4 MB pieces; each is deflated on its own thread (zlib releases the
GIL), primed with the 32 KB before it and closed with a sync flush, so the pieces join into one
valid deflate stream, ended by an empty final block. The result depends only on the data and
the level, not on the number of threads. A base archive (4–5 GB at level 6) goes from about
50 MB/s on one core to about 50 MB/s per core.
"""
import os
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

LEVEL = 6
PIECE = 4 * 1024 * 1024
DICT = 32 * 1024


def workers() -> int:
    return max(1, min(os.cpu_count() or 1, 8))


def _piece(level: int, data: bytes, zdict: bytes) -> bytes:
    c = zlib.compressobj(level, zlib.DEFLATED, -15, zdict=zdict) if zdict else \
        zlib.compressobj(level, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush(zlib.Z_SYNC_FLUSH)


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
        return self._ready(True) + zlib.compressobj(self.level, zlib.DEFLATED, -15).flush()


@contextmanager
def deflating():
    """A thread pool for one archive; yields open_entry(zipfile, zipinfo) -> writable entry."""
    n = workers()
    with ThreadPoolExecutor(max_workers=n, thread_name_prefix="deflate") as pool:
        @contextmanager
        def open_entry(z, info):
            with z.open(info, "w", force_zip64=True) as dst:
                # zipfile's entry writer calls its compressor's compress()/flush(): swap in the
                # parallel one; with a zipfile that works otherwise, it simply stays serial
                if n > 1 and getattr(dst, "_compressor", None) is not None:
                    dst._compressor = ParallelDeflate(pool, n)
                yield dst
        yield open_entry
