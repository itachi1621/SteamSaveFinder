"""Dialogs for Backup & Restore and Non-Steam -> Steam Save Transfer."""

from __future__ import annotations

import os
import shutil
import tempfile
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, GLib, Gtk, Pango

from .backup import (
    BackupManager,
    BackupRecord,
    OperationResult,
    SaveOperationError,
    SaveTransferManager,
    TransferCandidate,
    TransferTargetPath,
    resolve_restore_override,
)
from .agent import DEFAULT_AGENT_PORT, _is_game_running, _local_ip_hint
from .desktop import format_bytes, format_timestamp, open_uri, pretty_path
from .gdrive import CloudBackupRecord, DriveError, parse_credentials_json
from .remote import RemoteAgentClient, RemoteDevice, RemoteError, discover_lan_agents, match_remote_games
from .saves import SOURCE_LABELS, SaveLocation, SaveReport
from .steam import Game
from .updater import (
    UpdateError,
    UpdateInfo,
    apply_git_update,
    available_channels,
    check_for_updates,
    current_git_branch,
    restart_app,
    switch_git_branch,
)


def _escape(text: str) -> str:
    return GLib.markup_escape_text(text or "")


def show_error_dialog(parent: Gtk.Widget, heading: str, body: str) -> None:
    dlg = Adw.AlertDialog(heading=heading, body=body)
    dlg.add_response("ok", "OK")
    dlg.set_default_response("ok")
    dlg.set_close_response("ok")
    dlg.present(parent)


# ------------------------------------------------------------ Backup & Restore


