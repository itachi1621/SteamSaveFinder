"""Desktop integration helpers (Windows File Explorer / Linux file manager reveal, URIs, formatting)."""

from __future__ import annotations

import datetime
import os
import subprocess
import time

from .platform_win import IS_WINDOWS

HOME = os.path.expanduser("~")


def pretty_path(path: str) -> str:
    if not path:
        return ""
    norm = os.path.normpath(path)
    if IS_WINDOWS:
        # Keep clean Windows paths (e.g. C:\Users\... or shortened %USERPROFILE% if long)
        return norm
    if norm == HOME:
        return "~"
    if norm.startswith(HOME + os.sep):
        return "~" + norm[len(HOME):]
    return norm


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


def _nearest_existing_parent(path: str) -> str:
    probe = os.path.normpath(path)
    while probe:
        if os.path.exists(probe):
            return probe
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return ""


def open_in_file_manager(path: str, highlight: str = "") -> tuple[bool, str]:
    """Open `path` in Windows File Explorer or Linux file manager, optionally highlighting a file."""
    target_file = highlight if highlight and os.path.exists(highlight) else ""
    target_dir = path

    if not os.path.exists(target_dir):
        probe = _nearest_existing_parent(target_dir)
        if not probe:
            return False, f"Path does not exist: {pretty_path(path)}"
        target_dir = probe
        target_file = ""

    if IS_WINDOWS:
        try:
            if target_file:
                win_file = os.path.normpath(target_file)
                subprocess.Popen(["explorer", f"/select,{win_file}"])
                return True, f"Revealed {os.path.basename(win_file)}"
            win_dir = os.path.normpath(target_dir)
            os.startfile(win_dir)
            return True, f"Opened {pretty_path(win_dir)}"
        except OSError as exc:
            return False, f"Could not open File Explorer: {exc}"

    # Linux fallback (works with or without PyGObject)
    if target_file:
        try:
            from gi.repository import Gio, GLib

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
    if IS_WINDOWS:
        try:
            os.startfile(uri)
            return True
        except OSError:
            return False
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
