"""Command line: `citadel web` (UI + API) and `citadel worker` (background jobs)."""
import argparse
import logging

from citadel import __version__, config


def main() -> None:
    parser = argparse.ArgumentParser(prog="citadel", description="LVS Citadel")
    parser.add_argument("--version", action="version", version=f"LVS Citadel {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("web", help="run the web interface and device API")
    sub.add_parser("worker", help="run the background worker (image builds)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = config.load()
    if args.command == "web":
        import uvicorn
        from citadel.web.app import create_app
        uvicorn.run(create_app(cfg), host="0.0.0.0", port=cfg.port, proxy_headers=True,
                    forwarded_allow_ips=cfg.trusted_proxies, server_header=False, log_level="info")
    else:
        from citadel.worker import run
        run(cfg)


if __name__ == "__main__":
    main()