class BackupRestoreDialog(Adw.PreferencesDialog):
    """Create, browse, restore, and delete save backups for a game."""

    def __init__(self, window, game: Game, report: SaveReport):
        super().__init__()
        self._win = window
        self._game = game
        self._report = report
        self._busy = False
        self._loc_switches: list[tuple[SaveLocation, Adw.SwitchRow]] = []
        self._backup_rows: list[Gtk.Widget] = []
        self._cloud_rows: list[Gtk.Widget] = []

        self.set_title(f"Backups — {game.name}")
        self.set_content_width(660)
        self.set_content_height(620)

        page = Adw.PreferencesPage()
        self.add(page)

        # ---- Group 1: Create Backup ----
        self._create_group = Adw.PreferencesGroup(
            title="Create New Backup",
            description=_escape(
                f"Save a compressed snapshot of {game.name}'s save files so you can restore them anytime."
            ),
        )
        page.add(self._create_group)

        existing = [l for l in report.found if l.folder_exists]
        if existing:
            for loc in existing:
                row = Adw.SwitchRow(
                    title=_escape(pretty_path(loc.path)),
                    subtitle=_escape(
                        f"{SOURCE_LABELS.get(loc.source, loc.source)} · "
                        f"{loc.files:,} file{'s' if loc.files != 1 else ''} · {format_bytes(loc.size)}"
                    ),
                )
                row.set_active(not loc.is_config_only)
                self._create_group.add(row)
                self._loc_switches.append((loc, row))

            self._note_entry = Adw.EntryRow(title="Optional Label / Note")
            self._create_group.add(self._note_entry)

            btn_row = Adw.ActionRow(
                title="Snapshot Selected Folders",
                subtitle="Creates a verified .zip archive with full restore metadata",
            )
            self._backup_spinner = Gtk.Spinner()
            self._backup_spinner.set_valign(Gtk.Align.CENTER)
            self._backup_spinner.set_visible(False)
            btn_row.add_suffix(self._backup_spinner)

            self._create_btn = Gtk.Button(label="Create Backup")
            self._create_btn.add_css_class("suggested-action")
            self._create_btn.set_valign(Gtk.Align.CENTER)
            self._create_btn.connect("clicked", self._on_create_clicked)
            btn_row.add_suffix(self._create_btn)
            self._create_group.add(btn_row)
        else:
            empty_row = Adw.ActionRow(
                title="No Existing Save Folders Detected",
                subtitle="Play the game once to create save files before taking a backup.",
            )
            self._create_group.add(empty_row)

        # ---- Group 2: Existing Backups ----
        self._list_group = Adw.PreferencesGroup(
            title="Saved Backups for This Game",
            description="Restore a previous snapshot (an automatic safety backup is created first).",
        )
        page.add(self._list_group)

        # ---- Group 2b: Google Drive Cloud Backups ----
        self._cloud_group = Adw.PreferencesGroup(
            title="Google Drive Cloud Backups (Optional)",
            description="Upload, download, or restore save snapshots synced to your Google Drive.",
        )
        cloud_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._cloud_refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh cloud backups")
        self._cloud_refresh_btn.add_css_class("flat")
        self._cloud_refresh_btn.set_valign(Gtk.Align.CENTER)
        self._cloud_refresh_btn.connect("clicked", lambda *_: self._refresh_cloud_backups())
        cloud_hdr.append(self._cloud_refresh_btn)

        gd_cfg_btn = Gtk.Button(label="Google Drive Setup")
        gd_cfg_btn.set_valign(Gtk.Align.CENTER)
        gd_cfg_btn.connect("clicked", lambda *_: self._open_gdrive_setup())
        cloud_hdr.append(gd_cfg_btn)
        self._cloud_group.set_header_suffix(cloud_hdr)
        page.add(self._cloud_group)

        # ---- Group 3: Backup Storage Folder ----
        storage_group = Adw.PreferencesGroup(title="Backup Storage")
        self._dir_row = Adw.ActionRow(
            title="Backup Directory",
            subtitle=_escape(pretty_path(self._win.config.effective_backup_dir)),
        )
        open_dir_btn = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Open backup folder")
        open_dir_btn.add_css_class("flat")
        open_dir_btn.set_valign(Gtk.Align.CENTER)
        open_dir_btn.connect("clicked", self._on_open_backup_dir)
        self._dir_row.add_suffix(open_dir_btn)

        chg_btn = Gtk.Button(label="Change…")
        chg_btn.set_valign(Gtk.Align.CENTER)
        chg_btn.connect("clicked", self._on_change_backup_dir)
        self._dir_row.add_suffix(chg_btn)
        storage_group.add(self._dir_row)
        page.add(storage_group)

        self._refresh_backups()
        self._refresh_cloud_backups()

    def _refresh_backups(self):
        for r in self._backup_rows:
            self._list_group.remove(r)
        self._backup_rows.clear()

        records = self._win.backups.list_backups(self._game)
        if not records:
            row = Adw.ActionRow(
                title="No Backups Yet",
                subtitle="Backups you create for this game will appear here.",
            )
            self._list_group.add(row)
            self._backup_rows.append(row)
            return

        for rec in records:
            title_parts = [format_timestamp(rec.created_at)]
            if rec.note:
                title_parts.append(rec.note)
            elif rec.auto_safety:
                title_parts.append("Automatic safety backup")

            sub_parts = [
                f"{rec.total_files:,} file{'s' if rec.total_files != 1 else ''}",
                f"{format_bytes(rec.total_size)} ({format_bytes(rec.archive_size)} zipped)",
                f"{len(rec.locations)} folder{'s' if len(rec.locations) != 1 else ''}",
            ]
            row = Adw.ActionRow(
                title=_escape(" — ".join(title_parts)),
                subtitle=_escape(" · ".join(sub_parts)),
            )
            if rec.auto_safety:
                badge = Gtk.Label(label="Safety")
                badge.add_css_class("badge")
                badge.add_css_class("neutral")
                badge.set_valign(Gtk.Align.CENTER)
                row.add_suffix(badge)

            restore_btn = Gtk.Button(label="Restore")
            restore_btn.set_valign(Gtk.Align.CENTER)
            restore_btn.connect("clicked", lambda _b, r=rec: self._confirm_restore(r))
            row.add_suffix(restore_btn)

            if self._win.gdrive.is_signed_in:
                up_btn = Gtk.Button(icon_name="document-send-symbolic", tooltip_text="Upload backup to Google Drive")
                up_btn.add_css_class("flat")
                up_btn.set_valign(Gtk.Align.CENTER)
                up_btn.connect("clicked", lambda _b, r=rec: self._upload_to_drive(r))
                row.add_suffix(up_btn)

            push_btn = Gtk.Button(
                icon_name="network-transmit-symbolic",
                tooltip_text="Push this backup to a Steam Deck or remote PC",
            )
            push_btn.add_css_class("flat")
            push_btn.set_valign(Gtk.Align.CENTER)
            push_btn.connect(
                "clicked",
                lambda _b, r=rec: PushBackupToDeviceDialog(
                    self._win,
                    backup_label=r.note or r.id,
                    archive_path=r.archive_path,
                    game_hint=self._game,
                ).present(self),
            )
            row.add_suffix(push_btn)

            open_btn = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Show archive in file manager")
            open_btn.add_css_class("flat")
            open_btn.set_valign(Gtk.Align.CENTER)
            open_btn.connect(
                "clicked",
                lambda _b, p=rec.archive_path: self._win.open_folder(os.path.dirname(p), p),
            )
            row.add_suffix(open_btn)

            del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete backup")
            del_btn.add_css_class("flat")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.connect("clicked", lambda _b, r=rec: self._confirm_delete(r))
            row.add_suffix(del_btn)

            self._list_group.add(row)
            self._backup_rows.append(row)

    def _on_create_clicked(self, _btn):
        if self._busy:
            return
        selected = [loc for loc, sw in self._loc_switches if sw.get_active()]
        if not selected:
            show_error_dialog(self, "No Folders Selected", "Enable at least one save folder to back up.")
            return

        note = self._note_entry.get_text().strip()
        self._busy = True
        self._create_btn.set_sensitive(False)
        self._backup_spinner.set_visible(True)
        self._backup_spinner.start()

        def worker():
            try:
                rec = self._win.backups.create_backup(self._game, selected, note=note)
                GLib.idle_add(self._on_create_done, rec, None)
            except Exception as exc:
                GLib.idle_add(self._on_create_done, None, exc)

        self._win._pool.submit(worker)

    def _on_create_done(self, rec: BackupRecord | None, err: Exception | None):
        self._busy = False
        self._create_btn.set_sensitive(True)
        self._backup_spinner.stop()
        self._backup_spinner.set_visible(False)
        if err:
            show_error_dialog(self, "Backup Failed", str(err))
            return False
        self._note_entry.set_text("")
        self._refresh_backups()
        self._win.toast(
            f"Backed up {rec.total_files:,} file{'s' if rec.total_files != 1 else ''} "
            f"({format_bytes(rec.archive_size)})"
        )
        if self._win.gdrive.is_signed_in and self._win.config.gdrive_auto_upload:
            self._upload_to_drive(rec, silent_start=True)
        return False

    def _confirm_restore(self, rec: BackupRecord):
        if self._busy:
            return
        if _is_game_running(self._game):
            show_error_dialog(
                self,
                "Game Is Currently Running",
                f"Close {self._game.name} before restoring saves so the game does not overwrite them.",
            )
            return
        override = resolve_restore_override(rec, self._report)
        if override:
            targets_txt = f"• {pretty_path(override)} (mapped to this PC's save folder)"
        else:
            targets_txt = "\n".join(f"• {pretty_path(l.original_path)}" for l in rec.locations)
        dlg = Adw.AlertDialog(
            heading="Restore Save Backup?",
            body=f"This will restore {rec.total_files:,} file(s) from {format_timestamp(rec.created_at)} to:\n\n{targets_txt}",
        )
        opts_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        safety_chk = Gtk.CheckButton(label="Create automatic safety backup of current saves first")
        safety_chk.set_active(True)
        clean_chk = Gtk.CheckButton(label="Clean replace (delete extra files currently in target folder)")
        clean_chk.set_active(False)
        opts_box.append(safety_chk)
        opts_box.append(clean_chk)
        dlg.set_extra_child(opts_box)

        dlg.add_response("cancel", "Cancel")
        dlg.add_response("restore", "Restore Saves")
        dlg.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def on_resp(_d, resp):
            if resp == "restore":
                self._run_restore(rec, clean_chk.get_active(), safety_chk.get_active(), override)

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _run_restore(self, rec: BackupRecord, clean_replace: bool, safety_backup: bool, override_target: str = ""):
        self._busy = True

        def worker():
            try:
                res = self._win.backups.restore_backup(
                    rec,
                    game=self._game,
                    clean_replace=clean_replace,
                    create_safety_backup=safety_backup,
                    override_target=override_target,
                )
                GLib.idle_add(self._on_restore_done, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_restore_done, None, exc)

        self._win._pool.submit(worker)

    def _on_restore_done(self, res: OperationResult | None, err: Exception | None):
        self._busy = False
        if err:
            show_error_dialog(self, "Restore Failed", str(err))
            return False
        self._refresh_backups()
        self._win._reports.pop(self._game.uid, None)
        if self._win._selected and self._win._selected.uid == self._game.uid:
            self._win._select_game(self._game, force=True)

        lines = [
            f"Restored {res.files_copied:,} file(s) ({format_bytes(res.bytes_copied)}).",
            f"Destination: {pretty_path(res.destination)}",
        ]
        if res.safety_backup:
            lines.append(f"Safety backup saved as: {res.safety_backup.id}")
        if res.warnings:
            lines.append("\nWarnings:\n• " + "\n• ".join(res.warnings[:5]))

        done_dlg = Adw.AlertDialog(heading="Restore Complete", body="\n".join(lines))
        done_dlg.add_response("open", "Open Save Folder")
        done_dlg.add_response("ok", "Done")
        done_dlg.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
        done_dlg.set_default_response("ok")
        done_dlg.connect(
            "response",
            lambda _d, r: self._win.open_folder(res.destination) if r == "open" else None,
        )
        done_dlg.present(self)
        return False

    def _confirm_delete(self, rec: BackupRecord):
        dlg = Adw.AlertDialog(
            heading="Delete Backup?",
            body=f"Permanently delete {rec.id} ({format_bytes(rec.archive_size)})?",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", lambda _d, r: self._do_delete(rec) if r == "delete" else None)
        dlg.present(self)

    def _do_delete(self, rec: BackupRecord):
        try:
            self._win.backups.delete_backup(rec)
            self._refresh_backups()
            self._win.toast("Backup deleted")
        except SaveOperationError as exc:
            show_error_dialog(self, "Could Not Delete Backup", str(exc))

    def _on_open_backup_dir(self, _btn):
        path = self._win.config.effective_backup_dir
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            show_error_dialog(self, "Cannot Open Backup Directory", str(exc))
            return
        self._win.open_folder(path)

    def _on_change_backup_dir(self, _btn):
        dlg = Gtk.FileDialog(title="Select Backup Storage Folder")
        dlg.select_folder(self._win, None, self._on_backup_dir_chosen)

    def _on_backup_dir_chosen(self, dlg, result):
        try:
            gfile = dlg.select_folder_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        self._win.set_backup_dir(gfile.get_path())
        self._dir_row.set_subtitle(_escape(pretty_path(self._win.config.effective_backup_dir)))
        self._refresh_backups()

    # ---- Google Drive cloud backup helpers ----
    def _open_gdrive_setup(self):
        dlg = GoogleDriveDialog(self._win, on_changed=self._on_gdrive_changed)
        dlg.present(self)

    def _on_gdrive_changed(self):
        self._refresh_backups()
        self._refresh_cloud_backups()

    def _clear_cloud_rows(self):
        for r in self._cloud_rows:
            self._cloud_group.remove(r)
        self._cloud_rows.clear()

    def _refresh_cloud_backups(self):
        self._clear_cloud_rows()
        if not self._win.gdrive.is_signed_in:
            self._cloud_refresh_btn.set_visible(False)
            row = Adw.ActionRow(
                title="Google Drive Not Connected",
                subtitle="Click Google Drive Setup to link an account and sync backups to the cloud.",
            )
            self._cloud_group.add(row)
            self._cloud_rows.append(row)
            return

        self._cloud_refresh_btn.set_visible(True)
        loading = Adw.ActionRow(title="Loading Google Drive backups...")
        spin = Gtk.Spinner(spinning=True)
        spin.set_valign(Gtk.Align.CENTER)
        loading.add_suffix(spin)
        self._cloud_group.add(loading)
        self._cloud_rows.append(loading)

        def worker():
            try:
                recs = self._win.gdrive.list_backups(self._game)
                GLib.idle_add(self._on_cloud_listed, recs, None)
            except Exception as exc:
                GLib.idle_add(self._on_cloud_listed, None, exc)

        self._win._pool.submit(worker)

    def _on_cloud_listed(self, recs: list[CloudBackupRecord] | None, err: Exception | None):
        self._clear_cloud_rows()
        if err:
            row = Adw.ActionRow(title="Could not load Google Drive backups", subtitle=_escape(str(err)))
            self._cloud_group.add(row)
            self._cloud_rows.append(row)
            return False

        if not recs:
            acct = self._win.gdrive.user_email or "connected account"
            row = Adw.ActionRow(
                title="No Cloud Backups for This Game Yet",
                subtitle=_escape(f"Connected as {acct}. Use the upload icon on any local backup above."),
            )
            self._cloud_group.add(row)
            self._cloud_rows.append(row)
            return False

        for crec in recs:
            t_parts = [format_timestamp(crec.created_at) if crec.created_at else crec.name]
            if crec.note:
                t_parts.append(crec.note)
            s_parts = [f"{format_bytes(crec.size)} zipped"]
            if crec.total_files:
                s_parts.insert(0, f"{crec.total_files:,} file{'s' if crec.total_files != 1 else ''}")

            row = Adw.ActionRow(
                title=_escape(" - ".join(t_parts)),
                subtitle=_escape(" · ".join(s_parts)),
            )

            rst_btn = Gtk.Button(label="Restore")
            rst_btn.set_valign(Gtk.Align.CENTER)
            rst_btn.connect("clicked", lambda _b, r=crec: self._download_cloud(r, then_restore=True))
            row.add_suffix(rst_btn)

            push_btn = Gtk.Button(
                icon_name="network-transmit-symbolic",
                tooltip_text="Push this cloud backup to a Steam Deck or remote PC",
            )
            push_btn.add_css_class("flat")
            push_btn.set_valign(Gtk.Align.CENTER)
            push_btn.connect(
                "clicked",
                lambda _b, r=crec: PushBackupToDeviceDialog(
                    self._win,
                    backup_label=r.note or r.name,
                    cloud_record=r,
                    game_hint=self._game,
                ).present(self),
            )
            row.add_suffix(push_btn)

            dl_btn = Gtk.Button(icon_name="document-save-symbolic", tooltip_text="Download to local backups")
            dl_btn.add_css_class("flat")
            dl_btn.set_valign(Gtk.Align.CENTER)
            dl_btn.connect("clicked", lambda _b, r=crec: self._download_cloud(r, then_restore=False))
            row.add_suffix(dl_btn)

            del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete from Google Drive")
            del_btn.add_css_class("flat")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.connect("clicked", lambda _b, r=crec: self._confirm_delete_cloud(r))
            row.add_suffix(del_btn)

            self._cloud_group.add(row)
            self._cloud_rows.append(row)
        return False

    def _upload_to_drive(self, rec: BackupRecord, silent_start: bool = False):
        if not silent_start:
            self._win.toast(f"Uploading {rec.id} to Google Drive...")

        def worker():
            try:
                crec = self._win.gdrive.upload_backup(rec)
                GLib.idle_add(self._on_upload_done, crec, None)
            except Exception as exc:
                GLib.idle_add(self._on_upload_done, None, exc)

        self._win._pool.submit(worker)

    def _on_upload_done(self, crec: CloudBackupRecord | None, err: Exception | None):
        if err:
            show_error_dialog(self, "Google Drive Upload Failed", str(err))
            return False
        self._win.toast(f"Uploaded {crec.name} to Google Drive")
        self._refresh_cloud_backups()
        return False

    def _download_cloud(self, crec: CloudBackupRecord, then_restore: bool):
        self._win.toast(f"Downloading {crec.name} from Google Drive...")

        def worker():
            try:
                local_rec = self._win.gdrive.download_backup(crec, self._win.backups, self._game)
                GLib.idle_add(self._on_download_done, local_rec, then_restore, None)
            except Exception as exc:
                GLib.idle_add(self._on_download_done, None, then_restore, exc)

        self._win._pool.submit(worker)

    def _on_download_done(self, local_rec: BackupRecord | None, then_restore: bool, err: Exception | None):
        if err:
            show_error_dialog(self, "Google Drive Download Failed", str(err))
            return False
        self._refresh_backups()
        if then_restore:
            self._confirm_restore(local_rec)
        else:
            self._win.toast(f"Downloaded {local_rec.id} to local backups")
        return False

    def _confirm_delete_cloud(self, crec: CloudBackupRecord):
        dlg = Adw.AlertDialog(
            heading="Delete Cloud Backup?",
            body=f"Permanently delete {crec.name} from Google Drive? (Local backups will not be affected.)",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", lambda _d, r: self._do_delete_cloud(crec) if r == "delete" else None)
        dlg.present(self)

    def _do_delete_cloud(self, crec: CloudBackupRecord):
        def worker():
            try:
                self._win.gdrive.delete_backup(crec.file_id)
                GLib.idle_add(self._on_delete_cloud_done, None)
            except Exception as exc:
                GLib.idle_add(self._on_delete_cloud_done, exc)

        self._win._pool.submit(worker)

    def _on_delete_cloud_done(self, err: Exception | None):
        if err:
            show_error_dialog(self, "Could Not Delete Cloud Backup", str(err))
            return False
        self._win.toast("Deleted cloud backup from Google Drive")
        self._refresh_cloud_backups()
        return False


# --------------------------------------------------- Non-Steam -> Steam Transfer


class TransferDialog(Adw.PreferencesDialog):
    """Transfer save files from a Non-Steam game version to an installed Steam game."""

    def __init__(
        self,
        window,
        source_game: Game,
        source_report: SaveReport,
        preselected_target: Game | None = None,
    ):
        super().__init__()
        self._win = window
        self._source_game = source_game
        self._source_report = source_report
        self._busy = False
        self._custom_dest = ""
        self._target_paths: list[TransferTargetPath] = []
        self._steam_choices: list[tuple[Game, str]] = []

        self.set_title("Transfer Saves to Steam Version")
        self.set_content_width(680)
        self.set_content_height(640)

        page = Adw.PreferencesPage()
        self.add(page)

        # ---- Step 1: Source Non-Steam Game ----
        src_group = Adw.PreferencesGroup(
            title="1. Source (Non-Steam Version)",
            description=_escape(f"Select which save folder from “{source_game.name}” to transfer."),
        )
        page.add(src_group)

        self._source_locs = [l for l in source_report.found if l.folder_exists]
        if not self._source_locs:
            src_group.add(
                Adw.ActionRow(
                    title="No Source Save Folders Found",
                    subtitle="No existing save files were detected for this non-Steam game.",
                )
            )
            return

        src_labels = [
            f"{pretty_path(l.path)}  ({l.files:,} files · {format_bytes(l.size)})"
            for l in self._source_locs
        ]
        self._src_combo = Adw.ComboRow(title="Source Save Folder")
        self._src_combo.set_model(Gtk.StringList.new(src_labels))
        self._src_combo.connect("notify::selected", lambda *_: self._update_target_paths())
        src_group.add(self._src_combo)

        # ---- Step 2: Target Steam Game ----
        tgt_group = Adw.PreferencesGroup(
            title="2. Destination (Steam Version)",
            description="Matching Steam versions are listed first. You can also choose any installed Steam game.",
        )
        page.add(tgt_group)

        matches = self._win.transfers.find_matching_steam_games(
            source_game, source_report, self._win._all_games
        )
        matched_ids = {c.game.appid for c in matches}
        for c in matches:
            self._steam_choices.append((c.game, f"★ {c.game.name} (#{c.game.appid}) — {c.reason}"))

        other_steam = sorted(
            [g for g in self._win._all_games if g.kind == "steam" and not g.is_tool and g.appid not in matched_ids],
            key=lambda g: g.name.lower(),
        )
        for sg in other_steam:
            self._steam_choices.append((sg, f"{sg.name} (#{sg.appid})"))

        if not self._steam_choices:
            tgt_group.add(
                Adw.ActionRow(
                    title="No Installed Steam Games Found",
                    subtitle="Install the Steam version of the game first, then refresh.",
                )
            )
            return

        self._tgt_game_combo = Adw.ComboRow(title="Target Steam Game")
        self._tgt_game_combo.set_model(Gtk.StringList.new([lbl for _g, lbl in self._steam_choices]))
        if preselected_target:
            for idx, (g, _lbl) in enumerate(self._steam_choices):
                if g.appid == preselected_target.appid:
                    self._tgt_game_combo.set_selected(idx)
                    break
        self._tgt_game_combo.connect("notify::selected", lambda *_: self._on_target_game_changed())
        tgt_group.add(self._tgt_game_combo)

        # ---- Step 3: Destination Save Folder ----
        dst_group = Adw.PreferencesGroup(
            title="3. Destination Save Folder",
            description="Automatically mapped for the Steam version; you can also choose a custom folder.",
        )
        page.add(dst_group)

        self._dst_combo = Adw.ComboRow(title="Target Folder")
        self._dst_combo.connect("notify::selected", lambda *_: self._update_dest_preview())
        dst_group.add(self._dst_combo)

        self._dst_path_row = Adw.ActionRow(title="Selected Destination Path", subtitle="")
        self._dst_path_row.set_subtitle_lines(3)
        browse_btn = Gtk.Button(label="Browse…")
        browse_btn.set_valign(Gtk.Align.CENTER)
        browse_btn.connect("clicked", self._on_browse_custom_dest)
        self._dst_path_row.add_suffix(browse_btn)
        dst_group.add(self._dst_path_row)

        self._prefix_warn_row = Adw.ActionRow(
            title="Proton Prefix Not Initialized Yet",
            subtitle=(
                "Launch the Steam version once in Steam so it creates its Proton prefix before "
                "transferring saves, or pick a different destination folder."
            ),
        )
        self._prefix_warn_row.add_prefix(Gtk.Image.new_from_icon_name("dialog-warning-symbolic"))
        self._prefix_warn_row.set_visible(False)
        dst_group.add(self._prefix_warn_row)

        # ---- Step 4: Safety & Execute ----
        opt_group = Adw.PreferencesGroup(title="4. Transfer Options")
        page.add(opt_group)

        self._safety_sw = Adw.SwitchRow(
            title="Auto-backup Existing Steam Saves",
            subtitle="Takes a safety snapshot of the target folder before copying if files already exist",
        )
        self._safety_sw.set_active(True)
        opt_group.add(self._safety_sw)

        self._clean_sw = Adw.SwitchRow(
            title="Clean Replace Destination Folder",
            subtitle=_escape("Off = merge & overwrite matching files; On = clear existing target files first"),
        )
        self._clean_sw.set_active(False)
        opt_group.add(self._clean_sw)

        run_row = Adw.ActionRow(
            title="Start Save Transfer",
            subtitle="Copies saves safely (your original non-Steam saves are never deleted)",
        )
        self._spinner = Gtk.Spinner()
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._spinner.set_visible(False)
        run_row.add_suffix(self._spinner)

        self._transfer_btn = Gtk.Button(label="Transfer Saves")
        self._transfer_btn.add_css_class("suggested-action")
        self._transfer_btn.set_valign(Gtk.Align.CENTER)
        self._transfer_btn.connect("clicked", self._on_transfer_clicked)
        run_row.add_suffix(self._transfer_btn)
        opt_group.add(run_row)

        self._update_target_paths()

    def _current_source_loc(self) -> SaveLocation | None:
        idx = self._src_combo.get_selected()
        if 0 <= idx < len(self._source_locs):
            return self._source_locs[idx]
        return None

    def _current_target_game(self) -> Game | None:
        idx = self._tgt_game_combo.get_selected()
        if 0 <= idx < len(self._steam_choices):
            return self._steam_choices[idx][0]
        return None

    def _on_target_game_changed(self):
        self._custom_dest = ""
        self._update_target_paths()

    def _update_target_paths(self):
        src_loc = self._current_source_loc()
        tgt_game = self._current_target_game()
        if not src_loc or not tgt_game:
            return

        tgt_rep = self._win._reports.get(tgt_game.uid)
        if tgt_rep is None:
            tgt_rep = self._win.resolver.resolve(tgt_game)
            self._win._reports[tgt_game.uid] = tgt_rep

        self._target_paths = self._win.transfers.suggest_target_paths(
            self._source_game, src_loc, tgt_game, tgt_rep
        )
        labels = []
        for tp in self._target_paths:
            status = "exists" if tp.exists else "will create"
            labels.append(f"{tp.label} ({status})")
        if not labels:
            labels.append("Choose a custom folder using Browse…")

        self._dst_combo.set_model(Gtk.StringList.new(labels))
        self._dst_combo.set_selected(0)
        self._update_dest_preview()

    def _selected_dest(self) -> tuple[str, bool]:
        if self._custom_dest:
            return self._custom_dest, False
        idx = self._dst_combo.get_selected()
        if 0 <= idx < len(self._target_paths):
            tp = self._target_paths[idx]
            return tp.path, tp.requires_prefix
        return "", False

    def _update_dest_preview(self):
        path, req_pfx = self._selected_dest()
        if path:
            prefix = "(Custom) " if self._custom_dest else ""
            self._dst_path_row.set_subtitle(_escape(prefix + pretty_path(path)))
        else:
            self._dst_path_row.set_subtitle("No destination selected — click Browse…")
        self._prefix_warn_row.set_visible(req_pfx)

    def _on_browse_custom_dest(self, _btn):
        dlg = Gtk.FileDialog(title="Select Destination Save Folder")
        dlg.select_folder(self._win, None, self._on_custom_dest_chosen)

    def _on_custom_dest_chosen(self, dlg, result):
        try:
            gfile = dlg.select_folder_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        self._custom_dest = gfile.get_path()
        self._update_dest_preview()

    def _on_transfer_clicked(self, _btn):
        if self._busy:
            return
        src_loc = self._current_source_loc()
        tgt_game = self._current_target_game()
        dest_path, req_pfx = self._selected_dest()

        if not src_loc:
            show_error_dialog(self, "No Source Selected", "Choose a source save folder first.")
            return
        if not tgt_game:
            show_error_dialog(self, "No Target Game Selected", "Choose a target Steam game first.")
            return
        if not dest_path:
            show_error_dialog(
                self,
                "No Destination Folder",
                "Select a suggested save folder or click Browse… to pick a destination folder.",
            )
            return

        mode_str = "Clean replace (clears existing destination files)" if self._clean_sw.get_active() else "Merge & overwrite matching files"
        extra_warn = (
            "\n\n⚠ Warning: The Steam game's Proton prefix has not been created yet. "
            "It is usually safer to launch the Steam game once first."
            if req_pfx
            else ""
        )
        confirm = Adw.AlertDialog(
            heading="Confirm Save Transfer",
            body=(
                f"Transfer saves from:\n  {self._source_game.name} (Non-Steam)\n  {pretty_path(src_loc.path)}\n\n"
                f"To:\n  {tgt_game.name} (Steam #{tgt_game.appid})\n  {pretty_path(dest_path)}\n\n"
                f"Mode: {mode_str}"
                f"{extra_warn}"
            ),
        )
        confirm.add_response("cancel", "Cancel")
        confirm.add_response("transfer", "Transfer Now")
        confirm.set_response_appearance("transfer", Adw.ResponseAppearance.SUGGESTED)
        confirm.set_default_response("cancel")
        confirm.connect(
            "response",
            lambda _d, r: self._run_transfer(src_loc.path, dest_path, tgt_game) if r == "transfer" else None,
        )
        confirm.present(self)

    def _run_transfer(self, src_path: str, dest_path: str, tgt_game: Game):
        self._busy = True
        self._transfer_btn.set_sensitive(False)
        self._spinner.set_visible(True)
        self._spinner.start()

        clean = self._clean_sw.get_active()
        safety = self._safety_sw.get_active()

        def worker():
            try:
                res = self._win.transfers.transfer(
                    source_path=src_path,
                    dest_path=dest_path,
                    target_game=tgt_game,
                    clean_replace=clean,
                    create_safety_backup=safety,
                )
                GLib.idle_add(self._on_transfer_done, tgt_game, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_transfer_done, tgt_game, None, exc)

        self._win._pool.submit(worker)

    def _on_transfer_done(self, tgt_game: Game, res: OperationResult | None, err: Exception | None):
        self._busy = False
        self._transfer_btn.set_sensitive(True)
        self._spinner.stop()
        self._spinner.set_visible(False)

        if err:
            show_error_dialog(self, "Save Transfer Failed", str(err))
            return False

        # Invalidate cached save report for target Steam game so its stats refresh
        self._win._reports.pop(tgt_game.uid, None)

        lines = [
            f"Copied {res.files_copied:,} file(s) ({format_bytes(res.bytes_copied)}) to {tgt_game.name}.",
            f"Destination: {pretty_path(res.destination)}",
        ]
        if res.safety_backup:
            lines.append(f"Safety backup of previous Steam saves: {res.safety_backup.id}")
        if res.warnings:
            lines.append("\nWarnings:\n• " + "\n• ".join(res.warnings[:5]))

        done = Adw.AlertDialog(heading="Save Transfer Complete", body="\n".join(lines))
        done.add_response("open", "Open Steam Save Folder")
        done.add_response("ok", "Done")
        done.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
        done.set_default_response("ok")

        def on_done_resp(_d, r):
            if r == "open":
                self._win.open_folder(res.destination)
            self.close()

        done.connect("response", on_done_resp)
        done.present(self)
        self._win.toast(f"Transferred {res.files_copied:,} file(s) to {tgt_game.name}")
        return False


# ------------------------------------------------------- Google Drive Settings


class GoogleDriveDialog(Adw.PreferencesDialog):
    """Configure optional Google Drive OAuth credentials, sign in/out, and auto-upload."""

    def __init__(self, window, on_changed=None):
        super().__init__()
        self._win = window
        self._on_changed = on_changed
        self._busy = False
        self._all_cloud_rows: list[Gtk.Widget] = []

        self.set_title("Google Drive Cloud Sync")
        self.set_content_width(680)
        self.set_content_height(640)

        page = Adw.PreferencesPage()
        self.add(page)

        # Account status group
        acct_group = Adw.PreferencesGroup(
            title="Account Status",
            description=(
                "Optional cloud storage for your save backups. Uses the least-privilege "
                "drive.file permission so the app only sees backups it creates."
            ),
        )
        self._status_row = Adw.ActionRow(title="Status")
        self._auth_spinner = Gtk.Spinner()
        self._auth_spinner.set_valign(Gtk.Align.CENTER)
        self._auth_spinner.set_visible(False)
        self._status_row.add_suffix(self._auth_spinner)

        self._auth_btn = Gtk.Button()
        self._auth_btn.set_valign(Gtk.Align.CENTER)
        self._auth_btn.connect("clicked", self._on_auth_clicked)
        self._status_row.add_suffix(self._auth_btn)
        acct_group.add(self._status_row)

        self._auto_sw = Adw.SwitchRow(
            title="Auto-upload New Backups",
            subtitle="Automatically upload new local save backups to Google Drive when signed in",
        )
        self._auto_sw.set_active(self._win.config.gdrive_auto_upload)
        self._auto_sw.connect("notify::active", self._on_auto_toggled)
        acct_group.add(self._auto_sw)
        page.add(acct_group)

        # All Cloud Backups Manager (shown right under account status so it's immediately visible)
        self._all_cloud_group = Adw.PreferencesGroup(
            title="Backed Up Saves on Google Drive",
            description="View, bulk upload, download to any local folder, push to a remote device, or delete backups on Google Drive.",
        )
        hdr_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._bulk_btn = Gtk.Button(label="Bulk Upload Saves...")
        self._bulk_btn.add_css_class("suggested-action")
        self._bulk_btn.set_valign(Gtk.Align.CENTER)
        self._bulk_btn.connect("clicked", lambda *_: self._open_bulk_upload())
        hdr_box.append(self._bulk_btn)

        ref_cloud_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh all Google Drive backups")
        ref_cloud_btn.add_css_class("flat")
        ref_cloud_btn.set_valign(Gtk.Align.CENTER)
        ref_cloud_btn.connect("clicked", lambda *_: self._refresh_all_cloud())
        hdr_box.append(ref_cloud_btn)
        self._all_cloud_group.set_header_suffix(hdr_box)
        page.add(self._all_cloud_group)

        # OAuth credentials group
        cred_group = Adw.PreferencesGroup(
            title="Google OAuth Desktop Credentials",
            description="Import credentials.json from Google Cloud Console or enter your Client ID below.",
        )
        imp_btn = Gtk.Button(label="Import credentials.json...")
        imp_btn.set_valign(Gtk.Align.CENTER)
        imp_btn.connect("clicked", self._on_import_json)
        cred_group.set_header_suffix(imp_btn)

        self._cid_entry = Adw.EntryRow(title="Client ID")
        self._cid_entry.set_text(self._win.config.gdrive_client_id)
        cred_group.add(self._cid_entry)

        self._csec_entry = Adw.EntryRow(title="Client Secret (optional for PKCE)")
        self._csec_entry.set_text(self._win.config.gdrive_client_secret)
        cred_group.add(self._csec_entry)

        save_row = Adw.ActionRow(
            title="Save OAuth Credentials",
            subtitle="Stored locally in your app config",
        )
        save_btn = Gtk.Button(label="Save")
        save_btn.set_valign(Gtk.Align.CENTER)
        save_btn.connect("clicked", self._on_save_creds)
        save_row.add_suffix(save_btn)
        cred_group.add(save_row)

        guide = Adw.ExpanderRow(
            title="How to get a free Google Drive credentials.json",
            subtitle="Takes about 2 minutes in Google Cloud Console",
        )
        steps = [
            "1. Open console.cloud.google.com and create a project (e.g. SteamSaveFinder).",
            "2. Enable the Google Drive API under APIs & Services > Library.",
            "3. Configure OAuth Consent Screen (External, add your email as a Test User).",
            "4. Under Credentials > Create Credentials > OAuth client ID > Desktop app, download JSON and click Import above.",
        ]
        for st in steps:
            guide.add_row(Adw.ActionRow(title=_escape(st)))
        cred_group.add(guide)
        page.add(cred_group)

        self._refresh_status()
        self._refresh_all_cloud()

    def _refresh_status(self):
        gd = self._win.gdrive
        if gd.is_signed_in:
            email = gd.user_email or "Google account"
            self._status_row.set_title("Connected to Google Drive")
            self._status_row.set_subtitle(_escape(f"Signed in as {email}"))
            self._auth_btn.set_label("Sign Out")
            self._auth_btn.remove_css_class("suggested-action")
            self._auth_btn.add_css_class("destructive-action")
            self._bulk_btn.set_visible(True)
        else:
            self._status_row.set_title("Not Connected")
            self._status_row.set_subtitle(
                "Ready to sign in" if gd.is_configured else "Import credentials.json or enter a Client ID first"
            )
            self._auth_btn.set_label("Sign in with Google")
            self._auth_btn.remove_css_class("destructive-action")
            self._auth_btn.add_css_class("suggested-action")
            self._bulk_btn.set_visible(False)

    def _on_auto_toggled(self, sw: Adw.SwitchRow, _pspec):
        self._win.config.gdrive_auto_upload = sw.get_active()
        self._win.config.save()

    def _on_save_creds(self, _btn=None):
        cid = self._cid_entry.get_text().strip()
        csec = self._csec_entry.get_text().strip()
        self._win.config.gdrive_client_id = cid
        self._win.config.gdrive_client_secret = csec
        self._win.config.save()
        self._win.gdrive.configure(cid, csec)
        self._refresh_status()
        self._refresh_all_cloud()
        self._win.toast("Saved Google Drive credentials")

    def _on_import_json(self, _btn):
        dlg = Gtk.FileDialog(title="Select Google OAuth credentials.json")
        dlg.open(self._win, None, self._on_json_chosen)

    def _on_json_chosen(self, dlg, result):
        try:
            gfile = dlg.open_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        try:
            cid, csec = parse_credentials_json(gfile.get_path())
        except DriveError as exc:
            show_error_dialog(self, "Invalid Credentials File", str(exc))
            return
        self._cid_entry.set_text(cid)
        self._csec_entry.set_text(csec)
        self._on_save_creds()

    def _on_auth_clicked(self, _btn):
        if self._busy:
            return
        if self._win.gdrive.is_signed_in:
            self._win.gdrive.sign_out()
            self._refresh_status()
            self._refresh_all_cloud()
            self._win.toast("Signed out of Google Drive")
            if self._on_changed:
                self._on_changed()
            return

        self._on_save_creds()
        if not self._win.gdrive.is_configured:
            show_error_dialog(
                self,
                "Credentials Needed",
                "Import your Google Cloud Desktop credentials.json or enter a Client ID first.",
            )
            return

        self._busy = True
        self._auth_btn.set_sensitive(False)
        self._auth_spinner.set_visible(True)
        self._auth_spinner.start()
        self._status_row.set_subtitle("Waiting for sign-in in your browser...")

        def worker():
            try:
                email = self._win.gdrive.sign_in()
                GLib.idle_add(self._on_signin_done, email, None)
            except Exception as exc:
                GLib.idle_add(self._on_signin_done, "", exc)

        self._win._pool.submit(worker)

    def _on_signin_done(self, email: str, err: Exception | None):
        self._busy = False
        self._auth_btn.set_sensitive(True)
        self._auth_spinner.stop()
        self._auth_spinner.set_visible(False)
        self._refresh_status()
        if err:
            show_error_dialog(self, "Google Sign-In Failed", str(err))
            return False
        self._win.toast(f"Connected to Google Drive ({email or 'signed in'})")
        self._refresh_all_cloud()
        if self._on_changed:
            self._on_changed()
        return False

    def _clear_all_cloud(self):
        for r in self._all_cloud_rows:
            self._all_cloud_group.remove(r)
        self._all_cloud_rows.clear()

    def _refresh_all_cloud(self):
        self._clear_all_cloud()
        if not self._win.gdrive.is_signed_in:
            r = Adw.ActionRow(
                title="Sign in to view your Google Drive backups",
                subtitle="You can browse and download backups even for games not installed on this PC.",
            )
            self._all_cloud_group.add(r)
            self._all_cloud_rows.append(r)
            return

        loading = Adw.ActionRow(title="Loading all Google Drive backups...")
        self._all_cloud_group.add(loading)
        self._all_cloud_rows.append(loading)

        def worker():
            try:
                recs = self._win.gdrive.list_backups(None)
                GLib.idle_add(self._on_all_cloud_listed, recs, None)
            except Exception as exc:
                GLib.idle_add(self._on_all_cloud_listed, None, exc)

        self._win._pool.submit(worker)

    def _on_all_cloud_listed(self, recs: list[CloudBackupRecord] | None, err: Exception | None):
        self._clear_all_cloud()
        if err:
            r = Adw.ActionRow(title="Could not load backups", subtitle=_escape(str(err)))
            r.set_subtitle_lines(0)
            self._all_cloud_group.add(r)
            self._all_cloud_rows.append(r)
            return False
        if not recs:
            r = Adw.ActionRow(title="No Backups on Google Drive Yet")
            self._all_cloud_group.add(r)
            self._all_cloud_rows.append(r)
            return False

        for crec in recs:
            title = crec.game_name or crec.name
            if crec.appid:
                title += f" (#{crec.appid})"
            sub_parts = [format_timestamp(crec.created_at) if crec.created_at else crec.name]
            if crec.total_files:
                sub_parts.append(f"{crec.total_files:,} files")
            sub_parts.append(f"{format_bytes(crec.size)} zipped")
            if crec.note:
                sub_parts.append(crec.note)

            row = Adw.ActionRow(title=_escape(title), subtitle=_escape(" · ".join(sub_parts)))
            row.set_subtitle_lines(0)

            push_btn = Gtk.Button(
                icon_name="network-transmit-symbolic",
                tooltip_text="Push this cloud backup to a Steam Deck or remote PC",
            )
            push_btn.add_css_class("flat")
            push_btn.set_valign(Gtk.Align.CENTER)
            push_btn.connect(
                "clicked",
                lambda _b, r=crec: PushBackupToDeviceDialog(
                    self._win,
                    backup_label=r.note or r.name,
                    cloud_record=r,
                    hint_name=r.game_name or r.name,
                    hint_appid=r.appid,
                ).present(self),
            )
            row.add_suffix(push_btn)

            dl_btn = Gtk.Button(label="Download to Folder...")
            dl_btn.set_valign(Gtk.Align.CENTER)
            dl_btn.connect("clicked", lambda _b, r=crec: self._pick_dir_and_download(r))
            row.add_suffix(dl_btn)

            del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Delete from Google Drive")
            del_btn.add_css_class("flat")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.connect("clicked", lambda _b, r=crec: self._confirm_delete_cloud(r))
            row.add_suffix(del_btn)

            self._all_cloud_group.add(row)
            self._all_cloud_rows.append(row)
        return False

    def _pick_dir_and_download(self, crec: CloudBackupRecord):
        dlg = Gtk.FileDialog(title=f"Save {crec.name} to Folder")
        dlg.select_folder(self._win, None, lambda d, res, r=crec: self._on_dl_dir_chosen(d, res, r))

    def _on_dl_dir_chosen(self, dlg, result, crec: CloudBackupRecord):
        try:
            gfile = dlg.select_folder_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        dest_dir = gfile.get_path()
        self._win.toast(f"Downloading {crec.name}...")

        def worker():
            try:
                saved = self._win.gdrive.download_to_dir(crec, dest_dir)
                GLib.idle_add(self._on_cloud_saved_to_dir, saved, None)
            except Exception as exc:
                GLib.idle_add(self._on_cloud_saved_to_dir, "", exc)

        self._win._pool.submit(worker)

    def _on_cloud_saved_to_dir(self, saved_path: str, err: Exception | None):
        if err:
            show_error_dialog(self, "Download Failed", str(err))
            return False
        self._win.toast(f"Saved {os.path.basename(saved_path)}")
        done = Adw.AlertDialog(heading="Backup Downloaded", body=f"Saved to:\n{pretty_path(saved_path)}")
        done.add_response("open", "Open Folder")
        done.add_response("ok", "Done")
        done.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
        done.set_default_response("ok")
        done.connect(
            "response",
            lambda _d, r: self._win.open_folder(os.path.dirname(saved_path), saved_path) if r == "open" else None,
        )
        done.present(self)
        return False

    def _confirm_delete_cloud(self, crec: CloudBackupRecord):
        dlg = Adw.AlertDialog(
            heading="Delete Cloud Backup?",
            body=f"Permanently delete {crec.name} from Google Drive?",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", lambda _d, r: self._do_delete_cloud(crec) if r == "delete" else None)
        dlg.present(self)

    def _do_delete_cloud(self, crec: CloudBackupRecord):
        def worker():
            try:
                self._win.gdrive.delete_backup(crec.file_id)
                GLib.idle_add(self._on_cloud_deleted, None)
            except Exception as exc:
                GLib.idle_add(self._on_cloud_deleted, exc)

        self._win._pool.submit(worker)

    def _on_cloud_deleted(self, err: Exception | None):
        if err:
            show_error_dialog(self, "Could Not Delete Backup", str(err))
            return False
        self._win.toast("Deleted backup from Google Drive")
        self._refresh_all_cloud()
        if self._on_changed:
            self._on_changed()
        return False

    def _open_bulk_upload(self):
        dlg = BulkCloudUploadDialog(self._win, on_done=self._refresh_all_cloud)
        dlg.present(self)


class BulkCloudUploadDialog(Adw.PreferencesDialog):
    """Idiot-proof bulk backup & upload dialog for sending local game saves to Google Drive."""

    def __init__(self, window, on_done=None):
        super().__init__()
        self._win = window
        self._on_done = on_done
        self._busy = False
        self._paused = False
        self._cancel_evt = threading.Event()
        self._resume_evt = threading.Event()
        self._resume_evt.set()
        self._items: list[tuple[Game, list[SaveLocation], Gtk.CheckButton, bool]] = []
        self._rows: list[Gtk.Widget] = []

        self.set_title("Bulk Upload Saves to Google Drive")
        self.set_content_width(680)
        self.set_content_height(620)
        self.connect("closed", lambda *_: self._cancel_upload(silent=True))

        page = Adw.PreferencesPage()
        self.add(page)

        ctrl_group = Adw.PreferencesGroup(
            title="Upload Local Game Saves to Google Drive",
            description="Pick all games or only the ones you want. Each selected game is zipped, verified, and uploaded.",
        )
        self._note_entry = Adw.EntryRow(title="Optional Label / Note for All Uploads")
        self._note_entry.set_text("Bulk backup")
        ctrl_group.add(self._note_entry)

        sel_row = Adw.ActionRow(
            title="Quick Selection",
            subtitle="Scanning local games for saves...",
        )
        self._sel_row = sel_row
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        btn_box.set_valign(Gtk.Align.CENTER)
        self._btn_all = Gtk.Button(label="All")
        self._btn_all.connect("clicked", lambda *_: self._select_mode("all"))
        self._btn_new = Gtk.Button(label="Only New")
        self._btn_new.set_tooltip_text("Select only games that do not have a Google Drive backup yet")
        self._btn_new.connect("clicked", lambda *_: self._select_mode("new"))
        self._btn_none = Gtk.Button(label="None")
        self._btn_none.connect("clicked", lambda *_: self._select_mode("none"))
        for b in (self._btn_all, self._btn_new, self._btn_none):
            b.set_sensitive(False)
            btn_box.append(b)
        sel_row.add_suffix(btn_box)
        ctrl_group.add(sel_row)

        act_row = Adw.ActionRow(title="Ready to upload", subtitle="Select games below and click Upload Selected.")
        self._act_row = act_row
        self._spinner = Gtk.Spinner(spinning=True)
        self._spinner.set_valign(Gtk.Align.CENTER)
        act_row.add_suffix(self._spinner)

        self._upload_btn = Gtk.Button(label="Upload Selected")
        self._upload_btn.add_css_class("suggested-action")
        self._upload_btn.set_valign(Gtk.Align.CENTER)
        self._upload_btn.set_sensitive(False)
        self._upload_btn.connect("clicked", lambda *_: self._start_upload())
        act_row.add_suffix(self._upload_btn)

        self._pause_btn = Gtk.Button(label="Pause")
        self._pause_btn.set_valign(Gtk.Align.CENTER)
        self._pause_btn.set_visible(False)
        self._pause_btn.connect("clicked", lambda *_: self._toggle_pause())
        act_row.add_suffix(self._pause_btn)

        self._cancel_btn = Gtk.Button(label="Cancel")
        self._cancel_btn.add_css_class("destructive-action")
        self._cancel_btn.set_valign(Gtk.Align.CENTER)
        self._cancel_btn.set_visible(False)
        self._cancel_btn.connect("clicked", lambda *_: self._cancel_upload())
        act_row.add_suffix(self._cancel_btn)
        ctrl_group.add(act_row)

        self._progress = Gtk.ProgressBar()
        self._progress.set_visible(False)
        self._progress.set_margin_top(6)
        self._progress.set_margin_bottom(6)
        ctrl_group.add(self._progress)
        page.add(ctrl_group)

        self._list_group = Adw.PreferencesGroup(title="Games with Detected Saves")
        page.add(self._list_group)

        self._scan_games()

    def _scan_games(self):
        games = [g for g in self._win._all_games if not g.is_tool]

        def worker():
            cloud_uids: set[str] = set()
            try:
                for crec in self._win.gdrive.list_backups(None):
                    if crec.game_uid:
                        cloud_uids.add(crec.game_uid)
            except Exception:
                pass

            found: list[tuple[Game, list[SaveLocation], bool]] = []
            for g in sorted(games, key=lambda x: x.name.lower()):
                rep = self._win._reports.get(g.uid)
                if rep is None:
                    try:
                        rep = self._win.resolver.resolve(g)
                    except Exception:
                        continue
                locs = [l for l in rep.found if l.folder_exists and not l.is_config_only]
                if not locs:
                    locs = [l for l in rep.found if l.folder_exists]
                if locs:
                    found.append((g, locs, g.uid in cloud_uids))
            GLib.idle_add(self._on_scanned, found)

        self._win._pool.submit(worker)

    def _on_scanned(self, found: list[tuple[Game, list[SaveLocation], bool]]):
        self._spinner.stop()
        self._spinner.set_visible(False)
        for r in self._rows:
            self._list_group.remove(r)
        self._rows.clear()
        self._items.clear()

        if not found:
            self._sel_row.set_subtitle("No local games with detected save folders were found.")
            row = Adw.ActionRow(title="No local saves found to upload")
            self._list_group.add(row)
            self._rows.append(row)
            return False

        on_drive_cnt = sum(1 for _g, _l, on_d in found if on_d)
        self._sel_row.set_subtitle(
            f"Found {len(found)} game(s) with saves ({len(found) - on_drive_cnt} not on Drive yet)"
        )
        for b in (self._btn_all, self._btn_new, self._btn_none):
            b.set_sensitive(True)

        for game, locs, on_drive in found:
            total_files = sum(l.files for l in locs)
            total_size = sum(l.size for l in locs)
            sub_parts = [
                f"#{game.appid}",
                f"{total_files:,} file{'s' if total_files != 1 else ''}",
                format_bytes(total_size),
                "Already on Drive" if on_drive else "Not on Drive yet",
            ]
            row = Adw.ActionRow(title=_escape(game.name), subtitle=_escape(" · ".join(sub_parts)))
            chk = Gtk.CheckButton()
            chk.set_active(True)
            chk.set_valign(Gtk.Align.CENTER)
            chk.connect("toggled", lambda *_: self._update_count())
            row.add_prefix(chk)
            row.set_activatable_widget(chk)
            self._list_group.add(row)
            self._rows.append(row)
            self._items.append((game, locs, chk, on_drive))

        self._update_count()
        return False

    def _select_mode(self, mode: str):
        if self._busy:
            return
        for _g, _l, chk, on_drive in self._items:
            if mode == "all":
                chk.set_active(True)
            elif mode == "new":
                chk.set_active(not on_drive)
            else:
                chk.set_active(False)
        self._update_count()

    def _update_count(self):
        n = sum(1 for _g, _l, chk, _d in self._items if chk.get_active())
        self._upload_btn.set_label(f"Upload Selected ({n})" if n else "Upload Selected")
        self._upload_btn.set_sensitive(n > 0 and not self._busy)

    def _start_upload(self):
        if self._busy:
            return
        selected = [(g, locs) for g, locs, chk, _d in self._items if chk.get_active()]
        if not selected:
            return
        note = self._note_entry.get_text().strip() or "Bulk backup"
        self._busy = True
        self._paused = False
        self._cancel_evt.clear()
        self._resume_evt.set()
        self._upload_btn.set_visible(False)
        self._pause_btn.set_label("Pause")
        self._pause_btn.set_sensitive(True)
        self._pause_btn.set_visible(True)
        self._cancel_btn.set_sensitive(True)
        self._cancel_btn.set_visible(True)
        for b in (self._btn_all, self._btn_new, self._btn_none):
            b.set_sensitive(False)
        self._spinner.set_visible(True)
        self._spinner.start()
        self._progress.set_visible(True)
        self._progress.set_fraction(0.0)

        def worker():
            ok_count = 0
            errors: list[str] = []
            cancelled = False
            total = len(selected)
            for idx, (game, locs) in enumerate(selected, 1):
                while not self._resume_evt.is_set():
                    if self._cancel_evt.is_set():
                        break
                    GLib.idle_add(self._on_step, idx - 1, total, f"Paused ({idx - 1}/{total} uploaded)")
                    self._resume_evt.wait(timeout=0.25)
                if self._cancel_evt.is_set():
                    cancelled = True
                    break
                GLib.idle_add(self._on_step, idx - 1, total, f"Backing up & uploading {game.name} ({idx}/{total})...")
                try:
                    rec = self._win.backups.create_backup(game, locs, note=note)
                    if self._cancel_evt.is_set():
                        cancelled = True
                        break
                    self._win.gdrive.upload_backup(rec)
                    ok_count += 1
                except Exception as exc:
                    errors.append(f"{game.name}: {exc}")
                GLib.idle_add(self._on_step, idx, total, f"Finished {game.name} ({idx}/{total})")
            GLib.idle_add(self._on_upload_all_done, ok_count, total, errors, cancelled)

        self._win._pool.submit(worker)

    def _toggle_pause(self):
        if not self._busy:
            return
        self._paused = not self._paused
        if self._paused:
            self._resume_evt.clear()
            self._pause_btn.set_label("Resume")
            self._spinner.stop()
            self._act_row.set_title("Pausing after current game...")
        else:
            self._resume_evt.set()
            self._pause_btn.set_label("Pause")
            self._spinner.start()
            self._act_row.set_title("Resuming upload...")

    def _cancel_upload(self, silent: bool = False):
        if not self._busy:
            return
        self._cancel_evt.set()
        self._resume_evt.set()
        if not silent:
            self._cancel_btn.set_sensitive(False)
            self._pause_btn.set_sensitive(False)
            self._act_row.set_title("Cancelling after current game...")

    def _on_step(self, done: int, total: int, status: str):
        self._progress.set_fraction(done / max(total, 1))
        self._act_row.set_title(_escape(status))
        return False

    def _on_upload_all_done(self, ok_count: int, total: int, errors: list[str], cancelled: bool):
        self._busy = False
        self._paused = False
        self._spinner.stop()
        self._spinner.set_visible(False)
        self._pause_btn.set_visible(False)
        self._cancel_btn.set_visible(False)
        self._upload_btn.set_visible(True)
        for b in (self._btn_all, self._btn_new, self._btn_none):
            b.set_sensitive(True)
        self._update_count()

        if cancelled:
            self._act_row.set_title(f"Cancelled ({ok_count}/{total} uploaded)")
        else:
            self._act_row.set_title(f"Uploaded {ok_count}/{total} game(s) to Google Drive")

        if self._on_done:
            self._on_done()
        self._win.toast(
            f"Bulk upload cancelled ({ok_count}/{total} uploaded)"
            if cancelled
            else f"Uploaded {ok_count}/{total} game(s) to Google Drive"
        )

        if not self.get_mapped():
            return False

        if cancelled:
            body = f"Bulk upload cancelled. Uploaded {ok_count} of {total} selected game(s) before stopping."
            heading = "Bulk Upload Cancelled"
        else:
            body = f"Successfully backed up and uploaded {ok_count} of {total} selected game(s) to Google Drive."
            heading = "Bulk Upload Complete"
        if errors:
            body += "\n\nSkipped / Failed:\n• " + "\n• ".join(errors[:6])
        dlg = Adw.AlertDialog(heading=heading, body=body)
        dlg.add_response("ok", "Done")
        dlg.set_default_response("ok")
        dlg.connect("response", lambda *_: self.close() if (not errors and not cancelled) else None)
        dlg.present(self)
        return False


# --------------------------------------------------------------- Update Dialog


class UpdateDialog(Adw.PreferencesDialog):
    """Check for updates on GitHub and auto-pull new commits cleanly."""

    def __init__(self, window, initial_info: UpdateInfo | None = None):
        super().__init__()
        self._win = window
        self._info: UpdateInfo | None = initial_info
        self._busy = False
        self._commit_rows: list[Gtk.Widget] = []

        self.set_title("Software Updates")
        self.set_content_width(580)
        self.set_content_height(480)

        page = Adw.PreferencesPage()
        self.add(page)

        self._status_group = Adw.PreferencesGroup(
            title="Update Status",
            description="Checks GitHub for new commits on your current branch or newer releases.",
        )
        self._status_row = Adw.ActionRow(title="Ready to check for updates")
        self._spinner = Gtk.Spinner()
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._spinner.set_visible(False)
        self._status_row.add_suffix(self._spinner)

        self._check_btn = Gtk.Button(label="Check Now")
        self._check_btn.set_valign(Gtk.Align.CENTER)
        self._check_btn.connect("clicked", lambda *_: self._check_now())
        self._status_row.add_suffix(self._check_btn)

        self._apply_btn = Gtk.Button(label="Update & Restart")
        self._apply_btn.add_css_class("suggested-action")
        self._apply_btn.set_valign(Gtk.Align.CENTER)
        self._apply_btn.set_visible(False)
        self._apply_btn.connect("clicked", lambda *_: self._apply_now())
        self._status_row.add_suffix(self._apply_btn)
        self._status_group.add(self._status_row)
        page.add(self._status_group)

        self._changes_group = Adw.PreferencesGroup(title="What's New")
        self._changes_group.set_visible(False)
        page.add(self._changes_group)

        prefs = Adw.PreferencesGroup(title="Automatic Updates")
        chk_sw = Adw.SwitchRow(
            title="Check for updates on startup",
            subtitle="Quietly checks GitHub in the background when you open the app",
        )
        chk_sw.set_active(self._win.config.auto_check_updates)
        chk_sw.connect("notify::active", self._on_toggle_check)
        prefs.add(chk_sw)

        pull_sw = Adw.SwitchRow(
            title="Auto-pull updates when available",
            subtitle="Automatically fast-forward git updates on startup if your working tree is clean",
        )
        pull_sw.set_active(self._win.config.auto_pull_updates)
        pull_sw.connect("notify::active", self._on_toggle_pull)
        prefs.add(pull_sw)
        page.add(prefs)

        # OS-aware Update Channel switcher (main/testing on Linux, windows/windows-testing on Windows)
        cur_branch = current_git_branch()
        self._channels = available_channels()
        if cur_branch:
            ch_group = Adw.PreferencesGroup(
                title="Update Channel",
                description="Switch between Stable and Testing builds for your operating system.",
            )
            labels = [lbl for _b, lbl in self._channels]
            branch_names = [b for b, _lbl in self._channels]
            if cur_branch not in branch_names:
                self._channels.append((cur_branch, f"Current ({cur_branch})"))
                labels.append(f"Current ({cur_branch})")
                branch_names.append(cur_branch)

            self._channel_row = Adw.ComboRow(
                title="Channel",
                subtitle=_escape(f"Currently on branch: {cur_branch}"),
                model=Gtk.StringList.new(labels),
            )
            self._channel_row.set_selected(branch_names.index(cur_branch))
            self._switch_btn = Gtk.Button(label="Switch Channel")
            self._switch_btn.set_valign(Gtk.Align.CENTER)
            self._switch_btn.connect("clicked", lambda *_: self._on_switch_channel())
            self._channel_row.add_suffix(self._switch_btn)
            ch_group.add(self._channel_row)
            page.add(ch_group)

        if initial_info is not None:
            self._render_info(initial_info)
        else:
            self._check_now()

    def _on_toggle_check(self, sw: Adw.SwitchRow, _pspec):
        self._win.config.auto_check_updates = sw.get_active()
        self._win.config.save()

    def _on_toggle_pull(self, sw: Adw.SwitchRow, _pspec):
        self._win.config.auto_pull_updates = sw.get_active()
        self._win.config.save()

    def _on_switch_channel(self):
        if self._busy:
            return
        idx = self._channel_row.get_selected()
        if not (0 <= idx < len(self._channels)):
            return
        target_branch, target_label = self._channels[idx]
        if target_branch == current_git_branch():
            self._win.toast(f"Already on {target_label}")
            return

        self._busy = True
        self._switch_btn.set_sensitive(False)
        self._check_btn.set_sensitive(False)
        self._spinner.set_visible(True)
        self._spinner.start()
        self._status_row.set_title(f"Switching to {target_label}...")
        self._status_row.set_subtitle("")

        def worker():
            try:
                msg = switch_git_branch(target_branch)
                GLib.idle_add(self._on_switch_done, target_branch, msg, None)
            except Exception as exc:
                GLib.idle_add(self._on_switch_done, target_branch, "", exc)

        self._win._pool.submit(worker)

    def _on_switch_done(self, target_branch: str, msg: str, err: Exception | None):
        self._busy = False
        self._switch_btn.set_sensitive(True)
        self._check_btn.set_sensitive(True)
        self._spinner.stop()
        self._spinner.set_visible(False)
        if err:
            show_error_dialog(self, "Channel Switch Failed", str(err))
            self._check_now()
            return False

        self._channel_row.set_subtitle(_escape(f"Currently on branch: {target_branch}"))
        dlg = Adw.AlertDialog(
            heading="Update Channel Switched",
            body=f"{msg}\n\nRestart Steam Save Finder now to use the {target_branch} channel?",
        )
        dlg.add_response("later", "Later")
        dlg.add_response("restart", "Restart Now")
        dlg.set_response_appearance("restart", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("restart")
        dlg.connect("response", lambda _d, r: self._restart_now() if r == "restart" else None)
        dlg.present(self)
        return False

    def _check_now(self):
        if self._busy:
            return
        self._busy = True
        self._check_btn.set_sensitive(False)
        self._apply_btn.set_visible(False)
        self._spinner.set_visible(True)
        self._spinner.start()
        self._status_row.set_title("Checking for updates...")
        self._status_row.set_subtitle("")

        def worker():
            try:
                info = check_for_updates()
                GLib.idle_add(self._on_check_done, info, None)
            except Exception as exc:
                GLib.idle_add(self._on_check_done, None, exc)

        self._win._pool.submit(worker)

    def _on_check_done(self, info: UpdateInfo | None, err: Exception | None):
        self._busy = False
        self._check_btn.set_sensitive(True)
        self._spinner.stop()
        self._spinner.set_visible(False)
        if err:
            self._status_row.set_title("Update check failed")
            self._status_row.set_subtitle(_escape(str(err)))
            return False
        self._render_info(info)
        return False

    def _render_info(self, info: UpdateInfo):
        self._info = info
        for r in self._commit_rows:
            self._changes_group.remove(r)
        self._commit_rows.clear()

        if info.available:
            self._status_row.set_title("A new update is ready!")
            self._status_row.set_subtitle(_escape(info.summary or f"New version available ({info.latest_version})"))
            self._status_row.set_subtitle_lines(0)
            self._apply_btn.set_label("Install Update & Restart" if info.mode == "git" else "Open Release Page")
            self._apply_btn.set_visible(True)
        else:
            self._status_row.set_title("You are up to date")
            self._status_row.set_subtitle(_escape(f"{info.current_version} · {info.summary}"))
            self._status_row.set_subtitle_lines(0)
            self._apply_btn.set_visible(False)

        items = info.highlights or info.commits
        if items:
            self._changes_group.set_visible(True)
            for line in items:
                r = Adw.ActionRow(title=_escape(f"• {line}"))
                r.set_title_lines(0)
                self._changes_group.add(r)
                self._commit_rows.append(r)
        else:
            self._changes_group.set_visible(False)

    def _apply_now(self):
        if self._busy or not self._info:
            return
        if self._info.mode != "git":
            if self._info.release_url:
                open_uri(self._info.release_url)
            return

        self._busy = True
        self._apply_btn.set_sensitive(False)
        self._check_btn.set_sensitive(False)
        self._spinner.set_visible(True)
        self._spinner.start()
        self._status_row.set_title("Pulling latest update...")

        info = self._info

        def worker():
            try:
                msg = apply_git_update(info)
                GLib.idle_add(self._on_apply_done, msg, None)
            except Exception as exc:
                GLib.idle_add(self._on_apply_done, "", exc)

        self._win._pool.submit(worker)

    def _on_apply_done(self, msg: str, err: Exception | None):
        self._busy = False
        self._apply_btn.set_sensitive(True)
        self._check_btn.set_sensitive(True)
        self._spinner.stop()
        self._spinner.set_visible(False)
        if err:
            show_error_dialog(self, "Update Failed", str(err))
            return False

        dlg = Adw.AlertDialog(
            heading="Update Installed",
            body=f"{msg}\n\nRestart Steam Save Finder now to use the updated version?",
        )
        dlg.add_response("later", "Later")
        dlg.add_response("restart", "Restart Now")
        dlg.set_response_appearance("restart", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("restart")

        def on_resp(_d, resp):
            if resp == "restart":
                restart_app()
                app = self._win.get_application()
                self.close()
                if app:
                    GLib.idle_add(app.quit)
                else:
                    GLib.idle_add(self._win.close)
            else:
                self.close()

        dlg.connect("response", on_resp)
        dlg.present(self)
        return False


# ------------------------------------------------------------- Remote Devices


class RemoteDevicesDialog(Adw.PreferencesDialog):
    """Discover LAN agents (Steam Deck / PCs), pair with optional PIN, or host the agent locally."""

    def __init__(self, window, on_changed=None):
        super().__init__()
        self._win = window
        self._on_changed = on_changed
        self._discovered: list[RemoteDevice] = []
        self._dev_rows: list[Gtk.Widget] = []

        self.set_title("Remote Devices & Steam Deck Sync")
        self.set_content_width(700)
        self.set_content_height(620)

        page = Adw.PreferencesPage()
        self.add(page)

        # ---- Group 1: Discovered & Saved Devices ----
        self._dev_group = Adw.PreferencesGroup(
            title=_escape("Discovered & Saved Devices"),
            description="Agents running on your Steam Deck or other PCs on this LAN appear automatically.",
        )
        hdr_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._scan_spin = Gtk.Spinner()
        self._scan_spin.set_valign(Gtk.Align.CENTER)
        self._scan_spin.set_visible(False)
        hdr_box.append(self._scan_spin)

        self._scan_btn = Gtk.Button(label="Scan LAN")
        self._scan_btn.set_valign(Gtk.Align.CENTER)
        self._scan_btn.connect("clicked", lambda *_: self._scan_lan())
        hdr_box.append(self._scan_btn)
        self._dev_group.set_header_suffix(hdr_box)
        page.add(self._dev_group)

        # ---- Group 2: Manual Add (Tailscale / VPN / IP) ----
        man_group = Adw.PreferencesGroup(
            title="Add Device Manually",
            description="Connect by hostname or IP (handy for Tailscale, WireGuard, or cross-subnet setups).",
        )
        self._host_entry = Adw.EntryRow(title="Hostname or IP (e.g. steamdeck or 192.168.1.50)")
        self._port_entry = Adw.EntryRow(title="Port")
        self._port_entry.set_text(str(DEFAULT_AGENT_PORT))
        man_group.add(self._host_entry)
        man_group.add(self._port_entry)

        add_row = Adw.ActionRow(title="Connect to Host")
        add_btn = Gtk.Button(label="Add & Connect")
        add_btn.add_css_class("suggested-action")
        add_btn.set_valign(Gtk.Align.CENTER)
        add_btn.connect("clicked", lambda *_: self._on_manual_add())
        add_row.add_suffix(add_btn)
        man_group.add(add_row)
        page.add(man_group)

        # ---- Group 3: Host Agent on This Device ----
        host_group = Adw.PreferencesGroup(
            title="Host Agent on This Device",
            description="Let your Steam Deck or another PC discover and sync saves with this computer.",
        )
        self._agent_sw = Adw.SwitchRow(
            title="Run Background Agent",
            subtitle="",
        )
        self._agent_sw.set_active(bool(self._win.local_agent and self._win.local_agent.is_running))
        self._agent_sw.connect("notify::active", self._on_agent_toggled)
        host_group.add(self._agent_sw)

        self._pin_sw = Adw.SwitchRow(
            title="Require Pairing PIN (Optional)",
            subtitle="Off = open LAN access for quick home sync; On = require a 6-digit PIN once per device",
        )
        self._pin_sw.set_active(self._win.config.agent_require_pin)
        self._pin_sw.connect("notify::active", self._on_pin_toggled)
        host_group.add(self._pin_sw)
        page.add(host_group)

        self._refresh_agent_subtitle()
        self._render_devices()
        self._scan_lan()

    def _refresh_agent_subtitle(self):
        ag = self._win.local_agent
        if ag and ag.is_running:
            ip = _local_ip_hint()
            pin_txt = f"PIN: {ag.pin}" if ag.require_pin else "Open LAN (no PIN)"
            self._agent_sw.set_subtitle(_escape(f"Listening on {ip}:{ag.bound_port} · {pin_txt}"))
        else:
            self._agent_sw.set_subtitle("Stopped (enable to advertise this machine on your LAN)")

    def _on_agent_toggled(self, sw: Adw.SwitchRow, _pspec):
        if sw.get_active():
            try:
                self._win.start_local_agent()
            except Exception as exc:
                sw.set_active(False)
                show_error_dialog(self, "Could Not Start Agent", str(exc))
                return
        else:
            self._win.stop_local_agent()
        self._refresh_agent_subtitle()

    def _on_pin_toggled(self, sw: Adw.SwitchRow, _pspec):
        self._win.config.agent_require_pin = sw.get_active()
        self._win.config.save()
        if self._win.local_agent and self._win.local_agent.is_running:
            self._win.stop_local_agent()
            self._win.start_local_agent()
            self._refresh_agent_subtitle()

    def _scan_lan(self):
        self._scan_btn.set_sensitive(False)
        self._scan_spin.set_visible(True)
        self._scan_spin.start()
        ignore_id = self._win.local_agent.device_id if self._win.local_agent else ""

        def worker():
            devs = discover_lan_agents(timeout=1.5, ignore_device_id=ignore_id)
            GLib.idle_add(self._on_scan_done, devs)

        self._win._pool.submit(worker)

    def _on_scan_done(self, devs: list[RemoteDevice]):
        self._discovered = devs
        self._scan_btn.set_sensitive(True)
        self._scan_spin.stop()
        self._scan_spin.set_visible(False)
        self._render_devices()
        return False

    def _render_devices(self):
        for r in self._dev_rows:
            self._dev_group.remove(r)
        self._dev_rows.clear()

        saved_list = self._win.get_saved_devices()
        saved_by_key = {(d.device_id or f"{d.host}:{d.port}"): d for d in saved_list}

        combined: list[tuple[RemoteDevice, bool, bool]] = []  # (device, is_saved, is_online)
        seen = set()
        for d in self._discovered:
            key = d.device_id or f"{d.host}:{d.port}"
            seen.add(key)
            if key in saved_by_key:
                sd = saved_by_key[key]
                sd.host, sd.port, sd.name, sd.pin_required = d.host, d.port, d.name, d.pin_required
                combined.append((sd, True, True))
            else:
                combined.append((d, False, True))
        for key, sd in saved_by_key.items():
            if key not in seen:
                combined.append((sd, True, False))

        if not combined:
            row = Adw.ActionRow(
                title="No Remote Agents Found Yet",
                subtitle="Run ./install-deck-agent.sh on your Steam Deck or start the agent on another PC, then click Scan LAN.",
            )
            self._dev_group.add(row)
            self._dev_rows.append(row)
            return

        for dev, is_saved, is_online in combined:
            parts = [f"{dev.host}:{dev.port}"]
            if dev.platform:
                parts.append(dev.platform)
            if is_saved:
                parts.append("Online" if is_online else "Saved")
            else:
                parts.append("Found on LAN")
            parts.append("PIN required" if dev.pin_required else "No PIN")

            row = Adw.ActionRow(
                title=_escape(dev.name),
                subtitle=_escape(" · ".join(parts)),
            )
            row.set_subtitle_lines(0)
            row.add_prefix(Gtk.Image.new_from_icon_name("network-workgroup-symbolic"))

            if not is_saved or (dev.pin_required and not dev.token):
                btn = Gtk.Button(label="Pair" if dev.pin_required else "Connect")
                btn.add_css_class("suggested-action")
                btn.set_valign(Gtk.Align.CENTER)
                btn.connect("clicked", lambda _b, d=dev: self._connect_device(d))
                row.add_suffix(btn)
            else:
                push_zip_btn = Gtk.Button(
                    icon_name="network-transmit-symbolic",
                    tooltip_text=f"Push a local backup .zip file from this PC to {dev.name}",
                )
                push_zip_btn.add_css_class("flat")
                push_zip_btn.set_valign(Gtk.Align.CENTER)
                push_zip_btn.connect("clicked", lambda _b, d=dev: self._pick_zip_for_device(d))
                row.add_suffix(push_zip_btn)

                upd_btn = Gtk.Button(
                    icon_name="software-update-available-symbolic",
                    tooltip_text=f"Check for and install updates on {dev.name}",
                )
                upd_btn.add_css_class("flat")
                upd_btn.set_valign(Gtk.Align.CENTER)
                upd_btn.connect("clicked", lambda _b, d=dev: self._check_remote_update(d))
                row.add_suffix(upd_btn)

                gd_btn = Gtk.Button(label="Google Drive", tooltip_text=f"Configure Google Drive on {dev.name}")
                gd_btn.set_valign(Gtk.Align.CENTER)
                gd_btn.connect("clicked", lambda _b, d=dev: self._open_remote_gdrive(d))
                row.add_suffix(gd_btn)

                badge = Gtk.Label(label="Ready")
                badge.add_css_class("badge")
                badge.add_css_class("success")
                badge.set_valign(Gtk.Align.CENTER)
                row.add_suffix(badge)

            if is_saved:
                rm = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Forget device")
                rm.add_css_class("flat")
                rm.set_valign(Gtk.Align.CENTER)
                rm.connect("clicked", lambda _b, d=dev: self._remove_device(d))
                row.add_suffix(rm)

            self._dev_group.add(row)
            self._dev_rows.append(row)

    def _on_manual_add(self):
        host = self._host_entry.get_text().strip()
        if not host:
            show_error_dialog(self, "Hostname Required", "Enter an IP address or hostname (for example steamdeck).")
            return
        try:
            port = int(self._port_entry.get_text().strip() or DEFAULT_AGENT_PORT)
        except ValueError:
            show_error_dialog(self, "Invalid Port", "Port must be a number (default 8765).")
            return
        dev = RemoteDevice(device_id="", name=host, host=host, port=port, manual=True)
        self._connect_device(dev, probe_first=True)

    def _connect_device(self, dev: RemoteDevice, probe_first: bool = False):
        def probe_worker():
            try:
                client = RemoteAgentClient(dev)
                if probe_first:
                    client.get_info()
                GLib.idle_add(self._after_probe, dev, None)
            except Exception as exc:
                GLib.idle_add(self._after_probe, dev, exc)

        self._win._pool.submit(probe_worker)

    def _after_probe(self, dev: RemoteDevice, err: Exception | None):
        if err:
            show_error_dialog(self, "Could Not Connect", str(err))
            return False
        if dev.pin_required:
            dlg = Adw.AlertDialog(
                heading=f"Enter Pairing PIN for {dev.name}",
                body="Enter the 6-digit PIN shown by the agent on that device.",
            )
            entry = Gtk.Entry(placeholder_text="123456")
            dlg.set_extra_child(entry)
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("pair", "Pair")
            dlg.set_response_appearance("pair", Adw.ResponseAppearance.SUGGESTED)
            dlg.set_default_response("pair")
            dlg.connect(
                "response",
                lambda _d, r: self._do_pair(dev, entry.get_text().strip()) if r == "pair" else None,
            )
            dlg.present(self)
        else:
            self._do_pair(dev, "")
        return False

    def _do_pair(self, dev: RemoteDevice, pin: str):
        def worker():
            try:
                client = RemoteAgentClient(dev)
                client.pair(pin)
                GLib.idle_add(self._on_paired, dev, None)
            except Exception as exc:
                GLib.idle_add(self._on_paired, dev, exc)

        self._win._pool.submit(worker)

    def _on_paired(self, dev: RemoteDevice, err: Exception | None):
        if err:
            show_error_dialog(self, "Pairing Failed", str(err))
            return False
        self._win.save_remote_device(dev)
        self._host_entry.set_text("")
        self._render_devices()
        self._win.toast(f"Connected to {dev.name}")
        if self._on_changed:
            self._on_changed()
        return False

    def _remove_device(self, dev: RemoteDevice):
        self._win.remove_remote_device(dev)
        self._render_devices()
        self._win.toast(f"Removed {dev.name}")
        if self._on_changed:
            self._on_changed()

    def _open_remote_gdrive(self, dev: RemoteDevice):
        dlg = RemoteGDriveDialog(self._win, dev)
        dlg.present(self)

    def _pick_zip_for_device(self, dev: RemoteDevice):
        dlg = Gtk.FileDialog(title=f"Choose a Backup .zip to Push to {dev.name}")
        dlg.open(self._win, None, lambda d, res, target=dev: self._on_zip_picked_for_device(d, res, target))

    def _on_zip_picked_for_device(self, dlg, result, dev: RemoteDevice):
        try:
            gfile = dlg.open_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        path = gfile.get_path()
        PushBackupToDeviceDialog(
            self._win,
            backup_label=os.path.basename(path),
            archive_path=path,
            initial_device=dev,
        ).present(self)

    def _check_remote_update(self, dev: RemoteDevice):
        self._win.toast(f"Checking for updates on {dev.name}...")

        def worker():
            try:
                info = RemoteAgentClient(dev).check_remote_update()
                GLib.idle_add(self._on_remote_update_checked, dev, info, None)
            except Exception as exc:
                GLib.idle_add(self._on_remote_update_checked, dev, None, exc)

        self._win._pool.submit(worker)

    def _on_remote_update_checked(self, dev: RemoteDevice, info: dict | None, err: Exception | None):
        if err:
            show_error_dialog(self, f"Could Not Check Updates on {dev.name}", str(err))
            return False

        if not info.get("available"):
            ver = info.get("current_version") or "latest"
            branch = info.get("branch") or ""
            sub = f"{dev.name} is already up to date ({ver}" + (f" on {branch}" if branch else "") + ")."
            done = Adw.AlertDialog(heading="Remote Agent Up to Date", body=sub)
            done.add_response("ok", "OK")
            done.set_default_response("ok")
            done.present(self)
            return False

        highlights = info.get("highlights") or []
        lines = [
            f"A new version is available for {dev.name} ({info.get('current_version')} -> {info.get('latest_version')}).",
        ]
        if highlights:
            lines.append("\nWhat's new:\n• " + "\n• ".join(highlights[:6]))
        if info.get("headless"):
            lines.append("\nThe agent will pull the update and restart itself automatically.")

        dlg = Adw.AlertDialog(heading=f"Update {dev.name}?", body="\n".join(lines))
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("update", "Update & Restart Agent" if info.get("headless") else "Pull Update")
        dlg.set_response_appearance("update", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("update")
        dlg.connect("response", lambda _d, r: self._apply_remote_update(dev) if r == "update" else None)
        dlg.present(self)
        return False

    def _apply_remote_update(self, dev: RemoteDevice):
        self._win.toast(f"Updating {dev.name}...")

        def worker():
            try:
                res = RemoteAgentClient(dev).apply_remote_update()
                GLib.idle_add(self._on_remote_update_applied, dev, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_remote_update_applied, dev, None, exc)

        self._win._pool.submit(worker)

    def _on_remote_update_applied(self, dev: RemoteDevice, res: dict | None, err: Exception | None):
        if err:
            show_error_dialog(self, f"Remote Update Failed on {dev.name}", str(err))
            return False
        msg = res.get("message") or f"Updated {dev.name}."
        if res.get("restarting"):
            msg += f"\n\n{dev.name}'s agent is restarting automatically (usually takes ~3-5 seconds)."
        self._win.toast(f"Updated {dev.name}")
        done = Adw.AlertDialog(heading=f"Updated {dev.name}", body=msg)
        done.add_response("ok", "Done")
        done.set_default_response("ok")
        done.present(self)
        return False


# ------------------------------------------------------- Direct Device Sync


class DeviceSyncDialog(Adw.PreferencesDialog):
    """Push or pull saves directly between this machine and a paired Steam Deck / remote PC."""

    def __init__(
        self,
        window,
        local_game: Game,
        local_report: SaveReport,
        initial_device: RemoteDevice | None = None,
        initial_direction: int = 0,
    ):
        super().__init__()
        self._win = window
        self._game = local_game
        self._report = local_report
        self._initial_device = initial_device
        self._busy = False
        self._devices: list[RemoteDevice] = []
        self._remote_games: list[tuple[dict, str]] = []
        self._remote_locs: list[dict] = []

        self.set_title(f"Sync with Device - {local_game.name}")
        self.set_content_width(760)
        self.set_content_height(680)

        page = Adw.PreferencesPage()
        self.add(page)

        # ---- Step 1: Device ----
        dev_group = Adw.PreferencesGroup(title="1. Remote Device")
        manage_btn = Gtk.Button(label="Manage Devices...")
        manage_btn.set_valign(Gtk.Align.CENTER)
        manage_btn.connect("clicked", lambda *_: self._open_devices())
        dev_group.set_header_suffix(manage_btn)

        self._dev_combo = Adw.ComboRow(title="Device")
        self._dev_combo.connect("notify::selected", lambda *_: self._load_remote_games())
        dev_group.add(self._dev_combo)
        page.add(dev_group)

        # ---- Step 2: Direction & Remote Game ----
        g_group = Adw.PreferencesGroup(title=_escape("2. Game & Direction"))
        self._dir_combo = Adw.ComboRow(title="Sync Direction")
        self._dir_combo.set_model(Gtk.StringList.new([
            "Push: This Device -> Remote Device",
            "Pull: Remote Device -> This Device",
        ]))
        if initial_direction in (0, 1):
            self._dir_combo.set_selected(initial_direction)
        self._dir_combo.connect("notify::selected", lambda *_: self._update_action_label())
        g_group.add(self._dir_combo)

        self._rgame_combo = Adw.ComboRow(title="Remote Game")
        self._rgame_combo.connect("notify::selected", lambda *_: self._load_remote_saves())
        g_group.add(self._rgame_combo)
        page.add(g_group)

        # ---- Step 3: Folders ----
        f_group = Adw.PreferencesGroup(title="3. Save Folders")
        self._local_locs = [l for l in local_report.found if l.folder_exists] + [
            l for l in local_report.missing if not l.is_config_only
        ]
        self._local_combo = Adw.ComboRow(title="Local Save Folder")
        local_labels = [
            f"{os.path.basename(l.path.rstrip('/')) or l.path} ({l.files} files)"
            if l.folder_exists
            else f"{os.path.basename(l.path.rstrip('/')) or l.path} (will create)"
            for l in self._local_locs
        ] or ["No local save folder detected"]
        self._local_combo.set_model(Gtk.StringList.new(local_labels))
        self._local_combo.connect("notify::selected", lambda *_: self._update_path_previews())
        f_group.add(self._local_combo)

        self._local_path_row = Adw.ActionRow(title="Full Local Path", subtitle="")
        self._local_path_row.set_subtitle_lines(0)
        f_group.add(self._local_path_row)

        self._remote_combo = Adw.ComboRow(title="Remote Save Folder")
        self._remote_combo.set_model(Gtk.StringList.new(["Loading..."]))
        self._remote_combo.connect("notify::selected", lambda *_: self._update_path_previews())
        f_group.add(self._remote_combo)

        self._remote_path_row = Adw.ActionRow(title="Full Remote Path", subtitle="")
        self._remote_path_row.set_subtitle_lines(0)
        f_group.add(self._remote_path_row)
        page.add(f_group)

        # ---- Step 4: Safety & Run ----
        opt_group = Adw.PreferencesGroup(title=_escape("4. Safety & Sync"))
        self._safety_sw = Adw.SwitchRow(
            title="Auto-backup target saves before syncing",
            subtitle="Takes a safety snapshot on the receiving device before overwriting files",
        )
        self._safety_sw.set_active(True)
        opt_group.add(self._safety_sw)

        self._clean_sw = Adw.SwitchRow(
            title="Clean replace destination folder",
            subtitle=_escape("Off = merge & overwrite matching files; On = clear existing target files first"),
        )
        self._clean_sw.set_active(False)
        opt_group.add(self._clean_sw)

        run_row = Adw.ActionRow(title="Transfer Saves Over LAN")
        self._spinner = Gtk.Spinner()
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._spinner.set_visible(False)
        run_row.add_suffix(self._spinner)

        self._rbk_btn = Gtk.Button(label="Backup Remote")
        self._rbk_btn.set_valign(Gtk.Align.CENTER)
        self._rbk_btn.connect("clicked", lambda *_: self._backup_remote())
        run_row.add_suffix(self._rbk_btn)

        self._sync_btn = Gtk.Button(label="Push Saves")
        self._sync_btn.add_css_class("suggested-action")
        self._sync_btn.set_valign(Gtk.Align.CENTER)
        self._sync_btn.connect("clicked", lambda *_: self._run_sync())
        run_row.add_suffix(self._sync_btn)
        opt_group.add(run_row)
        page.add(opt_group)

        self._reload_devices()
        self._update_action_label()
        self._update_path_previews()

    def _open_devices(self):
        dlg = RemoteDevicesDialog(self._win, on_changed=self._reload_devices)
        dlg.present(self)

    def _reload_devices(self):
        self._devices = self._win.get_saved_devices()
        labels = [f"{d.name} ({d.host}:{d.port})" for d in self._devices] or ["No devices paired - click Manage Devices"]
        self._dev_combo.set_model(Gtk.StringList.new(labels))
        sel_idx = 0
        if self._initial_device:
            want_key = self._initial_device.device_id or f"{self._initial_device.host}:{self._initial_device.port}"
            for i, d in enumerate(self._devices):
                if (d.device_id or f"{d.host}:{d.port}") == want_key:
                    sel_idx = i
                    break
        self._dev_combo.set_selected(sel_idx)
        self._load_remote_games()

    def _current_device(self) -> RemoteDevice | None:
        i = self._dev_combo.get_selected()
        return self._devices[i] if 0 <= i < len(self._devices) else None

    def _load_remote_games(self):
        dev = self._current_device()
        self._remote_games = []
        self._remote_locs = []
        if not dev:
            self._rgame_combo.set_model(Gtk.StringList.new(["Connect a device first"]))
            self._remote_combo.set_model(Gtk.StringList.new(["No device selected"]))
            return

        self._rgame_combo.set_model(Gtk.StringList.new([f"Loading games from {dev.name}..."]))

        def worker():
            try:
                games = RemoteAgentClient(dev).list_games()
                GLib.idle_add(self._on_remote_games, dev, games, None)
            except Exception as exc:
                GLib.idle_add(self._on_remote_games, dev, None, exc)

        self._win._pool.submit(worker)

    def _on_remote_games(self, dev: RemoteDevice, games: list[dict] | None, err: Exception | None):
        if err:
            self._rgame_combo.set_model(Gtk.StringList.new([f"Error: {err}"]))
            return False
        matched = match_remote_games(self._game, games or [], self._report.detected_steam_id)
        matched_uids = {rg["uid"] for rg, _r in matched}
        choices: list[tuple[dict, str]] = [
            (rg, f"★ {rg['name']} (#{rg['appid']}) - {reason}") for rg, reason in matched
        ]
        for rg in sorted([g for g in (games or []) if g["uid"] not in matched_uids], key=lambda x: x["name"].lower()):
            choices.append((rg, f"{rg['name']} (#{rg['appid']})"))
        self._remote_games = choices
        self._rgame_combo.set_model(Gtk.StringList.new([lbl for _g, lbl in choices] or ["No games found on device"]))
        self._rgame_combo.set_selected(0)
        self._load_remote_saves()
        return False

    def _current_remote_game(self) -> dict | None:
        i = self._rgame_combo.get_selected()
        return self._remote_games[i][0] if 0 <= i < len(self._remote_games) else None

    def _load_remote_saves(self):
        dev = self._current_device()
        rg = self._current_remote_game()
        self._remote_locs = []
        if not dev or not rg:
            return
        self._remote_combo.set_model(Gtk.StringList.new(["Scanning remote saves..."]))

        def worker():
            try:
                data = RemoteAgentClient(dev).get_saves(rg["kind"], int(rg["appid"]))
                GLib.idle_add(self._on_remote_saves, data, None)
            except Exception as exc:
                GLib.idle_add(self._on_remote_saves, None, exc)

        self._win._pool.submit(worker)

    def _on_remote_saves(self, data: dict | None, err: Exception | None):
        if err:
            self._remote_combo.set_model(Gtk.StringList.new([f"Error: {err}"]))
            return False
        locs = [l for l in (data.get("locations") or []) if not l.get("is_config_only")]
        if not locs:
            locs = data.get("locations") or []
        self._remote_locs = locs
        labels = [
            f"{os.path.basename(l['path'].rstrip('/')) or l['path']} ({l.get('files', 0)} files)"
            if l.get("matched")
            else f"{os.path.basename(l['path'].rstrip('/')) or l['path']} (will create)"
            for l in locs
        ] or ["No save folders detected on remote device"]
        self._remote_combo.set_model(Gtk.StringList.new(labels))
        self._remote_combo.set_selected(0)
        self._update_path_previews()
        return False

    def _update_path_previews(self):
        li = self._local_combo.get_selected()
        if 0 <= li < len(self._local_locs):
            loc = self._local_locs[li]
            meta = f"{loc.files:,} files · {format_bytes(loc.size)}" if loc.folder_exists else "will be created on pull"
            self._local_path_row.set_subtitle(_escape(f"{pretty_path(loc.path)}\n{meta}"))
        else:
            self._local_path_row.set_subtitle("No local save folder detected")

        ri = self._remote_combo.get_selected()
        if 0 <= ri < len(self._remote_locs):
            rl = self._remote_locs[ri]
            meta = (
                f"{rl.get('files', 0):,} files · {format_bytes(rl.get('size', 0))}"
                if rl.get("matched")
                else "will be created on push"
            )
            self._remote_path_row.set_subtitle(_escape(f"{rl['path']}\n{meta}"))
        else:
            self._remote_path_row.set_subtitle("No remote save folder selected")

    def _update_action_label(self):
        is_push = self._dir_combo.get_selected() == 0
        self._sync_btn.set_label("Push Saves" if is_push else "Pull Saves")

    def _backup_remote(self):
        dev = self._current_device()
        rg = self._current_remote_game()
        if not dev or not rg or self._busy:
            return
        self._set_busy(True)

        def worker():
            try:
                res = RemoteAgentClient(dev).create_backup(rg["kind"], int(rg["appid"]), note="Triggered remotely")
                GLib.idle_add(self._on_remote_backup_done, dev, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_remote_backup_done, dev, None, exc)

        self._win._pool.submit(worker)

    def _on_remote_backup_done(self, dev: RemoteDevice, res: dict | None, err: Exception | None):
        self._set_busy(False)
        if err:
            show_error_dialog(self, "Remote Backup Failed", str(err))
            return False
        self._win.toast(f"Backed up {res.get('total_files', 0)} file(s) on {dev.name}")
        return False

    def _set_busy(self, busy: bool):
        self._busy = busy
        self._sync_btn.set_sensitive(not busy)
        self._rbk_btn.set_sensitive(not busy)
        self._spinner.set_visible(busy)
        if busy:
            self._spinner.start()
        else:
            self._spinner.stop()

    def _run_sync(self):
        if self._busy:
            return
        dev = self._current_device()
        rg = self._current_remote_game()
        li = self._local_combo.get_selected()
        ri = self._remote_combo.get_selected()
        if not dev or not rg or li >= len(self._local_locs) or ri >= len(self._remote_locs):
            show_error_dialog(self, "Missing Selection", "Select a device, remote game, and both save folders.")
            return

        local_loc = self._local_locs[li]
        remote_loc = self._remote_locs[ri]
        is_push = self._dir_combo.get_selected() == 0
        clean = self._clean_sw.get_active()
        safety = self._safety_sw.get_active()

        if is_push and not local_loc.folder_exists:
            show_error_dialog(self, "No Local Saves", "The selected local save folder does not exist yet.")
            return
        if not is_push and _is_game_running(self._game):
            show_error_dialog(
                self,
                "Game Is Currently Running",
                f"Close {self._game.name} before pulling saves from {dev.name} so the game does not overwrite them.",
            )
            return
        if not is_push and not remote_loc.get("matched"):
            show_error_dialog(self, "No Remote Saves", "The selected remote save folder has no files yet.")
            return

        self._set_busy(True)

        def worker():
            try:
                client = RemoteAgentClient(dev)
                if is_push:
                    res = client.push_folder(
                        local_loc.path,
                        rg["kind"],
                        int(rg["appid"]),
                        remote_path=remote_loc["path"],
                        clean_replace=clean,
                        safety_backup=safety,
                    )
                    msg = f"Pushed {res.get('files_copied', 0)} file(s) ({format_bytes(res.get('bytes_copied', 0))}) to {dev.name}."
                else:
                    res = client.pull_to_folder(
                        rg["kind"],
                        int(rg["appid"]),
                        self._game,
                        local_loc.path,
                        self._win.backups,
                        remote_path=remote_loc["path"],
                        clean_replace=clean,
                        safety_backup=safety,
                    )
                    msg = f"Pulled {res.files_copied} file(s) ({format_bytes(res.bytes_copied)}) from {dev.name}."
                GLib.idle_add(self._on_sync_done, msg, None)
            except Exception as exc:
                GLib.idle_add(self._on_sync_done, "", exc)

        self._win._pool.submit(worker)

    def _on_sync_done(self, msg: str, err: Exception | None):
        self._set_busy(False)
        if err:
            show_error_dialog(self, "Device Sync Failed", str(err))
            return False
        self._win._reports.pop(self._game.uid, None)
        if self._win._selected and self._win._selected.uid == self._game.uid:
            self._win._select_game(self._game, force=True)
        self._win.toast(msg)
        done = Adw.AlertDialog(heading="Sync Complete", body=msg)
        done.add_response("ok", "Done")
        done.set_default_response("ok")
        done.present(self)
        return False


# ------------------------------------------------------- Remote Backups Dialog


class RemoteBackupsDialog(Adw.PreferencesDialog):
    """Create, list, and restore backups directly on a remote Steam Deck or PC."""

    def __init__(self, window, remote_game: Game):
        super().__init__()
        self._win = window
        self._game = remote_game
        self._device: RemoteDevice = remote_game.remote_device
        self._busy = False
        self._rows: list[Gtk.Widget] = []

        self.set_title(f"Remote Backups ({self._device.name}) - {remote_game.name}")
        self.set_content_width(680)
        self.set_content_height(560)

        page = Adw.PreferencesPage()
        self.add(page)

        create_group = Adw.PreferencesGroup(
            title=_escape(f"Create Backup on {self._device.name}"),
            description=_escape(f"Snapshots {remote_game.name}'s save files directly on {self._device.name}."),
        )
        self._note_entry = Adw.EntryRow(title="Optional Label / Note")
        create_group.add(self._note_entry)

        act_row = Adw.ActionRow(title="Snapshot Remote Saves")
        self._spinner = Gtk.Spinner()
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._spinner.set_visible(False)
        act_row.add_suffix(self._spinner)

        self._create_btn = Gtk.Button(label="Create Remote Backup")
        self._create_btn.add_css_class("suggested-action")
        self._create_btn.set_valign(Gtk.Align.CENTER)
        self._create_btn.connect("clicked", lambda *_: self._create_backup())
        act_row.add_suffix(self._create_btn)
        create_group.add(act_row)

        push_zip_row = Adw.ActionRow(
            title=f"Push a Local Backup (.zip) to {self._device.name}",
            subtitle="Send any backup archive you downloaded on this PC directly to this remote game",
        )
        push_zip_btn = Gtk.Button(label="Choose .zip...")
        push_zip_btn.set_valign(Gtk.Align.CENTER)
        push_zip_btn.connect("clicked", lambda *_: self._pick_zip_to_push())
        push_zip_row.add_suffix(push_zip_btn)
        create_group.add(push_zip_row)
        page.add(create_group)

        self._list_group = Adw.PreferencesGroup(
            title=_escape(f"Saved Backups on {self._device.name}"),
            description="Restore any snapshot directly on the remote device (takes an automatic safety backup first).",
        )
        ref_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Refresh remote backups")
        ref_btn.add_css_class("flat")
        ref_btn.set_valign(Gtk.Align.CENTER)
        ref_btn.connect("clicked", lambda *_: self._refresh())
        self._list_group.set_header_suffix(ref_btn)
        page.add(self._list_group)

        self._refresh()

    def _clear_rows(self):
        for r in self._rows:
            self._list_group.remove(r)
        self._rows.clear()

    def _set_busy(self, busy: bool):
        self._busy = busy
        self._create_btn.set_sensitive(not busy)
        self._spinner.set_visible(busy)
        if busy:
            self._spinner.start()
        else:
            self._spinner.stop()

    def _refresh(self):
        self._clear_rows()
        loading = Adw.ActionRow(title=_escape(f"Loading backups from {self._device.name}..."))
        self._list_group.add(loading)
        self._rows.append(loading)

        def worker():
            try:
                recs = RemoteAgentClient(self._device).list_backups(self._game.kind, self._game.appid)
                GLib.idle_add(self._on_listed, recs, None)
            except Exception as exc:
                GLib.idle_add(self._on_listed, None, exc)

        self._win._pool.submit(worker)

    def _on_listed(self, recs: list[dict] | None, err: Exception | None):
        self._clear_rows()
        if err:
            r = Adw.ActionRow(title="Could not load remote backups", subtitle=_escape(str(err)))
            r.set_subtitle_lines(0)
            self._list_group.add(r)
            self._rows.append(r)
            return False
        if not recs:
            r = Adw.ActionRow(title="No Backups on Remote Device Yet")
            self._list_group.add(r)
            self._rows.append(r)
            return False

        for rec in recs:
            t_parts = [format_timestamp(float(rec.get("created_at") or 0))]
            if rec.get("note"):
                t_parts.append(str(rec["note"]))
            elif rec.get("auto_safety"):
                t_parts.append("Automatic safety backup")
            s_parts = [
                f"{int(rec.get('total_files') or 0):,} files",
                f"{format_bytes(int(rec.get('total_size') or 0))} ({format_bytes(int(rec.get('archive_size') or 0))} zipped)",
            ]
            row = Adw.ActionRow(title=_escape(" - ".join(t_parts)), subtitle=_escape(" · ".join(s_parts)))
            row.set_subtitle_lines(0)

            xfer_btn = Gtk.Button(
                icon_name="network-transmit-symbolic",
                tooltip_text="Push this remote backup to another device (e.g. Steam Deck or remote PC)",
            )
            xfer_btn.add_css_class("flat")
            xfer_btn.set_valign(Gtk.Align.CENTER)
            xfer_btn.connect(
                "clicked",
                lambda _b, r=rec: PushBackupToDeviceDialog(
                    self._win,
                    backup_label=r.get("note") or r.get("id") or "Remote backup",
                    remote_source=(self._device, self._game.kind, self._game.appid, r["id"]),
                    game_hint=self._game,
                ).present(self),
            )
            row.add_suffix(xfer_btn)

            dl_pc = Gtk.Button(icon_name="document-save-as-symbolic", tooltip_text="Download backup .zip to a local PC folder")
            dl_pc.add_css_class("flat")
            dl_pc.set_valign(Gtk.Align.CENTER)
            dl_pc.connect("clicked", lambda _b, r=rec: self._pick_dir_and_download(r))
            row.add_suffix(dl_pc)

            rst = Gtk.Button(label="Restore")
            rst.add_css_class("suggested-action")
            rst.set_valign(Gtk.Align.CENTER)
            rst.connect("clicked", lambda _b, r=rec: self._confirm_restore(r))
            row.add_suffix(rst)

            del_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text=f"Delete backup from {self._device.name}")
            del_btn.add_css_class("flat")
            del_btn.set_valign(Gtk.Align.CENTER)
            del_btn.connect("clicked", lambda _b, r=rec: self._confirm_delete(r))
            row.add_suffix(del_btn)
            self._list_group.add(row)
            self._rows.append(row)
        return False

    def _create_backup(self):
        if self._busy:
            return
        self._set_busy(True)
        note = self._note_entry.get_text().strip()

        def worker():
            try:
                res = RemoteAgentClient(self._device).create_backup(self._game.kind, self._game.appid, note=note)
                GLib.idle_add(self._on_created, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_created, None, exc)

        self._win._pool.submit(worker)

    def _on_created(self, res: dict | None, err: Exception | None):
        self._set_busy(False)
        if err:
            show_error_dialog(self, "Remote Backup Failed", str(err))
            return False
        self._note_entry.set_text("")
        self._win.toast(f"Created backup on {self._device.name} ({res.get('total_files', 0)} files)")
        self._refresh()
        return False

    def _confirm_restore(self, rec: dict):
        if self._busy:
            return
        dlg = Adw.AlertDialog(
            heading=f"Restore Backup on {self._device.name}?",
            body=f"Restore {rec.get('total_files', 0)} file(s) from {rec.get('id')} onto {self._device.name}?",
        )
        opts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        safety_chk = Gtk.CheckButton(label="Create automatic safety backup on remote device first")
        safety_chk.set_active(True)
        clean_chk = Gtk.CheckButton(label="Clean replace destination folder")
        clean_chk.set_active(False)
        opts.append(safety_chk)
        opts.append(clean_chk)
        dlg.set_extra_child(opts)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("restore", "Restore")
        dlg.set_response_appearance("restore", Adw.ResponseAppearance.SUGGESTED)
        dlg.set_default_response("cancel")
        dlg.connect(
            "response",
            lambda _d, r: self._run_restore(rec["id"], clean_chk.get_active(), safety_chk.get_active())
            if r == "restore"
            else None,
        )
        dlg.present(self)

    def _run_restore(self, backup_id: str, clean: bool, safety: bool):
        self._set_busy(True)

        def worker():
            try:
                res = RemoteAgentClient(self._device).restore_backup(
                    self._game.kind, self._game.appid, backup_id, clean_replace=clean, safety_backup=safety
                )
                GLib.idle_add(self._on_restored, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_restored, None, exc)

        self._win._pool.submit(worker)

    def _on_restored(self, res: dict | None, err: Exception | None):
        self._set_busy(False)
        if err:
            show_error_dialog(self, "Remote Restore Failed", str(err))
            return False
        self._refresh()
        msg = f"Restored {res.get('files_copied', 0)} file(s) on {self._device.name}."
        if res.get("safety_backup"):
            msg += f"\nSafety backup: {res['safety_backup']}"
        self._win.toast(msg.splitlines()[0])
        done = Adw.AlertDialog(heading="Remote Restore Complete", body=msg)
        done.add_response("ok", "Done")
        done.set_default_response("ok")
        done.present(self)
        return False

    def _pick_dir_and_download(self, rec: dict):
        dlg = Gtk.FileDialog(title=f"Save {rec.get('id', 'backup.zip')} to Local Folder")
        dlg.select_folder(self._win, None, lambda d, res, r=rec: self._on_dl_dir_chosen(d, res, r))

    def _on_dl_dir_chosen(self, dlg, result, rec: dict):
        try:
            gfile = dlg.select_folder_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        dest_dir = gfile.get_path()
        self._set_busy(True)

        def worker():
            try:
                saved = RemoteAgentClient(self._device).download_backup_to_dir(
                    self._game.kind, self._game.appid, rec["id"], dest_dir
                )
                GLib.idle_add(self._on_downloaded_to_pc, saved, None)
            except Exception as exc:
                GLib.idle_add(self._on_downloaded_to_pc, "", exc)

        self._win._pool.submit(worker)

    def _on_downloaded_to_pc(self, saved: str, err: Exception | None):
        self._set_busy(False)
        if err:
            show_error_dialog(self, "Download Failed", str(err))
            return False
        self._win.toast(f"Saved {os.path.basename(saved)}")
        done = Adw.AlertDialog(heading="Backup Downloaded to PC", body=f"Saved to:\n{pretty_path(saved)}")
        done.add_response("open", "Open Folder")
        done.add_response("ok", "Done")
        done.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
        done.set_default_response("ok")
        done.connect(
            "response",
            lambda _d, r: self._win.open_folder(os.path.dirname(saved), saved) if r == "open" else None,
        )
        done.present(self)
        return False

    def _confirm_delete(self, rec: dict):
        if self._busy:
            return
        dlg = Adw.AlertDialog(
            heading=f"Delete Backup on {self._device.name}?",
            body=f"Permanently delete {rec.get('id')} ({format_bytes(int(rec.get('archive_size') or 0))}) from {self._device.name}?",
        )
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("delete", "Delete")
        dlg.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_default_response("cancel")
        dlg.connect("response", lambda _d, r: self._run_delete(rec) if r == "delete" else None)
        dlg.present(self)

    def _run_delete(self, rec: dict):
        self._set_busy(True)

        def worker():
            try:
                RemoteAgentClient(self._device).delete_backup(self._game.kind, self._game.appid, rec["id"])
                GLib.idle_add(self._on_deleted, None)
            except Exception as exc:
                GLib.idle_add(self._on_deleted, exc)

        self._win._pool.submit(worker)

    def _on_deleted(self, err: Exception | None):
        self._set_busy(False)
        if err:
            show_error_dialog(self, "Delete Remote Backup Failed", str(err))
            return False
        self._win.toast(f"Deleted backup from {self._device.name}")
        self._refresh()
        return False

    def _pick_zip_to_push(self):
        dlg = Gtk.FileDialog(title=f"Choose a Backup .zip to Push to {self._device.name}")
        dlg.open(self._win, None, self._on_zip_picked)

    def _on_zip_picked(self, dlg, result):
        try:
            gfile = dlg.open_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        path = gfile.get_path()
        PushBackupToDeviceDialog(
            self._win,
            backup_label=os.path.basename(path),
            archive_path=path,
            game_hint=self._game,
            initial_device=self._device,
        ).present(self)


# ----------------------------------------------- Remote Google Drive Setup


class RemoteGDriveDialog(Adw.PreferencesDialog):
    """Configure or push Google Drive credentials & OAuth login to a headless Steam Deck or remote PC."""

    def __init__(self, window, device: RemoteDevice):
        super().__init__()
        self._win = window
        self._device = device
        self._busy = False
        self._syncing_sw = False

        self.set_title(f"Google Drive on {device.name}")
        self.set_content_width(620)
        self.set_content_height(460)

        page = Adw.PreferencesPage()
        self.add(page)

        status_group = Adw.PreferencesGroup(
            title=_escape(f"Google Drive Status on {device.name}"),
            description=(
                "Push your Google Drive setup to a headless Steam Deck or remote PC so it can "
                "upload and sync backups without needing a browser on that device."
            ),
        )
        self._status_row = Adw.ActionRow(title="Checking remote Google Drive status...")
        self._spinner = Gtk.Spinner(spinning=True)
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._status_row.add_suffix(self._spinner)
        status_group.add(self._status_row)

        self._auto_sw = Adw.SwitchRow(
            title="Auto-upload Remote Backups to Google Drive",
            subtitle="Automatically upload new backups created on this remote device to Google Drive",
        )
        self._auto_sw.set_active(True)
        self._auto_sw.connect("notify::active", self._on_auto_toggled)
        status_group.add(self._auto_sw)
        page.add(status_group)

        actions_group = Adw.PreferencesGroup(title="Setup Actions")

        push_row = Adw.ActionRow(
            title="Send This PC's Google Drive Login",
            subtitle="Copies your saved OAuth credentials and sign-in token securely (0600) to the remote device",
        )
        push_row.set_subtitle_lines(0)
        self._push_btn = Gtk.Button(label="Send Login")
        self._push_btn.add_css_class("suggested-action")
        self._push_btn.set_valign(Gtk.Align.CENTER)
        self._push_btn.connect("clicked", lambda *_: self._send_local_login())
        push_row.add_suffix(self._push_btn)
        actions_group.add(push_row)

        imp_row = Adw.ActionRow(
            title="Send a credentials.json File",
            subtitle="Upload OAuth Desktop credentials only (without copying this PC's active sign-in token)",
        )
        imp_row.set_subtitle_lines(0)
        self._imp_btn = Gtk.Button(label="Choose JSON...")
        self._imp_btn.set_valign(Gtk.Align.CENTER)
        self._imp_btn.connect("clicked", lambda *_: self._pick_json())
        imp_row.add_suffix(self._imp_btn)
        actions_group.add(imp_row)

        signout_row = Adw.ActionRow(
            title="Disconnect Google Drive on Remote Device",
            subtitle="Removes the saved Google Drive token on the remote device",
        )
        self._signout_btn = Gtk.Button(label="Disconnect")
        self._signout_btn.add_css_class("destructive-action")
        self._signout_btn.set_valign(Gtk.Align.CENTER)
        self._signout_btn.connect("clicked", lambda *_: self._signout_remote())
        signout_row.add_suffix(self._signout_btn)
        actions_group.add(signout_row)
        page.add(actions_group)

        self._refresh_status()

    def _set_busy(self, busy: bool):
        self._busy = busy
        self._push_btn.set_sensitive(not busy)
        self._imp_btn.set_sensitive(not busy)
        self._signout_btn.set_sensitive(not busy)
        self._spinner.set_visible(busy)
        if busy:
            self._spinner.start()
        else:
            self._spinner.stop()

    def _refresh_status(self):
        self._set_busy(True)

        def worker():
            try:
                st = RemoteAgentClient(self._device).get_gdrive_status()
                GLib.idle_add(self._on_status, st, None)
            except Exception as exc:
                GLib.idle_add(self._on_status, None, exc)

        self._win._pool.submit(worker)

    def _on_status(self, st: dict | None, err: Exception | None):
        self._set_busy(False)
        if err:
            self._status_row.set_title("Could not query remote device")
            self._status_row.set_subtitle(_escape(str(err)))
            return False
        self._syncing_sw = True
        self._auto_sw.set_active(bool(st.get("auto_upload", False)))
        self._syncing_sw = False
        if st.get("signed_in"):
            email = st.get("user_email") or "Google account"
            self._status_row.set_title("Connected to Google Drive")
            self._status_row.set_subtitle(_escape(f"Signed in as {email} on {self._device.name}"))
        elif st.get("configured"):
            self._status_row.set_title("Credentials Saved (Not Signed In)")
            self._status_row.set_subtitle("Use 'Send Login' above to copy your PC's active Google sign-in token.")
        else:
            self._status_row.set_title("Not Configured")
            self._status_row.set_subtitle("Click 'Send Login' or 'Choose JSON...' below to configure remotely.")
        return False

    def _send_local_login(self):
        if self._busy:
            return
        bundle = self._win.gdrive.export_auth_bundle()
        if not bundle.get("client_id") and not bundle.get("token"):
            show_error_dialog(
                self,
                "Google Drive Not Set Up Locally",
                "Sign in to Google Drive on this PC first (Menu > Google Drive Sync), then send your login to the remote device.",
            )
            return
        self._push_config(
            bundle.get("client_id", ""),
            bundle.get("client_secret", ""),
            self._auto_sw.get_active(),
            bundle.get("token") or None,
        )

    def _pick_json(self):
        dlg = Gtk.FileDialog(title="Select Google OAuth credentials.json")
        dlg.open(self._win, None, self._on_json_chosen)

    def _on_json_chosen(self, dlg, result):
        try:
            gfile = dlg.open_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        try:
            cid, csec = parse_credentials_json(gfile.get_path())
        except DriveError as exc:
            show_error_dialog(self, "Invalid Credentials File", str(exc))
            return
        self._push_config(cid, csec, self._auto_sw.get_active(), None)

    def _on_auto_toggled(self, sw: Adw.SwitchRow, _pspec):
        if self._syncing_sw or self._busy:
            return
        want = sw.get_active()
        self._set_busy(True)

        def worker():
            try:
                st = RemoteAgentClient(self._device).configure_gdrive(auto_upload=want)
                GLib.idle_add(self._on_pushed, st, None)
            except Exception as exc:
                GLib.idle_add(self._on_pushed, None, exc)

        self._win._pool.submit(worker)

    def _push_config(self, cid: str, csec: str, auto_upload: bool, token: dict | None):
        self._set_busy(True)

        def worker():
            try:
                st = RemoteAgentClient(self._device).configure_gdrive(cid, csec, auto_upload, token)
                GLib.idle_add(self._on_pushed, st, None)
            except Exception as exc:
                GLib.idle_add(self._on_pushed, None, exc)

        self._win._pool.submit(worker)

    def _on_pushed(self, st: dict | None, err: Exception | None):
        self._set_busy(False)
        if err:
            show_error_dialog(self, "Remote Configuration Failed", str(err))
            return False
        self._on_status(st, None)
        self._win.toast(f"Updated Google Drive settings on {self._device.name}")
        return False

    def _signout_remote(self):
        if self._busy:
            return
        self._set_busy(True)

        def worker():
            try:
                RemoteAgentClient(self._device).signout_gdrive()
                st = RemoteAgentClient(self._device).get_gdrive_status()
                GLib.idle_add(self._on_status, st, None)
            except Exception as exc:
                GLib.idle_add(self._on_status, None, exc)

        self._win._pool.submit(worker)


# ------------------------------------------- Push Backup Archive to Device


class PushBackupToDeviceDialog(Adw.PreferencesDialog):
    """Push a local, Google Drive, or remote device backup .zip onto a Steam Deck or remote PC."""

    def __init__(
        self,
        window,
        backup_label: str,
        archive_path: str = "",
        cloud_record: CloudBackupRecord | None = None,
        remote_source: tuple[RemoteDevice, str, int, str] | None = None,
        game_hint: Game | None = None,
        hint_name: str = "",
        hint_appid: int = 0,
        initial_device: RemoteDevice | None = None,
    ):
        super().__init__()
        self._win = window
        self._backup_label = backup_label
        self._archive_path = archive_path
        self._cloud_record = cloud_record
        self._remote_source = remote_source
        self._game_hint = game_hint
        self._hint_name = hint_name or (game_hint.name if game_hint else "")
        self._hint_appid = hint_appid or (game_hint.appid if game_hint else 0)
        self._initial_device = initial_device
        self._busy = False
        self._devices: list[RemoteDevice] = []
        self._remote_games: list[tuple[dict, str]] = []
        self._remote_locs: list[dict] = []

        self.set_title("Push Backup to Remote Device")
        self.set_content_width(660)
        self.set_content_height(560)

        page = Adw.PreferencesPage()
        self.add(page)

        src_group = Adw.PreferencesGroup(title="Backup to Push")
        if cloud_record:
            src_kind = "Google Drive cloud backup"
        elif remote_source:
            src_kind = f"Backup from {remote_source[0].name}"
        else:
            src_kind = "Local backup archive"
        src_row = Adw.ActionRow(
            title=_escape(backup_label),
            subtitle=_escape(
                f"{src_kind}" + (f" · {self._hint_name}" if self._hint_name else "")
            ),
        )
        src_row.set_subtitle_lines(0)
        src_group.add(src_row)
        page.add(src_group)

        dev_group = Adw.PreferencesGroup(title="1. Target Device")
        mgr_btn = Gtk.Button(label="Manage Devices...")
        mgr_btn.connect("clicked", lambda *_: self._open_devices())
        dev_group.set_header_suffix(mgr_btn)

        self._dev_row = Adw.ComboRow(title="Remote Device")
        self._dev_row.connect("notify::selected", lambda *_: self._load_remote_games())
        dev_group.add(self._dev_row)
        page.add(dev_group)

        game_group = Adw.PreferencesGroup(title="2. Target Game & Save Folder")
        self._rgame_row = Adw.ComboRow(title="Remote Game")
        self._rgame_row.connect("notify::selected", lambda *_: self._load_remote_saves())
        game_group.add(self._rgame_row)

        self._rloc_row = Adw.ComboRow(title="Remote Save Folder")
        self._rloc_row.connect("notify::selected", lambda *_: self._update_path_preview())
        game_group.add(self._rloc_row)

        self._path_row = Adw.ActionRow(title="Destination Path", subtitle="Select a remote game above")
        self._path_row.set_subtitle_lines(0)
        game_group.add(self._path_row)
        page.add(game_group)

        opt_group = Adw.PreferencesGroup(title="3. Safety Options")
        self._safety_sw = Adw.SwitchRow(
            title="Auto-backup target saves first",
            subtitle="Takes a safety snapshot on the remote device before writing files",
        )
        self._safety_sw.set_active(True)
        opt_group.add(self._safety_sw)

        self._clean_sw = Adw.SwitchRow(
            title="Clean replace destination folder",
            subtitle="Off = merge and overwrite; On = remove extra files in the remote save folder",
        )
        self._clean_sw.set_active(False)
        opt_group.add(self._clean_sw)

        act_row = Adw.ActionRow(
            title="Ready to push",
            subtitle="Extracts the save files from this backup and sends them to the remote device.",
        )
        self._spinner = Gtk.Spinner()
        self._spinner.set_valign(Gtk.Align.CENTER)
        self._spinner.set_visible(False)
        act_row.add_suffix(self._spinner)

        self._push_btn = Gtk.Button(label="Push Backup")
        self._push_btn.add_css_class("suggested-action")
        self._push_btn.set_valign(Gtk.Align.CENTER)
        self._push_btn.connect("clicked", lambda *_: self._run_push())
        act_row.add_suffix(self._push_btn)
        opt_group.add(act_row)
        page.add(opt_group)

        self._reload_devices()

    def _open_devices(self):
        dlg = RemoteDevicesDialog(self._win, on_changed=self._reload_devices)
        dlg.present(self)

    def _reload_devices(self):
        self._devices = self._win.get_saved_devices()
        if not self._devices:
            self._dev_row.set_model(Gtk.StringList.new(["No paired devices - click Manage Devices"]))
        else:
            self._dev_row.set_model(Gtk.StringList.new([f"{d.name} ({d.host}:{d.port})" for d in self._devices]))
            sel_idx = 0
            if self._initial_device:
                want_key = self._initial_device.device_id or f"{self._initial_device.host}:{self._initial_device.port}"
                for i, d in enumerate(self._devices):
                    if (d.device_id or f"{d.host}:{d.port}") == want_key:
                        sel_idx = i
                        break
            self._dev_row.set_selected(sel_idx)
        self._load_remote_games()

    def _current_device(self) -> RemoteDevice | None:
        idx = self._dev_row.get_selected()
        return self._devices[idx] if 0 <= idx < len(self._devices) else None

    def _load_remote_games(self):
        dev = self._current_device()
        self._remote_games = []
        self._remote_locs = []
        if not dev:
            self._rgame_row.set_model(Gtk.StringList.new(["Connect a device first"]))
            self._rloc_row.set_model(Gtk.StringList.new(["-"]))
            self._update_path_preview()
            return
        self._rgame_row.set_model(Gtk.StringList.new([f"Loading games from {dev.name}..."]))

        def worker():
            try:
                games = RemoteAgentClient(dev).list_games()
                GLib.idle_add(self._on_remote_games, games, None)
            except Exception as exc:
                GLib.idle_add(self._on_remote_games, None, exc)

        self._win._pool.submit(worker)

    def _on_remote_games(self, games: list[dict] | None, err: Exception | None):
        if err:
            self._rgame_row.set_model(Gtk.StringList.new([f"Error: {err}"]))
            return False
        raw = games or []
        hint_game = self._game_hint or Game(
            kind="steam",
            appid=self._hint_appid,
            name=self._hint_name or "Backup",
        )
        matched = match_remote_games(hint_game, raw, self._hint_appid) if (self._hint_name or self._hint_appid) else []
        matched_uids = {rg["uid"] for rg, _r in matched}
        choices: list[tuple[dict, str]] = [(rg, f"★ {rg['name']} (#{rg['appid']}) - {r}") for rg, r in matched]
        for rg in sorted([g for g in raw if g["uid"] not in matched_uids], key=lambda x: x["name"].lower()):
            choices.append((rg, f"{rg['name']} (#{rg['appid']})"))
        self._remote_games = choices
        if choices:
            self._rgame_row.set_model(Gtk.StringList.new([lbl for _g, lbl in choices]))
            self._rgame_row.set_selected(0)
        else:
            self._rgame_row.set_model(Gtk.StringList.new(["No games found on remote device"]))
        self._load_remote_saves()
        return False

    def _current_remote_game(self) -> dict | None:
        idx = self._rgame_row.get_selected()
        return self._remote_games[idx][0] if 0 <= idx < len(self._remote_games) else None

    def _load_remote_saves(self):
        dev = self._current_device()
        rg = self._current_remote_game()
        self._remote_locs = []
        if not dev or not rg:
            self._rloc_row.set_model(Gtk.StringList.new(["-"]))
            self._update_path_preview()
            return
        self._rloc_row.set_model(Gtk.StringList.new(["Scanning remote save folders..."]))

        def worker():
            try:
                data = RemoteAgentClient(dev).get_saves(rg["kind"], int(rg["appid"]))
                GLib.idle_add(self._on_remote_saves, data, None)
            except Exception as exc:
                GLib.idle_add(self._on_remote_saves, None, exc)

        self._win._pool.submit(worker)

    def _on_remote_saves(self, data: dict | None, err: Exception | None):
        if err:
            self._rloc_row.set_model(Gtk.StringList.new([f"Error: {err}"]))
            return False
        locs = [l for l in (data.get("locations") or []) if not l.get("is_config_only")] or (data.get("locations") or [])
        self._remote_locs = locs
        if locs:
            labels = []
            for l in locs:
                short = os.path.basename(l["path"].rstrip("\\/")) or l["path"]
                labels.append(f"{short} ({l.get('files', 0)} files)" if l.get("matched") else f"{short} (will create)")
            self._rloc_row.set_model(Gtk.StringList.new(labels))
            self._rloc_row.set_selected(0)
        else:
            self._rloc_row.set_model(Gtk.StringList.new(["No save folders detected on remote device"]))
        self._update_path_preview()
        return False

    def _update_path_preview(self):
        idx = self._rloc_row.get_selected()
        if 0 <= idx < len(self._remote_locs):
            rl = self._remote_locs[idx]
            meta = (
                f"{rl.get('files', 0):,} files · {format_bytes(rl.get('size', 0))}"
                if rl.get("matched")
                else "will be created on push"
            )
            self._path_row.set_subtitle(_escape(f"{rl['path']} ({meta})"))
        else:
            self._path_row.set_subtitle("No remote save folder selected")

    def _run_push(self):
        if self._busy:
            return
        dev = self._current_device()
        rg = self._current_remote_game()
        idx = self._rloc_row.get_selected()
        if not dev or not rg or idx >= len(self._remote_locs):
            show_error_dialog(self, "Missing Selection", "Select a target device, remote game, and save folder.")
            return
        rl = self._remote_locs[idx]
        clean = self._clean_sw.get_active()
        safety = self._safety_sw.get_active()

        self._busy = True
        self._push_btn.set_sensitive(False)
        self._spinner.set_visible(True)
        self._spinner.start()

        def worker():
            tmp_dl_dir = ""
            try:
                zip_path = self._archive_path
                if not zip_path and self._cloud_record:
                    tmp_dl_dir = tempfile.mkdtemp(prefix="ssf_cloud_push_")
                    zip_path = self._win.gdrive.download_to_dir(self._cloud_record, tmp_dl_dir)
                elif not zip_path and self._remote_source:
                    src_dev, src_kind, src_appid, src_bk_id = self._remote_source
                    tmp_dl_dir = tempfile.mkdtemp(prefix="ssf_remote_push_")
                    zip_path = RemoteAgentClient(src_dev).download_backup_to_dir(
                        src_kind, src_appid, src_bk_id, tmp_dl_dir
                    )
                res = RemoteAgentClient(dev).push_backup_archive(
                    zip_path,
                    rg["kind"],
                    int(rg["appid"]),
                    remote_path=rl["path"],
                    clean_replace=clean,
                    safety_backup=safety,
                )
                GLib.idle_add(self._on_push_done, dev, rg, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_push_done, dev, rg, None, exc)
            finally:
                if tmp_dl_dir:
                    shutil.rmtree(tmp_dl_dir, ignore_errors=True)

        self._win._pool.submit(worker)

    def _on_push_done(self, dev: RemoteDevice, rg: dict, res: dict | None, err: Exception | None):
        self._busy = False
        self._push_btn.set_sensitive(True)
        self._spinner.stop()
        self._spinner.set_visible(False)
        if err:
            show_error_dialog(self, "Push Backup Failed", str(err))
            return False
        msg = (
            f"Pushed {res.get('files_copied', 0):,} file(s) ({format_bytes(res.get('bytes_copied', 0))}) "
            f"to {rg['name']} on {dev.name}."
        )
        if res.get("safety_backup"):
            msg += f"\nSafety backup on {dev.name}: {res['safety_backup']}"
        self._win.toast(msg.splitlines()[0])
        done = Adw.AlertDialog(heading="Backup Pushed to Device", body=msg)
        done.add_response("ok", "Done")
        done.set_default_response("ok")
        done.connect("response", lambda *_: self.close())
        done.present(self)
        return False
