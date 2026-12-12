"""Licenses and devices (Owner and Admins). One license = one device."""
import asyncio
import json
import mimetypes
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlsplit

import segno
from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

import zoneinfo

from citadel.i18n import known_error, translator
from citadel import commands, db, diagnostics, fleet, licenses, live, logs, remote_files, stackshot, tunnels
from citadel.imaging import catalog
from citadel.instance_keys import fingerprint, sign
from citadel.protocol import LICENSE_MAX, format_secret, license_id, qr_text
from citadel.web import deps, routes_images

router = APIRouter()


def _row(request: Request, number: int):
    row = licenses.get(deps.conn(request), number)
    if row is None:
        raise HTTPException(status_code=404)
    return row


def _qr_svg(row, scalable: bool = False) -> str | None:
    if not row["activation_secret"]:
        return None
    return segno.make(qr_text(row["number"], row["activation_secret"]), error="m").svg_inline(
        scale=6, border=3, dark="#000", light="#fff", omitsize=scalable)


def _list_rows(request: Request, where: str = ""):
    c = deps.conn(request)
    every = licenses.interval(c)
    rows = c.execute(f"SELECT * FROM licenses {where} ORDER BY number").fetchall()
    return [{"row": r, "id": license_id(r["number"]), "online": licenses.is_online(r, every),
             "status": licenses.status(r)} for r in rows]


@router.get("/licenses")
async def license_list(request: Request):
    deps.user(request)
    return _licenses_page(request)


def _licenses_page(request: Request, status: int = 200, **ctx):
    c = deps.conn(request)
    ctx.setdefault("form_values", {"number": licenses.next_number(c) or "", "label": "", "notes": "", "count": "1"})
    q = request.query_params
    if q.get("notice") == "license.created_many" and q.get("from", "").isdigit() and q.get("to", "").isdigit():
        ctx.setdefault("notice", "license.created_many")
        ctx.setdefault("notice_args", {"n": q.get("n", ""), "first": license_id(int(q["from"])),
                                       "last": license_id(int(q["to"]))})
        ctx.setdefault("sheet", q.get("sheet", ""))
    items = _list_rows(request)
    by_license = fleet.tags_by_license(c)
    for i in items:
        i["tags"] = by_license.get(i["row"]["number"], [])
    pending = c.execute("SELECT COUNT(*) FROM licenses WHERE activation_secret IS NOT NULL AND state = 'active'").fetchone()[0]
    return deps.render(request, "licenses/list.html", status=status, items=items,
                       max_number=LICENSE_MAX, batch_max=BATCH_MAX, pending_codes=pending, **ctx)


BATCH_MAX = 100          # licenses created at once
SHEET_MAX = 200          # QR codes on one printed sheet


@router.post("/licenses")
async def license_create(request: Request):
    """One license, or several (`count`): the first free numbers from the one given, `{n}` in
    the name becoming 1, 2, 3…; several open their printable QR sheet."""
    me = deps.user(request)
    data = await deps.form(request)
    c = deps.conn(request)
    label = (data.get("label") or "").strip()
    notes = (data.get("notes") or "").strip()
    raw = (data.get("number") or "").strip()
    raw_count = (data.get("count") or "1").strip()
    values = {"number": raw, "label": label, "notes": notes, "count": raw_count}
    count = int(raw_count) if raw_count.isdigit() else 0
    if not 1 <= count <= BATCH_MAX:
        return _licenses_page(request, 400, error="license.count_invalid", form_values=values)
    number = int(raw) if raw.isdigit() else licenses.next_number(c) if not raw else None
    if number is None or not 1 <= number <= LICENSE_MAX:
        return _licenses_page(request, 400, error="license.number_invalid", form_values=values)
    if len(label.replace("{n}", str(count))) > licenses.LABEL_MAX or len(notes) > licenses.NOTES_MAX:
        return _licenses_page(request, 400, error="license.too_long", form_values=values)
    if count == 1:
        if licenses.get(c, number):
            return _licenses_page(request, 400, error="license.number_taken", form_values=values)
        numbers = [number]
    else:
        taken = {r[0] for r in c.execute("SELECT number FROM licenses WHERE number >= ?", (number,))}
        numbers = [n for n in range(number, LICENSE_MAX + 1) if n not in taken][:count]
        if len(numbers) < count:
            return _licenses_page(request, 400, error="license.not_enough_numbers", form_values=values)
    ip = deps.client_ip(request)
    c.execute("BEGIN")
    try:
        for i, n in enumerate(numbers, 1):
            name = label.replace("{n}", str(i))
            licenses.create(c, n, name, notes, me["username"])
            db.audit(c, "license.created", user=me, target=license_id(n), detail=name or None, ip=ip)
        c.execute("COMMIT")
    except BaseException:
        c.execute("ROLLBACK")
        raise
    if count == 1:
        return RedirectResponse(f"/licenses/{number}", status_code=303)
    return RedirectResponse(f"/licenses?notice=license.created_many&from={numbers[0]}&to={numbers[-1]}"
                            f"&n={count}&sheet={numbers[0]}-{numbers[-1]}", status_code=303)


def _sheet_numbers(spec: str) -> list[int]:
    """"3-7,12" → [3, 4, 5, 6, 7, 12] (capped)."""
    out: list[int] = []
    for part in spec.split(","):
        a, _, b = part.strip().partition("-")
        if not a.isdigit() or (b and not b.isdigit()):
            continue
        lo, hi = int(a), int(b or a)
        out.extend(range(max(lo, 1), min(hi, LICENSE_MAX) + 1))
        if len(out) >= SHEET_MAX:
            break
    return sorted(set(out))[:SHEET_MAX]


