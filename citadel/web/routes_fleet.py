"""The Tablets page: labels, filters, selection and actions sent to several tablets at once
(see fleet.py), and the page that follows an action tablet by tablet."""
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from citadel import commands, db, fleet, i18n, licenses, live
from citadel.commands import Invalid
from citadel.imaging import catalog
from citadel.protocol import license_id
from citadel.web import deps
from citadel.web.routes_licenses import _list_rows, _timezones

router = APIRouter()


def _back(where: str, *, error: str | None = None, notice: str | None = None) -> RedirectResponse:
    target = deps.safe_next(where)
    sep = "&" if "?" in target else "?"
    if error:
        target += f"{sep}error={quote(error)}"
    elif notice:
        target += f"{sep}notice={quote(notice)}"
    return RedirectResponse(target, status_code=303)


@router.get("/devices")
async def device_list(request: Request):
    deps.user(request)
    c = deps.conn(request)
    items = _list_rows(request, "WHERE activated_at IS NOT NULL")
    by_license = fleet.tags_by_license(c)
    for i in items:
        i["tags"] = by_license.get(i["row"]["number"], [])
    apps = sorted(catalog.latest(catalog.apps(request.app.state.cfg.apps_dir)).values(), key=lambda a: a.package)
    return deps.render(request, "devices/list.html", items=items, online_count=sum(1 for i in items if i["online"]),
                       tags=fleet.tags(c), colors=fleet.COLORS, batches=fleet.recent(c), apps=apps,
                       timezones=_timezones(), screen_timeouts=commands.SCREEN_TIMEOUTS,
                       kiosk_modes=licenses.KIOSK_MODES, maint_minutes=licenses.MAINT_MINUTES,
                       notice=_known(request.query_params.get("notice")), error=_known(request.query_params.get("error")))


def _known(key: str | None) -> str | None:
    return key if key and i18n.known(key) else None


@router.post("/devices/action")
async def fleet_action(request: Request):
    """One action for the selected tablets ("n", repeated): checked once, then queued for each
    the way its own page does it, with the usual audit entries plus one for the batch."""
    me = deps.user(request)
    data = await deps.form_multi(request)
    c = deps.conn(request)
    kind = str(data.get("kind") or "")
    try:
        numbers = fleet.numbers_of(data.getlist("n"))
        args, app = fleet.prepare(request.app.state.cfg.apps_dir, kind, data)
    except Invalid as e:
        return _back("/devices", error=str(e))
    bid, done = fleet.run(c, kind, args, app, numbers, me)
    _announce(request, kind, args, bid, done)
    return RedirectResponse(f"/devices/actions/{bid}", status_code=303)


def _announce(request: Request, kind: str, args: dict, bid: int, done: list[dict]) -> None:
    """The audit entries of a batch (one per tablet and one for the batch) and the wake-ups."""
    me, c, ip = deps.user(request), deps.conn(request), deps.client_ip(request)
    note = f"(#{bid})"
    for d in done:
        if d["skipped"]:
            continue
        n = d["number"]
        if kind in fleet.COMMAND_ACTIONS:
            a = {"ref": args["ref"]} if kind == "app_install" else args
            db.audit(c, "license.command", user=me, target=license_id(n),
                     detail=f"#{d['command']} {kind} {commands.summary(kind, a)} {note}".strip(), ip=ip)
            live.notify(n, "commands")
        elif kind == "kiosk":
            db.audit(c, "license.kiosk_set", user=me, target=license_id(n), detail=f"{fleet.summary(kind, args)} {note}", ip=ip)
        else:
            db.audit(c, "license.maintenance_started" if args["minutes"] else "license.maintenance_ended", user=me,
                     target=license_id(n), detail=f"{fleet.summary(kind, args)} {note}", ip=ip)
        live.wake(n)
    sent = sum(1 for d in done if not d["skipped"])
    db.audit(c, "fleet.action", user=me, target=f"#{bid}", detail=f"{kind} {fleet.summary(kind, args)} → {sent}/{len(done)}", ip=ip)


@router.post("/apps/update")
async def apps_update(request: Request):
    """Updates the tablets that run an older version of an app ("package", repeated; none: every
    app) to the catalogue's newest, one action per app."""
    me = deps.user(request)
    data = await deps.form_multi(request)
    c = deps.conn(request)
    cfg = request.app.state.cfg
    packages = [str(p) for p in data.getlist("package")] or None
    batches = []
    for pkg, tabs in fleet.app_versions(c, cfg.apps_dir)["outdated"].items():
        if packages is not None and pkg not in packages:
            continue
        app = catalog.latest([a for a in catalog.apps(cfg.apps_dir) if a.package == pkg])[pkg]
        args = {"ref": app.ref}
        bid, done = fleet.run(c, "app_install", args, app, [t["number"] for t in tabs], me)
        _announce(request, "app_install", args, bid, done)
        batches.append(bid)
    if not batches:
        return _back("/apps#versions", notice="app.nothing_to_update")
    if len(batches) == 1:
        return RedirectResponse(f"/devices/actions/{batches[0]}", status_code=303)
    return _back(f"/apps?batches={','.join(map(str, batches))}#versions", notice="app.updates_sent")


