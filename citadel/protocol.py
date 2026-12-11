"""Device protocol helpers: encodings, license QR codes, request signatures. See docs/protocol.md."""
import base64
import hashlib
import hmac
import re
import secrets

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

QR_PREFIX = "LVS1"
SECRET_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # Crockford-like: no 0/O, 1/I
SECRET_LEN = 26                                          # 130 bits
LICENSE_MAX = 9999
_QR_RE = re.compile(r"^LVS1:(\d{4}):([A-Z2-9]{26})$")


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def license_id(number: int) -> str:
    return f"{number:04d}"


def new_activation_secret() -> str:
    return "".join(secrets.choice(SECRET_ALPHABET) for _ in range(SECRET_LEN))


def qr_text(number: int, secret: str) -> str:
    """Upper-case alphanumerics and ':' only, so the QR uses the compact alphanumeric mode."""
    return f"{QR_PREFIX}:{license_id(number)}:{secret}"


def parse_qr(text: str) -> tuple[int, str] | None:
    m = _QR_RE.match(text.strip().upper())
    return (int(m.group(1)), m.group(2)) if m else None


def format_secret(secret: str) -> str:
    """For typing by hand: groups of four."""
    return " ".join(secret[i:i + 4] for i in range(0, len(secret), 4))


def normalize_secret(text: str) -> str:
    return "".join(c for c in text.upper() if c.isalnum())


def unlock_code(unlock_secret: bytes, license: str, seq: int) -> str:
    """Offline unlock code for the state `seq`: 12 characters (60 bits) of an HMAC with the
    device's unlock secret. Sentinel computes the same and accepts it once (seq only grows)."""
    mac = hmac.new(unlock_secret, f"LVS-unlock:{license}:{seq}".encode(), hashlib.sha256).digest()
    bits = int.from_bytes(mac[:8], "big") >> 4                     # 60 bits
    return "".join(SECRET_ALPHABET[(bits >> (5 * i)) & 31] for i in reversed(range(12)))


def signing_string(method: str, path: str, license: str, seq: int, body: bytes) -> bytes:
    return "\n".join(["LVS1", method.upper(), path, license, str(seq), hashlib.sha256(body).hexdigest()]).encode()


def load_device_key(spki_der: bytes) -> ec.EllipticCurvePublicKey | None:
    try:
        key = serialization.load_der_public_key(spki_der)
    except ValueError:
        return None
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        return None
    return key


def verify(key: ec.EllipticCurvePublicKey, message: bytes, signature: bytes) -> bool:
    try:
        key.verify(signature, message, ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False
