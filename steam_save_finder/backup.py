"""Backup, restore, and Non-Steam -> Steam save transfer engine with strong error handling."""

from __future__ import annotations

import datetime
import difflib
import json
import os
import re
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass, field

from .manifest import normalize, normalize_loose
from .saves import SaveLocation, SaveReport, SaveResolver
from .steam import Game, SteamScanner

BACKUP_FORMAT_VERSION = 1
MANIFEST_MEMBER = "backup_manifest.json"
MAX_TRANSFER_BYTES_SAFETY_MARGIN = 5 * 1024 * 1024  # 5 MiB free space cushion


class SaveOperationError(Exception):
    """Raised when a backup, restore, or transfer cannot safely proceed."""


@dataclass
class BackupLocationRecord:
    index: int
    original_path: str
    source: str
    tags: list[str]
    files: int
    size: int


@dataclass
class BackupRecord:
    archive_path: str
    created_at: float
    game_uid: str
    game_name: str
    game_kind: str
    appid: int
    runtime: str
    note: str = ""
    auto_safety: bool = False
    locations: list[BackupLocationRecord] = field(default_factory=list)
    total_files: int = 0
    total_size: int = 0
    archive_size: int = 0

    @property
    def id(self) -> str:
        return os.path.basename(self.archive_path)


@dataclass
class TransferCandidate:
    game: Game
    confidence: str  # "exact_id" | "manifest" | "name" | "fuzzy" | "manual"
    reason: str
    score: float


@dataclass
class TransferTargetPath:
    path: str
    label: str
    exists: bool
    note: str = ""
    requires_prefix: bool = False
    already_shared: bool = False


@dataclass
class OperationResult:
    files_copied: int = 0
    bytes_copied: int = 0
    safety_backup: BackupRecord | None = None
    warnings: list[str] = field(default_factory=list)
    destination: str = ""


# ------------------------------------------------------------------ fs helpers


def _safe_slug(text: str, max_len: int = 48) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", text.strip()).strip("._-")
    return (slug[:max_len] or "game")


def _dir_size_and_count(path: str) -> tuple[int, int]:
    total_size, total_files = 0, 0
    if not os.path.isdir(path):
        return 0, 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            fp = os.path.join(root, fn)
            try:
                if not os.path.islink(fp):
                    total_size += os.path.getsize(fp)
                    total_files += 1
            except OSError:
                pass
    return total_size, total_files


def _check_free_space(target_dir: str, needed_bytes: int) -> None:
    probe = os.path.normpath(os.path.abspath(target_dir))
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    if not probe or not os.path.exists(probe):
        return
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return
    required = needed_bytes + MAX_TRANSFER_BYTES_SAFETY_MARGIN
    if usage.free < required:
        raise SaveOperationError(
            f"Not enough free disk space on {probe}: "
            f"need ~{required // 1048576 + 1} MB, only {usage.free // 1048576} MB available."
        )


def _paths_overlap(a: str, b: str) -> bool:
    ra = os.path.normcase(os.path.realpath(a)).rstrip("\\/")
    rb = os.path.normcase(os.path.realpath(b)).rstrip("\\/")
    if ra == rb:
        return True
    return ra.startswith(rb + os.sep) or rb.startswith(ra + os.sep)


def _validate_zip_member(member: str, dest_root: str) -> str:
    """Prevent zip-slip path traversal attacks on both Windows and POSIX."""
    clean = member.replace("\\", "/")
    norm = os.path.normpath(clean).lstrip("\\/")
    if norm.startswith("..") or os.path.isabs(norm) or re.match(r"^[A-Za-z]:", norm):
        raise SaveOperationError(f"Unsafe path in backup archive: {member}")
    dest = os.path.realpath(os.path.join(dest_root, norm))
    root_real = os.path.realpath(dest_root)
    nc_dest = os.path.normcase(dest)
    nc_root = os.path.normcase(root_real)
    if nc_dest != nc_root and not nc_dest.startswith(nc_root + os.sep):
        raise SaveOperationError(f"Unsafe target path outside destination: {member}")
    return dest


