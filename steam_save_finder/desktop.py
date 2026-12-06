"""Desktop integration helpers (file manager reveal, URIs, formatting)."""

from __future__ import annotations

import datetime
import os
import subprocess
import time

from gi.repository import Gio, GLib

HOME = os.path.expanduser("~")


def pretty_path(path: str) -> str:
    if not path:
        return ""
    if path == HOME:
        return "~"
    if path.startswith(HOME + "/"):
        return "~" + path[len(HOME):]
    return path


def format_bytes(num: int) -> str:
    if num <= 0:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if num < 1024 or unit == "TB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


def format_timestamp(ts: float) -> str:
    if not ts or ts <= 0:
        return "Never"
    now = time.time()
    delta = now - ts
    if delta < 60:
        return "Just now"
    if delta < 3600:
        mins = int(delta // 60)
        return f"{mins} min ago"
    if delta < 86400:
        hrs = int(delta // 3600)
        return f"{hrs} hr{'s' if hrs != 1 else ''} ago"
    if delta < 7 * 86400:
        days = int(delta // 86400)
        return f"{days} day{'s' if days != 1 else ''} ago"
    try:
        dt = datetime.datetime.fromtimestamp(ts)
        return dt.strftime("%b %d, %Y")
    except (OverflowError, OSError, ValueError):
        return "Unknown"


def open_in_file_manager(path: str, highlight: str = "") -> tuple[bool, str]:
    """Open `path` in the user's file manager, optionally highlighting a specific file."""
    target_file = highlight if highlight and os.path.exists(highlight) else ""
    target_dir = path

    if not os.path.exists(target_dir):
        # Try climbing up to the nearest existing parent directory if the leaf does not exist yet
        probe = target_dir
        while probe and probe != "/" and not os.path.exists(probe):
            probe = os.path.dirname(probe.rstrip("/"))
        if not probe or not os.path.exists(probe):
            return False, f"Path does not exist: {pretty_path(path)}"
        target_dir = probe
        target_file = ""

    # 1. Try FreeDesktop FileManager1 DBus interface (highlights exact file when provided)
    if target_file:
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            uri = Gio.File.new_for_path(target_file).get_uri()
            bus.call_sync(
                "org.freedesktop.FileManager1",
                "/org/freedesktop/FileManager1",
                "org.freedesktop.FileManager1",
                "ShowItems",
                GLib.Variant("(ass)", ([uri], "")),
                None,
                Gio.DBusCallFlags.NONE,
                3000,
                None,
            )
            return True, f"Revealed {os.path.basename(target_file)}"
        except Exception:
            pass

    # 2. Try Gio default handler for folder URI
    uri = Gio.File.new_for_path(target_dir).get_uri()
    try:
        if Gio.AppInfo.launch_default_for_uri(uri, None):
            return True, f"Opened {pretty_path(target_dir)}"
    except Exception:
        pass

    # 3. Fallback to xdg-open
    try:
        subprocess.Popen(
            ["xdg-open", target_dir],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, f"Opened {pretty_path(target_dir)}"
    except OSError as exc:
        return False, f"Could not open file manager: {exc}"


def open_uri(uri: str) -> bool:
    if not uri:
        return False
    try:
        if Gio.AppInfo.launch_default_for_uri(uri, None):
            return True
    except Exception:
        pass
    try:
        subprocess.Popen(
            ["xdg-open", uri],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False
