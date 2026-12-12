"""Device-ID wallpapers: an instance-provided template plus the license number as text.

`data/branding/branding.json` (optional; without it images carry no wallpapers):

    {"v": 1, "font": "font.ttf",            # optional: Pillow's built-in font otherwise
     "home": {"template": "home.png", "text": "LVS · #{license}", "x": 640, "y": 573,
              "size": 12, "fill": [85, 85, 85], "tracking": 4, "align": "center"},
     "lock": {...same keys...}}

`y` is the text's vertical middle; `tracking` is extra space between letters in pixels.
Since 0.5 it is edited from Images → Wallpapers (templates and font uploaded, text placed on a
live preview); writing the files by hand still works.
"""
import io
import json
import os
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

KINDS = ("home", "lock")
ALIGNS = ("left", "center", "right")
MAX_TEMPLATE = 12 * 2**20
MAX_FONT = 8 * 2**20
SCREEN = (1280, 800)               # the reference tablet, landscape
FONT_NAMES = ("font.ttf", "font.otf")
FILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class BrandingError(ValueError):
    pass


def load(branding_dir: Path) -> dict | None:
    f = branding_dir / "branding.json"
    if not f.is_file():
        return None
    try:
        spec = json.loads(f.read_text())
        for kind in KINDS:
            if kind in spec:
                layer = spec[kind]
                for key in ("template", "text", "x", "y", "size"):
                    if key not in layer:
                        raise BrandingError(f"branding.json: {kind}.{key} missing")
                if not (branding_dir / layer["template"]).is_file():
                    raise BrandingError(f"branding: {layer['template']} not found")
        if spec.get("font") and not (branding_dir / spec["font"]).is_file():
            raise BrandingError("branding: font not found")
    except (json.JSONDecodeError, TypeError, AttributeError) as e:
        raise BrandingError(f"branding.json: {e}") from e
    return spec


def _spaced(draw: ImageDraw.ImageDraw, x: float, y: float, text: str, font, fill, tracking: float, align: str) -> None:
    widths = [draw.textlength(c, font=font) for c in text]
    total = sum(widths) + tracking * (len(text) - 1)
    x = x - total / 2 if align == "center" else x - total if align == "right" else x
    for c, w in zip(text, widths):
        draw.text((x, y), c, font=font, fill=fill, anchor="lm")
        x += w + tracking


def render(branding_dir: Path, spec: dict, kind: str, license_id: str) -> bytes:
    layer = spec[kind]
    img = Image.open(branding_dir / layer["template"]).convert("RGB")
    size = int(layer["size"])
    font = ImageFont.truetype(str(branding_dir / spec["font"]), size) if spec.get("font") else ImageFont.load_default(size)
    _spaced(ImageDraw.Draw(img), float(layer["x"]), float(layer["y"]), layer["text"].replace("{license}", license_id),
            font, tuple(layer.get("fill", (255, 255, 255))), float(layer.get("tracking", 0)), layer.get("align", "left"))
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


# --- editing from the panel ---------------------------------------------------------------

_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{6})$")


def default_layer(kind: str, size: tuple[int, int] = SCREEN) -> dict:
    """Where the number goes on a new template: centred low on Home, bottom left when locked."""
    w, h = size
    if kind == "home":
        return {"template": "home.png", "text": "LVS · #{license}", "x": w // 2, "y": int(h * 0.72),
                "size": max(10, h // 60), "fill": [200, 200, 200], "tracking": 3, "align": "center"}
    return {"template": "lock.png", "text": "LVS · #{license}", "x": w // 22, "y": int(h * 0.9),
            "size": max(10, h // 66), "fill": [200, 200, 200], "tracking": 3, "align": "left"}


def layer_from_form(form: dict, base: dict, size: tuple[int, int]) -> dict:
    """The text settings of a layer from a form (or a preview's query), checked; raises
    BrandingError with an i18n key."""
    out = dict(base)
    text = str(form.get("text", base.get("text", ""))).strip()
    if not 1 <= len(text) <= 80 or any(ord(c) < 32 for c in text):
        raise BrandingError("branding.text_invalid")
    out["text"] = text
    w, h = size
    try:
        x, y = int(float(form.get("x", base["x"]))), int(float(form.get("y", base["y"])))
        fsize, tracking = int(float(form.get("size", base["size"]))), float(form.get("tracking", base.get("tracking", 0)))
    except (TypeError, ValueError, KeyError):
        raise BrandingError("branding.number_invalid") from None
    if not (0 <= x <= w and 0 <= y <= h and 6 <= fsize <= 200 and -5 <= tracking <= 40):
        raise BrandingError("branding.number_invalid")
    out.update(x=x, y=y, size=fsize, tracking=round(tracking, 1))
    color = str(form.get("fill", "")) or hex_color(base.get("fill"))
    m = _COLOR_RE.match(color)
    if not m:
        raise BrandingError("branding.color_invalid")
    out["fill"] = [int(m.group(1)[i:i + 2], 16) for i in (0, 2, 4)]
    align = str(form.get("align", base.get("align", "left")))
    if align not in ALIGNS:
        raise BrandingError("branding.number_invalid")
    out["align"] = align
    return out


def hex_color(fill) -> str:
    r, g, b = (int(v) for v in (fill or (255, 255, 255))[:3])
    return f"#{r:02x}{g:02x}{b:02x}"


def template_size(branding_dir: Path, layer: dict) -> tuple[int, int]:
    with Image.open(branding_dir / layer["template"]) as im:
        return im.size


def read_spec(branding_dir: Path) -> dict:
    """branding.json as it is, or a new one: never raises (the page must open to fix it)."""
    try:
        spec = json.loads((branding_dir / "branding.json").read_text())
        return spec if isinstance(spec, dict) else {"v": 1}
    except (OSError, ValueError):
        return {"v": 1}


def write_spec(branding_dir: Path, spec: dict) -> None:
    branding_dir.mkdir(parents=True, exist_ok=True)
    tmp = branding_dir / "branding.json.tmp"
    tmp.write_text(json.dumps(spec, indent=1, ensure_ascii=False) + "\n")
    os.replace(tmp, branding_dir / "branding.json")


def save_template(branding_dir: Path, kind: str, data: bytes) -> tuple[int, int]:
    """Decodes an uploaded picture and keeps it as <kind>.png (re-encoded: nothing else of the
    upload survives). Returns its size."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            if im.width * im.height > 40_000_000:
                raise BrandingError("branding.template_invalid")
            img = im.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise BrandingError("branding.template_invalid") from None
    branding_dir.mkdir(parents=True, exist_ok=True)
    tmp = branding_dir / f".{kind}.png.tmp"
    img.save(tmp, format="PNG", optimize=True)
    os.replace(tmp, branding_dir / f"{kind}.png")
    return img.size


def save_font(branding_dir: Path, data: bytes) -> str:
    """Keeps an uploaded TrueType/OpenType font if Pillow can draw with it."""
    name = "font.otf" if data[:4] == b"OTTO" else "font.ttf"
    try:
        ImageFont.truetype(io.BytesIO(data), 12)
    except (OSError, ValueError):
        raise BrandingError("branding.font_invalid") from None
    branding_dir.mkdir(parents=True, exist_ok=True)
    tmp = branding_dir / f".{name}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, branding_dir / name)
    for other in FONT_NAMES:
        if other != name:
            (branding_dir / other).unlink(missing_ok=True)
    return name


def render_layer(branding_dir: Path, spec: dict, layer: dict, license_id: str) -> bytes:
    """A preview with settings not saved yet."""
    return render(branding_dir, {**spec, "_preview": layer}, "_preview", license_id)
