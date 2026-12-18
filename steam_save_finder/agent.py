"""Headless remote save-management agent with optional PIN auth and LAN auto-discovery.

Designed to run in the background on a Steam Deck (via systemd --user) or any Linux/Windows PC
so the main Steam Save Finder app can discover it on the LAN and remotely inspect, back up,
restore, push, or pull game saves.
"""

from __future__ import annotations

import argparse
import http.server
import json
import os
import platform
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile

from . import VERSION
from .backup import BackupManager, SaveOperationError, _apply_staged_directory, _validate_zip_member
from .config import CONFIG_DIR, Config
from .gdrive import DriveError, GoogleDriveClient
from .manifest import Manifest
from .saves import SaveLocation, SaveResolver
from .steam import Game, SteamScanner
from .updater import UpdateError, apply_git_update, check_for_updates, restart_app

DEFAULT_AGENT_PORT = 8765
DISCOVERY_PORT = 48765
DISCOVERY_PROBE = b"SSF_DISCOVER_V1"
AGENT_STATE_FILE = os.path.join(CONFIG_DIR, "agent_state.json")


def _default_device_name() -> str:
    host = socket.gethostname() or "SteamSaveFinder"
    # Detect Steam Deck (SteamOS) for a friendly default name
    try:
        with open("/etc/os-release", encoding="utf-8", errors="ignore") as fh:
            if "steamos" in fh.read().lower():
                return f"Steam Deck ({host})" if host.lower() != "steamdeck" else "Steam Deck"
    except OSError:
        pass
    return host


def _local_ip_hint() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def _is_game_running(game: Game) -> bool:
    """Best-effort check on Linux/SteamOS to avoid overwriting saves while a game is open."""
    if sys.platform != "linux":
        return False
    target_id = str(game.appid)
    inst = os.path.realpath(game.install_dir) if game.install_dir else ""
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/environ", "rb") as fh:
                    env_bytes = fh.read(32768)
                if f"SteamAppId={target_id}".encode() in env_bytes or f"SteamGameId={target_id}".encode() in env_bytes:
                    return True
                if inst:
                    with open(f"/proc/{pid}/cmdline", "rb") as fh:
                        cmd = fh.read(4096).decode("utf-8", errors="ignore")
                    if inst in cmd:
                        return True
            except OSError:
                continue
    except OSError:
        pass
    return False


def _serialize_game(g: Game) -> dict:
    return {
        "uid": g.uid,
        "kind": g.kind,
        "appid": g.appid,
        "gameid64": g.gameid64,
        "name": g.name,
        "runtime": g.runtime,
        "compat_tool": g.compat_tool,
        "category": g.category,
        "install_dir": g.install_dir,
        "installdir_name": g.installdir_name,
        "mount": g.library.mount if g.library else "",
        "size_on_disk": g.size_on_disk,
        "last_played": g.last_played,
        "is_tool": g.is_tool,
        "has_prefix": bool(g.prefix),
        "art_slots": sorted(g.art.keys()),
    }


def _serialize_loc(l: SaveLocation) -> dict:
    return {
        "path": l.path,
        "source": l.source,
        "tags": sorted(l.tags),
        "matched": l.matched,
        "note": l.note,
        "pattern": l.pattern,
        "highlight": l.highlight,
        "modified": l.modified,
        "size": l.size,
        "files": l.files,
        "folder_exists": l.folder_exists,
        "is_config_only": l.is_config_only,
    }


