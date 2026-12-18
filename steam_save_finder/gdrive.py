"""Optional Google Drive cloud backup integration using stdlib OAuth 2.0 (PKCE) and Drive API v3.

Uses the least-privilege `drive.file` scope so Steam Save Finder can only access
the backup archives it creates inside its own `SteamSaveFinder Backups` folder.
"""

from __future__ import annotations

import base64
import hashlib
import html
import http.server
import json
import os
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass

from .backup import BackupManager, BackupRecord, SaveOperationError
from .config import CONFIG_DIR
from .desktop import open_uri
from .steam import Game

OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
DRIVE_FILES_URL = "https://www.googleapis.com/drive/v3/files"
DRIVE_UPLOAD_URL = "https://www.googleapis.com/upload/drive/v3/files"
DRIVE_ABOUT_URL = "https://www.googleapis.com/drive/v3/about"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"
DRIVE_FOLDER_NAME = "SteamSaveFinder Backups"
TOKEN_FILE = os.path.join(CONFIG_DIR, "gdrive_token.json")


class DriveError(Exception):
    """Raised when a Google Drive authentication or API call fails."""


@dataclass
class CloudBackupRecord:
    file_id: str
    name: str
    created_at: float
    size: int
    game_uid: str
    game_name: str
    game_kind: str
    appid: int
    note: str = ""
    total_files: int = 0
    total_size: int = 0


def parse_credentials_json(path: str) -> tuple[str, str]:
    """Extract (client_id, client_secret) from a Google Cloud Desktop OAuth credentials.json."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        raise DriveError(f"Could not read credentials file: {exc}") from exc

    block = data.get("installed") or data.get("web") or data
    if not isinstance(block, dict):
        raise DriveError("Invalid credentials.json format.")
    cid = str(block.get("client_id") or "").strip()
    csec = str(block.get("client_secret") or "").strip()
    if not cid:
        raise DriveError("No client_id found in credentials.json.")
    return cid, csec


def _http_json(req: urllib.request.Request, timeout: int = 30) -> dict:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(body)
            detail = (
                parsed.get("error_description")
                or (parsed.get("error", {}).get("message") if isinstance(parsed.get("error"), dict) else parsed.get("error"))
                or body[:240]
            )
        except Exception:
            detail = str(exc)
        raise DriveError(f"Google API error ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise DriveError(f"Network error contacting Google Drive: {exc.reason}") from exc
    except Exception as exc:
        raise DriveError(f"Google Drive request failed: {exc}") from exc


def _trim_utf8_prop(key: str, value: str, max_bytes: int = 124) -> str:
    """Truncate a Drive appProperties value so key + value stays within Google's 124-byte UTF-8 limit."""
    budget = max(0, max_bytes - len(key.encode("utf-8")))
    encoded = (value or "").encode("utf-8")
    if len(encoded) <= budget:
        return value or ""
    return encoded[:budget].decode("utf-8", errors="ignore")


