"""Global search (Ctrl+K): tablets and licenses, labels, apps, users and the pages and actions
of Citadel, in one list for the palette in base.html (static/palette.js)."""
import json
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from citadel import fleet, licenses
from citadel.i18n import translator
from citadel.imaging import catalog
from citadel.protocol import license_id
from citadel.web import deps

router = APIRouter()
LIMIT = 8

# (url, title key, icon, extra words to match, owner only)
PAGES = (
    ("/", "nav.dashboard", "dashboard", "home overview panoramica", False),
    ("/devices", "nav.devices", "tablet", "tablets devices dispositivi", False),
    ("/licenses", "nav.licenses", "key", "licenses licenze", False),
    ("/images", "nav.images", "layers", "images builds immagini os", False),
    ("/apps", "nav.apps", "package", "apps catalogue catalogo apk", False),
    ("/logs", "nav.audit", "log", "log audit registro attività", False),
    ("/account", "account.title", "user", "account password passkey totp", False),
    ("/admin/users", "admin.users", "shield", "users utenti admin", True),
    ("/admin/instance", "admin.instance", "settings", "instance istanza url retention", True),
    ("/admin/backup", "backup.title", "archive", "backup restore ripristino", True),
)
ACTIONS = (
    ("/licenses?new=1", "search.new_license", "plus", "new license nuova licenza crea create", False),
    ("/account#sessions", "account.sessions", "shield", "sessions sessioni sign out esci", False),
    ("/account#passkeys", "account.passkey_add", "key", "passkey", False),
    ("/admin/backup", "search.backup_now", "archive", "backup now adesso", True),
)


def _match(q: str, *texts) -> bool:
    hay = " ".join(str(t) for t in texts if t).lower()
    return all(w in hay for w in q.lower().split())


@router.get("/search")
async def search(request: Request):
    u = deps.user(request)
    t = translator(deps.locale(request))
    c = deps.conn(request)
    q = " ".join((request.query_params.get("q") or "").split())[:100]
    owner = u["role"] == "owner"
    groups = []

    # tablets and licenses: number ("7", "0007"), label, notes, model, serial, labels
    tags = fleet.tags_by_license(c)
    every = licenses.interval(c)
    if q:
        rows = c.execute("SELECT * FROM licenses ORDER BY last_seen IS NULL, last_seen DESC, number").fetchall()
    else:
        rows = c.execute("SELECT * FROM licenses WHERE activated_at IS NOT NULL ORDER BY last_seen DESC LIMIT 5").fetchall()
    digits = (q.lstrip("0") or "0") if q.isdigit() else None
    found = []
    for r in rows:
        info = json.loads(r["device_info"]) if r["device_info"] else {}
        names = " ".join(x["name"] for x in tags.get(r["number"], []))
        exact = digits is not None and str(r["number"]) == digits
        if q and not exact and not _match(q, license_id(r["number"]), r["label"], r["notes"], info.get("model"),
                                          info.get("serial"), names):
            continue
        state = ("revoked" if r["state"] == "revoked" else
                 ("online" if licenses.is_online(r, every) else "offline") if r["activated_at"] else "pending")
        found.append((not exact, {
            "title": license_id(r["number"]), "label": r["label"] or "", "url": f"/licenses/{r['number']}",
            "sub": " · ".join(x for x in (info.get("model"), info.get("serial"), names) if x),
            "icon": "tablet" if r["activated_at"] else "key", "state": state,
            "badge": t({"online": "device.online", "offline": "device.offline", "revoked": "license.state_revoked",
                        "pending": "search.not_activated"}[state])}))
    found.sort(key=lambda x: x[0])
    if found:
        groups.append({"key": "tablets", "title": t("search.tablets") if q else t("search.recent_tablets"),
                       "items": [f for _, f in found[:LIMIT]]})

    if q:
        tg = [{"title": x["name"], "url": f"/devices#tag-{x['id']}", "icon": "tag", "color": x["color"],
               "sub": t("tags.used_n", n=x["n"])} for x in fleet.tags(c) if _match(q, x["name"])]
        if tg:
            groups.append({"key": "tags", "title": t("tags.title"), "items": tg[:5]})
        apps = [a for a in catalog.latest(catalog.apps(request.app.state.cfg.apps_dir)).values() if _match(q, a.package)]
        if apps:
            groups.append({"key": "apps", "title": t("nav.apps"), "items": [
                {"title": a.package, "sub": a.version_name or str(a.version_code), "url": "/apps", "icon": "package"}
                for a in apps[:5]]})
        if owner:
            us = [x for x in c.execute("SELECT username, role FROM users ORDER BY username") if _match(q, x["username"])]
            if us:
                groups.append({"key": "users", "title": t("admin.users"), "items": [
                    {"title": x["username"], "sub": t("role." + x["role"]), "url": "/admin/users", "icon": "user"}
                    for x in us[:5]]})

    def entries(table):
        return [{"title": t(key), "url": url, "icon": ic} for url, key, ic, words, own in table
                if (owner or not own) and (not q or _match(q, t(key), words))]
    acts = entries(ACTIONS)
    if q:
        acts.append({"title": t("search.in_log", q=q), "url": f"/logs?q={quote(q)}", "icon": "search"})
    if acts:
        groups.append({"key": "actions", "title": t("search.actions"), "items": acts[:6]})
    pages = entries(PAGES)
    if pages:
        groups.append({"key": "pages", "title": t("search.pages"), "items": pages})
    return JSONResponse({"q": q, "groups": groups}, headers={"Cache-Control": "no-store"})