class AgentServer:
    """HTTP + UDP discovery server for remote Steam Save Finder management."""

    def __init__(
        self,
        host: str = "0.0.0.0",
        port: int = DEFAULT_AGENT_PORT,
        require_pin: bool = False,
        pin: str = "",
        device_name: str = "",
        config: Config | None = None,
        scanner: SteamScanner | None = None,
        manifest: Manifest | None = None,
        backups: BackupManager | None = None,
        gdrive: GoogleDriveClient | None = None,
        enable_discovery: bool = True,
        headless: bool = False,
    ):
        self.config = config or Config.load()
        self.host = host
        self.port = port
        self.require_pin = require_pin
        self.device_name = (device_name or self.config.agent_name or _default_device_name()).strip()
        self.enable_discovery = enable_discovery
        self.headless = headless

        self._state = self._load_state()
        self.device_id: str = self._state["device_id"]
        self.tokens: set[str] = set(self._state.get("tokens", []))

        if pin:
            self.pin = pin.strip()
        elif self.config.agent_pin:
            self.pin = self.config.agent_pin.strip()
        elif require_pin:
            self.pin = f"{secrets.randbelow(900000) + 100000}"
        else:
            self.pin = ""

        self.manifest = manifest or Manifest()
        if not self.manifest.loaded:
            self.manifest.load_cache()
        self.scanner = scanner or SteamScanner(extra_libraries=self.config.extra_libraries)
        if not self.scanner.games:
            self.scanner.scan()
        self.resolver = SaveResolver(self.scanner, self.manifest)
        self.backups = backups or BackupManager(self.config.effective_backup_dir)
        self.gdrive = gdrive or GoogleDriveClient(self.config.gdrive_client_id, self.config.gdrive_client_secret)

        self._lock = threading.Lock()
        self._httpd: http.server.ThreadingHTTPServer | None = None
        self._http_thread: threading.Thread | None = None
        self._disc_thread: threading.Thread | None = None
        self._stop_evt = threading.Event()

    def _load_state(self) -> dict:
        try:
            with open(AGENT_STATE_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get("device_id"):
                return data
        except (OSError, ValueError):
            pass
        state = {"device_id": secrets.token_hex(8), "tokens": []}
        self._save_state(state)
        return state

    def _save_state(self, state: dict | None = None) -> None:
        st = state if state is not None else {"device_id": self.device_id, "tokens": sorted(self.tokens)}
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            with open(AGENT_STATE_FILE, "w", encoding="utf-8") as fh:
                json.dump(st, fh, indent=2)
            try:
                os.chmod(AGENT_STATE_FILE, 0o600)
            except OSError:
                pass
        except OSError:
            pass

    @property
    def bound_port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else self.port

    @property
    def is_running(self) -> bool:
        return self._httpd is not None and not self._stop_evt.is_set()

    def announcement_payload(self) -> bytes:
        return json.dumps({
            "service": "steam-save-finder",
            "device_id": self.device_id,
            "name": self.device_name,
            "platform": platform.system().lower(),
            "port": self.bound_port,
            "pin_required": self.require_pin,
            "version": VERSION,
        }).encode("utf-8")

    def find_game(self, kind: str, appid: int) -> Game | None:
        with self._lock:
            for g in self.scanner.games:
                if g.kind == kind and g.appid == appid:
                    return g
        return None

    def rescan(self) -> int:
        with self._lock:
            self.scanner = SteamScanner(extra_libraries=self.config.extra_libraries)
            self.scanner.scan()
            self.resolver = SaveResolver(self.scanner, self.manifest)
            return len(self.scanner.games)

    # ------------------------------------------------------------ lifecycle
    def start(self) -> None:
        if self._httpd is not None:
            return
        self._stop_evt.clear()
        agent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _send_json(self, code: int, obj: dict):
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read_json(self) -> dict:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                try:
                    return json.loads(raw.decode("utf-8"))
                except ValueError:
                    return {}

            def _check_auth(self) -> bool:
                if not agent.require_pin:
                    return True
                hdr = self.headers.get("Authorization", "")
                if hdr.startswith("Bearer "):
                    tok = hdr[7:].strip()
                    if tok in agent.tokens:
                        return True
                self._send_json(401, {"error": "Authentication required. Pair with PIN first."})
                return False

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path.rstrip("/")
                qs = urllib.parse.parse_qs(parsed.query)

                if path == "/api/info":
                    self._send_json(200, {
                        "device_id": agent.device_id,
                        "name": agent.device_name,
                        "platform": platform.system().lower(),
                        "version": VERSION,
                        "pin_required": agent.require_pin,
                        "game_count": sum(1 for g in agent.scanner.games if not g.is_tool),
                        "libraries": [
                            {"path": l.path, "mount": l.mount, "online": l.online, "game_count": l.game_count}
                            for l in agent.scanner.libraries
                        ],
                    })
                    return

                if not self._check_auth():
                    return

                if path == "/api/games":
                    include_tools = qs.get("tools", ["0"])[0] == "1"
                    games = [
                        _serialize_game(g)
                        for g in agent.scanner.games
                        if include_tools or not g.is_tool
                    ]
                    self._send_json(200, {"games": games})
                    return

                if path == "/api/gdrive/status":
                    self._send_json(200, {
                        "configured": agent.gdrive.is_configured,
                        "signed_in": agent.gdrive.is_signed_in,
                        "user_email": agent.gdrive.user_email,
                        "auto_upload": agent.config.gdrive_auto_upload,
                    })
                    return

                if path == "/api/update/check":
                    try:
                        info = check_for_updates()
                    except UpdateError as exc:
                        self._send_json(500, {"error": str(exc)})
                        return
                    self._send_json(200, {
                        "available": info.available,
                        "mode": info.mode,
                        "current_version": info.current_version,
                        "latest_version": info.latest_version,
                        "branch": info.branch,
                        "summary": info.summary,
                        "highlights": info.highlights,
                        "headless": agent.headless,
                    })
                    return

                if path == "/api/backups":
                    recs = agent.backups.list_backups(None)
                    self._send_json(200, {
                        "backups": [
                            {
                                "id": r.id,
                                "game_uid": r.game_uid,
                                "game_name": r.game_name,
                                "game_kind": r.game_kind,
                                "appid": r.appid,
                                "created_at": r.created_at,
                                "note": r.note,
                                "auto_safety": r.auto_safety,
                                "total_files": r.total_files,
                                "total_size": r.total_size,
                                "archive_size": r.archive_size,
                            }
                            for r in recs
                        ]
                    })
                    return

                parts = [p for p in path.split("/") if p]
                # /api/games/<kind>/<appid>/backups/<backup_id>/download
                if (
                    len(parts) == 7
                    and parts[0] == "api"
                    and parts[1] == "games"
                    and parts[4] == "backups"
                    and parts[6] == "download"
                ):
                    kind, appid_s, bid = parts[2], parts[3], urllib.parse.unquote(parts[5])
                    if not appid_s.isdigit():
                        self._send_json(400, {"error": "Invalid appid"})
                        return
                    game = agent.find_game(kind, int(appid_s))
                    recs = agent.backups.list_backups(game) if game else agent.backups.list_backups(None)
                    rec = next((r for r in recs if r.id == bid), None)
                    if not rec or not os.path.isfile(rec.archive_path):
                        self._send_json(404, {"error": "Backup archive not found"})
                        return
                    try:
                        size = os.path.getsize(rec.archive_path)
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip")
                        self.send_header("Content-Length", str(size))
                        self.send_header("Content-Disposition", f'attachment; filename="{rec.id}"')
                        self.end_headers()
                        with open(rec.archive_path, "rb") as fh:
                            shutil.copyfileobj(fh, self.wfile)
                    except OSError:
                        self._send_json(500, {"error": "Could not read backup archive"})
                    return
                # /api/games/<kind>/<appid>/art/<slot>
                if len(parts) == 6 and parts[0] == "api" and parts[1] == "games" and parts[4] == "art":
                    kind, appid_s, slot = parts[2], parts[3], parts[5]
                    if not appid_s.isdigit() or slot not in ("header", "hero", "portrait", "logo", "icon"):
                        self._send_json(400, {"error": "Invalid artwork request"})
                        return
                    game = agent.find_game(kind, int(appid_s))
                    if not game:
                        self._send_json(404, {"error": "Game not found"})
                        return
                    art_path = game.art.get(slot)
                    if not art_path or not os.path.isfile(art_path):
                        self._send_json(404, {"error": "Artwork not available"})
                        return
                    ext = os.path.splitext(art_path)[1].lower()
                    ctype = {
                        ".jpg": "image/jpeg",
                        ".jpeg": "image/jpeg",
                        ".png": "image/png",
                        ".webp": "image/webp",
                        ".ico": "image/x-icon",
                    }.get(ext, "application/octet-stream")
                    try:
                        size = os.path.getsize(art_path)
                        self.send_response(200)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(size))
                        self.send_header("Cache-Control", "max-age=86400")
                        self.end_headers()
                        with open(art_path, "rb") as fh:
                            shutil.copyfileobj(fh, self.wfile)
                    except OSError:
                        self._send_json(500, {"error": "Could not read artwork file"})
                    return

                # /api/games/<kind>/<appid>/<action>
                if len(parts) == 5 and parts[0] == "api" and parts[1] == "games":
                    kind, appid_s, action = parts[2], parts[3], parts[4]
                    if not appid_s.isdigit():
                        self._send_json(400, {"error": "Invalid appid"})
                        return
                    game = agent.find_game(kind, int(appid_s))
                    if not game:
                        self._send_json(404, {"error": "Game not found on this device"})
                        return

                    if action == "saves":
                        rep = agent.resolver.resolve(game)
                        self._send_json(200, {
                            "game": _serialize_game(game),
                            "manifest_name": rep.manifest_name,
                            "detected_steam_id": rep.detected_steam_id,
                            "detected_from": rep.detected_from,
                            "running": _is_game_running(game),
                            "locations": [_serialize_loc(l) for l in rep.locations],
                        })
                        return

                    if action == "backups":
                        recs = agent.backups.list_backups(game)
                        self._send_json(200, {
                            "backups": [
                                {
                                    "id": r.id,
                                    "created_at": r.created_at,
                                    "note": r.note,
                                    "auto_safety": r.auto_safety,
                                    "total_files": r.total_files,
                                    "total_size": r.total_size,
                                    "archive_size": r.archive_size,
                                }
                                for r in recs
                            ]
                        })
                        return

                    if action == "pull":
                        save_path = qs.get("path", [""])[0]
                        rep = agent.resolver.resolve(game)
                        if save_path:
                            allowed = {os.path.realpath(l.path) for l in rep.found if l.folder_exists}
                            if os.path.realpath(save_path) not in allowed:
                                self._send_json(403, {"error": "Requested path is not a detected save folder for this game"})
                                return
                            target_dir = save_path
                        else:
                            if not rep.best or not rep.best.folder_exists:
                                self._send_json(404, {"error": "No existing save folder found for this game"})
                                return
                            target_dir = rep.best.path

                        fd, tmp_zip = tempfile.mkstemp(prefix="ssf_pull_", suffix=".zip")
                        os.close(fd)
                        try:
                            file_count = 0
                            base = os.path.realpath(target_dir)
                            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                                for root_d, _dirs, files in os.walk(base):
                                    for fn in files:
                                        fp = os.path.join(root_d, fn)
                                        if os.path.islink(fp):
                                            continue
                                        rel = os.path.relpath(fp, base).replace(os.sep, "/")
                                        zf.write(fp, rel)
                                        file_count += 1
                            if file_count == 0:
                                self._send_json(404, {"error": "Save folder is empty"})
                                return
                            size = os.path.getsize(tmp_zip)
                            self.send_response(200)
                            self.send_header("Content-Type", "application/zip")
                            self.send_header("Content-Length", str(size))
                            self.send_header("X-SSF-Source-Path", target_dir)
                            self.send_header("X-SSF-File-Count", str(file_count))
                            self.end_headers()
                            with open(tmp_zip, "rb") as fh:
                                shutil.copyfileobj(fh, self.wfile)
                        finally:
                            try:
                                os.unlink(tmp_zip)
                            except OSError:
                                pass
                        return

                self._send_json(404, {"error": "Not found"})

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                path = parsed.path.rstrip("/")
                qs = urllib.parse.parse_qs(parsed.query)

                if path == "/api/pair":
                    body = self._read_json()
                    if agent.require_pin:
                        given = str(body.get("pin") or "").strip()
                        if not given or not secrets.compare_digest(given, agent.pin):
                            self._send_json(403, {"error": "Invalid pairing PIN"})
                            return
                    tok = secrets.token_urlsafe(32)
                    agent.tokens.add(tok)
                    agent._save_state()
                    self._send_json(200, {
                        "token": tok,
                        "device_id": agent.device_id,
                        "name": agent.device_name,
                    })
                    return

                if not self._check_auth():
                    return

                if path == "/api/rescan":
                    count = agent.rescan()
                    self._send_json(200, {"count": count})
                    return

                if path == "/api/gdrive/config":
                    body = self._read_json()
                    cid = str(body.get("client_id") or "").strip()
                    csec = str(body.get("client_secret") or "").strip()
                    tok = body.get("token") if isinstance(body.get("token"), dict) else None
                    has_auto = "auto_upload" in body
                    if not cid and not tok and not has_auto:
                        self._send_json(400, {"error": "Provide client_id, an OAuth token bundle, or auto_upload."})
                        return
                    with agent._lock:
                        if cid:
                            agent.config.gdrive_client_id = cid
                            agent.config.gdrive_client_secret = csec
                        if has_auto:
                            agent.config.gdrive_auto_upload = bool(body.get("auto_upload"))
                        agent.config.save()
                        if cid or tok:
                            agent.gdrive.import_auth_bundle(
                                agent.config.gdrive_client_id,
                                agent.config.gdrive_client_secret,
                                tok,
                            )
                    self._send_json(200, {
                        "configured": agent.gdrive.is_configured,
                        "signed_in": agent.gdrive.is_signed_in,
                        "user_email": agent.gdrive.user_email,
                        "auto_upload": agent.config.gdrive_auto_upload,
                    })
                    return

                if path == "/api/gdrive/signout":
                    with agent._lock:
                        agent.gdrive.sign_out()
                    self._send_json(200, {"signed_in": False})
                    return

                if path == "/api/update/apply":
                    try:
                        info = check_for_updates()
                    except UpdateError as exc:
                        self._send_json(500, {"error": str(exc)})
                        return
                    if not info.available:
                        self._send_json(200, {
                            "updated": False,
                            "restarting": False,
                            "message": f"Already up to date ({info.current_version}).",
                        })
                        return
                    if info.mode != "git":
                        self._send_json(400, {
                            "error": "Remote auto-update requires a git checkout on the remote device.",
                        })
                        return
                    try:
                        msg = apply_git_update(info)
                    except UpdateError as exc:
                        self._send_json(500, {"error": str(exc)})
                        return

                    will_restart = bool(agent.headless)
                    self._send_json(200, {
                        "updated": True,
                        "restarting": will_restart,
                        "message": msg,
                    })
                    if will_restart:
                        def _delayed_restart():
                            time.sleep(0.5)
                            try:
                                agent.stop()
                            except Exception:
                                pass
                            if os.environ.get("INVOCATION_ID"):
                                # Under systemd (Restart=on-failure), a non-zero exit triggers a clean restart.
                                os._exit(42)
                            restart_app()
                            os._exit(0)

                        threading.Thread(target=_delayed_restart, daemon=True).start()
                    return

                parts = [p for p in path.split("/") if p]
                if len(parts) == 5 and parts[0] == "api" and parts[1] == "games":
                    kind, appid_s, action = parts[2], parts[3], parts[4]
                    if not appid_s.isdigit():
                        self._send_json(400, {"error": "Invalid appid"})
                        return
                    game = agent.find_game(kind, int(appid_s))
                    if not game:
                        self._send_json(404, {"error": "Game not found on this device"})
                        return

                    if action == "backup":
                        body = self._read_json()
                        note = str(body.get("note") or "Remote backup")
                        rep = agent.resolver.resolve(game)
                        locs = [l for l in rep.found if l.folder_exists and not l.is_config_only]
                        if not locs:
                            locs = [l for l in rep.found if l.folder_exists]
                        try:
                            rec = agent.backups.create_backup(game, locs, note=note)
                        except SaveOperationError as exc:
                            self._send_json(400, {"error": str(exc)})
                            return
                        cloud_uploaded = False
                        cloud_error = ""
                        want_cloud = bool(body.get("upload_to_drive")) or agent.config.gdrive_auto_upload
                        if want_cloud and agent.gdrive.is_signed_in:
                            try:
                                agent.gdrive.upload_backup(rec)
                                cloud_uploaded = True
                            except DriveError as exc:
                                cloud_error = str(exc)
                        self._send_json(200, {
                            "id": rec.id,
                            "total_files": rec.total_files,
                            "total_size": rec.total_size,
                            "archive_size": rec.archive_size,
                            "cloud_uploaded": cloud_uploaded,
                            "cloud_error": cloud_error,
                        })
                        return

                    if action == "restore":
                        if _is_game_running(game):
                            self._send_json(409, {"error": f"{game.name} is currently running on {agent.device_name}. Close it first."})
                            return
                        body = self._read_json()
                        bid = str(body.get("backup_id") or "")
                        clean = bool(body.get("clean_replace", False))
                        safety = bool(body.get("safety_backup", True))
                        recs = agent.backups.list_backups(game)
                        rec = next((r for r in recs if r.id == bid), None)
                        if not rec:
                            self._send_json(404, {"error": "Backup archive not found"})
                            return
                        try:
                            res = agent.backups.restore_backup(rec, game=game, clean_replace=clean, create_safety_backup=safety)
                        except SaveOperationError as exc:
                            self._send_json(400, {"error": str(exc)})
                            return
                        self._send_json(200, {
                            "files_copied": res.files_copied,
                            "bytes_copied": res.bytes_copied,
                            "destination": res.destination,
                            "safety_backup": res.safety_backup.id if res.safety_backup else "",
                            "warnings": res.warnings,
                        })
                        return

                    if action == "delete_backup":
                        body = self._read_json()
                        bid = str(body.get("backup_id") or "")
                        recs = agent.backups.list_backups(game)
                        rec = next((r for r in recs if r.id == bid), None)
                        if not rec:
                            self._send_json(404, {"error": "Backup archive not found"})
                            return
                        try:
                            agent.backups.delete_backup(rec)
                        except SaveOperationError as exc:
                            self._send_json(400, {"error": str(exc)})
                            return
                        self._send_json(200, {"deleted": bid})
                        return

                    if action == "push":
                        if _is_game_running(game):
                            self._send_json(409, {"error": f"{game.name} is currently running on {agent.device_name}. Close it before syncing saves."})
                            return
                        dest_path = qs.get("path", [""])[0]
                        clean = qs.get("clean", ["0"])[0] == "1"
                        safety = qs.get("safety", ["1"])[0] != "0"

                        rep = agent.resolver.resolve(game)
                        if dest_path:
                            allowed = {os.path.normcase(os.path.normpath(l.path)) for l in rep.locations}
                            if os.path.normcase(os.path.normpath(dest_path)) not in allowed:
                                self._send_json(403, {"error": "Target path is not a known save location for this game"})
                                return
                        else:
                            if rep.best:
                                dest_path = rep.best.path
                            elif rep.missing:
                                dest_path = rep.missing[0].path
                            else:
                                self._send_json(400, {"error": "No known save folder on target device for this game"})
                                return

                        length = int(self.headers.get("Content-Length") or 0)
                        if length <= 0:
                            self._send_json(400, {"error": "Empty upload body"})
                            return

                        fd, tmp_zip = tempfile.mkstemp(prefix="ssf_push_", suffix=".zip")
                        staging = tempfile.mkdtemp(prefix="ssf_push_stage_")
                        try:
                            with os.fdopen(fd, "wb") as out_f:
                                rem = length
                                while rem > 0:
                                    chunk = self.rfile.read(min(256 * 1024, rem))
                                    if not chunk:
                                        break
                                    out_f.write(chunk)
                                    rem -= len(chunk)

                            with zipfile.ZipFile(tmp_zip, "r") as zf:
                                bad = zf.testzip()
                                if bad is not None:
                                    self._send_json(400, {"error": f"Uploaded archive is corrupted ({bad})"})
                                    return
                                members = [n for n in zf.namelist() if not n.endswith("/")]
                                if not members:
                                    self._send_json(400, {"error": "Uploaded save archive is empty"})
                                    return
                                for m in members:
                                    out_file = _validate_zip_member(m, staging)
                                    os.makedirs(os.path.dirname(out_file), exist_ok=True)
                                    with zf.open(m, "r") as sf, open(out_file, "wb") as df:
                                        shutil.copyfileobj(sf, df)

                            safety_id = ""
                            if safety and os.path.isdir(dest_path) and os.listdir(dest_path):
                                srec = agent.backups.create_backup(
                                    game,
                                    [SaveLocation(path=dest_path, source="manifest", tags={"save"}, matched=True)],
                                    note="Auto-backup before remote sync",
                                    auto_safety=True,
                                )
                                safety_id = srec.id

                            os.makedirs(dest_path, exist_ok=True)
                            copied, nbytes, warns = _apply_staged_directory(staging, dest_path, clean)
                            self._send_json(200, {
                                "files_copied": copied,
                                "bytes_copied": nbytes,
                                "destination": dest_path,
                                "safety_backup": safety_id,
                                "warnings": warns,
                            })
                        except (zipfile.BadZipFile, SaveOperationError, OSError) as exc:
                            self._send_json(400, {"error": str(exc)})
                        finally:
                            try:
                                os.unlink(tmp_zip)
                            except OSError:
                                pass
                            shutil.rmtree(staging, ignore_errors=True)
                        return

                self._send_json(404, {"error": "Not found"})

        class ReusableServer(http.server.ThreadingHTTPServer):
            allow_reuse_address = True

        self._httpd = ReusableServer((self.host, self.port), Handler)
        self._http_thread = threading.Thread(target=self._httpd.serve_forever, name="ssf-agent-http", daemon=True)
        self._http_thread.start()

        if self.enable_discovery:
            self._disc_thread = threading.Thread(target=self._discovery_loop, name="ssf-agent-udp", daemon=True)
            self._disc_thread.start()

    def _discovery_loop(self) -> None:
        """Respond to LAN UDP discovery probes and broadcast periodic presence beacons."""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if hasattr(socket, "SO_REUSEPORT"):
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
                except OSError:
                    pass
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("", DISCOVERY_PORT))
            sock.settimeout(1.0)
        except OSError:
            sock.close()
            return

        last_beacon = 0.0
        try:
            while not self._stop_evt.is_set():
                now = time.time()
                if now - last_beacon >= 15.0:
                    try:
                        sock.sendto(self.announcement_payload(), ("255.255.255.255", DISCOVERY_PORT))
                    except OSError:
                        pass
                    last_beacon = now
                try:
                    data, addr = sock.recvfrom(1024)
                    if data.strip() == DISCOVERY_PROBE:
                        sock.sendto(self.announcement_payload(), addr)
                except socket.timeout:
                    continue
                except OSError:
                    break
        finally:
            sock.close()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


