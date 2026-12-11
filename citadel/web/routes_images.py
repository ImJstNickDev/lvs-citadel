"""OS releases, image builds, `.lvsimg` downloads and the APK catalogue (Owner and Admins)."""
import hashlib
import json
import secrets

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from starlette.datastructures import UploadFile

from citadel import db, licenses
from citadel.imaging import builder, catalog, wallpaper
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


def _active(builds: list) -> bool:
    return any(b["row"]["state"] in ("queued", "running") for b in builds)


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
    return deps.render(request, "images/list.html", releases=rels, bases=bases, recent=recent, branding=spec,
                       branding_error=branding_error,
                       refresh=_active(recent) or any(_active(b) for b in bases.values()),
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


@router.get("/branding/{kind}.png")
async def branding_preview(request: Request, kind: str, license: int = 1):
    deps.user(request)
    cfg = _cfg(request)
    try:
        spec = wallpaper.load(cfg.branding_dir)
    except wallpaper.BrandingError:
        spec = None
    if spec is None or kind not in wallpaper.KINDS or kind not in spec or not 1 <= license <= 9999:
        raise HTTPException(status_code=404)
    return Response(wallpaper.render(cfg.branding_dir, spec, kind, license_id(license)), media_type="image/png",
                    headers={"Cache-Control": "private, max-age=60"})


# --- license builds --------------------------------------------------------------------

def license_context(request: Request, number: int) -> dict:
    """Context for the image card on the license page."""
    cfg = _cfg(request)
    latest = catalog.latest(catalog.apps(cfg.apps_dir))
    sentinel = latest.pop(catalog.SENTINEL, None)
    builds = _builds(request, "WHERE kind = 'license' AND license = ?", (number,), limit=10)
    last = builds[0]["row"] if builds else None
    chosen = {a.split(":", 1)[0] for a in json.loads(last["apps"])} if last else set(latest)
    return {"img_releases": [r for r in catalog.releases(cfg.os_dir) if not r.problem],
            "img_apps": sorted(latest.values(), key=lambda a: a.package), "img_sentinel": sentinel,
            "img_builds": builds, "img_chosen": chosen, "refresh": _active(builds)}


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


# --- apps ------------------------------------------------------------------------------

@router.get("/apps")
async def apps_page(request: Request):
    deps.user(request)
    return deps.render(request, "apps/list.html", apps=catalog.apps(_cfg(request).apps_dir),
                       sentinel=catalog.SENTINEL, notice=request.query_params.get("notice"),
                       error=request.query_params.get("error"))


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