@router.get("/licenses/sheet")
async def license_sheet(request: Request, n: str = "", pending: int = 0):
    """Several activation QR codes on printable pages: the licenses in `n` ("3-7,12"), or with
    `pending=1` every active license whose code has not been used yet."""
    me = deps.user(request)
    c = deps.conn(request)
    if pending:
        rows = c.execute("SELECT * FROM licenses WHERE activation_secret IS NOT NULL AND state = 'active' "
                         "ORDER BY number LIMIT ?", (SHEET_MAX,)).fetchall()
    else:
        nums = _sheet_numbers(n)
        rows = [r for r in (licenses.get(c, x) for x in nums) if r is not None and r["activation_secret"]]
    cards = [{"lic": r, "id": license_id(r["number"]), "qr": _qr_svg(r, scalable=True),
              "code": format_secret(r["activation_secret"])} for r in rows]
    db.audit(c, "license.sheet", user=me, detail=", ".join(x["id"] for x in cards)[:400] or None,
             ip=deps.client_ip(request))
    return deps.render(request, "licenses/sheet.html", cards=cards)


@router.get("/licenses/{number}/events")
async def license_events(request: Request, number: int):
    """Server-Sent Events for live.js: the name of each part of the page that changed. While
    the page is open the tablet stays in live mode."""
    deps.user(request)
    _row(request, number)
    w = live.subscribe(number)

    async def stream():
        try:
            yield "retry: 3000\n\n"
            watched = 0.0
            while not await request.is_disconnected():
                if time.time() - watched > live.LIVE_FOR / 2:
                    live.watch(number)
                    watched = time.time()
                try:
                    part = await asyncio.wait_for(w.queue.get(), 5)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield f"event: changed\ndata: {part}\n\n"
        finally:
            live.unsubscribe(number, w)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _ws_origin_ok(ws: WebSocket) -> bool:
    origin = ws.headers.get("origin")
    if not origin:
        return False
    u = urlsplit(origin)
    return u.netloc == ws.url.netloc and {"ws": "http", "wss": "https"}.get(ws.url.scheme) == u.scheme


MAX_SHELL_INPUT = 4096


