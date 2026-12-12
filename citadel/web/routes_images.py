"""OS releases, image builds, `.lvsimg` downloads and the APK catalogue (Owner and Admins)."""
import hashlib
import json
import re
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from citadel import __version__, db, fleet, licenses
from citadel.i18n import known_error, translator
from citadel.imaging import builder, catalog, importer, inventory, wallpaper
from citadel.protocol import license_id
from citadel.web import deps

router = APIRouter()
MAX_APK_BYTES = 300 * 1024 * 1024


def _cfg(request: Request):
    return request.app.state.cfg


def archive_path(request: Request, row):
    """Path of a finished build's archive, confined to the builds folder."""
    root = _cfg(request).builds_dir.resolve()
    path = (root / row["file"]).resolve()
    if root not in path.parents:
        raise HTTPException(status_code=404)
    return path


def _builds(request: Request, where: str, args: tuple = (), limit: int = 20) -> list:
    rows = deps.conn(request).execute(f"SELECT * FROM builds {where} ORDER BY id DESC LIMIT {int(limit)}",
                                      args).fetchall()
    out = []
    for r in rows:
        refs = json.loads(r["apps"])
        sentinel = next((a.split(":", 1)[1] for a in refs if a.startswith(catalog.SENTINEL + ":")), None)
        out.append({"row": r, "apps": [a.split(":", 1)[0] for a in refs if not a.startswith(catalog.SENTINEL + ":")],
                    "sentinel": sentinel, "name": archive_path(request, r).name if r["file"] else None})
    return out


# --- images ----------------------------------------------------------------------------

@router.get("/images")
async def images(request: Request):
    deps.user(request)
    cfg = _cfg(request)
    rels = catalog.releases(cfg.os_dir)
    bases = {r.name: _builds(request, "WHERE kind = 'base' AND release = ?", (r.name,), limit=1) for r in rels}
    recent = _builds(request, "WHERE kind = 'license'", limit=15)
    try:
        spec, branding_error = wallpaper.load(cfg.branding_dir), None
    except wallpaper.BrandingError as e:
        spec, branding_error = None, str(e)
    imports = deps.conn(request).execute("SELECT * FROM imports ORDER BY id DESC LIMIT 8").fetchall()
    edit = wallpaper.read_spec(cfg.branding_dir)
    layers = {}
    for kind in wallpaper.KINDS:
        if isinstance(edit.get(kind), dict):
            layer = edit[kind]
            try:
                w, h = wallpaper.template_size(cfg.branding_dir, layer)
            except (OSError, KeyError):
                w, h = 0, 0
            layers[kind] = {**layer, "w": w, "h": h, "hex": wallpaper.hex_color(layer.get("fill"))}
    numbers = [r[0] for r in deps.conn(request).execute("SELECT number FROM licenses ORDER BY number LIMIT 500")]
    on_tablets = {v["build"]: v["exact"] for v in inventory.installed_all(deps.conn(request)).values() if v["build"]}
    cleanup = inventory.plan(cfg, deps.conn(request))
    return deps.render(request, "images/list.html", releases=rels, bases=bases, recent=recent, branding=spec,
                       branding_error=branding_error, imports=imports, layers=layers,
                       font=edit.get("font"), preview_numbers=numbers or [1], on_tablets=on_tablets,
                       cleanup=cleanup, notice_args=_cleaned_args(request),
                       import_received={r["id"]: importer.received(cfg, r["id"]) for r in imports
                                        if r["state"] == "uploading"},
                       error=request.query_params.get("error"),
                       notice=request.query_params.get("notice"))


@router.post("/images/{release}/base")
async def queue_base(request: Request, release: str):
    me = deps.user(request)
    await deps.form(request)
    rel = catalog.release(_cfg(request).os_dir, release)
    if rel is None or rel.problem:
        raise HTTPException(status_code=404)
    c = deps.conn(request)
    builder.queue(c, "base", rel.name, me["username"])
    db.audit(c, "image.base_queued", user=me, target=rel.name, ip=deps.client_ip(request))
    return RedirectResponse("/images?notice=image.queued", status_code=303)


