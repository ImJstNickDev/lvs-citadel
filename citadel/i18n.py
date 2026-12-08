"""Tiny JSON-based translations (English and Italian)."""
import json
from functools import lru_cache
from pathlib import Path

LANGS = {"en": "English", "it": "Italiano"}
DEFAULT = "en"
_DIR = Path(__file__).parent / "locales"


@lru_cache
def _catalog(lang: str) -> dict:
    return json.loads((_DIR / f"{lang}.json").read_text(encoding="utf-8"))


def translator(lang: str):
    cat, fallback = _catalog(lang), _catalog(DEFAULT)

    def t(key: str, **kw) -> str:
        text = cat.get(key) or fallback.get(key) or key
        return text.format(**kw) if kw else text
    return t


def known(key: str) -> bool:
    return key in _catalog(DEFAULT)


def pick_locale(preferred: str | None, accept_language: str | None) -> str:
    if preferred in LANGS:
        return preferred
    for part in (accept_language or "").split(","):
        code = part.split(";")[0].strip().lower()[:2]
        if code in LANGS:
            return code
    return DEFAULT
