"""Wallpapers edited from the panel: templates and font uploaded, text placed with a preview."""
import io
import json

from PIL import Image, ImageFont

from citadel.imaging import wallpaper
from tests.conftest import client_for, csrf_of
from tests.test_auth import login
from tests.test_imaging import add_branding
from tests.test_roles import create_admin


def png(size=(1280, 800), color=(10, 10, 10), fmt="PNG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, format=fmt)
    return out.getvalue()


def post_file(c, url, data: bytes, name="pic.png", mime="image/png"):
    csrf = csrf_of(c.get("/images").text)
    return c.post(url, data={"csrf": csrf}, files={"file": (name, data, mime)})


def spec(cfg) -> dict:
    return json.loads((cfg.branding_dir / "branding.json").read_text())


def test_editor_from_nothing(cfg, owner_client):
    c = owner_client
    page = c.get("/images").text
    assert "Add a picture" in page and 'action="/branding/home/template"' in page

    # a JPEG becomes home.png, with the number placed where it usually goes
    r = post_file(c, "/branding/home/template", png(fmt="JPEG"), "home.jpg", "image/jpeg")
    assert r.headers["location"] == "/images?notice=branding.saved#branding"
    with Image.open(cfg.branding_dir / "home.png") as im:
        assert im.format == "PNG" and im.size == (1280, 800)
    s = spec(cfg)
    assert s["home"]["template"] == "home.png" and s["home"]["x"] == 640 and "{license}" in s["home"]["text"]
    assert "lock" not in s
    assert wallpaper.load(cfg.branding_dir) is not None             # what builds read

    # the preview takes settings that are not saved yet, and the license number
    r = c.get("/branding/home.png?license=7&text=Tablet+%23{license}&x=100&y=100&size=40&fill=%23ff0000&align=left")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(r.content)) as im:
        r_, g_, _ = (list(ch.tobytes()) for ch in im.convert("RGB").split())
        reds = sum(1 for r, g in zip(r_, g_) if r > 200 and g < 50)
    assert reds > 50
    assert spec(cfg)["home"]["text"] != "Tablet #{license}"
    assert c.get("/branding/home.png?x=99999").status_code == 422

    # saved
    csrf = csrf_of(c.get("/images").text)
    r = c.post("/branding/home/settings", data={"csrf": csrf, "text": "LVS #{license}", "x": "50", "y": "700",
                                                "size": "20", "tracking": "2.5", "fill": "#abcdef", "align": "right"})
    assert "notice=branding.saved" in r.headers["location"]
    h = spec(cfg)["home"]
    assert (h["x"], h["y"], h["size"], h["tracking"], h["fill"], h["align"]) == (50, 700, 20, 2.5, [171, 205, 239], "right")
    # checked
    for bad, err in (({"text": ""}, "text_invalid"), ({"x": "5000"}, "number_invalid"),
                     ({"fill": "red"}, "color_invalid"), ({"align": "up"}, "number_invalid")):
        form = {"csrf": csrf, "text": "a", "x": "1", "y": "1", "size": "12", "tracking": "0", "fill": "#000000",
                "align": "left", **bad}
        assert f"error=branding.{err}" in c.post("/branding/home/settings", data=form).headers["location"]
    assert spec(cfg)["home"]["text"] == "LVS #{license}"

    # not a picture
    r = post_file(c, "/branding/lock/template", b"not an image")
    assert "error=branding.template_invalid" in r.headers["location"] and "lock" not in spec(cfg)

    # a font, then back to the built-in one
    ttf = ImageFont.load_default(12).path.getvalue()
    r = post_file(c, "/branding/font", ttf, "brand.ttf", "font/ttf")
    assert "notice=branding.saved" in r.headers["location"]
    assert spec(cfg)["font"] == "font.ttf" and (cfg.branding_dir / "font.ttf").is_file()
    assert "error=branding.font_invalid" in post_file(c, "/branding/font", b"nope", "x.ttf").headers["location"]
    c.post("/branding/font/delete", data={"csrf": csrf})
    assert "font" not in spec(cfg) and not (cfg.branding_dir / "font.ttf").exists()

    # removed
    c.post("/branding/home/delete", data={"csrf": csrf})
    assert "home" not in spec(cfg) and not (cfg.branding_dir / "home.png").exists()
    logs = c.get("/logs").text
    assert "Wallpaper text changed" in logs and "Wallpaper removed" in logs


def test_replacing_a_template_keeps_the_text(cfg, owner_client):
    add_branding(cfg)                                     # 320 × 200, text at 10, 10
    post_file(owner_client, "/branding/home/template", png())
    h = spec(cfg)["home"]
    assert h["x"] == 10 and h["text"] == "#{license}"
    with Image.open(cfg.branding_dir / "home.png") as im:
        assert im.size == (1280, 800)


def test_admins_only_see_the_previews(app, cfg, owner_client):
    add_branding(cfg)
    temp = create_admin(owner_client)
    a = client_for(app)
    login(a, "alice", temp)
    page = a.get("/images").text
    assert "Only the Owner changes the wallpapers" in page
    assert "/branding/home.png?license=" in page and 'action="/branding/home/settings"' not in page
    assert a.get("/branding/home.png?license=3").status_code == 200
    csrf = csrf_of(page)
    assert a.post("/branding/home/settings", data={"csrf": csrf, "text": "x"}).status_code == 403
    assert a.post("/branding/home/template", data={"csrf": csrf},
                  files={"file": ("a.png", png(), "image/png")}).status_code == 403


def test_broken_branding_json_still_opens_the_editor(cfg, owner_client):
    cfg.branding_dir.mkdir(parents=True, exist_ok=True)
    (cfg.branding_dir / "branding.json").write_text("{not json")
    assert owner_client.get("/images").status_code == 200
    post_file(owner_client, "/branding/lock/template", png())
    assert spec(cfg)["lock"]["template"] == "lock.png"
