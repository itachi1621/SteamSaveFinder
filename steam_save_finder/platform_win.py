"""Windows platform helpers: Known Folders, Registry Steam paths, and logical drive discovery.

Safe to import on any OS; Windows-only ctypes/winreg calls are guarded behind IS_WINDOWS.
"""

from __future__ import annotations

import os
import sys

IS_WINDOWS = sys.platform == "win32"


# Known Folder GUIDs for SHGetKnownFolderPath
_KNOWN_FOLDER_GUIDS = {
    "documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
    "local_appdata": "{F1B32785-6FBA-4FCF-9D55-7B8E7F157091}",
    "local_appdata_low": "{A520A1A4-1780-4FF6-BD18-167343C5AF16}",
    "roaming_appdata": "{3EB685DB-65F9-4CF6-A03A-E3EF65729F3D}",
    "saved_games": "{4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4}",
    "public": "{DFDF76A2-C82A-4D63-906A-5644AC457385}",
    "public_documents": "{ED4824AF-DCE4-45A8-81E2-FC7965083634}",
    "program_data": "{62AB5D82-FDC1-4DC3-A9DD-070D1D495D97}",
}


def get_known_folder(name: str) -> str:
    """Resolve a Windows Known Folder (handles moved/OneDrive Documents cleanly)."""
    home = os.path.expanduser("~")
    fallbacks = {
        "documents": os.path.join(home, "Documents"),
        "local_appdata": os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local"),
        "local_appdata_low": os.path.join(home, "AppData", "LocalLow"),
        "roaming_appdata": os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming"),
        "saved_games": os.path.join(home, "Saved Games"),
        "public": os.environ.get("PUBLIC") or r"C:\Users\Public",
        "public_documents": os.path.join(os.environ.get("PUBLIC") or r"C:\Users\Public", "Documents"),
        "program_data": os.environ.get("PROGRAMDATA") or r"C:\ProgramData",
    }
    if not IS_WINDOWS:
        return fallbacks.get(name, "")

    guid_str = _KNOWN_FOLDER_GUIDS.get(name)
    if not guid_str:
        return fallbacks.get(name, "")

    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        u = uuid.UUID(guid_str)
        guid = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))

        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        ptr = ctypes.c_wchar_p()
        hr = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(ptr))
        if hr == 0 and ptr.value:
            val = ptr.value
            ole32.CoTaskMemFree(ptr)
            return val
    except Exception:
        pass
    return fallbacks.get(name, "")


def get_app_dirs() -> tuple[str, str, str]:
    """Return (config_dir, cache_dir, default_backup_dir) appropriate for the OS."""
    if IS_WINDOWS:
        roaming = get_known_folder("roaming_appdata")
        local = get_known_folder("local_appdata")
        return (
            os.path.join(roaming, "SteamSaveFinder"),
            os.path.join(local, "SteamSaveFinder", "cache"),
            os.path.join(local, "SteamSaveFinder", "backups"),
        )
    home = os.path.expanduser("~")
    return (
        os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "steam-save-finder"),
        os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"), "steam-save-finder"),
        os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "steam-save-finder", "backups"),
    )


def get_windows_steam_roots() -> list[str]:
    """Find Steam installation directories on Windows via Registry + standard drive locations."""
    cands: list[str] = []
    if IS_WINDOWS:
        try:
            import winreg

            reg_locations = [
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            ]
            for hive, subkey, value_name in reg_locations:
                try:
                    with winreg.OpenKey(hive, subkey) as key:
                        val, _ = winreg.QueryValueEx(key, value_name)
                        if isinstance(val, str) and val.strip():
                            cands.append(os.path.normpath(val.strip()))
                except OSError:
                    pass
        except ImportError:
            pass

    for env_key in ("PROGRAMFILES(X86)", "PROGRAMFILES"):
        base = os.environ.get(env_key)
        if base:
            cands.append(os.path.join(base, "Steam"))
    cands.extend([r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"])

    # Also check root of every fixed/removable drive for portable Steam installs
    for root, _label, _fs in get_windows_drives():
        cands.append(os.path.join(root, "Steam"))
        cands.append(os.path.join(root, "Games", "Steam"))

    out, seen = [], set()
    for p in cands:
        np = os.path.normcase(os.path.normpath(p))
        if np not in seen:
            seen.add(np)
            out.append(os.path.normpath(p))
    return out


def get_windows_drives() -> list[tuple[str, str, str]]:
    """Return list of (drive_root, volume_label, fstype) for mounted fixed/removable Windows drives."""
    if not IS_WINDOWS:
        return []

    DRIVE_REMOVABLE = 2
    DRIVE_FIXED = 3

    drives: list[tuple[str, str, str]] = []
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        mask = kernel32.GetLogicalDrives()
        for bit in range(26):
            if not (mask & (1 << bit)):
                continue
            letter = chr(ord("A") + bit)
            root = f"{letter}:\\"
            dtype = kernel32.GetDriveTypeW(root)
            if dtype not in (DRIVE_FIXED, DRIVE_REMOVABLE):
                continue
            label_buf = ctypes.create_unicode_buffer(261)
            fs_buf = ctypes.create_unicode_buffer(261)
            ok = kernel32.GetVolumeInformationW(
                root,
                label_buf,
                len(label_buf),
                None,
                None,
                None,
                fs_buf,
                len(fs_buf),
            )
            label = label_buf.value.strip() if ok else ""
            fstype = fs_buf.value.strip() if ok else ""
            drives.append((root, label, fstype))
    except Exception:
        # Fallback: probe existing drive letters
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{letter}:\\"
            if os.path.isdir(root):
                drives.append((root, "", ""))
    return drives


def drive_root_for_path(path: str) -> str:
    """Return 'C:\\' on Windows or '/' on POSIX if not found."""
    drv, _ = os.path.splitdrive(path)
    if drv:
        return drv.upper() + "\\"
    return "/"


def system_drive_root() -> str:
    if IS_WINDOWS:
        sd = os.environ.get("SystemDrive") or "C:"
        return sd.rstrip("\\/").upper() + "\\"
    return "/"