# --- OS releases from the panel (Owner) -------------------------------------------------

SHA_RE = re.compile(r"^[0-9a-f]{64}$")


@router.post("/images/releases/uploads")
async def upload_start(request: Request):
    """Starts (or resumes) the upload of a release package: {name, size} → {id, offset, chunk}."""
    me = deps.owner(request)
    deps.check_csrf_header(request)
    try:
        body = await request.json()
        name, size = str(body.get("name") or "")[:200], int(body.get("size") or 0)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400) from None
    if not name.lower().endswith(".zip") or not 0 < size <= importer.PACKAGE_MAX:
        return JSONResponse({"error": "release.upload_invalid"}, status_code=400)
    cfg, c = _cfg(request), deps.conn(request)
    row = importer.resumable(c, name, size)
    if row is not None:
        iid = row["id"]
    else:
        iid = importer.start_upload(cfg, c, name, size, me["username"])
        db.audit(c, "release.upload_started", user=me, target=name, detail=f"import {iid}, {size} bytes",
                 ip=deps.client_ip(request))
    return JSONResponse({"id": iid, "offset": importer.received(cfg, iid), "chunk": importer.CHUNK_MAX})


def _uploading(request: Request, import_id: int):
    row = deps.conn(request).execute("SELECT * FROM imports WHERE id = ?", (import_id,)).fetchone()
    if row is None or row["source"] != "upload":
        raise HTTPException(status_code=404)
    if row["state"] != "uploading":
        raise HTTPException(status_code=409)
    return row


@router.put("/images/releases/uploads/{import_id}")
async def upload_chunk(request: Request, import_id: int, offset: int):
    """Appends one piece at offset (the size received so far); answers the new size."""
    deps.owner(request)
    deps.check_csrf_header(request)
    row = _uploading(request, import_id)
    cfg = _cfg(request)
    path = importer.staging_file(cfg, import_id)
    have = importer.received(cfg, import_id)
    if offset != have:
        return JSONResponse({"offset": have}, status_code=409)        # the browser resends from there
    n = 0
    with open(path, "ab") as f:
        async for chunk in request.stream():
            n += len(chunk)
            if n > importer.CHUNK_MAX or have + n > row["bytes"]:
                f.truncate(have)
                raise HTTPException(status_code=413)
            f.write(chunk)
    deps.conn(request).execute("UPDATE imports SET received = ? WHERE id = ?", (have + n, import_id))
    return JSONResponse({"offset": have + n})


@router.post("/images/releases/uploads/{import_id}/finish")
async def upload_finish(request: Request, import_id: int):
    me = deps.owner(request)
    deps.check_csrf_header(request)
    row = _uploading(request, import_id)
    if importer.received(_cfg(request), import_id) != row["bytes"]:
        return JSONResponse({"error": "release.upload_incomplete"}, status_code=409)
    c = deps.conn(request)
    c.execute("UPDATE imports SET state = 'queued' WHERE id = ?", (import_id,))
    db.audit(c, "release.upload_done", user=me, target=row["filename"], detail=f"import {import_id}",
             ip=deps.client_ip(request))
    return JSONResponse({"id": import_id, "state": "queued"})


