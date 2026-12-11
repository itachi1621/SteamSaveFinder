<p align="center">
  <img src="assets/io.github.steamsavefinder.SteamSaveFinder.svg" alt="Steam Save Finder Icon" width="112" height="112"/>
</p>

<h1 align="center">Steam Save Finder — Windows Edition</h1>

<p align="center">
  A modern PySide6 (Qt 6) desktop app for <strong>Windows 10 / 11</strong> (and cross-platform Linux) to list all installed <strong>Steam</strong> and <strong>non-Steam</strong> games across every drive, view their App IDs, jump straight to their save files in File Explorer, create/restore verified save backups, and safely transfer saves from non-Steam copies to Steam versions.
</p>

> Looking for the Linux GTK4 + libadwaita version? See the `main` branch.

---

## Features

### Multi-Drive Windows Game Discovery
- **Automatic Steam Registry & Multi-Drive Scanning**: Reads Steam's install path from the Windows Registry (`HKCU\Software\Valve\Steam\SteamPath` / `HKLM`), parses `libraryfolders.vdf`, and auto-discovers unregistered `SteamLibrary` folders across all fixed and removable drives (`C:\`, `D:\`, `E:\`, etc.) with drive volume labels and filesystem info.
- **Steam & Non-Steam Games**: Parses `appmanifest_*.acf` and per-user binary `shortcuts.vdf`, displays every game's **App ID** (plus 64-bit shortcut GameID and auto-detected Steam App IDs from `steam_appid.txt` or Steam emulator configs), and lets you manually add custom library folders via **Drives** (`Ctrl+D`).
- **Fast Search & Filtering**: Filter by **All / Steam / Non-Steam**, filter by **Drive** (`C:\`, `D:\`, etc.), sort by name / recently played / size / App ID, and search by title, App ID, or path.

### Smart Save-Location Detection & One-Click Explorer Jump
- Uses the community [Ludusavi / PCGamingWiki save manifest](https://github.com/mtkennerly/ludusavi-manifest) (~22,000+ games, cached locally in `%LOCALAPPDATA%\SteamSaveFinder\cache`).
- Resolves Windows Known Folders via `SHGetKnownFolderPath` (handles relocated/OneDrive `Documents`, `%APPDATA%`, `%LOCALAPPDATA%`, `AppData\LocalLow`, `Saved Games`, `ProgramData`, and `Public\Documents`).
- Detects **Steam Cloud** (`userdata\<account>\<appid>\remote`), **Steam emulator** saves (`GSE Saves`, `Goldberg SteamEmu Saves`, `RUNE`, `CODEX`, `OnlineFix`, `EMPRESS`, etc., filtered to each game's App ID), heuristic name/studio folders, and in-game save directories.
- Opens folders directly in **Windows File Explorer** — and highlights exact save files with `explorer /select,<file>`.

### Save Backup & Restore (Local + Optional Google Drive)
- **Verified `.zip` Snapshots**: Back up selected save folders into integrity-checked `.zip` archives with full restore metadata (`backup_manifest.json`) and optional labels.
- **Safe Restores**: Restore in **Merge / Overwrite** or **Clean Replace** mode, with an **automatic safety backup** taken before overwriting existing files by default.
- **Optional Google Drive Cloud Sync**: Connect your Google account using a Desktop OAuth `credentials.json` (least-privilege `drive.file` scope) to upload backups to a dedicated `SteamSaveFinder Backups` folder, auto-upload new backups, download cloud backups locally, or download and restore directly.
- Stored in `%LOCALAPPDATA%\SteamSaveFinder\backups` by default (changeable to any drive/folder).

### Built-in Updater
- Automatically checks GitHub on startup for new commits (git installs) or newer GitHub Releases (standalone `SteamSaveFinder.exe`).
- Supports one-click **Pull Update & Restart** (or optional auto-pull on git installs), and automatic SHA-256 verified `.exe` self-update for standalone Windows builds.

### Non-Steam → Steam Save Transfer
- Automatically detects matching Non-Steam ↔ Steam game pairs (and also lets you pick any installed Steam game manually).
- Maps Steam emulator saves to Steam Cloud `userdata\<account>\<appid>\remote`, mirrors in-game save folders, detects when both versions on Windows already share the exact same `%APPDATA%`/`LocalLow` folder, checks free disk space, blocks overlapping paths, and creates an automatic safety backup before copying.

---

## Quick Start on Windows

### Option 1 — One-Click Launcher (`run_windows.bat`)
Requires **Python 3.10+** (with *"Add Python to PATH"* enabled).
Double-click `run_windows.bat` (or run it in Command Prompt / PowerShell):
```bat
run_windows.bat
```
On first run, it automatically creates `.venv-win`, installs `PySide6` and `PyYAML` from `requirements-windows.txt`, and launches **Steam Save Finder** with no console window.

### Option 2 — Manual Python Setup
```bat
python -m venv .venv-win
.venv-win\Scripts\activate
pip install -r requirements-windows.txt
python run_windows.py
```

### Option 3 — Build a Single-File `.exe` (`SteamSaveFinder.exe`)
Double-click or run:
```bat
build_windows.bat
```
This uses PyInstaller (`SteamSaveFinder.spec`) with the bundled multi-resolution Windows icon (`assets\steam-save-finder.ico`) to build a standalone single-file executable:
```text
dist\SteamSaveFinder.exe
```

### Option 4 — Automated GitHub Actions Build
Pushing to the `windows` branch (or running **Build Windows Single-File EXE** manually in the GitHub **Actions** tab) automatically runs unit tests on `windows-latest`, builds `SteamSaveFinder.exe` + its `.sha256` checksum, and uploads it as a downloadable artifact (and attaches it to a GitHub Release on `v*` tags).

---

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+F` / `Ctrl+K` | Focus search bar (search by title, App ID, or drive) |
| `Ctrl+R` / `F5` | Rescan all drives, Steam libraries, and non-Steam shortcuts |
| `Ctrl+D` | Open **Drives & Steam Libraries** dialog |
| Double-click game row | Jump straight to the game's primary save folder in Explorer |

---

## Project Structure

```text
SteamSaveFinder/
├── .github/workflows/build-windows.yml  # GitHub Actions single-file .exe builder
├── run_windows.py                    # Top-level Windows / PyInstaller entry point
├── run_windows.bat                   # One-click Windows venv bootstrapper & launcher
├── build_windows.bat                 # Standalone Windows .exe builder
├── SteamSaveFinder.spec              # PyInstaller spec with .ico icon & assets
├── requirements-windows.txt          # PySide6 + PyYAML dependencies
├── assets/
│   ├── steam-save-finder.ico         # Multi-resolution Windows icon (16–256px)
│   └── ...                           # SVG & PNG app icons
├── steam_save_finder/
│   ├── platform_win.py               # Windows Registry, Known Folders & logical drives
│   ├── ui_qt.py                      # Modern Windows PySide6 main window
│   ├── dialogs_qt.py                 # Drives, Backup & Restore, Transfer & About dialogs
│   ├── theme_qt.py                   # Windows 11 Fluent-inspired dark stylesheet
│   ├── steam.py                      # Multi-drive Steam & non-Steam scanner
│   ├── saves.py                      # Cross-platform save location resolver
│   ├── backup.py                     # Backup, restore & Non-Steam -> Steam transfer engine
│   ├── gdrive.py                     # Optional Google Drive OAuth 2.0 + Drive API v3 client
│   ├── updater.py                    # Git auto-pull & standalone .exe release updater
│   ├── manifest.py                   # Ludusavi / PCGamingWiki manifest downloader & cache
│   ├── vdf.py                        # Valve text VDF/ACF & binary shortcuts.vdf parsers
│   ├── config.py                     # Persistent user preferences (%APPDATA%)
│   └── desktop.py                    # Windows Explorer / Linux file manager integration
└── tests/
    ├── test_backup_transfer.py       # Backup, restore & transfer unit tests
    └── test_windows_support.py       # Windows drives, paths, Known Folders & saves tests
```

---

## Running Tests

```bash
python -m unittest discover -s tests -v
```

---

## Credits & License

Created by **itachi1621**.

Released under the [MIT License](LICENSE).
