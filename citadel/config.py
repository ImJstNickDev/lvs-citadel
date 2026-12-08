"""Runtime configuration from environment variables."""
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    data_dir: Path
    port: int
    public_url: str        # initial value; the instance setting wins once set
    trusted_proxies: str   # passed to uvicorn's forwarded_allow_ips

    @property
    def db_path(self) -> Path:
        return self.data_dir / "db" / "citadel.sqlite3"

    @property
    def keys_dir(self) -> Path:
        return self.data_dir / "keys"


def load() -> Config:
    return Config(
        data_dir=Path(os.environ.get("CITADEL_DATA", "/data")),
        port=int(os.environ.get("CITADEL_PORT", "8000")),
        public_url=os.environ.get("CITADEL_PUBLIC_URL", "").rstrip("/"),
        trusted_proxies=os.environ.get("CITADEL_TRUSTED_PROXIES", "*"),
    )
