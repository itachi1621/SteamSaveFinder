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
    highlights: list[str] = field(default_factory=list)
    branch: str = ""
    download_url: str = ""
    sha256_url: str = ""
    release_url: str = ""


def summarize_changes(commits: list[str], release_notes: str = "") -> list[str]:
    """Turn raw git commit lines or release notes into clean, user-friendly highlights."""
    items: list[str] = []
    if release_notes:
        for line in release_notes.splitlines():
            clean = line.strip().lstrip("-*• ").strip()
            if not clean or clean.startswith("#"):
                continue
            items.append(clean)
        if items:
            return items[:8]

    skip_re = re.compile(r"^(bump version|merge |wip\b|fixup!|squash!)", re.IGNORECASE)
    seen = set()
    for raw in commits:
        # Strip leading short commit hash (e.g. "f41c993 add ...")
        msg = re.sub(r"^[0-9a-f]{7,12}\s+", "", raw.strip()).strip()
        if not msg or skip_re.match(msg):
            continue
        # Capitalize cleanly for display
        nice = msg[0].upper() + msg[1:]
        key = nice.lower()
        if key not in seen:
            seen.add(key)
            items.append(nice)
    if not items and commits:
        items.append("General improvements and bug fixes")
    return items[:8]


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


def parse_changelog(text: str, max_items: int = 8) -> list[str]:
    """Extract bullet highlights from the top section of a CHANGELOG.md file."""
    if not text:
        return []
    in_section = False
    items: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("## "):
            if in_section:
                break
            in_section = True
            continue
        if in_section and (line.startswith("- ") or line.startswith("* ")):
            item = line[2:].strip()
            if item:
                items.append(item)
                if len(items) >= max_items:
                    break
    return items


def _changelog_highlights(repo: str, branch: str) -> list[str]:
    """Return user-friendly What's New bullets from origin/<branch>:CHANGELOG.md."""
    rc, remote_md, _ = _run_git(repo, "show", f"origin/{branch}:CHANGELOG.md")
    if rc != 0 or not remote_md:
        return []
    remote_items = parse_changelog(remote_md, max_items=10)
    if not remote_items:
        return []

    local_path = os.path.join(repo, "CHANGELOG.md")
    local_set: set[str] = set()
    if os.path.isfile(local_path):
        try:
            with open(local_path, encoding="utf-8", errors="replace") as fh:
                local_set = set(parse_changelog(fh.read(), max_items=30))
        except OSError:
            pass

    new_items = [item for item in remote_items if item not in local_set]
    return (new_items or remote_items)[:8]


def available_channels(platform_name: str | None = None) -> list[tuple[str, str]]:
    """Return OS-appropriate (branch_name, display_label) update channels."""
    plat = (platform_name if platform_name is not None else sys.platform).lower()
    if plat.startswith("win"):
        return [
            ("windows", "Stable (windows)"),
            ("windows-testing", "Testing (windows-testing)"),
        ]
    return [
        ("main", "Stable (main)"),
        ("testing", "Testing (testing)"),
    ]


def current_git_branch() -> str:
    """Return the active git branch name, or empty string if not running from a git checkout."""
    repo = _repo_root()
    if not repo:
        return ""
    rc, branch, _ = _run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    return branch if rc == 0 and branch and branch != "HEAD" else ""


def switch_git_branch(target_branch: str) -> str:
    """Switch the local git checkout to another update channel (e.g. main <-> testing) cleanly."""
    repo = _repo_root()
    if not repo:
        raise UpdateError("Channel switching is only available when running from a git checkout.")

    target = (target_branch or "").strip()
    if not target:
        raise UpdateError("No target branch specified.")

    rc, dirty, _ = _run_git(repo, "status", "--porcelain")
    if rc == 0 and dirty:
        raise UpdateError(
            "You have uncommitted local changes in the repository. "
            "Commit or stash them before switching update channels."
        )

    rc, _out, err = _run_git(repo, "fetch", "origin", target, timeout=30)
    if rc != 0:
        raise UpdateError(f"Could not fetch branch '{target}' from origin: {err}")

    rc_ref, _, _ = _run_git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{target}")
    if rc_ref == 0:
        rc, out, err = _run_git(repo, "checkout", target)
    else:
        rc, out, err = _run_git(repo, "checkout", "-b", target, f"origin/{target}")
    if rc != 0:
        raise UpdateError(f"Could not switch to branch '{target}': {err or out}")

    _run_git(repo, "branch", f"--set-upstream-to=origin/{target}", target)
    rc, out, err = _run_git(repo, "pull", "--ff-only", "origin", target, timeout=45)
    if rc != 0:
        raise UpdateError(f"Switched to '{target}', but fast-forward pull failed: {err or out}")
    return f"Switched to {target} and updated to the latest version."


def check_for_updates() -> UpdateInfo:
    """Check whether a newer version is available via Git remote or GitHub Releases."""
    repo = _repo_root()
    if repo:
        rc, branch, _err = _run_git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        if rc == 0 and branch and branch != "HEAD":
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
                _, log_out, _ = _run_git(repo, "log", "--oneline", "-n", "12", f"HEAD..origin/{branch}")
                commits = [line for line in log_out.splitlines() if line.strip()]
                highlights = _changelog_highlights(repo, branch) or summarize_changes(commits)
                return UpdateInfo(
                    available=True,
                    mode="git",
                    current_version=cur_label,
                    latest_version=rem_label,
                    summary="A new version of Steam Save Finder is ready to install.",
                    commits=commits,
                    highlights=highlights,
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

    rel_notes = str(rel.get("body") or "")
    highlights = summarize_changes([], rel_notes) if is_newer else []
    if is_newer and not highlights:
        try:
            cl_branch = "windows" if sys.platform == "win32" else "main"
            cl_req = urllib.request.Request(
                f"https://raw.githubusercontent.com/{REPO_SLUG}/{cl_branch}/CHANGELOG.md",
                headers={"User-Agent": "SteamSaveFinder-Updater"},
            )
            with urllib.request.urlopen(cl_req, timeout=10) as resp:
                highlights = parse_changelog(resp.read().decode("utf-8", errors="replace"))
        except Exception:
            pass
    return UpdateInfo(
        available=is_newer,
        mode="release",
        current_version=f"v{VERSION}",
        latest_version=tag,
        summary=(
            f"Steam Save Finder {tag} is ready to download."
            if is_newer
            else f"You are running the latest version (v{VERSION})."
        ),
        highlights=highlights,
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
    summary = f"Updated Steam Save Finder ({branch}) to the latest version."
    if info.highlights:
        bullets = "\n".join(f"• {h}" for h in info.highlights[:6])
        return f"{summary}\n\nWhat's new:\n{bullets}"
    return summary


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
    """Spawn a fresh detached instance so the current GUI event loop can exit cleanly without freezing."""
    kwargs = {"start_new_session": True} if sys.platform != "win32" else {
        "creationflags": getattr(subprocess, "DETACHED_PROCESS", 0)
    }
    subprocess.Popen([sys.executable, *sys.argv], **kwargs)
