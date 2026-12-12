"""Discovery of Steam installs, library folders (on any drive), installed games and non-Steam shortcuts."""

from __future__ import annotations

import glob
import os
import re
import shlex
from dataclasses import dataclass, field

from . import vdf
from .platform_win import (
    IS_WINDOWS,
    drive_root_for_path,
    get_windows_drives,
    get_windows_steam_roots,
)

HOME = os.path.expanduser("~")
STEAMID64_BASE = 76561197960265728

STEAM_ROOT_CANDIDATES = [
    "~/.local/share/Steam",
    "~/.steam/steam",
    "~/.steam/root",
    "~/.steam/debian-installation",
    "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
    "~/.var/app/com.valvesoftware.Steam/data/Steam",
    "~/snap/steam/common/.local/share/Steam",
]

# Steam "apps" that are really tools / runtimes rather than games.
TOOL_NAME_RE = re.compile(
    r"^(proton\b|steam linux runtime|steamworks common redistributables|steamvr\b|"
    r"steam audio|proton easyanticheat runtime|proton battleye runtime|"
    r"steamworks sdk redist|steam controller configs|steamworks shared)",
    re.IGNORECASE,
)
TOOL_APPIDS = {228980, 1070560, 1391110, 1628350, 1826330, 1161040, 250820, 1007, 4183110}

LOCAL_FS_TYPES = {
    "ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "zfs", "bcachefs", "jfs", "reiserfs",
    "ntfs", "ntfs3", "fuseblk", "exfat", "vfat", "msdos", "hfsplus",
}


# ----------------------------------------------------------------------------- data


@dataclass
class Library:
    path: str
    source: str  # "steam" | "discovered" | "user"
    online: bool = False
    game_count: int = 0
    mount: str = ""
    device: str = ""
    fstype: str = ""

    @property
    def steamapps(self) -> str:
        return os.path.join(self.path, "steamapps")


@dataclass
class SteamUser:
    account_id: int
    persona: str = ""
    account_name: str = ""
    most_recent: bool = False

    @property
    def label(self) -> str:
        return self.persona or self.account_name or str(self.account_id)


@dataclass
class Game:
    kind: str  # "steam" | "shortcut"
    appid: int
    name: str
    runtime: str = "native"  # "native" | "proton"
    compat_tool: str = ""
    install_dir: str = ""
    installdir_name: str = ""
    library: Library | None = None
    exe: str = ""
    launch_options: str = ""
    size_on_disk: int = 0
    last_played: int = 0
    compatdata: str = ""
    art: dict = field(default_factory=dict)
    is_tool: bool = False
    user_ids: list = field(default_factory=list)
    detected_steam_id: int = 0  # for non-Steam games: a Steam app id found in game files
    manifest_name: str = ""
    remote_device: object | None = None

    @property
    def is_remote(self) -> bool:
        return self.remote_device is not None

    @property
    def prefix(self) -> str:
        if self.compatdata:
            pfx = os.path.join(self.compatdata, "pfx")
            if os.path.isdir(pfx):
                return pfx
        return ""

    @property
    def gameid64(self) -> int:
        if self.kind == "shortcut":
            return (self.appid << 32) | 0x02000000
        return self.appid

    @property
    def run_uri(self) -> str:
        return f"steam://rungameid/{self.gameid64}"

    @property
    def store_uri(self) -> str:
        return f"https://store.steampowered.com/app/{self.appid}/" if self.kind == "steam" else ""

    @property
    def category(self) -> str:
        if self.runtime == "windows":
            return "Non-Steam · Windows" if self.kind == "shortcut" else "Steam · Windows"
        if self.kind == "shortcut":
            return "Non-Steam · Proton" if self.runtime == "proton" else "Non-Steam · Native"
        return "Steam · Proton" if self.runtime == "proton" else "Steam · Native"

    @property
    def uid(self) -> str:
        if self.remote_device is not None:
            dev_key = getattr(self.remote_device, "device_id", "") or getattr(self.remote_device, "host", "remote")
            return f"remote:{dev_key}:{self.kind}:{self.appid}"
        return f"{self.kind}:{self.appid}"


# ------------------------------------------------------------------------ helpers


def _real(p: str) -> str:
    try:
        return os.path.realpath(p)
    except OSError:
        return p


def read_mounts() -> list[tuple[str, str, str]]:
    """Returns (device_or_label, mountpoint, fstype) for mounted filesystems/drives."""
    if IS_WINDOWS:
        return [(label, root, fs) for root, label, fs in get_windows_drives()]
    out = []
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) >= 3:
                    mp = parts[1].replace("\\040", " ").replace("\\011", "\t")
                    out.append((parts[0], mp, parts[2]))
    except OSError:
        pass
    return out