class GoogleDriveClient:
    """Manages OAuth tokens and backup upload/list/download/delete on Google Drive."""

    def __init__(self, client_id: str = "", client_secret: str = "", token_file: str = TOKEN_FILE):
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.token_file = token_file
        self._token: dict = {}
        self._folder_id: str = ""
        self._lock = threading.Lock()
        self._folder_lock = threading.Lock()
        self._load_token()

    def configure(self, client_id: str, client_secret: str = "") -> None:
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()

    @property
    def is_configured(self) -> bool:
        return bool(self.client_id)

    @property
    def is_signed_in(self) -> bool:
        return bool(self._token.get("refresh_token") or self._token.get("access_token"))

    @property
    def user_email(self) -> str:
        return str(self._token.get("user_email") or "")

    # ------------------------------------------------------------ token storage
    def _load_token(self) -> None:
        try:
            with open(self.token_file, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                self._token = data
        except (OSError, ValueError):
            self._token = {}

    def _save_token(self) -> None:
        os.makedirs(os.path.dirname(self.token_file), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(self.token_file), prefix=".tmp_tok_")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._token, fh, indent=2)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.token_file)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def export_auth_bundle(self) -> dict:
        """Return credentials and current OAuth token dict for transferring to a remote device."""
        with self._lock:
            return {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "token": dict(self._token) if self._token else {},
            }

    def import_auth_bundle(self, client_id: str, client_secret: str = "", token: dict | None = None) -> None:
        """Store pushed OAuth credentials (and optional token) securely on this device."""
        with self._lock:
            if client_id is not None:
                self.client_id = client_id.strip()
            if client_secret is not None:
                self.client_secret = client_secret.strip()
            self._folder_id = ""
            if isinstance(token, dict) and token:
                self._token = dict(token)
                self._save_token()

    def sign_out(self) -> None:
        with self._lock:
            self._token = {}
            self._folder_id = ""
            try:
                os.unlink(self.token_file)
            except OSError:
                pass

    # ------------------------------------------------------------ OAuth 2.0 PKCE
    def sign_in(self, timeout: int = 180) -> str:
        """Run loopback OAuth 2.0 PKCE flow in the user's browser. Returns signed-in email."""
        if not self.client_id:
            raise DriveError("Set a Google OAuth Client ID (or import credentials.json) before signing in.")

        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
        state = secrets.token_urlsafe(24)

        result: dict = {"code": None, "error": None}
        done = threading.Event()

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/callback":
                    self.send_response(404)
                    self.end_headers()
                    return
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get("state", [""])[0] != state:
                    result["error"] = "OAuth state mismatch. Please try signing in again."
                elif "error" in qs:
                    result["error"] = f"Google sign-in denied: {qs['error'][0]}"
                elif "code" in qs:
                    result["code"] = qs["code"][0]
                else:
                    result["error"] = "No authorization code received from Google."

                ok = result["code"] is not None
                msg = (
                    "Signed in to Steam Save Finder! You can close this tab now."
                    if ok
                    else f"Sign-in failed: {html.escape(str(result['error']))}"
                )
                body = (
                    "<!doctype html><html><body style='font-family:sans-serif;text-align:center;padding:48px;"
                    "background:#1c1d22;color:#f0f2f7'>"
                    f"<h2>{'Connected to Google Drive' if ok else 'Sign-in Error'}</h2>"
                    f"<p>{msg}</p></body></html>"
                ).encode("utf-8")
                self.send_response(200 if ok else 400)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                done.set()

            def log_message(self, format, *args):
                return

        server = http.server.HTTPServer(("127.0.0.1", 0), CallbackHandler)
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}/callback"

        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()
        try:
            params = urllib.parse.urlencode({
                "client_id": self.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": DRIVE_SCOPE,
                "access_type": "offline",
                "prompt": "consent",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
            })
            auth_url = f"{OAUTH_AUTH_URL}?{params}"
            if not open_uri(auth_url):
                raise DriveError(f"Could not open your web browser automatically. Open:\n{auth_url}")

            if not done.wait(timeout=timeout):
                raise DriveError("Timed out waiting for Google sign-in in the browser.")
            if result["error"]:
                raise DriveError(result["error"])
            code = result["code"]
        finally:
            server.shutdown()
            server.server_close()

        # Exchange authorization code for tokens
        payload = {
            "client_id": self.client_id,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        }
        if self.client_secret:
            payload["client_secret"] = self.client_secret

        req = urllib.request.Request(
            OAUTH_TOKEN_URL,
            data=urllib.parse.urlencode(payload).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        tok = _http_json(req)
        if not tok.get("access_token"):
            raise DriveError("Google did not return an access token.")

        tok["expires_at"] = time.time() + int(tok.get("expires_in", 3600)) - 60
        with self._lock:
            self._token = tok
            self._folder_id = ""
            self._save_token()

        # Fetch account email for display
        try:
            email = self._fetch_user_email()
            if email:
                with self._lock:
                    self._token["user_email"] = email
                    self._save_token()
        except DriveError:
            pass
        return self.user_email

    def _access_token(self) -> str:
        with self._lock:
            if not self._token:
                raise DriveError("Not signed in to Google Drive.")
            if self._token.get("access_token") and time.time() < float(self._token.get("expires_at", 0)):
                return self._token["access_token"]
            refresh = self._token.get("refresh_token")

        if not refresh:
            raise DriveError("Google Drive session expired. Please sign in again.")
        if not self.client_id:
            raise DriveError("Google OAuth Client ID is missing. Re-enter it in Cloud Sync settings.")

        payload = {
            "client_id": self.client_id,
            "refresh_token": refresh,
            "grant_type": "refresh_token",
        }
        if self.client_secret:
            payload["client_secret"] = self.client_secret

        req = urllib.request.Request(
            OAUTH_TOKEN_URL,
            data=urllib.parse.urlencode(payload).encode("utf-8"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        refreshed = _http_json(req)
        if not refreshed.get("access_token"):
            raise DriveError("Failed to refresh Google Drive access token. Please sign in again.")

        with self._lock:
            self._token["access_token"] = refreshed["access_token"]
            self._token["expires_at"] = time.time() + int(refreshed.get("expires_in", 3600)) - 60
            self._save_token()
            return self._token["access_token"]

    def _auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self._access_token()}"}

    def _fetch_user_email(self) -> str:
        url = f"{DRIVE_ABOUT_URL}?fields=user(emailAddress,displayName)"
        req = urllib.request.Request(url, headers=self._auth_headers())
        data = _http_json(req)
        user = data.get("user") or {}
        return str(user.get("emailAddress") or user.get("displayName") or "")

    # ------------------------------------------------------------ Drive API v3
    def ensure_backup_folder(self) -> str:
        with self._folder_lock:
            if self._folder_id:
                return self._folder_id

            q = (
                f"name='{DRIVE_FOLDER_NAME}' and mimeType='application/vnd.google-apps.folder' "
                "and trashed=false"
            )
            url = f"{DRIVE_FILES_URL}?{urllib.parse.urlencode({'q': q, 'fields': 'files(id,name)', 'pageSize': '5'})}"
            req = urllib.request.Request(url, headers=self._auth_headers())
            data = _http_json(req)
            files = data.get("files") or []
            if files:
                self._folder_id = files[0]["id"]
                return self._folder_id

            # Create folder
            meta = json.dumps({
                "name": DRIVE_FOLDER_NAME,
                "mimeType": "application/vnd.google-apps.folder",
                "appProperties": {"ssf_root": "1"},
            }).encode("utf-8")
            headers = self._auth_headers()
            headers["Content-Type"] = "application/json; charset=utf-8"
            req = urllib.request.Request(DRIVE_FILES_URL, data=meta, headers=headers, method="POST")
            created = _http_json(req)
            fid = created.get("id")
            if not fid:
                raise DriveError("Could not create backup folder on Google Drive.")
            self._folder_id = fid
            return fid

    def upload_backup(self, record: BackupRecord) -> CloudBackupRecord:
        if not os.path.isfile(record.archive_path):
            raise DriveError("Local backup archive does not exist.")

        folder_id = self.ensure_backup_folder()
        meta = {
            "name": record.id,
            "parents": [folder_id],
            "appProperties": {
                "ssf_backup": "1",
                "game_uid": _trim_utf8_prop("game_uid", record.game_uid),
                "game_name": _trim_utf8_prop("game_name", record.game_name),
                "game_kind": _trim_utf8_prop("game_kind", record.game_kind),
                "appid": str(record.appid),
                "created_at": str(int(record.created_at)),
                "note": _trim_utf8_prop("note", record.note),
                "total_files": str(record.total_files),
                "total_size": str(record.total_size),
            },
        }

        boundary = f"ssf_{uuid.uuid4().hex}"
        with open(record.archive_path, "rb") as fh:
            zip_bytes = fh.read()

        body = (
            f"--{boundary}\r\n"
            "Content-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(meta)}\r\n"
            f"--{boundary}\r\n"
            "Content-Type: application/zip\r\n\r\n"
        ).encode("utf-8") + zip_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        url = f"{DRIVE_UPLOAD_URL}?uploadType=multipart&fields=id,name,size,appProperties"
        headers = self._auth_headers()
        headers["Content-Type"] = f"multipart/related; boundary={boundary}"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        resp = _http_json(req, timeout=180)
        return self._record_from_file(resp)

    def list_backups(self, game: Game | None = None) -> list[CloudBackupRecord]:
        folder_id = self.ensure_backup_folder()
        q = f"'{folder_id}' in parents and trashed=false"
        if game is not None:
            safe_uid = game.uid.replace("'", "")
            q += f" and appProperties has {{ key='game_uid' and value='{safe_uid}' }}"

        records: list[CloudBackupRecord] = []
        page_token = ""
        for _ in range(10):
            query_params = {
                "q": q,
                "fields": "nextPageToken,files(id,name,size,createdTime,appProperties)",
                "orderBy": "createdTime desc",
                "pageSize": "100",
            }
            if page_token:
                query_params["pageToken"] = page_token
            params = urllib.parse.urlencode(query_params)
            req = urllib.request.Request(f"{DRIVE_FILES_URL}?{params}", headers=self._auth_headers())
            data = _http_json(req)
            records.extend(self._record_from_file(f) for f in (data.get("files") or []))
            page_token = str(data.get("nextPageToken") or "")
            if not page_token:
                break
        records.sort(key=lambda r: r.created_at, reverse=True)
        return records

    def download_to_dir(self, cloud_rec: CloudBackupRecord, dest_dir: str) -> str:
        """Download a cloud backup zip into any local directory (even if the game is not installed)."""
        if not dest_dir or not os.path.isdir(dest_dir):
            raise DriveError(f"Destination folder does not exist: {dest_dir}")
        dest_name = os.path.basename(cloud_rec.name) or f"cloud_{cloud_rec.file_id}.zip"
        if not dest_name.lower().endswith(".zip"):
            dest_name += ".zip"
        dest_path = os.path.join(dest_dir, dest_name)

        url = f"{DRIVE_FILES_URL}/{urllib.parse.quote(cloud_rec.file_id)}?alt=media"
        req = urllib.request.Request(url, headers=self._auth_headers())

        fd, tmp_path = tempfile.mkstemp(dir=dest_dir, prefix=".tmp_dl_", suffix=".zip")
        os.close(fd)
        try:
            with urllib.request.urlopen(req, timeout=180) as resp, open(tmp_path, "wb") as out_f:
                while True:
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out_f.write(chunk)
            with zipfile.ZipFile(tmp_path, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    raise DriveError(f"Downloaded backup archive is corrupted ({bad}).")
            os.replace(tmp_path, dest_path)
        except Exception as exc:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            if isinstance(exc, DriveError):
                raise
            raise DriveError(f"Failed to download backup from Google Drive: {exc}") from exc
        return dest_path

    def download_backup(self, cloud_rec: CloudBackupRecord, backups: BackupManager, game: Game) -> BackupRecord:
        """Download a cloud backup zip into the local backup directory and verify it."""
        target_dir = backups._game_backup_dir(game)
        os.makedirs(target_dir, exist_ok=True)
        dest_path = self.download_to_dir(cloud_rec, target_dir)
        local_rec = backups.read_backup(dest_path)
        if not local_rec:
            raise SaveOperationError("Downloaded file is not a valid Steam Save Finder backup archive.")
        return local_rec

    def delete_backup(self, file_id: str) -> None:
        url = f"{DRIVE_FILES_URL}/{urllib.parse.quote(file_id)}"
        req = urllib.request.Request(url, headers=self._auth_headers(), method="DELETE")
        _http_json(req)

    @staticmethod
    def _record_from_file(item: dict) -> CloudBackupRecord:
        props = item.get("appProperties") or {}
        try:
            created = float(props.get("created_at") or 0)
        except ValueError:
            created = 0.0
        try:
            appid = int(props.get("appid") or 0)
        except ValueError:
            appid = 0
        try:
            size = int(item.get("size") or 0)
        except ValueError:
            size = 0
        try:
            t_files = int(props.get("total_files") or 0)
        except ValueError:
            t_files = 0
        try:
            t_size = int(props.get("total_size") or 0)
        except ValueError:
            t_size = 0

        return CloudBackupRecord(
            file_id=str(item.get("id") or ""),
            name=str(item.get("name") or "backup.zip"),
            created_at=created,
            size=size,
            game_uid=str(props.get("game_uid") or ""),
            game_name=str(props.get("game_name") or ""),
            game_kind=str(props.get("game_kind") or ""),
            appid=appid,
            note=str(props.get("note") or ""),
            total_files=t_files,
            total_size=t_size,
        )
