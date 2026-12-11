"""Device-ID wallpapers: an instance-provided template plus the license number as text.

`data/branding/branding.json` (optional; without it images carry no wallpapers):

    {"v": 1, "font": "font.ttf",            # optional: Pillow's built-in font otherwise
     "home": {"template": "home.png", "text": "LVS · #{license}", "x": 640, "y": 573,
              "size": 12, "fill": [85, 85, 85], "tracking": 4, "align": "center"},
     "lock": {...same keys...}}

`y` is the text's vertical middle; `tracking` is extra space between letters in pixels.
"""
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

KINDS = ("home", "lock")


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
    x = x - total / 2 if align == "center" else x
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
