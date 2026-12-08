"""Licenses and devices (Owner and Admins). One license = one device."""
import json

import segno
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from citadel import db, licenses
from citadel.protocol import LICENSE_MAX, format_secret, license_id, qr_text
from citadel.web import deps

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
    ctx.setdefault("form_values", {"number": licenses.next_number(c) or "", "label": "", "notes": ""})
    return deps.render(request, "licenses/list.html", status=status, items=_list_rows(request),
                       max_number=LICENSE_MAX, **ctx)


@router.post("/licenses")
async def license_create(request: Request):
    me = deps.user(request)
    data = await deps.form(request)
    c = deps.conn(request)
    label = (data.get("label") or "").strip()
    notes = (data.get("notes") or "").strip()
    raw = (data.get("number") or "").strip()
    values = {"number": raw, "label": label, "notes": notes}
    number = int(raw) if raw.isdigit() else licenses.next_number(c) if not raw else None
    if number is None or not 1 <= number <= LICENSE_MAX:
        return _licenses_page(request, 400, error="license.number_invalid", form_values=values)
    if len(label) > licenses.LABEL_MAX or len(notes) > licenses.NOTES_MAX:
        return _licenses_page(request, 400, error="license.too_long", form_values=values)
    if licenses.get(c, number):
        return _licenses_page(request, 400, error="license.number_taken", form_values=values)
    licenses.create(c, number, label, notes, me["username"])
    db.audit(c, "license.created", user=me, target=license_id(number), detail=label or None, ip=deps.client_ip(request))
    return RedirectResponse(f"/licenses/{number}", status_code=303)


@router.get("/licenses/{number}")
async def license_detail(request: Request, number: int):
    deps.user(request)
    row = _row(request, number)
    c = deps.conn(request)
    history = c.execute("SELECT * FROM audit WHERE target = ? AND (action LIKE 'license.%' OR action LIKE 'device.%') "
                        "ORDER BY id DESC LIMIT 20", (license_id(number),)).fetchall()
    return deps.render(request, "licenses/detail.html", lic=row, id=license_id(number),
                       online=licenses.is_online(row, licenses.interval(c)),
                       st=licenses.status(row), info=licenses.device_info(row),
                       qr=_qr_svg(row), code=format_secret(row["activation_secret"] or ""),
                       history=history, notice=request.query_params.get("notice"))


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


@router.post("/licenses/{number}/delete")
async def license_delete(request: Request, number: int):
    me = deps.user(request)
    await deps.form(request)
    row = _row(request, number)
    if row["activated_at"]:
        raise HTTPException(status_code=403)          # activated licenses are revoked, not deleted (M4)
    c = deps.conn(request)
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


@router.get("/devices")
async def device_list(request: Request):
    deps.user(request)
    items = _list_rows(request, "WHERE activated_at IS NOT NULL")
    return deps.render(request, "devices/list.html", items=items,
                       online_count=sum(1 for i in items if i["online"]))
