"""Background worker. Image builds arrive in a later milestone; for now it only idles."""
import logging
import signal
import threading

from citadel import db
from citadel.config import Config

log = logging.getLogger("citadel.worker")


def run(cfg: Config) -> None:
    db.migrate(cfg.db_path)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.info("worker started (no jobs yet)")
    while not stop.wait(60):
        pass
    log.info("worker stopped")