@router.post("/images/releases/fetch")
async def release_fetch(request: Request):
    """Queues the download of a release package from an HTTPS URL (optionally with its SHA-256)."""
    me = deps.owner(request)
    data = await deps.form(request)
    url = (data.get("url") or "").strip()
    sha = (data.get("sha256") or "").strip().lower()
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or len(url) > 2000 or any(ord(ch) < 33 for ch in url):
        return RedirectResponse("/images?error=release.url_invalid#releases", status_code=303)
    if sha and not SHA_RE.match(sha):
        return RedirectResponse("/images?error=release.sha_invalid#releases", status_code=303)
    c = deps.conn(request)
    cur = c.execute("INSERT INTO imports (source, url, expect_sha256, filename, state, created_at, created_by) "
                    "VALUES ('url', ?, ?, ?, 'queued', ?, ?)",
                    (url, sha or None, parts.path.rsplit("/", 1)[-1][:200] or parts.hostname, db.now(), me["username"]))
    db.audit(c, "release.fetch_queued", user=me, target=parts.hostname, detail=f"import {cur.lastrowid}: {url[:300]}",
             ip=deps.client_ip(request))
    return RedirectResponse("/images?notice=release.fetch_queued#releases", status_code=303)


@router.post("/images/releases/imports/{import_id}/delete")
async def import_delete(request: Request, import_id: int):
    """Forgets an import that is not running (cancels an upload, clears a failed one)."""
    me = deps.owner(request)
    await deps.form(request)
    c = deps.conn(request)
    row = c.execute("SELECT * FROM imports WHERE id = ?", (import_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404)
    if row["state"] == "running":
        return RedirectResponse("/images?error=release.import_running#releases", status_code=303)
    importer.staging_file(_cfg(request), import_id).unlink(missing_ok=True)
    c.execute("DELETE FROM imports WHERE id = ?", (import_id,))
    db.audit(c, "release.import_deleted", user=me, target=row["filename"] or "", detail=f"import {import_id}",
             ip=deps.client_ip(request))
    return RedirectResponse("/images#releases", status_code=303)


@router.get("/images/releases/imports/{import_id}/state")
async def import_state(request: Request, import_id: int):
    deps.user(request)
    row = deps.conn(request).execute("SELECT * FROM imports WHERE id = ?", (import_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404)
    t = translator(deps.locale(request))
    out = {"id": row["id"], "state": row["state"], "name": row["release"] or row["filename"] or ""}
    if row["state"] == "queued":
        out["label"] = t("release.import_queued")
    elif row["state"] == "running":
        worker = getattr(request.app.state, "worker", None)
        snap = worker.import_progress_of(import_id) if worker else None
        if snap:
            out.update(snap)
            out["label"] = t(f"build.phase_{snap['phase']}") + (f" · {snap['detail']}" if snap["detail"] else "")
        else:
            out["label"] = t("build.phase_start")
    elif row["state"] == "failed":
        out["error"] = row["error"]
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


PREVIEW_KEYS = ("text", "x", "y", "size", "fill", "tracking", "align")


@router.get("/branding/{kind}.png")
async def branding_preview(request: Request, kind: str, license: int = 1):
    """A wallpaper with a license number; with text settings in the query, a preview of them
    (not saved)."""
    deps.user(request)
    cfg = _cfg(request)
    spec = wallpaper.read_spec(cfg.branding_dir)
    if kind not in wallpaper.KINDS or kind not in spec or not 1 <= license <= 9999:
        raise HTTPException(status_code=404)
    layer = spec[kind]
    try:
        size = wallpaper.template_size(cfg.branding_dir, layer)
        q = {k: v for k, v in request.query_params.items() if k in PREVIEW_KEYS}
        if q:
            layer = wallpaper.layer_from_form(q, layer, size)
        png = wallpaper.render_layer(cfg.branding_dir, spec, layer, license_id(license))
    except (wallpaper.BrandingError, OSError, KeyError, ValueError):
        raise HTTPException(status_code=422) from None
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=60"})


def _branding_back(notice: str | None = None, error: str | None = None) -> RedirectResponse:
    q = f"?notice={notice}" if notice else f"?error={error}" if error else ""
    return RedirectResponse(f"/images{q}#branding", status_code=303)


async def _upload_bytes(data, limit: int) -> bytes | None:
    upload = data.get("file")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return None
    out = await upload.read(limit + 1)
    return out if len(out) <= limit else b""


@router.post("/branding/font")
async def branding_font(request: Request):
    me = deps.owner(request)
    data = await deps.form_multi(request)
    raw = await _upload_bytes(data, wallpaper.MAX_FONT)
    if not raw:
        return _branding_back(error="branding.font_invalid")
    cfg = _cfg(request)
    try:
        name = wallpaper.save_font(cfg.branding_dir, raw)
    except wallpaper.BrandingError as e:
        return _branding_back(error=str(e))
    spec = wallpaper.read_spec(cfg.branding_dir)
    spec["font"] = name
    wallpaper.write_spec(cfg.branding_dir, spec)
    db.audit(deps.conn(request), "branding.font", user=me, target=name, ip=deps.client_ip(request))
    return _branding_back(notice="branding.saved")


@router.post("/branding/font/delete")
async def branding_font_delete(request: Request):
    me = deps.owner(request)
    await deps.form(request)
    cfg = _cfg(request)
    spec = wallpaper.read_spec(cfg.branding_dir)
    spec.pop("font", None)
    wallpaper.write_spec(cfg.branding_dir, spec)
    for name in wallpaper.FONT_NAMES:
        (cfg.branding_dir / name).unlink(missing_ok=True)
    db.audit(deps.conn(request), "branding.font_removed", user=me, ip=deps.client_ip(request))
    return _branding_back(notice="branding.removed")


@router.post("/branding/{kind}/template")
async def branding_template(request: Request, kind: str):
    me = deps.owner(request)
    data = await deps.form_multi(request)
    if kind not in wallpaper.KINDS:
        raise HTTPException(status_code=404)
    raw = await _upload_bytes(data, wallpaper.MAX_TEMPLATE)
    if not raw:
        return _branding_back(error="branding.template_invalid")
    cfg = _cfg(request)
    try:
        size = wallpaper.save_template(cfg.branding_dir, kind, raw)
    except wallpaper.BrandingError as e:
        return _branding_back(error=str(e))
    spec = wallpaper.read_spec(cfg.branding_dir)
    spec[kind] = {**(spec.get(kind) or wallpaper.default_layer(kind, size)), "template": f"{kind}.png"}
    wallpaper.write_spec(cfg.branding_dir, spec)
    db.audit(deps.conn(request), "branding.template", user=me, target=kind, detail=f"{size[0]}x{size[1]}",
             ip=deps.client_ip(request))
    return _branding_back(notice="branding.saved")


@router.post("/branding/{kind}/settings")
async def branding_settings(request: Request, kind: str):
    me = deps.owner(request)
    data = await deps.form(request)
    cfg = _cfg(request)
    spec = wallpaper.read_spec(cfg.branding_dir)
    if kind not in wallpaper.KINDS or kind not in spec:
        raise HTTPException(status_code=404)
    try:
        spec[kind] = wallpaper.layer_from_form(data, spec[kind], wallpaper.template_size(cfg.branding_dir, spec[kind]))
    except wallpaper.BrandingError as e:
        return _branding_back(error=str(e))
    except OSError:
        return _branding_back(error="branding.template_invalid")
    wallpaper.write_spec(cfg.branding_dir, spec)
    db.audit(deps.conn(request), "branding.settings", user=me, target=kind, detail=spec[kind]["text"],
             ip=deps.client_ip(request))
    return _branding_back(notice="branding.saved")


@router.post("/branding/{kind}/delete")
async def branding_delete(request: Request, kind: str):
    me = deps.owner(request)
    await deps.form(request)
    cfg = _cfg(request)
    spec = wallpaper.read_spec(cfg.branding_dir)
    if kind not in wallpaper.KINDS or kind not in spec:
        raise HTTPException(status_code=404)
    layer = spec.pop(kind)
    wallpaper.write_spec(cfg.branding_dir, spec)
    if wallpaper.FILE_RE.match(str(layer.get("template", ""))):
        (cfg.branding_dir / layer["template"]).unlink(missing_ok=True)
    db.audit(deps.conn(request), "branding.removed", user=me, target=kind, ip=deps.client_ip(request))
    return _branding_back(notice="branding.removed")


# --- license builds --------------------------------------------------------------------

def license_context(request: Request, number: int) -> dict:
    """Context for the image card on the license page."""
    cfg = _cfg(request)
    latest = catalog.latest(catalog.apps(cfg.apps_dir))
    sentinel = latest.pop(catalog.SENTINEL, None)
    builds = _builds(request, "WHERE kind = 'license' AND license = ?", (number,), limit=10)
    last = builds[0]["row"] if builds else None
    chosen = {a.split(":", 1)[0] for a in json.loads(last["apps"])} if last else set(latest)
    url = licenses.citadel_url(cfg, deps.conn(request))
    rels = [r for r in catalog.releases(cfg.os_dir) if not r.problem]
    lic = licenses.get(deps.conn(request), number)
    on_tablet = inventory.installed(deps.conn(request), lic) if lic else None
    newest = next((b for b in builds if b["row"]["state"] == "done"), None)
    return {"img_on_tablet": on_tablet,
            "img_newer": newest if newest and on_tablet and on_tablet["build"] != newest["row"]["id"]
            and (on_tablet["build"] or 0) < newest["row"]["id"] else None,
            "img_releases": rels, "img_dev": {r.name for r in rels if r.variant == "dev"},
            "img_url": url, "img_local": licenses.local_url(url),
            "img_apps": sorted(latest.values(), key=lambda a: a.package), "img_sentinel": sentinel,
            "img_builds": builds, "img_chosen": chosen,
            "img_install": _install(request, builds)}


INSTALLER_URL = "https://github.com/ImJstNickDev/lvs-citadel/releases/download/v{version}/{name}"
INSTALLERS = (("linux", "amd64", "Linux"), ("linux", "arm64", "Linux ARM"), ("windows", "amd64", "Windows"),
              ("darwin", "arm64", "macOS Apple"), ("darwin", "amd64", "macOS Intel"))


def installers(user_agent: str) -> list[dict]:
    """lvs-installer downloads for this Citadel's version, the one for the browser's system first."""
    ua = (user_agent or "").lower()
    first = "windows" if "windows" in ua else "darwin" if "mac os" in ua or "macintosh" in ua else "linux"
    out = []
    for os_, arch, label in INSTALLERS:
        name = f"lvs-installer-{os_}-{arch}" + (".exe" if os_ == "windows" else "")
        out.append({"os": os_, "label": label, "name": name,
                    "url": INSTALLER_URL.format(version=__version__, name=name)})
    out.sort(key=lambda i: i["os"] != first)          # stable: amd64 before arm64 on Linux
    return out


def _install(request: Request, builds: list) -> dict | None:
    """The newest ready device image, its base archive and the commands to flash them."""
    ready = next((b for b in builds if b["row"]["state"] == "done" and b["name"]), None)
    if ready is None:
        return None
    bases = _builds(request, "WHERE kind = 'base' AND release = ? AND state = 'done'", (ready["row"]["release"],),
                    limit=1)
    base = bases[0] if bases and bases[0]["name"] else None
    tools = installers(request.headers.get("user-agent", ""))
    exe = tools[0]["name"]
    run = f".\\{exe}" if exe.endswith(".exe") else f"./{exe}"
    prep = [] if exe.endswith(".exe") else [f"chmod +x {exe}"]
    args = f"--base {base['name'] if base else 'base-' + ready['row']['release'] + '.lvsimg'} --device {ready['name']}"
    rel = catalog.release(_cfg(request).os_dir, ready["row"]["release"])
    stuck = (rel is None or rel.variant != "dev") and licenses.local_url(
        licenses.citadel_url(_cfg(request), deps.conn(request)))
    return {"device": ready, "base": base, "installers": tools, "stuck": stuck,
            "cmd_update": "\n".join(prep + [f"{run} check {args}", f"{run} flash {args}"]),
            "cmd_new": "\n".join(prep + [f"{run} flash {args} --mode new"]),
            "cmd_login": "\n".join(prep + [f"{run} login {deps.public_origin(request)}",
                                            f"{run} flash --license {ready['row']['license']:04d}"])}


@router.post("/licenses/{number}/builds")
async def queue_license(request: Request, number: int):
    me = deps.user(request)
    data = await deps.form_multi(request)
    c = deps.conn(request)
    if licenses.get(c, number) is None:
        raise HTTPException(status_code=404)
    cfg = _cfg(request)
    rel = catalog.release(cfg.os_dir, str(data.get("release") or ""))
    latest = catalog.latest(catalog.apps(cfg.apps_dir))
    sentinel = latest.get(catalog.SENTINEL)
    if rel is None or rel.problem:
        return RedirectResponse(f"/licenses/{number}?error=image.no_release", status_code=303)
    if sentinel is None:
        return RedirectResponse(f"/licenses/{number}?error=image.no_sentinel", status_code=303)
    if rel.variant != "dev" and licenses.local_url(licenses.citadel_url(cfg, c)):
        return RedirectResponse(f"/licenses/{number}?error=image.local_url", status_code=303)
    wanted = set(data.getlist("app"))
    refs = [sentinel.ref] + [a.ref for p, a in sorted(latest.items()) if p in wanted and p != catalog.SENTINEL]
    builder.queue(c, "license", rel.name, me["username"], number, refs)
    db.audit(c, "image.queued", user=me, target=license_id(number), detail=rel.name, ip=deps.client_ip(request))
    return RedirectResponse(f"/licenses/{number}?notice=image.queued", status_code=303)


def _build(request: Request, build_id: int):
    row = deps.conn(request).execute("SELECT * FROM builds WHERE id = ?", (build_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404)
    return row


def _target(row) -> str:
    return license_id(row["license"]) if row["license"] else row["release"]


@router.get("/builds/{build_id}/state")
async def build_state(request: Request, build_id: int):
    """A build's state for its page: queue position, or phase, fraction and ETA while it runs."""
    deps.user(request)
    row = _build(request, build_id)
    t = translator(deps.locale(request))
    out = {"id": row["id"], "state": row["state"], "name": _target(row)}
    if row["state"] == "queued":
        c = deps.conn(request)
        ahead = c.execute("SELECT COUNT(*) FROM builds WHERE state = 'queued' AND id < ?", (build_id,)).fetchone()[0]
        running = c.execute("SELECT COUNT(*) FROM builds WHERE state = 'running'").fetchone()[0]
        out["ahead"] = ahead + running
        out["label"] = t("build.queued_ahead", n=out["ahead"]) if out["ahead"] else t("build.queued_next")
    elif row["state"] == "running":
        worker = getattr(request.app.state, "worker", None)
        snap = worker.progress_of(build_id) if worker else None
        if snap:
            out.update(snap)
            out["label"] = t(f"build.phase_{snap['phase']}") + (f" · {snap['detail']}" if snap["detail"] else "")
        else:
            out["label"] = t("build.phase_start")
    elif row["state"] == "failed":
        out["error"] = known_error(row["error"], t)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})


@router.get("/builds/{build_id}/download")
async def download(request: Request, build_id: int):
    me = deps.user(request)
    row = _build(request, build_id)
    if row["state"] != "done" or not row["file"]:
        raise HTTPException(status_code=404)
    path = archive_path(request, row)
    if not path.is_file():
        raise HTTPException(status_code=404)
    db.audit(deps.conn(request), "image.downloaded", user=me, target=_target(row), detail=path.name,
             ip=deps.client_ip(request))
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)


