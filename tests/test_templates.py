from pathlib import Path

TEMPLATES = Path(__file__).parent.parent / "citadel" / "web" / "templates"


def test_no_inline_styles_or_scripts():
    """The CSP allows only same-origin styles and scripts: inline ones would be silently ignored."""
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text()
        assert 'style="' not in text, path
        assert "<script>" not in text and "onclick=" not in text, path
