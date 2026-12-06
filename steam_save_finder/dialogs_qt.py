"""PySide6 dialogs for Drives & Libraries, Backup & Restore, Non-Steam -> Steam Transfer, and About."""

from __future__ import annotations

import os
import threading

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME, AUTHOR, VERSION
from .backup import (
    BackupRecord,
    OperationResult,
    SaveOperationError,
    TransferTargetPath,
)
from .desktop import format_bytes, format_timestamp, pretty_path
from .platform_win import IS_WINDOWS, system_drive_root
from .saves import SOURCE_LABELS, SaveLocation, SaveReport
from .steam import Game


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

    def _confirm_restore(self, rec: BackupRecord):
        if self._busy:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Restore Save Backup?")
        dlg.resize(520, 260)
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(10)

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
            self._run_restore(rec, clean_chk.isChecked(), safety_chk.isChecked())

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
