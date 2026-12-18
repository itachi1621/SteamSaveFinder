<div align="center">

<img src="assets/io.github.steamsavefinder.SteamSaveFinder.svg" alt="Steam Save Finder Icon" width="112" height="112"/>

# Steam Save Finder (Windows Edition)

**Find, back up, restore, and move your Steam and non-Steam saves across every Windows drive, PC, and Steam Deck.**

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078d4?style=flat-square&logo=windows&logoColor=white)](https://github.com/itachi1621/SteamSaveFinder/releases)
[![Linux](https://img.shields.io/badge/Linux%20Edition-main%20branch-3584e4?style=flat-square&logo=linux&logoColor=white)](https://github.com/itachi1621/SteamSaveFinder/tree/main)
[![Releases](https://img.shields.io/github/v/release/itachi1621/SteamSaveFinder?style=flat-square&color=2ec27e)](https://github.com/itachi1621/SteamSaveFinder/releases)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)](#-quick-start)
[![License](https://img.shields.io/badge/License-MIT-613583?style=flat-square)](LICENSE)

[⬇️ Download .exe](https://github.com/itachi1621/SteamSaveFinder/releases) · [🖼️ Screenshots](#-screenshots) · [🚀 Quick Start](#-quick-start) · [✨ Features](#-features) · [☁️ Google Drive](#-optional-google-drive-sync) · [🛠️ Build Locally](#-build-a-single-file-exe)

</div>

---

## 🖼️ Screenshots

<p align="center">
  <img src="assets/screenshots/main-window.png" alt="Main Window" width="900"/>
</p>

| Cloud Save Manager (Google Drive) | Bulk Upload Saves |
| :---: | :---: |
| <img src="assets/screenshots/cloud-sync.png" alt="Google Drive Cloud Sync" width="440"/> | <img src="assets/screenshots/bulk-upload.png" alt="Bulk Upload Saves" width="440"/> |

<p align="center">
  <img src="assets/screenshots/remote-devices.png" alt="Remote Devices and Steam Deck Sync" width="620"/>
</p>

---

## ✨ Features

| Feature | What it does |
| :--- | :--- |
| 💾 **Registry & Multi-Drive Discovery** | Reads Steam's install path from the Windows Registry, parses `libraryfolders.vdf`, and finds extra `SteamLibrary` folders across all fixed and removable drives (`C:\`, `D:\`, `E:\`, etc.). |
| 🎮 **Steam & Non-Steam Support** | Lists all Steam games and non-Steam shortcuts (`shortcuts.vdf`) with their App IDs, 64-bit shortcut GameIDs, and detected Steam App IDs from `steam_appid.txt` or emulator configs. |
| 🔍 **Windows Known Folders & Save DB** | Uses the [Ludusavi / PCGamingWiki database](https://github.com/mtkennerly/ludusavi-manifest) (~22,000+ games) plus `SHGetKnownFolderPath` (handles relocated or OneDrive `Documents`, `AppData`, `LocalLow`, `Saved Games`, `ProgramData`), Steam Cloud `userdata`, and emulator save folders. |
| 📂 **One-Click Explorer Jump** | Opens save folders straight in Windows File Explorer and highlights exact save files with `explorer /select,<file>`. |
| 🗜️ **Backup & Restore** | Zips save folders into `%LOCALAPPDATA%\SteamSaveFinder\backups` (configurable) and verifies the archive before saving. Restores in **Merge** or **Clean Replace** mode after taking an automatic safety backup first, maps backups from other machines (Steam Deck, Linux, Windows) to your local save folder, and warns if the game is still running. |
| ☁️ **Google Drive Sync & Bulk Upload** | Optional cloud backups via the **Cloud** button in the top bar (`drive.file` scope only). Browse all your Drive backups even for games not installed on this PC, download to any folder, push straight to a Steam Deck or remote PC, delete old backups, or bulk upload saves with **Pause**, **Resume**, and **Cancel**. |
| 🔀 **Non-Steam to Steam Transfer** | Matches Non-Steam and Steam copies of the same game, detects shared `AppData` paths, and copies saves over cleanly after backing up any existing Steam saves. |
| 📡 **Steam Deck & LAN Sync** | Auto-discovers Steam Save Finder agents on your Steam Deck or other PCs on your LAN (optional PIN pairing). Push/pull saves, send any `.zip` backup (including edited/re-zipped saves), delete remote backups, send your Google Drive login to a headless Deck, and update remote agents in one click. |
| 🔄 **Built-in Updater & Channels** | Shows clean **What's New** notes from `CHANGELOG.md`, downloads new `SteamSaveFinder.exe` releases with SHA-256 verification and automatic self-replace (or fast-forward `git pull` + Stable/Testing channel switching for git installs). |

---

## 🚀 Quick Start

### Option 1: Download the Standalone `.exe` (Easiest)
Download **`SteamSaveFinder.exe`** from [GitHub Releases](https://github.com/itachi1621/SteamSaveFinder/releases) and double-click to run (no Python needed).

### Option 2: Run from Source (`run_windows.bat`)
Requires **Python 3.10+** (with "Add Python to PATH" enabled):
```bat
git clone -b windows https://github.com/itachi1621/SteamSaveFinder.git
cd SteamSaveFinder
run_windows.bat
```
On first launch, `run_windows.bat` sets up `.venv-win`, installs `PySide6` and `PyYAML`, and opens the app cleanly without a console window.

---

## 📡 Steam Deck & Remote Agent (LAN Sync)

Click **Devices** in the top bar to find a Steam Deck (or another PC) running the Steam Save Finder background agent on your network. From there you can push/pull saves, send any local `.zip` backup back to the Deck, delete remote backups, push your Google Drive login to a headless Deck, or update the remote agent in one click.

You can also run the Windows app as a headless agent:
```bat
SteamSaveFinder.exe --agent --no-pin
```

---

## ☁️ Optional Google Drive Sync

Google Drive sync is completely optional and only uses Python's standard library (OAuth 2.0 + PKCE and Drive API v3). It asks for the `drive.file` scope, so the app can only see backups it creates inside `SteamSaveFinder Backups`.

1. Click **Cloud** in the top bar (or **Menu > Google Drive Sync**).
2. Click **Import credentials.json...** with a Desktop OAuth file from [Google Cloud Console](https://console.cloud.google.com/) (a quick 4-step guide is built into the dialog).
3. Click **Sign in with Google** and turn on **Auto-upload new local save backups** if you want new backups uploaded automatically.
4. Use **Bulk Upload Saves...** to back up and upload all (or only new) games at once, with **Pause**, **Resume**, and **Cancel**.

---

## 🛠️ Build a Single-File `.exe`

Double-click or run `build_windows.bat`:
```bat
build_windows.bat
```
This builds a standalone single-file executable with the embedded Windows icon at `dist\SteamSaveFinder.exe`.

Automated builds also run on GitHub Actions (`windows-latest`) on every push to `windows`.

---

## ⌨️ Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+F` / `Ctrl+K` | Focus search bar (search by title, App ID, or drive) |
| `Ctrl+R` / `F5` | Rescan all drives, Steam libraries, and non-Steam shortcuts |
| `Ctrl+D` | Open **Drives & Steam Libraries** dialog |
| Double-click game row | Jump straight to the game's primary save folder in Explorer |

---

## 🧪 Running Tests

```bat
python -m unittest discover -s tests -v
```

---

## 👤 Credits & License

Made by **itachi1621**. Released under the [MIT License](LICENSE).
