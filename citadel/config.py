"""Runtime configuration from environment variables."""
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    data_dir: Path
    port: int
    host: str              # listen address (the container listens on all interfaces)
    public_url: str        # initial value; the instance setting wins once set
    trusted_proxies: str   # passed to uvicorn's forwarded_allow_ips
    # apps whose native libraries are stored uncompressed and aligned in the APK (and that ask
    # not to extract them) get no extracted copy in lib/<isa>/: smaller images. Off until it is
    # proven on a tablet that such a preinstalled app still finds its libraries.
    embedded_native_libs: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / "db" / "citadel.sqlite3"

    @property
    def keys_dir(self) -> Path:
        return self.data_dir / "keys"

    @property
    def os_dir(self) -> Path:          # OS releases: os/<release>/release.json + partition images
        return self.data_dir / "os"

    @property
    def apps_dir(self) -> Path:        # APK catalogue: apps/<package>/<versionCode>.apk + .json
        return self.data_dir / "apps"

    @property
    def branding_dir(self) -> Path:    # optional wallpaper templates: branding/branding.json
        return self.data_dir / "branding"

    @property
    def builds_dir(self) -> Path:      # generated .lvsimg archives
        return self.data_dir / "builds"

    @property
    def staging_dir(self) -> Path:     # OS release packages while they upload or download
        return self.data_dir / "staging"


def load() -> Config:
    return Config(
        data_dir=Path(os.environ.get("CITADEL_DATA", "/data")),
        port=int(os.environ.get("CITADEL_PORT", "8000")),
        host=os.environ.get("CITADEL_HOST", "0.0.0.0"),
        public_url=os.environ.get("CITADEL_PUBLIC_URL", "").rstrip("/"),
        trusted_proxies=os.environ.get("CITADEL_TRUSTED_PROXIES", "*"),
        embedded_native_libs=os.environ.get("CITADEL_EMBEDDED_NATIVE_LIBS", "").lower() in ("1", "true", "yes"),
    )
