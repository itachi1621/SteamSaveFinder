"""Modern GTK4 + libadwaita interface for Steam Save Finder."""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")

from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango

from . import APP_ID, APP_NAME, AUTHOR, VERSION
from .agent import AgentServer
from .backup import BackupManager, SaveTransferManager
from .config import Config
from .desktop import format_bytes, format_timestamp, open_in_file_manager, open_uri, pretty_path
from .dialogs import (
    BackupRestoreDialog,
    DeviceSyncDialog,
    GoogleDriveDialog,
    RemoteBackupsDialog,
    RemoteDevicesDialog,
    TransferDialog,
    UpdateDialog,
    show_error_dialog,
)
from .gdrive import GoogleDriveClient
from .manifest import Manifest
from .remote import RemoteAgentClient, RemoteDevice, game_from_remote_dict, match_remote_games, report_from_remote_dict
from .saves import SOURCE_LABELS, SaveLocation, SaveReport, SaveResolver
from .steam import Game, Library, SteamScanner
from .updater import UpdateInfo, apply_git_update, check_for_updates


# -------------------------------------------------------------------- helpers


def _monogram(name: str) -> str:
    words = [w for w in name.replace("_", " ").replace("-", " ").split() if w and w[0].isalnum()]
    if len(words) >= 2:
        return (words[0][0] + words[1][0]).upper()
    cleaned = "".join(c for c in name if c.isalnum())
    return (cleaned[:2] or "?").upper()


def _ph_class(game: Game) -> str:
    return f"ph-{game.appid % 8}"


def _make_badge(text: str, *classes: str) -> Gtk.Label:
    lbl = Gtk.Label(label=text)
    lbl.add_css_class("badge")
    for cls in classes:
        lbl.add_css_class(cls)
    lbl.set_valign(Gtk.Align.CENTER)
    return lbl


def _drive_label(game: Game) -> str:
    if not game.library:
        return ""
    mp = game.library.mount
    if not mp or mp == "/":
        return ""
    return os.path.basename(mp.rstrip("/")) or mp


def _escape(text: str) -> str:
    return GLib.markup_escape_text(text or "")


class GameItem(GObject.Object):
    """GObject wrapper around Game for Gtk.ListView / Gio.ListStore."""

    def __init__(self, game: Game):
        super().__init__()
        self.game = game


# ------------------------------------------------------------------ image cache


class ImageCache:
    """Thread-safe async thumbnail & hero texture loader."""

    def __init__(self):
        self._cache: dict[tuple[str, int, int], Gdk.Texture | None] = {}
        self._inflight: dict[tuple[str, int, int], list] = {}
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ssf-img")

    def get(self, path: str, width: int, height: int, callback) -> Gdk.Texture | None:
        if not path:
            return None
        key = (path, width, height)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            if key in self._inflight:
                self._inflight[key].append(callback)
                return None
            self._inflight[key] = [callback]

        self._pool.submit(self._load, path, width, height, key)
        return None

    def _load(self, path: str, width: int, height: int, key):
        texture = None
        try:
            if width > 0 and height > 0:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, width, height, True)
                texture = Gdk.Texture.new_for_pixbuf(pb)
            else:
                texture = Gdk.Texture.new_from_filename(path)
        except Exception:
            texture = None

        with self._lock:
            self._cache[key] = texture
            cbs = self._inflight.pop(key, [])
        if cbs:
            GLib.idle_add(self._deliver, cbs, texture)

    @staticmethod
    def _deliver(cbs, texture):
        for cb in cbs:
            try:
                cb(texture)
            except Exception:
                pass
        return False

    def shutdown(self):
        self._pool.shutdown(wait=False, cancel_futures=True)


# --------------------------------------------------------------- libraries dialog


class LibrariesDialog(Adw.PreferencesDialog):
    """Dialog showing detected drives / Steam libraries and allowing custom library paths."""

    def __init__(self, window: "MainWindow"):
        super().__init__()
        self._win = window
        self.set_title("Drives & Libraries")
        self.set_content_width(620)
        self.set_content_height(540)

        page = Adw.PreferencesPage()
        self.add(page)

        # Discovered libraries group
        self._lib_group = Adw.PreferencesGroup(
            title=_escape("Steam Libraries & Drives"),
            description=_escape(
                "Libraries from Steam's libraryfolders.vdf and other mounted local drives are "
                "detected automatically. You can also add custom SteamLibrary folders manually."
            ),
        )
        add_btn = Gtk.Button(label="Add Folder…")
        add_btn.add_css_class("suggested-action")
        add_btn.set_valign(Gtk.Align.CENTER)
        add_btn.connect("clicked", self._on_add_library)
        self._lib_group.set_header_suffix(add_btn)
        page.add(self._lib_group)

        # Save database group
        db_group = Adw.PreferencesGroup(
            title="Save-Location Database",
            description="Powered by the community Ludusavi / PCGamingWiki manifest (~22,000+ games).",
        )
        self._db_row = Adw.ActionRow(title="Manifest Status")
        update_btn = Gtk.Button(label="Update Now")
        update_btn.set_valign(Gtk.Align.CENTER)
        update_btn.connect("clicked", self._on_update_db)
        self._db_row.add_suffix(update_btn)
        db_group.add(self._db_row)
        page.add(db_group)

        self._rows: list[Gtk.Widget] = []
        self._populate()

    def _populate(self):
        for r in self._rows:
            self._lib_group.remove(r)
        self._rows.clear()

        libs = self._win.scanner.libraries
        if not libs:
            row = Adw.ActionRow(
                title="No Steam libraries found",
                subtitle="Click 'Add Folder…' to point at a SteamLibrary directory on any drive.",
            )
            self._lib_group.add(row)
            self._rows.append(row)
        else:
            for lib in libs:
                title = pretty_path(lib.path)
                parts = []
                if lib.online:
                    parts.append(f"{lib.game_count} Steam app{'s' if lib.game_count != 1 else ''}")
                else:
                    parts.append("Offline / unmounted")
                if lib.mount:
                    drive_txt = "Default drive (/)" if lib.mount == "/" else f"Drive {lib.mount}"
                    if lib.fstype:
                        drive_txt += f" ({lib.fstype})"
                    parts.append(drive_txt)
                src_map = {
                    "steam": "Steam config",
                    "discovered": "Auto-discovered",
                    "user": "Added manually",
                }
                parts.append(src_map.get(lib.source, lib.source))

                row = Adw.ActionRow(title=_escape(title), subtitle=_escape(" · ".join(parts)))
                icon_name = "drive-harddisk-symbolic" if lib.online else "dialog-warning-symbolic"
                row.add_prefix(Gtk.Image.new_from_icon_name(icon_name))

                if lib.online:
                    open_btn = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Open folder")
                    open_btn.add_css_class("flat")
                    open_btn.set_valign(Gtk.Align.CENTER)
                    open_btn.connect("clicked", lambda _b, p=lib.path: self._win.open_folder(p))
                    row.add_suffix(open_btn)

                if lib.source == "user" or lib.path in self._win.config.extra_libraries:
                    rm_btn = Gtk.Button(icon_name="user-trash-symbolic", tooltip_text="Remove custom library")
                    rm_btn.add_css_class("flat")
                    rm_btn.set_valign(Gtk.Align.CENTER)
                    rm_btn.connect("clicked", lambda _b, p=lib.path: self._on_remove_library(p))
                    row.add_suffix(rm_btn)

                self._lib_group.add(row)
                self._rows.append(row)

        m = self._win.manifest
        if m.loaded:
            sub = f"{len(m.games):,} games indexed · Updated {format_timestamp(m.fetched)}"
        elif m.error:
            sub = m.error
        else:
            sub = "Not downloaded yet (prefix & heuristic detection still active)"
        self._db_row.set_subtitle(_escape(sub))

    def _on_add_library(self, _btn):
        dlg = Gtk.FileDialog(title="Select Steam Library Folder")
        dlg.select_folder(self._win, None, self._on_folder_chosen)

    def _on_folder_chosen(self, dlg, result):
        try:
            gfile = dlg.select_folder_finish(result)
        except GLib.Error:
            return
        if not gfile:
            return
        path = gfile.get_path()
        if not path:
            return
        if os.path.basename(path.rstrip("/")) == "steamapps":
            path = os.path.dirname(path.rstrip("/"))
        if path not in self._win.config.extra_libraries:
            self._win.config.extra_libraries.append(path)
            self._win.config.save()
        self._win.rescan_all(on_done=self._populate)

    def _on_remove_library(self, path: str):
        self._win.config.extra_libraries = [p for p in self._win.config.extra_libraries if p != path]
        self._win.config.save()
        self._win.rescan_all(on_done=self._populate)

    def _on_update_db(self, _btn):
        self.close()
        self._win.update_manifest(force=True)


