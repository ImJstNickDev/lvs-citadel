"""The file manager on a tablet's shared storage (browser <-> Citadel <-> tablet).

One connection per tablet, shared by everyone browsing it: the tablet opens it
(/api/v1/files) when asked on its live channel with an authorization signed by the instance
key, and it closes after IDLE seconds without requests. Requests carry an id; their answers
({"t": "res"}), contents (binary [2, id (4 bytes), data]) and ends ({"t": "end"}) come back on
it. Uploads go down as binary [1, id, data]. Bounded queues on both sides: a slow browser
slows the tablet down instead of filling the memory.
"""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass, field
from typing import AsyncIterator

from citadel import db, live
from citadel.instance_keys import fingerprint, sign
from citadel.protocol import license_id

LABEL = "LVS1-files"
IDLE = 120               # s without requests before the connection closes
LINK_TIMEOUT = 20
OP_TIMEOUT = 30
WRITE_TIMEOUT = 120      # the last piece written and synced on the tablet
CHUNK = 64 * 1024
UP, DOWN = 1, 2          # binary kinds: to the tablet, from the tablet
OPS = {"ls", "stat", "mkdir", "rename", "move", "delete", "space"}


class FilesError(Exception):
    pass


@dataclass(eq=False)
class Session:
    number: int
    sid: str
    down: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(16))     # to the tablet: dict or bytes
    linked: asyncio.Event = field(default_factory=asyncio.Event)
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    pending: dict = field(default_factory=dict)                                # id -> asyncio.Queue
    next_id: int = 1
    last_used: float = field(default_factory=time.time)
    busy: int = 0                                                              # transfers running
    error: str = ""

    def request(self) -> tuple[int, asyncio.Queue]:
        rid = self.next_id
        self.next_id += 1
        q: asyncio.Queue = asyncio.Queue(32)
        self.pending[rid] = q
        self.last_used = time.time()
        return rid, q

    def done(self, rid: int) -> None:
        self.pending.pop(rid, None)
        self.last_used = time.time()

    async def send(self, m) -> None:
        if self.ended.is_set():
            raise FilesError(self.error or "the connection to the tablet closed")
        await self.down.put(m)

    async def from_tablet(self, m) -> None:
        """An answer or a piece of content; waits while its reader is behind."""
        if isinstance(m, (bytes, bytearray)):
            if len(m) < 5 or m[0] != DOWN:
                return
            q = self.pending.get(int.from_bytes(m[1:5], "big"))
            if q is not None:
                await q.put(bytes(m[5:]))
        elif isinstance(m, dict) and isinstance(m.get("id"), int):
            q = self.pending.get(m["id"])
            if q is not None:
                await q.put(m)

    def close(self, error: str = "") -> None:
        if self.ended.is_set():
            return
        self.error = self.error or error
        self.ended.set()
        for q in self.pending.values():
            try:
                q.put_nowait({"t": "res", "ok": False, "error": self.error or "the connection to the tablet closed"})
            except asyncio.QueueFull:
                pass


_sessions: dict[int, Session] = {}
_by_sid: dict[str, Session] = {}
_locks: dict[int, asyncio.Lock] = {}


def by_sid(sid: str) -> Session | None:
    return _by_sid.get(sid)


def sessions_open() -> int:
    return sum(1 for s in _sessions.values() if s.linked.is_set() and not s.ended.is_set())


