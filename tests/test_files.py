"""File manager: the browser's requests go to the tablet on a connection it opens when asked
(signed authorization), shared by the requests that follow; uploads go down in pieces,
contents come up in pieces."""
import re
import threading

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from citadel.protocol import b64u
from tests.conftest import client_for
from tests.test_auth import login
from tests.test_licenses import _live_device, device_for, new_license, secret_of


def _next(ws, t):
    m = ws.receive_json()
    while m["t"] != t:
        m = ws.receive_json()
    return m


def _in_thread(fn):
    out = {}
    th = threading.Thread(target=lambda: out.setdefault("r", fn()))
    th.start()
    return th, out


def test_file_manager(cfg, owner_client, app):
    n = new_license(owner_client)
    with client_for(app) as c:                       # one event loop for the browser and the tablet
        login(c)
        dev = device_for(owner_client, n, c)
        assert dev.activate(secret_of(cfg, n)).status_code == 200
        assert f'href="/licenses/{n}/files"' in c.get(f"/licenses/{n}").text
        page = c.get(f"/licenses/{n}/files").text
        csrf = re.search(r'data-csrf="([^"]+)"', page).group(1)
        h = {"X-CSRF-Token": csrf}
        assert c.post(f"/licenses/{n}/files/op", json={"op": "ls", "path": "/"}).status_code == 403     # no token
        assert c.post(f"/licenses/{n}/files/op", json={"op": "rm", "path": "/"}, headers=h).status_code == 400
        r = c.post(f"/licenses/{n}/files/op", json={"op": "ls", "path": "/"}, headers=h)
        assert r.status_code == 409 and r.json()["error"] == "offline"

        tab = _live_device(c, dev)
        fs = None
        try:
            th, out = _in_thread(lambda: c.post(f"/licenses/{n}/files/op", json={"op": "ls", "path": "/", "x": 1}, headers=h))
            m = _next(tab, "files_open")
            sid = m["sid"]
            auth = dev.open(m["auth"], "files")
            assert auth["sid"] == sid and auth["license"] == dev.license
            fs = c.websocket_connect("/api/v1/files").__enter__()
            hello = fs.receive_json()
            sig = dev.key.sign(f"LVS1-files\n{dev.license}\n{sid}\n{hello['nonce']}".encode(), ec.ECDSA(hashes.SHA256()))
            fs.send_json({"t": "auth", "license": dev.license, "sid": sid, "sig": b64u(sig)})
            assert fs.receive_json() == {"t": "ok"}
            req = fs.receive_json()
            assert req["t"] == "op" and req["a"] == {"op": "ls", "path": "/"}        # unknown keys dropped
            fs.send_json({"t": "res", "id": req["id"], "ok": True,
                          "data": {"path": "/", "free": 5, "total": 9, "entries": [{"n": "Download", "d": True, "c": 0, "m": 1}]}})
            th.join(10)
            assert out["r"].json()["data"]["entries"][0]["n"] == "Download"

            # an upload, in pieces, on the same connection
            body = bytes(range(256)) * 600                                            # 153600 bytes: 3 pieces
            th, out = _in_thread(lambda: c.put(f"/licenses/{n}/files/put?path=/Download/a.bin&mode=keep", content=body, headers=h))
            put = fs.receive_json()
            assert put["t"] == "put" and put["path"] == "/Download/a.bin" and put["size"] == len(body) and put["mode"] == "keep"
            got = b""
            while True:
                m = fs.receive()
                if m.get("bytes") is not None:
                    b = m["bytes"]
                    assert b[0] == 1 and int.from_bytes(b[1:5], "big") == put["id"]
                    got += b[5:]
                else:
                    break
            assert got == body and '"put_end"' in m["text"]
            fs.send_json({"t": "res", "id": put["id"], "ok": True, "data": {"path": "/Download/a (2).bin", "entry": {"n": "a (2).bin"}}})
            th.join(10)
            assert out["r"].json()["data"]["path"] == "/Download/a (2).bin"

            # a download: checked first, then the contents
            th, out = _in_thread(lambda: c.get(f"/licenses/{n}/files/get?p=/Download/a.bin"))
            st = fs.receive_json()
            assert st["a"] == {"op": "stat", "paths": ["/Download/a.bin"]}
            fs.send_json({"t": "res", "id": st["id"], "ok": True, "data": {"entries": [{"n": "a.bin", "s": 10, "m": 1, "p": "/Download/a.bin"}]}})
            get = fs.receive_json()
            assert get["t"] == "get" and get["paths"] == ["/Download/a.bin"] and get["zip"] is False
            for part in (b"hello", b"world"):
                fs.send_bytes(bytes([2]) + get["id"].to_bytes(4, "big") + part)
            fs.send_json({"t": "end", "id": get["id"]})
            th.join(10)
            r = out["r"]
            assert r.content == b"helloworld" and r.headers["content-length"] == "10"
            assert r.headers["content-disposition"].startswith('attachment; filename="a.bin"')

            # shown in the page: never as HTML (it could run scripts on Citadel's address)
            th, out = _in_thread(lambda: c.get(f"/licenses/{n}/files/get?p=/x.html&view=1"))
            st = fs.receive_json()
            fs.send_json({"t": "res", "id": st["id"], "ok": True, "data": {"entries": [{"n": "x.html", "s": 3, "m": 1, "p": "/x.html"}]}})
            get = fs.receive_json()
            fs.send_bytes(bytes([2]) + get["id"].to_bytes(4, "big") + b"<b>")
            fs.send_json({"t": "end", "id": get["id"]})
            th.join(10)
            r = out["r"]
            assert r.headers["content-type"].startswith("text/plain") and "sandbox" in r.headers["content-security-policy"]

            # errors from the tablet reach the browser
            th, out = _in_thread(lambda: c.post(f"/licenses/{n}/files/op", json={"op": "mkdir", "path": "/", "name": "Download"}, headers=h))
            req = fs.receive_json()
            fs.send_json({"t": "res", "id": req["id"], "ok": False, "error": "exists"})
            th.join(10)
            assert out["r"].status_code == 409 and out["r"].json()["error"] == "exists"
        finally:
            if fs is not None:
                fs.__exit__(None, None, None)
            tab.__exit__(None, None, None)
        log = c.get("/audit").text
        assert "license.files_upload" in log and "license.files_download" in log