# ------------------------------------------------------------------ main window


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title=APP_NAME)

        self.config = Config.load()
        self.set_default_size(self.config.window_width, self.config.window_height)
        self.connect("close-request", self._on_close)

        self.scanner = SteamScanner(extra_libraries=self.config.extra_libraries)
        self.manifest = Manifest()
        self.resolver = SaveResolver(self.scanner, self.manifest)
        self.backups = BackupManager(self.config.effective_backup_dir)
        self.transfers = SaveTransferManager(self.scanner, self.resolver, self.backups)
        self.gdrive = GoogleDriveClient(self.config.gdrive_client_id, self.config.gdrive_client_secret)
        self.local_agent: AgentServer | None = None
        self.images = ImageCache()
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="ssf-work")

        self._all_games: list[Game] = []
        self._remote_games: list[Game] = []
        self._reports: dict[str, SaveReport] = {}
        self._selected: Game | None = None
        self._detail_gen = 0
        self._filter_mode = "all"  # all | steam | shortcut | proton | native
        self._device_filter = "all"  # all | local | <device_key>
        self._device_keys: list[str] = ["all", "local"]
        self._drive_filter = "all"  # "all" or mount path
        self._drive_keys: list[str] = ["all"]
        self._updating_manifest = False

        self._setup_actions()
        self._build_ui()
        self._initial_load()

    # --------------------------------------------------------------- actions
    def _setup_actions(self):
        act_tools = Gio.SimpleAction.new_stateful(
            "show-tools", None, GLib.Variant.new_boolean(self.config.show_tools)
        )
        act_tools.connect("change-state", self._on_toggle_tools)
        self.add_action(act_tools)

        act_refresh = Gio.SimpleAction.new("refresh", None)
        act_refresh.connect("activate", lambda *_: self.rescan_all())
        self.add_action(act_refresh)

        act_drives = Gio.SimpleAction.new("drives", None)
        act_drives.connect("activate", lambda *_: self._open_drives_dialog())
        self.add_action(act_drives)

        act_update_db = Gio.SimpleAction.new("update-db", None)
        act_update_db.connect("activate", lambda *_: self.update_manifest(force=True))
        self.add_action(act_update_db)

        act_about = Gio.SimpleAction.new("about", None)
        act_about.connect("activate", lambda *_: self._show_about())
        self.add_action(act_about)

        act_backups_dir = Gio.SimpleAction.new("open-backups", None)
        act_backups_dir.connect("activate", lambda *_: self._open_backups_root())
        self.add_action(act_backups_dir)

        act_gdrive = Gio.SimpleAction.new("gdrive", None)
        act_gdrive.connect("activate", lambda *_: self._open_gdrive_dialog())
        self.add_action(act_gdrive)

        act_updates = Gio.SimpleAction.new("updates", None)
        act_updates.connect("activate", lambda *_: self._open_update_dialog())
        self.add_action(act_updates)

        act_devices = Gio.SimpleAction.new("devices", None)
        act_devices.connect("activate", lambda *_: self._open_devices_dialog())
        self.add_action(act_devices)

        act_search = Gio.SimpleAction.new("focus-search", None)
        act_search.connect("activate", lambda *_: self._search.grab_focus())
        self.add_action(act_search)

    # --------------------------------------------------------------- ui layout
    def _build_ui(self):
        self._toast_overlay = Adw.ToastOverlay()
        self.set_content(self._toast_overlay)

        self._split = Adw.NavigationSplitView()
        self._split.set_min_sidebar_width(340)
        self._split.set_max_sidebar_width(440)
        self._split.set_sidebar_width_fraction(0.34)
        self._toast_overlay.set_child(self._split)

        # ---- Sidebar ----
        sidebar_page = Adw.NavigationPage(title=APP_NAME, tag="sidebar")
        sidebar_view = Adw.ToolbarView()
        sidebar_page.set_child(sidebar_view)

        sb_header = Adw.HeaderBar()
        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Rescan games & drives (Ctrl+R)")
        refresh_btn.set_action_name("win.refresh")
        sb_header.pack_start(refresh_btn)

        drives_btn = Gtk.Button(icon_name="drive-harddisk-symbolic", tooltip_text="Drives & Steam libraries")
        drives_btn.set_action_name("win.drives")
        sb_header.pack_end(drives_btn)

        devices_btn = Gtk.Button(icon_name="network-workgroup-symbolic", tooltip_text="Remote Devices & Steam Deck Sync")
        devices_btn.set_action_name("win.devices")
        sb_header.pack_end(devices_btn)

        cloud_btn = Gtk.Button(icon_name="weather-overcast-symbolic", tooltip_text="Manage Cloud Saves (Google Drive)")
        cloud_btn.set_action_name("win.gdrive")
        sb_header.pack_end(cloud_btn)

        menu = Gio.Menu()
        menu.append("Show Steam Tools & Runtimes", "win.show-tools")
        menu.append("Update Save Database", "win.update-db")
        menu.append("Drives & Libraries…", "win.drives")
        menu.append("Remote Devices & Steam Deck…", "win.devices")
        menu.append("Google Drive Sync…", "win.gdrive")
        menu.append("Open Backups Folder", "win.open-backups")
        sec2 = Gio.Menu()
        sec2.append("Check for Updates…", "win.updates")
        sec2.append("About Steam Save Finder", "win.about")
        menu.append_section(None, sec2)

        menu_btn = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, tooltip_text="Menu")
        sb_header.pack_end(menu_btn)
        sidebar_view.add_top_bar(sb_header)

        # Search + Filters + Drive/Sort
        tools = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        tools.add_css_class("sidebar-tools")

        self._search = Gtk.SearchEntry(placeholder_text="Search games, App ID, or drive…")
        self._search.connect("search-changed", lambda *_: self._apply_filters())
        tools.append(self._search)

        # Filter chip strip
        chip_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                         vscrollbar_policy=Gtk.PolicyType.NEVER)
        chip_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        chip_box.add_css_class("filter-chips")
        chip_scroll.set_child(chip_box)

        self._chip_buttons: dict[str, Gtk.ToggleButton] = {}
        first_chip = None
        for key, label in (("all", "All"), ("steam", "Steam"), ("shortcut", "Non-Steam"),
                           ("proton", "Proton"), ("native", "Native")):
            btn = Gtk.ToggleButton(label=label)
            if first_chip is None:
                first_chip = btn
                btn.set_active(True)
            else:
                btn.set_group(first_chip)
            btn.connect("toggled", self._on_chip_toggled, key)
            chip_box.append(btn)
            self._chip_buttons[key] = btn
        tools.append(chip_scroll)

        # Device dropdown (shown whenever remote devices are paired)
        self._device_dd = Gtk.DropDown.new_from_strings(["All Devices", "This PC"])
        self._device_dd.set_hexpand(True)
        self._device_dd.connect("notify::selected", self._on_device_changed)
        self._device_dd.set_visible(bool(self.get_saved_devices()))
        tools.append(self._device_dd)

        # Drive & Sort row
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._drive_dd = Gtk.DropDown.new_from_strings(["All Drives"])
        self._drive_dd.set_hexpand(True)
        self._drive_dd.connect("notify::selected", self._on_drive_changed)
        controls.append(self._drive_dd)

        sort_options = ["Name (A–Z)", "Recently Played", "Largest", "App ID"]
        self._sort_keys = ["name", "last_played", "size", "appid"]
        self._sort_dd = Gtk.DropDown.new_from_strings(sort_options)
        if self.config.sort_by in self._sort_keys:
            self._sort_dd.set_selected(self._sort_keys.index(self.config.sort_by))
        self._sort_dd.connect("notify::selected", self._on_sort_changed)
        controls.append(self._sort_dd)
        tools.append(controls)

        sidebar_view.add_top_bar(tools)

        # ListView
        self._store = Gio.ListStore.new(GameItem)
        self._selection = Gtk.SingleSelection.new(self._store)
        self._selection.set_autoselect(False)
        self._selection.set_can_unselect(True)
        self._selection.connect("selection-changed", self._on_selection_changed)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._on_row_setup)
        factory.connect("bind", self._on_row_bind)

        self._listview = Gtk.ListView.new(self._selection, factory)
        self._listview.add_css_class("navigation-sidebar")
        self._listview.set_single_click_activate(False)
        self._listview.connect("activate", self._on_row_activate)

        list_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        list_scroll.set_vexpand(True)
        list_scroll.set_child(self._listview)

        self._list_stack = Gtk.Stack()
        self._list_stack.add_named(list_scroll, "list")

        loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12,
                              halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        self._scan_spinner = Gtk.Spinner(spinning=True)
        self._scan_spinner.set_size_request(32, 32)
        loading_box.append(self._scan_spinner)
        loading_box.append(Gtk.Label(label="Scanning Steam libraries & drives…"))
        self._list_stack.add_named(loading_box, "loading")

        self._empty_list = Adw.StatusPage(
            icon_name="edit-find-symbolic",
            title="No Matching Games",
            description="Try clearing your search or filter, or add another drive.",
        )
        self._list_stack.add_named(self._empty_list, "empty")
        self._list_stack.set_visible_child_name("loading")
        sidebar_view.set_content(self._list_stack)

        # Bottom status strip
        status_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        status_box.add_css_class("status-strip")
        self._count_label = Gtk.Label(xalign=0, label="Scanning…")
        self._count_label.add_css_class("count-label")
        status_box.append(self._count_label)

        self._db_progress_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self._db_progress_label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self._db_progress_label.add_css_class("count-label")
        self._db_progress = Gtk.ProgressBar()
        self._db_progress_box.append(self._db_progress_label)
        self._db_progress_box.append(self._db_progress)
        self._db_progress_box.set_visible(False)
        status_box.append(self._db_progress_box)

        sidebar_view.add_bottom_bar(status_box)
        self._split.set_sidebar(sidebar_page)

        # ---- Detail Pane ----
        self._detail_page = Adw.NavigationPage(title="Game Details", tag="detail")
        detail_view = Adw.ToolbarView()
        self._detail_page.set_child(detail_view)

        self._detail_header = Adw.HeaderBar()
        self._detail_title = Adw.WindowTitle(title="", subtitle="")
        self._detail_header.set_title_widget(self._detail_title)

        self._rescan_game_btn = Gtk.Button(
            icon_name="view-refresh-symbolic",
            tooltip_text="Re-check save locations for this game",
        )
        self._rescan_game_btn.set_visible(False)
        self._rescan_game_btn.connect("clicked", self._on_rescan_current_game)
        self._detail_header.pack_end(self._rescan_game_btn)

        self._store_btn = Gtk.Button(
            icon_name="web-browser-symbolic",
            tooltip_text="Open Steam Store page",
        )
        self._store_btn.set_visible(False)
        self._store_btn.connect("clicked", self._on_open_store)
        self._detail_header.pack_end(self._store_btn)

        detail_view.add_top_bar(self._detail_header)

        self._detail_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
                                       transition_duration=140)
        detail_view.set_content(self._detail_stack)

        self._welcome_status = Adw.StatusPage(
            icon_name="applications-games-symbolic",
            title="Select a Game",
            description=(
                "Pick any installed Steam or non-Steam game on the left to inspect its App ID "
                "and jump straight to its save files."
            ),
        )
        self._detail_stack.add_named(self._welcome_status, "welcome")

        self._detail_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self._detail_clamp = Adw.Clamp(maximum_size=1280, tightening_threshold=900)
        self._detail_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self._detail_box.set_margin_top(16)
        self._detail_box.set_margin_bottom(32)
        self._detail_box.set_margin_start(18)
        self._detail_box.set_margin_end(18)
        self._detail_clamp.set_child(self._detail_box)
        self._detail_scroll.set_child(self._detail_clamp)
        self._detail_stack.add_named(self._detail_scroll, "detail")
        self._detail_stack.set_visible_child_name("welcome")

        self._split.set_content(self._detail_page)

    # --------------------------------------------------------------- list rows
    def _on_row_setup(self, _factory, item: Gtk.ListItem):
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.add_css_class("game-row")

        # Thumbnail container (fixed 96x45 aspect)
        thumb_frame = Gtk.Box()
        thumb_frame.set_size_request(96, 45)
        thumb_frame.set_valign(Gtk.Align.CENTER)
        thumb_frame.set_overflow(Gtk.Overflow.HIDDEN)
        thumb_frame.add_css_class("game-thumb")

        thumb_stack = Gtk.Stack()
        thumb_stack.set_size_request(96, 45)

        ph_box = Gtk.Box(halign=Gtk.Align.FILL, valign=Gtk.Align.FILL)
        ph_box.add_css_class("thumb-placeholder")
        ph_box.set_size_request(96, 45)
        ph_lbl = Gtk.Label(hexpand=True, vexpand=True, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        ph_box.append(ph_lbl)

        pic = Gtk.Picture()
        pic.set_content_fit(Gtk.ContentFit.COVER)
        pic.set_size_request(96, 45)

        thumb_stack.add_named(ph_box, "ph")
        thumb_stack.add_named(pic, "img")
        thumb_frame.append(thumb_stack)
        row.append(thumb_frame)

        # Text column
        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
        title = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        title.add_css_class("game-title")
        text_col.append(title)

        meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        id_lbl = Gtk.Label(xalign=0)
        id_lbl.add_css_class("dim-label")
        id_lbl.add_css_class("caption")
        id_lbl.add_css_class("numeric")
        meta.append(id_lbl)

        src_badge = _make_badge("")
        rt_badge = _make_badge("")
        drv_badge = _make_badge("", "neutral")
        meta.append(src_badge)
        meta.append(rt_badge)
        meta.append(drv_badge)
        text_col.append(meta)
        row.append(text_col)

        # Quick jump button
        jump_btn = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Jump to save folder")
        jump_btn.add_css_class("flat")
        jump_btn.set_valign(Gtk.Align.CENTER)
        jump_btn.connect("clicked", self._on_quick_jump_clicked)
        row.append(jump_btn)

        # Attach widget refs for fast bind
        row._refs = {
            "thumb_stack": thumb_stack,
            "ph_box": ph_box,
            "ph_lbl": ph_lbl,
            "pic": pic,
            "title": title,
            "id_lbl": id_lbl,
            "src_badge": src_badge,
            "rt_badge": rt_badge,
            "drv_badge": drv_badge,
            "jump_btn": jump_btn,
            "bind_token": 0,
        }
        item.set_child(row)

    def _on_row_bind(self, _factory, item: Gtk.ListItem):
        gitem: GameItem = item.get_item()
        game = gitem.game
        row = item.get_child()
        r = row._refs
        r["bind_token"] += 1
        token = r["bind_token"]
        r["jump_btn"]._game = game

        r["title"].set_label(game.name)
        r["id_lbl"].set_label(f"#{game.appid}")

        # Source badge
        sb = r["src_badge"]
        sb.remove_css_class("steam")
        sb.remove_css_class("nonsteam")
        if game.kind == "steam":
            sb.set_label("Steam")
            sb.add_css_class("steam")
        else:
            sb.set_label("Non-Steam")
            sb.add_css_class("nonsteam")

        # Runtime badge
        rb = r["rt_badge"]
        rb.remove_css_class("proton")
        rb.remove_css_class("native")
        if game.runtime == "proton":
            rb.set_label("Proton")
            rb.add_css_class("proton")
        else:
            rb.set_label("Native")
            rb.add_css_class("native")

        # Drive / Remote badge
        db = r["drv_badge"]
        db.remove_css_class("remote")
        db.remove_css_class("neutral")
        if game.is_remote:
            db.set_label(f"Remote: {game.remote_device.name}")
            db.add_css_class("remote")
            db.set_visible(True)
            r["jump_btn"].set_tooltip_text(f"Open remote backups on {game.remote_device.name}")
        else:
            drv = _drive_label(game)
            if drv:
                db.set_label(drv)
                db.add_css_class("neutral")
                db.set_visible(True)
            else:
                db.set_visible(False)
            r["jump_btn"].set_tooltip_text("Jump to save folder")

        # Placeholder setup
        ph = r["ph_box"]
        for i in range(8):
            ph.remove_css_class(f"ph-{i}")
        ph.add_css_class(_ph_class(game))
        r["ph_lbl"].set_label(_monogram(game.name))

        art_path = game.art.get("header") or game.art.get("hero") or game.art.get("portrait") or ""
        if art_path:
            tex = self.images.get(art_path, 192, 90, lambda t, tok=token, refs=r: self._apply_thumb(refs, tok, t))
            if tex is not None:
                r["pic"].set_paintable(tex)
                r["thumb_stack"].set_visible_child_name("img")
            else:
                r["thumb_stack"].set_visible_child_name("ph")
        else:
            r["pic"].set_paintable(None)
            r["thumb_stack"].set_visible_child_name("ph")
            if game.is_remote:
                slots = getattr(game, "remote_art_slots", []) or []
                slot = "header" if "header" in slots else ("hero" if "hero" in slots else ("portrait" if "portrait" in slots else ""))
                if slot:
                    self._fetch_remote_thumb_async(game, slot, r, token)

    def _fetch_remote_thumb_async(self, game: Game, slot: str, refs: dict, token: int):
        def worker():
            path = RemoteAgentClient(game.remote_device).fetch_art(game.kind, game.appid, slot)
            if not path:
                return
            game.art[slot] = path
            GLib.idle_add(self._on_remote_thumb_ready, path, refs, token)

        self._pool.submit(worker)

    def _on_remote_thumb_ready(self, path: str, refs: dict, token: int):
        if refs["bind_token"] != token:
            return False
        tex = self.images.get(path, 192, 90, lambda t, tok=token, r=refs: self._apply_thumb(r, tok, t))
        if tex is not None:
            self._apply_thumb(refs, token, tex)
        return False

    @staticmethod
    def _apply_thumb(refs, token, texture):
        if refs["bind_token"] != token or texture is None:
            return
        refs["pic"].set_paintable(texture)
        refs["thumb_stack"].set_visible_child_name("img")

    # --------------------------------------------------------------- scanning
    def _initial_load(self):
        def worker():
            self.manifest.load_cache()
            self.scanner.scan()
            GLib.idle_add(self._on_scan_finished, None, True)

        self._pool.submit(worker)

    def rescan_all(self, on_done=None):
        self._list_stack.set_visible_child_name("loading")
        self._count_label.set_label("Scanning libraries & drives…")
        self._reports.clear()

        def worker():
            self.scanner = SteamScanner(extra_libraries=self.config.extra_libraries)
            self.scanner.scan()
            self.resolver = SaveResolver(self.scanner, self.manifest)
            self.transfers = SaveTransferManager(self.scanner, self.resolver, self.backups)
            GLib.idle_add(self._on_scan_finished, on_done, False)

        self._pool.submit(worker)

    def _on_scan_finished(self, on_done, check_manifest: bool):
        self._all_games = list(self.scanner.games)
        self._rebuild_device_dropdown()
        self._rebuild_drive_dropdown()
        self._apply_filters()

        online_libs = [l for l in self.scanner.libraries if l.online]
        if self._selected:
            match = next((g for g in self._all_games if g.uid == self._selected.uid), None)
            if match:
                self._select_game(match, force=True)
            else:
                self._selected = None
                self._detail_stack.set_visible_child_name("welcome")

        if not self._selected and self._store.get_n_items() > 0:
            self._selection.set_selected(0)

        if not online_libs:
            self._welcome_status.set_description(
                "No Steam libraries were detected automatically. Open Drives & Libraries from the "
                "header bar to add your SteamLibrary folder."
            )

        if on_done:
            on_done()

        if check_manifest and self.manifest.stale:
            self.update_manifest(force=False)
        if check_manifest and self.config.auto_check_updates:
            self._check_updates_background()
        self._refresh_remote_games()
        return False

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
                    raw_games = RemoteAgentClient(dev).list_games(include_tools=False)
                    for rg in raw_games:
                        g = game_from_remote_dict(rg, dev)
                        # Reuse local Steam librarycache art if available (zero network)
                        if g.kind == "steam":
                            g.art.update(self.scanner._library_cache_art(g.appid))
                        fetched.append(g)
                except Exception:
                    continue
            GLib.idle_add(self._on_remote_games_loaded, fetched)

        self._pool.submit(worker)

    def _on_remote_games_loaded(self, games: list[Game]):
        self._remote_games = games
        self._rebuild_device_dropdown()
        self._rebuild_drive_dropdown()
        self._apply_filters()
        return False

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
                    GLib.idle_add(self._notify_auto_pulled, info)
                    return
                except Exception:
                    pass
            GLib.idle_add(self._notify_update_available, info)

        self._pool.submit(worker)

    def _notify_auto_pulled(self, info: UpdateInfo):
        self.toast("Update downloaded in the background. Restart Steam Save Finder to apply.")
        return False

    def _notify_update_available(self, info: UpdateInfo):
        lead = info.highlights[0] if info.highlights else "A new version is ready"
        if len(lead) > 52:
            lead = lead[:49] + "..."
        toast = Adw.Toast(title=f"Update available: {lead}", timeout=8)
        toast.set_button_label("What's New")
        toast.connect("button-clicked", lambda *_: self._open_update_dialog(info))
        self._toast_overlay.add_toast(toast)
        return False

    def update_manifest(self, force: bool = False):
        if self._updating_manifest:
            return
        self._updating_manifest = True
        self._db_progress_box.set_visible(True)
        self._db_progress_label.set_label("Updating save-location database…")
        self._db_progress.set_fraction(0.05)

        def on_progress(frac, text):
            GLib.idle_add(self._set_db_progress, frac, text)

        def worker():
            ok = self.manifest.update(progress=on_progress, force=force)
            GLib.idle_add(self._on_manifest_updated, ok, force)

        self._pool.submit(worker)

    def _set_db_progress(self, frac: float, text: str):
        self._db_progress.set_fraction(max(0.0, min(1.0, frac)))
        self._db_progress_label.set_label(text)
        return False

    def _on_manifest_updated(self, ok: bool, user_triggered: bool):
        self._updating_manifest = False
        self._db_progress_box.set_visible(False)
        if ok:
            self._reports.clear()
            if self._selected:
                self._select_game(self._selected, force=True)
            if user_triggered:
                self.toast(f"Save database updated ({len(self.manifest.games):,} games)")
        elif user_triggered and self.manifest.error:
            self.toast(self.manifest.error)
        return False

    # --------------------------------------------------------------- filtering
    @staticmethod
    def _dev_key(dev: RemoteDevice) -> str:
        return dev.device_id or f"{dev.host}:{dev.port}"

    def _rebuild_device_dropdown(self):
        saved = self.get_saved_devices()
        has_remote = bool(saved or self._remote_games)
        self._device_dd.set_visible(has_remote)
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
        self._device_dd.set_model(Gtk.StringList.new(labels))
        if prev in keys:
            self._device_dd.set_selected(keys.index(prev))
        else:
            self._device_filter = "all"
            self._device_dd.set_selected(0)

    def _active_device_games(self) -> list[Game]:
        show_tools = self.config.show_tools
        local_base = [g for g in self._all_games if show_tools or not g.is_tool]
        if self._device_filter == "local":
            return local_base
        if self._device_filter == "all":
            return local_base + list(self._remote_games)
        return [g for g in self._remote_games if self._dev_key(g.remote_device) == self._device_filter]

    def _rebuild_drive_dropdown(self):
        mounts: dict[str, int] = {}
        for g in self._active_device_games():
            mp = g.library.mount if g.library and g.library.mount else "/"
            mounts[mp] = mounts.get(mp, 0) + 1

        keys = ["all"]
        labels = ["All Drives"]
        for mp in sorted(mounts.keys(), key=lambda m: (m != "/", m)):
            keys.append(mp)
            pretty = "Default Drive (/)" if mp == "/" else mp
            labels.append(f"{pretty} ({mounts[mp]})")

        prev = self._drive_filter
        self._drive_keys = keys
        self._drive_dd.set_model(Gtk.StringList.new(labels))
        if prev in keys:
            self._drive_dd.set_selected(keys.index(prev))
        else:
            self._drive_filter = "all"
            self._drive_dd.set_selected(0)

    def _apply_filters(self):
        q = self._search.get_text().strip().lower()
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
                gmp = g.library.mount if g.library and g.library.mount else "/"
                if gmp != drv:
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

        selected_uid = self._selected.uid if self._selected else None
        self._store.splice(0, self._store.get_n_items(), [GameItem(g) for g in filtered])

        if selected_uid:
            for idx, g in enumerate(filtered):
                if g.uid == selected_uid:
                    self._selection.set_selected(idx)
                    break

        drives_count = len({(g.library.mount if g.library and g.library.mount else "/") for g in base})
        if len(filtered) == len(base):
            self._count_label.set_label(
                f"{len(base)} game{'s' if len(base) != 1 else ''} · "
                f"{drives_count} drive{'s' if drives_count != 1 else ''}"
            )
        else:
            self._count_label.set_label(f"{len(filtered)} of {len(base)} games shown")

        self._list_stack.set_visible_child_name("list" if filtered else "empty")

    # --------------------------------------------------------------- events
    def _on_chip_toggled(self, btn: Gtk.ToggleButton, key: str):
        if btn.get_active():
            self._filter_mode = key
            self._apply_filters()

    def _on_device_changed(self, dd: Gtk.DropDown, _pspec):
        idx = dd.get_selected()
        if 0 <= idx < len(self._device_keys):
            self._device_filter = self._device_keys[idx]
            self._rebuild_drive_dropdown()
            self._apply_filters()

    def _on_drive_changed(self, dd: Gtk.DropDown, _pspec):
        idx = dd.get_selected()
        if 0 <= idx < len(self._drive_keys):
            self._drive_filter = self._drive_keys[idx]
            self._apply_filters()

    def _on_sort_changed(self, dd: Gtk.DropDown, _pspec):
        idx = dd.get_selected()
        if 0 <= idx < len(self._sort_keys):
            self.config.sort_by = self._sort_keys[idx]
            self.config.save()
            self._apply_filters()

    def _on_toggle_tools(self, action: Gio.SimpleAction, value: GLib.Variant):
        action.set_state(value)
        self.config.show_tools = value.get_boolean()
        self.config.save()
        self._rebuild_drive_dropdown()
        self._apply_filters()

    def _on_selection_changed(self, selection: Gtk.SingleSelection, _pos, _n):
        item = selection.get_selected_item()
        if isinstance(item, GameItem):
            self._select_game(item.game)
            self._split.set_show_content(True)

    def _on_row_activate(self, _listview, pos: int):
        item = self._store.get_item(pos)
        if isinstance(item, GameItem):
            self._jump_to_game_saves(item.game)

    def _on_quick_jump_clicked(self, btn: Gtk.Button):
        game: Game | None = getattr(btn, "_game", None)
        if game:
            self._jump_to_game_saves(game)

    def _jump_to_game_saves(self, game: Game):
        if game.is_remote:
            self._open_remote_backups_dialog(game)
            return
        cached = self._reports.get(game.uid)
        if cached:
            self._open_best_for_game(game, cached)
            return

        def worker():
            rep = self.resolver.resolve(game)
            GLib.idle_add(self._on_quick_jump_resolved, game, rep)

        self._pool.submit(worker)

    def _on_quick_jump_resolved(self, game: Game, report: SaveReport):
        self._reports[game.uid] = report
        if self._selected and self._selected.uid == game.uid:
            self._render_detail(game, report)
        self._open_best_for_game(game, report)
        return False

    def _open_best_for_game(self, game: Game, report: SaveReport):
        best = report.best
        if best:
            self.open_folder(best.path, best.highlight)
        elif game.prefix:
            user_dir = os.path.join(game.prefix, "drive_c", "users", "steamuser")
            self.open_folder(user_dir if os.path.isdir(user_dir) else game.prefix)
            self.toast("No save folder detected yet — opened Proton user folder")
        elif game.install_dir:
            self.open_folder(game.install_dir)
            self.toast("No save folder detected yet — opened game install folder")
        else:
            self.toast(f"No save folder found yet for {game.name}")

    def _on_rescan_current_game(self, _btn):
        if self._selected:
            self._reports.pop(self._selected.uid, None)
            self._select_game(self._selected, force=True)
            self.toast("Re-scanned save locations")

    def _on_open_store(self, _btn):
        if self._selected and self._selected.store_uri:
            open_uri(self._selected.store_uri)

    # --------------------------------------------------------------- detail view
    def _select_game(self, game: Game, force: bool = False):
        if not force and self._selected and self._selected.uid == game.uid:
            return
        self._selected = game
        self._detail_gen += 1
        gen = self._detail_gen

        self._detail_title.set_title(game.name)
        self._detail_title.set_subtitle(f"App ID {game.appid} · {game.category}")
        self._rescan_game_btn.set_visible(True)
        self._store_btn.set_visible(bool(game.store_uri))
        self._detail_stack.set_visible_child_name("detail")

        cached = self._reports.get(game.uid)
        if cached is not None:
            self._render_detail(game, cached)
            return

        # Render skeleton immediately with spinner while resolving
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
            GLib.idle_add(self._on_detail_resolved, gen, game, rep)

        self._pool.submit(worker)

    def _on_detail_resolved(self, gen: int, game: Game, report: SaveReport):
        self._reports[game.uid] = report
        if gen == self._detail_gen:
            self._render_detail(game, report)
        return False

    def _clear_detail(self):
        child = self._detail_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self._detail_box.remove(child)
            child = nxt

    def _render_detail(self, game: Game, report: SaveReport | None):
        self._clear_detail()
        gen = self._detail_gen

        # 1. Hero banner card
        hero_card = Gtk.Box()
        hero_card.add_css_class("card")
        hero_card.add_css_class("hero")
        hero_card.set_overflow(Gtk.Overflow.HIDDEN)

        overlay = Gtk.Overlay(hexpand=True)
        hero_card.append(overlay)

        art_path = game.art.get("hero") or game.art.get("header") or ""
        bg = Gtk.Box(hexpand=True, vexpand=True)
        bg.add_css_class(_ph_class(game))
        bg.set_size_request(-1, 210)
        overlay.set_child(bg)

        if art_path:
            hero_pic = Gtk.Picture(hexpand=True, vexpand=True)
            hero_pic.set_content_fit(Gtk.ContentFit.COVER)
            hero_pic.set_size_request(-1, 210)
            tex = self.images.get(
                art_path, 0, 0,
                lambda t, p=hero_pic, g=gen: p.set_paintable(t) if t and self._detail_gen == g else None,
            )
            if tex:
                hero_pic.set_paintable(tex)
            overlay.add_overlay(hero_pic)
        elif game.is_remote:
            slots = getattr(game, "remote_art_slots", []) or []
            slot = "hero" if "hero" in slots else ("header" if "header" in slots else "")
            if slot:
                hero_pic = Gtk.Picture(hexpand=True, vexpand=True)
                hero_pic.set_content_fit(Gtk.ContentFit.COVER)
                hero_pic.set_size_request(-1, 210)
                overlay.add_overlay(hero_pic)

                def _fetch_hero():
                    p = RemoteAgentClient(game.remote_device).fetch_art(game.kind, game.appid, slot)
                    if not p:
                        return
                    game.art[slot] = p
                    GLib.idle_add(
                        lambda: (
                            self.images.get(
                                p, 0, 0,
                                lambda t, pic=hero_pic, g=gen: pic.set_paintable(t) if t and self._detail_gen == g else None,
                            ),
                            False,
                        )[1]
                    )

                self._pool.submit(_fetch_hero)

        shade = Gtk.Box(hexpand=True, vexpand=True)
        shade.add_css_class("hero-shade")
        overlay.add_overlay(shade)

        hero_info = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8,
            valign=Gtk.Align.END,
            halign=Gtk.Align.FILL,
        )
        hero_info.set_margin_start(22)
        hero_info.set_margin_end(22)
        hero_info.set_margin_bottom(18)
        hero_info.set_margin_top(24)

        badges = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        if game.is_remote:
            badges.append(_make_badge(f"Remote · {game.remote_device.name}", "on-hero"))
        badges.append(_make_badge("Steam" if game.kind == "steam" else "Non-Steam", "on-hero"))
        badges.append(_make_badge("Proton" if game.runtime == "proton" else "Native Linux", "on-hero"))
        if game.compat_tool:
            badges.append(_make_badge(game.compat_tool, "on-hero"))
        drv = _drive_label(game)
        if drv:
            badges.append(_make_badge(f"Drive: {drv}", "on-hero"))
        hero_info.append(badges)

        title_lbl = Gtk.Label(label=game.name, xalign=0, wrap=True)
        title_lbl.add_css_class("hero-title")
        hero_info.append(title_lbl)

        sub_parts = [f"App ID: {game.appid}"]
        if report and report.detected_steam_id and report.detected_steam_id != game.appid:
            sub_parts.append(f"Detected Steam ID: {report.detected_steam_id}")
        if game.size_on_disk:
            sub_parts.append(format_bytes(game.size_on_disk))
        if game.last_played:
            sub_parts.append(f"Last played {format_timestamp(game.last_played)}")
        sub_lbl = Gtk.Label(label=" · ".join(sub_parts), xalign=0, wrap=True)
        sub_lbl.add_css_class("hero-sub")
        hero_info.append(sub_lbl)

        overlay.add_overlay(hero_info)
        self._detail_box.append(hero_card)

        # 2. Action Bar
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        actions.add_css_class("action-bar")

        best = report.best if report else None
        if game.is_remote:
            rbk_btn = self._icon_label_button("document-save-symbolic", "Remote Backups & Restore")
            rbk_btn.add_css_class("suggested-action")
            rbk_btn.add_css_class("pill")
            rbk_btn.connect("clicked", lambda _b, g=game: self._open_remote_backups_dialog(g))
            actions.append(rbk_btn)

            pull_btn = self._icon_label_button("document-save-as-symbolic", "Pull to This PC")
            pull_btn.add_css_class("pill")
            pull_btn.connect("clicked", lambda _b, g=game: self._sync_from_remote_game(g, direction=1))
            actions.append(pull_btn)

            push_btn = self._icon_label_button("document-send-symbolic", "Push from This PC")
            push_btn.add_css_class("pill")
            push_btn.connect("clicked", lambda _b, g=game: self._sync_from_remote_game(g, direction=0))
            actions.append(push_btn)

            dl_zip_btn = self._icon_label_button("folder-download-symbolic", "Download Saves (.zip)")
            dl_zip_btn.add_css_class("pill")
            dl_zip_btn.set_tooltip_text("Download this remote game's saves to any local PC folder (no local install needed)")
            dl_zip_btn.connect("clicked", lambda _b, g=game: self._download_remote_saves_zip(g))
            actions.append(dl_zip_btn)

            copy_id_btn = self._icon_label_button("edit-copy-symbolic", f"Copy ID ({game.appid})")
            copy_id_btn.add_css_class("pill")
            copy_id_btn.connect("clicked", lambda _b, i=str(game.appid): self.copy_text(i, f"Copied App ID {i}"))
            actions.append(copy_id_btn)
        else:
            if best:
                jump_btn = self._icon_label_button("folder-open-symbolic", "Jump to Save Folder")
                jump_btn.add_css_class("suggested-action")
                jump_btn.add_css_class("pill")
                jump_btn.set_tooltip_text(pretty_path(best.path))
                jump_btn.connect("clicked", lambda _b, l=best: self.open_folder(l.path, l.highlight))
                actions.append(jump_btn)
            elif report is None:
                busy_btn = Gtk.Button(label="Locating saves…", sensitive=False)
                busy_btn.add_css_class("pill")
                actions.append(busy_btn)

            if game.install_dir and os.path.isdir(game.install_dir):
                inst_btn = self._icon_label_button("applications-games-symbolic", "Game Folder")
                inst_btn.add_css_class("pill")
                inst_btn.set_tooltip_text(pretty_path(game.install_dir))
                inst_btn.connect("clicked", lambda _b, p=game.install_dir: self.open_folder(p))
                actions.append(inst_btn)

            if game.prefix:
                user_dir = os.path.join(game.prefix, "drive_c", "users", "steamuser")
                pfx_target = user_dir if os.path.isdir(user_dir) else game.prefix
                pfx_btn = self._icon_label_button("folder-templates-symbolic", "Proton Prefix")
                pfx_btn.add_css_class("pill")
                pfx_btn.set_tooltip_text(pretty_path(pfx_target))
                pfx_btn.connect("clicked", lambda _b, p=pfx_target: self.open_folder(p))
                actions.append(pfx_btn)

            if report is not None:
                existing_backups = self.backups.list_backups(game)
                bk_label = f"Backup & Restore ({len(existing_backups)})" if existing_backups else "Backup & Restore"
                bk_btn = self._icon_label_button("document-save-symbolic", bk_label)
                bk_btn.add_css_class("pill")
                bk_btn.set_tooltip_text("Create or restore compressed save backups for this game")
                bk_btn.connect("clicked", lambda _b, g=game, r=report: self._open_backup_dialog(g, r))
                actions.append(bk_btn)

                if game.kind == "shortcut" and report.found:
                    tr_btn = self._icon_label_button("mail-forward-symbolic", "Transfer to Steam…")
                    tr_btn.add_css_class("pill")
                    tr_btn.set_tooltip_text("Transfer saves from this non-Steam game to a Steam version")
                    tr_btn.connect("clicked", lambda _b, g=game, r=report: self._open_transfer_dialog(g, r))
                    actions.append(tr_btn)

                sync_btn = self._icon_label_button("network-workgroup-symbolic", "Device Sync")
                sync_btn.add_css_class("pill")
                sync_btn.set_tooltip_text("Push or pull saves directly with a Steam Deck or remote PC")
                sync_btn.connect("clicked", lambda _b, g=game, r=report: self._open_device_sync_dialog(g, r))
                actions.append(sync_btn)

            copy_id_btn = self._icon_label_button("edit-copy-symbolic", f"Copy ID ({game.appid})")
            copy_id_btn.add_css_class("pill")
            copy_id_btn.connect("clicked", lambda _b, i=str(game.appid): self.copy_text(i, f"Copied App ID {i}"))
            actions.append(copy_id_btn)

            launch_btn = Gtk.Button(icon_name="media-playback-start-symbolic", tooltip_text="Launch via Steam")
            launch_btn.add_css_class("circular")
            launch_btn.connect("clicked", lambda _b, u=game.run_uri: self._launch_game(u, game.name))
            actions.append(launch_btn)

        action_scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
                                           vscrollbar_policy=Gtk.PolicyType.NEVER)
        action_scroll.set_child(actions)
        self._detail_box.append(action_scroll)

        # 3. Save Locations section
        if report is None:
            spin_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10,
                               halign=Gtk.Align.CENTER)
            spin_box.set_margin_top(16)
            spin_box.set_margin_bottom(16)
            spin = Gtk.Spinner(spinning=True)
            spin_box.append(spin)
            spin_box.append(Gtk.Label(label="Scanning save locations…"))
            self._detail_box.append(spin_box)
        else:
            # Show cross-version transfer callout when a matching Steam / Non-Steam pair exists (local games)
            if not game.is_remote:
                transfer_banner = self._build_transfer_callout(game, report)
                if transfer_banner is not None:
                    self._detail_box.append(transfer_banner)

            found = report.found
            if found:
                self._detail_box.append(self._build_primary_save_card(found[0], is_remote=game.is_remote))
                if len(found) > 1:
                    self._detail_box.append(self._build_locations_group(
                        _escape("Other Detected Save & Config Locations"), found[1:], is_remote=game.is_remote
                    ))
            else:
                self._detail_box.append(self._build_no_saves_card(game, report))

            if report.missing:
                self._detail_box.append(self._build_missing_group(report.missing))

        # 4. Game & Storage Details group
        self._detail_box.append(self._build_details_group(game, report))

    @staticmethod
    def _icon_label_button(icon_name: str, label: str) -> Gtk.Button:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.append(Gtk.Image.new_from_icon_name(icon_name))
        box.append(Gtk.Label(label=label))
        btn = Gtk.Button()
        btn.set_child(box)
        return btn

    def _build_primary_save_card(self, loc: SaveLocation, is_remote: bool = False) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("card")
        card.add_css_class("best-card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        eyebrow = Gtk.Label(
            label="PRIMARY REMOTE SAVE LOCATION" if is_remote else "PRIMARY SAVE LOCATION",
            xalign=0,
            hexpand=True,
        )
        eyebrow.add_css_class("eyebrow")
        top.append(eyebrow)
        if is_remote:
            top.append(_make_badge("Remote", "remote"))
        top.append(_make_badge(SOURCE_LABELS.get(loc.source, loc.source), "success"))
        if loc.is_config_only:
            top.append(_make_badge("Config", "warning"))
        card.append(top)

        path_lbl = Gtk.Label(label=loc.path if is_remote else pretty_path(loc.path), xalign=0, wrap=True, selectable=True)
        path_lbl.set_wrap_mode(Pango.WrapMode.CHAR)
        path_lbl.add_css_class("best-path")
        card.append(path_lbl)

        meta_parts = []
        if loc.files:
            meta_parts.append(f"{loc.files:,} file{'s' if loc.files != 1 else ''}")
        if loc.size:
            meta_parts.append(format_bytes(loc.size))
        if loc.modified:
            meta_parts.append(f"Modified {format_timestamp(loc.modified)}")
        if loc.note:
            meta_parts.append(loc.note)
        if meta_parts:
            meta_lbl = Gtk.Label(label=" · ".join(meta_parts), xalign=0, wrap=True)
            meta_lbl.add_css_class("dim-label")
            meta_lbl.add_css_class("caption")
            card.append(meta_lbl)

        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btns.set_margin_top(4)
        if not is_remote:
            open_btn = self._icon_label_button("folder-open-symbolic", "Open in File Manager")
            open_btn.add_css_class("suggested-action")
            open_btn.connect("clicked", lambda _b, l=loc: self.open_folder(l.path, l.highlight))
            btns.append(open_btn)

        copy_btn = self._icon_label_button("edit-copy-symbolic", "Copy Path")
        copy_btn.connect("clicked", lambda _b, p=loc.path: self.copy_text(p, "Copied save folder path"))
        btns.append(copy_btn)
        card.append(btns)
        return card

    def _build_locations_group(self, title: str, locs: list[SaveLocation], is_remote: bool = False) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=title)
        for loc in locs:
            row = Adw.ActionRow()
            row.set_title(_escape(loc.path if is_remote else pretty_path(loc.path)))
            row.set_title_lines(0)

            sub_parts = [SOURCE_LABELS.get(loc.source, loc.source)]
            if loc.files:
                sub_parts.append(f"{loc.files:,} file{'s' if loc.files != 1 else ''}")
            if loc.size:
                sub_parts.append(format_bytes(loc.size))
            if loc.modified:
                sub_parts.append(format_timestamp(loc.modified))
            if loc.note:
                sub_parts.append(loc.note)
            row.set_subtitle(_escape(" · ".join(sub_parts)))
            row.set_subtitle_lines(0)

            if loc.is_config_only:
                row.add_suffix(_make_badge("Config", "warning"))
            elif loc.source == "cloud":
                row.add_suffix(_make_badge("Cloud", "steam"))
            elif loc.source == "emulator":
                row.add_suffix(_make_badge("Emulator", "nonsteam"))
            else:
                row.add_suffix(_make_badge("Save", "success"))

            copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy path")
            copy_btn.add_css_class("flat")
            copy_btn.set_valign(Gtk.Align.CENTER)
            copy_btn.connect("clicked", lambda _b, p=loc.path: self.copy_text(p, "Copied path"))
            row.add_suffix(copy_btn)

            if not is_remote:
                open_btn = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Open in file manager")
                open_btn.add_css_class("flat")
                open_btn.set_valign(Gtk.Align.CENTER)
                open_btn.connect("clicked", lambda _b, l=loc: self.open_folder(l.path, l.highlight))
                row.add_suffix(open_btn)
                row.set_activatable_widget(open_btn)
            group.add(row)
        return group

    def _build_missing_group(self, locs: list[SaveLocation]) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()
        exp = Adw.ExpanderRow(
            title=f"Expected Locations Not Found on Disk ({len(locs)})",
            subtitle="Known database paths where this game stores saves once created",
        )
        for loc in locs:
            row = Adw.ActionRow(
                title=_escape(pretty_path(loc.path)),
                subtitle=_escape(loc.pattern or SOURCE_LABELS.get(loc.source, "")),
            )
            row.add_css_class("dim-row")
            copy_btn = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy path")
            copy_btn.add_css_class("flat")
            copy_btn.set_valign(Gtk.Align.CENTER)
            copy_btn.connect("clicked", lambda _b, p=loc.path: self.copy_text(p, "Copied expected path"))
            row.add_suffix(copy_btn)

            open_btn = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Open nearest existing parent folder")
            open_btn.add_css_class("flat")
            open_btn.set_valign(Gtk.Align.CENTER)
            open_btn.connect("clicked", lambda _b, p=loc.path: self.open_folder(p))
            row.add_suffix(open_btn)
            exp.add_row(row)
        group.add(exp)
        return group

    def _build_no_saves_card(self, game: Game, report: SaveReport) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.add_css_class("best-card")

        title = Gtk.Label(label="No Save Files Detected on Disk Yet", xalign=0)
        title.add_css_class("heading")
        card.append(title)

        if game.runtime == "proton" and not game.prefix:
            msg = (
                "No Proton prefix exists for this game yet. Launch it once in Steam to create "
                "its compatdata prefix, then click Refresh."
            )
        elif report.missing:
            msg = (
                "We know where this game normally saves (see Expected Locations below), "
                "but no files exist there yet. It may not have been played on this machine."
            )
        else:
            msg = (
                "No save files were found in the Proton prefix, Steam Cloud cache, standard "
                "Linux config/data directories, or the game folder. You can browse the prefix "
                "or install directory directly below."
            )
        desc = Gtk.Label(label=msg, xalign=0, wrap=True)
        desc.add_css_class("dim-label")
        card.append(desc)
        return card

    def _build_details_group(self, game: Game, report: SaveReport | None) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup(title=_escape("Game & Storage Details"))

        # App ID row
        id_sub = (
            f"64-bit Shortcut GameID: {game.gameid64}"
            if game.kind == "shortcut"
            else "Official Steam App ID"
        )
        id_row = Adw.ActionRow(title=f"App ID: {game.appid}", subtitle=id_sub)
        id_row.add_prefix(Gtk.Image.new_from_icon_name("tag-symbolic"))
        cp = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy App ID")
        cp.add_css_class("flat")
        cp.set_valign(Gtk.Align.CENTER)
        cp.connect("clicked", lambda _b, v=str(game.appid): self.copy_text(v, f"Copied App ID {v}"))
        id_row.add_suffix(cp)
        group.add(id_row)

        # Detected Steam App ID for non-Steam shortcuts
        if report and report.detected_steam_id:
            nm = self.manifest.name_for_steam_id(report.detected_steam_id)
            title = f"Detected Steam App ID: {report.detected_steam_id}" + (f" ({nm})" if nm else "")
            det_row = Adw.ActionRow(
                title=_escape(title),
                subtitle=_escape(f"Found via {report.detected_from}"),
            )
            det_row.add_prefix(Gtk.Image.new_from_icon_name("emblem-ok-symbolic"))
            cp2 = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy detected Steam App ID")
            cp2.add_css_class("flat")
            cp2.set_valign(Gtk.Align.CENTER)
            cp2.connect(
                "clicked",
                lambda _b, v=str(report.detected_steam_id): self.copy_text(v, f"Copied Steam App ID {v}"),
            )
            det_row.add_suffix(cp2)
            group.add(det_row)

        # Runtime & compatibility
        rt_sub = game.compat_tool or ("Native Linux binary" if game.runtime == "native" else "Proton")
        rt_row = Adw.ActionRow(title=_escape(game.category), subtitle=_escape(rt_sub))
        rt_row.add_prefix(Gtk.Image.new_from_icon_name("applications-system-symbolic"))
        group.add(rt_row)

        # Drive / Library
        if game.library:
            mp = game.library.mount or "/"
            drv_title = "Default Drive (/)" if mp == "/" else f"Drive: {mp}"
            drv_parts = []
            if game.library.device:
                drv_parts.append(game.library.device)
            if game.library.fstype:
                drv_parts.append(game.library.fstype)
            if game.kind == "steam":
                drv_parts.append(pretty_path(game.library.path))
            drv_row = Adw.ActionRow(title=_escape(drv_title), subtitle=_escape(" · ".join(drv_parts)))
            drv_row.add_prefix(Gtk.Image.new_from_icon_name("drive-harddisk-symbolic"))
            group.add(drv_row)

        # Install folder
        if game.install_dir:
            self._add_path_row(group, "Install Directory", game.install_dir, "folder-symbolic")
        elif game.exe:
            self._add_path_row(group, "Shortcut Target", game.exe, "application-x-executable-symbolic")

        # Proton Prefix / Compatdata
        if game.compatdata:
            pfx = game.prefix or game.compatdata
            self._add_path_row(group, "Proton Compatdata Prefix", pfx, "folder-templates-symbolic")

        # Manifest match info
        if report and report.manifest_name:
            m_row = Adw.ActionRow(
                title="Save Database Match",
                subtitle=_escape(f"Matched “{report.manifest_name}” in Ludusavi / PCGamingWiki manifest"),
            )
            m_row.add_prefix(Gtk.Image.new_from_icon_name("document-properties-symbolic"))
            group.add(m_row)

        return group

    def _add_path_row(self, group: Adw.PreferencesGroup, title: str, path: str, icon: str):
        row = Adw.ActionRow(title=_escape(title), subtitle=_escape(pretty_path(path)))
        row.set_subtitle_lines(2)
        row.add_prefix(Gtk.Image.new_from_icon_name(icon))

        cp = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text="Copy path")
        cp.add_css_class("flat")
        cp.set_valign(Gtk.Align.CENTER)
        cp.connect("clicked", lambda _b, p=path: self.copy_text(p, "Copied path"))
        row.add_suffix(cp)

        if os.path.exists(path):
            target = path if os.path.isdir(path) else os.path.dirname(path)
            hl = "" if os.path.isdir(path) else path
            op = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Open in file manager")
            op.add_css_class("flat")
            op.set_valign(Gtk.Align.CENTER)
            op.connect("clicked", lambda _b, t=target, h=hl: self.open_folder(t, h))
            row.add_suffix(op)
            row.set_activatable_widget(op)

        group.add(row)

    def _build_transfer_callout(self, game: Game, report: SaveReport) -> Gtk.Widget | None:
        """If this game has a Steam <-> Non-Steam counterpart installed, surface a 1-click transfer card."""
        if game.kind == "shortcut" and report.found:
            matches = self.transfers.find_matching_steam_games(game, report, self._all_games)
            if not matches:
                return None
            top = matches[0]
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            card.add_css_class("card")
            card.add_css_class("best-card")

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
            eyebrow = Gtk.Label(label="STEAM VERSION DETECTED", xalign=0)
            eyebrow.add_css_class("eyebrow")
            col.append(eyebrow)
            title = Gtk.Label(
                label=f"{top.game.name} (Steam #{top.game.appid}) is installed",
                xalign=0,
                wrap=True,
            )
            title.add_css_class("heading")
            col.append(title)
            sub = Gtk.Label(
                label=f"{top.reason} · Transfer your non-Steam saves safely with automatic backup.",
                xalign=0,
                wrap=True,
            )
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")
            col.append(sub)
            card.append(col)

            btn = self._icon_label_button("mail-forward-symbolic", "Transfer to Steam")
            btn.add_css_class("suggested-action")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", lambda _b, g=game, r=report, t=top.game: self._open_transfer_dialog(g, r, t))
            card.append(btn)
            return card

        if game.kind == "steam":
            matches = self.transfers.find_matching_nonsteam_games(game, self._all_games)
            if not matches:
                return None
            top = matches[0]
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            card.add_css_class("card")
            card.add_css_class("best-card")

            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
            eyebrow = Gtk.Label(label="NON-STEAM VERSION DETECTED", xalign=0)
            eyebrow.add_css_class("eyebrow")
            col.append(eyebrow)
            title = Gtk.Label(
                label=f"{top.game.name} (Non-Steam #{top.game.appid}) found",
                xalign=0,
                wrap=True,
            )
            title.add_css_class("heading")
            col.append(title)
            sub = Gtk.Label(
                label=f"{top.reason} · Import saves from the non-Steam version into this Steam game.",
                xalign=0,
                wrap=True,
            )
            sub.add_css_class("dim-label")
            sub.add_css_class("caption")
            col.append(sub)
            card.append(col)

            btn = self._icon_label_button("mail-forward-symbolic", "Import Saves…")
            btn.set_valign(Gtk.Align.CENTER)
            btn.connect("clicked", lambda _b, sc=top.game, st=game: self._open_import_from_nonsteam(sc, st))
            card.append(btn)
            return card

        return None

    def _open_backup_dialog(self, game: Game, report: SaveReport):
        dlg = BackupRestoreDialog(self, game, report)
        dlg.present(self)

    def _open_transfer_dialog(self, source_game: Game, source_report: SaveReport, preselected: Game | None = None):
        dlg = TransferDialog(self, source_game, source_report, preselected_target=preselected)
        dlg.present(self)

    def _open_import_from_nonsteam(self, nonsteam_game: Game, steam_game: Game):
        cached = self._reports.get(nonsteam_game.uid)
        if cached is not None:
            self._open_transfer_dialog(nonsteam_game, cached, preselected=steam_game)
            return

        def worker():
            rep = self.resolver.resolve(nonsteam_game)
            GLib.idle_add(self._on_import_resolved, nonsteam_game, rep, steam_game)

        self._pool.submit(worker)

    def _on_import_resolved(self, nonsteam_game: Game, rep: SaveReport, steam_game: Game):
        self._reports[nonsteam_game.uid] = rep
        if not rep.found:
            show_error_dialog(
                self,
                "No Saves Found on Non-Steam Version",
                f"No save folders were detected for the non-Steam copy of “{nonsteam_game.name}”.",
            )
            return False
        self._open_transfer_dialog(nonsteam_game, rep, preselected=steam_game)
        return False

    def set_backup_dir(self, path: str):
        self.config.backup_dir = path
        self.config.save()
        self.backups = BackupManager(self.config.effective_backup_dir)
        self.transfers = SaveTransferManager(self.scanner, self.resolver, self.backups)
        self.toast(f"Backup folder set to {pretty_path(path)}")

    def _open_backups_root(self):
        path = self.config.effective_backup_dir
        try:
            os.makedirs(path, exist_ok=True)
        except OSError as exc:
            show_error_dialog(self, "Cannot Open Backup Folder", str(exc))
            return
        self.open_folder(path)

    # --------------------------------------------------------------- utilities
    def open_folder(self, path: str, highlight: str = ""):
        ok, msg = open_in_file_manager(path, highlight)
        self.toast(msg)

    def copy_text(self, text: str, toast_msg: str = "Copied to clipboard"):
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(text)
            self.toast(toast_msg)

    def _launch_game(self, uri: str, name: str):
        if open_uri(uri):
            self.toast(f"Launching {name} via Steam…")
        else:
            self.toast("Could not launch Steam URI")

    def toast(self, message: str):
        self._toast_overlay.add_toast(Adw.Toast(title=message, timeout=3))

    def _open_gdrive_dialog(self):
        dlg = GoogleDriveDialog(self)
        dlg.present(self)

    def _open_update_dialog(self, info: UpdateInfo | None = None):
        dlg = UpdateDialog(self, initial_info=info)
        dlg.present(self)

    def _open_devices_dialog(self):
        dlg = RemoteDevicesDialog(self, on_changed=self._refresh_remote_games)
        dlg.present(self)

    def _open_device_sync_dialog(
        self,
        game: Game,
        report: SaveReport,
        initial_device: RemoteDevice | None = None,
        initial_direction: int = 0,
    ):
        dlg = DeviceSyncDialog(
            self,
            game,
            report,
            initial_device=initial_device,
            initial_direction=initial_direction,
        )
        dlg.present(self)

    def _open_remote_backups_dialog(self, remote_game: Game):
        dlg = RemoteBackupsDialog(self, remote_game)
        dlg.present(self)

    def _download_remote_saves_zip(self, remote_game: Game):
        dlg = Gtk.FileDialog(title=f"Download {remote_game.name} Saves to Folder")
        dlg.select_folder(self, None, lambda d, res, g=remote_game: self._on_remote_zip_dir(d, res, g))

    def _on_remote_zip_dir(self, dlg, result, remote_game: Game):
        try:
            gfile = dlg.select_folder_finish(result)
        except GLib.Error:
            return
        if not gfile or not gfile.get_path():
            return
        dest_dir = gfile.get_path()
        self.toast(f"Downloading saves for {remote_game.name} from {remote_game.remote_device.name}...")

        def worker():
            try:
                saved = RemoteAgentClient(remote_game.remote_device).pull_zip_to_dir(
                    remote_game.kind, remote_game.appid, remote_game.name, dest_dir
                )
                GLib.idle_add(self._on_remote_zip_done, saved, None)
            except Exception as exc:
                GLib.idle_add(self._on_remote_zip_done, "", exc)

        self._pool.submit(worker)

    def _on_remote_zip_done(self, saved: str, err: Exception | None):
        if err:
            show_error_dialog(self, "Download Failed", str(err))
            return False
        self.toast(f"Saved {os.path.basename(saved)}")
        done = Adw.AlertDialog(heading="Remote Saves Downloaded", body=f"Saved archive to:\n{pretty_path(saved)}")
        done.add_response("open", "Open Folder")
        done.add_response("ok", "Done")
        done.set_response_appearance("open", Adw.ResponseAppearance.SUGGESTED)
        done.set_default_response("ok")
        done.connect(
            "response",
            lambda _d, r: self.open_folder(os.path.dirname(saved), saved) if r == "open" else None,
        )
        done.present(self)
        return False

    def _sync_from_remote_game(self, remote_game: Game, direction: int = 1):
        """Find the matching local game on this PC and open DeviceSyncDialog pre-configured."""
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
            show_error_dialog(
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
        )
        self.local_agent.start()

    def stop_local_agent(self):
        if self.local_agent:
            self.local_agent.stop()
            self.local_agent = None

    def _open_drives_dialog(self):
        dlg = LibrariesDialog(self)
        dlg.present(self)

    def _show_about(self):
        about = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            developer_name=AUTHOR,
            developers=[AUTHOR],
            copyright=f"© 2026 {AUTHOR}",
            version=VERSION,
            comments=(
                "Browse installed Steam and non-Steam games across all drives, inspect their "
                "App IDs and Proton/Native runtime, jump straight to save files, manage backups, "
                "and transfer saves from non-Steam to Steam versions."
            ),
            license_type=Gtk.License.MIT_X11,
        )
        about.present(self)

    def _on_close(self, _win):
        w, h = self.get_default_size()
        if w > 0 and h > 0:
            self.config.window_width = w
            self.config.window_height = h
            self.config.save()
        if self.local_agent:
            self.local_agent.stop()
        self.images.shutdown()
        self._pool.shutdown(wait=False, cancel_futures=True)
        return False