@router.websocket("/licenses/{number}/terminal")
async def license_terminal(ws: WebSocket, number: int):
    """Interactive shell on the tablet (Owner only), through the tablet's live channel. The
    tablet opens it only with an authorization signed by the instance key, valid for 60 s
    and for this session. Every line typed is in the audit log."""
    cfg = ws.app.state.cfg
    ws.state.db = db.connect(cfg.db_path)
    try:
        u = deps.session(ws) if _ws_origin_ok(ws) else None
        row = licenses.get(ws.state.db, number)
        allowed = u is not None and not u["mfa_pending"] and u["role"] == "owner" and row is not None \
            and row["activated_at"] is not None
        username = u["username"] if u is not None else ""
        token = u["token_hash"] if u is not None else ""
        ip = ws.client.host if ws.client else None
    finally:
        ws.state.db.close()
    if not allowed:
        await ws.close(code=4403)
        return
    await ws.accept()
    if not live.connected(number):
        await ws.send_json({"t": "error", "msg": "offline"})
        await ws.close()
        return
    sid = secrets.token_urlsafe(12)
    w = live.shell_attach(number, sid)
    auth = sign(cfg.keys_dir, {"t": "shell", "license": license_id(number), "instance": fingerprint(cfg.keys_dir),
                               "sid": sid, "exp": db.now() + 60})
    live.to_tablet(number, {"t": "shell_open", "sid": sid, "auth": auth})

    def audit(action: str, detail: str = "") -> None:
        c = db.connect(cfg.db_path)
        try:
            user = c.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            db.audit(c, action, user=user, target=license_id(number), detail=detail, ip=ip)
        finally:
            c.close()

    audit("license.terminal_opened")
    pending = ""

    async def from_browser():
        nonlocal pending
        while True:
            m = await ws.receive_json()
            if not isinstance(m, dict):
                continue
            if m.get("t") == "in" and isinstance(m.get("data"), str) and len(m["data"]) <= MAX_SHELL_INPUT:
                pending += m["data"]
                *lines, pending = pending.split("\n")
                for line in lines:
                    if line.strip():
                        audit("license.terminal_input", line[:300])
                live.to_tablet(number, {"t": "shell_in", "sid": sid, "data": m["data"]})
            elif m.get("t") == "interrupt":
                live.to_tablet(number, {"t": "shell_restart", "sid": sid})

    async def to_browser():
        while True:
            m = await w.queue.get()
            await ws.send_json({k: v for k, v in m.items() if k in ("t", "data", "code", "msg")})

    async def signed_out():
        await deps.session_gone(cfg.db_path, token)
        await ws.send_json({"t": "error", "msg": "session ended"})

    tasks = [asyncio.create_task(from_browser()), asyncio.create_task(to_browser()), asyncio.create_task(signed_out())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        live.to_tablet(number, {"t": "shell_close", "sid": sid})
        live.shell_detach(sid)
        audit("license.terminal_closed")
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass


# quality -> (bit rate, longest side): the tablet's own resolution is 1280 x 800
SCREEN_QUALITY = {"low": (1_000_000, 1280), "mid": (3_000_000, 1280), "high": (6_000_000, 1280)}
SCREEN_KEYS = {"back": 4, "home": 3, "recents": 187, "power": 26, "wake": 224, "vol_up": 24, "vol_down": 25,
               "enter": 66, "del": 67, "fwd_del": 112, "tab": 61, "escape": 111, "up": 19, "down": 20, "left": 21,
               "right": 22, "page_up": 92, "page_down": 93, "move_home": 122, "move_end": 123}


@router.get("/licenses/{number}/screen")
async def license_screen(request: Request, number: int):
    """The remote screen viewer (see screen_socket)."""
    deps.user(request)
    row = _row(request, number)
    if not row["activated_at"]:
        raise HTTPException(status_code=404)
    return deps.render(request, "licenses/screen.html", lic=row, id=license_id(number),
                       online=live.connected(number), keys=SCREEN_KEYS)


def _screen_input(m: dict) -> dict | None:
    """A touch, scroll, key or text from the viewer, checked; None if malformed."""
    def unit(v):
        return isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1
    t = m.get("t")
    if t == "touch" and m.get("a") in ("down", "move", "up") and unit(m.get("x")) and unit(m.get("y")):
        return {"t": t, "a": m["a"], "x": round(m["x"], 5), "y": round(m["y"], 5)}
    if t == "scroll" and unit(m.get("x")) and unit(m.get("y")) and isinstance(m.get("dy"), (int, float)):
        return {"t": t, "x": round(m["x"], 5), "y": round(m["y"], 5), "dy": max(-10, min(10, m["dy"]))}
    if t == "key" and m.get("key") in SCREEN_KEYS:
        meta = m.get("meta") if isinstance(m.get("meta"), int) and 0 <= m["meta"] < 1 << 20 else 0
        return {"t": t, "code": SCREEN_KEYS[m["key"]], "meta": meta}
    if t == "text" and isinstance(m.get("s"), str) and 0 < len(m["s"]) <= 500:
        return {"t": t, "s": m["s"]}
    return None


@router.websocket("/licenses/{number}/screen/ws")
async def screen_socket(ws: WebSocket, number: int):
    """Remote screen of the tablet (Owner and Admin). Video only at first: touches and keys
    go through only after the viewer turns control on (in the audit log, like the session).
    The tablet starts only with an authorization signed by the instance key, valid for 60 s
    and for this session; it shows nothing on screen."""
    cfg = ws.app.state.cfg
    ws.state.db = db.connect(cfg.db_path)
    try:
        u = deps.session(ws) if _ws_origin_ok(ws) else None
        row = licenses.get(ws.state.db, number)
        allowed = u is not None and not u["mfa_pending"] and row is not None and row["activated_at"] is not None
        username = u["username"] if u is not None else ""
        token = u["token_hash"] if u is not None else ""
        ip = ws.client.host if ws.client else None
    finally:
        ws.state.db.close()
    if not allowed:
        await ws.close(code=4403)
        return
    await ws.accept()
    if not live.connected(number):
        await ws.send_json({"t": "error", "msg": "offline"})
        await ws.close()
        return
    sid = "s-" + secrets.token_urlsafe(12)
    s = live.screen_open(number, sid, username)
    if isinstance(s, str):
        await ws.send_json({"t": "error", "msg": "busy", "by": s})
        await ws.close()
        return
    quality = ws.query_params.get("q") if ws.query_params.get("q") in SCREEN_QUALITY else "mid"
    bitrate, longest = SCREEN_QUALITY[quality]
    w = live.shell_attach(number, sid)            # errors from the tablet, on its live channel
    auth = sign(cfg.keys_dir, {"t": "screen", "license": license_id(number), "instance": fingerprint(cfg.keys_dir),
                               "sid": sid, "exp": db.now() + 60})
    live.to_tablet(number, {"t": "screen_open", "sid": sid, "auth": auth, "bitrate": bitrate, "max": longest})

    def audit(action: str, detail: str = "") -> None:
        c = db.connect(cfg.db_path)
        try:
            user = c.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            db.audit(c, action, user=user, target=license_id(number), detail=detail, ip=ip)
        finally:
            c.close()

    audit("license.screen_opened")
    control = False

    async def from_browser():
        nonlocal control
        while True:
            m = await ws.receive_json()
            if not isinstance(m, dict):
                continue
            t = m.get("t")
            if t == "control" and isinstance(m.get("on"), bool):
                if m["on"] != control:
                    control = m["on"]
                    audit("license.screen_control", "on" if control else "off")
                await ws.send_json({"t": "control", "on": control})
            elif t == "keyframe":
                s.down.put_nowait({"t": "keyframe"})
            elif t == "quality" and m.get("q") in SCREEN_QUALITY:
                s.down.put_nowait({"t": "bitrate", "bps": SCREEN_QUALITY[m["q"]][0]})
            elif control and (inp := _screen_input(m)) is not None:
                s.down.put_nowait(inp)

    async def to_browser():
        try:
            await asyncio.wait_for(s.linked.wait(), 20)
        except asyncio.TimeoutError:
            await ws.send_json({"t": "error", "msg": "no answer from the tablet"})
            return
        await ws.send_json({"t": "linked"})
        while not s.ended.is_set():
            try:
                p = await asyncio.wait_for(s.frames.get(), 5)
            except asyncio.TimeoutError:
                continue
            await ws.send_bytes(p)
        await ws.send_json({"t": "error", "msg": "the tablet closed the session"})

    async def from_tablet():
        m = await w.queue.get()                   # screen_error, or the tablet's live channel dropped
        await ws.send_json({"t": "error", "msg": str(m.get("msg", "error"))[:200]})

    async def signed_out():
        await deps.session_gone(cfg.db_path, token)
        await ws.send_json({"t": "error", "msg": "session ended"})

    tasks = [asyncio.create_task(from_browser()), asyncio.create_task(to_browser()), asyncio.create_task(from_tablet()),
             asyncio.create_task(signed_out())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        live.to_tablet(number, {"t": "screen_close", "sid": sid})
        live.screen_close(sid)
        live.shell_detach(sid)
        audit("license.screen_closed", f"{int(time.time() - s.started)} s")
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass


# --- file manager (Owner and Admin) -----------------------------------------------------------

FILES_MAX_UPLOAD = 8 * 1024 ** 3
FILES_PLACES = ("Download", "Documents", "DCIM", "Pictures", "Movies", "Music")
# shown in the page (never as HTML or SVG: they could run scripts on Citadel's address)
_INLINE = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "video/", "audio/")
_TEXT_EXT = {"txt", "log", "md", "json", "xml", "csv", "ini", "conf", "cfg", "properties", "yaml", "yml", "sh",
             "rc", "prop", "html", "htm", "css", "js", "kt", "java", "py", "svg"}


@router.get("/licenses/{number}/files")
async def license_files(request: Request, number: int):
    """The file manager of the tablet's shared storage (see remote_files)."""
    deps.user(request)
    row = _row(request, number)
    if not row["activated_at"]:
        raise HTTPException(status_code=404)
    return deps.render(request, "licenses/files.html", lic=row, id=license_id(number),
                       online=live.connected(number), places=FILES_PLACES, max_upload=FILES_MAX_UPLOAD)


def _files_audit(request: Request, number: int, action: str, detail: str) -> None:
    db.audit(deps.conn(request), action, user=deps.user(request), target=license_id(number),
             detail=detail[:500], ip=deps.client_ip(request))


def _files_error(e: Exception) -> JSONResponse:
    return JSONResponse({"ok": False, "error": str(e)}, status_code=409 if isinstance(e, remote_files.FilesError) else 500)


@router.post("/licenses/{number}/files/op")
async def license_files_op(request: Request, number: int):
    """list, stat, mkdir, rename, move, delete, space; changes go in the audit log."""
    deps.user(request)
    deps.check_csrf_header(request)
    _row(request, number)
    try:
        a = await request.json()
    except ValueError:
        raise HTTPException(status_code=400) from None
    if not isinstance(a, dict) or a.get("op") not in remote_files.OPS:
        raise HTTPException(status_code=400)
    a = {k: a[k] for k in ("op", "path", "name", "paths", "to", "unique") if k in a}
    try:
        data = await remote_files.op(request.app.state.cfg, number, a)
    except remote_files.FilesError as e:
        return _files_error(e)
    op = a["op"]
    if op == "mkdir":
        _files_audit(request, number, "license.files_mkdir", f"{a.get('path', '/')}/{(data.get('entry') or {}).get('n', '')}")
    elif op == "rename":
        _files_audit(request, number, "license.files_rename", f"{a.get('path')} → {a.get('name')}")
    elif op == "move":
        _files_audit(request, number, "license.files_move", f"{', '.join(map(str, a.get('paths') or []))} → {a.get('to')}")
    elif op == "delete":
        _files_audit(request, number, "license.files_delete", ", ".join(map(str, a.get("paths") or [])))
    return {"ok": True, "data": data}


@router.get("/licenses/{number}/files/thumb")
async def license_files_thumb(request: Request, number: int, path: str, size: int = 256):
    deps.user(request)
    _row(request, number)
    try:
        data = await remote_files.thumb(request.app.state.cfg, number, path, max(64, min(512, size)))
    except remote_files.FilesError:
        data = None
    if not data:
        return Response(status_code=204)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


def _disposition(kind: str, name: str) -> str:
    plain = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in name)
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{quote(name)}"