@router.post("/builds/{build_id}/delete")
async def delete_build(request: Request, build_id: int):
    me = deps.user(request)
    await deps.form(request)
    row = _build(request, build_id)
    if row["state"] in ("queued", "running"):
        raise HTTPException(status_code=409)
    if row["file"]:
        archive_path(request, row).unlink(missing_ok=True)
    c = deps.conn(request)
    c.execute("DELETE FROM builds WHERE id = ?", (build_id,))
    db.audit(c, "image.deleted", user=me, target=_target(row), detail=f"build {build_id}", ip=deps.client_ip(request))
    return RedirectResponse(f"/licenses/{row['license']}" if row["license"] else "/images", status_code=303)


def _cleaned_args(request: Request) -> dict:
    q = request.query_params
    try:
        return {"n": int(q.get("n", 0)), "size": deps.templates.env.filters["size"](int(q.get("freed", 0)))}
    except ValueError:
        return {"n": 0, "size": "0 B"}


@router.post("/images/cleanup")
async def cleanup(request: Request):
    """Removes old device images, failed builds and unused base archives (inventory.plan)."""
    me = deps.owner(request)
    await deps.form(request)
    n, freed = inventory.clean(_cfg(request), deps.conn(request), me, deps.client_ip(request))
    return RedirectResponse(f"/images?notice=image.cleaned&n={n}&freed={freed}#builds", status_code=303)