def mount_info(path: str, mounts=None) -> tuple[str, str, str]:
    """Returns (mountpoint, device_or_label, fstype) of the drive/filesystem containing path."""
    mounts = mounts if mounts is not None else read_mounts()
    if IS_WINDOWS:
        drv = drive_root_for_path(os.path.abspath(path))
        for label, root, fs in mounts:
            if root.upper() == drv.upper():
                return (root, label, fs)
        return (drv, "", "")
    rp = _real(path)
    best = ("/", "", "")
    for dev, mp, fs in mounts:
        if rp == mp or rp.startswith(mp.rstrip("/") + "/"):
            if len(mp) >= len(best[0]):
                best = (mp, dev, fs)
    return best


def pretty_tool_name(internal: str, custom: dict) -> str:
    if not internal:
        return ""
    if internal in custom:
        return custom[internal]
    m = re.match(r"^proton_(\d+)$", internal)
    if m:
        return f"Proton {m.group(1)}.0"
    known = {
        "proton_experimental": "Proton Experimental",
        "proton_hotfix": "Proton Hotfix",
        "proton_next": "Proton Next",
    }
    if internal in known:
        return known[internal]
    if internal.startswith("proton_"):
        return "Proton " + internal[7:].replace("_", ".")
    return internal


def is_proton_tool(internal: str) -> bool:
    return bool(internal) and not internal.lower().startswith(("steamlinuxruntime", "steam-runtime"))


# ------------------------------------------------------------------------- scanner


