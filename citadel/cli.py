"""Command line: `citadel web` (UI, API and background jobs), backup and restore."""
import argparse
import logging

from citadel import __version__, config


def main() -> None:
    parser = argparse.ArgumentParser(prog="citadel", description="LVS Citadel")
    parser.add_argument("--version", action="version", version=f"LVS Citadel {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("web", help="run the web interface and device API")
    sub.add_parser("worker", help="obsolete since 0.4 (jobs run inside web): idles, for old compose files")
    b = sub.add_parser("backup", help="make an encrypted backup now (needs the backup passphrase set in Citadel)")
    b.add_argument("--verify", metavar="FILE", help="only check that FILE opens (asks for its passphrase)")
    r = sub.add_parser("restore", help="replace this instance's data with a backup (stop Citadel first)")
    r.add_argument("file")
    k = sub.add_parser("pack-release", help="zip a release folder (release.json + images) for Images → Add an OS release")
    k.add_argument("folder")
    k.add_argument("-o", "--out", help="the package to write (default: lvsos-<release>.zip in the current folder)")
    args = parser.parse_args()
    if args.command == "pack-release":
        raise SystemExit(_pack_cli(args))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load()
    if args.command == "web":
        import uvicorn
        from citadel.web.app import create_app
        uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, proxy_headers=True,
                    forwarded_allow_ips=cfg.trusted_proxies, server_header=False, log_level="info")
    elif args.command == "worker":
        from citadel.worker import run
        run(cfg)
    else:
        raise SystemExit(_backup_cli(cfg, args))


def _pack_cli(args) -> int:
    """`citadel pack-release FOLDER [-o OUT]`: needs no instance, only the folder."""
    import json
    from pathlib import Path

    from citadel.imaging import importer
    folder = Path(args.folder)
    try:
        meta = json.loads((folder / "release.json").read_text())
        out = Path(args.out or f"lvsos-{meta['release']}.zip")
        print(f"Packing release {meta['release']} into {out} …", flush=True)
        importer.pack(folder, out)
    except (OSError, ValueError, KeyError) as e:
        print(f"error: {e}")
        return 1
    print(f"{out}: {out.stat().st_size // 2**20} MB. Upload it under Images → OS releases → Add an OS release.")
    return 0


def _backup_cli(cfg, args) -> int:
    """`citadel backup [--verify FILE]` and `citadel restore FILE`. The passphrase comes from
    CITADEL_BACKUP_PASSPHRASE or is asked on the terminal."""
    import getpass
    import os
    from pathlib import Path
    from citadel import backup, db
    from citadel.i18n import translator

    def passphrase() -> str:
        return os.environ.get("CITADEL_BACKUP_PASSPHRASE") or getpass.getpass("Backup passphrase: ")
    try:
        if args.command == "backup" and args.verify:
            m = backup.verify(Path(args.verify), passphrase())
            print(f"OK: backup of {m['instance'] or 'Citadel'} made {_when(m['created'])} by Citadel {m['citadel']}: "
                  f"{m['licenses']} licenses, {m['users']} users, {m['apps']} APKs, releases {', '.join(m['releases']) or '-'}")
        elif args.command == "backup":
            db.migrate(cfg.db_path)
            conn = db.connect(cfg.db_path)
            path = backup.create(cfg, conn, "manual")
            db.audit(conn, "backup.created", target=path.name, detail="command line")
            print(path)
        else:
            m = backup.restore(cfg, Path(args.file), passphrase())
            conn = db.connect(cfg.db_path)
            db.audit(conn, "backup.restored", target=Path(args.file).name, detail=f"command line, made {_when(m['created'])}")
            print(f"Restored the backup made {_when(m['created'])}.")
            if m["previous"]:
                print(f"The previous data is in {cfg.data_dir / m['previous']}.")
            if m["missing_releases"]:
                print("Import these LvOS releases again: " + ", ".join(m["missing_releases"]))
        return 0
    except backup.BackupError as e:
        print("Error: " + translator("en")(str(e)))
        return 1


def _when(ts) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else "?"


if __name__ == "__main__":
    main()