# --------------------------------------------------------------- application


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_startup(self):
        Adw.Application.do_startup(self)
        self._load_icons()
        self._load_css()
        self.set_accels_for_action("win.refresh", ["<Primary>r", "F5"])
        self.set_accels_for_action("win.focus-search", ["<Primary>f", "<Primary>k"])
        self.set_accels_for_action("win.drives", ["<Primary>d"])

    def _load_icons(self):
        display = Gdk.Display.get_default()
        if display:
            root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
            icon_dir = os.path.join(root, "assets", "icons")
            if os.path.isdir(icon_dir):
                theme = Gtk.IconTheme.get_for_display(display)
                theme.add_search_path(icon_dir)
        Gtk.Window.set_default_icon_name(APP_ID)

    def _load_css(self):
        css_path = os.path.join(os.path.dirname(__file__), "style.css")
        provider = Gtk.CssProvider()
        try:
            provider.load_from_path(css_path)
            display = Gdk.Display.get_default()
            if display:
                Gtk.StyleContext.add_provider_for_display(
                    display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )
        except Exception:
            pass

    def do_activate(self):
        win = self.props.active_window
        if not win:
            win = MainWindow(self)
        win.present()


def main(argv=None) -> int:
    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_NAME)
    app = Application()
    return app.run(argv)
