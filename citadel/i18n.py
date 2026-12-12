"""Tiny JSON-based translations (English and Italian)."""
import json
import re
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


# Errors written in English by LVS Sentinel, LVS Logs or Citadel itself and shown to people
# (command history, builds): the known ones are translated, anything else is shown as it is.
_ERRORS = [(re.compile(p), k) for p, k in (
    (r"^sent again as #(?P<n>\d+): the tablet had already run higher command numbers$", "err.resent"),
    (r"^a stackshot is already running \(#(?P<n>\d+)\)$", "err.stackshot_running"),
    (r"^interrupted: Sentinel restarted (while running it|during the stackshot)$", "err.interrupted"),
    (r"^rolled back: the tablet did not reach Citadel within 10 minutes", "err.wifi_rolled_back"),
    (r"it is the network in use and no other saved network is in range", "err.wifi_in_use"),
    (r"Wi-Fi is off$", "err.wifi_off"),
    (r"network not saved: (?P<ssid>.+)$", "err.wifi_not_saved"),
    (r"password: 8 to 63 characters$", "err.wifi_password"),
    (r"Android refused the change$", "err.android_refused"),
    (r"LVS Logs is not installed$", "err.logs_missing"),
    (r"LVS Logs (?P<v>[\d.]+) or later is needed$", "err.logs_old"),
    (r"no answer from LVS Logs$", "err.logs_silent"),
    (r"not enough space on the tablet$", "err.no_space"),
    (r"^interrupted \(worker restarted\)$", "err.build_interrupted"),
    (r"^closed release with a local Citadel URL \((?P<url>[^)]*)\)", "err.build_local_url"),
)]


def known_error(text, tr) -> str:
    """A known error in the user's language; any other text unchanged."""
    if not text:
        return text
    for rx, key in _ERRORS:
        m = rx.search(str(text))
        if m:
            return tr(key, **m.groupdict())
    return text
