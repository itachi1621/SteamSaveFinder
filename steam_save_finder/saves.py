"""Work out where a game keeps its save files.

Sources, in order of confidence:
  1. Ludusavi / PCGamingWiki manifest entries (by Steam app id, or name for non-Steam games)
  2. Steam Cloud folders (userdata/<user>/<appid>/remote)
  3. Steam emulator save folders inside the Proton prefix (GSE / Goldberg / CODEX ...)
  4. Non-default folders inside the game's own Proton prefix
  5. Name-matched folders in ~/.local/share, ~/.config, unity3d, godot ... (native games)
  6. "save"-like folders inside the install directory
"""

from __future__ import annotations

import difflib
import fnmatch
import getpass
import os
import re
from dataclasses import dataclass, field

from .manifest import Manifest, normalize, normalize_loose
from .platform_win import IS_WINDOWS, get_known_folder
from .steam import HOME, Game, SteamScanner

GLOB_CHARS = set("*?[")

PRIORITY = {"manifest": 0, "cloud": 1, "emulator": 1, "prefix": 3, "native": 3, "gamedir": 4}

SOURCE_LABELS = {
    "manifest": "PCGamingWiki / Ludusavi database",
    "cloud": "Steam Cloud",
    "emulator": "Steam emulator saves",
    "prefix": "Detected in Proton prefix",
    "native": "Detected by name",
    "gamedir": "Inside game folder",
}

PREFIX_EXCLUDE = {
    "microsoft", "temp", "tmp", "wine", "openvr", "cef", "crashdumps", "d3dscache", "nvidia",
    "nvidia corporation", "amd", "intel", "unrealengine", "unrealenginelauncher", "fontconfig",
    "mesa_shader_cache", "vkd3d", "dxvk", "packages", "programs", "history", "comms", "cache",
    "connecteddevicesplatform", "publishers", "squirreltemp", "nuget", "unity", "my music",
    "my pictures", "my videos", "desktop.ini", "steam", "microsoft games", "pip", "virtualstore",
    "identities", "mozilla", "google", "apple computer", "adobe", "macromedia", "sun",
    "application data", "local settings", "temporary internet files", "gse saves",
    "goldberg steamemu saves", "goldberg uplayemu saves", "renpy", "my games", "elevateddiagnostics",
    "placeholdertilelogofolder", "d3d", "steamemu", "vulkan", "dbg", "inetcache", "inetcookies",
    "easyanticheat", "gameanalytics", "mod.io", "package cache", "music", "downloads", "videos",
    "templates", "pictures", "battleye", "epic", "origin", "ubisoft game launcher", "crashreportclient",
}
SAVE_FILE_RE = re.compile(r"(save|\.sav$|\.sv\d?$|\.savegame$|\.sl2$|\.ess$)", re.IGNORECASE)
NOT_SAVE_EXT = (".dll", ".exe", ".so", ".pak", ".assets", ".png", ".jpg", ".ogg", ".wav", ".txt", ".json.meta",
                ".cs", ".py", ".pyc", ".rpyc", ".rpy", ".lua", ".xml", ".html", ".js")
EMULATOR_DIRS = (
    "AppData/Roaming/GSE Saves",
    "AppData/Roaming/Goldberg SteamEmu Saves",
    "AppData/Roaming/Goldberg UplayEmu Saves",
    "AppData/Roaming/SmartSteamEmu",
    "AppData/Roaming/CreamAPI",
    "AppData/Roaming/EMPRESS",
    "AppData/Roaming/Steam/CODEX",
    "AppData/Local/SKIDROW",
    "Documents/CPY_SAVES",
)
PUBLIC_EMULATOR_DIRS = ("Documents/Steam/CODEX", "Documents/Steam/RUNE", "Documents/OnlineFix", "Documents/EMPRESS")

SAVE_DIR_NAMES = {
    "save", "saves", "savegame", "savegames", "savedata", "save_data", "saved_games", "savedgames",
    "saved games", "savefiles", "save files", "userdata", "profiles", "playerdata", "sav",
}
REFINE_SUBPATHS = ("Saved/SaveGames", "SaveGames", "Saves", "saves", "Save", "save", "SaveData", "savedata")
GENERIC_DIR_NAMES = {
    "game", "games", "bin", "bin64", "binaries", "win64", "win32", "x64", "x86", "common", "extgames",
    "steamlibrary", "steamapps", "windows", "linux", "app", "data", "program files", "program files (x86)",
    "drive_c", "pfx", "", "home", "mnt", "media", "storage",
}


