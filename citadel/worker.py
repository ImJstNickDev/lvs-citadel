"""Background jobs: queued image builds, one at a time (design §9), and the nightly backup.

Since 0.4 they run in a thread of `citadel web`: one container, one process. `citadel worker`
is kept only so that older compose files keep starting; it idles and says so.
"""
import logging
import os
import signal
import threading
import time

from citadel import alerts, backup, db, readiness
from citadel.config import Config
from citadel.imaging import builder, importer

log = logging.getLogger("citadel.worker")
POLL_SECONDS = 2
STALL_SECONDS = 120       # no loop for this long, and no build running: the worker is stuck


class Worker:
    """The job loop, with what /healthz and the Instance page show about it."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.started = 0.0
        self.beat = 0.0                   # time.time() of the last loop
        self.building: int | None = None  # id of the build running now
        self.build_since = 0.0
        self.progress = None              # builder.Progress of the build or import running now
        self.importing: int | None = None # id of the release import running now

    # ---- lifecycle ----
    def start(self) -> "Worker":
        self.thread = threading.Thread(target=self._run_guarded, name="citadel-worker", daemon=True)
        self.thread.start()
        return self

    def shutdown(self, timeout: float = 10) -> None:
        self.stop.set()
        if self.thread:
            self.thread.join(timeout)

    def _run_guarded(self) -> None:
        # one unexpected error must not leave Citadel without builds and backups until a restart
        while not self.stop.is_set():
            try:
                self.loop()
            except Exception:
                log.exception("worker loop failed, restarting in 10 s")
                self.stop.wait(10)

    # ---- state ----
    def progress_of(self, build_id: int) -> dict | None:
        """Phase, fraction and ETA of a running build, for its page; None if it is not running here."""
        p = self.progress
        return p.snapshot() if p is not None and self.building == build_id else None

    def import_progress_of(self, import_id: int) -> dict | None:
        p = self.progress
        return p.snapshot() if p is not None and self.importing == import_id else None

    def health(self) -> dict:
        alive = bool(self.thread and self.thread.is_alive())
        now = time.time()
        stalled = alive and self.building is None and self.importing is None and now - self.beat > STALL_SECONDS
        return {"ok": alive and not stalled, "alive": alive, "stalled": stalled, "beat": int(self.beat),
                "building": self.building, "build_since": int(self.build_since), "started": int(self.started)}

    # ---- the loop ----
    def loop(self) -> None:
        cfg = self.cfg
        conn = db.connect(cfg.db_path)
        inode = os.stat(cfg.db_path).st_ino
        builder.fail_interrupted(conn)
        importer.fail_interrupted(conn)
        self.started = self.started or time.time()
        log.info("worker started")
        next_check = 0.0
        try:
            while not self.stop.is_set():
                self.beat = time.time()
                # a restore puts another database file in place: follow it
                try:
                    if os.stat(cfg.db_path).st_ino != inode:
                        conn.close()
                        conn = db.connect(cfg.db_path)
                        inode = os.stat(cfg.db_path).st_ino
                        log.info("database replaced (restore): reconnected")
                except FileNotFoundError:
                    self.stop.wait(POLL_SECONDS)
                    continue
                if time.monotonic() >= next_check:
                    next_check = time.monotonic() + 60
                    if backup.nightly_due(conn):
                        try:
                            log.info("nightly backup: %s", backup.run_nightly(cfg, conn).name)
                        except Exception:
                            log.exception("nightly backup failed")
                    importer.drop_stale(cfg, conn)
                    if readiness.probe_due(conn, cfg):
                        r = readiness.probe_now(conn, cfg)
                        if not r["ok"] and r["reason"] != "skipped":
                            log.warning("public URL %s not reachable: %s", r["url"], r["reason"])
                    try:
                        alerts.check(cfg, conn)
                    except Exception:
                        log.exception("alerts check failed")
                row = builder.claim_next(conn)
                if row is None:
                    imp = importer.claim_next(conn)
                    if imp is None:
                        self.stop.wait(POLL_SECONDS)
                        continue
                    log.info("release import %s (%s) started", imp["id"], imp["source"])
                    self.importing = imp["id"]
                    try:
                        importer.run(cfg, conn, imp, on_progress=lambda p: setattr(self, "progress", p))
                    finally:
                        self.importing, self.progress = None, None
                    continue
                log.info("build %s (%s %s) started", row["id"], row["kind"], row["license"] or row["release"])
                self.building, self.build_since = row["id"], time.time()
                try:
                    builder.run(cfg, conn, row, on_progress=lambda p: setattr(self, "progress", p))
                finally:
                    self.building, self.progress = None, None
                state = conn.execute("SELECT state, error FROM builds WHERE id = ?", (row["id"],)).fetchone()
                log.info("build %s %s%s", row["id"], state["state"], f": {state['error']}" if state["error"] else "")
        finally:
            conn.close()
            log.info("worker stopped")


def run(cfg: Config) -> None:
    """`citadel worker`, from compose files older than 0.4: the jobs now run inside `web`.
    Idle until stopped (exiting would only make Docker restart it in a loop)."""
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    log.warning("`citadel worker` is no longer needed: builds and backups run inside `citadel web`. "
                "Remove the worker service from compose.yaml. Idling.")
    stop.wait()
