"""Ludusavi community save-location manifest: download, compact cache and lookup.

The manifest (https://github.com/mtkennerly/ludusavi-manifest) is built from PCGamingWiki
and lists where ~50k games keep their save files, keyed by name and Steam app id.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request

MANIFEST_URL = "https://raw.githubusercontent.com/mtkennerly/ludusavi-manifest/master/data/manifest.yaml"
CACHE_DIR = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "steam-save-finder")
CACHE_FILE = os.path.join(CACHE_DIR, "manifest.json")
CACHE_VERSION = 2
MAX_AGE = 7 * 24 * 3600

_VERSION_RE = re.compile(r"[ ._\-]+v?\d+(?:[._]\d+)+[a-z]?\b.*$", re.IGNORECASE)
_EDITION_RE = re.compile(
    r"\b(game of the year|goty|definitive|deluxe|complete|enhanced|remastered|ultimate|"
    r"anniversary|director'?s cut|gold|premium|special|collector'?s)( edition)?\b",
    re.IGNORECASE,
)


def normalize(name: str) -> str:
    n = name.lower().replace("&", "and")
    n = re.sub(r"[™®©]", "", n)
    return re.sub(r"[^a-z0-9]", "", n)


def normalize_loose(name: str) -> str:
    """Strip version numbers, edition suffixes and file extensions before normalizing."""
    n = re.sub(r"\.(exe|x86_64|x86|sh|bat)$", "", name, flags=re.IGNORECASE)
    n = _VERSION_RE.sub("", n)
    n = re.sub(r"[ ._\-]+(build|update|repack|portable)\b.*$", "", n, flags=re.IGNORECASE)
    n = _EDITION_RE.sub("", n)
    # CamelCase / dotted names -> words
    n = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", n).replace(".", " ").replace("_", " ")
    return normalize(n)


class Manifest:
    def __init__(self):
        self.games: dict[str, dict] = {}
        self.steam: dict[int, str] = {}
        self.norm: dict[str, str] = {}
        self.fetched = 0.0
        self.loaded = False
        self.error = ""
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- cache io
    def load_cache(self) -> bool:
        try:
            with open(CACHE_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return False
        if data.get("version") != CACHE_VERSION:
            return False
        self._apply(data)
        return True

    def _apply(self, data: dict):
        games = data.get("games", {})
        steam = {int(k): v for k, v in data.get("steam", {}).items()}
        norm = {}
        for name in games:
            norm.setdefault(normalize(name), name)
        for alias, target in data.get("aliases", {}).items():
            if target in games:
                norm.setdefault(normalize(alias), target)
        with self._lock:
            self.games, self.steam, self.norm = games, steam, norm
            self.fetched = data.get("fetched", 0)
            self.etag = data.get("etag", "")
            self.loaded = True

    @property
    def stale(self) -> bool:
        return not self.loaded or (time.time() - self.fetched) > MAX_AGE

    # ---------------------------------------------------------------- download
    def update(self, progress=None, force=False) -> bool:
        """Download + compact the manifest. progress(fraction, text) is called from this thread."""
        try:
            import yaml  # noqa
        except ImportError:
            self.error = "PyYAML is not installed (sudo apt install python3-yaml)"
            return False

        def report(frac, text):
            if progress:
                progress(frac, text)

        try:
            report(0.0, "Downloading save-location database…")
            req = urllib.request.Request(MANIFEST_URL, headers={"User-Agent": "steam-save-finder"})
            etag = getattr(self, "etag", "")
            if etag and not force and self.loaded:
                req.add_header("If-None-Match", etag)
            try:
                resp = urllib.request.urlopen(req, timeout=30)
            except urllib.error.HTTPError as e:
                if e.code == 304:  # unchanged; just bump timestamp
                    self._touch_cache()
                    report(1.0, "Save database is up to date")
                    return True
                raise
            total = int(resp.headers.get("Content-Length") or 0)
            new_etag = resp.headers.get("ETag", "")
            chunks, got = [], 0
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                chunks.append(chunk)
                got += len(chunk)
                if total:
                    report(0.6 * got / total, f"Downloading save-location database… {got // 1048576} / {total // 1048576} MB")
            raw = b"".join(chunks)
            report(0.62, "Processing save-location database (this takes a few seconds)…")
            data = self._compact(raw, new_etag)
            report(0.95, "Saving cache…")
            os.makedirs(CACHE_DIR, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=CACHE_DIR, suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, separators=(",", ":"))
            os.replace(tmp, CACHE_FILE)
            self._apply(data)
            self.error = ""
            report(1.0, "Save database updated")
            return True
        except Exception as e:  # network errors, parse errors...
            self.error = f"Could not update save database: {e}"
            return False

    def _touch_cache(self):
        try:
            with open(CACHE_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            data["fetched"] = time.time()
            with open(CACHE_FILE, "w", encoding="utf-8") as fh:
                json.dump(data, fh, separators=(",", ":"))
            self.fetched = data["fetched"]
        except (OSError, ValueError):
            pass

    @staticmethod
    def _compact(raw: bytes, etag: str) -> dict:
        import yaml

        loader = getattr(yaml, "CSafeLoader", None) or getattr(yaml, "CLoader", None) or yaml.SafeLoader
        doc = yaml.load(raw, Loader=loader) or {}
        games, steam, aliases = {}, {}, {}
        for name, info in doc.items():
            if not isinstance(info, dict):
                continue
            if info.get("alias"):
                aliases[name] = info["alias"]
                continue
            files = info.get("files") or {}
            if not files:
                continue
            f = {}
            for path, meta in files.items():
                meta = meta or {}
                when = [[w.get("os", ""), w.get("store", "")] for w in (meta.get("when") or []) if isinstance(w, dict)]
                f[path] = [meta.get("tags") or [], when]
            entry = {"f": f}
            inst = list((info.get("installDir") or {}).keys())
            if inst:
                entry["i"] = inst
            games[name] = entry
            sid = (info.get("steam") or {}).get("id")
            if isinstance(sid, int):
                steam.setdefault(str(sid), name)
            for extra in (info.get("id") or {}).get("steamExtra") or []:
                if isinstance(extra, int):
                    steam.setdefault(str(extra), name)
        return {
            "version": CACHE_VERSION,
            "fetched": time.time(),
            "etag": etag,
            "games": games,
            "steam": steam,
            "aliases": aliases,
        }

    # ---------------------------------------------------------------- lookup
    def by_steam_id(self, appid: int):
        name = self.steam.get(appid)
        if name and name in self.games:
            return name, self.games[name]
        return None, None

    def by_name(self, *candidates: str):
        for cand in candidates:
            if not cand:
                continue
            for key in (normalize(cand), normalize_loose(cand)):
                if len(key) < 3:
                    continue
                name = self.norm.get(key)
                if name:
                    return name, self.games[name]
        return None, None

    def name_for_steam_id(self, appid: int) -> str:
        return self.steam.get(appid, "")
