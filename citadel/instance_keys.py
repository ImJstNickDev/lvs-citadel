"""The instance key (Ed25519): signs licenses, states and commands for the devices."""
import hashlib
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

KEY_FILE = "instance-ed25519.pem"


def key_path(keys_dir: Path) -> Path:
    return keys_dir / KEY_FILE


def ensure_key(keys_dir: Path) -> Path:
    """Create the instance key once. Never overwrites an existing key."""
    keys_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(keys_dir, 0o700)
    path = key_path(keys_dir)
    if path.exists():
        return path
    pem = Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    return path


def load_private(keys_dir: Path) -> Ed25519PrivateKey:
    return serialization.load_pem_private_key(key_path(keys_dir).read_bytes(), password=None)


def public_raw(keys_dir: Path) -> bytes:
    return load_private(keys_dir).public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def fingerprint(keys_dir: Path) -> str | None:
    if not key_path(keys_dir).exists():
        return None
    return hashlib.sha256(public_raw(keys_dir)).hexdigest()