@router.get("/devices/actions/{bid}")
async def fleet_batch(request: Request, bid: int):
    deps.user(request)
    p = fleet.progress(deps.conn(request), bid)
    if p is None:
        raise HTTPException(status_code=404)
    return deps.render(request, "devices/action.html", b=p)


@router.get("/devices/actions/{bid}/state")
async def fleet_batch_json(request: Request, bid: int):
    deps.user(request)
    p = fleet.progress(deps.conn(request), bid)
    if p is None:
        raise HTTPException(status_code=404)
    return JSONResponse(p)


# --- labels ---------------------------------------------------------------------------------

@router.post("/tags")
async def tag_create(request: Request):
    me = deps.user(request)
    data = await deps.form(request)
    c = deps.conn(request)
    back = data.get("next") or "/devices"
    try:
        tid = fleet.create_tag(c, data.get("name"), data.get("color"))
    except Invalid as e:
        return _back(back, error=str(e))
    name = fleet.tag_name(c, tid)
    numbers = [int(n) for n in str(data.get("apply") or "").split(",") if n.isdigit()]
    if numbers:                                  # created from the selection: put on it at once
        fleet.change_tags(c, numbers, [tid], [])
    db.audit(c, "fleet.tag_created", user=me, target=name, detail=", ".join(license_id(n) for n in numbers) or None,
             ip=deps.client_ip(request))
    return _back(back, notice="tags.created")


@router.post("/tags/{tag_id}")
async def tag_update(request: Request, tag_id: int):
    me = deps.user(request)
    data = await deps.form(request)
    c = deps.conn(request)
    old = fleet.tag_name(c, tag_id)
    if old is None:
        raise HTTPException(status_code=404)
    try:
        fleet.update_tag(c, tag_id, data.get("name"), data.get("color"))
    except Invalid as e:
        return _back("/devices", error=str(e))
    db.audit(c, "fleet.tag_changed", user=me, target=old, detail=fleet.tag_name(c, tag_id), ip=deps.client_ip(request))
    return _back("/devices", notice="tags.saved")


@router.post("/tags/{tag_id}/delete")
async def tag_delete(request: Request, tag_id: int):
    me = deps.user(request)
    await deps.form(request)
    c = deps.conn(request)
    name = fleet.tag_name(c, tag_id)
    if name is None:
        raise HTTPException(status_code=404)
    fleet.delete_tag(c, tag_id)
    db.audit(c, "fleet.tag_deleted", user=me, target=name, ip=deps.client_ip(request))
    return _back("/devices", notice="tags.deleted")


@router.post("/devices/tags")
async def fleet_tags(request: Request):
    """Labels added to and removed from the selected tablets."""
    me = deps.user(request)
    data = await deps.form_multi(request)
    c = deps.conn(request)
    try:
        numbers = fleet.numbers_of(data.getlist("n"))
    except Invalid as e:
        return _back("/devices", error=str(e))
    add, remove = fleet.change_tags(c, numbers, data.getlist("add"), data.getlist("remove"))
    if add or remove:
        names = {t["id"]: t["name"] for t in fleet.tags(c)}
        detail = " ".join([f"+{names[t]}" for t in add] + [f"−{names[t]}" for t in remove])
        db.audit(c, "fleet.tags_changed", user=me, target=", ".join(license_id(n) for n in numbers[:20]) +
                 (f" (+{len(numbers) - 20})" if len(numbers) > 20 else ""), detail=detail, ip=deps.client_ip(request))
    return _back("/devices", notice="tags.applied")


@router.post("/licenses/{number}/tags")
async def license_tags(request: Request, number: int):
    me = deps.user(request)
    data = await deps.form_multi(request)
    c = deps.conn(request)
    if licenses.get(c, number) is None:
        raise HTTPException(status_code=404)
    keep = fleet.set_tags(c, number, data.getlist("tag"))
    names = {t["id"]: t["name"] for t in fleet.tags(c)}
    db.audit(c, "license.tags_set", user=me, target=license_id(number), detail=", ".join(names[t] for t in keep) or "—",
             ip=deps.client_ip(request))
    return RedirectResponse(f"/licenses/{number}?notice=tags.saved", status_code=303)
