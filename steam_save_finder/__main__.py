"""Entry point for `python3 -m steam_save_finder`."""

import sys

from .ui import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
