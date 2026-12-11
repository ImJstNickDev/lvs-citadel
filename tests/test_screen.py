"""Remote screen: the browser asks, the tablet opens its own video socket with a signed
authorization, packets go up as they are, input goes down only with control on."""
import asyncio
import struct

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.websockets import WebSocketDisconnect

from citadel import live
from citadel.protocol import b64u
from tests.conftest import client_for
from tests.test_auth import login
from tests.test_licenses import _live_device, device_for, new_license, secret_of
from tests.test_roles import create_admin

ORIGIN = {"origin": "http://testserver"}


def pkt(kind: int, data: bytes, key: bool = False, pts: int = 0) -> bytes:
    return struct.pack(">BBQ", kind, 1 if key else 0, pts) + data


def _screen_socket(api, dev, sid, nonce_ok=True):
    ws = api.websocket_connect("/api/v1/screen").__enter__()
    hello = ws.receive_json()
    msg = f"LVS1-screen\n{dev.license}\n{sid}\n{hello['nonce'] if nonce_ok else b64u(b'x' * 24)}".encode()
    sig = dev.key.sign(msg, ec.ECDSA(hashes.SHA256()))
    ws.send_json({"t": "auth", "license": dev.license, "sid": sid, "sig": b64u(sig)})
    return ws


def _next(ws, t):
    m = ws.receive_json()
    while m["t"] != t:
        m = ws.receive_json()
    return m


def test_remote_screen(cfg, owner_client, app):
    n = new_license(owner_client)
    api = client_for(app)
    dev = device_for(owner_client, n, api)
    assert dev.activate(secret_of(cfg, n)).status_code == 200
    assert f'href="/licenses/{n}/screen"' in owner_client.get(f"/licenses/{n}").text
    assert 'data-ws="/licenses/' in owner_client.get(f"/licenses/{n}/screen").text
    # from another site: refused; tablet offline: said so
    with pytest.raises(WebSocketDisconnect):
        with owner_client.websocket_connect(f"/licenses/{n}/screen/ws", headers={"origin": "https://evil.example"}) as b:
            b.receive_json()
    with owner_client.websocket_connect(f"/licenses/{n}/screen/ws", headers=ORIGIN) as b:
        assert b.receive_json() == {"t": "error", "msg": "offline"}

    tab = _live_device(api, dev)
    try:
        with owner_client.websocket_connect(f"/licenses/{n}/screen/ws?q=low", headers=ORIGIN) as b:
            m = _next(tab, "screen_open")
            sid = m["sid"]
            assert m["bitrate"] == 1_000_000
            auth = dev.open(m["auth"], "screen")             # signed by the instance key
            assert auth["sid"] == sid and auth["license"] == dev.license
            # a second viewer is told who is watching
            with owner_client.websocket_connect(f"/licenses/{n}/screen/ws", headers=ORIGIN) as b2:
                assert b2.receive_json() == {"t": "error", "msg": "busy", "by": "owner"}
            # the video socket: a bad signature is refused, the right one linked
            bad = _screen_socket(api, dev, sid, nonce_ok=False)
            with pytest.raises(WebSocketDisconnect):
                bad.receive_json()
            vid = _screen_socket(api, dev, sid)
            try:
                assert vid.receive_json() == {"t": "ok"}
                assert b.receive_json() == {"t": "linked"}
                meta = pkt(0, b'{"codec":"h264","w":1280,"h":800}')
                key = pkt(2, b"\x00\x00\x00\x01\x65frame", key=True, pts=1000)
                for p in (meta, pkt(1, b"\x00\x00\x00\x01\x67\x42\xe0\x1f"), key):
                    vid.send_bytes(p)
                    assert b.receive_bytes() == p              # passed through as they are
                # input only with control on
                b.send_json({"t": "touch", "a": "down", "x": 0.5, "y": 0.5})
                b.send_json({"t": "control", "on": True})
                assert b.receive_json() == {"t": "control", "on": True}
                b.send_json({"t": "key", "key": "rm -rf"})                       # unknown: dropped
                b.send_json({"t": "touch", "a": "down", "x": 2, "y": 0.5})       # out of range: dropped
                b.send_json({"t": "touch", "a": "down", "x": 0.25, "y": 0.75})
                assert vid.receive_json() == {"t": "touch", "a": "down", "x": 0.25, "y": 0.75}
                b.send_json({"t": "key", "key": "home"})
                assert vid.receive_json() == {"t": "key", "code": 3, "meta": 0}
                b.send_json({"t": "quality", "q": "high"})
                assert vid.receive_json() == {"t": "bitrate", "bps": 6_000_000}
            finally:
                vid.__exit__(None, None, None)
        assert _next(tab, "screen_close")["sid"] == sid
    finally:
        tab.__exit__(None, None, None)
    log = owner_client.get("/audit").text
    assert "license.screen_opened" in log and "license.screen_control" in log
    # an Admin may watch too
    admin = client_for(app)
    login(admin, "alice", create_admin(owner_client))
    assert admin.get(f"/licenses/{n}/screen").status_code == 200


def test_slow_viewer_skips_to_a_key_frame():
    async def run():
        s = live.Screen(1, "s-x", "owner")
        s.packet(pkt(0, b"{}"))
        s.packet(pkt(2, b"k", key=True))
        for _ in range(live.SCREEN_QUEUE):
            s.packet(pkt(2, b"d"))
        # full: the frames waiting are dropped, meta kept, a key frame asked for
        assert s.wait_key and s.down.get_nowait() == {"t": "keyframe"}
        s.packet(pkt(2, b"d"))                               # still no key frame: dropped
        s.packet(pkt(2, b"K", key=True))
        got = [s.frames.get_nowait() for _ in range(s.frames.qsize())]
        assert [p[0] for p in got] == [0, 2] and got[-1][10:] == b"K"
    asyncio.run(run())
