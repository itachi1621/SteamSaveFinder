"""Entry point for `python3 -m steam_save_finder` (GUI or headless --agent)."""

import sys

if "--agent" in sys.argv:
    from .agent import run_agent_cli

    raise SystemExit(run_agent_cli(sys.argv[1:]))

from .ui import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