@router.get("/licenses/{number}/files/get")
async def license_files_get(request: Request, number: int):
    """Contents: ?p=path (repeated), zip=1 for a zip (always for folders and several files),
    view=1 to show a picture, video, sound or text in the page (other kinds are refused)."""
    deps.user(request)
    _row(request, number)
    cfg = request.app.state.cfg
    paths = [p for p in request.query_params.getlist("p") if p][:1000]
    if not paths:
        raise HTTPException(status_code=400)
    view = request.query_params.get("view") == "1"
    try:
        st = await remote_files.op(cfg, number, {"op": "stat", "paths": paths})
    except remote_files.FilesError as e:
        return _files_error(e)
    entries = st.get("entries") or []
    single = len(entries) == 1 and not entries[0].get("d") and request.query_params.get("zip") != "1"
    headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if single:
        name = str(entries[0].get("n", "file"))
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        media = mimetypes.guess_type(name)[0] or "application/octet-stream"
        if view:
            if ext in _TEXT_EXT:
                media = "text/plain; charset=utf-8"
            elif not media.startswith(_INLINE):
                raise HTTPException(status_code=415)
            headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; media-src 'self'"
        headers["Content-Length"] = str(int(entries[0].get("s", 0)))
        headers["Content-Disposition"] = _disposition("inline" if view else "attachment", name)
    else:
        if view:
            raise HTTPException(status_code=415)
        name = (str(entries[0].get("n")) if len(entries) == 1 else f"{license_id(number)}-files") + ".zip"
        media = "application/zip"
        headers["Content-Disposition"] = _disposition("attachment", name)
    if not view:
        _files_audit(request, number, "license.files_download", ", ".join(str(e.get("p")) for e in entries))
    gen = remote_files.read(cfg, number, [str(e.get("p")) for e in entries], not single)
    try:
        first = await gen.__anext__()                 # errors before the download starts are shown as such
    except StopAsyncIteration:
        first = b""
    except remote_files.FilesError as e:
        return _files_error(e)

    async def body():
        try:
            if first:
                yield first
            async for chunk in gen:
                yield chunk
        finally:
            await gen.aclose()

    return StreamingResponse(body(), media_type=media, headers=headers)


@router.put("/licenses/{number}/files/put")
async def license_files_put(request: Request, number: int, path: str, mode: str = "fail"):
    """An upload: the body is the file (Content-Length needed), [path] where it goes (folders
    made as needed); mode replace, keep (another name) or fail if taken."""
    deps.user(request)
    deps.check_csrf_header(request)
    _row(request, number)
    try:
        size = int(request.headers.get("content-length", ""))
    except ValueError:
        raise HTTPException(status_code=411) from None
    if size < 0 or size > FILES_MAX_UPLOAD:
        raise HTTPException(status_code=413)
    if mode not in ("replace", "keep", "fail") or not path.startswith("/") or len(path) > 4096:
        raise HTTPException(status_code=400)
    try:
        data = await remote_files.write(request.app.state.cfg, number, path, size, mode, request.stream())
    except remote_files.FilesError as e:
        return _files_error(e)
    _files_audit(request, number, "license.files_upload", f"{data.get('path', path)} ({deps._size(size)})")
    return {"ok": True, "data": data}


@router.get("/licenses/{number}/live/{part}")
async def license_live(request: Request, number: int, part: str):
    """Parts of the license page reloaded by live.js; keeps the tablet in live mode."""
    deps.user(request)
    row = _row(request, number)
    c = deps.conn(request)
    live.watch(number)
    if part in ("device", "info") and row["activated_at"]:
        return deps.render(request, f"licenses/_{part}.html", lic=row, st=licenses.status(row),
                           info=licenses.device_info(row), online=licenses.is_online(row, licenses.interval(c)))
    if part == "commands":
        return deps.render(request, "licenses/_commands.html", entries=_log(c, number, "commands"))
    if part == "log":
        return deps.render(request, "_timeline.html", entries=_log(c, number), hide_license=True)
    if part == "stackshots":
        return deps.render(request, "licenses/_stackshots.html", lic=row, stackshots=_stackshots(request, c, number))
    raise HTTPException(status_code=404)


