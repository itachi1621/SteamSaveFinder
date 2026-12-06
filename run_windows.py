"""Top-level Windows entry point (used directly or packaged with PyInstaller)."""

import sys

from steam_save_finder.ui_qt import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
