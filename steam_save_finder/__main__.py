"""Entry point for `python -m steam_save_finder` (Windows PySide6 & Linux GTK4)."""

import sys

from .platform_win import IS_WINDOWS


def run(argv=None) -> int:
    args = list(sys.argv if argv is None else argv)
    if "--agent" in args:
        from .agent import run_agent_cli

        return run_agent_cli(args[1:])
    force_qt = "--qt" in args
    if force_qt:
        args = [a for a in args if a != "--qt"]

    if IS_WINDOWS or force_qt:
        from .ui_qt import main as qt_main

        return qt_main(args)

    try:
        from .ui import main as gtk_main

        return gtk_main(args)
    except ImportError:
        from .ui_qt import main as qt_main

        return qt_main(args)


if __name__ == "__main__":
    raise SystemExit(run(sys.argv))