@dataclass
class SaveLocation:
    path: str  # folder to open
    source: str
    tags: set = field(default_factory=set)
    matched: bool = False  # save files / folder actually present
    note: str = ""
    pattern: str = ""
    highlight: str = ""  # a file inside path worth selecting
    modified: float = 0.0
    size: int = 0
    files: int = 0
    stats_done: bool = False
    in_game_dir: bool = False
    @property
    def folder_exists(self) -> bool:
        return os.path.isdir(self.path)

    @property
    def is_config_only(self) -> bool:
        return bool(self.tags) and "save" not in self.tags and "config" in self.tags

    @property
    def score(self):
        pri = PRIORITY.get(self.source, 5)
        if self.source == "manifest" and not self.tags:
            pri = 4.5 if self.in_game_dir else 2  # untagged database entry: less certain
        if self.is_config_only:
            pri = 6
        return (0 if self.matched else 1, 1 if self.matched and not self.files and not self.highlight else 0,
                pri, -self.modified)


@dataclass
class SaveReport:
    locations: list
    manifest_name: str = ""
    detected_steam_id: int = 0
    detected_from: str = ""

    @property
    def found(self) -> list:
        return [l for l in self.locations if l.matched]

    @property
    def missing(self) -> list:
        return [l for l in self.locations if not l.matched]

    @property
    def best(self):
        f = self.found
        return f[0] if f else None


# --------------------------------------------------------------------- filesystem


def _has_glob(part: str) -> bool:
    return any(c in GLOB_CHARS for c in part)


def _listdir(path: str):
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:
        return []


def ci_glob(pattern: str, limit: int = 300) -> list[str]:
    """Case-insensitive glob supporting * ? [] and ** on both Windows (C:\\...) and POSIX (/...) paths."""
    if not pattern:
        return []
    p = pattern.replace("\\", "/")
    m_drv = re.match(r"^([A-Za-z]:)/(.*)$", p)
    if m_drv:
        root = m_drv.group(1) + os.sep
        rest = m_drv.group(2)
    elif p.startswith("//"):
        # UNC share: //server/share/...
        unc_parts = [x for x in p[2:].split("/") if x]
        if len(unc_parts) < 2:
            return []
        root = os.sep * 2 + unc_parts[0] + os.sep + unc_parts[1] + os.sep
        rest = "/".join(unc_parts[2:])
    elif p.startswith("/"):
        root = "/"
        rest = p[1:]
    else:
        return []

    parts = [x for x in rest.split("/") if x]
    current = [root]
    for idx, part in enumerate(parts):
        nxt = []
        seen = set()

        def add(path_val):
            key = os.path.normcase(path_val)
            if key not in seen:
                seen.add(key)
                nxt.append(path_val)

        last = idx == len(parts) - 1
        for base in current:
            if len(nxt) > limit * 4:
                break
            if part == "**":
                add(base)
                stack = [(base, 0)]
                while stack and len(nxt) < limit * 4:
                    d, depth = stack.pop()
                    if depth >= 6:
                        continue
                    for e in _listdir(d):
                        if e.is_dir(follow_symlinks=False):
                            add(e.path)
                            stack.append((e.path, depth + 1))
            elif _has_glob(part):
                lp = part.lower()
                for e in _listdir(base):
                    if fnmatch.fnmatchcase(e.name.lower(), lp):
                        if last or e.is_dir():
                            add(e.path)
            else:
                cand = os.path.join(base, part)
                if os.path.lexists(cand):
                    add(cand)
                else:
                    lp = part.lower()
                    for e in _listdir(base):
                        if e.name.lower() == lp:
                            add(e.path)
                            break
        current = nxt
        if not current:
            return []
    return current[:limit]


def ci_resolve(path: str) -> str:
    r = ci_glob(path, limit=1)
    return r[0] if r else ""