class SteamScanner:
    def __init__(self, extra_libraries: list[str] | None = None, auto_discover: bool = True):
        self.extra_libraries = extra_libraries or []
        self.auto_discover = auto_discover
        self.roots: list[str] = []
        self.libraries: list[Library] = []
        self.users: list[SteamUser] = []
        self.compat_mapping: dict[str, str] = {}
        self.custom_tools: dict[str, str] = {}
        self.games: list[Game] = []
        self._mounts = read_mounts()

    # -- roots / config -----------------------------------------------------------
    def find_roots(self):
        seen, roots = set(), []
        candidates = get_windows_steam_roots() if IS_WINDOWS else [os.path.expanduser(c) for c in STEAM_ROOT_CANDIDATES]
        for p in candidates:
            if os.path.isdir(os.path.join(p, "steamapps")) or os.path.isdir(os.path.join(p, "userdata")):
                rp = _real(p)
                key = os.path.normcase(rp)
                if key not in seen:
                    seen.add(key)
                    roots.append(rp)
        self.roots = roots

    def load_users(self):
        users: dict[int, SteamUser] = {}
        for root in self.roots:
            data = vdf.load_file(os.path.join(root, "config", "loginusers.vdf"))
            for sid, info in (vdf.ci_get(data, "users") or {}).items():
                try:
                    acc = int(sid) - STEAMID64_BASE
                except ValueError:
                    continue
                if not isinstance(info, dict):
                    continue
                try:
                    ts = int(vdf.ci_get(info, "Timestamp", default="0") or 0)
                except ValueError:
                    ts = 0
                users[acc] = SteamUser(
                    account_id=acc,
                    persona=vdf.ci_get(info, "PersonaName", default=""),
                    account_name=vdf.ci_get(info, "AccountName", default="").strip(),
                    most_recent=vdf.ci_get(info, "MostRecent", default="0") == "1",
                )
                users[acc]._ts = ts
            for d in glob.glob(os.path.join(root, "userdata", "*")):
                name = os.path.basename(d)
                if name.isdigit() and int(name) != 0 and int(name) not in users:
                    users[int(name)] = SteamUser(account_id=int(name))
        ulist = list(users.values())
        if ulist and not any(u.most_recent for u in ulist):
            newest = max(ulist, key=lambda u: getattr(u, "_ts", 0))
            if getattr(newest, "_ts", 0):
                newest.most_recent = True
        # Most recently used first, then those that actually have a userdata folder
        ulist.sort(key=lambda u: (not u.most_recent, not self.userdata_dir(u.account_id)))
        self.users = ulist

    def userdata_dir(self, account_id: int) -> str:
        for root in self.roots:
            p = os.path.join(root, "userdata", str(account_id))
            if os.path.isdir(p):
                return p
        return ""

    def load_compat(self):
        mapping = {}
        for root in self.roots:
            cfg = vdf.load_file(os.path.join(root, "config", "config.vdf"))
            ctm = vdf.ci_get(cfg, "InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping") or {}
            for appid, info in ctm.items():
                if isinstance(info, dict):
                    name = vdf.ci_get(info, "name", default="")
                    if name:
                        mapping[appid] = name
        self.compat_mapping = mapping

        custom = {}
        dirs = []
        for root in self.roots:
            dirs.append(os.path.join(root, "compatibilitytools.d"))
        dirs += ["/usr/share/steam/compatibilitytools.d", "/usr/local/share/steam/compatibilitytools.d"]
        for d in dirs:
            for f in glob.glob(os.path.join(d, "*", "compatibilitytool.vdf")):
                data = vdf.load_file(f)
                tools = vdf.ci_get(data, "compatibilitytools", "compat_tools") or {}
                for internal, info in tools.items():
                    if isinstance(info, dict):
                        custom[internal] = vdf.ci_get(info, "display_name", default=internal)
        self.custom_tools = custom

    # -- libraries ----------------------------------------------------------------
    def _add_library(self, libs: dict, path: str, source: str):
        path = os.path.expanduser(path.strip())
        if not path:
            return
        path = os.path.normpath(path)
        # allow pointing at ".../steamapps" directly
        if os.path.basename(path.rstrip("\\/")).lower() == "steamapps":
            path = os.path.dirname(path.rstrip("\\/"))
        online = os.path.isdir(os.path.join(path, "steamapps"))
        key = os.path.normcase(_real(path) if online else path)
        if online and not IS_WINDOWS:
            try:
                st = os.stat(os.path.join(path, "steamapps"))
                key = f"{st.st_dev}:{st.st_ino}"
            except OSError:
                pass
        if key in libs:
            return
        mp, dev, fs = mount_info(path, self._mounts) if online else ("", "", "")
        libs[key] = Library(path=path, source=source, online=online, mount=mp, device=dev, fstype=fs)

    def _discover_candidates(self) -> list[str]:
        """Look for unregistered Steam libraries on other mounted drives."""
        names = ("SteamLibrary", "steamlibrary", "Steam", "steam", "SteamGames", "Games", "games")
        if IS_WINDOWS:
            bases = {root for _label, root, _fs in self._mounts}
            found = []
            for base in bases:
                cands = [base] + [os.path.join(base, n) for n in names]
                cands.append(os.path.join(base, "Program Files (x86)", "Steam"))
                cands.append(os.path.join(base, "Program Files", "Steam"))
                try:
                    with os.scandir(base) as it:
                        for e in it:
                            if e.is_dir(follow_symlinks=False) and not e.name.startswith(("$", ".")):
                                if e.name.lower() in ("windows", "system volume information", "$recycle.bin"):
                                    continue
                                cands.append(e.path)
                                for n in names[:2]:
                                    cands.append(os.path.join(e.path, n))
                except OSError:
                    pass
                for c in cands:
                    sa = os.path.join(c, "steamapps")
                    try:
                        if os.path.isdir(sa) and any(f.startswith("appmanifest_") for f in os.listdir(sa)):
                            found.append(c)
                    except OSError:
                        pass
            return found

        bases = set()
        user = os.environ.get("USER") or os.path.basename(HOME)
        for dev, mp, fs in self._mounts:
            if fs not in LOCAL_FS_TYPES:
                continue
            if mp == "/" or mp.startswith(("/boot", "/proc", "/sys", "/dev", "/run/user", "/snap", "/var/lib", "/efi")):
                continue
            bases.add(mp)
        for pattern in ("/mnt/*", f"/media/{user}/*", f"/run/media/{user}/*", "/run/media/mmcblk*", "/media/*"):
            for p in glob.glob(pattern):
                # only follow if it's on a local filesystem (avoid hanging on network shares)
                mp, dev, fs = mount_info(p, self._mounts)
                if fs in LOCAL_FS_TYPES or mp == "/":
                    bases.add(p)
        bases.add(HOME)
        found = []
        for base in bases:
            cands = [base] + [os.path.join(base, n) for n in names]
            try:
                with os.scandir(base) as it:
                    for e in it:
                        if e.is_dir(follow_symlinks=False) and not e.name.startswith("."):
                            cands.append(e.path)
                            for n in names[:2]:
                                cands.append(os.path.join(e.path, n))
            except OSError:
                pass
            for c in cands:
                sa = os.path.join(c, "steamapps")
                try:
                    if os.path.isdir(sa) and any(f.startswith("appmanifest_") for f in os.listdir(sa)):
                        found.append(c)
                except OSError:
                    pass
        return found

    def find_libraries(self):
        libs: dict[str, Library] = {}
        for root in self.roots:
            self._add_library(libs, root, "steam")
            for f in ("steamapps/libraryfolders.vdf", "config/libraryfolders.vdf"):
                data = vdf.load_file(os.path.join(root, f))
                lf = vdf.ci_get(data, "libraryfolders") or {}
                for k, v in lf.items():
                    if isinstance(v, dict):
                        p = vdf.ci_get(v, "path", default="")
                        if p:
                            self._add_library(libs, p, "steam")
                    elif k.isdigit() and isinstance(v, str):  # very old format
                        self._add_library(libs, v, "steam")
        for p in self.extra_libraries:
            self._add_library(libs, p, "user")
        if self.auto_discover:
            for p in self._discover_candidates():
                self._add_library(libs, p, "discovered")
        self.libraries = list(libs.values())

    def find_compatdata(self, appid: int, preferred: Library | None = None) -> str:
        libs = ([preferred] if preferred else []) + [l for l in self.libraries if l is not preferred]
        for lib in libs:
            if lib and lib.online:
                p = os.path.join(lib.steamapps, "compatdata", str(appid))
                if os.path.isdir(p):
                    return p
        return ""

    # -- artwork ------------------------------------------------------------------
    def _grid_art(self, ids: list[int]) -> dict:
        art = {}
        for u in self.users:
            ud = self.userdata_dir(u.account_id)
            if not ud:
                continue
            gdir = os.path.join(ud, "config", "grid")
            if not os.path.isdir(gdir):
                continue
            for i in ids:
                for key, suffix in (("header", ""), ("portrait", "p"), ("hero", "_hero"), ("logo", "_logo"), ("icon", "_icon")):
                    if key in art:
                        continue
                    for ext in (".png", ".jpg", ".jpeg", ".webp", ".ico"):
                        p = os.path.join(gdir, f"{i}{suffix}{ext}")
                        if os.path.isfile(p):
                            art[key] = p
                            break
        return art

    def _library_cache_art(self, appid: int) -> dict:
        art = {}
        names = {
            "header": ("header.jpg", "library_header.jpg"),
            "portrait": ("library_600x900.jpg", "library_capsule.jpg"),
            "hero": ("library_hero.jpg",),
            "logo": ("logo.png",),
        }
        for root in self.roots:
            base = os.path.join(root, "appcache", "librarycache")
            d = os.path.join(base, str(appid))
            if os.path.isdir(d):
                files = {}
                for dirpath, dirnames, filenames in os.walk(d):
                    for fn in filenames:
                        files.setdefault(fn, os.path.join(dirpath, fn))
                    if dirpath.count(os.sep) - d.count(os.sep) >= 2:
                        dirnames[:] = []
                for key, fns in names.items():
                    for fn in fns:
                        if key not in art and fn in files:
                            art[key] = files[fn]
            for key, fns in names.items():  # legacy flat layout
                for fn in fns:
                    p = os.path.join(base, f"{appid}_{fn}")
                    if key not in art and os.path.isfile(p):
                        art[key] = p
        return art

    # -- games --------------------------------------------------------------------
    def scan_steam_games(self) -> list[Game]:
        games: dict[int, Game] = {}
        for lib in self.libraries:
            if not lib.online:
                continue
            count = 0
            for acf in glob.glob(os.path.join(lib.steamapps, "appmanifest_*.acf")):
                st = vdf.ci_get(vdf.load_file(acf), "AppState") or {}
                try:
                    appid = int(vdf.ci_get(st, "appid", default="0"))
                except ValueError:
                    continue
                if not appid:
                    continue
                name = vdf.ci_get(st, "name", default="") or f"App {appid}"
                instdir = vdf.ci_get(st, "installdir", default="")
                full = os.path.join(lib.steamapps, "common", instdir) if instdir else ""
                exists = bool(full) and os.path.isdir(full)
                prev = games.get(appid)
                if prev and prev.install_dir and os.path.isdir(prev.install_dir) and not exists:
                    continue
                count += 1

                def _int(k):
                    try:
                        return int(vdf.ci_get(st, k, default="0") or 0)
                    except ValueError:
                        return 0

                g = Game(
                    kind="steam",
                    appid=appid,
                    name=name,
                    install_dir=full if exists else "",
                    installdir_name=instdir,
                    library=lib,
                    size_on_disk=_int("SizeOnDisk"),
                    last_played=_int("LastPlayed"),
                    is_tool=bool(TOOL_NAME_RE.match(name)) or appid in TOOL_APPIDS,
                )
                if IS_WINDOWS:
                    g.runtime = "windows"
                    g.compat_tool = "Windows"
                else:
                    tool = self.compat_mapping.get(str(appid), "")
                    g.compatdata = self.find_compatdata(appid, lib)
                    if is_proton_tool(tool):
                        g.runtime = "proton"
                        g.compat_tool = pretty_tool_name(tool, self.custom_tools)
                    elif g.compatdata and os.path.isdir(os.path.join(g.compatdata, "pfx")):
                        g.runtime = "proton"
                        g.compat_tool = "Proton (Steam Play default)"
                        try:
                            with open(os.path.join(g.compatdata, "version"), encoding="utf-8", errors="replace") as fh:
                                v = fh.read().strip()
                            if v:
                                g.compat_tool = f"Proton (Steam Play default) · prefix {v}"
                        except OSError:
                            pass
                    else:
                        g.runtime = "native"
                        g.compat_tool = pretty_tool_name(tool, self.custom_tools) if tool else ""
                art = self._library_cache_art(appid)
                art.update(self._grid_art([appid]))  # custom artwork overrides
                g.art = art
                games[appid] = g
            lib.game_count = count
        return list(games.values())

    def scan_shortcuts(self) -> list[Game]:
        games: dict[int, Game] = {}
        for u in self.users:
            ud = self.userdata_dir(u.account_id)
            if not ud:
                continue
            data = vdf.binary_load_file(os.path.join(ud, "config", "shortcuts.vdf"))
            sc = vdf.ci_get(data, "shortcuts") or {}
            for entry in sc.values():
                if not isinstance(entry, dict):
                    continue
                appid = vdf.ci_get(entry, "appid", default=0)
                if not isinstance(appid, int) or appid == 0:
                    continue
                appid &= 0xFFFFFFFF
                if appid in games:
                    if u.account_id not in games[appid].user_ids:
                        games[appid].user_ids.append(u.account_id)
                    continue
                name = (vdf.ci_get(entry, "AppName", default="") or vdf.ci_get(entry, "appname", default="")).strip()
                exe = vdf.ci_get(entry, "Exe", default="").strip()
                exe_clean = exe.strip('"')
                start = vdf.ci_get(entry, "StartDir", default="").strip().strip('"')
                opts = vdf.ci_get(entry, "LaunchOptions", default="")
                if not name:
                    name = os.path.basename(exe_clean) or f"Shortcut {appid}"
                display = re.sub(r"\.(exe|bat|cmd|lnk|url|sh|x86_64|x86|AppImage)$", "", name, flags=re.IGNORECASE)
                install = start if start and os.path.isdir(start) else os.path.dirname(exe_clean)
                last = vdf.ci_get(entry, "LastPlayTime", default=0)
                g = Game(
                    kind="shortcut",
                    appid=appid,
                    name=display or name,
                    exe=exe_clean,
                    install_dir=install if install and os.path.isdir(install) else "",
                    installdir_name=os.path.basename(install.rstrip("\\/")) if install else "",
                    launch_options=opts if isinstance(opts, str) else "",
                    last_played=last if isinstance(last, int) and last > 0 else 0,
                    user_ids=[u.account_id],
                )
                # Find library/drive the game lives on
                if g.install_dir:
                    mp, dev, fs = mount_info(g.install_dir, self._mounts)
                    g.library = Library(path=g.install_dir, source="shortcut", online=True, mount=mp, device=dev, fstype=fs)

                if IS_WINDOWS:
                    g.runtime = "windows"
                    g.compat_tool = "Windows"
                else:
                    tool = self.compat_mapping.get(str(appid), "")
                    m = re.search(r"STEAM_COMPAT_DATA_PATH=(\"[^\"]+\"|'[^']+'|\S+)", g.launch_options)
                    if m:
                        try:
                            g.compatdata = shlex.split(m.group(1))[0]
                        except ValueError:
                            g.compatdata = m.group(1).strip("'\"")
                    if not g.compatdata:
                        g.compatdata = self.find_compatdata(appid)
                    if is_proton_tool(tool):
                        g.runtime = "proton"
                        g.compat_tool = pretty_tool_name(tool, self.custom_tools)
                    elif g.prefix:
                        g.runtime = "proton"
                        g.compat_tool = "Proton"
                    elif re.search(r"\.(exe|bat|msi|lnk)$", exe_clean, re.IGNORECASE):
                        g.runtime = "proton"
                        g.compat_tool = "Proton (not yet launched)"
                    else:
                        g.runtime = "native"

                g.art = self._grid_art([appid, g.gameid64])
                games[appid] = g
        return list(games.values())

    # -- all ------------------------------------------------------------------------
    def scan(self) -> list[Game]:
        self.find_roots()
        self.load_users()
        self.load_compat()
        self.find_libraries()
        self.games = self.scan_steam_games() + self.scan_shortcuts()
        return self.games
