"""Live channel to the tablets (M7). Each activated tablet keeps one WebSocket open
(/api/v1/live) with a heartbeat every few seconds; Citadel uses it to wake the tablet at once
("sync": check in now) and, while someone watches the license page, to get its status every
few seconds ("live"). Everything that changes the tablet still goes through the signed
check-in. Connections live in this process (Citadel runs a single process).

Browsers watching a license page subscribe to its events (Server-Sent Events) and are told
at once which part of the page changed ("device", "commands").
"""
import asyncio
import time
from dataclasses import dataclass, field

HEARTBEAT = 10          # seconds between the tablet's heartbeats
DEAD_AFTER = 35         # no message for this long: the connection is dropped
LIVE_FOR = 20           # a "live" request lasts this long unless renewed
LIVE_EVERY = 3          # seconds between status messages in live mode


@dataclass
class Channel:
    number: int
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.get_running_loop)
    connected_at: float = field(default_factory=time.time)
    last_message: float = field(default_factory=time.time)
    live_until: float = 0.0

    def send(self, msg: dict) -> None:
        """Thread-safe: callers may run outside the channel's event loop."""
        self.loop.call_soon_threadsafe(self.queue.put_nowait, msg)


_channels: dict[int, Channel] = {}


def attach(number: int) -> Channel:
    """A new connection replaces an older one of the same tablet."""
    old = _channels.get(number)
    if old is not None:
        old.send({"t": "close"})
    ch = Channel(number)
    _channels[number] = ch
    return ch


def detach(ch: Channel) -> None:
    if _channels.get(ch.number) is ch:
        del _channels[ch.number]
        for sid, (number, w) in list(_shells.items()):
            if number == ch.number:
                w.loop.call_soon_threadsafe(w.queue.put_nowait, {"t": "error", "msg": "tablet disconnected"})


def connected(number: int) -> bool:
    ch = _channels.get(number)
    return ch is not None and time.time() - ch.last_message <= DEAD_AFTER


def wake(number: int) -> bool:
    """Something changed for this tablet: it checks in now. False if it is not connected."""
    ch = _channels.get(number)
    if ch is None:
        return False
    ch.send({"t": "sync"})
    return True


def watch(number: int) -> bool:
    """Someone is looking at the license page: status every few seconds for a while."""
    ch = _channels.get(number)
    if ch is None:
        return False
    renew = ch.live_until < time.time() + LIVE_FOR / 2
    ch.live_until = time.time() + LIVE_FOR
    if renew:
        ch.send({"t": "live", "for": LIVE_FOR, "every": LIVE_EVERY})
    return True


def count() -> int:
    return sum(1 for n in list(_channels) if connected(n))


# --- browsers watching a license page ------------------------------------------------------

@dataclass(eq=False)          # kept in a set: hashed by identity
class Watcher:
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    loop: asyncio.AbstractEventLoop = field(default_factory=asyncio.get_running_loop)


_watchers: dict[int, set[Watcher]] = {}


def subscribe(number: int) -> Watcher:
    w = Watcher()
    _watchers.setdefault(number, set()).add(w)
    return w


def unsubscribe(number: int, w: Watcher) -> None:
    ws = _watchers.get(number)
    if ws is not None:
        ws.discard(w)
        if not ws:
            del _watchers[number]


def notify(number: int, part: str) -> None:
    """Tell the pages open on this license that a part changed (thread-safe)."""
    for w in list(_watchers.get(number, ())):
        w.loop.call_soon_threadsafe(w.queue.put_nowait, part)


# --- terminal sessions (browser <-> Citadel <-> tablet) ------------------------------------

_shells: dict[str, tuple[int, Watcher]] = {}


def to_tablet(number: int, msg: dict) -> bool:
    ch = _channels.get(number)
    if ch is None:
        return False
    ch.send(msg)
    return True


def shell_attach(number: int, sid: str) -> Watcher:
    w = Watcher()
    _shells[sid] = (number, w)
    return w


def shell_detach(sid: str) -> None:
    _shells.pop(sid, None)


def from_tablet(number: int, msg: dict) -> None:
    """A shell message from the tablet goes to the browser that opened that session."""
    entry = _shells.get(str(msg.get("sid", "")))
    if entry is not None and entry[0] == number:
        entry[1].loop.call_soon_threadsafe(entry[1].queue.put_nowait, msg)


def tunnels_open(number: int) -> int:
    """adb tunnel connections now routed for this license (session ids "t-…")."""
    return sum(1 for sid, (n, _) in _shells.items() if n == number and sid.startswith("t-"))


# --- remote screen (browser <-> Citadel <-> tablet) -----------------------------------------
# The video comes on a WebSocket of its own from the tablet (/api/v1/screen); the tablet opens
# it when asked on the live channel ("screen_open", with an authorization signed by the
# instance key). One session per tablet.

SCREEN_QUEUE = 90        # packets waiting for a slow browser before they are dropped

FRAME = 2                # packet kinds: 0 meta (JSON), 1 codec config, 2 frame (flags & 1: key frame)


@dataclass(eq=False)
class Screen:
    number: int
    sid: str
    username: str
    started: float = field(default_factory=time.time)
    frames: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(SCREEN_QUEUE))
    down: asyncio.Queue = field(default_factory=asyncio.Queue)          # to the tablet
    linked: asyncio.Event = field(default_factory=asyncio.Event)
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    wait_key: bool = False
    dropped: int = 0

    def packet(self, data: bytes) -> None:
        """A packet from the tablet. A browser that does not keep up loses the frames waiting
        and goes on from the next key frame (asked for at once)."""
        if len(data) < 10:
            return
        if data[0] == FRAME:
            key = data[1] & 1
            if self.frames.full():
                kept = []
                while not self.frames.empty():
                    p = self.frames.get_nowait()
                    if p[0] != FRAME:
                        kept.append(p)
                    else:
                        self.dropped += 1
                for p in kept:
                    self.frames.put_nowait(p)
                self.wait_key = True
                self.down.put_nowait({"t": "keyframe"})
            if self.wait_key and not key:
                self.dropped += 1
                return
            if key:
                self.wait_key = False
        if not self.frames.full():
            self.frames.put_nowait(data)


_screens: dict[str, Screen] = {}


def screen_open(number: int, sid: str, username: str) -> Screen | str:
    """A new session, or the name of who is already watching this tablet."""
    for s in _screens.values():
        if s.number == number:
            return s.username
    s = Screen(number, sid, username)
    _screens[sid] = s
    return s


def screen(sid: str) -> Screen | None:
    return _screens.get(sid)


def screen_close(sid: str) -> None:
    s = _screens.pop(sid, None)
    if s is not None:
        s.ended.set()


def screens_open() -> int:
    return len(_screens)
