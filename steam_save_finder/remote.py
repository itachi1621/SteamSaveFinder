"""LAN auto-discovery and HTTP client for talking to remote Steam Save Finder agents."""

from __future__ import annotations

import difflib
import json
import os
import shutil
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass

from .agent import DEFAULT_AGENT_PORT, DISCOVERY_PORT, DISCOVERY_PROBE
from .backup import BackupManager, OperationResult, SaveOperationError, _apply_staged_directory, _validate_zip_member
from .manifest import CACHE_DIR, normalize, normalize_loose
from .saves import SaveLocation, SaveReport
from .steam import Game, Library


class RemoteError(Exception):
    """Raised when communicating with a remote Steam Save Finder agent fails."""


@dataclass
class RemoteDevice:
    device_id: str
    name: str
    host: str
    port: int = DEFAULT_AGENT_PORT
    platform: str = ""
    pin_required: bool = False
    version: str = ""
    token: str = ""
    manual: bool = False

    def to_dict(self) -> dict:
        return {
            "device_id": self.device_id,
            "name": self.name,
            "host": self.host,
            "port": self.port,
            "platform": self.platform,
            "pin_required": self.pin_required,
            "token": self.token,
            "manual": self.manual,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "RemoteDevice":
        return cls(
            device_id=str(d.get("device_id") or ""),
            name=str(d.get("name") or d.get("host") or "Remote Device"),
            host=str(d.get("host") or ""),
            port=int(d.get("port") or DEFAULT_AGENT_PORT),
            platform=str(d.get("platform") or ""),
            pin_required=bool(d.get("pin_required", False)),
            token=str(d.get("token") or ""),
            manual=bool(d.get("manual", False)),
        )


def discover_lan_agents(timeout: float = 1.6, ignore_device_id: str = "") -> list[RemoteDevice]:
    """Broadcast a UDP discovery probe on the LAN and collect responses from running agents."""
    found: dict[str, RemoteDevice] = {}
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.25)
        try:
            sock.sendto(DISCOVERY_PROBE, ("255.255.255.255", DISCOVERY_PORT))
        except OSError:
            pass

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                info = json.loads(data.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if info.get("service") != "steam-save-finder":
                continue
            dev_id = str(info.get("device_id") or "")
            if ignore_device_id and dev_id == ignore_device_id:
                continue
            host = addr[0]
            port = int(info.get("port") or DEFAULT_AGENT_PORT)
            key = dev_id or f"{host}:{port}"
            found[key] = RemoteDevice(
                device_id=dev_id,
                name=str(info.get("name") or host),
                host=host,
                port=port,
                platform=str(info.get("platform") or ""),
                pin_required=bool(info.get("pin_required", False)),
                version=str(info.get("version") or ""),
            )
    finally:
        sock.close()
    return sorted(found.values(), key=lambda d: d.name.lower())


class RemoteAgentClient:
    """HTTP client for a paired (or open-LAN) Steam Save Finder agent."""

    def __init__(self, device: RemoteDevice):
        self.device = device

    @property
    def base_url(self) -> str:
        return f"http://{self.device.host}:{self.device.port}"

    def _headers(self, extra: dict | None = None) -> dict:
        h = {"User-Agent": "SteamSaveFinder-Client"}
        if self.device.token:
            h["Authorization"] = f"Bearer {self.device.token}"
        if extra:
            h.update(extra)
        return h

    def _req_json(self, method: str, path: str, body: dict | None = None, timeout: int = 20) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = self._headers({"Content-Type": "application/json"} if data is not None else None)
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            msg = ""
            try:
                err_obj = json.loads(exc.read().decode("utf-8", errors="replace"))
                msg = str(err_obj.get("error") or "")
            except Exception:
                msg = str(exc)
            raise RemoteError(msg or f"Remote agent error (HTTP {exc.code})") from exc
        except urllib.error.URLError as exc:
            raise RemoteError(f"Could not reach {self.device.name} ({self.device.host}:{self.device.port}): {exc.reason}") from exc
        except Exception as exc:
            raise RemoteError(f"Remote request failed: {exc}") from exc

    def get_info(self) -> dict:
        info = self._req_json("GET", "/api/info", timeout=8)
        self.device.device_id = str(info.get("device_id") or self.device.device_id)
        self.device.name = str(info.get("name") or self.device.name)
        self.device.platform = str(info.get("platform") or self.device.platform)
        self.device.pin_required = bool(info.get("pin_required", False))
        self.device.version = str(info.get("version") or self.device.version)
        return info

    def pair(self, pin: str = "") -> str:
        resp = self._req_json("POST", "/api/pair", {"pin": pin}, timeout=10)
        tok = str(resp.get("token") or "")
        self.device.token = tok
        if resp.get("device_id"):
            self.device.device_id = str(resp["device_id"])
        if resp.get("name"):
            self.device.name = str(resp["name"])
        return tok

    def list_games(self, include_tools: bool = False) -> list[dict]:
        q = "?tools=1" if include_tools else ""
        return self._req_json("GET", f"/api/games{q}", timeout=20).get("games") or []

    def get_saves(self, kind: str, appid: int) -> dict:
        return self._req_json("GET", f"/api/games/{kind}/{appid}/saves", timeout=25)

    def list_backups(self, kind: str, appid: int) -> list[dict]:
        return self._req_json("GET", f"/api/games/{kind}/{appid}/backups", timeout=20).get("backups") or []

    def create_backup(self, kind: str, appid: int, note: str = "") -> dict:
        return self._req_json("POST", f"/api/games/{kind}/{appid}/backup", {"note": note}, timeout=120)

    def restore_backup(self, kind: str, appid: int, backup_id: str, clean_replace: bool = False, safety_backup: bool = True) -> dict:
        return self._req_json(
            "POST",
            f"/api/games/{kind}/{appid}/restore",
            {"backup_id": backup_id, "clean_replace": clean_replace, "safety_backup": safety_backup},
            timeout=120,
        )

    def delete_backup(self, kind: str, appid: int, backup_id: str) -> dict:
        try:
            return self._req_json(
                "POST",
                f"/api/games/{kind}/{appid}/delete_backup",
                {"backup_id": backup_id},
                timeout=30,
            )
        except RemoteError as exc:
            if "HTTP 404" in str(exc) and "Backup archive not found" not in str(exc):
                raise RemoteError(
                    f"The agent on {self.device.name} is an older version without remote backup deletion yet. "
                    f"Update the agent on {self.device.name} from Remote Devices and try again."
                ) from exc
            raise

    def _gdrive_404_hint(self, exc: RemoteError) -> RemoteError:
        if "HTTP 404" in str(exc):
            return RemoteError(
                f"The agent running on {self.device.name} is an older version that does not support "
                f"remote Google Drive setup yet. Update Steam Save Finder on {self.device.name} "
                f"(switch to the testing branch or pull latest) and restart the agent."
            )
        return exc

    def get_gdrive_status(self) -> dict:
        try:
            return self._req_json("GET", "/api/gdrive/status", timeout=10)
        except RemoteError as exc:
            raise self._gdrive_404_hint(exc) from exc

    def configure_gdrive(
        self,
        client_id: str = "",
        client_secret: str = "",
        auto_upload: bool | None = None,
        token: dict | None = None,
    ) -> dict:
        payload: dict = {}
        if client_id:
            payload["client_id"] = client_id
            payload["client_secret"] = client_secret
        if auto_upload is not None:
            payload["auto_upload"] = bool(auto_upload)
        if token:
            payload["token"] = token
        try:
            return self._req_json("POST", "/api/gdrive/config", payload, timeout=15)
        except RemoteError as exc:
            raise self._gdrive_404_hint(exc) from exc

    def signout_gdrive(self) -> dict:
        try:
            return self._req_json("POST", "/api/gdrive/signout", {}, timeout=10)
        except RemoteError as exc:
            raise self._gdrive_404_hint(exc) from exc

    def _update_404_hint(self, exc: RemoteError) -> RemoteError:
        if "HTTP 404" in str(exc):
            return RemoteError(
                f"The agent on {self.device.name} is an older version without remote self-update yet. "
                f"Run './install-deck-agent.sh --update' on {self.device.name} once, and all future updates will be 1-click from here."
            )
        return exc

    def check_remote_update(self) -> dict:
        try:
            return self._req_json("GET", "/api/update/check", timeout=20)
        except RemoteError as exc:
            raise self._update_404_hint(exc) from exc

    def apply_remote_update(self) -> dict:
        try:
            return self._req_json("POST", "/api/update/apply", {}, timeout=60)
        except RemoteError as exc:
            raise self._update_404_hint(exc) from exc

    def download_backup_to_dir(self, kind: str, appid: int, backup_id: str, dest_dir: str) -> str:
        """Download a remote backup .zip straight into any local directory (even if game is not installed)."""
        if not dest_dir or not os.path.isdir(dest_dir):
            raise RemoteError(f"Destination folder does not exist: {dest_dir}")
        safe_id = os.path.basename(backup_id) or "remote_backup.zip"
        dest_path = os.path.join(dest_dir, safe_id)
        url = f"{self.base_url}/api/games/{kind}/{appid}/backups/{urllib.parse.quote(backup_id)}/download"
        req = urllib.request.Request(url, headers=self._headers(), method="GET")

        fd, tmp_zip = tempfile.mkstemp(dir=dest_dir, prefix=".tmp_rbk_", suffix=".zip")
        try:
            with urllib.request.urlopen(req, timeout=180) as resp, os.fdopen(fd, "wb") as out_f:
                shutil.copyfileobj(resp, out_f)
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    raise RemoteError(f"Downloaded remote backup is corrupted ({bad}).")
            os.replace(tmp_zip, dest_path)
            return dest_path
        except Exception as exc:
            try:
                os.unlink(tmp_zip)
            except OSError:
                pass
            if isinstance(exc, RemoteError):
                raise
            raise RemoteError(f"Could not download remote backup: {exc}") from exc

    def pull_zip_to_dir(self, kind: str, appid: int, game_name: str, dest_dir: str, remote_path: str = "") -> str:
        """Download a remote game's live save folder as a .zip into any local PC folder."""
        if not dest_dir or not os.path.isdir(dest_dir):
            raise RemoteError(f"Destination folder does not exist: {dest_dir}")
        import datetime, re
        slug = re.sub(r"[^A-Za-z0-9._-]+", "_", game_name.strip()).strip("._-")[:40] or f"app_{appid}"
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_path = os.path.join(dest_dir, f"{slug}_{appid}_{ts}.zip")
        params = f"?{urllib.parse.urlencode({'path': remote_path})}" if remote_path else ""
        req = urllib.request.Request(
            f"{self.base_url}/api/games/{kind}/{appid}/pull{params}",
            headers=self._headers(),
            method="GET",
        )
        fd, tmp_zip = tempfile.mkstemp(dir=dest_dir, prefix=".tmp_rpull_", suffix=".zip")
        try:
            with urllib.request.urlopen(req, timeout=180) as resp, os.fdopen(fd, "wb") as out_f:
                shutil.copyfileobj(resp, out_f)
            with zipfile.ZipFile(tmp_zip, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    raise RemoteError(f"Downloaded save archive is corrupted ({bad}).")
            os.replace(tmp_zip, dest_path)
            return dest_path
        except Exception as exc:
            try:
                os.unlink(tmp_zip)
            except OSError:
                pass
            if isinstance(exc, RemoteError):
                raise
            raise RemoteError(f"Could not download saves from {self.device.name}: {exc}") from exc

    def fetch_art(self, kind: str, appid: int, slot: str) -> str:
        """Download a remote game's artwork into the local disk cache and return its local path."""
        cache_dir = os.path.join(CACHE_DIR, "remote_art")
        dev_tag = (self.device.device_id or self.device.host).replace(":", "_").replace("/", "_")
        prefix = f"{dev_tag}_{kind}_{appid}_{slot}"
        if os.path.isdir(cache_dir):
            for ext in (".jpg", ".png", ".webp", ".jpeg"):
                existing = os.path.join(cache_dir, prefix + ext)
                if os.path.isfile(existing):
                    return existing

        req = urllib.request.Request(
            f"{self.base_url}/api/games/{kind}/{appid}/art/{slot}",
            headers=self._headers(),
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                ext = ".png" if "png" in ctype else (".webp" if "webp" in ctype else ".jpg")
                data = resp.read()
        except Exception:
            return ""
        if not data:
            return ""

        os.makedirs(cache_dir, exist_ok=True)
        dest = os.path.join(cache_dir, prefix + ext)
        fd, tmp = tempfile.mkstemp(dir=cache_dir, prefix=".tmp_art_")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, dest)
            return dest
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            return ""

    def push_folder(
        self,
        local_folder: str,
        remote_kind: str,
        remote_appid: int,
        remote_path: str = "",
        clean_replace: bool = False,
        safety_backup: bool = True,
    ) -> dict:
        """Zip a local save folder and push it straight to the remote device."""
        if not os.path.isdir(local_folder):
            raise RemoteError(f"Local save folder does not exist: {local_folder}")

        fd, tmp_zip = tempfile.mkstemp(prefix="ssf_send_", suffix=".zip")
        os.close(fd)
        try:
            count = 0
            base = os.path.realpath(local_folder)
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for root_d, _dirs, files in os.walk(base):
                    for fn in files:
                        fp = os.path.join(root_d, fn)
                        if os.path.islink(fp):
                            continue
                        rel = os.path.relpath(fp, base).replace(os.sep, "/")
                        zf.write(fp, rel)
                        count += 1
            if count == 0:
                raise RemoteError("Local save folder is empty.")

            with open(tmp_zip, "rb") as fh:
                payload = fh.read()

            params = urllib.parse.urlencode({
                "path": remote_path,
                "clean": "1" if clean_replace else "0",
                "safety": "1" if safety_backup else "0",
            })
            req = urllib.request.Request(
                f"{self.base_url}/api/games/{remote_kind}/{remote_appid}/push?{params}",
                data=payload,
                headers=self._headers({"Content-Type": "application/zip", "Content-Length": str(len(payload))}),
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=180) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                msg = ""
                try:
                    msg = str(json.loads(exc.read().decode("utf-8", errors="replace")).get("error") or "")
                except Exception:
                    msg = str(exc)
                raise RemoteError(msg or f"Remote push failed (HTTP {exc.code})") from exc
            except urllib.error.URLError as exc:
                raise RemoteError(f"Network error pushing saves: {exc.reason}") from exc
        finally:
            try:
                os.unlink(tmp_zip)
            except OSError:
                pass

    def push_backup_archive(
        self,
        archive_path: str,
        remote_kind: str,
        remote_appid: int,
        remote_path: str = "",
        location_index: int = 0,
        clean_replace: bool = False,
        safety_backup: bool = True,
    ) -> dict:
        """Extract a saved backup .zip (local or downloaded from Drive) and push it to a remote device."""
        if not archive_path or not os.path.isfile(archive_path):
            raise RemoteError(f"Backup archive not found: {archive_path}")

        tmp_dir = tempfile.mkdtemp(prefix="ssf_push_bk_")
        try:
            prefix = f"loc_{location_index}/"
            extracted = 0
            with zipfile.ZipFile(archive_path, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    raise RemoteError(f"Backup archive is corrupted ({bad}).")
                names = zf.namelist()
                has_loc = any(n.startswith(prefix) and not n.endswith("/") for n in names)
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    name = info.filename.replace("\\", "/")
                    if has_loc:
                        if not name.startswith(prefix):
                            continue
                        rel = name[len(prefix):]
                    else:
                        if name == "manifest.json":
                            continue
                        rel = name
                    norm = os.path.normpath(rel).lstrip("/\\")
                    if not norm or norm == "." or norm.startswith("..") or os.path.isabs(norm):
                        continue
                    dest = os.path.realpath(os.path.join(tmp_dir, norm))
                    root_real = os.path.realpath(tmp_dir)
                    if dest != root_real and not dest.startswith(root_real + os.sep):
                        continue
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    with zf.open(info, "r") as src_f, open(dest, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                    extracted += 1

            if extracted == 0:
                raise RemoteError("Backup archive does not contain any save files to push.")

            return self.push_folder(
                tmp_dir,
                remote_kind,
                remote_appid,
                remote_path=remote_path,
                clean_replace=clean_replace,
                safety_backup=safety_backup,
            )
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    def pull_to_folder(
        self,
        remote_kind: str,
        remote_appid: int,
        local_game: Game,
        local_dest: str,
        backups: BackupManager,
        remote_path: str = "",
        clean_replace: bool = False,
        safety_backup: bool = True,
    ) -> OperationResult:
        """Download a save folder zip from the remote device and apply it safely locally."""
        params = f"?{urllib.parse.urlencode({'path': remote_path})}" if remote_path else ""
        req = urllib.request.Request(
            f"{self.base_url}/api/games/{remote_kind}/{remote_appid}/pull{params}",
            headers=self._headers(),
            method="GET",
        )
        fd, tmp_zip = tempfile.mkstemp(prefix="ssf_recv_", suffix=".zip")
        staging = tempfile.mkdtemp(prefix="ssf_recv_stage_")
        try:
            try:
                with urllib.request.urlopen(req, timeout=180) as resp, os.fdopen(fd, "wb") as out_f:
                    shutil.copyfileobj(resp, out_f)
            except urllib.error.HTTPError as exc:
                msg = ""
                try:
                    msg = str(json.loads(exc.read().decode("utf-8", errors="replace")).get("error") or "")
                except Exception:
                    msg = str(exc)
                raise RemoteError(msg or f"Remote pull failed (HTTP {exc.code})") from exc
            except urllib.error.URLError as exc:
                raise RemoteError(f"Network error pulling saves: {exc.reason}") from exc

            with zipfile.ZipFile(tmp_zip, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    raise RemoteError(f"Received save archive is corrupted ({bad}).")
                members = [n for n in zf.namelist() if not n.endswith("/")]
                if not members:
                    raise RemoteError("Remote save archive is empty.")
                for m in members:
                    out_file = _validate_zip_member(m, staging)
                    os.makedirs(os.path.dirname(out_file), exist_ok=True)
                    with zf.open(m, "r") as sf, open(out_file, "wb") as df:
                        shutil.copyfileobj(sf, df)

            result = OperationResult(destination=local_dest)
            if safety_backup and os.path.isdir(local_dest) and os.listdir(local_dest):
                result.safety_backup = backups.create_backup(
                    local_game,
                    [SaveLocation(path=local_dest, source="manifest", tags={"save"}, matched=True)],
                    note=f"Auto-backup before pulling from {self.device.name}",
                    auto_safety=True,
                )

            os.makedirs(local_dest, exist_ok=True)
            copied, nbytes, warns = _apply_staged_directory(staging, local_dest, clean_replace)
            result.files_copied = copied
            result.bytes_copied = nbytes
            result.warnings.extend(warns)
            return result
        except (zipfile.BadZipFile, SaveOperationError, OSError) as exc:
            raise RemoteError(str(exc)) from exc
        finally:
            try:
                os.unlink(tmp_zip)
            except OSError:
                pass
            shutil.rmtree(staging, ignore_errors=True)


def match_remote_games(local_game: Game, remote_games: list[dict], detected_steam_id: int = 0) -> list[tuple[dict, str]]:
    """Rank remote games that match local_game (exact App ID first, then name match)."""
    local_norm = normalize(local_game.name)
    local_loose = normalize_loose(local_game.name)
    ranked: list[tuple[float, dict, str]] = []
    for rg in remote_games:
        if rg.get("is_tool"):
            continue
        r_appid = int(rg.get("appid") or 0)
        r_kind = str(rg.get("kind") or "")
        r_name = str(rg.get("name") or "")
        if local_game.kind == "steam" and r_kind == "steam" and r_appid == local_game.appid:
            ranked.append((1.0, rg, "Exact Steam App ID match"))
            continue
        if detected_steam_id and r_kind == "steam" and r_appid == detected_steam_id:
            ranked.append((0.99, rg, f"Matches Steam App ID {detected_steam_id}"))
            continue
        rn = normalize(r_name)
        rl = normalize_loose(r_name)
        if local_norm and (local_norm == rn or (local_loose and local_loose == rl)):
            ranked.append((0.95, rg, "Exact title match"))
            continue
        if local_norm and rn and min(len(local_norm), len(rn)) >= 5:
            ratio = difflib.SequenceMatcher(None, local_loose or local_norm, rl or rn).ratio()
            if ratio >= 0.88:
                ranked.append((ratio, rg, f"Similar title ({int(ratio * 100)}%)"))
    ranked.sort(key=lambda x: (-x[0], str(x[1].get("name") or "").lower()))
    return [(rg, reason) for _score, rg, reason in ranked]


def game_from_remote_dict(d: dict, device: RemoteDevice) -> Game:
    """Convert an agent /api/games entry into a Game tagged with remote_device."""
    mount = str(d.get("mount") or "")
    lib = Library(path=str(d.get("install_dir") or ""), source="remote", online=True, mount=mount) if mount else None
    g = Game(
        kind=str(d.get("kind") or "steam"),
        appid=int(d.get("appid") or 0),
        name=str(d.get("name") or f"App {d.get('appid', 0)}"),
        runtime=str(d.get("runtime") or "native"),
        compat_tool=str(d.get("compat_tool") or ""),
        install_dir=str(d.get("install_dir") or ""),
        installdir_name=str(d.get("installdir_name") or ""),
        library=lib,
        size_on_disk=int(d.get("size_on_disk") or 0),
        last_played=int(d.get("last_played") or 0),
        is_tool=bool(d.get("is_tool", False)),
        remote_device=device,
    )
    g.remote_art_slots = list(d.get("art_slots") or [])
    return g


def report_from_remote_dict(data: dict) -> SaveReport:
    """Convert an agent /api/games/<kind>/<appid>/saves response into a SaveReport."""
    locs: list[SaveLocation] = []
    for item in data.get("locations") or []:
        locs.append(
            SaveLocation(
                path=str(item.get("path") or ""),
                source=str(item.get("source") or "manifest"),
                tags=set(item.get("tags") or []),
                matched=bool(item.get("matched", False)),
                note=str(item.get("note") or ""),
                pattern=str(item.get("pattern") or ""),
                highlight=str(item.get("highlight") or ""),
                modified=float(item.get("modified") or 0.0),
                size=int(item.get("size") or 0),
                files=int(item.get("files") or 0),
            )
        )
    rep = SaveReport(
        locations=locs,
        manifest_name=str(data.get("manifest_name") or ""),
        detected_steam_id=int(data.get("detected_steam_id") or 0),
        detected_from=str(data.get("detected_from") or ""),
    )
    rep.remote_running = bool(data.get("running", False))
    return rep
