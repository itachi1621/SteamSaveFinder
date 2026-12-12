"""Top-level Windows entry point (GUI or headless --agent, also used by PyInstaller)."""

import sys

if "--agent" in sys.argv:
    from steam_save_finder.agent import run_agent_cli

    raise SystemExit(run_agent_cli(sys.argv[1:]))

from steam_save_finder.ui_qt import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