_ARCHIVE_JUNK_NAMES = {".ds_store", "thumbs.db", "desktop.ini", "backup_manifest.json", "manifest.json"}
_SSF_WRAPPER_RE = re.compile(
    r"^(?:safety_)?\d{8}_\d{6}_|_\d+_\d{8}_\d{6}$",
    re.IGNORECASE,
)


def extract_save_archive_to_dir(
    archive_path: str,
    staging_dir: str,
    *,
    location_index: int = 0,
    dest_dir: str = "",
    archive_stem: str = "",
) -> int:
    """Safely extract a save or backup .zip into staging_dir, unwrapping re-zipped wrapper folders.

    Handles:
    - SteamSaveFinder backups (loc_0/..., backup_manifest.json)
    - Re-zipped backups (<wrapper>/loc_0/..., <wrapper>/backup_manifest.json)
    - Re-zipped extracted save folders (<wrapper>/save0) without disturbing real game subfolders
    """
    with zipfile.ZipFile(archive_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise SaveOperationError(f"Archive is corrupted ({bad}).")

        entries: list[tuple[zipfile.ZipInfo, str]] = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            raw_name = info.filename.replace("\\", "/").lstrip("/")
            parts = [p for p in raw_name.split("/") if p]
            if not parts:
                continue
            if any(p == "__MACOSX" for p in parts):
                continue
            if parts[-1].lower() in _ARCHIVE_JUNK_NAMES:
                continue
            entries.append((info, "/".join(parts)))

        if not entries:
            return 0

        # Step 1: Unwrap loc_N/ (at root or inside a single re-zipped wrapper folder)
        loc_prefix = f"loc_{location_index}/"
        if any(rel.startswith(loc_prefix) for _, rel in entries):
            entries = [(info, rel[len(loc_prefix):]) for info, rel in entries if rel.startswith(loc_prefix)]
        else:
            top_parts = {rel.split("/", 1)[0] for _, rel in entries if "/" in rel}
            has_root_files = any("/" not in rel for _, rel in entries)
            if not has_root_files and len(top_parts) == 1:
                wrapper = next(iter(top_parts))
                wrapped_loc = f"{wrapper}/{loc_prefix}"
                if any(rel.startswith(wrapped_loc) for _, rel in entries):
                    entries = [
                        (info, rel[len(wrapped_loc):])
                        for info, rel in entries
                        if rel.startswith(wrapped_loc)
                    ]

        # Step 2: Unwrap a single top-level wrapper folder when it looks like a re-zipped archive folder
        has_root_files = any("/" not in rel for _, rel in entries)
        top_parts = {rel.split("/", 1)[0] for _, rel in entries if "/" in rel}
        if not has_root_files and len(top_parts) == 1:
            wrapper = next(iter(top_parts))
            dest_has_same_subdir = bool(dest_dir and os.path.isdir(os.path.join(dest_dir, wrapper)))
            if not dest_has_same_subdir:
                should_unwrap = False
                if archive_stem and wrapper.lower() == archive_stem.lower():
                    should_unwrap = True
                elif dest_dir and wrapper.lower() == os.path.basename(dest_dir.rstrip("\\/")).lower():
                    should_unwrap = True
                elif _SSF_WRAPPER_RE.search(wrapper):
                    should_unwrap = True
                elif dest_dir and os.path.isdir(dest_dir):
                    try:
                        existing_root_files = {
                            fn.lower()
                            for fn in os.listdir(dest_dir)
                            if os.path.isfile(os.path.join(dest_dir, fn))
                        }
                    except OSError:
                        existing_root_files = set()
                    if existing_root_files:
                        prefix = f"{wrapper}/"
                        wrapped_root_files = {
                            rel[len(prefix):].lower()
                            for _, rel in entries
                            if rel.startswith(prefix) and "/" not in rel[len(prefix):]
                        }
                        if wrapped_root_files & existing_root_files:
                            should_unwrap = True

                if should_unwrap:
                    prefix = f"{wrapper}/"
                    entries = [(info, rel[len(prefix):]) for info, rel in entries if rel.startswith(prefix)]

        extracted = 0
        for info, rel in entries:
            out_file = _validate_zip_member(rel, staging_dir)
            os.makedirs(os.path.dirname(out_file), exist_ok=True)
            with zf.open(info, "r") as src_f, open(out_file, "wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f)
            extracted += 1

        return extracted


# --------------------------------------------------------------- backup manager


class BackupManager:
    def __init__(self, backup_dir: str):
        self.backup_dir = os.path.expanduser(backup_dir)

    def _game_backup_dir(self, game: Game) -> str:
        folder = f"{_safe_slug(game.name)}_{game.kind}_{game.appid}"
        return os.path.join(self.backup_dir, folder)

    def create_backup(
        self,
        game: Game,
        locations: list[SaveLocation],
        note: str = "",
        auto_safety: bool = False,
    ) -> BackupRecord:
        """Create a zip backup archive containing all selected existing save locations."""
        valid = [loc for loc in locations if loc.path and os.path.isdir(loc.path)]
        if not valid:
            raise SaveOperationError(
                f"No existing save folders to back up for {game.name}."
            )

        # Calculate total size & verify free space
        est_size = 0
        for loc in valid:
            sz, _ = _dir_size_and_count(loc.path)
            est_size += sz
        _check_free_space(self.backup_dir, est_size)

        target_dir = self._game_backup_dir(game)
        try:
            os.makedirs(target_dir, exist_ok=True)
        except OSError as exc:
            raise SaveOperationError(
                f"Cannot create backup folder {target_dir}: {exc}"
            ) from exc

        now = time.time()
        ts = datetime.datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S")
        tag = "safety_" if auto_safety else ""
        archive_name = f"{tag}{ts}_{_safe_slug(game.name, 32)}.zip"
        archive_path = os.path.join(target_dir, archive_name)

        # Ensure unique filename if two backups happen within the same second
        counter = 1
        while os.path.exists(archive_path):
            archive_name = f"{tag}{ts}_{counter}_{_safe_slug(game.name, 32)}.zip"
            archive_path = os.path.join(target_dir, archive_name)
            counter += 1

        records: list[BackupLocationRecord] = []
        total_files = 0
        total_size = 0
        skipped: list[str] = []

        # Write atomically via a temporary file in target_dir
        fd, tmp_path = tempfile.mkstemp(dir=target_dir, prefix=".tmp_backup_", suffix=".zip")
        os.close(fd)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for idx, loc in enumerate(valid):
                    prefix = f"loc_{idx}"
                    loc_files = 0
                    loc_size = 0
                    base = os.path.realpath(loc.path)
                    for root, _dirs, files in os.walk(base):
                        for fn in files:
                            fp = os.path.join(root, fn)
                            if os.path.islink(fp):
                                continue
                            rel = os.path.relpath(fp, base).replace(os.sep, "/")
                            arcname = f"{prefix}/{rel}"
                            try:
                                sz = os.path.getsize(fp)
                                zf.write(fp, arcname)
                                loc_files += 1
                                loc_size += sz
                            except OSError as exc:
                                skipped.append(f"{rel}: {exc}")
                    records.append(
                        BackupLocationRecord(
                            index=idx,
                            original_path=loc.path,
                            source=loc.source,
                            tags=sorted(loc.tags),
                            files=loc_files,
                            size=loc_size,
                        )
                    )
                    total_files += loc_files
                    total_size += loc_size

                if total_files == 0:
                    raise SaveOperationError(
                        "Selected save folders do not contain any readable files to back up."
                    )

                manifest = {
                    "format_version": BACKUP_FORMAT_VERSION,
                    "created_at": now,
                    "game_uid": game.uid,
                    "game_name": game.name,
                    "game_kind": game.kind,
                    "appid": game.appid,
                    "runtime": game.runtime,
                    "note": note.strip(),
                    "auto_safety": auto_safety,
                    "total_files": total_files,
                    "total_size": total_size,
                    "skipped": skipped,
                    "locations": [
                        {
                            "index": r.index,
                            "original_path": r.original_path,
                            "source": r.source,
                            "tags": r.tags,
                            "files": r.files,
                            "size": r.size,
                        }
                        for r in records
                    ],
                }
                zf.writestr(MANIFEST_MEMBER, json.dumps(manifest, indent=2))

            # Verify archive integrity before committing
            with zipfile.ZipFile(tmp_path, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    raise SaveOperationError(f"Backup archive integrity check failed on {bad}")

            os.replace(tmp_path, archive_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

        return BackupRecord(
            archive_path=archive_path,
            created_at=now,
            game_uid=game.uid,
            game_name=game.name,
            game_kind=game.kind,
            appid=game.appid,
            runtime=game.runtime,
            note=note.strip(),
            auto_safety=auto_safety,
            locations=records,
            total_files=total_files,
            total_size=total_size,
            archive_size=os.path.getsize(archive_path),
        )

    def read_backup(self, archive_path: str) -> BackupRecord | None:
        if not os.path.isfile(archive_path):
            return None
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                if MANIFEST_MEMBER not in zf.namelist():
                    return None
                data = json.loads(zf.read(MANIFEST_MEMBER).decode("utf-8"))
        except (OSError, zipfile.BadZipFile, ValueError, KeyError):
            return None

        locs = []
        for item in data.get("locations", []):
            locs.append(
                BackupLocationRecord(
                    index=int(item.get("index", 0)),
                    original_path=str(item.get("original_path", "")),
                    source=str(item.get("source", "")),
                    tags=list(item.get("tags", [])),
                    files=int(item.get("files", 0)),
                    size=int(item.get("size", 0)),
                )
            )
        try:
            arch_size = os.path.getsize(archive_path)
        except OSError:
            arch_size = 0

        return BackupRecord(
            archive_path=archive_path,
            created_at=float(data.get("created_at", 0.0)),
            game_uid=str(data.get("game_uid", "")),
            game_name=str(data.get("game_name", "Unknown")),
            game_kind=str(data.get("game_kind", "steam")),
            appid=int(data.get("appid", 0)),
            runtime=str(data.get("runtime", "native")),
            note=str(data.get("note", "")),
            auto_safety=bool(data.get("auto_safety", False)),
            locations=locs,
            total_files=int(data.get("total_files", 0)),
            total_size=int(data.get("total_size", 0)),
            archive_size=arch_size,
        )

    def list_backups(self, game: Game | None = None) -> list[BackupRecord]:
        """List backups for a specific game, or all backups if game is None."""
        if not os.path.isdir(self.backup_dir):
            return []
        records: list[BackupRecord] = []
        for root, _dirs, files in os.walk(self.backup_dir):
            for fn in files:
                if not fn.lower().endswith(".zip") or fn.startswith(".tmp_"):
                    continue
                rec = self.read_backup(os.path.join(root, fn))
                if not rec:
                    continue
                if game is None or rec.game_uid == game.uid:
                    records.append(rec)
        records.sort(key=lambda r: r.created_at, reverse=True)
        return records

    def delete_backup(self, record: BackupRecord) -> None:
        try:
            os.unlink(record.archive_path)
        except OSError as exc:
            raise SaveOperationError(f"Could not delete backup: {exc}") from exc
        # Clean up empty parent folder
        parent = os.path.dirname(record.archive_path)
        try:
            nc_p = os.path.normcase(os.path.realpath(parent))
            nc_b = os.path.normcase(os.path.realpath(self.backup_dir))
            if nc_p.startswith(nc_b + os.sep) and not os.listdir(parent):
                os.rmdir(parent)
        except OSError:
            pass

    def restore_backup(
        self,
        record: BackupRecord,
        game: Game | None = None,
        clean_replace: bool = False,
        create_safety_backup: bool = True,
        override_target: str = "",
    ) -> OperationResult:
        """Restore a backup archive back to its original paths (or override_target)."""
        if not os.path.isfile(record.archive_path):
            raise SaveOperationError("Backup archive file no longer exists on disk.")

        try:
            with zipfile.ZipFile(record.archive_path, "r") as zf:
                bad = zf.testzip()
                if bad is not None:
                    raise SaveOperationError(f"Backup archive is corrupted (failed entry: {bad}).")
                names = zf.namelist()
        except zipfile.BadZipFile as exc:
            raise SaveOperationError(f"Backup archive is not a valid zip file: {exc}") from exc

        if not record.locations:
            raise SaveOperationError("Backup manifest lists no save locations.")

        targets: list[tuple[BackupLocationRecord, str]] = []
        for loc in record.locations:
            dest = override_target if (override_target and len(record.locations) == 1) else loc.original_path
            if not dest:
                raise SaveOperationError("Backup contains a location with an empty target path.")
            targets.append((loc, dest))

        # Check disk space for each target
        for loc, dest in targets:
            _check_free_space(dest, loc.size)

        result = OperationResult(destination=targets[0][1])

        # Take an automatic safety snapshot of any existing files before overwriting
        if create_safety_backup and game is not None:
            existing_locs = [
                SaveLocation(path=dest, source="manifest", tags={"save"}, matched=True)
                for _loc, dest in targets
                if os.path.isdir(dest) and _dir_size_and_count(dest)[1] > 0
            ]
            if existing_locs:
                try:
                    result.safety_backup = self.create_backup(
                        game,
                        existing_locs,
                        note=f"Auto-backup before restoring {record.id}",
                        auto_safety=True,
                    )
                except SaveOperationError as exc:
                    raise SaveOperationError(
                        f"Aborted restore because safety backup failed: {exc}"
                    ) from exc

        # Extract into a staging directory first, then move/copy into place
        staging_root = tempfile.mkdtemp(prefix="ssf_restore_")
        try:
            with zipfile.ZipFile(record.archive_path, "r") as zf:
                for loc, dest in targets:
                    prefix = f"loc_{loc.index}/"
                    members = [n for n in names if n.startswith(prefix) and not n.endswith("/")]
                    if not members:
                        result.warnings.append(f"No files stored for {dest}")
                        continue

                    loc_stage = os.path.join(staging_root, f"loc_{loc.index}")
                    os.makedirs(loc_stage, exist_ok=True)
                    for m in members:
                        rel = m[len(prefix):]
                        staged_file = _validate_zip_member(rel, loc_stage)
                        os.makedirs(os.path.dirname(staged_file), exist_ok=True)
                        with zf.open(m, "r") as src_f, open(staged_file, "wb") as dst_f:
                            shutil.copyfileobj(src_f, dst_f)

                    try:
                        os.makedirs(dest, exist_ok=True)
                    except OSError as exc:
                        raise SaveOperationError(f"Cannot create destination folder {dest}: {exc}") from exc

                    copied, nbytes, warns = _apply_staged_directory(loc_stage, dest, clean_replace)
                    result.files_copied += copied
                    result.bytes_copied += nbytes
                    result.warnings.extend(warns)
        finally:
            shutil.rmtree(staging_root, ignore_errors=True)

        return result


# --------------------------------------------------------------- transfer engine


def _apply_staged_directory(src_dir: str, dest_dir: str, clean_replace: bool) -> tuple[int, int, list[str]]:
    """Copy staged files into dest_dir. If clean_replace is True, clear dest_dir safely first."""
    warnings: list[str] = []
    if clean_replace and os.path.isdir(dest_dir):
        for entry in os.scandir(dest_dir):
            try:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.unlink(entry.path)
            except OSError as exc:
                warnings.append(f"Could not remove old {entry.name}: {exc}")

    files_copied = 0
    bytes_copied = 0
    for root, _dirs, files in os.walk(src_dir):
        rel_root = os.path.relpath(root, src_dir)
        out_dir = dest_dir if rel_root == "." else os.path.join(dest_dir, rel_root)
        try:
            os.makedirs(out_dir, exist_ok=True)
        except OSError as exc:
            raise SaveOperationError(f"Cannot create folder {out_dir}: {exc}") from exc

        for fn in files:
            src_file = os.path.join(root, fn)
            if os.path.islink(src_file):
                continue
            dst_file = os.path.join(out_dir, fn)
            try:
                shutil.copy2(src_file, dst_file)
                files_copied += 1
                bytes_copied += os.path.getsize(dst_file)
            except OSError as exc:
                warnings.append(f"Failed to copy {fn}: {exc}")

    if files_copied == 0:
        raise SaveOperationError("No files were copied to the destination folder.")
    return files_copied, bytes_copied, warnings


def resolve_restore_override(record: BackupRecord, report: SaveReport | None) -> str:
    """If a single-location backup came from another machine or OS, return the best local save path."""
    if not report or len(record.locations) != 1:
        return ""
    orig = record.locations[0].original_path or ""
    if orig and os.path.isdir(orig):
        return ""
    is_win_path = bool(re.match(r"^[A-Za-z]:[\\/]", orig))
    is_foreign_os = (os.name != "nt" and is_win_path) or (os.name == "nt" and orig.startswith("/"))
    parent_exists = bool(orig and os.path.isdir(os.path.dirname(orig.rstrip("\\/"))))
    if is_foreign_os or not parent_exists:
        if report.best and report.best.path:
            return report.best.path
        non_cfg = [l for l in report.missing if not l.is_config_only and l.path]
        if non_cfg:
            return non_cfg[0].path
        if report.missing and report.missing[0].path:
            return report.missing[0].path
    return ""


class SaveTransferManager:
    """Matches Non-Steam games to Steam versions and transfers saves safely."""

    def __init__(self, scanner: SteamScanner, resolver: SaveResolver, backups: BackupManager):
        self.scanner = scanner
        self.resolver = resolver
        self.backups = backups

    def find_matching_steam_games(
        self,
        source_game: Game,
        source_report: SaveReport | None = None,
        all_games: list[Game] | None = None,
    ) -> list[TransferCandidate]:
        """Find installed Steam games that appear to be the Steam version of a non-Steam game."""
        games = all_games if all_games is not None else self.scanner.games
        steam_games = [g for g in games if g.kind == "steam" and not g.is_tool]
        if not steam_games:
            return []

        if source_report is None:
            source_report = self.resolver.resolve(source_game)

        src_norm = normalize(source_game.name)
        src_loose = normalize_loose(source_game.name)
        src_manifest = normalize(source_report.manifest_name) if source_report.manifest_name else ""
        detected_id = source_report.detected_steam_id

        candidates: list[TransferCandidate] = []
        for sg in steam_games:
            if detected_id and sg.appid == detected_id:
                candidates.append(
                    TransferCandidate(sg, "exact_id", f"Matches detected Steam App ID {detected_id}", 1.0)
                )
                continue

            sg_mname, _ = self.resolver.manifest.by_steam_id(sg.appid) if self.resolver.manifest.loaded else (None, None)
            sg_mnorm = normalize(sg_mname) if sg_mname else ""
            if src_manifest and sg_mnorm:
                if src_manifest == sg_mnorm:
                    candidates.append(
                        TransferCandidate(sg, "manifest", f"Same game in database (“{sg_mname}”)", 0.98)
                    )
                    continue
                # Both matched different games in the database: do not fuzzy-match them
                continue

            sg_norm = normalize(sg.name)
            sg_loose = normalize_loose(sg.name)
            if src_norm and (src_norm == sg_norm or (src_loose and src_loose == sg_loose)):
                candidates.append(TransferCandidate(sg, "name", "Exact title match", 0.95))
                continue

            best_ratio = 0.0
            for a in (src_norm, src_loose):
                for b in (sg_norm, sg_loose):
                    if a and b and min(len(a), len(b)) >= 5:
                        ratio = difflib.SequenceMatcher(None, a, b).ratio()
                        best_ratio = max(best_ratio, ratio)
            if best_ratio >= 0.88:
                candidates.append(
                    TransferCandidate(sg, "fuzzy", f"Similar title ({int(best_ratio * 100)}% match)", best_ratio)
                )

        candidates.sort(key=lambda c: (-c.score, c.game.name.lower()))
        return candidates

    def find_matching_nonsteam_games(
        self,
        steam_game: Game,
        all_games: list[Game] | None = None,
    ) -> list[TransferCandidate]:
        """Reverse lookup: find non-Steam shortcuts matching a given Steam game."""
        games = all_games if all_games is not None else self.scanner.games
        shortcuts = [g for g in games if g.kind == "shortcut" and not g.is_tool]
        if not shortcuts:
            return []

        sg_norm = normalize(steam_game.name)
        sg_loose = normalize_loose(steam_game.name)
        sg_mname, _ = self.resolver.manifest.by_steam_id(steam_game.appid) if self.resolver.manifest.loaded else (None, None)
        sg_mnorm = normalize(sg_mname) if sg_mname else ""

        matches: list[TransferCandidate] = []
        for sc in shortcuts:
            sc_norm = normalize(sc.name)
            sc_loose = normalize_loose(sc.name)
            if sc_norm and (sc_norm == sg_norm or (sc_loose and sc_loose == sg_loose)):
                matches.append(TransferCandidate(sc, "name", "Exact title match", 0.95))
                continue
            if sg_mnorm and sc_loose and (sc_loose == sg_mnorm or sc_norm == sg_mnorm):
                matches.append(TransferCandidate(sc, "manifest", f"Matches “{sg_mname}”", 0.92))
                continue
            ratio = difflib.SequenceMatcher(None, sc_loose or sc_norm, sg_loose or sg_norm).ratio()
            if ratio >= 0.88 and min(len(sc_norm), len(sg_norm)) >= 5:
                matches.append(TransferCandidate(sc, "fuzzy", f"Similar title ({int(ratio * 100)}% match)", ratio))

        matches.sort(key=lambda c: (-c.score, c.game.name.lower()))
        return matches

    def suggest_target_paths(
        self,
        source_game: Game,
        source_loc: SaveLocation,
        target_game: Game,
        target_report: SaveReport | None = None,
    ) -> list[TransferTargetPath]:
        """Compute sensible destination save folders on target_game for source_loc."""
        if target_report is None:
            target_report = self.resolver.resolve(target_game)

        targets: list[TransferTargetPath] = []
        seen: set[str] = set()

        def add(path: str, label: str, note: str = "", requires_prefix: bool = False):
            norm = os.path.normpath(path)
            key = os.path.normcase(os.path.realpath(norm) if os.path.exists(norm) else norm)
            if key in seen:
                return
            seen.add(key)
            shared = _paths_overlap(source_loc.path, norm)
            targets.append(
                TransferTargetPath(
                    path=norm,
                    label=label + (" (Already shared)" if shared else ""),
                    exists=os.path.isdir(norm),
                    note=(
                        "Both the non-Steam and Steam versions already save to this exact folder."
                        if shared
                        else note
                    ),
                    requires_prefix=requires_prefix,
                    already_shared=shared,
                )
            )

        # 1. If source is a Steam emulator folder (GSE / Goldberg / RUNE / CODEX), prioritize Steam Cloud remote
        if source_loc.source == "emulator" and target_game.kind == "steam":
            for u in self.scanner.users:
                ud = self.scanner.userdata_dir(u.account_id)
                if ud:
                    remote = os.path.join(ud, str(target_game.appid), "remote")
                    add(
                        remote,
                        f"Steam Cloud userdata folder ({u.label})",
                        "Steam emulator saves usually map directly to Steam Cloud remote/",
                    )
                    break

        # 2. If source is inside a Proton prefix (not emulator) and target is also Proton,
        #    prioritize the exact mirrored relative path inside the Steam game's Proton prefix!
        if source_loc.source != "emulator" and source_game.prefix and target_game.runtime == "proton":
            src_pfx = os.path.realpath(source_game.prefix)
            src_real = os.path.realpath(source_loc.path)
            if src_real.startswith(src_pfx + os.sep):
                rel = os.path.relpath(src_real, src_pfx)
                if target_game.prefix:
                    mirrored = os.path.join(target_game.prefix, rel)
                    add(
                        mirrored,
                        "Matching Proton prefix path on Steam version (Recommended)",
                        "Exact same folder inside Steam game's Proton prefix",
                    )
                else:
                    base_lib = target_game.library or (self.scanner.libraries[0] if self.scanner.libraries else None)
                    if base_lib:
                        expected_pfx = os.path.join(base_lib.steamapps, "compatdata", str(target_game.appid), "pfx")
                        add(
                            os.path.join(expected_pfx, rel),
                            "Expected Proton prefix path (prefix not initialized yet)",
                            "Tip: Launch the Steam game once first so Steam creates its Proton prefix.",
                            requires_prefix=True,
                        )

        # 3. Existing matched save locations on target_game (save-tagged first)
        for loc in target_report.found:
            if loc.is_config_only:
                continue
            add(loc.path, "Detected save folder on Steam version", loc.note or loc.source)

        # 4. Expected (not yet created) manifest paths on target_game
        for loc in target_report.missing:
            if loc.is_config_only:
                continue
            req = target_game.runtime == "proton" and not target_game.prefix
            add(
                loc.path,
                "Expected database save path on Steam version",
                "Folder will be created during transfer",
                requires_prefix=req,
            )

        # 5. If source is in gamedir, mirror relative path into target install_dir
        if source_game.install_dir and target_game.install_dir:
            s_inst = os.path.realpath(source_game.install_dir)
            s_real = os.path.realpath(source_loc.path)
            if s_real.startswith(s_inst + os.sep):
                rel = os.path.relpath(s_real, s_inst)
                add(
                    os.path.join(target_game.install_dir, rel),
                    "Matching subfolder inside Steam game install directory",
                )

        # 6. Fallback: Steam Cloud folder even if empty
        if target_game.kind == "steam":
            for u in self.scanner.users:
                ud = self.scanner.userdata_dir(u.account_id)
                if ud:
                    add(
                        os.path.join(ud, str(target_game.appid), "remote"),
                        f"Steam userdata remote folder ({u.label})",
                        "Used by games that store saves in Steam Cloud userdata",
                    )
                    break

        # Keep non-shared targets ahead of already-shared targets so transfers default to a valid destination
        targets.sort(key=lambda t: (1 if t.already_shared else 0))
        return targets

    def transfer(
        self,
        source_path: str,
        dest_path: str,
        target_game: Game,
        clean_replace: bool = False,
        create_safety_backup: bool = True,
    ) -> OperationResult:
        """Copy save files from source_path to dest_path with full validation and safety backup."""
        if not source_path or not os.path.isdir(source_path):
            raise SaveOperationError(f"Source save folder does not exist: {source_path}")
        if not dest_path or not dest_path.strip():
            raise SaveOperationError("Destination save folder cannot be empty.")

        dest_path = os.path.expanduser(dest_path.strip())
        if _paths_overlap(source_path, dest_path):
            raise SaveOperationError(
                "Source and destination folders overlap or point to the same location."
            )

        src_size, src_files = _dir_size_and_count(source_path)
        if src_files == 0:
            raise SaveOperationError("Source save folder is empty — nothing to transfer.")

        _check_free_space(dest_path, src_size)

        result = OperationResult(destination=dest_path)

        # Auto safety backup of target's existing saves before modifying dest_path
        if create_safety_backup and os.path.isdir(dest_path):
            _, existing_files = _dir_size_and_count(dest_path)
            if existing_files > 0:
                try:
                    result.safety_backup = self.backups.create_backup(
                        target_game,
                        [SaveLocation(path=dest_path, source="manifest", tags={"save"}, matched=True)],
                        note=f"Auto-backup before save transfer to {target_game.name}",
                        auto_safety=True,
                    )
                except SaveOperationError as exc:
                    raise SaveOperationError(
                        f"Transfer cancelled because safety backup of target saves failed: {exc}"
                    ) from exc

        # Stage copy first so read errors never leave destination half-wiped
        staging = tempfile.mkdtemp(prefix="ssf_transfer_")
        try:
            src_real = os.path.realpath(source_path)
            for root, _dirs, files in os.walk(src_real):
                rel = os.path.relpath(root, src_real)
                stage_dir = staging if rel == "." else os.path.join(staging, rel)
                os.makedirs(stage_dir, exist_ok=True)
                for fn in files:
                    sf = os.path.join(root, fn)
                    if os.path.islink(sf):
                        continue
                    try:
                        shutil.copy2(sf, os.path.join(stage_dir, fn))
                    except OSError as exc:
                        result.warnings.append(f"Skipped unreadable file {fn}: {exc}")

            try:
                os.makedirs(dest_path, exist_ok=True)
            except OSError as exc:
                raise SaveOperationError(
                    f"Cannot create destination folder {dest_path}: {exc}"
                ) from exc

            copied, nbytes, warns = _apply_staged_directory(staging, dest_path, clean_replace)
            result.files_copied = copied
            result.bytes_copied = nbytes
            result.warnings.extend(warns)
        finally:
            shutil.rmtree(staging, ignore_errors=True)

        return result