def _log(c, number: int, category: str = "", limit: int = 40) -> list[dict]:
    entries = logs.entries(c, logs.Filters(category=category, license=number), limit=limit)[0]
    if category == "commands":          # the command history: commands only, the terminal is in the log
        return [e for e in entries if e["src"] == "command"]
    return logs.grouped(entries)


@router.get("/licenses/{number}")
async def license_detail(request: Request, number: int):
    deps.user(request)
    return _detail_page(request, number)


@router.post("/licenses/{number}/tunnel")
async def license_tunnel(request: Request, number: int):
    """Creates an adb tunnel for `lvs-installer adb-tunnel` (Owner, tablet in maintenance with
    wireless debugging). The token is shown once, on the page itself."""
    me = deps.owner(request)
    data = await deps.form(request)
    row = _row(request, number)
    st = licenses.status(row)
    if not st.get("maintenance_until") or not st.get("adb_wifi"):
        return RedirectResponse(f"/licenses/{number}?error=license.tunnel_needs_maintenance#tunnel", status_code=303)
    try:
        minutes = int(data.get("minutes", "10"))
    except ValueError:
        minutes = -1
    if minutes not in tunnels.DURATIONS:
        return RedirectResponse(f"/licenses/{number}?error=tunnel.invalid#tunnel", status_code=303)
    c = deps.conn(request)
    tunnel_id, token = tunnels.create(c, number, me["username"], minutes)
    db.audit(c, "license.tunnel_created", user=me, target=license_id(number),
             detail=f"tunnel {tunnel_id}, {minutes or '∞'} min", ip=deps.client_ip(request))
    return _detail_page(request, number, tunnel={"token": token, "minutes": minutes,
                                                 "url": db.get_setting(c, "public_url")})


@router.post("/licenses/{number}/tunnel/{tunnel_id}/close")
async def license_tunnel_close(request: Request, number: int, tunnel_id: int):
    me = deps.owner(request)
    await deps.form(request)
    _row(request, number)
    c = deps.conn(request)
    if tunnels.close(c, number, tunnel_id):
        db.audit(c, "license.tunnel_revoked", user=me, target=license_id(number), detail=f"tunnel {tunnel_id}",
                 ip=deps.client_ip(request))
    return RedirectResponse(f"/licenses/{number}?notice=tunnel.closed#tunnel", status_code=303)


def _stackshot_running(c, number: int) -> bool:
    return c.execute("SELECT 1 FROM commands WHERE license = ? AND type = 'stackshot' AND state = 'pending'",
                     (number,)).fetchone() is not None


def _stackshots(request: Request, c, number: int, limit: int = 6) -> list[dict]:
    """The latest stackshots of a license, with their state and the count of findings."""
    data_dir = request.app.state.cfg.data_dir
    out = []
    for r in c.execute("SELECT id, args, state, result, created_at, created_by, done_at FROM commands "
                       "WHERE license = ? AND type = 'stackshot' ORDER BY id DESC LIMIT ?", (number, limit)).fetchall():
        args = json.loads(r["args"] or "{}")
        s = stackshot.summary(data_dir, number, r["id"]) if r["state"] == "done" else None
        out.append({"id": r["id"], "level": args.get("level"), "full": bool(args.get("full")), "state": r["state"],
                    "error": r["result"], "created": r["created_at"], "by": r["created_by"], "done": r["done_at"],
                    "seconds": stackshot.LEVELS.get(args.get("level"), 0),
                    "phase": stackshot.phase(number, r["id"]) if r["state"] == "pending" else None,
                    "counts": s["counts"] if s else None, "has_bundle": bool(stackshot.bundle_path(data_dir, number, r["id"]))})
    return out


@router.get("/licenses/{number}/stackshots/{cmd_id:int}")
async def stackshot_report(request: Request, number: int, cmd_id: int):
    deps.user(request)
    row = _row(request, number)
    c = deps.conn(request)
    r = c.execute("SELECT * FROM commands WHERE id = ? AND license = ? AND type = 'stackshot'", (cmd_id, number)).fetchone()
    if r is None:
        raise HTTPException(status_code=404)
    s = stackshot.summary(request.app.state.cfg.data_dir, number, cmd_id)
    return deps.render(request, "licenses/stackshot.html", lic=row, id=license_id(number), cmd=r, s=s,
                       args=json.loads(r["args"] or "{}"), charts=stackshot_charts(s) if s else [])


@router.get("/licenses/{number}/stackshots/{cmd_id:int}.zip")
async def stackshot_download(request: Request, number: int, cmd_id: int):
    me = deps.user(request)
    _row(request, number)
    path = stackshot.bundle_path(request.app.state.cfg.data_dir, number, cmd_id)
    if path is None:
        raise HTTPException(status_code=404)
    db.audit(deps.conn(request), "license.stackshot_downloaded", user=me, target=license_id(number), detail=f"#{cmd_id}",
             ip=deps.client_ip(request))
    return FileResponse(path, media_type="application/zip",
                        filename=f"lvs-{license_id(number)}-stackshot-{cmd_id}.zip")


@router.get("/licenses/{number}/stackshots/{cmd_id:int}/screens/{name}")
async def stackshot_screen(request: Request, number: int, cmd_id: int, name: str):
    deps.user(request)
    _row(request, number)
    data = stackshot.screen(request.app.state.cfg.data_dir, number, cmd_id, name)
    if data is None:
        raise HTTPException(status_code=404)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