# --- apps ------------------------------------------------------------------------------

@router.get("/apps")
async def apps_page(request: Request):
    deps.user(request)
    sent = [int(b) for b in request.query_params.get("batches", "").split(",") if b.isdigit()][:50]
    return deps.render(request, "apps/list.html", apps=catalog.apps(_cfg(request).apps_dir),
                       sentinel=catalog.SENTINEL, notice=request.query_params.get("notice"),
                       versions=fleet.app_versions(deps.conn(request), _cfg(request).apps_dir), sent_batches=sent,
                       notice_args={"n": len(sent)}, error=request.query_params.get("error"))


@router.post("/apps")
async def apps_upload(request: Request):
    me = deps.user(request)
    data = await deps.form_multi(request)
    upload = data.get("apk")
    if not isinstance(upload, UploadFile) or not upload.filename:
        return RedirectResponse("/apps?error=app.no_file", status_code=303)
    cfg = _cfg(request)
    cfg.apps_dir.mkdir(parents=True, exist_ok=True)
    tmp = cfg.apps_dir / f".upload-{secrets.token_hex(8)}.apk"
    h, size = hashlib.sha256(), 0
    try:
        with open(tmp, "wb") as f:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_APK_BYTES:
                    return RedirectResponse("/apps?error=app.too_large", status_code=303)
                h.update(chunk)
                f.write(chunk)
        try:
            app = catalog.add_apk(cfg.apps_dir, tmp, h.hexdigest(), db.now(), me["username"])
        except catalog.CatalogError as e:
            return RedirectResponse("/apps?error=" + ("app.duplicate" if "already" in str(e) else "app.invalid"),
                                    status_code=303)
        except ValueError:
            return RedirectResponse("/apps?error=app.invalid", status_code=303)
    finally:
        tmp.unlink(missing_ok=True)
    db.audit(deps.conn(request), "app.added", user=me, target=app.package,
             detail=f"{app.version_name} ({app.version_code})", ip=deps.client_ip(request))
    return RedirectResponse("/apps?notice=app.added", status_code=303)


@router.post("/apps/{package}/{version_code}/delete")
async def apps_delete(request: Request, package: str, version_code: int):
    me = deps.user(request)
    await deps.form(request)
    app = catalog.find(_cfg(request).apps_dir, f"{package}:{version_code}")
    if app is None:
        raise HTTPException(status_code=404)
    catalog.remove(app)
    db.audit(deps.conn(request), "app.removed", user=me, target=package, detail=str(version_code),
             ip=deps.client_ip(request))
    return RedirectResponse("/apps?notice=app.removed", status_code=303)
