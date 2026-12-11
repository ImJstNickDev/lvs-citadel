"""The instance key (ECDSA P-256): signs licenses, states and commands for the devices.

P-256 rather than Ed25519 because Android 14 has no Ed25519 provider (checked on the
TB-8505F: `NoSuchAlgorithmException`), while `SHA256withECDSA` is available everywhere.
"""
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from citadel.protocol import b64u

KEY_FILE = "instance-p256.pem"


def key_path(keys_dir: Path) -> Path:
    return keys_dir / KEY_FILE


def ensure_key(keys_dir: Path) -> Path:
    """Create the instance key once. Never overwrites an existing key."""
    keys_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(keys_dir, 0o700)
    path = key_path(keys_dir)
    if path.exists():
        return path
    pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    return path


@lru_cache(maxsize=4)
def _load(path: str, mtime: float) -> ec.EllipticCurvePrivateKey:
    return serialization.load_pem_private_key(Path(path).read_bytes(), password=None)


def load_private(keys_dir: Path) -> ec.EllipticCurvePrivateKey:
    path = key_path(keys_dir)
    return _load(str(path), path.stat().st_mtime)


def public_spki(keys_dir: Path) -> bytes:
    return load_private(keys_dir).public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def fingerprint(keys_dir: Path) -> str | None:
    if not key_path(keys_dir).exists():
        return None
    return hashlib.sha256(public_spki(keys_dir)).hexdigest()


def sign(keys_dir: Path, payload: dict) -> dict:
    """Signed envelope: {"p": base64url(JSON payload), "s": base64url(DER ECDSA-SHA256 signature)}."""
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    sig = load_private(keys_dir).sign(raw, ec.ECDSA(hashes.SHA256()))
    return {"p": b64u(raw), "s": b64u(sig)}


def clear_cache() -> None:
    """After a restore put another key in place."""
    _load.cache_clear()
