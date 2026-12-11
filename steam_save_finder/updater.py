"""Auto-update checker and updater for Git checkouts and frozen Windows executables."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import VERSION

REPO_SLUG = "itachi1621/SteamSaveFinder"
GITHUB_LATEST_RELEASE_API = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"


class UpdateError(Exception):
    """Raised when checking or applying an update fails."""


@dataclass
class UpdateInfo:
    available: bool
    mode: str  # "git" | "release" | "none"
    current_version: str
    latest_version: str
    summary: str = ""
    commits: list[str] = field(default_factory=list)
    branch: str = ""
    download_url: str = ""
    sha256_url: str = ""
    release_url: str = ""


def _repo_root() -> str:
    if getattr(sys, "frozen", False):
        return ""
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    return root if os.path.isdir(os.path.join(root, ".git")) else ""


def _parse_version(tag: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", tag or "")]
    return tuple(nums) if nums else (0,)


def _run_git(repo: str, *args: str, timeout: int = 25) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", repo, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError as exc:
        raise UpdateError("Git is not installed or not on PATH.") from exc
    except subprocess.TimeoutExpired as exc:
        raise UpdateError("Git command timed out while contacting remote.") from exc
    except OSError as exc:
        raise UpdateError(f"Could not run git: {exc}") from exc


def _fetch_latest_release() -> dict:
    req = urllib.request.Request(
        GITHUB_LATEST_RELEASE_API,
        headers={
            "User-Agent": "SteamSaveFinder-Updater",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}
        raise UpdateError(f"GitHub API returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise UpdateError(f"Could not reach GitHub: {exc.reason}") from exc


def check_for_updates() -> UpdateInfo:
    """Check whether a newer version is available via Git remote or GitHub Releases."""
    repo = _repo_root()
    if repo:
        rc, branch, err = _run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        if rc != 0 or not branch or branch == "HEAD":
            raise UpdateError(f"Could not determine active git branch: {err}")

        rc, _out, err = _run_git(repo, "fetch", "--quiet", "origin", branch)
        if rc != 0:
            raise UpdateError(f"Could not fetch updates from origin/{branch}: {err}")

        rc, count_str, _ = _run_git(repo, "rev-list", "--count", f"HEAD..origin/{branch}")
        behind = int(count_str) if (rc == 0 and count_str.isdigit()) else 0

        rc_h, cur_sha, _ = _run_git(repo, "rev-parse", "--short", "HEAD")
        rc_r, rem_sha, _ = _run_git(repo, "rev-parse", "--short", f"origin/{branch}")
        cur_label = f"v{VERSION} ({cur_sha})" if rc_h == 0 else f"v{VERSION}"
        rem_label = f"origin/{branch} ({rem_sha})" if rc_r == 0 else f"origin/{branch}"

        if behind > 0:
            _, log_out, _ = _run_git(repo, "log", "--oneline", "-n", "10", f"HEAD..origin/{branch}")
            commits = [line for line in log_out.splitlines() if line.strip()]
            return UpdateInfo(
                available=True,
                mode="git",
                current_version=cur_label,
                latest_version=rem_label,
                summary=f"{behind} new commit{'s' if behind != 1 else ''} available on {branch}.",
                commits=commits,
                branch=branch,
                release_url=f"https://github.com/{REPO_SLUG}/commits/{branch}",
            )
        return UpdateInfo(
            available=False,
            mode="git",
            current_version=cur_label,
            latest_version=cur_label,
            summary=f"You are up to date on branch {branch}.",
            branch=branch,
        )

    # Frozen executable or non-git install: check GitHub Releases
    rel = _fetch_latest_release()
    if not rel:
        return UpdateInfo(
            available=False,
            mode="release",
            current_version=f"v{VERSION}",
            latest_version=f"v{VERSION}",
            summary="No published releases found yet.",
        )

    tag = str(rel.get("tag_name") or f"v{VERSION}")
    is_newer = _parse_version(tag) > _parse_version(VERSION)
    exe_url = ""
    sha_url = ""
    for asset in rel.get("assets") or []:
        name = str(asset.get("name") or "")
        url = str(asset.get("browser_download_url") or "")
        if name.lower() == "steamsavefinder.exe":
            exe_url = url
        elif name.lower() == "steamsavefinder.exe.sha256":
            sha_url = url

    return UpdateInfo(
        available=is_newer,
        mode="release",
        current_version=f"v{VERSION}",
        latest_version=tag,
        summary=(
            f"Release {tag} is available." if is_newer else f"You are running the latest release (v{VERSION})."
        ),
        download_url=exe_url,
        sha256_url=sha_url,
        release_url=str(rel.get("html_url") or f"https://github.com/{REPO_SLUG}/releases"),
    )


def apply_git_update(info: UpdateInfo) -> str:
    """Fast-forward pull the latest commits from origin/<branch>. Refuses if working tree is dirty."""
    repo = _repo_root()
    if not repo:
        raise UpdateError("Not running from a git checkout.")

    rc, dirty, _ = _run_git(repo, "status", "--porcelain")
    if rc == 0 and dirty:
        raise UpdateError(
            "You have uncommitted local changes in the repository. "
            "Commit or stash them before auto-pulling updates."
        )

    branch = info.branch or "main"
    rc, out, err = _run_git(repo, "pull", "--ff-only", "origin", branch, timeout=45)
    if rc != 0:
        raise UpdateError(f"git pull failed: {err or out}")
    return out or f"Updated {branch} to {info.latest_version}."


def apply_windows_exe_update(info: UpdateInfo) -> str:
    """Download new SteamSaveFinder.exe, verify SHA-256 if available, and schedule atomic self-replace."""
    if not getattr(sys, "frozen", False) or sys.platform != "win32":
        raise UpdateError("Binary self-update is only supported for the standalone Windows executable.")
    if not info.download_url:
        raise UpdateError("This release does not contain a SteamSaveFinder.exe asset.")

    current_exe = os.path.realpath(sys.executable)
    exe_dir = os.path.dirname(current_exe)
    new_exe = os.path.join(exe_dir, "SteamSaveFinder.exe.new")

    try:
        req = urllib.request.Request(info.download_url, headers={"User-Agent": "SteamSaveFinder-Updater"})
        hasher = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=180) as resp, open(new_exe, "wb") as out_f:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                hasher.update(chunk)
                out_f.write(chunk)
        got_hash = hasher.hexdigest().lower()

        if info.sha256_url:
            sreq = urllib.request.Request(info.sha256_url, headers={"User-Agent": "SteamSaveFinder-Updater"})
            with urllib.request.urlopen(sreq, timeout=30) as sresp:
                expected_line = sresp.read().decode("ascii", errors="ignore").strip()
            expected_hash = expected_line.split()[0].lower() if expected_line else ""
            if expected_hash and got_hash != expected_hash:
                raise UpdateError("SHA-256 checksum mismatch on downloaded executable. Update aborted.")
    except Exception as exc:
        try:
            os.unlink(new_exe)
        except OSError:
            pass
        if isinstance(exc, UpdateError):
            raise
        raise UpdateError(f"Could not download update: {exc}") from exc

    # Spawn a tiny helper batch script that waits for this process to exit, swaps the exe, and relaunches it
    bat_path = os.path.join(tempfile.gettempdir(), "ssf_apply_update.bat")
    bat = (
        "@echo off\r\n"
        "ping 127.0.0.1 -n 3 > nul\r\n"
        f'move /Y "{new_exe}" "{current_exe}" > nul\r\n'
        f'start "" "{current_exe}"\r\n'
        'del "%~f0"\r\n'
    )
    with open(bat_path, "w", encoding="ascii") as fh:
        fh.write(bat)

    subprocess.Popen(["cmd", "/c", bat_path], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return f"Downloaded {info.latest_version}. Restarting to apply update..."


def restart_app() -> None:
    """Relaunch the current Python application cleanly."""
    os.execv(sys.executable, [sys.executable] + sys.argv)