async def _session(cfg, number: int) -> Session:
    s = _sessions.get(number)
    if s is not None and not s.ended.is_set():
        return s
    lock = _locks.setdefault(number, asyncio.Lock())
    async with lock:
        s = _sessions.get(number)
        if s is not None and not s.ended.is_set():
            return s
        if not live.connected(number):
            raise FilesError("offline")
        sid = "f-" + secrets.token_urlsafe(12)
        s = Session(number, sid)
        _sessions[number] = s
        _by_sid[sid] = s
        w = live.shell_attach(number, sid)          # errors from the tablet, on its live channel
        auth = sign(cfg.keys_dir, {"t": "files", "license": license_id(number), "instance": fingerprint(cfg.keys_dir),
                                   "sid": sid, "exp": db.now() + 60})
        live.to_tablet(number, {"t": "files_open", "sid": sid, "auth": auth})
        asyncio.create_task(_watch(s, w))
        linked = asyncio.create_task(s.linked.wait())
        ended = asyncio.create_task(s.ended.wait())
        await asyncio.wait({linked, ended}, timeout=LINK_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        linked.cancel()
        ended.cancel()
        if not s.linked.is_set():
            s.close("no answer from the tablet")
            raise FilesError(s.error)
        return s


async def _watch(s: Session, w) -> None:
    """Ends the session when the tablet reports an error, its channel drops, or nobody used it
    for IDLE seconds."""
    msg = asyncio.create_task(w.queue.get())
    try:
        while not s.ended.is_set():
            done, _ = await asyncio.wait({msg}, timeout=5)
            if done:
                m = msg.result()
                s.close(str(m.get("msg", "error"))[:200] if isinstance(m, dict) else "the tablet went offline")
                break
            if s.busy == 0 and not s.pending and time.time() - s.last_used > IDLE:
                s.close("idle")
            if not live.connected(s.number):
                s.close("the tablet went offline")
    finally:
        msg.cancel()
        live.shell_detach(s.sid)
        live.to_tablet(s.number, {"t": "files_close", "sid": s.sid})
        if _sessions.get(s.number) is s:
            del _sessions[s.number]
        _by_sid.pop(s.sid, None)


async def _answer(q: asyncio.Queue, timeout: float) -> dict:
    while True:
        m = await asyncio.wait_for(q.get(), timeout)
        if isinstance(m, dict) and m.get("t") == "res":
            return m


async def op(cfg, number: int, a: dict) -> dict:
    """A JSON operation (see OPS); its data, or FilesError."""
    if a.get("op") not in OPS:
        raise FilesError("unknown operation")
    s = await _session(cfg, number)
    rid, q = s.request()
    try:
        await s.send({"t": "op", "id": rid, "a": a})
        try:
            m = await _answer(q, OP_TIMEOUT)
        except asyncio.TimeoutError:
            raise FilesError("no answer from the tablet") from None
    finally:
        s.done(rid)
    if not m.get("ok"):
        raise FilesError(str(m.get("error", "error"))[:300])
    data = m.get("data")
    return data if isinstance(data, dict) else {}


async def thumb(cfg, number: int, path: str, size: int) -> bytes | None:
    s = await _session(cfg, number)
    rid, q = s.request()
    data = bytearray()
    try:
        await s.send({"t": "thumb", "id": rid, "path": path, "size": size})
        while True:
            try:
                m = await asyncio.wait_for(q.get(), OP_TIMEOUT)
            except asyncio.TimeoutError:
                return None
            if isinstance(m, bytes):
                data += m
                if len(data) > 2 * 1024 * 1024:
                    return None
            elif m.get("t") == "end":
                return bytes(data)
            else:
                return None
    finally:
        s.done(rid)


async def read(cfg, number: int, paths: list[str], zip_: bool) -> AsyncIterator[bytes]:
    """The contents of a file, or a zip of several and of folders, in pieces. A stop on the
    tablet raises FilesError (the download then fails in the browser instead of ending short)."""
    s = await _session(cfg, number)
    rid, q = s.request()
    s.busy += 1
    finished = False
    try:
        await s.send({"t": "get", "id": rid, "paths": paths, "zip": zip_})
        while True:
            try:
                m = await asyncio.wait_for(q.get(), OP_TIMEOUT)
            except asyncio.TimeoutError:
                raise FilesError("the tablet stopped sending") from None
            if isinstance(m, bytes):
                s.last_used = time.time()
                yield m
            elif m.get("t") == "end":
                finished = True
                return
            else:
                finished = True
                raise FilesError(str(m.get("error", "error"))[:300])
    finally:
        s.busy -= 1
        s.done(rid)
        if not finished and not s.ended.is_set():
            try:
                s.down.put_nowait({"t": "cancel", "id": rid})
            except asyncio.QueueFull:
                pass


async def write(cfg, number: int, path: str, size: int, mode: str, body: AsyncIterator[bytes]) -> dict:
    """Uploads [size] bytes from [body] to [path] ("replace", "keep" or "fail" if taken)."""
    s = await _session(cfg, number)
    rid, q = s.request()
    s.busy += 1
    prefix = bytes([UP]) + rid.to_bytes(4, "big")
    sent = 0
    try:
        await s.send({"t": "put", "id": rid, "path": path, "size": size, "mode": mode})
        async for chunk in body:
            for i in range(0, len(chunk), CHUNK):
                if not q.empty():                       # refused or failed on the tablet: its answer is waiting
                    break
                piece = chunk[i:i + CHUNK]
                sent += len(piece)
                if sent > size:
                    raise FilesError("more data than announced")
                await s.send(prefix + piece)
                s.last_used = time.time()
            if not q.empty():
                break
        else:
            await s.send({"t": "put_end", "id": rid})
        try:
            m = await _answer(q, WRITE_TIMEOUT)
        except asyncio.TimeoutError:
            raise FilesError("no answer from the tablet") from None
    except BaseException:
        if not s.ended.is_set():
            try:
                s.down.put_nowait({"t": "cancel", "id": rid})
            except asyncio.QueueFull:
                pass
        raise
    finally:
        s.busy -= 1
        s.done(rid)
    if not m.get("ok"):
        raise FilesError(str(m.get("error", "error"))[:300])
    data = m.get("data")
    return data if isinstance(data, dict) else {}