def stackshot_charts(s: dict) -> list[dict]:
    """SVG polylines for the report: one small chart per measured series."""
    t = s["series"].get("t") or []
    if len(t) < 2:
        return []
    width, height = 600, 90
    span = max(t[-1], 1)
    specs = [("cpu", "%", 0, 100), ("mem", "%", 0, 100), ("psi_cpu", "%", 0, None), ("psi_mem", "%", 0, None),
             ("psi_io", "%", 0, None), ("bat_temp", "°C", None, None), ("zone_max", "°C", None, None),
             ("current", "mA", None, None), ("rx", "KB/s", 0, None), ("tx", "KB/s", 0, None),
             ("rssi", "dBm", None, None), ("thermal", "", 0, 6)]
    out = []
    for key, unit, lo, hi in specs:
        vals = s["series"].get(key)
        st = s["stats"].get(key)
        if not vals or not st:
            continue
        vmin = lo if lo is not None else st["min"]
        vmax = hi if hi is not None else max(st["max"], vmin + 1)
        if vmax - vmin < 1e-9:
            vmax = vmin + 1
        pts, segs = [], []
        for x, v in zip(t, vals):
            if v is None:
                if pts:
                    segs.append(" ".join(pts))
                    pts = []
                continue
            pts.append(f"{x / span * width:.1f},{height - (min(max(v, vmin), vmax) - vmin) / (vmax - vmin) * (height - 4) - 2:.1f}")
        if pts:
            segs.append(" ".join(pts))
        out.append({"key": key, "unit": unit, "stats": st, "lines": segs, "width": width, "height": height,
                    "lo": vmin, "hi": vmax, "values": vals})
    return out


def _battery_range(request: Request) -> str:
    r = request.query_params.get("battery", "48h")
    return r if r in diagnostics.RANGES else "48h"


def _battery(request: Request, c, number: int):
    r = _battery_range(request)
    hours = diagnostics.RANGES[r]
    return diagnostics.battery_chart(diagnostics.history(c, number, hours), hours, rng=r)


def _detail_page(request: Request, number: int, **extra):
    row = _row(request, number)
    c = deps.conn(request)
    live.watch(number)
    st = licenses.status(row)
    unlock = None
    # until the tablet confirms the unlocked state, offer the offline way too
    if row["state"] == "active" and row["unlocked_at"] and row["unlock_secret"] and \
            st.get("state_seq", 0) < row["state_seq"]:
        text, code = licenses.offline_unlock(request.app.state.cfg, row)
        unlock = {"qr": segno.make(text, error="l").svg_inline(scale=4, border=3, dark="#000", light="#fff"),
                  "code": format_secret(code)}
    return deps.render(request, "licenses/detail.html", lic=row, id=license_id(number),
                       online=licenses.is_online(row, licenses.interval(c)),
                       st=st, unlock=unlock, info=licenses.device_info(row),
                       qr=_qr_svg(row), code=format_secret(row["activation_secret"] or ""),
                       maint_minutes=licenses.MAINT_MINUTES, kiosk_modes=licenses.KIOSK_MODES,
                       entries=_log(c, number), cmd_entries=_log(c, number, "commands", 20),
                       battery=_battery(request, c, number), battery_ranges=list(diagnostics.RANGES),
                       tunnels=tunnels.active(c, number), tunnel_durations=tunnels.DURATIONS,
                       battery_range=_battery_range(request),
                       logcat_lines=commands.LOGCAT_LINES, logcat_levels=commands.LOGCAT_LEVELS,
                       stackshots=_stackshots(request, c, number), stackshot_levels=stackshot.LEVELS,
                       device_apps=json.loads(row["apps"]) if row["apps"] else None,
                       catalog_apps=catalog.apps(request.app.state.cfg.apps_dir),
                       lic_tags=fleet.tags_of(c, number), all_tags=fleet.tags(c),
                       screen_timeouts=commands.SCREEN_TIMEOUTS, timezones=_timezones(), notice=request.query_params.get("notice"),
                       error=request.query_params.get("error"), **routes_images.license_context(request, number), **extra)


@router.get("/licenses/{number}/screens/{cmd_id}.jpg")
async def license_screenshot(request: Request, number: int, cmd_id: int):
    """A screenshot taken by the tablet for a screenshot command (M7)."""
    deps.user(request)
    _row(request, number)
    path = diagnostics.screenshot_path(request.app.state.cfg.data_dir, number, cmd_id)
    if path is None:
        raise HTTPException(status_code=404)
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.post("/licenses/{number}/screens/{cmd_id}/keep")
async def license_screenshot_keep(request: Request, number: int, cmd_id: int):
    """Marks a screenshot to keep (never deleted by the retention policy), or not."""
    me = deps.user(request)
    data = await deps.form(request)
    _row(request, number)
    keep = 1 if data.get("keep") == "1" else 0
    c = deps.conn(request)
    if c.execute("UPDATE commands SET keep = ? WHERE id = ? AND license = ? AND attachment IS NOT NULL",
                 (keep, cmd_id, number)).rowcount:
        db.audit(c, "license.screenshot_keep" if keep else "license.screenshot_unkeep", user=me,
                 target=license_id(number), detail=f"#{cmd_id}", ip=deps.client_ip(request))
    live.notify(number, "commands")
    back = request.headers.get("referer") or f"/licenses/{number}#results"
    return RedirectResponse(back if back.startswith(str(request.base_url)) or back.startswith("/") else f"/licenses/{number}#results",
                            status_code=303)


@router.post("/licenses/{number}/edit")
async def license_edit(request: Request, number: int):
    me = deps.user(request)
    data = await deps.form(request)
    _row(request, number)
    label = (data.get("label") or "").strip()[:licenses.LABEL_MAX]
    notes = (data.get("notes") or "").strip()[:licenses.NOTES_MAX]
    c = deps.conn(request)
    c.execute("UPDATE licenses SET label = ?, notes = ? WHERE number = ?", (label, notes, number))
    db.audit(c, "license.edited", user=me, target=license_id(number), ip=deps.client_ip(request))
    return RedirectResponse(f"/licenses/{number}?notice=common.saved", status_code=303)


@router.post("/licenses/{number}/activation")
async def license_new_activation(request: Request, number: int):
    me = deps.user(request)
    await deps.form(request)
    _row(request, number)
    c = deps.conn(request)
    licenses.new_activation(c, number)
    db.audit(c, "license.activation_code", user=me, target=license_id(number), ip=deps.client_ip(request))
    return RedirectResponse(f"/licenses/{number}?notice=license.code_created", status_code=303)