def folder_stats(path: str, max_files: int = 4000) -> tuple[float, int, int]:
    latest, size, count = 0.0, 0, 0
    stack = [path]
    while stack and count < max_files:
        d = stack.pop()
        for e in _listdir(d):
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    size += st.st_size
                    count += 1
                    latest = max(latest, st.st_mtime)
            except OSError:
                pass
    return latest, size, count


def _non_empty(path: str) -> bool:
    _, _, n = folder_stats(path, max_files=1)
    return n > 0


def _refine(path: str) -> str:
    for sub in REFINE_SUBPATHS:
        p = ci_resolve(os.path.join(path, sub))
        if p and os.path.isdir(p):
            return p
    return path


# --------------------------------------------------------------------- resolver


class SaveResolver:
    def __init__(self, scanner: SteamScanner, manifest: Manifest):
        self.scanner = scanner
        self.manifest = manifest

    # ------------------------------------------------------------ steam-id detection
    def detect_steam_id(self, game: Game) -> tuple[int, str]:
        """For non-Steam games, look for a Steam app id in the game's files or prefix."""
        if not game.install_dir:
            return 0, ""
        roots = [game.install_dir]
        exe_dir = os.path.dirname(game.exe) if game.exe else ""
        if exe_dir and exe_dir not in roots and os.path.isdir(exe_dir):
            roots.append(exe_dir)
        visited = 0
        for root in roots:
            stack = [(root, 0)]
            while stack and visited < 2500:
                d, depth = stack.pop()
                for e in _listdir(d):
                    visited += 1
                    name = e.name.lower()
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if depth < 4:
                                stack.append((e.path, depth + 1))
                            continue
                    except OSError:
                        continue
                    sid = 0
                    if name == "steam_appid.txt":
                        sid = _read_int(e.path)
                    elif name in ("steam_emu.ini", "codex.ini", "cream_api.ini", "onlinefix.ini", "steam_api.ini",
                                  "ds.ini", "cpy.ini", "rune.ini", "skidrow.ini", "valve.ini", "configs.app.ini"):
                        sid = _read_ini_appid(e.path)
                    if sid:
                        return sid, os.path.relpath(e.path, game.install_dir)
        pfx = game.prefix
        if pfx:
            user = os.path.join(pfx, "drive_c", "users", "steamuser")
            for rel in EMULATOR_DIRS:
                base = ci_resolve(os.path.join(user, rel))
                if base:
                    ids = [int(e.name) for e in _listdir(base) if e.name.isdigit() and e.is_dir()]
                    if len(ids) == 1:
                        return ids[0], rel
        return 0, ""

    # ------------------------------------------------------------ manifest
    def _placeholders(self, game: Game) -> dict:
        ph = {
            "<storeUserId>": ["*"],
            "<storeGameId>": [str(game.appid)],
        }
        if game.install_dir:
            ph["<base>"] = [game.install_dir]
            ph["<game>"] = [game.installdir_name or os.path.basename(game.install_dir.rstrip("\\/"))]
            roots = []
            if game.kind == "steam" and game.library:
                roots.append(os.path.join(game.library.steamapps, "common"))
                roots.append(game.library.path)
            else:
                roots.append(os.path.dirname(game.install_dir.rstrip("\\/")))
            ph["<root>"] = roots + list(self.scanner.roots)
        else:
            ph["<root>"] = list(self.scanner.roots)
        pfx = game.prefix
        if game.runtime == "windows":
            ph.update({
                "<home>": [HOME],
                "<osUserName>": [getpass.getuser()],
                "<winAppData>": [get_known_folder("roaming_appdata")],
                "<winLocalAppData>": [get_known_folder("local_appdata")],
                "<winLocalAppDataLow>": [get_known_folder("local_appdata_low")],
                "<winDocuments>": [get_known_folder("documents")],
                "<winPublic>": [get_known_folder("public")],
                "<winProgramData>": [get_known_folder("program_data")],
                "<winDir>": [os.environ.get("WINDIR") or r"C:\Windows"],
            })
        elif game.runtime == "proton" and pfx:
            c = os.path.join(pfx, "drive_c")
            u = os.path.join(c, "users", "steamuser")
            ph.update({
                "<home>": [u],
                "<osUserName>": ["steamuser"],
                "<winAppData>": [os.path.join(u, "AppData", "Roaming")],
                "<winLocalAppData>": [os.path.join(u, "AppData", "Local")],
                "<winLocalAppDataLow>": [os.path.join(u, "AppData", "LocalLow")],
                "<winDocuments>": [os.path.join(u, "Documents")],
                "<winPublic>": [os.path.join(c, "users", "Public")],
                "<winProgramData>": [os.path.join(c, "ProgramData")],
                "<winDir>": [os.path.join(c, "windows")],
            })
        elif game.runtime == "native":
            ph.update({
                "<home>": [HOME],
                "<osUserName>": [getpass.getuser()],
                "<xdgData>": [os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share")],
                "<xdgConfig>": [os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")],
            })
        return ph

    @staticmethod
    def _expand(pattern: str, ph: dict) -> list[str]:
        results = [pattern]
        for key in re.findall(r"<[A-Za-z]+>", pattern):
            vals = ph.get(key)
            if not vals:
                return []
            results = [r.replace(key, v) for r in results for v in vals]
        # normalise separators, ".." and duplicate slashes while preserving drive / UNC prefixes
        out = []
        for r in results:
            if r.startswith("\\\\") or r.startswith("//"):
                rest = re.sub(r"/+", "/", r[2:].replace("\\", "/"))
                r = os.path.normpath("//" + rest)
            else:
                r = os.path.normpath(re.sub(r"/+", "/", r.replace("\\", "/")))
            if r not in out:
                out.append(r)
        return out

    def _applies(self, game: Game, when: list) -> bool:
        if not when:
            return True
        target = "windows" if game.runtime in ("proton", "windows") else "linux"
        for os_, store in when:
            if os_ and os_ != target:
                continue
            if store and store != "steam" and game.kind == "steam":
                continue
            return True
        return False

    def manifest_locations(self, game: Game, entry: dict) -> list[SaveLocation]:
        ph = self._placeholders(game)
        steam_ph = dict(ph, **{"<root>": list(self.scanner.roots)})
        locs = []
        for pattern, (tags, when) in entry.get("f", {}).items():
            if not self._applies(game, when):
                continue
            if "<root>/userdata" in pattern:
                if game.kind != "steam":
                    continue  # Steam Cloud paths don't apply to non-Steam copies
                use_ph = steam_ph
            else:
                use_ph = ph
            if game.runtime == "native":
                if "/AppData/LocalLow/" in pattern and pattern.startswith("<home>"):
                    # Unity games: Windows LocalLow/<Company>/<Game> -> ~/.config/unity3d/<Company>/<Game>
                    pattern_l = pattern.replace("<home>/AppData/LocalLow", "<xdgConfig>/unity3d", 1)
                    for concrete in self._expand(pattern_l, use_ph):
                        loc = self._location_from_pattern(concrete, pattern, set(tags))
                        if loc:
                            loc.note = "Unity path translated from the Windows location"
                            locs.append(loc)
                    continue
                if re.search(r"/(AppData|My Games|Saved Games|Library/Application Support)/", pattern):
                    continue
            elif re.search(r"<xdg|/\.config/|/\.local/share/|/Library/", pattern):
                continue
            for concrete in self._expand(pattern, use_ph):
                loc = self._location_from_pattern(concrete, pattern, set(tags))
                if loc:
                    locs.append(loc)
        return locs

    def _location_from_pattern(self, concrete: str, original: str, tags: set) -> SaveLocation | None:
        norm_slash = concrete.replace("\\", "/")
        parts = norm_slash.split("/")
        gi = next((i for i, p in enumerate(parts) if _has_glob(p)), None)
        if gi is None:
            hit = ci_resolve(concrete)
            if hit:
                if os.path.isdir(hit):
                    return SaveLocation(path=hit, source="manifest", tags=tags, matched=True, pattern=original)
                return SaveLocation(path=os.path.dirname(hit), source="manifest", tags=tags, matched=True,
                                    pattern=original, highlight=hit)
            parent = ci_resolve(os.path.dirname(concrete)) or os.path.dirname(concrete)
            looks_like_file = bool(re.search(r"\.[A-Za-z0-9]{1,5}$", parts[-1]))
            path = parent if looks_like_file else (ci_resolve(concrete) or concrete)
            return SaveLocation(path=path, source="manifest", tags=tags, matched=False, pattern=original)

        anchor_raw = "/".join(parts[:gi]) or "/"
        if re.match(r"^[A-Za-z]:$", anchor_raw):
            anchor_raw += "/"
        anchor = ci_resolve(anchor_raw) or os.path.normpath(anchor_raw)
        matches = ci_glob(concrete)
        if matches:
            folders = [m if os.path.isdir(m) else os.path.dirname(m) for m in matches]
            try:
                common = os.path.commonpath(folders)
            except ValueError:
                common = anchor
            if not os.path.normcase(common).startswith(os.path.normcase(anchor.rstrip("\\/"))):
                common = anchor
            highlight = matches[0] if len(matches) == 1 and not os.path.isdir(matches[0]) else ""
            loc = SaveLocation(path=common, source="manifest", tags=tags, matched=True, pattern=original,
                               highlight=highlight)
            # stats only for the matched files, not the whole folder
            for mpath in matches:
                if os.path.isdir(mpath):
                    mt, sz, n = folder_stats(mpath)
                else:
                    try:
                        st = os.stat(mpath)
                        mt, sz, n = st.st_mtime, st.st_size, 1
                    except OSError:
                        continue
                loc.modified = max(loc.modified, mt)
                loc.size += sz
                loc.files += n
            loc.stats_done = True
            return loc
        # Nothing matched – keep the anchor as an "expected" location
        return SaveLocation(path=anchor, source="manifest", tags=tags, matched=False, pattern=original)

    # ------------------------------------------------------------ heuristics
    def cloud_locations(self, game: Game) -> list[SaveLocation]:
        if game.kind != "steam":
            return []
        locs = []
        for u in self.scanner.users:
            ud = self.scanner.userdata_dir(u.account_id)
            if not ud:
                continue
            remote = os.path.join(ud, str(game.appid), "remote")
            if os.path.isdir(remote) and _non_empty(remote):
                locs.append(SaveLocation(path=remote, source="cloud", tags={"save"}, matched=True,
                                         note=f"Steam account: {u.label}"))
        return locs

    def emulator_locations(self, game: Game, detected: int) -> list[SaveLocation]:
        locs = []
        if game.runtime == "windows":
            # On Windows all games share %APPDATA% / Public Documents, so filter to this game's App ID(s)
            wanted = {str(game.appid)}
            if detected:
                wanted.add(str(detected))
            roaming = get_known_folder("roaming_appdata")
            local = get_known_folder("local_appdata")
            docs = get_known_folder("documents")
            pub_docs = get_known_folder("public_documents")
            bases = [
                os.path.join(roaming, "GSE Saves"),
                os.path.join(roaming, "Goldberg SteamEmu Saves"),
                os.path.join(roaming, "Goldberg UplayEmu Saves"),
                os.path.join(roaming, "SmartSteamEmu"),
                os.path.join(roaming, "CreamAPI"),
                os.path.join(roaming, "EMPRESS"),
                os.path.join(roaming, "Steam", "CODEX"),
                os.path.join(local, "SKIDROW"),
                os.path.join(docs, "CPY_SAVES"),
                os.path.join(pub_docs, "Steam", "CODEX"),
                os.path.join(pub_docs, "Steam", "RUNE"),
                os.path.join(pub_docs, "OnlineFix"),
                os.path.join(pub_docs, "EMPRESS"),
            ]
            for base in bases:
                if not base or not os.path.isdir(base):
                    continue
                for e in _listdir(base):
                    if not e.is_dir() or e.name not in wanted:
                        continue
                    note = os.path.basename(base)
                    nm = self.manifest.name_for_steam_id(int(e.name)) if e.name.isdigit() else ""
                    note += f" · app {e.name}" + (f" ({nm})" if nm else "")
                    locs.append(SaveLocation(path=e.path, source="emulator", tags={"save"},
                                             matched=_non_empty(e.path), note=note))
            return locs

        pfx = game.prefix
        if not pfx:
            return []
        c = os.path.join(pfx, "drive_c")
        bases = [os.path.join(c, "users", "steamuser", r) for r in EMULATOR_DIRS]
        bases += [os.path.join(c, "users", "Public", r) for r in PUBLIC_EMULATOR_DIRS]
        for raw in bases:
            base = ci_resolve(raw)
            if not base or not os.path.isdir(base):
                continue
            for e in _listdir(base):
                if not e.is_dir() or e.name.lower() in ("settings", "steam_settings"):
                    continue
                note = os.path.basename(base)
                if e.name.isdigit():
                    nm = self.manifest.name_for_steam_id(int(e.name))
                    note += f" · app {e.name}" + (f" ({nm})" if nm else "")
                locs.append(SaveLocation(path=e.path, source="emulator", tags={"save"},
                                         matched=_non_empty(e.path), note=note))
        return locs

    def prefix_locations(self, game: Game) -> list[SaveLocation]:
        pfx = game.prefix
        if not pfx:
            return []
        user = os.path.join(pfx, "drive_c", "users", "steamuser")
        found = []

        def scan(rel, depth=1):
            base = ci_resolve(os.path.join(user, rel))
            if not base:
                return
            for e in _listdir(base):
                if e.name.lower() in PREFIX_EXCLUDE or e.name.startswith("."):
                    continue
                try:
                    if not e.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if depth > 1:
                    kids = [k for k in _listdir(e.path) if k.is_dir() and k.name.lower() not in PREFIX_EXCLUDE]
                    if kids:
                        for k in kids:
                            if _non_empty(k.path):
                                found.append(k.path)
                        continue
                if _non_empty(e.path):
                    found.append(e.path)

        scan("AppData/Roaming")
        scan("AppData/Local")
        scan("AppData/LocalLow", depth=2)
        scan("Documents")
        scan("Documents/My Games")
        scan("Saved Games")
        scan("AppData/Roaming/RenPy")
        scan("../Public/Documents")
        scan("../../ProgramData")
        return [SaveLocation(path=_refine(os.path.normpath(p)), source="prefix", tags={"save"}, matched=True)
                for p in found]

    def windows_locations(self, game: Game, extra_names: list[str]) -> list[SaveLocation]:
        """Heuristic name-matched save search across real Windows user folders."""
        names = [n for n in [game.name, game.installdir_name] + extra_names if n]
        keys = {k for n in names for k in (normalize(n), normalize_loose(n)) if len(k) >= 3}
        if not keys:
            return []

        roaming = get_known_folder("roaming_appdata")
        local = get_known_folder("local_appdata")
        local_low = get_known_folder("local_appdata_low")
        docs = get_known_folder("documents")
        saved_games = get_known_folder("saved_games")
        pub_docs = get_known_folder("public_documents")
        prog_data = get_known_folder("program_data")

        cands = []
        for base in (
            roaming,
            local,
            docs,
            os.path.join(docs, "My Games"),
            saved_games,
            os.path.join(roaming, "RenPy"),
            os.path.join(roaming, "Godot", "app_userdata"),
            pub_docs,
            prog_data,
        ):
            if base and os.path.isdir(base):
                cands += [e for e in _listdir(base) if e.is_dir()]

        # Unity & studio-nested folders (depth 2 inside LocalLow and My Games)
        for parent in (local_low, os.path.join(docs, "My Games")):
            if not parent or not os.path.isdir(parent):
                continue
            for studio in _listdir(parent):
                if not studio.is_dir() or studio.name.lower() in PREFIX_EXCLUDE:
                    continue
                cands.append(studio)
                for sub in _listdir(studio.path):
                    if sub.is_dir() and sub.name.lower() not in PREFIX_EXCLUDE:
                        cands.append(sub)

        locs = []
        for e in cands:
            if e.name.lower() in PREFIX_EXCLUDE or e.name.startswith("."):
                continue
            fk = normalize(e.name)
            if len(fk) < 3:
                continue
            ok = False
            for k in keys:
                if fk == k:
                    ok = True
                elif min(len(fk), len(k)) >= 5 and (fk in k or k in fk) and min(len(fk), len(k)) / max(len(fk), len(k)) >= 0.5:
                    ok = True
                elif len(fk) >= 6 and difflib.SequenceMatcher(None, fk, k).ratio() >= 0.88:
                    ok = True
                if ok:
                    break
            if ok and _non_empty(e.path):
                locs.append(SaveLocation(path=_refine(e.path), source="native", tags={"save"}, matched=True,
                                         note=f"Folder name matches “{game.name}”"))
        return locs

    def native_locations(self, game: Game, extra_names: list[str]) -> list[SaveLocation]:
        names = [n for n in [game.name, game.installdir_name] + extra_names if n]
        keys = {k for n in names for k in (normalize(n), normalize_loose(n)) if len(k) >= 3}
        if not keys:
            return []
        xdg_data = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local", "share")
        xdg_conf = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
        cands = []
        for base in (xdg_data, xdg_conf, os.path.join(HOME, "Documents"), os.path.join(HOME, ".renpy"),
                     os.path.join(xdg_data, "godot", "app_userdata"), os.path.join(xdg_data, "Paradox Interactive"),
                     os.path.join(xdg_data, "feral-interactive"), os.path.join(xdg_data, "aspyr-media"),
                     os.path.join(HOME, ".klei")):
            cands += [e for e in _listdir(base) if e.is_dir()]
        for company in _listdir(os.path.join(xdg_conf, "unity3d")):
            if company.is_dir():
                cands += [e for e in _listdir(company.path) if e.is_dir()]
        cands += [e for e in _listdir(HOME) if e.name.startswith(".") and e.is_dir()]
        skip = {"steam", "valve", "applications", "icons", "fonts", "trash", "recently-used.xbel", "flatpak",
                "gnome-shell", "keyrings", "nautilus", "unity3d", "godot", "renpy", "cache", "local", "config"}
        locs = []
        for e in cands:
            if e.name.lower().lstrip(".") in skip:
                continue
            fk = normalize(e.name.lstrip("."))
            if len(fk) < 3:
                continue
            ok = False
            for k in keys:
                if fk == k:
                    ok = True
                elif min(len(fk), len(k)) >= 5 and (fk in k or k in fk) and min(len(fk), len(k)) / max(len(fk), len(k)) >= 0.5:
                    ok = True
                elif len(fk) >= 6 and difflib.SequenceMatcher(None, fk, k).ratio() >= 0.88:
                    ok = True
                if ok:
                    break
            if ok and _non_empty(e.path):
                locs.append(SaveLocation(path=_refine(e.path), source="native", tags={"save"}, matched=True,
                                         note=f"Folder name matches “{game.name}”"))
        return locs

    def gamedir_locations(self, game: Game) -> list[SaveLocation]:
        if not game.install_dir:
            return []
        locs, visited = [], 0
        stack = [(game.install_dir, 0)]
        file_hits: dict[str, str] = {}
        while stack and visited < 4000:
            d, depth = stack.pop()
            for e in _listdir(d):
                visited += 1
                try:
                    if not e.is_dir(follow_symlinks=False):
                        lname = e.name.lower()
                        if depth <= 2 and SAVE_FILE_RE.search(lname) and not lname.endswith(NOT_SAVE_EXT):
                            file_hits.setdefault(d, e.path)
                        continue
                except OSError:
                    continue
                if e.name.lower() in SAVE_DIR_NAMES:
                    if _non_empty(e.path):
                        locs.append(SaveLocation(path=e.path, source="gamedir", tags={"save"}, matched=True))
                    continue
                if depth < 3:
                    stack.append((e.path, depth + 1))
        covered = {l.path for l in locs}
        for d, f in list(file_hits.items())[:5]:
            if d not in covered:
                locs.append(SaveLocation(path=d, source="gamedir", tags={"save"}, matched=True, highlight=f,
                                         note=f"Contains {os.path.basename(f)}"))
        return locs

    # ------------------------------------------------------------ main entry
    def resolve(self, game: Game) -> SaveReport:
        report = SaveReport(locations=[])
        detected, detected_from = 0, ""
        if game.kind == "shortcut":
            detected, detected_from = self.detect_steam_id(game)
        report.detected_steam_id, report.detected_from = detected, detected_from

        mname, entry = None, None
        if self.manifest.loaded:
            if game.kind == "steam":
                mname, entry = self.manifest.by_steam_id(game.appid)
                if not entry:
                    mname, entry = self.manifest.by_name(game.name)
            else:
                if detected:
                    mname, entry = self.manifest.by_steam_id(detected)
                if not entry:
                    mname, entry = self.manifest.by_name(*_shortcut_name_candidates(game))
        report.manifest_name = mname or ""

        locs: list[SaveLocation] = []
        if entry:
            locs += self.manifest_locations(game, entry)
        locs += self.cloud_locations(game)
        locs += self.emulator_locations(game, detected)
        if game.runtime == "proton":
            locs += self.prefix_locations(game)
        elif game.runtime == "windows":
            locs += self.windows_locations(game, [mname] if mname else [])
        else:
            locs += self.native_locations(game, [mname] if mname else [])
        locs += self.gamedir_locations(game)

        # merge duplicates (same folder) keeping the most confident source
        merged: dict[str, SaveLocation] = {}
        for loc in locs:
            key = os.path.realpath(loc.path) if os.path.exists(loc.path) else os.path.normpath(loc.path)
            key = os.path.normcase(key.rstrip("\\/"))
            cur = merged.get(key)
            if cur is None:
                merged[key] = loc
                continue
            cur.tags |= loc.tags
            if loc.matched and not cur.matched:
                loc.tags = cur.tags
                merged[key] = loc
            elif loc.matched == cur.matched and PRIORITY.get(loc.source, 5) < PRIORITY.get(cur.source, 5):
                loc.tags = cur.tags
                merged[key] = loc

        # drop un-matched entries that are parents of a matched one (noise)
        final = list(merged.values())
        matched_paths = [os.path.normcase(l.path.rstrip("\\/")) for l in final if l.matched]
        final = [
            l for l in final
            if l.matched or not any(m.startswith(os.path.normcase(l.path.rstrip("\\/")) + os.sep) for m in matched_paths)
        ]
        # drop un-matched locations that are just generic roots (e.g. the install folder itself)
        generic_roots = {os.path.normcase(game.install_dir.rstrip("\\/")), os.path.normcase(HOME.rstrip("\\/"))}
        final = [l for l in final if l.matched or os.path.normcase(l.path.rstrip("\\/")) not in generic_roots]

        gdir = os.path.normcase(game.install_dir.rstrip("\\/")) + os.sep if game.install_dir else None
        for loc in final:
            if gdir and (os.path.normcase(loc.path.rstrip("\\/")) + os.sep).startswith(gdir):
                loc.in_game_dir = True
            if loc.folder_exists and not loc.stats_done:
                loc.modified, loc.size, loc.files = folder_stats(loc.path)
        final.sort(key=lambda l: l.score)
        report.locations = final
        return report


# --------------------------------------------------------------------- helpers


def _read_int(path: str) -> int:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            m = re.search(r"\d{2,10}", fh.read(64))
        return int(m.group(0)) if m else 0
    except OSError:
        return 0


def _read_ini_appid(path: str) -> int:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read(20000)
    except OSError:
        return 0
    for key in ("RealAppId", "AppId", "appid", "AppID", "GameID"):
        m = re.search(rf"^\s*{key}\s*=\s*(\d{{2,10}})", text, re.MULTILINE | re.IGNORECASE)
        if m:
            return int(m.group(1))
    return 0


def _shortcut_name_candidates(game: Game) -> list[str]:
    cands = [game.name]
    path = game.install_dir or (os.path.dirname(game.exe) if game.exe else "")
    for _ in range(4):
        cleaned = path.rstrip("\\/")
        if not cleaned or cleaned == os.path.dirname(cleaned):
            break
        base = os.path.basename(cleaned)
        if base.lower() not in GENERIC_DIR_NAMES:
            cands.append(base)
        path = os.path.dirname(cleaned)
    if game.exe:
        cands.append(os.path.splitext(os.path.basename(game.exe))[0])
    out = []
    for c in cands:
        if c and c not in out:
            out.append(c)
    return out
