<p align="center">
  <img src="assets/io.github.steamsavefinder.SteamSaveFinder.svg" alt="Steam Save Finder Icon" width="112" height="112"/>
</p>

<h1 align="center">Steam Save Finder</h1>

<p align="center">
  A modern GTK4 + libadwaita desktop app for Linux to list all installed <strong>Steam</strong> and <strong>non-Steam</strong> games across every drive, view their App IDs, jump straight to their save files, create/restore save backups, and safely transfer saves from non-Steam copies to Steam versions.
</p>

---

## Features

### Multi-Drive Game Discovery
- **Steam Native & Steam Proton**: Parses `libraryfolders.vdf`, `appmanifest_*.acf`, and `CompatToolMapping` (`config.vdf`) to detect whether each game runs natively on Linux or via Proton (including the specific Proton version / prefix).
- **Non-Steam Games (Proton & Native)**: Parses per-user binary `shortcuts.vdf` files, resolves custom `STEAM_COMPAT_DATA_PATH` prefixes, and even detects underlying Steam App IDs from `steam_appid.txt` or Steam emulator configs.
- **External & Secondary Drives**: Automatically discovers Steam libraries across default and non-default mounted local drives (`/mnt/*`, `/media/*`, `/run/media/*`, etc.) and lets you add custom library paths via **Drives & Libraries** (`Ctrl+D`).
- **Clear IDs & Instant Filtering**: Displays every game's **App ID** (plus 64-bit shortcut GameID and detected Steam App ID when applicable), with instant search by name, App ID, or drive, plus filter chips (**All / Steam / Non-Steam / Proton / Native**), drive filtering, and sorting.

### Smart Save-Location Detection & One-Click Jump
- Uses the community [Ludusavi / PCGamingWiki save manifest](https://github.com/mtkennerly/ludusavi-manifest) (~22,000+ games, cached locally and updated automatically in the background).
- Checks **Steam Cloud** folders (`userdata/<account>/<appid>/remote`), **Proton prefixes** (`compatdata/<id>/pfx`), **Steam emulator** save directories (GSE, Goldberg, RUNE, CODEX, etc.), **Linux native** directories (`~/.config/unity3d`, `~/.local/share`, `~/.config`, Godot, Ren'Py, etc.), and in-game save folders.
- Jump directly to any save folder (highlighting single save files via `org.freedesktop.FileManager1` / `xdg-open`), open the game's install folder or Proton `steamuser` directory, or copy IDs and paths in one click.

### Save Backup & Restore
- **Verified `.zip` Snapshots**: Back up one or more detected save folders for any game into timestamped, integrity-verified `.zip` archives containing full restore metadata (`backup_manifest.json`) and optional user notes.
- **Safe Restores**: Restore any backup in **Merge / Overwrite** or **Clean Replace** mode. By default, Steam Save Finder automatically takes a **safety backup** of your current saves before overwriting anything.
- **Configurable Storage**: Backups default to `~/.local/share/steam-save-finder/backups` and can be moved to any folder or drive from the Backup & Restore dialog.

### Non-Steam → Steam Save Transfer
- **Automatic Counterpart Matching**: When you own both a non-Steam version and a Steam version of the same title (even across different drives), Steam Save Finder detects the pair automatically via Steam App ID, database identity, or title matching — and also lets you select any installed Steam game manually.
- **Intelligent Destination Mapping**: Automatically maps source Proton prefix save paths to the exact matching relative path inside the Steam version's Proton prefix, maps Steam emulator saves to Steam Cloud `userdata/<account>/<appid>/remote`, or uses expected database save paths (plus a custom folder browser).
- **Robust Error Handling**: Validates free disk space, blocks overlapping/self-referencing paths, protects against archive path traversal (zip-slip), stages files before modifying the destination, warns if a target Steam Proton prefix hasn't been initialized yet, and automatically creates a safety backup of any existing Steam saves before transferring. Your original non-Steam saves are never deleted.

---

## Requirements

- Linux with Python 3.10+
- GTK 4 and libadwaita (`python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`)
- `python3-yaml` (for downloading/indexing the Ludusavi save database)

### Install Dependencies (Ubuntu / Debian)
```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-yaml
```

### Install Dependencies (Fedora)
```bash
sudo dnf install python3-gobject gtk4 libadwaita python3-pyyaml
```

### Install Dependencies (Arch Linux)
```bash
sudo pacman -S python-gobject gtk4 libadwaita python-yaml
```

---

## Quick Start

Run directly from the repository:
```bash
./steam-save-finder
# or
python3 -m steam_save_finder
```

Install the desktop entry, application icon (SVG + 256×256 PNG), and `~/.local/bin/steam-save-finder` launcher:
```bash
./install.sh
```

---

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+F` / `Ctrl+K` | Focus search bar (search by title, App ID, or drive) |
| `Ctrl+R` / `F5` | Rescan all drives, Steam libraries, and non-Steam shortcuts |
| `Ctrl+D` | Open **Drives & Libraries** dialog |
| Double-click game row | Jump straight to the game's primary save folder |

---

## Project Structure

```text
SteamSaveFinder/
├── steam-save-finder                 # Executable launcher script
├── install.sh                        # User-local desktop entry & icon installer
├── assets/
│   ├── io.github.steamsavefinder.SteamSaveFinder.svg
│   └── icons/hicolor/                # Scalable SVG & 256x256 PNG app icons
├── steam_save_finder/
│   ├── __init__.py                   # App ID & version metadata
│   ├── __main__.py                   # `python3 -m steam_save_finder` entry point
│   ├── vdf.py                        # Valve text VDF/ACF & binary shortcuts.vdf parsers
│   ├── steam.py                      # Multi-drive Steam & non-Steam game scanner
│   ├── manifest.py                   # Ludusavi / PCGamingWiki manifest downloader & cache
│   ├── saves.py                      # Multi-source save location resolver
│   ├── backup.py                     # Backup, restore & Non-Steam -> Steam transfer engine
│   ├── dialogs.py                    # Backup & Restore and Save Transfer GTK4 dialogs
│   ├── ui.py                         # Main GTK4 + libadwaita application window
│   ├── config.py                     # Persistent user preferences
│   ├── desktop.py                    # File manager reveal, URIs & formatting helpers
│   └── style.css                     # Custom libadwaita styling
└── tests/
    └── test_backup_transfer.py       # Unit tests for backup, restore, transfer & error handling
```

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## Credits & License

Created by **itachi1621**.

Released under the [MIT License](LICENSE).
