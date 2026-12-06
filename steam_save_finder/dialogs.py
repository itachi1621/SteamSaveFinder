"""Dialogs for Backup & Restore and Non-Steam -> Steam Save Transfer."""

from __future__ import annotations

import os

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
)
from .desktop import format_bytes, format_timestamp, pretty_path
from .saves import SOURCE_LABELS, SaveLocation, SaveReport
from .steam import Game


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
        return False

    def _confirm_restore(self, rec: BackupRecord):
        if self._busy:
            return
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
                self._run_restore(rec, clean_chk.get_active(), safety_chk.get_active())

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _run_restore(self, rec: BackupRecord, clean_replace: bool, safety_backup: bool):
        self._busy = True

        def worker():
            try:
                res = self._win.backups.restore_backup(
                    rec,
                    game=self._game,
                    clean_replace=clean_replace,
                    create_safety_backup=safety_backup,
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
