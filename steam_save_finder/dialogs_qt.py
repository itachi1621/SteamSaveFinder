"""PySide6 dialogs for Drives & Libraries, Backup & Restore, Non-Steam -> Steam Transfer, and About."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME, AUTHOR, VERSION
from .agent import DEFAULT_AGENT_PORT, _is_game_running, _local_ip_hint
from .backup import (
    BackupRecord,
    OperationResult,
    SaveOperationError,
    TransferTargetPath,
    resolve_restore_override,
)
from .desktop import format_bytes, format_timestamp, open_uri, pretty_path
from .gdrive import CloudBackupRecord, DriveError, parse_credentials_json
from .platform_win import IS_WINDOWS, system_drive_root
from .remote import RemoteAgentClient, RemoteDevice, RemoteError, discover_lan_agents, match_remote_games
from .saves import SOURCE_LABELS, SaveLocation, SaveReport
from .steam import Game
from .updater import (
    UpdateInfo,
    apply_git_update,
    apply_windows_exe_update,
    available_channels,
    check_for_updates,
    current_git_branch,
    restart_app,
    switch_git_branch,
)


def _badge(text: str, kind: str = "neutral") -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("badge", kind)
    lbl.setSizePolicy(lbl.sizePolicy().horizontalPolicy(), lbl.sizePolicy().verticalPolicy())
    return lbl


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


# ----------------------------------------------------------- Drives & Libraries


class LibrariesDialog(QDialog):
    def __init__(self, window):
        super().__init__(window)
        self._win = window
        self.setWindowTitle("Drives & Steam Libraries")
        self.resize(650, 540)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(14)

        hdr = QHBoxLayout()
        title_col = QVBoxLayout()
        t = QLabel("Steam Libraries & Drives")
        t.setProperty("heading", True)
        sub = QLabel(
            "Libraries from Steam's libraryfolders.vdf and other local drives are detected automatically. "
            "Add extra SteamLibrary folders manually if needed."
        )
        sub.setProperty("dim", True)
        sub.setWordWrap(True)
        title_col.addWidget(t)
        title_col.addWidget(sub)
        hdr.addLayout(title_col, 1)

        add_btn = QPushButton("Add Folder…")
        add_btn.setProperty("primary", True)
        add_btn.clicked.connect(self._on_add_library)
        hdr.addWidget(add_btn)
        root.addLayout(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._list_host = QWidget()
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 0, 4, 0)
        self._list_layout.setSpacing(8)
        scroll.setWidget(self._list_host)
        root.addWidget(scroll, 1)

        # Database card
        db_card = QFrame()
        db_card.setProperty("card", True)
        db_lay = QHBoxLayout(db_card)
        db_lay.setContentsMargins(14, 12, 14, 12)
        db_info = QVBoxLayout()
        db_title = QLabel("Save-Location Database (Ludusavi / PCGamingWiki)")
        db_title.setProperty("heading", True)
        self._db_sub = QLabel()
        self._db_sub.setProperty("dim", True)
        self._db_sub.setWordWrap(True)
        db_info.addWidget(db_title)
        db_info.addWidget(self._db_sub)
        db_lay.addLayout(db_info, 1)

        upd_btn = QPushButton("Update Now")
        upd_btn.clicked.connect(self._on_update_db)
        db_lay.addWidget(upd_btn)
        root.addWidget(db_card)

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self._populate()

    def _populate(self):
        _clear_layout(self._list_layout)
        libs = self._win.scanner.libraries
        if not libs:
            empty = QLabel("No Steam libraries found. Click 'Add Folder…' to add a SteamLibrary directory.")
            empty.setProperty("dim", True)
            self._list_layout.addWidget(empty)
        else:
            sys_root = system_drive_root().upper()
            for lib in libs:
                card = QFrame()
                card.setProperty("card", True)
                row = QHBoxLayout(card)
                row.setContentsMargins(12, 10, 12, 10)
                row.setSpacing(10)

                col = QVBoxLayout()
                p_lbl = QLabel(pretty_path(lib.path))
                p_lbl.setProperty("mono", True)
                p_lbl.setWordWrap(True)
                col.addWidget(p_lbl)

                parts = []
                if lib.online:
                    parts.append(f"{lib.game_count} Steam app{'s' if lib.game_count != 1 else ''}")
                else:
                    parts.append("Offline / unmounted")
                if lib.mount:
                    if lib.mount.upper() == sys_root:
                        drv = f"System drive ({lib.mount})"
                    else:
                        drv = f"Drive {lib.mount}"
                    if lib.device:
                        drv += f" [{lib.device}]"
                    if lib.fstype:
                        drv += f" ({lib.fstype})"
                    parts.append(drv)
                src_map = {"steam": "Steam config", "discovered": "Auto-discovered", "user": "Added manually"}
                parts.append(src_map.get(lib.source, lib.source))
                meta = QLabel(" · ".join(parts))
                meta.setProperty("dim", True)
                col.addWidget(meta)
                row.addLayout(col, 1)

                if lib.online:
                    op = QPushButton("Open")
                    op.clicked.connect(lambda _c=False, p=lib.path: self._win.open_folder(p))
                    row.addWidget(op)

                if lib.source == "user" or lib.path in self._win.config.extra_libraries:
                    rm = QPushButton("Remove")
                    rm.setProperty("danger", True)
                    rm.clicked.connect(lambda _c=False, p=lib.path: self._on_remove_library(p))
                    row.addWidget(rm)

                self._list_layout.addWidget(card)
        self._list_layout.addStretch(1)

        m = self._win.manifest
        if m.loaded:
            self._db_sub.setText(f"{len(m.games):,} games indexed · Updated {format_timestamp(m.fetched)}")
        elif m.error:
            self._db_sub.setText(m.error)
        else:
            self._db_sub.setText("Not downloaded yet (heuristics & Steam Cloud detection are still active)")

    def _on_add_library(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Steam Library Folder")
        if not folder:
            return
        folder = os.path.normpath(folder)
        if os.path.basename(folder.rstrip("\\/")).lower() == "steamapps":
            folder = os.path.dirname(folder.rstrip("\\/"))
        if folder not in self._win.config.extra_libraries:
            self._win.config.extra_libraries.append(folder)
            self._win.config.save()
        self._win.rescan_all(on_done=self._populate)

    def _on_remove_library(self, path: str):
        self._win.config.extra_libraries = [p for p in self._win.config.extra_libraries if p != path]
        self._win.config.save()
        self._win.rescan_all(on_done=self._populate)

    def _on_update_db(self):
        self.accept()
        self._win.update_manifest(force=True)


# ------------------------------------------------------------ Backup & Restore


class BackupRestoreDialog(QDialog):
    _backup_finished = Signal(object, object)
    _restore_finished = Signal(object, object)
    _cloud_listed = Signal(object, object)
    _cloud_uploaded = Signal(object, object)
    _cloud_downloaded = Signal(object, bool, object)
    _cloud_deleted = Signal(object)

    def __init__(self, window, game: Game, report: SaveReport):
        super().__init__(window)
        self._win = window
        self._game = game
        self._report = report
        self._busy = False
        self._checks: list[tuple[SaveLocation, QCheckBox]] = []

        self.setWindowTitle(f"Backup & Restore — {game.name}")
        self.resize(690, 640)

        self._backup_finished.connect(self._on_create_done)
        self._restore_finished.connect(self._on_restore_done)
        self._cloud_listed.connect(self._on_cloud_listed)
        self._cloud_uploaded.connect(self._on_upload_done)
        self._cloud_downloaded.connect(self._on_download_done)
        self._cloud_deleted.connect(self._on_delete_cloud_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(14)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(0, 0, 6, 0)
        body_lay.setSpacing(14)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # ---- Create New Backup Card ----
        create_card = QFrame()
        create_card.setProperty("card", True)
        c_lay = QVBoxLayout(create_card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(10)

        c_title = QLabel("Create New Backup")
        c_title.setProperty("heading", True)
        c_lay.addWidget(c_title)

        existing = [l for l in report.found if l.folder_exists]
        if existing:
            c_sub = QLabel("Select save folders to snapshot into a verified .zip archive:")
            c_sub.setProperty("dim", True)
            c_lay.addWidget(c_sub)

            for loc in existing:
                chk = QCheckBox(
                    f"{pretty_path(loc.path)}\n"
                    f"  {SOURCE_LABELS.get(loc.source, loc.source)} · "
                    f"{loc.files:,} file{'s' if loc.files != 1 else ''} · {format_bytes(loc.size)}"
                )
                chk.setChecked(not loc.is_config_only)
                c_lay.addWidget(chk)
                self._checks.append((loc, chk))

            note_row = QHBoxLayout()
            self._note_edit = QLineEdit()
            self._note_edit.setPlaceholderText("Optional label / note (e.g. Before boss fight)…")
            note_row.addWidget(self._note_edit, 1)

            self._create_btn = QPushButton("Create Backup")
            self._create_btn.setProperty("primary", True)
            self._create_btn.clicked.connect(self._on_create_clicked)
            note_row.addWidget(self._create_btn)
            c_lay.addLayout(note_row)
        else:
            no_lbl = QLabel("No existing save folders were detected yet. Play the game once before backing up.")
            no_lbl.setProperty("dim", True)
            no_lbl.setWordWrap(True)
            c_lay.addWidget(no_lbl)

        body_lay.addWidget(create_card)

        # ---- Existing Backups Card ----
        list_card = QFrame()
        list_card.setProperty("card", True)
        l_lay = QVBoxLayout(list_card)
        l_lay.setContentsMargins(16, 14, 16, 14)
        l_lay.setSpacing(10)

        l_title = QLabel("Saved Backups for This Game")
        l_title.setProperty("heading", True)
        l_sub = QLabel("Restore any snapshot safely — an automatic safety backup of current saves is taken first.")
        l_sub.setProperty("dim", True)
        l_sub.setWordWrap(True)
        l_lay.addWidget(l_title)
        l_lay.addWidget(l_sub)

        self._backups_box = QVBoxLayout()
        self._backups_box.setSpacing(8)
        l_lay.addLayout(self._backups_box)
        body_lay.addWidget(list_card)

        # ---- Google Drive Cloud Backups Card ----
        cloud_card = QFrame()
        cloud_card.setProperty("card", True)
        cl_lay = QVBoxLayout(cloud_card)
        cl_lay.setContentsMargins(16, 14, 16, 14)
        cl_lay.setSpacing(10)

        cl_hdr = QHBoxLayout()
        cl_title = QLabel("Google Drive Cloud Backups (Optional)")
        cl_title.setProperty("heading", True)
        cl_hdr.addWidget(cl_title, 1)

        self._cloud_ref_btn = QPushButton("Refresh")
        self._cloud_ref_btn.clicked.connect(self._refresh_cloud_backups)
        cl_hdr.addWidget(self._cloud_ref_btn)

        gd_btn = QPushButton("Google Drive Setup")
        gd_btn.clicked.connect(self._open_gdrive_setup)
        cl_hdr.addWidget(gd_btn)
        cl_lay.addLayout(cl_hdr)

        self._cloud_box = QVBoxLayout()
        self._cloud_box.setSpacing(8)
        cl_lay.addLayout(self._cloud_box)
        body_lay.addWidget(cloud_card)

        # ---- Storage Card ----
        st_card = QFrame()
        st_card.setProperty("card", True)
        st_lay = QHBoxLayout(st_card)
        st_lay.setContentsMargins(16, 12, 16, 12)
        st_col = QVBoxLayout()
        st_t = QLabel("Backup Storage Folder")
        st_t.setProperty("heading", True)
        self._dir_lbl = QLabel(pretty_path(self._win.config.effective_backup_dir))
        self._dir_lbl.setProperty("mono", True)
        self._dir_lbl.setWordWrap(True)
        st_col.addWidget(st_t)
        st_col.addWidget(self._dir_lbl)
        st_lay.addLayout(st_col, 1)

        op_dir = QPushButton("Open")
        op_dir.clicked.connect(self._on_open_backup_dir)
        st_lay.addWidget(op_dir)

        chg_dir = QPushButton("Change…")
        chg_dir.clicked.connect(self._on_change_backup_dir)
        st_lay.addWidget(chg_dir)
        body_lay.addWidget(st_card)
        body_lay.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self._refresh_backups()
        self._refresh_cloud_backups()

    def _refresh_backups(self):
        _clear_layout(self._backups_box)
        records = self._win.backups.list_backups(self._game)
        if not records:
            lbl = QLabel("No backups saved for this game yet.")
            lbl.setProperty("dim", True)
            self._backups_box.addWidget(lbl)
            return

        for rec in records:
            row_frame = QFrame()
            row_frame.setStyleSheet("QFrame { background-color: #1c1e26; border: 1px solid #2e3140; border-radius: 8px; }")
            row = QHBoxLayout(row_frame)
            row.setContentsMargins(12, 10, 12, 10)
            row.setSpacing(8)

            info = QVBoxLayout()
            t_parts = [format_timestamp(rec.created_at)]
            if rec.note:
                t_parts.append(rec.note)
            elif rec.auto_safety:
                t_parts.append("Automatic safety backup")
            top = QHBoxLayout()
            t_lbl = QLabel(" — ".join(t_parts))
            t_lbl.setStyleSheet("font-weight: 600; border: none; background: transparent;")
            top.addWidget(t_lbl)
            if rec.auto_safety:
                top.addWidget(_badge("Safety", "neutral"))
            top.addStretch(1)
            info.addLayout(top)

            sub = QLabel(
                f"{rec.total_files:,} file{'s' if rec.total_files != 1 else ''} · "
                f"{format_bytes(rec.total_size)} ({format_bytes(rec.archive_size)} zipped) · "
                f"{len(rec.locations)} folder{'s' if len(rec.locations) != 1 else ''}"
            )
            sub.setProperty("dim", True)
            sub.setStyleSheet("border: none; background: transparent;")
            info.addWidget(sub)
            row.addLayout(info, 1)

            rst = QPushButton("Restore")
            rst.setProperty("primary", True)
            rst.clicked.connect(lambda _c=False, r=rec: self._confirm_restore(r))
            row.addWidget(rst)

            if self._win.gdrive.is_signed_in:
                up = QPushButton("Upload")
                up.setToolTip("Upload this backup to Google Drive")
                up.clicked.connect(lambda _c=False, r=rec: self._upload_to_drive(r))
                row.addWidget(up)

            push_btn = QPushButton("Push to Device")
            push_btn.setToolTip("Push this backup to a Steam Deck or remote PC")
            push_btn.clicked.connect(
                lambda _c=False, r=rec: PushBackupToDeviceDialog(
                    self._win,
                    backup_label=r.note or r.id,
                    archive_path=r.archive_path,
                    game_hint=self._game,
                ).exec()
            )
            row.addWidget(push_btn)

            shw = QPushButton("Show")
            shw.clicked.connect(
                lambda _c=False, p=rec.archive_path: self._win.open_folder(os.path.dirname(p), p)
            )
            row.addWidget(shw)

            dlt = QPushButton("Delete")
            dlt.setProperty("danger", True)
            dlt.clicked.connect(lambda _c=False, r=rec: self._confirm_delete(r))
            row.addWidget(dlt)

            self._backups_box.addWidget(row_frame)

    def _on_create_clicked(self):
        if self._busy:
            return
        selected = [loc for loc, chk in self._checks if chk.isChecked()]
        if not selected:
            QMessageBox.warning(self, "No Folders Selected", "Check at least one save folder to back up.")
            return
        note = self._note_edit.text().strip()
        self._busy = True
        self._create_btn.setEnabled(False)
        self._create_btn.setText("Backing up…")

        def worker():
            try:
                rec = self._win.backups.create_backup(self._game, selected, note=note)
                self._backup_finished.emit(rec, None)
            except Exception as exc:
                self._backup_finished.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_create_done(self, rec: BackupRecord | None, err: Exception | None):
        self._busy = False
        self._create_btn.setEnabled(True)
        self._create_btn.setText("Create Backup")
        if err:
            QMessageBox.critical(self, "Backup Failed", str(err))
            return
        self._note_edit.clear()
        self._refresh_backups()
        self._win.toast(f"Backed up {rec.total_files:,} file(s) ({format_bytes(rec.archive_size)})")
        if self._win.gdrive.is_signed_in and self._win.config.gdrive_auto_upload:
            self._upload_to_drive(rec, silent_start=True)

    def _confirm_restore(self, rec: BackupRecord):
        if self._busy:
            return
        if _is_game_running(self._game):
            QMessageBox.warning(
                self,
                "Game Is Currently Running",
                f"Close {self._game.name} before restoring saves so the game does not overwrite them.",
            )
            return
        override = resolve_restore_override(rec, self._report)
        dlg = QDialog(self)
        dlg.setWindowTitle("Restore Save Backup?")
        dlg.resize(520, 260)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(10)

        if override:
            targets_txt = f"• {pretty_path(override)} (mapped to this PC's save folder)"
        else:
            targets_txt = "\n".join(f"• {pretty_path(l.original_path)}" for l in rec.locations)
        msg = QLabel(
            f"Restore {rec.total_files:,} file(s) from {format_timestamp(rec.created_at)} to:\n\n{targets_txt}"
        )
        msg.setWordWrap(True)
        lay.addWidget(msg)

        safety_chk = QCheckBox("Create automatic safety backup of current saves first")
        safety_chk.setChecked(True)
        clean_chk = QCheckBox("Clean replace (remove extra files currently in target folder)")
        clean_chk.setChecked(False)
        lay.addWidget(safety_chk)
        lay.addWidget(clean_chk)
        lay.addStretch(1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(dlg.reject)
        ok = QPushButton("Restore Saves")
        ok.setProperty("primary", True)
        ok.clicked.connect(dlg.accept)
        btns.addWidget(cancel)
        btns.addWidget(ok)
        lay.addLayout(btns)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._run_restore(rec, clean_chk.isChecked(), safety_chk.isChecked(), override)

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
                self._restore_finished.emit(res, None)
            except Exception as exc:
                self._restore_finished.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_restore_done(self, res: OperationResult | None, err: Exception | None):
        self._busy = False
        if err:
            QMessageBox.critical(self, "Restore Failed", str(err))
            return
        self._refresh_backups()
        self._win.invalidate_game(self._game)

        lines = [
            f"Restored {res.files_copied:,} file(s) ({format_bytes(res.bytes_copied)}).",
            f"Destination: {pretty_path(res.destination)}",
        ]
        if res.safety_backup:
            lines.append(f"Safety backup saved as: {res.safety_backup.id}")
        if res.warnings:
            lines.append("\nWarnings:\n• " + "\n• ".join(res.warnings[:5]))

        box = QMessageBox(self)
        box.setWindowTitle("Restore Complete")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText("\n".join(lines))
        open_btn = box.addButton("Open Save Folder", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Done", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == open_btn:
            self._win.open_folder(res.destination)

    def _confirm_delete(self, rec: BackupRecord):
        ans = QMessageBox.question(
            self,
            "Delete Backup?",
            f"Permanently delete {rec.id} ({format_bytes(rec.archive_size)})?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            self._win.backups.delete_backup(rec)
            self._refresh_backups()
            self._win.toast("Backup deleted")
        except SaveOperationError as exc:
            QMessageBox.critical(self, "Delete Failed", str(exc))

    def _on_open_backup_dir(self):
        path = self._win.config.effective_backup_dir
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            QMessageBox.critical(self, "Cannot Open Backup Folder", str(exc))
            return
        self._win.open_folder(path)

    def _on_change_backup_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Backup Storage Folder")
        if not folder:
            return
        self._win.set_backup_dir(folder)
        self._dir_lbl.setText(pretty_path(self._win.config.effective_backup_dir))
        self._refresh_backups()

    # ---- Google Drive cloud backup helpers ----
    def _open_gdrive_setup(self):
        GoogleDriveDialog(self._win).exec()
        self._refresh_backups()
        self._refresh_cloud_backups()

    def _refresh_cloud_backups(self):
        _clear_layout(self._cloud_box)
        if not self._win.gdrive.is_signed_in:
            self._cloud_ref_btn.setVisible(False)
            lbl = QLabel("Google Drive not connected. Click Google Drive Setup to link an account.")
            lbl.setProperty("dim", True)
            lbl.setWordWrap(True)
            self._cloud_box.addWidget(lbl)
            return

        self._cloud_ref_btn.setVisible(True)
        loading = QLabel("Loading Google Drive backups...")
        loading.setProperty("dim", True)
        self._cloud_box.addWidget(loading)

        def worker():
            try:
                recs = self._win.gdrive.list_backups(self._game)
                self._cloud_listed.emit(recs, None)
            except Exception as exc:
                self._cloud_listed.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_cloud_listed(self, recs: list[CloudBackupRecord] | None, err: Exception | None):
        _clear_layout(self._cloud_box)
        if err:
            lbl = QLabel(f"Could not load Google Drive backups: {err}")
            lbl.setProperty("dim", True)
            lbl.setWordWrap(True)
            self._cloud_box.addWidget(lbl)
            return
        if not recs:
            acct = self._win.gdrive.user_email or "connected account"
            lbl = QLabel(f"No cloud backups for this game yet (signed in as {acct}).")
            lbl.setProperty("dim", True)
            lbl.setWordWrap(True)
            self._cloud_box.addWidget(lbl)
            return

        for crec in recs:
            row_frame = QFrame()
            row_frame.setStyleSheet("QFrame { background-color: #1c1e26; border: 1px solid #2e3140; border-radius: 8px; }")
            row = QHBoxLayout(row_frame)
            row.setContentsMargins(12, 10, 12, 10)
            row.setSpacing(8)

            info = QVBoxLayout()
            t_parts = [format_timestamp(crec.created_at) if crec.created_at else crec.name]
            if crec.note:
                t_parts.append(crec.note)
            t_lbl = QLabel(" - ".join(t_parts))
            t_lbl.setStyleSheet("font-weight: 600; border: none; background: transparent;")
            info.addWidget(t_lbl)

            s_parts = [f"{format_bytes(crec.size)} zipped"]
            if crec.total_files:
                s_parts.insert(0, f"{crec.total_files:,} file{'s' if crec.total_files != 1 else ''}")
            sub = QLabel(" · ".join(s_parts))
            sub.setProperty("dim", True)
            sub.setStyleSheet("border: none; background: transparent;")
            info.addWidget(sub)
            row.addLayout(info, 1)

            rst = QPushButton("Restore")
            rst.setProperty("primary", True)
            rst.clicked.connect(lambda _c=False, r=crec: self._download_cloud(r, then_restore=True))
            row.addWidget(rst)

            push_btn = QPushButton("Push to Device")
            push_btn.setToolTip("Push this cloud backup to a Steam Deck or remote PC")
            push_btn.clicked.connect(
                lambda _c=False, r=crec: PushBackupToDeviceDialog(
                    self._win,
                    backup_label=r.note or r.name,
                    cloud_record=r,
                    game_hint=self._game,
                ).exec()
            )
            row.addWidget(push_btn)

            dl = QPushButton("Download")
            dl.clicked.connect(lambda _c=False, r=crec: self._download_cloud(r, then_restore=False))
            row.addWidget(dl)

            dlt = QPushButton("Delete")
            dlt.setProperty("danger", True)
            dlt.clicked.connect(lambda _c=False, r=crec: self._confirm_delete_cloud(r))
            row.addWidget(dlt)

            self._cloud_box.addWidget(row_frame)

    def _upload_to_drive(self, rec: BackupRecord, silent_start: bool = False):
        if not silent_start:
            self._win.toast(f"Uploading {rec.id} to Google Drive...")

        def worker():
            try:
                crec = self._win.gdrive.upload_backup(rec)
                self._cloud_uploaded.emit(crec, None)
            except Exception as exc:
                self._cloud_uploaded.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_upload_done(self, crec: CloudBackupRecord | None, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Google Drive Upload Failed", str(err))
            return
        self._win.toast(f"Uploaded {crec.name} to Google Drive")
        self._refresh_cloud_backups()

    def _download_cloud(self, crec: CloudBackupRecord, then_restore: bool):
        self._win.toast(f"Downloading {crec.name} from Google Drive...")

        def worker():
            try:
                local_rec = self._win.gdrive.download_backup(crec, self._win.backups, self._game)
                self._cloud_downloaded.emit(local_rec, then_restore, None)
            except Exception as exc:
                self._cloud_downloaded.emit(None, then_restore, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_download_done(self, local_rec: BackupRecord | None, then_restore: bool, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Google Drive Download Failed", str(err))
            return
        self._refresh_backups()
        if then_restore:
            self._confirm_restore(local_rec)
        else:
            self._win.toast(f"Downloaded {local_rec.id} to local backups")

    def _confirm_delete_cloud(self, crec: CloudBackupRecord):
        ans = QMessageBox.question(
            self,
            "Delete Cloud Backup?",
            f"Permanently delete {crec.name} from Google Drive? (Local backups will not be affected.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        def worker():
            try:
                self._win.gdrive.delete_backup(crec.file_id)
                self._cloud_deleted.emit(None)
            except Exception as exc:
                self._cloud_deleted.emit(exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_delete_cloud_done(self, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Delete Failed", str(err))
            return
        self._win.toast("Deleted cloud backup from Google Drive")
        self._refresh_cloud_backups()


# --------------------------------------------------- Non-Steam -> Steam Transfer


class TransferDialog(QDialog):
    _transfer_finished = Signal(object, object, object)

    def __init__(
        self,
        window,
        source_game: Game,
        source_report: SaveReport,
        preselected_target: Game | None = None,
    ):
        super().__init__(window)
        self._win = window
        self._source_game = source_game
        self._source_report = source_report
        self._busy = False
        self._custom_dest = ""
        self._target_paths: list[TransferTargetPath] = []
        self._steam_choices: list[tuple[Game, str]] = []

        self.setWindowTitle("Transfer Saves — Non-Steam to Steam")
        self.resize(700, 620)
        self._transfer_finished.connect(self._on_transfer_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        self._source_locs = [l for l in source_report.found if l.folder_exists]
        if not self._source_locs:
            lbl = QLabel("No existing save folders were found for this non-Steam game.")
            lbl.setProperty("dim", True)
            root.addWidget(lbl)
            btn = QPushButton("Close")
            btn.clicked.connect(self.accept)
            root.addWidget(btn)
            return

        # Step 1: Source
        c1 = QFrame()
        c1.setProperty("card", True)
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(14, 12, 14, 12)
        h1 = QLabel(f"1. Source (Non-Steam): {source_game.name}")
        h1.setProperty("heading", True)
        l1.addWidget(h1)
        self._src_combo = QComboBox()
        for loc in self._source_locs:
            self._src_combo.addItem(
                f"{pretty_path(loc.path)}  ({loc.files:,} files · {format_bytes(loc.size)})"
            )
        self._src_combo.currentIndexChanged.connect(lambda _i: self._update_target_paths())
        l1.addWidget(self._src_combo)
        root.addWidget(c1)

        # Step 2: Target Steam Game
        c2 = QFrame()
        c2.setProperty("card", True)
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(14, 12, 14, 12)
        h2 = QLabel("2. Destination (Steam Version)")
        h2.setProperty("heading", True)
        l2.addWidget(h2)

        matches = self._win.transfers.find_matching_steam_games(
            source_game, source_report, self._win._all_games
        )
        matched_ids = {c.game.appid for c in matches}
        for c in matches:
            self._steam_choices.append((c.game, f"★ {c.game.name} (#{c.game.appid}) — {c.reason}"))
        for sg in sorted(
            [g for g in self._win._all_games if g.kind == "steam" and not g.is_tool and g.appid not in matched_ids],
            key=lambda g: g.name.lower(),
        ):
            self._steam_choices.append((sg, f"{sg.name} (#{sg.appid})"))

        if not self._steam_choices:
            l2.addWidget(QLabel("No installed Steam games found. Install the Steam version first."))
            root.addWidget(c2)
            return

        self._tgt_combo = QComboBox()
        for _g, label in self._steam_choices:
            self._tgt_combo.addItem(label)
        if preselected_target:
            for idx, (g, _label) in enumerate(self._steam_choices):
                if g.appid == preselected_target.appid:
                    self._tgt_combo.setCurrentIndex(idx)
                    break
        self._tgt_combo.currentIndexChanged.connect(lambda _i: self._on_target_game_changed())
        l2.addWidget(self._tgt_combo)
        root.addWidget(c2)

        # Step 3: Destination Save Folder
        c3 = QFrame()
        c3.setProperty("card", True)
        l3 = QVBoxLayout(c3)
        l3.setContentsMargins(14, 12, 14, 12)
        l3.setSpacing(8)
        h3 = QLabel("3. Destination Save Folder")
        h3.setProperty("heading", True)
        l3.addWidget(h3)

        self._dst_combo = QComboBox()
        self._dst_combo.currentIndexChanged.connect(lambda _i: self._update_dest_preview())
        l3.addWidget(self._dst_combo)

        path_row = QHBoxLayout()
        self._dst_path_lbl = QLabel("")
        self._dst_path_lbl.setProperty("mono", True)
        self._dst_path_lbl.setWordWrap(True)
        path_row.addWidget(self._dst_path_lbl, 1)
        browse_btn = QPushButton("Browse…")
        browse_btn.clicked.connect(self._on_browse)
        path_row.addWidget(browse_btn)
        l3.addLayout(path_row)

        self._warn_box = QFrame()
        self._warn_box.setProperty("warningCard", True)
        w_lay = QVBoxLayout(self._warn_box)
        w_lay.setContentsMargins(10, 8, 10, 8)
        self._warn_lbl = QLabel("")
        self._warn_lbl.setWordWrap(True)
        w_lay.addWidget(self._warn_lbl)
        self._warn_box.setVisible(False)
        l3.addWidget(self._warn_box)
        root.addWidget(c3)

        # Step 4: Options
        c4 = QFrame()
        c4.setProperty("card", True)
        l4 = QVBoxLayout(c4)
        l4.setContentsMargins(14, 12, 14, 12)
        l4.setSpacing(8)
        h4 = QLabel("4. Safety & Transfer Options")
        h4.setProperty("heading", True)
        l4.addWidget(h4)

        self._safety_chk = QCheckBox("Auto-backup existing Steam saves before transferring (Recommended)")
        self._safety_chk.setChecked(True)
        self._clean_chk = QCheckBox("Clean replace destination folder (off = merge & overwrite matching files)")
        self._clean_chk.setChecked(False)
        l4.addWidget(self._safety_chk)
        l4.addWidget(self._clean_chk)
        root.addWidget(c4)
        root.addStretch(1)

        # Footer buttons
        foot = QHBoxLayout()
        note = QLabel("Your original non-Steam saves are never deleted.")
        note.setProperty("dim", True)
        foot.addWidget(note)
        foot.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        foot.addWidget(cancel_btn)

        self._run_btn = QPushButton("Transfer Saves")
        self._run_btn.setProperty("primary", True)
        self._run_btn.clicked.connect(self._on_transfer_clicked)
        foot.addWidget(self._run_btn)
        root.addLayout(foot)

        self._update_target_paths()

    def _current_source_loc(self) -> SaveLocation | None:
        i = self._src_combo.currentIndex()
        return self._source_locs[i] if 0 <= i < len(self._source_locs) else None

    def _current_target_game(self) -> Game | None:
        i = self._tgt_combo.currentIndex()
        return self._steam_choices[i][0] if 0 <= i < len(self._steam_choices) else None

    def _on_target_game_changed(self):
        self._custom_dest = ""
        self._update_target_paths()

    def _update_target_paths(self):
        src = self._current_source_loc()
        tgt = self._current_target_game()
        if not src or not tgt:
            return
        rep = self._win._reports.get(tgt.uid)
        if rep is None:
            rep = self._win.resolver.resolve(tgt)
            self._win._reports[tgt.uid] = rep
        self._target_paths = self._win.transfers.suggest_target_paths(self._source_game, src, tgt, rep)

        self._dst_combo.blockSignals(True)
        self._dst_combo.clear()
        for tp in self._target_paths:
            status = "exists" if tp.exists else "will create"
            self._dst_combo.addItem(f"{tp.label} ({status})")
        if not self._target_paths:
            self._dst_combo.addItem("Choose a custom folder using Browse…")
        self._dst_combo.setCurrentIndex(0)
        self._dst_combo.blockSignals(False)
        self._update_dest_preview()

    def _selected_dest(self) -> tuple[str, TransferTargetPath | None]:
        if self._custom_dest:
            return self._custom_dest, None
        i = self._dst_combo.currentIndex()
        if 0 <= i < len(self._target_paths):
            tp = self._target_paths[i]
            return tp.path, tp
        return "", None

    def _update_dest_preview(self):
        path, tp = self._selected_dest()
        if path:
            prefix = "(Custom) " if self._custom_dest else ""
            self._dst_path_lbl.setText(prefix + pretty_path(path))
        else:
            self._dst_path_lbl.setText("No destination selected — click Browse…")

        if tp and tp.already_shared:
            self._warn_lbl.setText(
                "Note: On Windows, both versions already point to this exact same folder, "
                "so your saves are already shared here. Pick a different folder (such as Steam Cloud "
                "userdata) if you need to migrate emulator saves."
            )
            self._warn_box.setVisible(True)
        elif tp and tp.requires_prefix:
            self._warn_lbl.setText(
                "Warning: The Steam game's Proton prefix hasn't been initialized yet. "
                "Launch the Steam version once first so Steam creates its prefix."
            )
            self._warn_box.setVisible(True)
        else:
            self._warn_box.setVisible(False)

    def _on_browse(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Destination Save Folder")
        if not folder:
            return
        self._custom_dest = os.path.normpath(folder)
        self._update_dest_preview()

    def _on_transfer_clicked(self):
        if self._busy:
            return
        src = self._current_source_loc()
        tgt = self._current_target_game()
        dest, tp = self._selected_dest()
        if not src or not tgt or not dest:
            QMessageBox.warning(self, "Missing Selection", "Select a source folder, target Steam game, and destination folder.")
            return
        if tp and tp.already_shared:
            QMessageBox.information(
                self,
                "Folder Already Shared",
                "Source and destination point to the exact same folder — both versions already read from it, "
                "so no transfer is needed for this folder.",
            )
            return

        mode = "Clean replace (clears existing destination files)" if self._clean_chk.isChecked() else "Merge & overwrite matching files"
        ans = QMessageBox.question(
            self,
            "Confirm Save Transfer",
            f"Transfer saves from:\n  {self._source_game.name} (Non-Steam)\n  {pretty_path(src.path)}\n\n"
            f"To:\n  {tgt.name} (Steam #{tgt.appid})\n  {pretty_path(dest)}\n\n"
            f"Mode: {mode}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        self._busy = True
        self._run_btn.setEnabled(False)
        self._run_btn.setText("Transferring…")
        clean = self._clean_chk.isChecked()
        safety = self._safety_chk.isChecked()

        def worker():
            try:
                res = self._win.transfers.transfer(
                    source_path=src.path,
                    dest_path=dest,
                    target_game=tgt,
                    clean_replace=clean,
                    create_safety_backup=safety,
                )
                self._transfer_finished.emit(tgt, res, None)
            except Exception as exc:
                self._transfer_finished.emit(tgt, None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_transfer_done(self, tgt: Game, res: OperationResult | None, err: Exception | None):
        self._busy = False
        self._run_btn.setEnabled(True)
        self._run_btn.setText("Transfer Saves")
        if err:
            QMessageBox.critical(self, "Save Transfer Failed", str(err))
            return

        self._win.invalidate_game(tgt)
        lines = [
            f"Copied {res.files_copied:,} file(s) ({format_bytes(res.bytes_copied)}) to {tgt.name}.",
            f"Destination: {pretty_path(res.destination)}",
        ]
        if res.safety_backup:
            lines.append(f"Safety backup of previous Steam saves: {res.safety_backup.id}")
        if res.warnings:
            lines.append("\nWarnings:\n• " + "\n• ".join(res.warnings[:5]))

        box = QMessageBox(self)
        box.setWindowTitle("Save Transfer Complete")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText("\n".join(lines))
        op = box.addButton("Open Steam Save Folder", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Done", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == op:
            self._win.open_folder(res.destination)
        self._win.toast(f"Transferred {res.files_copied:,} file(s) to {tgt.name}")
        self.accept()


# ----------------------------------------------------------------------- About


class AboutDialog(QDialog):
    def __init__(self, parent, icon: QIcon | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"About {APP_NAME}")
        self.setFixedSize(440, 320)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 24, 24, 20)
        lay.setSpacing(10)
        lay.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        if icon and not icon.isNull():
            ic_lbl = QLabel()
            ic_lbl.setPixmap(icon.pixmap(72, 72))
            ic_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(ic_lbl)

        title = QLabel(APP_NAME)
        title.setStyleSheet("font-size: 20px; font-weight: 800; color: #ffffff;")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(title)

        ver = QLabel(f"Version {VERSION} · Windows Edition" if IS_WINDOWS else f"Version {VERSION}")
        ver.setProperty("dim", True)
        ver.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(ver)

        desc = QLabel(
            "Browse installed Steam and non-Steam games across all drives, inspect App IDs, "
            "jump straight to save files, manage verified save backups, and transfer saves "
            "from non-Steam versions to Steam versions."
        )
        desc.setWordWrap(True)
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(desc)

        credit = QLabel(f"Created by {AUTHOR} · MIT License")
        credit.setProperty("dim", True)
        credit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(credit)

        lay.addStretch(1)
        ok = QPushButton("Close")
        ok.setProperty("primary", True)
        ok.clicked.connect(self.accept)
        lay.addWidget(ok, 0, Qt.AlignmentFlag.AlignCenter)


# ------------------------------------------------------- Google Drive Settings


class GoogleDriveDialog(QDialog):
    _signin_finished = Signal(str, object)
    _backups_loaded = Signal(object, object)
    _backup_downloaded = Signal(str, object)
    _backup_deleted = Signal(object)

    def __init__(self, window):
        super().__init__(window)
        self._win = window
        self._busy = False
        self.setWindowTitle("Google Drive Cloud Sync")
        self.resize(680, 660)
        self._signin_finished.connect(self._on_signin_done)
        self._backups_loaded.connect(self._on_backups_loaded)
        self._backup_downloaded.connect(self._on_backup_downloaded)
        self._backup_deleted.connect(self._on_backup_deleted)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        body_lay = QVBoxLayout(body)
        body_lay.setContentsMargins(0, 0, 6, 0)
        body_lay.setSpacing(12)
        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # Account card
        acct = QFrame()
        acct.setProperty("card", True)
        a_lay = QVBoxLayout(acct)
        a_lay.setContentsMargins(16, 14, 16, 14)
        a_lay.setSpacing(8)

        row = QHBoxLayout()
        col = QVBoxLayout()
        self._status_title = QLabel("Not Connected")
        self._status_title.setProperty("heading", True)
        self._status_sub = QLabel("")
        self._status_sub.setProperty("dim", True)
        self._status_sub.setWordWrap(True)
        col.addWidget(self._status_title)
        col.addWidget(self._status_sub)
        row.addLayout(col, 1)

        self._auth_btn = QPushButton("Sign in with Google")
        self._auth_btn.clicked.connect(self._on_auth_clicked)
        row.addWidget(self._auth_btn)
        a_lay.addLayout(row)

        self._auto_chk = QCheckBox("Auto-upload new local save backups to Google Drive")
        self._auto_chk.setChecked(self._win.config.gdrive_auto_upload)
        self._auto_chk.toggled.connect(self._on_auto_toggled)
        a_lay.addWidget(self._auto_chk)
        body_lay.addWidget(acct)

        # Cloud Backup Browser card (all games, even ones not installed locally)
        self._cloud_card = QFrame()
        self._cloud_card.setProperty("card", True)
        cl_lay = QVBoxLayout(self._cloud_card)
        cl_lay.setContentsMargins(16, 14, 16, 14)
        cl_lay.setSpacing(8)

        cl_hdr = QHBoxLayout()
        cl_title = QLabel("Backed Up Saves on Google Drive")
        cl_title.setProperty("heading", True)
        cl_hdr.addWidget(cl_title, 1)
        self._bulk_btn = QPushButton("Bulk Upload Saves...")
        self._bulk_btn.setProperty("primary", True)
        self._bulk_btn.clicked.connect(self._open_bulk_upload)
        cl_hdr.addWidget(self._bulk_btn)
        self._cloud_ref_btn = QPushButton("Refresh")
        self._cloud_ref_btn.clicked.connect(self._refresh_cloud_backups)
        cl_hdr.addWidget(self._cloud_ref_btn)
        cl_lay.addLayout(cl_hdr)

        cl_sub = QLabel(
            "Download any cloud backup to a local folder (even if the game is not installed on this PC) or remove old backups."
        )
        cl_sub.setProperty("dim", True)
        cl_sub.setWordWrap(True)
        cl_lay.addWidget(cl_sub)

        self._cloud_box = QVBoxLayout()
        self._cloud_box.setSpacing(8)
        cl_lay.addLayout(self._cloud_box)
        body_lay.addWidget(self._cloud_card)

        # Credentials card
        cred = QFrame()
        cred.setProperty("card", True)
        c_lay = QVBoxLayout(cred)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(8)

        c_hdr = QHBoxLayout()
        c_t = QLabel("Google OAuth Desktop Credentials")
        c_t.setProperty("heading", True)
        c_hdr.addWidget(c_t, 1)
        imp_btn = QPushButton("Import credentials.json...")
        imp_btn.clicked.connect(self._on_import_json)
        c_hdr.addWidget(imp_btn)
        c_lay.addLayout(c_hdr)

        c_sub = QLabel(
            "Uses the least-privilege drive.file scope so Steam Save Finder only sees backups it creates."
        )
        c_sub.setProperty("dim", True)
        c_sub.setWordWrap(True)
        c_lay.addWidget(c_sub)

        self._cid_edit = QLineEdit(self._win.config.gdrive_client_id)
        self._cid_edit.setPlaceholderText("Google OAuth Client ID")
        self._csec_edit = QLineEdit(self._win.config.gdrive_client_secret)
        self._csec_edit.setPlaceholderText("Client Secret (optional for PKCE)")
        c_lay.addWidget(self._cid_edit)
        c_lay.addWidget(self._csec_edit)

        save_row = QHBoxLayout()
        save_row.addStretch(1)
        save_btn = QPushButton("Save Credentials")
        save_btn.clicked.connect(self._on_save_creds)
        save_row.addWidget(save_btn)
        c_lay.addLayout(save_row)

        guide = QLabel(
            "Quick setup:\n"
            "1. Open console.cloud.google.com and create a project.\n"
            "2. Enable the Google Drive API under APIs & Services > Library.\n"
            "3. Set up OAuth Consent Screen (External, add your email as a Test User).\n"
            "4. Create Credentials > OAuth client ID > Desktop app, download JSON, and click Import above."
        )
        guide.setProperty("dim", True)
        guide.setWordWrap(True)
        c_lay.addWidget(guide)
        body_lay.addWidget(cred)
        body_lay.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self._refresh_status()
        self._refresh_cloud_backups()

    def _refresh_status(self):
        gd = self._win.gdrive
        if gd.is_signed_in:
            email = gd.user_email or "Google account"
            self._status_title.setText("Connected to Google Drive")
            self._status_sub.setText(f"Signed in as {email}")
            self._auth_btn.setText("Sign Out")
            self._auth_btn.setProperty("primary", False)
            self._auth_btn.setProperty("danger", True)
        else:
            self._status_title.setText("Not Connected")
            self._status_sub.setText(
                "Ready to sign in" if gd.is_configured else "Import credentials.json or enter a Client ID first"
            )
            self._auth_btn.setText("Sign in with Google")
            self._auth_btn.setProperty("danger", False)
            self._auth_btn.setProperty("primary", True)
        self._auth_btn.style().unpolish(self._auth_btn)
        self._auth_btn.style().polish(self._auth_btn)

    def _refresh_cloud_backups(self):
        _clear_layout(self._cloud_box)
        if not self._win.gdrive.is_signed_in:
            self._cloud_card.setVisible(False)
            return
        self._cloud_card.setVisible(True)
        self._cloud_ref_btn.setEnabled(False)
        lbl = QLabel("Loading backups from Google Drive...")
        lbl.setProperty("dim", True)
        self._cloud_box.addWidget(lbl)

        def worker():
            try:
                recs = self._win.gdrive.list_backups(None)
                self._backups_loaded.emit(recs, None)
            except Exception as exc:
                self._backups_loaded.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_backups_loaded(self, recs: list[CloudBackupRecord] | None, err: Exception | None):
        self._cloud_ref_btn.setEnabled(True)
        _clear_layout(self._cloud_box)
        if err:
            lbl = QLabel(f"Could not load Google Drive backups: {err}")
            lbl.setProperty("dim", True)
            lbl.setWordWrap(True)
            self._cloud_box.addWidget(lbl)
            return
        if not recs:
            lbl = QLabel("No save backups stored on Google Drive yet.")
            lbl.setProperty("dim", True)
            self._cloud_box.addWidget(lbl)
            return

        for crec in recs:
            rf = QFrame()
            rf.setStyleSheet("QFrame { background-color: #1c1e26; border: 1px solid #2e3140; border-radius: 8px; }")
            row = QHBoxLayout(rf)
            row.setContentsMargins(12, 10, 12, 10)
            row.setSpacing(8)

            info = QVBoxLayout()
            game_title = crec.game_name or crec.name
            if crec.appid:
                game_title = f"{game_title} (#{crec.appid})"
            tl = QLabel(game_title)
            tl.setStyleSheet("font-weight: 600; border: none; background: transparent;")
            tl.setWordWrap(True)
            info.addWidget(tl)

            parts = []
            if crec.created_at:
                parts.append(format_timestamp(crec.created_at))
            if crec.note:
                parts.append(crec.note)
            if crec.total_files:
                parts.append(f"{crec.total_files:,} file{'s' if crec.total_files != 1 else ''}")
            parts.append(f"{format_bytes(crec.size)} zipped")
            sl = QLabel(" · ".join(parts))
            sl.setProperty("dim", True)
            sl.setStyleSheet("border: none; background: transparent;")
            sl.setWordWrap(True)
            info.addWidget(sl)
            row.addLayout(info, 1)

            push_btn = QPushButton("Push to Device")
            push_btn.setToolTip("Push this cloud backup to a Steam Deck or remote PC")
            push_btn.clicked.connect(
                lambda _c=False, r=crec: PushBackupToDeviceDialog(
                    self._win,
                    backup_label=r.note or r.name,
                    cloud_record=r,
                    hint_name=r.game_name or r.name,
                    hint_appid=r.appid,
                ).exec()
            )
            row.addWidget(push_btn)

            dl = QPushButton("Download to Folder...")
            dl.setProperty("primary", True)
            dl.clicked.connect(lambda _c=False, r=crec: self._download_to_folder(r))
            row.addWidget(dl)

            dlt = QPushButton("Delete")
            dlt.setProperty("danger", True)
            dlt.clicked.connect(lambda _c=False, r=crec: self._confirm_delete_cloud(r))
            row.addWidget(dlt)

            self._cloud_box.addWidget(rf)

    def _download_to_folder(self, crec: CloudBackupRecord):
        dest_dir = QFileDialog.getExistingDirectory(self, f"Save {crec.name} to Local Folder")
        if not dest_dir:
            return
        self._win.toast(f"Downloading {crec.name} from Google Drive...")

        def worker():
            try:
                out_path = self._win.gdrive.download_to_dir(crec, dest_dir)
                self._backup_downloaded.emit(out_path, None)
            except Exception as exc:
                self._backup_downloaded.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_backup_downloaded(self, out_path: str, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Download Failed", str(err))
            return
        self._win.toast(f"Saved backup to {pretty_path(out_path)}")
        box = QMessageBox(self)
        box.setWindowTitle("Download Complete")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"Backup saved to:\n{pretty_path(out_path)}")
        op = box.addButton("Open Folder", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Done", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == op:
            self._win.open_folder(os.path.dirname(out_path), out_path)

    def _confirm_delete_cloud(self, crec: CloudBackupRecord):
        ans = QMessageBox.question(
            self,
            "Delete Cloud Backup?",
            f"Permanently delete {crec.name} from Google Drive? Local backups will not be affected.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        def worker():
            try:
                self._win.gdrive.delete_backup(crec.file_id)
                self._backup_deleted.emit(None)
            except Exception as exc:
                self._backup_deleted.emit(exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_backup_deleted(self, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Delete Failed", str(err))
            return
        self._win.toast("Deleted backup from Google Drive")
        self._refresh_cloud_backups()

    def _on_auto_toggled(self, checked: bool):
        self._win.config.gdrive_auto_upload = checked
        self._win.config.save()

    def _on_save_creds(self):
        cid = self._cid_edit.text().strip()
        csec = self._csec_edit.text().strip()
        self._win.config.gdrive_client_id = cid
        self._win.config.gdrive_client_secret = csec
        self._win.config.save()
        self._win.gdrive.configure(cid, csec)
        self._refresh_status()
        self._refresh_cloud_backups()
        self._win.toast("Saved Google Drive credentials")

    def _on_import_json(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Google OAuth credentials.json", "", "JSON Files (*.json);;All Files (*)"
        )
        if not path:
            return
        try:
            cid, csec = parse_credentials_json(path)
        except DriveError as exc:
            QMessageBox.critical(self, "Invalid Credentials File", str(exc))
            return
        self._cid_edit.setText(cid)
        self._csec_edit.setText(csec)
        self._on_save_creds()

    def _on_auth_clicked(self):
        if self._busy:
            return
        if self._win.gdrive.is_signed_in:
            self._win.gdrive.sign_out()
            self._refresh_status()
            self._refresh_cloud_backups()
            self._win.toast("Signed out of Google Drive")
            return

        self._on_save_creds()
        if not self._win.gdrive.is_configured:
            QMessageBox.warning(
                self,
                "Credentials Needed",
                "Import your Google Cloud Desktop credentials.json or enter a Client ID first.",
            )
            return

        self._busy = True
        self._auth_btn.setEnabled(False)
        self._status_sub.setText("Waiting for sign-in in your web browser...")

        def worker():
            try:
                email = self._win.gdrive.sign_in()
                self._signin_finished.emit(email, None)
            except Exception as exc:
                self._signin_finished.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_signin_done(self, email: str, err: Exception | None):
        self._busy = False
        self._auth_btn.setEnabled(True)
        self._refresh_status()
        if err:
            QMessageBox.critical(self, "Google Sign-In Failed", str(err))
            return
        self._win.toast(f"Connected to Google Drive ({email or 'signed in'})")
        self._refresh_cloud_backups()

    def _open_bulk_upload(self):
        BulkCloudUploadDialog(self._win).exec()
        self._refresh_cloud_backups()


class BulkCloudUploadDialog(QDialog):
    _scan_done = Signal(object)
    _step_done = Signal(int, int, str)
    _all_done = Signal(int, int, object, bool)

    def __init__(self, window):
        super().__init__(window)
        self._win = window
        self._busy = False
        self._paused = False
        self._cancel_evt = threading.Event()
        self._resume_evt = threading.Event()
        self._resume_evt.set()
        self._items: list[tuple[Game, list[SaveLocation], QCheckBox, bool]] = []

        self.setWindowTitle("Bulk Upload Saves to Google Drive")
        self.resize(680, 620)
        self._scan_done.connect(self._on_scanned)
        self._step_done.connect(self._on_step)
        self._all_done.connect(self._on_upload_all_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # Controls card
        ctrl = QFrame()
        ctrl.setProperty("card", True)
        cl = QVBoxLayout(ctrl)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)

        t = QLabel("Upload Local Game Saves to Google Drive")
        t.setProperty("heading", True)
        sub = QLabel(
            "Pick all games or only the ones you want. Each selected game is zipped, verified, and uploaded."
        )
        sub.setProperty("dim", True)
        sub.setWordWrap(True)
        cl.addWidget(t)
        cl.addWidget(sub)

        self._note_edit = QLineEdit("Bulk backup")
        self._note_edit.setPlaceholderText("Optional label / note for all uploads...")
        cl.addWidget(self._note_edit)

        sel_row = QHBoxLayout()
        self._sel_lbl = QLabel("Scanning local games for saves...")
        self._sel_lbl.setProperty("dim", True)
        sel_row.addWidget(self._sel_lbl, 1)

        self._btn_all = QPushButton("All")
        self._btn_all.clicked.connect(lambda: self._select_mode("all"))
        self._btn_new = QPushButton("Only New")
        self._btn_new.setToolTip("Select only games that do not have a Google Drive backup yet")
        self._btn_new.clicked.connect(lambda: self._select_mode("new"))
        self._btn_none = QPushButton("None")
        self._btn_none.clicked.connect(lambda: self._select_mode("none"))
        for b in (self._btn_all, self._btn_new, self._btn_none):
            b.setEnabled(False)
            sel_row.addWidget(b)
        cl.addLayout(sel_row)

        self._status_lbl = QLabel("")
        self._status_lbl.setProperty("dim", True)
        self._status_lbl.setVisible(False)
        cl.addWidget(self._status_lbl)

        self._prog = QProgressBar()
        self._prog.setRange(0, 100)
        self._prog.setVisible(False)
        cl.addWidget(self._prog)
        root.addWidget(ctrl)

        # Scrollable game checklist
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        self._list_lay = QVBoxLayout(host)
        self._list_lay.setContentsMargins(0, 0, 4, 0)
        self._list_lay.setSpacing(6)
        scroll.setWidget(host)
        root.addWidget(scroll, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        self._close_btn = QPushButton("Close")
        self._close_btn.clicked.connect(self.accept)
        foot.addWidget(self._close_btn)
        self._pause_btn = QPushButton("Pause")
        self._pause_btn.setVisible(False)
        self._pause_btn.clicked.connect(self._toggle_pause)
        foot.addWidget(self._pause_btn)
        self._cancel_btn = QPushButton("Cancel")
        self._cancel_btn.setProperty("danger", True)
        self._cancel_btn.setVisible(False)
        self._cancel_btn.clicked.connect(lambda: self._cancel_upload())
        foot.addWidget(self._cancel_btn)
        self._upload_btn = QPushButton("Upload Selected")
        self._upload_btn.setProperty("primary", True)
        self._upload_btn.setEnabled(False)
        self._upload_btn.clicked.connect(self._start_upload)
        foot.addWidget(self._upload_btn)
        root.addLayout(foot)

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
            self._scan_done.emit(found)

        threading.Thread(target=worker, daemon=True).start()

    def _on_scanned(self, found: list[tuple[Game, list[SaveLocation], bool]]):
        _clear_layout(self._list_lay)
        self._items.clear()
        if not found:
            self._sel_lbl.setText("No local games with detected save folders were found.")
            lbl = QLabel("No local saves found to upload.")
            lbl.setProperty("dim", True)
            self._list_lay.addWidget(lbl)
            self._list_lay.addStretch(1)
            return

        on_drive_cnt = sum(1 for _g, _l, on_d in found if on_d)
        self._sel_lbl.setText(
            f"Found {len(found)} game(s) with saves ({len(found) - on_drive_cnt} not on Drive yet)"
        )
        for b in (self._btn_all, self._btn_new, self._btn_none):
            b.setEnabled(True)

        for game, locs, on_drive in found:
            total_files = sum(l.files for l in locs)
            total_size = sum(l.size for l in locs)
            rf = QFrame()
            rf.setStyleSheet("QFrame { background-color: #1c1e26; border: 1px solid #2e3140; border-radius: 8px; }")
            row = QHBoxLayout(rf)
            row.setContentsMargins(12, 8, 12, 8)
            chk = QCheckBox(
                f"{game.name} (#{game.appid})\n"
                f"  {total_files:,} file{'s' if total_files != 1 else ''} · {format_bytes(total_size)} · "
                + ("Already on Drive" if on_drive else "Not on Drive yet")
            )
            chk.setChecked(True)
            chk.toggled.connect(lambda _c=False: self._update_count())
            row.addWidget(chk, 1)
            self._list_lay.addWidget(rf)
            self._items.append((game, locs, chk, on_drive))
        self._list_lay.addStretch(1)
        self._update_count()

    def _select_mode(self, mode: str):
        if self._busy:
            return
        for _g, _l, chk, on_drive in self._items:
            if mode == "all":
                chk.setChecked(True)
            elif mode == "new":
                chk.setChecked(not on_drive)
            else:
                chk.setChecked(False)
        self._update_count()

    def _update_count(self):
        n = sum(1 for _g, _l, chk, _d in self._items if chk.isChecked())
        self._upload_btn.setText(f"Upload Selected ({n})" if n else "Upload Selected")
        self._upload_btn.setEnabled(n > 0 and not self._busy)

    def _start_upload(self):
        if self._busy:
            return
        selected = [(g, locs) for g, locs, chk, _d in self._items if chk.isChecked()]
        if not selected:
            return
        note = self._note_edit.text().strip() or "Bulk backup"
        self._busy = True
        self._paused = False
        self._cancel_evt.clear()
        self._resume_evt.set()
        self._upload_btn.setVisible(False)
        self._close_btn.setEnabled(False)
        self._pause_btn.setText("Pause")
        self._pause_btn.setEnabled(True)
        self._pause_btn.setVisible(True)
        self._cancel_btn.setEnabled(True)
        self._cancel_btn.setVisible(True)
        for b in (self._btn_all, self._btn_new, self._btn_none):
            b.setEnabled(False)
        self._status_lbl.setVisible(True)
        self._prog.setVisible(True)
        self._prog.setValue(0)

        def worker():
            ok_count = 0
            errors: list[str] = []
            cancelled = False
            total = len(selected)
            for idx, (game, locs) in enumerate(selected, 1):
                while not self._resume_evt.is_set():
                    if self._cancel_evt.is_set():
                        break
                    self._step_done.emit(idx - 1, total, f"Paused ({idx - 1}/{total} uploaded)")
                    self._resume_evt.wait(timeout=0.25)
                if self._cancel_evt.is_set():
                    cancelled = True
                    break
                self._step_done.emit(idx - 1, total, f"Backing up & uploading {game.name} ({idx}/{total})...")
                try:
                    rec = self._win.backups.create_backup(game, locs, note=note)
                    if self._cancel_evt.is_set():
                        cancelled = True
                        break
                    self._win.gdrive.upload_backup(rec)
                    ok_count += 1
                except Exception as exc:
                    errors.append(f"{game.name}: {exc}")
                self._step_done.emit(idx, total, f"Finished {game.name} ({idx}/{total})")
            self._all_done.emit(ok_count, total, errors, cancelled)

        threading.Thread(target=worker, daemon=True).start()

    def _toggle_pause(self):
        if not self._busy:
            return
        self._paused = not self._paused
        if self._paused:
            self._resume_evt.clear()
            self._pause_btn.setText("Resume")
            self._status_lbl.setText("Pausing after current game...")
        else:
            self._resume_evt.set()
            self._pause_btn.setText("Pause")
            self._status_lbl.setText("Resuming upload...")

    def _cancel_upload(self, silent: bool = False):
        if not self._busy:
            return
        self._cancel_evt.set()
        self._resume_evt.set()
        if not silent:
            self._cancel_btn.setEnabled(False)
            self._pause_btn.setEnabled(False)
            self._status_lbl.setText("Cancelling after current game...")

    def closeEvent(self, event):
        self._cancel_upload(silent=True)
        super().closeEvent(event)

    def _on_step(self, done: int, total: int, status: str):
        self._prog.setValue(int((done / max(total, 1)) * 100))
        self._status_lbl.setText(status)

    def _on_upload_all_done(self, ok_count: int, total: int, errors: list[str], cancelled: bool):
        self._busy = False
        self._paused = False
        self._pause_btn.setVisible(False)
        self._cancel_btn.setVisible(False)
        self._upload_btn.setVisible(True)
        self._close_btn.setEnabled(True)
        for b in (self._btn_all, self._btn_new, self._btn_none):
            b.setEnabled(True)
        self._update_count()

        if cancelled:
            self._status_lbl.setText(f"Cancelled ({ok_count}/{total} uploaded)")
            self._win.toast(f"Bulk upload cancelled ({ok_count}/{total} uploaded)")
        else:
            self._status_lbl.setText(f"Uploaded {ok_count}/{total} game(s) to Google Drive")
            self._win.toast(f"Uploaded {ok_count}/{total} game(s) to Google Drive")

        if not self.isVisible():
            return

        if cancelled:
            body = f"Bulk upload cancelled. Uploaded {ok_count} of {total} selected game(s) before stopping."
            title = "Bulk Upload Cancelled"
        else:
            body = f"Successfully backed up and uploaded {ok_count} of {total} selected game(s) to Google Drive."
            title = "Bulk Upload Complete"
        if errors:
            body += "\n\nSkipped / Failed:\n• " + "\n• ".join(errors[:6])
        QMessageBox.information(self, title, body)
        if not errors and not cancelled:
            self.accept()


# --------------------------------------------------------------- Update Dialog


class UpdateDialog(QDialog):
    _check_finished = Signal(object, object)
    _apply_finished = Signal(str, object)
    _switch_finished = Signal(str, str, object)

    def __init__(self, window, initial_info: UpdateInfo | None = None):
        super().__init__(window)
        self._win = window
        self._info: UpdateInfo | None = initial_info
        self._busy = False

        self.setWindowTitle("Software Updates")
        self.resize(580, 520)
        self._check_finished.connect(self._on_check_done)
        self._apply_finished.connect(self._on_apply_done)
        self._switch_finished.connect(self._on_switch_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        card = QFrame()
        card.setProperty("card", True)
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 14, 16, 14)
        c_lay.setSpacing(8)

        self._title_lbl = QLabel("Ready to check for updates")
        self._title_lbl.setProperty("heading", True)
        self._sub_lbl = QLabel("")
        self._sub_lbl.setProperty("dim", True)
        self._sub_lbl.setWordWrap(True)
        c_lay.addWidget(self._title_lbl)
        c_lay.addWidget(self._sub_lbl)

        btns = QHBoxLayout()
        self._check_btn = QPushButton("Check Now")
        self._check_btn.clicked.connect(self._check_now)
        self._apply_btn = QPushButton("Update & Restart")
        self._apply_btn.setProperty("primary", True)
        self._apply_btn.setVisible(False)
        self._apply_btn.clicked.connect(self._apply_now)
        btns.addWidget(self._check_btn)
        btns.addWidget(self._apply_btn)
        btns.addStretch(1)
        c_lay.addLayout(btns)
        root.addWidget(card)

        self._commits_card = QFrame()
        self._commits_card.setProperty("card", True)
        cm_lay = QVBoxLayout(self._commits_card)
        cm_lay.setContentsMargins(16, 12, 16, 12)
        cm_lay.setSpacing(6)
        cm_h = QLabel("What's New")
        cm_h.setProperty("heading", True)
        self._commits_lbl = QLabel("")
        self._commits_lbl.setWordWrap(True)
        cm_lay.addWidget(cm_h)
        cm_lay.addWidget(self._commits_lbl)
        self._commits_card.setVisible(False)
        root.addWidget(self._commits_card)

        prefs = QFrame()
        prefs.setProperty("card", True)
        p_lay = QVBoxLayout(prefs)
        p_lay.setContentsMargins(16, 12, 16, 12)
        p_lay.setSpacing(8)
        chk_sw = QCheckBox("Check for updates automatically on startup")
        chk_sw.setChecked(self._win.config.auto_check_updates)
        chk_sw.toggled.connect(self._on_toggle_check)
        pull_sw = QCheckBox("Auto-pull git updates when available (clean working tree only)")
        pull_sw.setChecked(self._win.config.auto_pull_updates)
        pull_sw.toggled.connect(self._on_toggle_pull)
        p_lay.addWidget(chk_sw)
        p_lay.addWidget(pull_sw)
        root.addWidget(prefs)

        # OS-aware Update Channel switcher (windows/windows-testing on Windows, main/testing on Linux)
        cur_branch = current_git_branch()
        self._channels = available_channels()
        if cur_branch:
            ch_card = QFrame()
            ch_card.setProperty("card", True)
            ch_lay = QVBoxLayout(ch_card)
            ch_lay.setContentsMargins(16, 12, 16, 12)
            ch_lay.setSpacing(8)
            ch_t = QLabel("Update Channel")
            ch_t.setProperty("heading", True)
            self._ch_sub = QLabel(f"Currently on branch: {cur_branch}")
            self._ch_sub.setProperty("dim", True)
            ch_lay.addWidget(ch_t)
            ch_lay.addWidget(self._ch_sub)

            branch_names = [b for b, _ in self._channels]
            if cur_branch not in branch_names:
                self._channels.append((cur_branch, f"Current ({cur_branch})"))
                branch_names.append(cur_branch)

            ch_row = QHBoxLayout()
            self._ch_combo = QComboBox()
            for _b, lbl in self._channels:
                self._ch_combo.addItem(lbl)
            self._ch_combo.setCurrentIndex(branch_names.index(cur_branch))
            self._switch_btn = QPushButton("Switch Channel")
            self._switch_btn.clicked.connect(self._on_switch_channel)
            ch_row.addWidget(self._ch_combo, 1)
            ch_row.addWidget(self._switch_btn)
            ch_lay.addLayout(ch_row)
            root.addWidget(ch_card)

        root.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        if initial_info is not None:
            self._render_info(initial_info)
        else:
            self._check_now()

    def _on_toggle_check(self, checked: bool):
        self._win.config.auto_check_updates = checked
        self._win.config.save()

    def _on_toggle_pull(self, checked: bool):
        self._win.config.auto_pull_updates = checked
        self._win.config.save()

    def _on_switch_channel(self):
        if self._busy:
            return
        idx = self._ch_combo.currentIndex()
        if not (0 <= idx < len(self._channels)):
            return
        target_branch, target_label = self._channels[idx]
        if target_branch == current_git_branch():
            self._win.toast(f"Already on {target_label}")
            return

        self._busy = True
        self._switch_btn.setEnabled(False)
        self._check_btn.setEnabled(False)
        self._title_lbl.setText(f"Switching to {target_label}...")
        self._sub_lbl.setText("")

        def worker():
            try:
                msg = switch_git_branch(target_branch)
                self._switch_finished.emit(target_branch, msg, None)
            except Exception as exc:
                self._switch_finished.emit(target_branch, "", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_switch_done(self, target_branch: str, msg: str, err: Exception | None):
        self._busy = False
        self._switch_btn.setEnabled(True)
        self._check_btn.setEnabled(True)
        if err:
            QMessageBox.critical(self, "Channel Switch Failed", str(err))
            self._check_now()
            return
        self._ch_sub.setText(f"Currently on branch: {target_branch}")
        ans = QMessageBox.question(
            self,
            "Update Channel Switched",
            f"{msg}\n\nRestart Steam Save Finder now to use the {target_branch} channel?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans == QMessageBox.StandardButton.Yes:
            restart_app()
            self.accept()
            self._win.close()
            QTimer.singleShot(150, QApplication.quit)
        else:
            self._check_now()

    def _check_now(self):
        if self._busy:
            return
        self._busy = True
        self._check_btn.setEnabled(False)
        self._apply_btn.setVisible(False)
        self._title_lbl.setText("Checking for updates...")
        self._sub_lbl.setText("")

        def worker():
            try:
                info = check_for_updates()
                self._check_finished.emit(info, None)
            except Exception as exc:
                self._check_finished.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_check_done(self, info: UpdateInfo | None, err: Exception | None):
        self._busy = False
        self._check_btn.setEnabled(True)
        if err:
            self._title_lbl.setText("Update check failed")
            self._sub_lbl.setText(str(err))
            return
        self._render_info(info)

    def _render_info(self, info: UpdateInfo):
        self._info = info
        if info.available:
            self._title_lbl.setText(f"Update available: {info.latest_version}")
            self._sub_lbl.setText(f"Current: {info.current_version} · {info.summary}")
            if info.mode == "git":
                self._apply_btn.setText("Pull Update & Restart")
            elif getattr(sys, "frozen", False) and info.download_url:
                self._apply_btn.setText("Download & Install Update")
            else:
                self._apply_btn.setText("Open Release Page")
            self._apply_btn.setVisible(True)
        else:
            self._title_lbl.setText("Up to date")
            self._sub_lbl.setText(f"{info.current_version} · {info.summary}")
            self._apply_btn.setVisible(False)

        highlights = info.highlights or info.commits
        if highlights:
            self._commits_lbl.setText("\n".join(f"• {h}" for h in highlights))
            self._commits_card.setVisible(True)
        else:
            self._commits_card.setVisible(False)

    def _apply_now(self):
        if self._busy or not self._info:
            return
        info = self._info
        if info.mode == "release" and not (getattr(sys, "frozen", False) and info.download_url):
            if info.release_url:
                open_uri(info.release_url)
            return

        self._busy = True
        self._apply_btn.setEnabled(False)
        self._check_btn.setEnabled(False)
        self._title_lbl.setText("Applying update...")

        def worker():
            try:
                if info.mode == "git":
                    msg = apply_git_update(info)
                else:
                    msg = apply_windows_exe_update(info)
                self._apply_finished.emit(msg, None)
            except Exception as exc:
                self._apply_finished.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_apply_done(self, msg: str, err: Exception | None):
        self._busy = False
        self._apply_btn.setEnabled(True)
        self._check_btn.setEnabled(True)
        if err:
            QMessageBox.critical(self, "Update Failed", str(err))
            return

        if self._info and self._info.mode == "release" and getattr(sys, "frozen", False):
            QMessageBox.information(self, "Restarting to Update", msg)
            self._win.close()
            QTimer.singleShot(150, QApplication.quit)
            return

        ans = QMessageBox.question(
            self,
            "Update Installed",
            f"{msg}\n\nRestart Steam Save Finder now to use the updated version?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans == QMessageBox.StandardButton.Yes:
            restart_app()
            self.accept()
            self._win.close()
            QTimer.singleShot(150, QApplication.quit)
        else:
            self.accept()


# ------------------------------------------------------------- Remote Devices


class RemoteDevicesDialog(QDialog):
    _scan_done = Signal(object)
    _probe_done = Signal(object, object)
    _pair_done = Signal(object, object)
    _upd_checked = Signal(object, object, object)
    _upd_applied = Signal(object, object, object)

    def __init__(self, window):
        super().__init__(window)
        self._win = window
        self._discovered: list[RemoteDevice] = []
        self.setWindowTitle("Remote Devices & Steam Deck Sync")
        self.resize(650, 610)

        self._scan_done.connect(self._on_scan_done)
        self._probe_done.connect(self._after_probe)
        self._pair_done.connect(self._on_paired)
        self._upd_checked.connect(self._on_remote_update_checked)
        self._upd_applied.connect(self._on_remote_update_applied)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # ---- Discovered & Saved Devices ----
        dev_card = QFrame()
        dev_card.setProperty("card", True)
        d_lay = QVBoxLayout(dev_card)
        d_lay.setContentsMargins(16, 14, 16, 14)
        d_lay.setSpacing(10)

        hdr = QHBoxLayout()
        t = QLabel("Discovered & Saved Devices")
        t.setProperty("heading", True)
        hdr.addWidget(t, 1)
        self._scan_btn = QPushButton("Scan LAN")
        self._scan_btn.clicked.connect(self._scan_lan)
        hdr.addWidget(self._scan_btn)
        d_lay.addLayout(hdr)

        sub = QLabel("Agents running on your Steam Deck or other PCs on this LAN appear automatically.")
        sub.setProperty("dim", True)
        sub.setWordWrap(True)
        d_lay.addWidget(sub)

        self._dev_box = QVBoxLayout()
        self._dev_box.setSpacing(8)
        d_lay.addLayout(self._dev_box)
        root.addWidget(dev_card)

        # ---- Add Manually ----
        man_card = QFrame()
        man_card.setProperty("card", True)
        m_lay = QVBoxLayout(man_card)
        m_lay.setContentsMargins(16, 12, 16, 12)
        m_lay.setSpacing(8)
        mt = QLabel("Add Device Manually (Tailscale / IP)")
        mt.setProperty("heading", True)
        m_lay.addWidget(mt)

        m_row = QHBoxLayout()
        self._host_edit = QLineEdit()
        self._host_edit.setPlaceholderText("Hostname or IP (e.g. steamdeck or 192.168.1.50)")
        self._port_edit = QLineEdit(str(DEFAULT_AGENT_PORT))
        self._port_edit.setFixedWidth(84)
        add_btn = QPushButton("Add & Connect")
        add_btn.setProperty("primary", True)
        add_btn.clicked.connect(self._on_manual_add)
        m_row.addWidget(self._host_edit, 1)
        m_row.addWidget(self._port_edit)
        m_row.addWidget(add_btn)
        m_lay.addLayout(m_row)
        root.addWidget(man_card)

        # ---- Host Agent on This Device ----
        host_card = QFrame()
        host_card.setProperty("card", True)
        h_lay = QVBoxLayout(host_card)
        h_lay.setContentsMargins(16, 12, 16, 12)
        h_lay.setSpacing(8)
        ht = QLabel("Host Agent on This PC")
        ht.setProperty("heading", True)
        h_lay.addWidget(ht)

        self._agent_chk = QCheckBox("Run background agent so Steam Deck or another PC can connect here")
        self._agent_chk.setChecked(bool(self._win.local_agent and self._win.local_agent.is_running))
        self._agent_chk.toggled.connect(self._on_agent_toggled)
        h_lay.addWidget(self._agent_chk)

        self._pin_chk = QCheckBox("Require optional 6-digit pairing PIN (off = open LAN access)")
        self._pin_chk.setChecked(self._win.config.agent_require_pin)
        self._pin_chk.toggled.connect(self._on_pin_toggled)
        h_lay.addWidget(self._pin_chk)

        self._agent_lbl = QLabel("")
        self._agent_lbl.setProperty("mono", True)
        h_lay.addWidget(self._agent_lbl)
        root.addWidget(host_card)
        root.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self._refresh_agent_label()
        self._render_devices()
        self._scan_lan()

    def _refresh_agent_label(self):
        ag = self._win.local_agent
        if ag and ag.is_running:
            ip = _local_ip_hint()
            pin_txt = f"PIN: {ag.pin}" if ag.require_pin else "Open LAN (no PIN)"
            self._agent_lbl.setText(f"Running on {ip}:{ag.bound_port} · {pin_txt}")
        else:
            self._agent_lbl.setText("Agent stopped")

    def _on_agent_toggled(self, checked: bool):
        if checked:
            try:
                self._win.start_local_agent()
            except Exception as exc:
                self._agent_chk.setChecked(False)
                QMessageBox.critical(self, "Could Not Start Agent", str(exc))
                return
        else:
            self._win.stop_local_agent()
        self._refresh_agent_label()

    def _on_pin_toggled(self, checked: bool):
        self._win.config.agent_require_pin = checked
        self._win.config.save()
        if self._win.local_agent and self._win.local_agent.is_running:
            self._win.stop_local_agent()
            self._win.start_local_agent()
            self._refresh_agent_label()

    def _scan_lan(self):
        self._scan_btn.setEnabled(False)
        self._scan_btn.setText("Scanning...")
        ignore_id = self._win.local_agent.device_id if self._win.local_agent else ""

        def worker():
            devs = discover_lan_agents(timeout=1.5, ignore_device_id=ignore_id)
            self._scan_done.emit(devs)

        threading.Thread(target=worker, daemon=True).start()

    def _on_scan_done(self, devs: list[RemoteDevice]):
        self._discovered = devs
        self._scan_btn.setEnabled(True)
        self._scan_btn.setText("Scan LAN")
        self._render_devices()

    def _render_devices(self):
        _clear_layout(self._dev_box)
        saved = self._win.get_saved_devices()
        saved_by_key = {(d.device_id or f"{d.host}:{d.port}"): d for d in saved}

        combined: list[tuple[RemoteDevice, bool, bool]] = []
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
            lbl = QLabel("No remote agents found yet. Start the agent on your Steam Deck and click Scan LAN.")
            lbl.setProperty("dim", True)
            lbl.setWordWrap(True)
            self._dev_box.addWidget(lbl)
            return

        for dev, is_saved, is_online in combined:
            rf = QFrame()
            rf.setStyleSheet("QFrame { background-color: #1c1e26; border: 1px solid #2e3140; border-radius: 8px; }")
            row = QHBoxLayout(rf)
            row.setContentsMargins(12, 10, 12, 10)
            col = QVBoxLayout()
            nl = QLabel(dev.name)
            nl.setStyleSheet("font-weight: 700; border: none; background: transparent;")
            parts = [f"{dev.host}:{dev.port}"]
            if dev.platform:
                parts.append(dev.platform)
            parts.append("Online" if is_online else ("Saved" if is_saved else "Found on LAN"))
            parts.append("PIN required" if dev.pin_required else "No PIN")
            sl = QLabel(" · ".join(parts))
            sl.setProperty("dim", True)
            sl.setStyleSheet("border: none; background: transparent;")
            col.addWidget(nl)
            col.addWidget(sl)
            row.addLayout(col, 1)

            if not is_saved or (dev.pin_required and not dev.token):
                btn = QPushButton("Pair" if dev.pin_required else "Connect")
                btn.setProperty("primary", True)
                btn.clicked.connect(lambda _c=False, d=dev: self._connect_device(d))
                row.addWidget(btn)
            else:
                row.addWidget(_badge("Ready", "success"))
                pz_btn = QPushButton("Push .zip...")
                pz_btn.setToolTip(f"Push a local backup .zip file from this PC to {dev.name}")
                pz_btn.clicked.connect(lambda _c=False, d=dev: self._pick_zip_for_device(d))
                row.addWidget(pz_btn)
                upd_btn = QPushButton("Update")
                upd_btn.setToolTip(f"Check for and install updates on {dev.name}")
                upd_btn.clicked.connect(lambda _c=False, d=dev: self._check_remote_update(d))
                row.addWidget(upd_btn)
                gd_btn = QPushButton("Google Drive")
                gd_btn.setToolTip(f"Configure Google Drive credentials on {dev.name}")
                gd_btn.clicked.connect(lambda _c=False, d=dev: RemoteGDriveDialog(self._win, d).exec())
                row.addWidget(gd_btn)

            if is_saved:
                rm = QPushButton("Remove")
                rm.setProperty("danger", True)
                rm.clicked.connect(lambda _c=False, d=dev: self._remove_device(d))
                row.addWidget(rm)

            self._dev_box.addWidget(rf)

    def _on_manual_add(self):
        host = self._host_edit.text().strip()
        if not host:
            QMessageBox.warning(self, "Hostname Required", "Enter an IP address or hostname.")
            return
        try:
            port = int(self._port_edit.text().strip() or DEFAULT_AGENT_PORT)
        except ValueError:
            QMessageBox.warning(self, "Invalid Port", "Port must be a number (default 8765).")
            return
        dev = RemoteDevice(device_id="", name=host, host=host, port=port, manual=True)
        self._connect_device(dev, probe_first=True)

    def _connect_device(self, dev: RemoteDevice, probe_first: bool = False):
        def worker():
            try:
                if probe_first:
                    RemoteAgentClient(dev).get_info()
                self._probe_done.emit(dev, None)
            except Exception as exc:
                self._probe_done.emit(dev, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _after_probe(self, dev: RemoteDevice, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Could Not Connect", str(err))
            return
        pin = ""
        if dev.pin_required:
            pin, ok = QInputDialog.getText(
                self,
                f"Pairing PIN for {dev.name}",
                "Enter the 6-digit pairing PIN shown by the remote agent:",
            )
            if not ok:
                return
            pin = pin.strip()

        def worker():
            try:
                RemoteAgentClient(dev).pair(pin)
                self._pair_done.emit(dev, None)
            except Exception as exc:
                self._pair_done.emit(dev, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_paired(self, dev: RemoteDevice, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Pairing Failed", str(err))
            return
        self._win.save_remote_device(dev)
        self._host_edit.clear()
        self._render_devices()
        self._win.toast(f"Connected to {dev.name}")

    def _remove_device(self, dev: RemoteDevice):
        self._win.remove_remote_device(dev)
        self._render_devices()
        self._win.toast(f"Removed {dev.name}")

    def _pick_zip_for_device(self, dev: RemoteDevice):
        path, _ = QFileDialog.getOpenFileName(
            self, f"Choose a Backup .zip to Push to {dev.name}", "", "Zip Archives (*.zip);;All Files (*)"
        )
        if not path:
            return
        PushBackupToDeviceDialog(
            self._win,
            backup_label=os.path.basename(path),
            archive_path=path,
            initial_device=dev,
        ).exec()

    def _check_remote_update(self, dev: RemoteDevice):
        self._win.toast(f"Checking for updates on {dev.name}...")

        def worker():
            try:
                info = RemoteAgentClient(dev).check_remote_update()
                self._upd_checked.emit(dev, info, None)
            except Exception as exc:
                self._upd_checked.emit(dev, None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_remote_update_checked(self, dev: RemoteDevice, info: dict | None, err: Exception | None):
        if err:
            QMessageBox.critical(self, f"Could Not Check Updates on {dev.name}", str(err))
            return
        if not info.get("available"):
            ver = info.get("current_version") or "latest"
            branch = info.get("branch") or ""
            QMessageBox.information(
                self,
                "Remote Agent Up to Date",
                f"{dev.name} is already up to date ({ver}" + (f" on {branch}" if branch else "") + ").",
            )
            return

        highlights = info.get("highlights") or []
        lines = [
            f"A new version is available for {dev.name} ({info.get('current_version')} -> {info.get('latest_version')}).",
        ]
        if highlights:
            lines.append("\nWhat's new:\n• " + "\n• ".join(highlights[:6]))
        if info.get("headless"):
            lines.append("\nThe agent will pull the update and restart itself automatically.")

        ans = QMessageBox.question(
            self,
            f"Update {dev.name}?",
            "\n".join(lines),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._apply_remote_update(dev)

    def _apply_remote_update(self, dev: RemoteDevice):
        self._win.toast(f"Updating {dev.name}...")

        def worker():
            try:
                res = RemoteAgentClient(dev).apply_remote_update()
                self._upd_applied.emit(dev, res, None)
            except Exception as exc:
                self._upd_applied.emit(dev, None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_remote_update_applied(self, dev: RemoteDevice, res: dict | None, err: Exception | None):
        if err:
            QMessageBox.critical(self, f"Remote Update Failed on {dev.name}", str(err))
            return
        msg = res.get("message") or f"Updated {dev.name}."
        if res.get("restarting"):
            msg += f"\n\n{dev.name}'s agent is restarting automatically (usually takes ~3-5 seconds)."
        self._win.toast(f"Updated {dev.name}")
        QMessageBox.information(self, f"Updated {dev.name}", msg)


# ------------------------------------------------------- Direct Device Sync


class DeviceSyncDialog(QDialog):
    _games_loaded = Signal(object, object)
    _saves_loaded = Signal(object, object)
    _sync_done = Signal(str, object)
    _rbk_done = Signal(object, object, object)

    def __init__(
        self,
        window,
        local_game: Game,
        local_report: SaveReport,
        initial_device: RemoteDevice | None = None,
        initial_direction: int = 0,
    ):
        super().__init__(window)
        self._win = window
        self._game = local_game
        self._report = local_report
        self._initial_device = initial_device
        self._busy = False
        self._devices: list[RemoteDevice] = []
        self._remote_games: list[tuple[dict, str]] = []
        self._remote_locs: list[dict] = []

        self.setWindowTitle(f"Device Sync - {local_game.name}")
        self.resize(760, 660)
        self._games_loaded.connect(self._on_remote_games)
        self._saves_loaded.connect(self._on_remote_saves)
        self._sync_done.connect(self._on_sync_done)
        self._rbk_done.connect(self._on_remote_backup_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # Device
        c1 = QFrame()
        c1.setProperty("card", True)
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(14, 12, 14, 12)
        h1 = QHBoxLayout()
        t1 = QLabel("1. Remote Device")
        t1.setProperty("heading", True)
        h1.addWidget(t1, 1)
        mgr = QPushButton("Manage Devices...")
        mgr.clicked.connect(self._open_devices)
        h1.addWidget(mgr)
        l1.addLayout(h1)
        self._dev_combo = QComboBox()
        self._dev_combo.currentIndexChanged.connect(lambda _i: self._load_remote_games())
        l1.addWidget(self._dev_combo)
        root.addWidget(c1)

        # Direction & Remote Game
        c2 = QFrame()
        c2.setProperty("card", True)
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(14, 12, 14, 12)
        l2.setSpacing(8)
        t2 = QLabel("2. Direction & Remote Game")
        t2.setProperty("heading", True)
        l2.addWidget(t2)
        self._dir_combo = QComboBox()
        self._dir_combo.addItems(["Push: This PC -> Remote Device", "Pull: Remote Device -> This PC"])
        if initial_direction in (0, 1):
            self._dir_combo.setCurrentIndex(initial_direction)
        self._dir_combo.currentIndexChanged.connect(lambda _i: self._update_btn_label())
        l2.addWidget(self._dir_combo)
        self._rgame_combo = QComboBox()
        self._rgame_combo.currentIndexChanged.connect(lambda _i: self._load_remote_saves())
        l2.addWidget(self._rgame_combo)
        root.addWidget(c2)

        # Folders
        c3 = QFrame()
        c3.setProperty("card", True)
        l3 = QVBoxLayout(c3)
        l3.setContentsMargins(14, 12, 14, 12)
        l3.setSpacing(8)
        t3 = QLabel("3. Save Folders")
        t3.setProperty("heading", True)
        l3.addWidget(t3)

        self._local_locs = [l for l in local_report.found if l.folder_exists] + [
            l for l in local_report.missing if not l.is_config_only
        ]
        self._local_combo = QComboBox()
        for l in self._local_locs:
            short = os.path.basename(l.path.rstrip("\\/")) or l.path
            self._local_combo.addItem(f"{short} ({l.files} files)" if l.folder_exists else f"{short} (will create)")
        if not self._local_locs:
            self._local_combo.addItem("No local save folder detected")
        self._local_combo.currentIndexChanged.connect(lambda _i: self._update_path_previews())
        l3.addWidget(QLabel("Local folder:"))
        l3.addWidget(self._local_combo)

        self._local_path_lbl = QLabel("")
        self._local_path_lbl.setProperty("mono", True)
        self._local_path_lbl.setWordWrap(True)
        self._local_path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        l3.addWidget(self._local_path_lbl)

        self._remote_combo = QComboBox()
        self._remote_combo.currentIndexChanged.connect(lambda _i: self._update_path_previews())
        l3.addWidget(QLabel("Remote folder:"))
        l3.addWidget(self._remote_combo)

        self._remote_path_lbl = QLabel("")
        self._remote_path_lbl.setProperty("mono", True)
        self._remote_path_lbl.setWordWrap(True)
        self._remote_path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        l3.addWidget(self._remote_path_lbl)
        root.addWidget(c3)

        # Safety options
        c4 = QFrame()
        c4.setProperty("card", True)
        l4 = QVBoxLayout(c4)
        l4.setContentsMargins(14, 12, 14, 12)
        l4.setSpacing(6)
        self._safety_chk = QCheckBox("Auto-backup target saves before syncing (Recommended)")
        self._safety_chk.setChecked(True)
        self._clean_chk = QCheckBox("Clean replace destination folder (off = merge & overwrite)")
        self._clean_chk.setChecked(False)
        l4.addWidget(self._safety_chk)
        l4.addWidget(self._clean_chk)
        root.addWidget(c4)
        root.addStretch(1)

        foot = QHBoxLayout()
        self._rbk_btn = QPushButton("Backup Remote")
        self._rbk_btn.clicked.connect(self._backup_remote)
        foot.addWidget(self._rbk_btn)
        foot.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        self._sync_btn = QPushButton("Push Saves")
        self._sync_btn.setProperty("primary", True)
        self._sync_btn.clicked.connect(self._run_sync)
        foot.addWidget(self._sync_btn)
        root.addLayout(foot)

        self._reload_devices()
        self._update_btn_label()
        self._update_path_previews()

    def _open_devices(self):
        RemoteDevicesDialog(self._win).exec()
        self._reload_devices()
        self._update_btn_label()
        self._update_path_previews()

    def _reload_devices(self):
        self._devices = self._win.get_saved_devices()
        self._dev_combo.blockSignals(True)
        self._dev_combo.clear()
        sel_idx = 0
        want_key = (
            (self._initial_device.device_id or f"{self._initial_device.host}:{self._initial_device.port}")
            if self._initial_device
            else ""
        )
        for i, d in enumerate(self._devices):
            self._dev_combo.addItem(f"{d.name} ({d.host}:{d.port})")
            if want_key and (d.device_id or f"{d.host}:{d.port}") == want_key:
                sel_idx = i
        if not self._devices:
            self._dev_combo.addItem("No devices paired - click Manage Devices")
        else:
            self._dev_combo.setCurrentIndex(sel_idx)
        self._dev_combo.blockSignals(False)
        self._load_remote_games()

    def _current_device(self) -> RemoteDevice | None:
        i = self._dev_combo.currentIndex()
        return self._devices[i] if 0 <= i < len(self._devices) else None

    def _load_remote_games(self):
        dev = self._current_device()
        self._remote_games = []
        self._remote_locs = []
        self._rgame_combo.blockSignals(True)
        self._rgame_combo.clear()
        self._remote_combo.clear()
        if not dev:
            self._rgame_combo.addItem("Connect a device first")
            self._rgame_combo.blockSignals(False)
            return
        self._rgame_combo.addItem(f"Loading games from {dev.name}...")
        self._rgame_combo.blockSignals(False)

        def worker():
            try:
                games = RemoteAgentClient(dev).list_games()
                self._games_loaded.emit(games, None)
            except Exception as exc:
                self._games_loaded.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_remote_games(self, games: list[dict] | None, err: Exception | None):
        self._rgame_combo.blockSignals(True)
        self._rgame_combo.clear()
        if err:
            self._rgame_combo.addItem(f"Error: {err}")
            self._rgame_combo.blockSignals(False)
            return
        matched = match_remote_games(self._game, games or [], self._report.detected_steam_id)
        matched_uids = {rg["uid"] for rg, _r in matched}
        choices: list[tuple[dict, str]] = [(rg, f"★ {rg['name']} (#{rg['appid']}) - {r}") for rg, r in matched]
        for rg in sorted([g for g in (games or []) if g["uid"] not in matched_uids], key=lambda x: x["name"].lower()):
            choices.append((rg, f"{rg['name']} (#{rg['appid']})"))
        self._remote_games = choices
        for _g, lbl in choices:
            self._rgame_combo.addItem(lbl)
        if not choices:
            self._rgame_combo.addItem("No games found on remote device")
        self._rgame_combo.blockSignals(False)
        self._load_remote_saves()

    def _current_remote_game(self) -> dict | None:
        i = self._rgame_combo.currentIndex()
        return self._remote_games[i][0] if 0 <= i < len(self._remote_games) else None

    def _load_remote_saves(self):
        dev = self._current_device()
        rg = self._current_remote_game()
        self._remote_locs = []
        self._remote_combo.clear()
        if not dev or not rg:
            return
        self._remote_combo.addItem("Scanning remote saves...")

        def worker():
            try:
                data = RemoteAgentClient(dev).get_saves(rg["kind"], int(rg["appid"]))
                self._saves_loaded.emit(data, None)
            except Exception as exc:
                self._saves_loaded.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_remote_saves(self, data: dict | None, err: Exception | None):
        self._remote_combo.clear()
        if err:
            self._remote_combo.addItem(f"Error: {err}")
            return
        locs = [l for l in (data.get("locations") or []) if not l.get("is_config_only")] or (data.get("locations") or [])
        self._remote_locs = locs
        for l in locs:
            short = os.path.basename(l["path"].rstrip("\\/")) or l["path"]
            lbl = f"{short} ({l.get('files', 0)} files)" if l.get("matched") else f"{short} (will create)"
            self._remote_combo.addItem(lbl)
        if not locs:
            self._remote_combo.addItem("No save folders detected on remote device")
        self._update_path_previews()

    def _update_path_previews(self):
        li = self._local_combo.currentIndex()
        if 0 <= li < len(self._local_locs):
            loc = self._local_locs[li]
            meta = f"{loc.files:,} files · {format_bytes(loc.size)}" if loc.folder_exists else "will be created on pull"
            self._local_path_lbl.setText(f"{pretty_path(loc.path)}  ({meta})")
        else:
            self._local_path_lbl.setText("No local save folder detected")

        ri = self._remote_combo.currentIndex()
        if 0 <= ri < len(self._remote_locs):
            rl = self._remote_locs[ri]
            meta = (
                f"{rl.get('files', 0):,} files · {format_bytes(rl.get('size', 0))}"
                if rl.get("matched")
                else "will be created on push"
            )
            self._remote_path_lbl.setText(f"{rl['path']}  ({meta})")
        else:
            self._remote_path_lbl.setText("No remote save folder selected")

    def _update_btn_label(self):
        self._sync_btn.setText("Push Saves" if self._dir_combo.currentIndex() == 0 else "Pull Saves")

    def _backup_remote(self):
        dev = self._current_device()
        rg = self._current_remote_game()
        if not dev or not rg or self._busy:
            return
        self._busy = True
        self._rbk_btn.setEnabled(False)

        def worker():
            try:
                res = RemoteAgentClient(dev).create_backup(rg["kind"], int(rg["appid"]), note="Triggered remotely")
                self._rbk_done.emit(dev, res, None)
            except Exception as exc:
                self._rbk_done.emit(dev, None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_remote_backup_done(self, dev: RemoteDevice, res: dict | None, err: Exception | None):
        self._busy = False
        self._rbk_btn.setEnabled(True)
        if err:
            QMessageBox.critical(self, "Remote Backup Failed", str(err))
            return
        self._win.toast(f"Backed up {res.get('total_files', 0)} file(s) on {dev.name}")

    def _run_sync(self):
        if self._busy:
            return
        dev = self._current_device()
        rg = self._current_remote_game()
        li = self._local_combo.currentIndex()
        ri = self._remote_combo.currentIndex()
        if not dev or not rg or li >= len(self._local_locs) or ri >= len(self._remote_locs):
            QMessageBox.warning(self, "Missing Selection", "Select a device, remote game, and both save folders.")
            return

        local_loc = self._local_locs[li]
        remote_loc = self._remote_locs[ri]
        is_push = self._dir_combo.currentIndex() == 0
        clean = self._clean_chk.isChecked()
        safety = self._safety_chk.isChecked()

        if is_push and not local_loc.folder_exists:
            QMessageBox.warning(self, "No Local Saves", "Selected local save folder does not exist yet.")
            return
        if not is_push and _is_game_running(self._game):
            QMessageBox.warning(
                self,
                "Game Is Currently Running",
                f"Close {self._game.name} before pulling saves from {dev.name} so the game does not overwrite them.",
            )
            return
        if not is_push and not remote_loc.get("matched"):
            QMessageBox.warning(self, "No Remote Saves", "Selected remote save folder has no files yet.")
            return

        self._busy = True
        self._sync_btn.setEnabled(False)
        self._sync_btn.setText("Syncing...")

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
                self._sync_done.emit(msg, None)
            except Exception as exc:
                self._sync_done.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_sync_done(self, msg: str, err: Exception | None):
        self._busy = False
        self._sync_btn.setEnabled(True)
        self._update_btn_label()
        if err:
            QMessageBox.critical(self, "Device Sync Failed", str(err))
            return
        self._win.invalidate_game(self._game)
        self._win.toast(msg)
        QMessageBox.information(self, "Sync Complete", msg)
        self.accept()


# ------------------------------------------------------- Remote Backups Dialog


class RemoteGDriveDialog(QDialog):
    _status_loaded = Signal(object, object)
    _action_done = Signal(str, object)

    def __init__(self, window, device: RemoteDevice):
        super().__init__(window)
        self._win = window
        self._device = device
        self._busy = False
        self._syncing_chk = False

        self.setWindowTitle(f"Remote Google Drive Setup - {device.name}")
        self.resize(620, 440)
        self._status_loaded.connect(self._on_status_loaded)
        self._action_done.connect(self._on_action_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # Status card
        st_card = QFrame()
        st_card.setProperty("card", True)
        s_lay = QVBoxLayout(st_card)
        s_lay.setContentsMargins(16, 14, 16, 14)
        s_lay.setSpacing(8)

        hdr = QHBoxLayout()
        col = QVBoxLayout()
        self._st_title = QLabel(f"Checking Google Drive on {device.name}...")
        self._st_title.setProperty("heading", True)
        self._st_sub = QLabel("Credentials and login token are saved privately on the remote device.")
        self._st_sub.setProperty("dim", True)
        self._st_sub.setWordWrap(True)
        col.addWidget(self._st_title)
        col.addWidget(self._st_sub)
        hdr.addLayout(col, 1)

        self._signout_btn = QPushButton("Disconnect")
        self._signout_btn.setProperty("danger", True)
        self._signout_btn.setVisible(False)
        self._signout_btn.clicked.connect(self._on_signout)
        hdr.addWidget(self._signout_btn)
        s_lay.addLayout(hdr)

        self._auto_chk = QCheckBox("Auto-upload new remote backups to Google Drive")
        self._auto_chk.setEnabled(False)
        self._auto_chk.toggled.connect(self._on_auto_toggled)
        s_lay.addWidget(self._auto_chk)
        root.addWidget(st_card)

        # Send credentials card
        send_card = QFrame()
        send_card.setProperty("card", True)
        sc_lay = QVBoxLayout(send_card)
        sc_lay.setContentsMargins(16, 14, 16, 14)
        sc_lay.setSpacing(10)

        sc_t = QLabel("Send Google Drive Login to Remote Device")
        sc_t.setProperty("heading", True)
        sc_sub = QLabel(
            "Useful for a headless Steam Deck or remote PC where opening a browser is inconvenient. "
            "You can push this PC's active Google Drive login in one click, or send a credentials.json file."
        )
        sc_sub.setProperty("dim", True)
        sc_sub.setWordWrap(True)
        sc_lay.addWidget(sc_t)
        sc_lay.addWidget(sc_sub)

        btn_row = QHBoxLayout()
        self._push_login_btn = QPushButton("Send This PC's Google Drive Login")
        self._push_login_btn.setProperty("primary", True)
        self._push_login_btn.clicked.connect(self._on_push_local_login)
        btn_row.addWidget(self._push_login_btn)

        self._push_json_btn = QPushButton("Send credentials.json...")
        self._push_json_btn.clicked.connect(self._on_push_json)
        btn_row.addWidget(self._push_json_btn)
        btn_row.addStretch(1)
        sc_lay.addLayout(btn_row)
        root.addWidget(send_card)
        root.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self._refresh_status()

    def _set_busy(self, busy: bool):
        self._busy = busy
        self._push_login_btn.setEnabled(not busy)
        self._push_json_btn.setEnabled(not busy)
        self._signout_btn.setEnabled(not busy)

    def _refresh_status(self):
        self._st_title.setText(f"Checking Google Drive on {self._device.name}...")

        def worker():
            try:
                st = RemoteAgentClient(self._device).get_gdrive_status()
                self._status_loaded.emit(st, None)
            except Exception as exc:
                self._status_loaded.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_status_loaded(self, st: dict | None, err: Exception | None):
        if err:
            self._st_title.setText("Could not reach remote agent")
            self._st_sub.setText(str(err))
            self._signout_btn.setVisible(False)
            self._auto_chk.setEnabled(False)
            return

        signed_in = bool(st.get("signed_in"))
        configured = bool(st.get("configured"))
        email = st.get("user_email") or ""
        auto_up = bool(st.get("auto_upload"))

        if signed_in:
            self._st_title.setText(f"Connected on {self._device.name}")
            self._st_sub.setText(f"Signed in as {email or 'Google account'} (credentials & token stored on device).")
            self._signout_btn.setVisible(True)
        elif configured:
            self._st_title.setText(f"Credentials Saved on {self._device.name} (Not Signed In)")
            self._st_sub.setText("Push this PC's active Google Drive login below to sign the remote device in.")
            self._signout_btn.setVisible(False)
        else:
            self._st_title.setText(f"Google Drive Not Configured on {self._device.name}")
            self._st_sub.setText("Push this PC's login or credentials.json below to set it up remotely.")
            self._signout_btn.setVisible(False)

        self._syncing_chk = True
        self._auto_chk.setChecked(auto_up)
        self._auto_chk.setEnabled(True)
        self._syncing_chk = False

    def _on_push_local_login(self):
        if self._busy:
            return
        bundle = self._win.gdrive.export_auth_bundle()
        if not bundle.get("client_id") and not bundle.get("token"):
            QMessageBox.warning(
                self,
                "Not Configured Locally",
                "Sign in to Google Drive on this PC first (Menu > Google Drive Sync), or send a credentials.json file.",
            )
            return

        self._set_busy(True)

        def worker():
            try:
                RemoteAgentClient(self._device).configure_gdrive(
                    client_id=bundle.get("client_id", ""),
                    client_secret=bundle.get("client_secret", ""),
                    auto_upload=self._auto_chk.isChecked(),
                    token=bundle.get("token"),
                )
                msg = (
                    f"Sent Google Drive login to {self._device.name}"
                    if bundle.get("token")
                    else f"Sent Google Drive credentials to {self._device.name}"
                )
                self._action_done.emit(msg, None)
            except Exception as exc:
                self._action_done.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_push_json(self):
        if self._busy:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Select Google OAuth credentials.json", "", "JSON Files (*.json);;All Files (*)"
        )
        if not path:
            return
        try:
            cid, csec = parse_credentials_json(path)
        except DriveError as exc:
            QMessageBox.critical(self, "Invalid Credentials File", str(exc))
            return

        self._set_busy(True)

        def worker():
            try:
                RemoteAgentClient(self._device).configure_gdrive(
                    client_id=cid,
                    client_secret=csec,
                )
                self._action_done.emit(f"Sent credentials.json to {self._device.name}", None)
            except Exception as exc:
                self._action_done.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_auto_toggled(self, checked: bool):
        if self._syncing_chk or self._busy:
            return

        def worker():
            try:
                RemoteAgentClient(self._device).configure_gdrive(auto_upload=checked)
                self._action_done.emit(
                    f"Updated auto-upload setting on {self._device.name}",
                    None,
                )
            except Exception as exc:
                self._action_done.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_signout(self):
        if self._busy:
            return
        ans = QMessageBox.question(
            self,
            f"Disconnect Google Drive on {self._device.name}?",
            "Remove the saved Google Drive login token from the remote device?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._set_busy(True)

        def worker():
            try:
                RemoteAgentClient(self._device).signout_gdrive()
                self._action_done.emit(f"Disconnected Google Drive on {self._device.name}", None)
            except Exception as exc:
                self._action_done.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_action_done(self, msg: str, err: Exception | None):
        self._set_busy(False)
        if err:
            QMessageBox.critical(self, "Remote Google Drive Error", str(err))
            self._refresh_status()
            return
        self._win.toast(msg)
        self._refresh_status()


class RemoteBackupsDialog(QDialog):
    _listed = Signal(object, object)
    _created = Signal(object, object)
    _restored = Signal(object, object)
    _downloaded = Signal(str, object)
    _deleted = Signal(object)

    def __init__(self, window, remote_game: Game):
        super().__init__(window)
        self._win = window
        self._game = remote_game
        self._device: RemoteDevice = remote_game.remote_device
        self._busy = False

        self.setWindowTitle(f"Remote Backups ({self._device.name}) - {remote_game.name}")
        self.resize(700, 560)
        self._listed.connect(self._on_listed)
        self._created.connect(self._on_created)
        self._restored.connect(self._on_restored)
        self._downloaded.connect(self._on_downloaded)
        self._deleted.connect(self._on_deleted)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # Create backup card
        c1 = QFrame()
        c1.setProperty("card", True)
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(16, 14, 16, 14)
        l1.setSpacing(8)
        t1 = QLabel(f"Create Backup on {self._device.name}")
        t1.setProperty("heading", True)
        l1.addWidget(t1)
        row = QHBoxLayout()
        self._note_edit = QLineEdit()
        self._note_edit.setPlaceholderText("Optional label / note...")
        self._create_btn = QPushButton("Create Remote Backup")
        self._create_btn.setProperty("primary", True)
        self._create_btn.clicked.connect(self._create_backup)
        row.addWidget(self._note_edit, 1)
        row.addWidget(self._create_btn)
        l1.addLayout(row)

        pz_row = QHBoxLayout()
        pz_lbl = QLabel(f"Or send a backup .zip file from this PC directly to {self._device.name}:")
        pz_lbl.setProperty("dim", True)
        pz_lbl.setWordWrap(True)
        pz_btn = QPushButton("Push Local Backup (.zip)...")
        pz_btn.clicked.connect(self._pick_zip_to_push)
        pz_row.addWidget(pz_lbl, 1)
        pz_row.addWidget(pz_btn)
        l1.addLayout(pz_row)
        root.addWidget(c1)

        # Existing remote backups card
        c2 = QFrame()
        c2.setProperty("card", True)
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(16, 14, 16, 14)
        l2.setSpacing(10)
        hdr = QHBoxLayout()
        t2 = QLabel(f"Saved Backups on {self._device.name}")
        t2.setProperty("heading", True)
        hdr.addWidget(t2, 1)
        ref = QPushButton("Refresh")
        ref.clicked.connect(self._refresh)
        hdr.addWidget(ref)
        l2.addLayout(hdr)

        self._list_box = QVBoxLayout()
        self._list_box.setSpacing(8)
        l2.addLayout(self._list_box)
        root.addWidget(c2, 1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        foot.addWidget(close_btn)
        root.addLayout(foot)

        self._refresh()

    def _refresh(self):
        _clear_layout(self._list_box)
        lbl = QLabel(f"Loading backups from {self._device.name}...")
        lbl.setProperty("dim", True)
        self._list_box.addWidget(lbl)

        def worker():
            try:
                recs = RemoteAgentClient(self._device).list_backups(self._game.kind, self._game.appid)
                self._listed.emit(recs, None)
            except Exception as exc:
                self._listed.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_listed(self, recs: list[dict] | None, err: Exception | None):
        _clear_layout(self._list_box)
        if err:
            lbl = QLabel(f"Could not load remote backups: {err}")
            lbl.setProperty("dim", True)
            lbl.setWordWrap(True)
            self._list_box.addWidget(lbl)
            return
        if not recs:
            lbl = QLabel("No backups saved on the remote device yet.")
            lbl.setProperty("dim", True)
            self._list_box.addWidget(lbl)
            return

        for rec in recs:
            rf = QFrame()
            rf.setStyleSheet("QFrame { background-color: #1c1e26; border: 1px solid #2e3140; border-radius: 8px; }")
            row = QHBoxLayout(rf)
            row.setContentsMargins(12, 10, 12, 10)
            col = QVBoxLayout()
            t_parts = [format_timestamp(float(rec.get("created_at") or 0))]
            if rec.get("note"):
                t_parts.append(str(rec["note"]))
            elif rec.get("auto_safety"):
                t_parts.append("Automatic safety backup")
            tl = QLabel(" - ".join(t_parts))
            tl.setStyleSheet("font-weight: 600; border: none; background: transparent;")
            sl = QLabel(
                f"{int(rec.get('total_files') or 0):,} files · "
                f"{format_bytes(int(rec.get('total_size') or 0))} ({format_bytes(int(rec.get('archive_size') or 0))} zipped)"
            )
            sl.setProperty("dim", True)
            sl.setStyleSheet("border: none; background: transparent;")
            col.addWidget(tl)
            col.addWidget(sl)
            row.addLayout(col, 1)

            xfer = QPushButton("Push to Device")
            xfer.setToolTip("Transfer this remote backup to another device (e.g. Steam Deck or remote PC)")
            xfer.clicked.connect(
                lambda _c=False, r=rec: PushBackupToDeviceDialog(
                    self._win,
                    backup_label=r.get("note") or r.get("id") or "Remote backup",
                    remote_source=(self._device, self._game.kind, self._game.appid, r["id"]),
                    game_hint=self._game,
                ).exec()
            )
            row.addWidget(xfer)

            dl = QPushButton("Save to PC...")
            dl.setToolTip("Download this backup .zip to any local folder on this PC")
            dl.clicked.connect(lambda _c=False, r=rec: self._download_to_pc(r))
            row.addWidget(dl)

            rst = QPushButton("Restore")
            rst.setProperty("primary", True)
            rst.clicked.connect(lambda _c=False, r=rec: self._confirm_restore(r))
            row.addWidget(rst)

            dlt = QPushButton("Delete")
            dlt.setProperty("danger", True)
            dlt.clicked.connect(lambda _c=False, r=rec: self._confirm_delete(r))
            row.addWidget(dlt)
            self._list_box.addWidget(rf)

    def _download_to_pc(self, rec: dict):
        if self._busy:
            return
        dest_dir = QFileDialog.getExistingDirectory(self, f"Save {rec.get('id', 'backup')} to Local Folder")
        if not dest_dir:
            return
        self._win.toast(f"Downloading backup from {self._device.name}...")

        def worker():
            try:
                out_path = RemoteAgentClient(self._device).download_backup_to_dir(
                    self._game.kind, self._game.appid, rec["id"], dest_dir
                )
                self._downloaded.emit(out_path, None)
            except Exception as exc:
                self._downloaded.emit("", exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_downloaded(self, out_path: str, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Download Failed", str(err))
            return
        self._win.toast(f"Saved backup to {pretty_path(out_path)}")
        box = QMessageBox(self)
        box.setWindowTitle("Download Complete")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"Backup saved to:\n{pretty_path(out_path)}")
        op = box.addButton("Open Folder", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Done", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == op:
            self._win.open_folder(os.path.dirname(out_path), out_path)

    def _pick_zip_to_push(self):
        path, _ = QFileDialog.getOpenFileName(
            self, f"Choose a Backup .zip to Push to {self._device.name}", "", "Zip Archives (*.zip);;All Files (*)"
        )
        if not path:
            return
        PushBackupToDeviceDialog(
            self._win,
            backup_label=os.path.basename(path),
            archive_path=path,
            game_hint=self._game,
            initial_device=self._device,
        ).exec()

    def _create_backup(self):
        if self._busy:
            return
        self._busy = True
        self._create_btn.setEnabled(False)
        note = self._note_edit.text().strip()

        def worker():
            try:
                res = RemoteAgentClient(self._device).create_backup(self._game.kind, self._game.appid, note=note)
                self._created.emit(res, None)
            except Exception as exc:
                self._created.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_created(self, res: dict | None, err: Exception | None):
        self._busy = False
        self._create_btn.setEnabled(True)
        if err:
            QMessageBox.critical(self, "Remote Backup Failed", str(err))
            return
        self._note_edit.clear()
        self._win.toast(f"Backed up {res.get('total_files', 0)} file(s) on {self._device.name}")
        self._refresh()

    def _confirm_restore(self, rec: dict):
        if self._busy:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Restore Backup on {self._device.name}?")
        dlg.resize(480, 210)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 18, 18, 18)
        msg = QLabel(f"Restore {rec.get('total_files', 0)} file(s) from {rec.get('id')} onto {self._device.name}?")
        msg.setWordWrap(True)
        lay.addWidget(msg)
        safety_chk = QCheckBox("Create automatic safety backup on remote device first")
        safety_chk.setChecked(True)
        clean_chk = QCheckBox("Clean replace destination folder")
        clean_chk.setChecked(False)
        lay.addWidget(safety_chk)
        lay.addWidget(clean_chk)
        lay.addStretch(1)
        btns = QHBoxLayout()
        btns.addStretch(1)
        c_btn = QPushButton("Cancel")
        c_btn.clicked.connect(dlg.reject)
        ok_btn = QPushButton("Restore")
        ok_btn.setProperty("primary", True)
        ok_btn.clicked.connect(dlg.accept)
        btns.addWidget(c_btn)
        btns.addWidget(ok_btn)
        lay.addLayout(btns)

        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._busy = True

            def worker():
                try:
                    res = RemoteAgentClient(self._device).restore_backup(
                        self._game.kind,
                        self._game.appid,
                        rec["id"],
                        clean_replace=clean_chk.isChecked(),
                        safety_backup=safety_chk.isChecked(),
                    )
                    self._restored.emit(res, None)
                except Exception as exc:
                    self._restored.emit(None, exc)

            threading.Thread(target=worker, daemon=True).start()

    def _on_restored(self, res: dict | None, err: Exception | None):
        self._busy = False
        if err:
            QMessageBox.critical(self, "Remote Restore Failed", str(err))
            return
        self._refresh()
        msg = f"Restored {res.get('files_copied', 0)} file(s) on {self._device.name}."
        if res.get("safety_backup"):
            msg += f"\nSafety backup: {res['safety_backup']}"
        self._win.toast(msg.splitlines()[0])
        QMessageBox.information(self, "Remote Restore Complete", msg)

    def _confirm_delete(self, rec: dict):
        if self._busy:
            return
        ans = QMessageBox.question(
            self,
            f"Delete Backup on {self._device.name}?",
            f"Permanently delete {rec.get('id')} ({format_bytes(int(rec.get('archive_size') or 0))}) from {self._device.name}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._busy = True

        def worker():
            try:
                RemoteAgentClient(self._device).delete_backup(self._game.kind, self._game.appid, rec["id"])
                self._deleted.emit(None)
            except Exception as exc:
                self._deleted.emit(exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_deleted(self, err: Exception | None):
        self._busy = False
        if err:
            QMessageBox.critical(self, "Delete Remote Backup Failed", str(err))
            return
        self._win.toast(f"Deleted backup from {self._device.name}")
        self._refresh()


# ------------------------------------------- Push Backup Archive to Device


class PushBackupToDeviceDialog(QDialog):
    _games_loaded = Signal(object, object)
    _saves_loaded = Signal(object, object)
    _push_done = Signal(object, object, object, object)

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
        super().__init__(window)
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

        self.setWindowTitle("Push Backup to Remote Device")
        self.resize(680, 560)
        self._games_loaded.connect(self._on_remote_games)
        self._saves_loaded.connect(self._on_remote_saves)
        self._push_done.connect(self._on_push_done)

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        # Source backup summary
        src_card = QFrame()
        src_card.setProperty("card", True)
        sl = QVBoxLayout(src_card)
        sl.setContentsMargins(14, 12, 14, 12)
        st = QLabel(backup_label)
        st.setProperty("heading", True)
        if cloud_record:
            src_kind = "Google Drive cloud backup"
        elif remote_source:
            src_kind = f"Backup from {remote_source[0].name}"
        else:
            src_kind = "Local backup archive"
        ss = QLabel(src_kind + (f" · {self._hint_name}" if self._hint_name else ""))
        ss.setProperty("dim", True)
        sl.addWidget(st)
        sl.addWidget(ss)
        root.addWidget(src_card)

        # 1. Target Device
        c1 = QFrame()
        c1.setProperty("card", True)
        l1 = QVBoxLayout(c1)
        l1.setContentsMargins(14, 12, 14, 12)
        h1 = QHBoxLayout()
        t1 = QLabel("1. Target Device")
        t1.setProperty("heading", True)
        h1.addWidget(t1, 1)
        mgr = QPushButton("Manage Devices...")
        mgr.clicked.connect(self._open_devices)
        h1.addWidget(mgr)
        l1.addLayout(h1)
        self._dev_combo = QComboBox()
        self._dev_combo.currentIndexChanged.connect(lambda _i: self._load_remote_games())
        l1.addWidget(self._dev_combo)
        root.addWidget(c1)

        # 2. Target Game & Save Folder
        c2 = QFrame()
        c2.setProperty("card", True)
        l2 = QVBoxLayout(c2)
        l2.setContentsMargins(14, 12, 14, 12)
        l2.setSpacing(8)
        t2 = QLabel("2. Target Game & Save Folder")
        t2.setProperty("heading", True)
        l2.addWidget(t2)
        self._rgame_combo = QComboBox()
        self._rgame_combo.currentIndexChanged.connect(lambda _i: self._load_remote_saves())
        l2.addWidget(self._rgame_combo)
        self._rloc_combo = QComboBox()
        self._rloc_combo.currentIndexChanged.connect(lambda _i: self._update_path_preview())
        l2.addWidget(self._rloc_combo)
        self._path_lbl = QLabel("")
        self._path_lbl.setProperty("mono", True)
        self._path_lbl.setWordWrap(True)
        self._path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        l2.addWidget(self._path_lbl)
        root.addWidget(c2)

        # 3. Safety options
        c3 = QFrame()
        c3.setProperty("card", True)
        l3 = QVBoxLayout(c3)
        l3.setContentsMargins(14, 12, 14, 12)
        l3.setSpacing(6)
        self._safety_chk = QCheckBox("Auto-backup target saves on remote device first (Recommended)")
        self._safety_chk.setChecked(True)
        self._clean_chk = QCheckBox("Clean replace destination folder (off = merge & overwrite)")
        self._clean_chk.setChecked(False)
        l3.addWidget(self._safety_chk)
        l3.addWidget(self._clean_chk)
        root.addWidget(c3)
        root.addStretch(1)

        foot = QHBoxLayout()
        foot.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        foot.addWidget(cancel)
        self._push_btn = QPushButton("Push Backup")
        self._push_btn.setProperty("primary", True)
        self._push_btn.clicked.connect(self._run_push)
        foot.addWidget(self._push_btn)
        root.addLayout(foot)

        self._reload_devices()

    def _open_devices(self):
        RemoteDevicesDialog(self._win).exec()
        self._reload_devices()

    def _reload_devices(self):
        self._devices = self._win.get_saved_devices()
        self._dev_combo.blockSignals(True)
        self._dev_combo.clear()
        if not self._devices:
            self._dev_combo.addItem("No devices paired - click Manage Devices")
        else:
            sel_idx = 0
            want_key = (
                (self._initial_device.device_id or f"{self._initial_device.host}:{self._initial_device.port}")
                if self._initial_device
                else ""
            )
            for i, d in enumerate(self._devices):
                self._dev_combo.addItem(f"{d.name} ({d.host}:{d.port})")
                if want_key and (d.device_id or f"{d.host}:{d.port}") == want_key:
                    sel_idx = i
            self._dev_combo.setCurrentIndex(sel_idx)
        self._dev_combo.blockSignals(False)
        self._load_remote_games()

    def _current_device(self) -> RemoteDevice | None:
        i = self._dev_combo.currentIndex()
        return self._devices[i] if 0 <= i < len(self._devices) else None

    def _load_remote_games(self):
        dev = self._current_device()
        self._remote_games = []
        self._remote_locs = []
        self._rgame_combo.blockSignals(True)
        self._rgame_combo.clear()
        self._rloc_combo.clear()
        if not dev:
            self._rgame_combo.addItem("Connect a device first")
            self._rgame_combo.blockSignals(False)
            self._update_path_preview()
            return
        self._rgame_combo.addItem(f"Loading games from {dev.name}...")
        self._rgame_combo.blockSignals(False)

        def worker():
            try:
                games = RemoteAgentClient(dev).list_games()
                self._games_loaded.emit(games, None)
            except Exception as exc:
                self._games_loaded.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_remote_games(self, games: list[dict] | None, err: Exception | None):
        self._rgame_combo.blockSignals(True)
        self._rgame_combo.clear()
        if err:
            self._rgame_combo.addItem(f"Error: {err}")
            self._rgame_combo.blockSignals(False)
            return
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
        for _g, lbl in choices:
            self._rgame_combo.addItem(lbl)
        if not choices:
            self._rgame_combo.addItem("No games found on remote device")
        self._rgame_combo.blockSignals(False)
        self._load_remote_saves()

    def _current_remote_game(self) -> dict | None:
        i = self._rgame_combo.currentIndex()
        return self._remote_games[i][0] if 0 <= i < len(self._remote_games) else None

    def _load_remote_saves(self):
        dev = self._current_device()
        rg = self._current_remote_game()
        self._remote_locs = []
        self._rloc_combo.clear()
        if not dev or not rg:
            self._update_path_preview()
            return
        self._rloc_combo.addItem("Scanning remote save folders...")

        def worker():
            try:
                data = RemoteAgentClient(dev).get_saves(rg["kind"], int(rg["appid"]))
                self._saves_loaded.emit(data, None)
            except Exception as exc:
                self._saves_loaded.emit(None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_remote_saves(self, data: dict | None, err: Exception | None):
        self._rloc_combo.clear()
        if err:
            self._rloc_combo.addItem(f"Error: {err}")
            return
        locs = [l for l in (data.get("locations") or []) if not l.get("is_config_only")] or (data.get("locations") or [])
        self._remote_locs = locs
        for l in locs:
            short = os.path.basename(l["path"].rstrip("\\/")) or l["path"]
            lbl = f"{short} ({l.get('files', 0)} files)" if l.get("matched") else f"{short} (will create)"
            self._rloc_combo.addItem(lbl)
        if not locs:
            self._rloc_combo.addItem("No save folders detected on remote device")
        self._update_path_preview()

    def _update_path_preview(self):
        ri = self._rloc_combo.currentIndex()
        if 0 <= ri < len(self._remote_locs):
            rl = self._remote_locs[ri]
            meta = (
                f"{rl.get('files', 0):,} files · {format_bytes(rl.get('size', 0))}"
                if rl.get("matched")
                else "will be created on push"
            )
            self._path_lbl.setText(f"{rl['path']}  ({meta})")
        else:
            self._path_lbl.setText("No remote save folder selected")

    def _run_push(self):
        if self._busy:
            return
        dev = self._current_device()
        rg = self._current_remote_game()
        ri = self._rloc_combo.currentIndex()
        if not dev or not rg or ri >= len(self._remote_locs):
            QMessageBox.warning(self, "Missing Selection", "Select a target device, remote game, and save folder.")
            return
        rl = self._remote_locs[ri]
        clean = self._clean_chk.isChecked()
        safety = self._safety_chk.isChecked()

        self._busy = True
        self._push_btn.setEnabled(False)
        self._push_btn.setText("Pushing...")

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
                self._push_done.emit(dev, rg, res, None)
            except Exception as exc:
                self._push_done.emit(dev, rg, None, exc)
            finally:
                if tmp_dl_dir:
                    shutil.rmtree(tmp_dl_dir, ignore_errors=True)

        threading.Thread(target=worker, daemon=True).start()

    def _on_push_done(self, dev: RemoteDevice, rg: dict, res: dict | None, err: Exception | None):
        self._busy = False
        self._push_btn.setEnabled(True)
        self._push_btn.setText("Push Backup")
        if err:
            QMessageBox.critical(self, "Push Backup Failed", str(err))
            return
        msg = (
            f"Pushed {res.get('files_copied', 0):,} file(s) ({format_bytes(res.get('bytes_copied', 0))}) "
            f"to {rg['name']} on {dev.name}."
        )
        if res.get("safety_backup"):
            msg += f"\nSafety backup on {dev.name}: {res['safety_backup']}"
        self._win.toast(msg.splitlines()[0])
        QMessageBox.information(self, "Backup Pushed to Device", msg)
        self.accept()