@router.post("/licenses/{number}/activation/cancel")
async def license_cancel_activation(request: Request, number: int):
    me = deps.user(request)
    await deps.form(request)
    row = _row(request, number)
    if not row["activated_at"]:
        raise HTTPException(status_code=403)          # a never-activated license needs its code
    c = deps.conn(request)
    c.execute("UPDATE licenses SET activation_secret = NULL, activation_created = NULL WHERE number = ?", (number,))
    db.audit(c, "license.activation_cancelled", user=me, target=license_id(number), ip=deps.client_ip(request))
    return RedirectResponse(f"/licenses/{number}", status_code=303)


@router.post("/licenses/{number}/revoke")
async def license_revoke(request: Request, number: int):
    me = deps.user(request)
    await deps.form(request)
    row = _row(request, number)
    if not row["activated_at"] or row["state"] == "revoked":
        raise HTTPException(status_code=403)
    c = deps.conn(request)
    licenses.set_state(c, number, "revoked")
    db.audit(c, "license.revoked", user=me, target=license_id(number), ip=deps.client_ip(request))
    live.wake(number)          # the tablet checks in now if it is connected
    return RedirectResponse(f"/licenses/{number}?notice=license.revoked_notice", status_code=303)


@router.post("/licenses/{number}/unlock")
async def license_unlock(request: Request, number: int):
    me = deps.user(request)
    await deps.form(request)
    row = _row(request, number)
    if row["state"] != "revoked":
        raise HTTPException(status_code=403)
    c = deps.conn(request)
    licenses.set_state(c, number, "active")
    db.audit(c, "license.unlocked", user=me, target=license_id(number), ip=deps.client_ip(request))
    live.wake(number)          # the tablet checks in now if it is connected
    return RedirectResponse(f"/licenses/{number}?notice=license.unlocked_notice#unlock", status_code=303)


@router.post("/licenses/{number}/pin")
async def license_pin(request: Request, number: int):
    me = deps.user(request)
    data = await deps.form(request)
    _row(request, number)
    pin, pin2 = (data.get("pin") or "").strip(), (data.get("pin2") or "").strip()
    if not licenses.PIN_RE.match(pin):
        return RedirectResponse(f"/licenses/{number}?error=license.pin_invalid#maintenance", status_code=303)
    if pin != pin2:
        return RedirectResponse(f"/licenses/{number}?error=license.pin_mismatch#maintenance", status_code=303)
    c = deps.conn(request)
    licenses.set_pin(c, number, pin)
    db.audit(c, "license.pin_set", user=me, target=license_id(number), ip=deps.client_ip(request))
    live.wake(number)          # the tablet checks in now if it is connected
    return RedirectResponse(f"/licenses/{number}?notice=license.pin_saved#maintenance", status_code=303)


@router.post("/licenses/{number}/maintenance")
async def license_maintenance(request: Request, number: int):
    me = deps.user(request)
    data = await deps.form(request)
    row = _row(request, number)
    if not row["activated_at"]:
        raise HTTPException(status_code=403)
    raw = data.get("minutes") or ""
    minutes = int(raw) if raw.lstrip("-").isdigit() else None
    if minutes not in licenses.MAINT_MINUTES:
        raise HTTPException(status_code=400)
    adb, adb_wifi = data.get("adb") == "1", data.get("adb_wifi") == "1"
    c = deps.conn(request)
    licenses.request_maintenance(c, number, minutes, adb, adb_wifi)
    db.audit(c, "license.maintenance_started", user=me, target=license_id(number),
             detail=("∞" if minutes < 0 else f"{minutes} min") + (" + USB debugging" if adb else "")
             + (" + wireless debugging" if adb_wifi else ""),
             ip=deps.client_ip(request))
    live.wake(number)          # the tablet checks in now if it is connected
    return RedirectResponse(f"/licenses/{number}?notice=license.maint_requested#maintenance", status_code=303)


@router.post("/licenses/{number}/maintenance/end")
async def license_maintenance_end(request: Request, number: int):
    me = deps.user(request)
    await deps.form(request)
    _row(request, number)
    c = deps.conn(request)
    licenses.request_maintenance(c, number, 0, False)
    db.audit(c, "license.maintenance_ended", user=me, target=license_id(number), ip=deps.client_ip(request))
    live.wake(number)          # the tablet checks in now if it is connected
    return RedirectResponse(f"/licenses/{number}?notice=license.maint_end_requested#maintenance", status_code=303)


@router.post("/licenses/{number}/kiosk")
async def license_kiosk(request: Request, number: int):
    me = deps.user(request)
    data = await deps.form(request)
    row = _row(request, number)
    mode, url = data.get("mode") or "", (data.get("url") or "").strip()
    if mode not in licenses.KIOSK_MODES:
        raise HTTPException(status_code=400)
    if url and not licenses.KIOSK_URL_RE.match(url):
        return RedirectResponse(f"/licenses/{number}?error=license.kiosk_url_invalid#kiosk", status_code=303)
    if mode != "off" and not url:
        return RedirectResponse(f"/licenses/{number}?error=license.kiosk_url_missing#kiosk", status_code=303)
    c = deps.conn(request)
    licenses.set_kiosk(c, number, mode, url)
    db.audit(c, "license.kiosk_set", user=me, target=license_id(number), detail=f"{mode} {url}".strip(),
             ip=deps.client_ip(request))
    live.wake(number)          # the tablet checks in now if it is connected
    return RedirectResponse(f"/licenses/{number}?notice=license.kiosk_saved#kiosk", status_code=303)


@router.post("/licenses/{number}/kiosk/restart")
async def license_kiosk_restart(request: Request, number: int):
    me = deps.user(request)
    await deps.form(request)
    row = _row(request, number)
    if row["kiosk_mode"] == "off":
        raise HTTPException(status_code=400)
    c = deps.conn(request)
    licenses.restart_kiosk(c, number)
    db.audit(c, "license.kiosk_restart", user=me, target=license_id(number), ip=deps.client_ip(request))
    live.wake(number)          # the tablet checks in now if it is connected
    return RedirectResponse(f"/licenses/{number}?notice=license.kiosk_restart_requested#kiosk", status_code=303)


