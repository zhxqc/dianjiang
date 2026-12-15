import argparse
import logging
from pathlib import Path

import uvicorn

from .hub.web_api import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="dianjiang")
    parser.add_argument("--config", type=Path, default=Path("dianjiang.yaml"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口须在 1 到 65535 之间")
    # HTTPX info logs include URLs with the private board identifier.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app = create_app(args.config.expanduser(), args.port, not args.no_browser)
    uvicorn.run(app, host="127.0.0.1", port=args.port, ws="none", access_log=False)


if __name__ == "__main__":
    main()
