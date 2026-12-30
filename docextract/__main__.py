"""``python -m docextract`` starts the server."""

import logging
import os
import sys

import uvicorn

from .app import create_app
from .config import ConfigError


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        app = create_app()
    except ConfigError as error:
        sys.exit(f"Configuration problem: {error}")
    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8000")), server_header=False)


if __name__ == "__main__":
    main()