_TZ_CACHE: dict[str, object] = {}


def _timezones() -> list[dict]:
    """Time zones grouped by region, each with its current UTC offset (for the searchable list)."""
    now = datetime.now(timezone.utc)
    day = now.strftime("%Y%m%d")
    if _TZ_CACHE.get("day") == day:
        return _TZ_CACHE["list"]  # type: ignore[return-value]
    out = []
    for z in zoneinfo.available_timezones():
        if "/" not in z or z.startswith(("Etc/", "SystemV/", "US/", "Canada/", "Brazil/", "Chile/", "Mexico/")):
            continue
        off = now.astimezone(zoneinfo.ZoneInfo(z)).utcoffset() or timedelta(0)
        mins = int(off.total_seconds() // 60)
        sign_ = "+" if mins >= 0 else "−"
        region, _, city = z.partition("/")
        out.append({"name": z, "region": region, "city": city.replace("_", " ").replace("/", " · "),
                    "offset": f"UTC{sign_}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"})
    out.sort(key=lambda d: (d["region"], d["city"]))
    _TZ_CACHE.update(day=day, list=out)
    return out


@router.post("/licenses/{number}/wifi/scan")
async def license_wifi_scan(request: Request, number: int):
    """The Wi-Fi dialog asks the tablet what it sees (command wifi_scan) and polls the answer."""
    me = deps.user(request)
    await deps.form(request)
    row = _row(request, number)
    if not row["activated_at"]:
        raise HTTPException(status_code=403)
    cid = commands.queue(deps.conn(request), number, "wifi_scan", {}, me["username"])
    live.wake(number)
    return JSONResponse({"id": cid, "online": live.connected(number)})


@router.get("/licenses/{number}/wifi/scan/{cid}")
async def license_wifi_scan_result(request: Request, number: int, cid: int):
    deps.user(request)
    r = deps.conn(request).execute("SELECT state, result, output FROM commands WHERE id = ? AND license = ? AND type = 'wifi_scan'",
                                   (cid, number)).fetchone()
    if r is None:
        raise HTTPException(status_code=404)
    data = None
    if r["state"] == "done" and r["output"]:
        try:
            data = json.loads(r["output"])
        except ValueError:
            data = None
    err = known_error(r["result"], translator(deps.locale(request)))
    return JSONResponse({"state": r["state"], "error": err, "data": data})


@router.post("/licenses/{number}/command/{kind}")
async def license_command(request: Request, number: int, kind: str):
    me = deps.user(request)
    data = await deps.form(request)
    row = _row(request, number)
    if not row["activated_at"] or kind not in commands.KINDS:
        raise HTTPException(status_code=404 if kind not in commands.KINDS else 403)
    if (kind in commands.OWNER_ONLY or (kind == "logcat" and data.get("full") == "1")) and me["role"] != "owner":
        raise HTTPException(status_code=403)
    # Wi-Fi changes reopen the dialog: a new scan shows the result and the failsafe
    anchor = ("apps" if kind in commands.APP_KINDS else "dlg-wifi" if kind in ("wifi_add", "wifi_remove", "wifi_update")
              else "settings" if kind in commands.SETTING_KINDS
              else "stackshot" if kind == "stackshot"
              else "results" if kind in ("shell", "logcat", "screenshot") else "")
    try:
        if kind == "app_install":
            app = catalog.find(request.app.state.cfg.apps_dir, data.get("ref") or "")
            if app is None:
                raise commands.Invalid("command.app_unknown")
            args = commands.install_args(app, row)
        else:
            args = commands.validate(kind, data)
        if kind == "stackshot":
            if _stackshot_running(deps.conn(request), number):
                raise commands.Invalid("stackshot.busy")
            if me["role"] == "owner":
                args["full"] = True           # the system-wide log and reports: Owner only, like the full logcat
    except commands.Invalid as e:
        return RedirectResponse(f"/licenses/{number}?error={e}" + (f"#{anchor}" if anchor else ""), status_code=303)
    c = deps.conn(request)
    cid = commands.queue(c, number, kind, args, me["username"])
    live.notify(number, "commands")
    db.audit(c, "license.command", user=me, target=license_id(number),
             detail=f"#{cid} {kind} {commands.summary(kind, args)}".strip(), ip=deps.client_ip(request))
    live.wake(number)          # the tablet checks in now if it is connected
    return RedirectResponse(f"/licenses/{number}?notice=command.queued" + (f"#{anchor}" if anchor else ""), status_code=303)


@router.post("/licenses/{number}/delete")
async def license_delete(request: Request, number: int):
    me = deps.user(request)
    await deps.form(request)
    row = _row(request, number)
    if row["activated_at"]:
        raise HTTPException(status_code=403)          # activated licenses are revoked, not deleted (M4)
    c = deps.conn(request)
    for b in c.execute("SELECT * FROM builds WHERE license = ? AND file IS NOT NULL", (number,)).fetchall():
        routes_images.archive_path(request, b).unlink(missing_ok=True)
    c.execute("DELETE FROM licenses WHERE number = ?", (number,))
    db.audit(c, "license.deleted", user=me, target=license_id(number), ip=deps.client_ip(request))
    return RedirectResponse("/licenses", status_code=303)


@router.get("/licenses/{number}/print")
async def license_print(request: Request, number: int):
    deps.user(request)
    row = _row(request, number)
    if not row["activation_secret"]:
        raise HTTPException(status_code=404)
    return deps.render(request, "licenses/print.html", lic=row, id=license_id(number), qr=_qr_svg(row, scalable=True),
                       code=format_secret(row["activation_secret"]))


@router.get("/licenses/{number}/lvs.json")
async def license_document(request: Request, number: int):
    me = deps.user(request)
    _row(request, number)
    c = deps.conn(request)
    doc = licenses.document(request.app.state.cfg, c, number)
    db.audit(c, "license.document", user=me, target=license_id(number), ip=deps.client_ip(request))
    return Response(json.dumps(doc, indent=1) + "\n", media_type="application/json", headers={
        "Content-Disposition": f'attachment; filename="lvs-{license_id(number)}.json"'})
