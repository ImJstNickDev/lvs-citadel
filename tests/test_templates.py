from pathlib import Path

TEMPLATES = Path(__file__).parent.parent / "citadel" / "web" / "templates"


def test_no_inline_styles_or_scripts():
    """The CSP allows only same-origin styles and scripts: inline ones would be silently ignored."""
    for path in TEMPLATES.rglob("*.html"):
        text = path.read_text()
        assert 'style="' not in text, path
        assert "<script>" not in text and "onclick=" not in text, path


def test_known_errors_are_translated():
    from citadel.i18n import known_error, translator
    it, en = translator("it"), translator("en")
    assert known_error("a stackshot is already running (#12)", it) == "C'è già uno stackshot in corso (#12)"
    assert known_error("java.lang.IllegalStateException: Wi-Fi is off", it) == "Il Wi-Fi è spento"
    assert known_error("network not saved: Office", en) == "Network not saved on the tablet: Office"
    assert known_error("something new", it) == "something new" and known_error(None, it) is None
