"""Modern PySide6 (Qt 6) desktop UI for Steam Save Finder (Windows-native & cross-platform)."""

from __future__ import annotations

import os
import sys
from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence, QLinearGradient, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from . import APP_NAME, VERSION
from .agent import AgentServer
from .backup import BackupManager, SaveTransferManager
from .config import Config
from .desktop import format_bytes, format_timestamp, open_in_file_manager, open_uri, pretty_path
from .dialogs_qt import (
    AboutDialog,
    BackupRestoreDialog,
    DeviceSyncDialog,
    GoogleDriveDialog,
    LibrariesDialog,
    RemoteBackupsDialog,
    RemoteDevicesDialog,
    TransferDialog,
    UpdateDialog,
)
from .gdrive import GoogleDriveClient
from .manifest import Manifest
from .platform_win import IS_WINDOWS, system_drive_root
from .remote import RemoteAgentClient, RemoteDevice, game_from_remote_dict, report_from_remote_dict
from .saves import SOURCE_LABELS, SaveLocation, SaveReport, SaveResolver
from .steam import Game, SteamScanner
from .theme_qt import GRADIENT_COLORS, STYLESHEET
from .updater import UpdateInfo, apply_git_update, check_for_updates


def _monogram(name: str) -> str:
    words = [w for w in name.replace("_", " ").replace("-", " ").split() if w and w[0].isalnum()]
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    cleaned = "".join(c for c in name if c.isalnum())
    return (cleaned[:2] or "?").upper()


def _drive_short(game: Game) -> str:
    if not game.library or not game.library.mount:
        return ""
    mp = game.library.mount
    if mp.upper() == system_drive_root().upper():
        return ""
    if IS_WINDOWS:
        return mp.rstrip("\\")
    return os.path.basename(mp.rstrip("/")) or mp


def _badge(text: str, kind: str = "neutral") -> QLabel:
    lbl = QLabel(text)
    lbl.setProperty("badge", kind)
    lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    return lbl


def _clear_layout(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.deleteLater()
        elif item.layout() is not None:
            _clear_layout(item.layout())


def _asset_path(*parts: str) -> str:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = sys._MEIPASS
    else:
        base = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    return os.path.join(base, *parts)


def _load_app_icon() -> QIcon:
    for rel in (
        ("assets", "steam-save-finder.ico"),
        ("assets", "icons", "hicolor", "256x256", "apps", "io.github.steamsavefinder.SteamSaveFinder.png"),
        ("assets", "io.github.steamsavefinder.SteamSaveFinder.svg"),
    ):
        p = _asset_path(*rel)
        if os.path.isfile(p):
            ic = QIcon(p)
            if not ic.isNull():
                return ic
    return QIcon()


def _make_placeholder_pixmap(game: Game, width: int, height: int, draw_text: bool = True) -> QPixmap:
    pm = QPixmap(width, height)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    c1, c2 = GRADIENT_COLORS[game.appid % len(GRADIENT_COLORS)]
    grad = QLinearGradient(0, 0, width, height)
    grad.setColorAt(0.0, QColor(c1))
    grad.setColorAt(1.0, QColor(c2))
    p.setBrush(grad)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawRoundedRect(0, 0, width, height, 8, 8)
    if draw_text:
        p.setPen(QColor("#ffffff"))
        font = p.font()
        font.setBold(True)
        font.setPixelSize(max(14, int(height * 0.4)))
        p.setFont(font)
        p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, _monogram(game.name))
    p.end()
    return pm