def run_agent_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="steam-save-finder --agent", description="Run the Steam Save Finder remote agent.")
    parser.add_argument("--agent", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=None, help=f"HTTP API port (default: {DEFAULT_AGENT_PORT})")
    parser.add_argument("--name", default="", help="Friendly device name advertised on the LAN")
    pin_group = parser.add_mutually_exclusive_group()
    pin_group.add_argument("--no-pin", action="store_true", help="Allow LAN connections without a pairing PIN")
    pin_group.add_argument("--pin", default="", help="Require a specific pairing PIN (or 'auto' for a random 6-digit PIN)")
    parser.add_argument("--update", action="store_true", help="Check for and apply git updates, then exit")
    args = parser.parse_args(argv)

    if args.update:
        try:
            info = check_for_updates()
            if not info.available:
                print(f"Already up to date ({info.current_version}).")
                return 0
            if info.mode != "git":
                print(f"Update available ({info.latest_version}), but this install is not a git repo.")
                return 1
            msg = apply_git_update(info)
            print(msg)
            return 0
        except UpdateError as exc:
            print(f"Update failed: {exc}", file=sys.stderr)
            return 1

    cfg = Config.load()
    port = args.port or cfg.agent_port or DEFAULT_AGENT_PORT
    if args.no_pin:
        require_pin, pin = False, ""
    elif args.pin:
        require_pin = True
        pin = "" if args.pin.lower() == "auto" else args.pin
    else:
        require_pin = cfg.agent_require_pin
        pin = cfg.agent_pin

    server = AgentServer(
        host=args.host,
        port=port,
        require_pin=require_pin,
        pin=pin,
        device_name=args.name or cfg.agent_name,
        config=cfg,
        headless=True,
    )
    server.start()
    ip = _local_ip_hint()
    print(f"Steam Save Finder Agent running on http://{ip}:{server.bound_port}")
    print(f"Device name: {server.device_name}")
    print(f"Games indexed: {sum(1 for g in server.scanner.games if not g.is_tool)}")
    if server.require_pin:
        print(f"Pairing PIN: {server.pin}")
    else:
        print("Pairing PIN: disabled (open LAN access)")
    print("Press Ctrl+C to stop.")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping agent...")
    finally:
        server.stop()
    return 0