def _scaled_cover_pixmap(path: str, width: int, height: int, radius: int = 8) -> QPixmap | None:
    src = QPixmap(path)
    if src.isNull():
        return None
    scaled = src.scaled(
        width,
        height,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = max(0, (scaled.width() - width) // 2)
    y = max(0, (scaled.height() - height) // 2)
    cropped = scaled.copy(x, y, width, height)

    out = QPixmap(width, height)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    from PySide6.QtGui import QPainterPath

    clip = QPainterPath()
    clip.addRoundedRect(0, 0, width, height, radius, radius)
    p.setClipPath(clip)
    p.drawPixmap(0, 0, cropped)
    p.end()
    return out


# ------------------------------------------------------------------ hero widget


class HeroBanner(QFrame):
    """Hero artwork card with dark gradient scrim and game metadata overlay."""

    def __init__(self, game: Game, report: SaveReport | None):
        super().__init__()
        self.setFixedHeight(200)
        self._game = game
        self._bg_pixmap: QPixmap | None = None
        art_path = game.art.get("hero") or game.art.get("header") or ""
        if art_path and os.path.isfile(art_path):
            pm = QPixmap(art_path)
            if not pm.isNull():
                self._bg_pixmap = pm

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 18, 22, 18)
        lay.setSpacing(6)
        lay.addStretch(1)

        badges = QHBoxLayout()
        badges.setSpacing(6)
        if game.is_remote:
            badges.addWidget(_badge(f"Remote · {game.remote_device.name}", "remote"))
        badges.addWidget(_badge("Steam" if game.kind == "steam" else "Non-Steam", "steam" if game.kind == "steam" else "nonsteam"))
        if game.runtime == "windows":
            badges.addWidget(_badge("Windows", "windows"))
        elif game.runtime == "proton":
            badges.addWidget(_badge("Proton", "proton"))
        else:
            badges.addWidget(_badge("Native Linux", "native"))
        if game.compat_tool and game.compat_tool != "Windows":
            badges.addWidget(_badge(game.compat_tool, "neutral"))
        drv = _drive_short(game)
        if drv:
            badges.addWidget(_badge(f"Drive {drv}", "neutral"))
        badges.addStretch(1)
        lay.addLayout(badges)

        title = QLabel(game.name)
        title.setWordWrap(True)
        title.setStyleSheet("font-size: 24px; font-weight: 800; color: #ffffff; background: transparent;")
        lay.addWidget(title)

        sub_parts = [f"App ID: {game.appid}"]
        if report and report.detected_steam_id and report.detected_steam_id != game.appid:
            sub_parts.append(f"Detected Steam ID: {report.detected_steam_id}")
        if game.size_on_disk:
            sub_parts.append(format_bytes(game.size_on_disk))
        if game.last_played:
            sub_parts.append(f"Last played {format_timestamp(game.last_played)}")
        sub = QLabel(" · ".join(sub_parts))
        sub.setStyleSheet("font-size: 13px; font-weight: 600; color: rgba(255,255,255,0.86); background: transparent;")
        lay.addWidget(sub)

    def paintEvent(self, event):
        from PySide6.QtGui import QPainterPath

        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        clip = QPainterPath()
        clip.addRoundedRect(0, 0, self.width(), self.height(), 14, 14)
        p.setClipPath(clip)

        if self._bg_pixmap is not None:
            scaled = self._bg_pixmap.scaled(
                self.width(),
                self.height(),
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            x = max(0, (scaled.width() - self.width()) // 2)
            y = max(0, (scaled.height() - self.height()) // 2)
            p.drawPixmap(0, 0, scaled, x, y, self.width(), self.height())
        else:
            c1, c2 = GRADIENT_COLORS[self._game.appid % len(GRADIENT_COLORS)]
            grad = QLinearGradient(0, 0, self.width(), self.height())
            grad.setColorAt(0.0, QColor(c1))
            grad.setColorAt(1.0, QColor(c2))
            p.fillRect(self.rect(), grad)

        # Dark bottom scrim for crisp readability
        scrim = QLinearGradient(0, 0, 0, self.height())
        scrim.setColorAt(0.0, QColor(0, 0, 0, 35))
        scrim.setColorAt(0.45, QColor(0, 0, 0, 90))
        scrim.setColorAt(1.0, QColor(0, 0, 0, 210))
        p.fillRect(self.rect(), scrim)
        p.end()


# ------------------------------------------------------------------ main window


class MainWindow(QMainWindow):
    _scan_done = Signal(object, bool)
    _manifest_progress = Signal(float, str)
    _manifest_done = Signal(bool, bool)
    _detail_resolved = Signal(int, object, object)
    _quick_jump_done = Signal(object, object)
    _import_resolved = Signal(object, object, object)
    _update_found = Signal(object, bool)
    _remote_games_loaded = Signal(object)
    _remote_art_ready = Signal(str, str, str)
    _remote_zip_done = Signal(str, object)

    def __init__(self, app_icon: QIcon):
        super().__init__()
        self._app_icon = app_icon
        self.setWindowTitle(APP_NAME)
        if not app_icon.isNull():
            self.setWindowIcon(app_icon)

        self.config = Config.load()
        self.resize(self.config.window_width, self.config.window_height)

        self.scanner = SteamScanner(extra_libraries=self.config.extra_libraries)
        self.manifest = Manifest()
        self.resolver = SaveResolver(self.scanner, self.manifest)
        self.backups = BackupManager(self.config.effective_backup_dir)
        self.transfers = SaveTransferManager(self.scanner, self.resolver, self.backups)
        self.gdrive = GoogleDriveClient(self.config.gdrive_client_id, self.config.gdrive_client_secret)
        self.local_agent: AgentServer | None = None
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ssf-qt")

        self._all_games: list[Game] = []
        self._remote_games: list[Game] = []
        self._filtered_games: list[Game] = []
        self._reports: dict[str, SaveReport] = {}
        self._thumb_cache: dict[str, QPixmap] = {}
        self._selected: Game | None = None
        self._detail_gen = 0
        self._filter_mode = "all"
        self._device_filter = "all"
        self._device_keys: list[str] = ["all", "local"]
        self._drive_filter = "all"
        self._drive_keys: list[str] = ["all"]
        self._updating_manifest = False

        # Connect thread-safe signals
        self._scan_done.connect(self._on_scan_finished)
        self._manifest_progress.connect(self._on_manifest_progress)
        self._manifest_done.connect(self._on_manifest_done)
        self._detail_resolved.connect(self._on_detail_resolved)
        self._quick_jump_done.connect(self._on_quick_jump_resolved)
        self._import_resolved.connect(self._on_import_resolved)
        self._update_found.connect(self._on_update_found)
        self._remote_games_loaded.connect(self._on_remote_games_loaded)
        self._remote_art_ready.connect(self._on_remote_art_ready)
        self._remote_zip_done.connect(self._on_remote_zip_done)

        self._build_ui()
        self._setup_shortcuts()
        self._initial_load()

    # --------------------------------------------------------------- ui layout
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        outer.addWidget(splitter, 1)

        # ---- Sidebar ----
        sidebar = QWidget()
        sidebar.setObjectName("sidebar")
        sidebar.setMinimumWidth(340)
        sidebar.setMaximumWidth(480)
        sb_lay = QVBoxLayout(sidebar)
        sb_lay.setContentsMargins(12, 12, 12, 8)
        sb_lay.setSpacing(8)

        # Top header bar
        hdr = QHBoxLayout()
        hdr.setSpacing(6)
        if not self._app_icon.isNull():
            ic_lbl = QLabel()
            ic_lbl.setPixmap(self._app_icon.pixmap(24, 24))
            hdr.addWidget(ic_lbl)
        title_lbl = QLabel(APP_NAME)
        title_lbl.setObjectName("appTitle")
        hdr.addWidget(title_lbl, 1)

        ref_btn = QPushButton("↻")
        ref_btn.setProperty("flat", True)
        ref_btn.setToolTip("Rescan games & drives (Ctrl+R)")
        ref_btn.clicked.connect(lambda: self.rescan_all())
        hdr.addWidget(ref_btn)

        drv_btn = QPushButton("Drives")
        drv_btn.setToolTip("Manage Steam libraries & drives (Ctrl+D)")
        drv_btn.clicked.connect(self._open_drives_dialog)
        hdr.addWidget(drv_btn)

        dev_btn = QPushButton("Devices")
        dev_btn.setToolTip("Remote Devices & Steam Deck Sync")
        dev_btn.clicked.connect(self._open_devices_dialog)
        hdr.addWidget(dev_btn)

        cloud_btn = QPushButton("Cloud")
        cloud_btn.setToolTip("Manage Cloud Saves (Google Drive)")
        cloud_btn.clicked.connect(self._open_gdrive_dialog)
        hdr.addWidget(cloud_btn)

        menu_btn = QPushButton("☰")
        menu_btn.setProperty("flat", True)
        menu = QMenu(self)
        self._act_tools = QAction("Show Steam Tools & Runtimes", self)
        self._act_tools.setCheckable(True)
        self._act_tools.setChecked(self.config.show_tools)
        self._act_tools.toggled.connect(self._on_toggle_tools)
        menu.addAction(self._act_tools)

        act_upd = QAction("Update Save Database", self)
        act_upd.triggered.connect(lambda: self.update_manifest(force=True))
        menu.addAction(act_upd)

        act_bk = QAction("Open Backups Folder", self)
        act_bk.triggered.connect(self._open_backups_root)
        menu.addAction(act_bk)

        act_gd = QAction("Google Drive Sync...", self)
        act_gd.triggered.connect(self._open_gdrive_dialog)
        menu.addAction(act_gd)

        act_dev = QAction("Remote Devices & Steam Deck...", self)
        act_dev.triggered.connect(self._open_devices_dialog)
        menu.addAction(act_dev)

        menu.addSeparator()
        act_up = QAction("Check for Updates...", self)
        act_up.triggered.connect(lambda: self._open_update_dialog())
        menu.addAction(act_up)

        act_about = QAction(f"About {APP_NAME}", self)
        act_about.triggered.connect(self._show_about)
        menu.addAction(act_about)

        menu_btn.setMenu(menu)
        hdr.addWidget(menu_btn)
        sb_lay.addLayout(hdr)

        # Search input
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search games, App ID, or drive…")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(lambda _t: self._apply_filters())
        sb_lay.addWidget(self._search)

        # Filter chips
        chips_lay = QHBoxLayout()
        chips_lay.setSpacing(6)
        self._chips: dict[str, QPushButton] = {}
        chip_defs = [("all", "All"), ("steam", "Steam"), ("shortcut", "Non-Steam")]
        if not IS_WINDOWS:
            chip_defs += [("proton", "Proton"), ("native", "Native")]
        for key, label in chip_defs:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setProperty("chip", True)
            btn.setChecked(key == "all")
            btn.clicked.connect(lambda _c=False, k=key: self._on_chip_clicked(k))
            chips_lay.addWidget(btn)
            self._chips[key] = btn
        chips_lay.addStretch(1)
        sb_lay.addLayout(chips_lay)

        # Device dropdown (shown whenever remote devices are paired)
        self._device_dd = QComboBox()
        self._device_dd.addItems(["All Devices", "This PC"])
        self._device_dd.currentIndexChanged.connect(self._on_device_changed)
        self._device_dd.setVisible(bool(self.get_saved_devices()))
        sb_lay.addWidget(self._device_dd)

        # Drive & Sort dropdowns
        ctrl_lay = QHBoxLayout()
        ctrl_lay.setSpacing(6)
        self._drive_dd = QComboBox()
        self._drive_dd.addItem("All Drives")
        self._drive_dd.currentIndexChanged.connect(self._on_drive_changed)
        ctrl_lay.addWidget(self._drive_dd, 1)

        self._sort_keys = ["name", "last_played", "size", "appid"]
        self._sort_dd = QComboBox()
        self._sort_dd.addItems(["Name (A–Z)", "Recently Played", "Largest", "App ID"])
        if self.config.sort_by in self._sort_keys:
            self._sort_dd.setCurrentIndex(self._sort_keys.index(self.config.sort_by))
        self._sort_dd.currentIndexChanged.connect(self._on_sort_changed)
        ctrl_lay.addWidget(self._sort_dd)
        sb_lay.addLayout(ctrl_lay)

        # Game list
        self._list = QListWidget()
        self._list.setObjectName("gameList")
        self._list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self._list.currentRowChanged.connect(self._on_row_selected)
        self._list.itemDoubleClicked.connect(self._on_row_double_clicked)
        sb_lay.addWidget(self._list, 1)

        # Status strip & DB progress
        self._count_lbl = QLabel("Scanning Steam libraries & drives…")
        self._count_lbl.setProperty("dim", True)
        sb_lay.addWidget(self._count_lbl)

        self._db_lbl = QLabel("")
        self._db_lbl.setProperty("dim", True)
        self._db_lbl.setVisible(False)
        self._db_prog = QProgressBar()
        self._db_prog.setRange(0, 100)
        self._db_prog.setVisible(False)
        sb_lay.addWidget(self._db_lbl)
        sb_lay.addWidget(self._db_prog)

        splitter.addWidget(sidebar)

        # ---- Detail Pane ----
        detail_scroll = QScrollArea()
        detail_scroll.setWidgetResizable(True)
        self._detail_host = QWidget()
        self._detail_lay = QVBoxLayout(self._detail_host)
        self._detail_lay.setContentsMargins(24, 20, 24, 32)
        self._detail_lay.setSpacing(16)
        detail_scroll.setWidget(self._detail_host)
        splitter.addWidget(detail_scroll)

        splitter.setSizes([380, 840])
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)

        # Bottom toast bar
        self._toast_lbl = QLabel("")
        self._toast_lbl.setObjectName("toastBar")
        self._toast_lbl.setVisible(False)
        outer.addWidget(self._toast_lbl)
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(lambda: self._toast_lbl.setVisible(False))

        self._render_welcome()

    def _setup_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+F"), self, activated=lambda: self._search.setFocus())
        QShortcut(QKeySequence("Ctrl+K"), self, activated=lambda: self._search.setFocus())
        QShortcut(QKeySequence("Ctrl+R"), self, activated=lambda: self.rescan_all())
        QShortcut(QKeySequence("F5"), self, activated=lambda: self.rescan_all())
        QShortcut(QKeySequence("Ctrl+D"), self, activated=self._open_drives_dialog)

    # --------------------------------------------------------------- scanning
    def _initial_load(self):
        def worker():
            self.manifest.load_cache()
            self.scanner.scan()
            self._scan_done.emit(None, True)

        self._pool.submit(worker)

    def rescan_all(self, on_done=None):
        self._count_lbl.setText("Scanning libraries & drives…")
        self._reports.clear()

        def worker():
            self.scanner = SteamScanner(extra_libraries=self.config.extra_libraries)
            self.scanner.scan()
            self.resolver = SaveResolver(self.scanner, self.manifest)
            self.transfers = SaveTransferManager(self.scanner, self.resolver, self.backups)
            self._scan_done.emit(on_done, False)

        self._pool.submit(worker)

    def _on_scan_finished(self, on_done, check_manifest: bool):
        self._all_games = list(self.scanner.games)
        self._rebuild_device_dropdown()
        self._rebuild_drive_dropdown()
        self._apply_filters()

        if self._selected:
            match = next((g for g in self._all_games if g.uid == self._selected.uid), None)
            if match:
                self._select_game(match, force=True)
            else:
                self._selected = None
                self._render_welcome()
        elif self._filtered_games:
            self._list.setCurrentRow(0)

        if on_done:
            on_done()
        if check_manifest and self.manifest.stale:
            self.update_manifest(force=False)
        if check_manifest and self.config.auto_check_updates:
            self._check_updates_background()
        self._refresh_remote_games()

    def _refresh_remote_games(self):
        devices = self.get_saved_devices()
        if not devices:
            self._remote_games = []
            self._rebuild_device_dropdown()
            self._rebuild_drive_dropdown()
            self._apply_filters()
            return

        def worker():
            fetched: list[Game] = []
            for dev in devices:
                try:
                    for rg in RemoteAgentClient(dev).list_games(include_tools=False):
                        g = game_from_remote_dict(rg, dev)
                        if g.kind == "steam":
                            g.art.update(self.scanner._library_cache_art(g.appid))
                        fetched.append(g)
                except Exception:
                    continue
            self._remote_games_loaded.emit(fetched)

        self._pool.submit(worker)

    def _on_remote_games_loaded(self, games: list[Game]):
        self._remote_games = games
        self._rebuild_device_dropdown()
        self._rebuild_drive_dropdown()
        self._apply_filters()
        # Fetch missing header thumbnails in the background
        for g in games:
            if not g.art.get("header") and g.is_remote:
                slots = getattr(g, "remote_art_slots", []) or []
                slot = "header" if "header" in slots else ("hero" if "hero" in slots else "")
                if slot:
                    self._fetch_remote_art_bg(g, slot)

    def _fetch_remote_art_bg(self, game: Game, slot: str):
        def worker():
            path = RemoteAgentClient(game.remote_device).fetch_art(game.kind, game.appid, slot)
            if path:
                self._remote_art_ready.emit(game.uid, slot, path)

        self._pool.submit(worker)

    def _on_remote_art_ready(self, uid: str, slot: str, path: str):
        target = next((g for g in self._remote_games if g.uid == uid), None)
        if not target:
            return
        target.art[slot] = path
        # Refresh matching row thumbnail if visible
        for idx, g in enumerate(self._filtered_games):
            if g.uid == uid:
                item = self._list.item(idx)
                if item is not None:
                    self._list.setItemWidget(item, self._build_row_widget(g))
                break
        if self._selected and self._selected.uid == uid:
            self._render_detail(target, self._reports.get(uid))

    def _check_updates_background(self):
        def worker():
            try:
                info = check_for_updates()
            except Exception:
                return
            if not info.available:
                return
            if self.config.auto_pull_updates and info.mode == "git":
                try:
                    apply_git_update(info)
                    self._update_found.emit(info, True)
                    return
                except Exception:
                    pass
            self._update_found.emit(info, False)

        self._pool.submit(worker)

    def _on_update_found(self, info: UpdateInfo, auto_pulled: bool):
        if auto_pulled:
            self.toast("Update downloaded! Restart Steam Save Finder to apply it.")
            return
        top = info.highlights[0] if info.highlights else ""
        if top:
            self.toast(f"Update ready: {top} (Menu > Check for Updates)")
        else:
            self.toast(f"Update available ({info.latest_version}) - open Menu > Check for Updates")

    def update_manifest(self, force: bool = False):
        if self._updating_manifest:
            return
        self._updating_manifest = True
        self._db_lbl.setText("Updating save-location database…")
        self._db_lbl.setVisible(True)
        self._db_prog.setValue(5)
        self._db_prog.setVisible(True)

        def worker():
            ok = self.manifest.update(
                progress=lambda frac, txt: self._manifest_progress.emit(frac, txt),
                force=force,
            )
            self._manifest_done.emit(ok, force)

        self._pool.submit(worker)

    def _on_manifest_progress(self, frac: float, text: str):
        self._db_lbl.setText(text)
        self._db_prog.setValue(int(max(0, min(100, frac * 100))))

    def _on_manifest_done(self, ok: bool, user_triggered: bool):
        self._updating_manifest = False
        self._db_lbl.setVisible(False)
        self._db_prog.setVisible(False)
        if ok:
            self._reports.clear()
            if self._selected:
                self._select_game(self._selected, force=True)
            if user_triggered:
                self.toast(f"Save database updated ({len(self.manifest.games):,} games)")
        elif user_triggered and self.manifest.error:
            QMessageBox.warning(self, "Database Update Failed", self.manifest.error)

    # --------------------------------------------------------------- filtering
    @staticmethod
    def _dev_key(dev: RemoteDevice) -> str:
        return dev.device_id or f"{dev.host}:{dev.port}"

    def _rebuild_device_dropdown(self):
        saved = self.get_saved_devices()
        has_remote = bool(saved or self._remote_games)
        self._device_dd.setVisible(has_remote)
        if not has_remote:
            self._device_filter = "all"
            self._device_keys = ["all", "local"]
            return

        local_count = sum(1 for g in self._all_games if self.config.show_tools or not g.is_tool)
        remote_counts: dict[str, int] = {}
        dev_names: dict[str, str] = {}
        for d in saved:
            k = self._dev_key(d)
            dev_names[k] = d.name
            remote_counts[k] = 0
        for g in self._remote_games:
            k = self._dev_key(g.remote_device)
            dev_names.setdefault(k, g.remote_device.name)
            remote_counts[k] = remote_counts.get(k, 0) + 1

        keys = ["all", "local"]
        labels = [
            f"All Devices ({local_count + len(self._remote_games)})",
            f"This PC ({local_count})",
        ]
        for k in sorted(dev_names.keys(), key=lambda dk: dev_names[dk].lower()):
            keys.append(k)
            labels.append(f"{dev_names[k]} ({remote_counts.get(k, 0)})")

        prev = self._device_filter
        self._device_keys = keys
        self._device_dd.blockSignals(True)
        self._device_dd.clear()
        self._device_dd.addItems(labels)
        if prev in keys:
            self._device_dd.setCurrentIndex(keys.index(prev))
        else:
            self._device_filter = "all"
            self._device_dd.setCurrentIndex(0)
        self._device_dd.blockSignals(False)

    def _active_device_games(self) -> list[Game]:
        show_tools = self.config.show_tools
        local_base = [g for g in self._all_games if show_tools or not g.is_tool]
        if self._device_filter == "local":
            return local_base
        if self._device_filter == "all":
            return local_base + list(self._remote_games)
        return [g for g in self._remote_games if self._dev_key(g.remote_device) == self._device_filter]

    def _rebuild_drive_dropdown(self):
        sys_root = system_drive_root().upper()
        mounts: dict[str, int] = {}
        for g in self._active_device_games():
            mp = g.library.mount if g.library and g.library.mount else system_drive_root()
            mounts[mp] = mounts.get(mp, 0) + 1

        keys = ["all"]
        labels = ["All Drives"]
        for mp in sorted(mounts.keys(), key=lambda m: (m.upper() != sys_root, m.upper())):
            keys.append(mp)
            pretty = f"System Drive ({mp})" if mp.upper() == sys_root else f"Drive {mp}"
            labels.append(f"{pretty} ({mounts[mp]})")

        prev = self._drive_filter
        self._drive_keys = keys
        self._drive_dd.blockSignals(True)
        self._drive_dd.clear()
        self._drive_dd.addItems(labels)
        if prev in keys:
            self._drive_dd.setCurrentIndex(keys.index(prev))
        else:
            self._drive_filter = "all"
            self._drive_dd.setCurrentIndex(0)
        self._drive_dd.blockSignals(False)

    def _apply_filters(self):
        q = self._search.text().strip().lower()
        show_tools = self.config.show_tools
        mode = self._filter_mode
        drv = self._drive_filter

        base = self._active_device_games()
        filtered = []
        for g in base:
            if mode == "steam" and g.kind != "steam":
                continue
            if mode == "shortcut" and g.kind != "shortcut":
                continue
            if mode == "proton" and g.runtime != "proton":
                continue
            if mode == "native" and g.runtime != "native":
                continue
            if drv != "all":
                gmp = g.library.mount if g.library and g.library.mount else system_drive_root()
                if gmp.upper() != drv.upper():
                    continue
            if q:
                hay = " ".join(
                    filter(
                        None,
                        [
                            g.name,
                            str(g.appid),
                            str(g.gameid64),
                            g.compat_tool,
                            g.install_dir,
                            g.library.mount if g.library else "",
                            g.category,
                            g.remote_device.name if g.is_remote else "",
                            "remote" if g.is_remote else "",
                        ],
                    )
                ).lower()
                if q not in hay:
                    continue
            filtered.append(g)

        sort_by = self.config.sort_by
        if sort_by == "last_played":
            filtered.sort(key=lambda g: (-g.last_played, g.name.lower()))
        elif sort_by == "size":
            filtered.sort(key=lambda g: (-g.size_on_disk, g.name.lower()))
        elif sort_by == "appid":
            filtered.sort(key=lambda g: (g.appid, g.name.lower()))
        else:
            filtered.sort(key=lambda g: g.name.lower())

        self._filtered_games = filtered
        selected_uid = self._selected.uid if self._selected else None

        self._list.blockSignals(True)
        self._list.clear()
        reselect_row = -1
        for idx, game in enumerate(filtered):
            item = QListWidgetItem()
            item.setSizeHint(QSize(0, 62))
            self._list.addItem(item)
            self._list.setItemWidget(item, self._build_row_widget(game))
            if selected_uid and game.uid == selected_uid:
                reselect_row = idx
        if reselect_row >= 0:
            self._list.setCurrentRow(reselect_row)
        self._list.blockSignals(False)

        drives_count = len({(g.library.mount if g.library and g.library.mount else system_drive_root()).upper() for g in base})
        if len(filtered) == len(base):
            self._count_lbl.setText(
                f"{len(base)} game{'s' if len(base) != 1 else ''} · "
                f"{drives_count} drive{'s' if drives_count != 1 else ''}"
            )
        else:
            self._count_lbl.setText(f"{len(filtered)} of {len(base)} games shown")

    def _build_row_widget(self, game: Game) -> QWidget:
        w = QWidget()
        w.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(10)

        # Thumbnail
        thumb = QLabel()
        thumb.setFixedSize(88, 42)
        art = game.art.get("header") or game.art.get("hero") or game.art.get("portrait") or ""
        pm = None
        if art:
            pm = self._thumb_cache.get(art)
            if pm is None and os.path.isfile(art):
                pm = _scaled_cover_pixmap(art, 88, 42, 7)
                if pm is not None:
                    self._thumb_cache[art] = pm
        if pm is None:
            pm = _make_placeholder_pixmap(game, 88, 42)
        thumb.setPixmap(pm)
        lay.addWidget(thumb)

        # Text column
        col = QVBoxLayout()
        col.setSpacing(3)
        title = QLabel(game.name)
        title.setStyleSheet("font-weight: 700; color: #f2f4fa;")
        col.addWidget(title)

        meta = QHBoxLayout()
        meta.setSpacing(5)
        id_lbl = QLabel(f"#{game.appid}")
        id_lbl.setProperty("dim", True)
        meta.addWidget(id_lbl)
        meta.addWidget(_badge("Steam" if game.kind == "steam" else "Non-Steam", "steam" if game.kind == "steam" else "nonsteam"))
        if game.is_remote:
            meta.addWidget(_badge(f"Remote: {game.remote_device.name}", "remote"))
        else:
            drv = _drive_short(game)
            if drv:
                meta.addWidget(_badge(drv, "neutral"))
        meta.addStretch(1)
        col.addLayout(meta)
        lay.addLayout(col, 1)

        jump = QPushButton("☁" if game.is_remote else "📂")
        jump.setProperty("flat", True)
        jump.setFixedWidth(32)
        jump.setToolTip(
            f"Open remote backups on {game.remote_device.name}" if game.is_remote else "Jump straight to save folder"
        )
        jump.clicked.connect(lambda _c=False, g=game: self._jump_to_game_saves(g))
        lay.addWidget(jump)
        return w

    # --------------------------------------------------------------- events
    def _on_chip_clicked(self, key: str):
        for k, btn in self._chips.items():
            btn.setChecked(k == key)
        self._filter_mode = key
        self._apply_filters()

    def _on_device_changed(self, idx: int):
        if 0 <= idx < len(self._device_keys):
            self._device_filter = self._device_keys[idx]
            self._rebuild_drive_dropdown()
            self._apply_filters()

    def _on_drive_changed(self, idx: int):
        if 0 <= idx < len(self._drive_keys):
            self._drive_filter = self._drive_keys[idx]
            self._apply_filters()

    def _on_sort_changed(self, idx: int):
        if 0 <= idx < len(self._sort_keys):
            self.config.sort_by = self._sort_keys[idx]
            self.config.save()
            self._apply_filters()

    def _on_toggle_tools(self, checked: bool):
        self.config.show_tools = checked
        self.config.save()
        self._rebuild_drive_dropdown()
        self._apply_filters()

    def _on_row_selected(self, row: int):
        if 0 <= row < len(self._filtered_games):
            self._select_game(self._filtered_games[row])

    def _on_row_double_clicked(self, item: QListWidgetItem):
        row = self._list.row(item)
        if 0 <= row < len(self._filtered_games):
            self._jump_to_game_saves(self._filtered_games[row])

    def _jump_to_game_saves(self, game: Game):
        if game.is_remote:
            self._open_remote_backups_dialog(game)
            return
        cached = self._reports.get(game.uid)
        if cached:
            self._open_best(game, cached)
            return

        def worker():
            rep = self.resolver.resolve(game)
            self._quick_jump_done.emit(game, rep)

        self._pool.submit(worker)

    def _on_quick_jump_resolved(self, game: Game, rep: SaveReport):
        self._reports[game.uid] = rep
        if self._selected and self._selected.uid == game.uid:
            self._render_detail(game, rep)
        self._open_best(game, rep)

    def _open_best(self, game: Game, rep: SaveReport):
        if rep.best:
            self.open_folder(rep.best.path, rep.best.highlight)
        elif game.prefix:
            user_dir = os.path.join(game.prefix, "drive_c", "users", "steamuser")
            self.open_folder(user_dir if os.path.isdir(user_dir) else game.prefix)
            self.toast("No save folder detected yet — opened Proton user folder")
        elif game.install_dir:
            self.open_folder(game.install_dir)
            self.toast("No save folder detected yet — opened game install folder")
        else:
            self.toast(f"No save folder found yet for {game.name}")

    # --------------------------------------------------------------- detail pane
    def _render_welcome(self):
        _clear_layout(self._detail_lay)
        self._detail_lay.addStretch(1)
        t = QLabel("Select a Game")
        t.setStyleSheet("font-size: 22px; font-weight: 800; color: #ffffff;")
        t.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub = QLabel(
            "Choose any installed Steam or non-Steam game on the left to inspect its App ID, "
            "jump to its save files, back up / restore saves, or transfer non-Steam saves to Steam."
        )
        sub.setProperty("dim", True)
        sub.setWordWrap(True)
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._detail_lay.addWidget(t)
        self._detail_lay.addWidget(sub)
        self._detail_lay.addStretch(1)

    def _select_game(self, game: Game, force: bool = False):
        if not force and self._selected and self._selected.uid == game.uid:
            return
        self._selected = game
        self._detail_gen += 1
        gen = self._detail_gen

        cached = self._reports.get(game.uid)
        if cached is not None:
            self._render_detail(game, cached)
            return

        self._render_detail(game, None)

        def worker():
            if game.is_remote:
                try:
                    data = RemoteAgentClient(game.remote_device).get_saves(game.kind, game.appid)
                    rep = report_from_remote_dict(data)
                except Exception:
                    rep = SaveReport(locations=[])
            else:
                rep = self.resolver.resolve(game)
            self._detail_resolved.emit(gen, game, rep)

        self._pool.submit(worker)

    def _on_detail_resolved(self, gen: int, game: Game, rep: SaveReport):
        self._reports[game.uid] = rep
        if gen == self._detail_gen:
            self._render_detail(game, rep)

    def invalidate_game(self, game: Game):
        self._reports.pop(game.uid, None)
        if self._selected and self._selected.uid == game.uid:
            self._select_game(game, force=True)

    def _render_detail(self, game: Game, report: SaveReport | None):
        _clear_layout(self._detail_lay)

        # 1. Hero banner
        self._detail_lay.addWidget(HeroBanner(game, report))
        if game.is_remote and not game.art.get("hero"):
            slots = getattr(game, "remote_art_slots", []) or []
            if "hero" in slots:
                self._fetch_remote_art_bg(game, "hero")

        # 2. Primary Action Bar
        act = QHBoxLayout()
        act.setSpacing(8)
        best = report.best if report else None
        if game.is_remote:
            rbk_btn = QPushButton("Remote Backups & Restore")
            rbk_btn.setProperty("primary", True)
            rbk_btn.clicked.connect(lambda _c=False, g=game: self._open_remote_backups_dialog(g))
            act.addWidget(rbk_btn)

            pull_btn = QPushButton("Pull to This PC")
            pull_btn.clicked.connect(lambda _c=False, g=game: self._sync_from_remote_game(g, direction=1))
            act.addWidget(pull_btn)

            push_btn = QPushButton("Push from This PC")
            push_btn.clicked.connect(lambda _c=False, g=game: self._sync_from_remote_game(g, direction=0))
            act.addWidget(push_btn)

            dl_zip = QPushButton("Download Saves (.zip)")
            dl_zip.setToolTip("Download this remote game's saves to any local folder on this PC")
            dl_zip.clicked.connect(lambda _c=False, g=game: self._download_remote_saves_zip(g))
            act.addWidget(dl_zip)

            cp_id = QPushButton(f"Copy ID ({game.appid})")
            cp_id.clicked.connect(lambda _c=False, v=str(game.appid): self.copy_text(v, f"Copied App ID {v}"))
            act.addWidget(cp_id)

            rescan = QPushButton("↻")
            rescan.setToolTip("Re-scan remote save locations")
            rescan.clicked.connect(lambda _c=False, g=game: self.invalidate_game(g))
            act.addWidget(rescan)
            act.addStretch(1)
            self._detail_lay.addLayout(act)
        else:
            if best:
                jump_btn = QPushButton("Open Save Folder")
                jump_btn.setProperty("primary", True)
                jump_btn.setToolTip(pretty_path(best.path))
                jump_btn.clicked.connect(lambda _c=False, l=best: self.open_folder(l.path, l.highlight))
                act.addWidget(jump_btn)
            elif report is None:
                busy = QPushButton("Locating saves…")
                busy.setEnabled(False)
                act.addWidget(busy)

            if game.install_dir and os.path.isdir(game.install_dir):
                inst = QPushButton("Game Folder")
                inst.clicked.connect(lambda _c=False, p=game.install_dir: self.open_folder(p))
                act.addWidget(inst)

            if report is not None:
                bks = self.backups.list_backups(game)
                bk_btn = QPushButton(f"Backup & Restore ({len(bks)})" if bks else "Backup & Restore")
                bk_btn.clicked.connect(lambda _c=False, g=game, r=report: self._open_backup_dialog(g, r))
                act.addWidget(bk_btn)

                if game.kind == "shortcut" and report.found:
                    tr_btn = QPushButton("Transfer to Steam…")
                    tr_btn.clicked.connect(lambda _c=False, g=game, r=report: self._open_transfer_dialog(g, r))
                    act.addWidget(tr_btn)

                sync_btn = QPushButton("Device Sync")
                sync_btn.setToolTip("Push or pull saves directly with a Steam Deck or remote PC")
                sync_btn.clicked.connect(lambda _c=False, g=game, r=report: self._open_device_sync_dialog(g, r))
                act.addWidget(sync_btn)

            cp_id = QPushButton(f"Copy ID ({game.appid})")
            cp_id.clicked.connect(lambda _c=False, v=str(game.appid): self.copy_text(v, f"Copied App ID {v}"))
            act.addWidget(cp_id)

            launch = QPushButton("Launch")
            launch.clicked.connect(lambda _c=False, u=game.run_uri, n=game.name: self._launch_game(u, n))
            act.addWidget(launch)

            if game.store_uri:
                st = QPushButton("Store")
                st.clicked.connect(lambda _c=False, u=game.store_uri: open_uri(u))
                act.addWidget(st)

            rescan = QPushButton("↻")
            rescan.setToolTip("Re-scan save locations for this game")
            rescan.clicked.connect(lambda _c=False, g=game: self.invalidate_game(g))
            act.addWidget(rescan)
            act.addStretch(1)
            self._detail_lay.addLayout(act)

        # 3. Save Locations
        if report is None:
            lbl = QLabel("Scanning save locations…")
            lbl.setProperty("dim", True)
            self._detail_lay.addWidget(lbl)
        else:
            if not game.is_remote:
                callout = self._build_transfer_callout(game, report)
                if callout is not None:
                    self._detail_lay.addWidget(callout)

            if report.found:
                self._detail_lay.addWidget(self._build_primary_save_card(report.found[0], is_remote=game.is_remote))
                if len(report.found) > 1:
                    self._detail_lay.addWidget(
                        self._build_locations_card("Other Detected Save & Config Locations", report.found[1:], is_remote=game.is_remote)
                    )
            else:
                self._detail_lay.addWidget(self._build_no_saves_card(game, report))

            if report.missing:
                self._detail_lay.addWidget(self._build_missing_card(report.missing))

        # 4. Game & Storage Details
        self._detail_lay.addWidget(self._build_details_card(game, report))
        self._detail_lay.addStretch(1)

    def _build_transfer_callout(self, game: Game, report: SaveReport) -> QWidget | None:
        if game.kind == "shortcut" and report.found:
            matches = self.transfers.find_matching_steam_games(game, report, self._all_games)
            if not matches:
                return None
            top = matches[0]
            card = QFrame()
            card.setProperty("callout", True)
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 12, 16, 12)
            col = QVBoxLayout()
            ey = QLabel("STEAM VERSION DETECTED")
            ey.setProperty("eyebrow", True)
            t = QLabel(f"{top.game.name} (Steam #{top.game.appid}) is installed")
            t.setProperty("heading", True)
            s = QLabel(f"{top.reason} · Transfer your non-Steam saves safely with automatic backup.")
            s.setProperty("dim", True)
            s.setWordWrap(True)
            col.addWidget(ey)
            col.addWidget(t)
            col.addWidget(s)
            row.addLayout(col, 1)

            btn = QPushButton("Transfer to Steam")
            btn.setProperty("primary", True)
            btn.clicked.connect(lambda _c=False, g=game, r=report, tg=top.game: self._open_transfer_dialog(g, r, tg))
            row.addWidget(btn)
            return card

        if game.kind == "steam":
            matches = self.transfers.find_matching_nonsteam_games(game, self._all_games)
            if not matches:
                return None
            top = matches[0]
            card = QFrame()
            card.setProperty("callout", True)
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 12, 16, 12)
            col = QVBoxLayout()
            ey = QLabel("NON-STEAM VERSION DETECTED")
            ey.setProperty("eyebrow", True)
            t = QLabel(f"{top.game.name} (Non-Steam #{top.game.appid}) found")
            t.setProperty("heading", True)
            s = QLabel(f"{top.reason} · Import saves from the non-Steam copy into this Steam game.")
            s.setProperty("dim", True)
            s.setWordWrap(True)
            col.addWidget(ey)
            col.addWidget(t)
            col.addWidget(s)
            row.addLayout(col, 1)

            btn = QPushButton("Import Saves…")
            btn.clicked.connect(lambda _c=False, sc=top.game, st=game: self._open_import_from_nonsteam(sc, st))
            row.addWidget(btn)
            return card

        return None

    def _build_primary_save_card(self, loc: SaveLocation, is_remote: bool = False) -> QWidget:
        card = QFrame()
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)

        top = QHBoxLayout()
        ey = QLabel("PRIMARY REMOTE SAVE LOCATION" if is_remote else "PRIMARY SAVE LOCATION")
        ey.setProperty("eyebrow", True)
        top.addWidget(ey)
        top.addStretch(1)
        if is_remote:
            top.addWidget(_badge("Remote", "remote"))
        top.addWidget(_badge(SOURCE_LABELS.get(loc.source, loc.source), "success"))
        if loc.is_config_only:
            top.addWidget(_badge("Config", "warning"))
        lay.addLayout(top)

        path_lbl = QLabel(loc.path if is_remote else pretty_path(loc.path))
        path_lbl.setProperty("mono", True)
        path_lbl.setWordWrap(True)
        path_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(path_lbl)

        parts = []
        if loc.files:
            parts.append(f"{loc.files:,} file{'s' if loc.files != 1 else ''}")
        if loc.size:
            parts.append(format_bytes(loc.size))
        if loc.modified:
            parts.append(f"Modified {format_timestamp(loc.modified)}")
        if loc.note:
            parts.append(loc.note)
        if parts:
            m = QLabel(" · ".join(parts))
            m.setProperty("dim", True)
            lay.addWidget(m)

        btns = QHBoxLayout()
        if not is_remote:
            op = QPushButton("Open in File Explorer" if IS_WINDOWS else "Open in File Manager")
            op.setProperty("primary", True)
            op.clicked.connect(lambda _c=False, l=loc: self.open_folder(l.path, l.highlight))
            btns.addWidget(op)
        cp = QPushButton("Copy Path")
        cp.clicked.connect(lambda _c=False, p=loc.path: self.copy_text(p, "Copied save folder path"))
        btns.addWidget(cp)
        btns.addStretch(1)
        lay.addLayout(btns)
        return card

    def _build_locations_card(self, title: str, locs: list[SaveLocation], is_remote: bool = False) -> QWidget:
        card = QFrame()
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        h = QLabel(title)
        h.setProperty("heading", True)
        lay.addWidget(h)

        for loc in locs:
            row = QHBoxLayout()
            col = QVBoxLayout()
            p = QLabel(loc.path if is_remote else pretty_path(loc.path))
            p.setProperty("mono", True)
            p.setWordWrap(True)
            col.addWidget(p)
            sub_parts = [SOURCE_LABELS.get(loc.source, loc.source)]
            if loc.files:
                sub_parts.append(f"{loc.files:,} file{'s' if loc.files != 1 else ''}")
            if loc.size:
                sub_parts.append(format_bytes(loc.size))
            if loc.modified:
                sub_parts.append(format_timestamp(loc.modified))
            if loc.note:
                sub_parts.append(loc.note)
            s = QLabel(" · ".join(sub_parts))
            s.setProperty("dim", True)
            col.addWidget(s)
            row.addLayout(col, 1)

            if loc.is_config_only:
                row.addWidget(_badge("Config", "warning"))
            elif loc.source == "cloud":
                row.addWidget(_badge("Cloud", "steam"))
            elif loc.source == "emulator":
                row.addWidget(_badge("Emulator", "nonsteam"))
            else:
                row.addWidget(_badge("Save", "success"))

            cp = QPushButton("Copy")
            cp.clicked.connect(lambda _c=False, path=loc.path: self.copy_text(path, "Copied path"))
            row.addWidget(cp)
            if not is_remote:
                op = QPushButton("Open")
                op.clicked.connect(lambda _c=False, l=loc: self.open_folder(l.path, l.highlight))
                row.addWidget(op)
            lay.addLayout(row)
        return card

    def _build_missing_card(self, locs: list[SaveLocation]) -> QWidget:
        card = QFrame()
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(8)

        toggle = QPushButton(f"▸ Expected Save Locations Not Found on Disk ({len(locs)})")
        toggle.setProperty("flat", True)
        toggle.setStyleSheet("text-align: left; font-weight: 700;")
        lay.addWidget(toggle)

        body = QWidget()
        body.setVisible(False)
        b_lay = QVBoxLayout(body)
        b_lay.setContentsMargins(6, 4, 0, 0)
        b_lay.setSpacing(8)
        for loc in locs:
            row = QHBoxLayout()
            col = QVBoxLayout()
            p = QLabel(pretty_path(loc.path))
            p.setProperty("mono", True)
            p.setWordWrap(True)
            s = QLabel(loc.pattern or SOURCE_LABELS.get(loc.source, ""))
            s.setProperty("dim", True)
            col.addWidget(p)
            col.addWidget(s)
            row.addLayout(col, 1)
            cp = QPushButton("Copy")
            cp.clicked.connect(lambda _c=False, path=loc.path: self.copy_text(path, "Copied expected path"))
            op = QPushButton("Open Parent")
            op.clicked.connect(lambda _c=False, path=loc.path: self.open_folder(path))
            row.addWidget(cp)
            row.addWidget(op)
            b_lay.addLayout(row)
        lay.addWidget(body)

        def on_toggle():
            vis = not body.isVisible()
            body.setVisible(vis)
            arrow = "▾" if vis else "▸"
            toggle.setText(f"{arrow} Expected Save Locations Not Found on Disk ({len(locs)})")

        toggle.clicked.connect(on_toggle)
        return card

    def _build_no_saves_card(self, game: Game, report: SaveReport) -> QWidget:
        card = QFrame()
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(6)
        h = QLabel("No Save Files Detected on Disk Yet")
        h.setProperty("heading", True)
        lay.addWidget(h)
        msg = (
            "We know where this game normally saves (expand Expected Save Locations below), "
            "but no files exist there yet. Launch the game once to create its initial save."
            if report.missing
            else "No save files were found in AppData, Documents, Steam Cloud, or the game folder yet."
        )
        d = QLabel(msg)
        d.setProperty("dim", True)
        d.setWordWrap(True)
        lay.addWidget(d)
        return card

    def _build_details_card(self, game: Game, report: SaveReport | None) -> QWidget:
        card = QFrame()
        card.setProperty("card", True)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        h = QLabel("Game & Storage Details")
        h.setProperty("heading", True)
        lay.addWidget(h)

        def add_row(label: str, value: str, copy_val: str = "", open_path: str = ""):
            r = QHBoxLayout()
            col = QVBoxLayout()
            k = QLabel(label)
            k.setProperty("dim", True)
            v = QLabel(value)
            v.setWordWrap(True)
            v.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            col.addWidget(k)
            col.addWidget(v)
            r.addLayout(col, 1)
            if copy_val:
                cp = QPushButton("Copy")
                cp.clicked.connect(lambda _c=False, txt=copy_val, lbl=label: self.copy_text(txt, f"Copied {lbl}"))
                r.addWidget(cp)
            if open_path and os.path.exists(open_path):
                t_dir = open_path if os.path.isdir(open_path) else os.path.dirname(open_path)
                hl = "" if os.path.isdir(open_path) else open_path
                op = QPushButton("Open")
                op.clicked.connect(lambda _c=False, d=t_dir, h_=hl: self.open_folder(d, h_))
                r.addWidget(op)
            lay.addLayout(r)

        id_txt = f"{game.appid}" + (f" (64-bit Shortcut GameID: {game.gameid64})" if game.kind == "shortcut" else "")
        add_row("App ID", id_txt, copy_val=str(game.appid))

        if report and report.detected_steam_id:
            nm = self.manifest.name_for_steam_id(report.detected_steam_id)
            add_row(
                "Detected Steam App ID",
                f"{report.detected_steam_id}" + (f" ({nm})" if nm else "") + f" — via {report.detected_from}",
                copy_val=str(report.detected_steam_id),
            )

        add_row("Type & Runtime", f"{game.category}" + (f" ({game.compat_tool})" if game.compat_tool else ""))

        if game.library:
            mp = game.library.mount or system_drive_root()
            drv_parts = [mp]
            if game.library.device:
                drv_parts.append(game.library.device)
            if game.library.fstype:
                drv_parts.append(game.library.fstype)
            if game.kind == "steam":
                drv_parts.append(pretty_path(game.library.path))
            add_row("Drive & Library", " · ".join(drv_parts))

        if game.install_dir:
            add_row("Install Directory", pretty_path(game.install_dir), copy_val=game.install_dir, open_path=game.install_dir)
        elif game.exe:
            add_row("Shortcut Target", pretty_path(game.exe), copy_val=game.exe, open_path=game.exe)

        if report and report.manifest_name:
            add_row("Save Database Match", f"“{report.manifest_name}” (Ludusavi / PCGamingWiki)")

        return card

    # --------------------------------------------------------------- dialogs & utils
    def _open_drives_dialog(self):
        LibrariesDialog(self).exec()

    def _open_gdrive_dialog(self):
        GoogleDriveDialog(self).exec()

    def _open_update_dialog(self, info: UpdateInfo | None = None):
        UpdateDialog(self, initial_info=info).exec()

    def _open_devices_dialog(self):
        RemoteDevicesDialog(self).exec()
        self._refresh_remote_games()

    def _open_device_sync_dialog(
        self,
        game: Game,
        report: SaveReport,
        initial_device: RemoteDevice | None = None,
        initial_direction: int = 0,
    ):
        DeviceSyncDialog(
            self,
            game,
            report,
            initial_device=initial_device,
            initial_direction=initial_direction,
        ).exec()

    def _open_remote_backups_dialog(self, remote_game: Game):
        RemoteBackupsDialog(self, remote_game).exec()

    def _download_remote_saves_zip(self, remote_game: Game):
        if not remote_game.remote_device:
            return
        dest_dir = QFileDialog.getExistingDirectory(
            self, f"Save {remote_game.name} saves (.zip) to Local Folder"
        )
        if not dest_dir:
            return
        self.toast(f"Downloading {remote_game.name} saves from {remote_game.remote_device.name}...")

        def worker():
            try:
                out_path = RemoteAgentClient(remote_game.remote_device).pull_zip_to_dir(
                    remote_game.kind, remote_game.appid, remote_game.name, dest_dir
                )
                self._remote_zip_done.emit(out_path, None)
            except Exception as exc:
                self._remote_zip_done.emit("", exc)

        self._pool.submit(worker)

    def _on_remote_zip_done(self, out_path: str, err: Exception | None):
        if err:
            QMessageBox.critical(self, "Download Failed", str(err))
            return
        self.toast(f"Saved remote saves to {pretty_path(out_path)}")
        box = QMessageBox(self)
        box.setWindowTitle("Download Complete")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"Remote saves downloaded to:\n{pretty_path(out_path)}")
        op = box.addButton("Open Folder", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Done", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() == op:
            self.open_folder(os.path.dirname(out_path), out_path)

    def _sync_from_remote_game(self, remote_game: Game, direction: int = 1):
        local_candidates = [g for g in self._all_games if not g.is_tool]
        local_match = next(
            (g for g in local_candidates if g.kind == remote_game.kind and g.appid == remote_game.appid),
            None,
        )
        if local_match is None:
            local_match = next(
                (g for g in local_candidates if g.name.lower() == remote_game.name.lower()),
                None,
            )
        if local_match is None:
            QMessageBox.information(
                self,
                "Game Not Installed Locally",
                f"Could not find a local copy of '{remote_game.name}' on this computer to sync with.",
            )
            return
        rep = self._reports.get(local_match.uid)
        if rep is None:
            rep = self.resolver.resolve(local_match)
            self._reports[local_match.uid] = rep
        self._open_device_sync_dialog(
            local_match,
            rep,
            initial_device=remote_game.remote_device,
            initial_direction=direction,
        )

    def get_saved_devices(self) -> list[RemoteDevice]:
        return [RemoteDevice.from_dict(d) for d in self.config.remote_devices if d.get("host")]

    def save_remote_device(self, dev: RemoteDevice):
        key = dev.device_id or f"{dev.host}:{dev.port}"
        updated = []
        replaced = False
        for raw in self.config.remote_devices:
            existing = RemoteDevice.from_dict(raw)
            ekey = existing.device_id or f"{existing.host}:{existing.port}"
            if ekey == key:
                updated.append(dev.to_dict())
                replaced = True
            else:
                updated.append(raw)
        if not replaced:
            updated.append(dev.to_dict())
        self.config.remote_devices = updated
        self.config.save()

    def remove_remote_device(self, dev: RemoteDevice):
        key = dev.device_id or f"{dev.host}:{dev.port}"
        self.config.remote_devices = [
            raw for raw in self.config.remote_devices
            if (raw.get("device_id") or f"{raw.get('host')}:{raw.get('port')}") != key
        ]
        self.config.save()

    def start_local_agent(self):
        if self.local_agent and self.local_agent.is_running:
            return
        self.local_agent = AgentServer(
            port=self.config.agent_port,
            require_pin=self.config.agent_require_pin,
            pin=self.config.agent_pin,
            device_name=self.config.agent_name,
            config=self.config,
            scanner=self.scanner,
            manifest=self.manifest,
            backups=self.backups,
            gdrive=self.gdrive,
        )
        self.local_agent.start()

    def stop_local_agent(self):
        if self.local_agent:
            self.local_agent.stop()
            self.local_agent = None

    def _open_backup_dialog(self, game: Game, report: SaveReport):
        BackupRestoreDialog(self, game, report).exec()
        if self._selected and self._selected.uid == game.uid:
            self._render_detail(game, self._reports.get(game.uid, report))

    def _open_transfer_dialog(self, source_game: Game, source_report: SaveReport, preselected: Game | None = None):
        TransferDialog(self, source_game, source_report, preselected_target=preselected).exec()

    def _open_import_from_nonsteam(self, nonsteam_game: Game, steam_game: Game):
        cached = self._reports.get(nonsteam_game.uid)
        if cached is not None:
            self._open_transfer_dialog(nonsteam_game, cached, preselected=steam_game)
            return

        def worker():
            rep = self.resolver.resolve(nonsteam_game)
            self._import_resolved.emit(nonsteam_game, rep, steam_game)

        self._pool.submit(worker)

    def _on_import_resolved(self, nonsteam_game: Game, rep: SaveReport, steam_game: Game):
        self._reports[nonsteam_game.uid] = rep
        if not rep.found:
            QMessageBox.information(
                self,
                "No Saves Found",
                f"No save folders were detected for the non-Steam copy of “{nonsteam_game.name}”.",
            )
            return
        self._open_transfer_dialog(nonsteam_game, rep, preselected=steam_game)

    def _open_backups_root(self):
        path = self.config.effective_backup_dir
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            QMessageBox.critical(self, "Cannot Open Backup Folder", str(exc))
            return
        self.open_folder(path)

    def set_backup_dir(self, path: str):
        self.config.backup_dir = path
        self.config.save()
        self.backups = BackupManager(self.config.effective_backup_dir)
        self.transfers = SaveTransferManager(self.scanner, self.resolver, self.backups)
        self.toast(f"Backup folder set to {pretty_path(path)}")

    def open_folder(self, path: str, highlight: str = ""):
        _ok, msg = open_in_file_manager(path, highlight)
        self.toast(msg)

    def copy_text(self, text: str, msg: str = "Copied to clipboard"):
        QApplication.clipboard().setText(text)
        self.toast(msg)

    def _launch_game(self, uri: str, name: str):
        if open_uri(uri):
            self.toast(f"Launching {name} via Steam…")
        else:
            self.toast("Could not launch Steam URI")

    def toast(self, message: str):
        self._toast_lbl.setText(message)
        self._toast_lbl.setVisible(True)
        self._toast_timer.start(3500)

    def _show_about(self):
        AboutDialog(self, self._app_icon).exec()

    def closeEvent(self, event):
        self.config.window_width = self.width()
        self.config.window_height = self.height()
        self.config.save()
        if self.local_agent:
            self.local_agent.stop()
        self._pool.shutdown(wait=False, cancel_futures=True)
        super().closeEvent(event)


def main(argv=None) -> int:
    # Ensure Windows taskbar shows our custom icon instead of python.exe's icon
    if IS_WINDOWS:
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "itachi1621.SteamSaveFinder.1"
            )
        except Exception:
            pass

    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    icon = _load_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    app.setStyleSheet(STYLESHEET)

    win = MainWindow(icon)
    win.show()
    return app.exec()
