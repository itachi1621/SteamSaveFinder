<div align="center">

<img src="assets/io.github.steamsavefinder.SteamSaveFinder.svg" alt="Steam Save Finder Icon" width="112" height="112"/>

# Steam Save Finder (Windows Edition)

**Find, back up, restore, and transfer your Steam and non-Steam game saves across every Windows drive.**

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011-0078d4?style=flat-square&logo=windows&logoColor=white)](https://github.com/itachi1621/SteamSaveFinder/releases)
[![Linux](https://img.shields.io/badge/Linux%20Edition-main%20branch-3584e4?style=flat-square&logo=linux&logoColor=white)](https://github.com/itachi1621/SteamSaveFinder/tree/main)
[![Releases](https://img.shields.io/github/v/release/itachi1621/SteamSaveFinder?style=flat-square&color=2ec27e)](https://github.com/itachi1621/SteamSaveFinder/releases)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)](#-quick-start)
[![License](https://img.shields.io/badge/License-MIT-613583?style=flat-square)](LICENSE)

[⬇️ Download .exe](https://github.com/itachi1621/SteamSaveFinder/releases) · [🚀 Quick Start](#-quick-start) · [✨ Features](#-features) · [☁️ Google Drive Sync](#-optional-google-drive-sync) · [🛠️ Build Locally](#-build-a-single-file-exe)

</div>

---

## ✨ Features

| Feature | What it does |
| :--- | :--- |
| 💾 **Registry & Multi-Drive Discovery** | Reads Steam's install path from the Windows Registry, parses `libraryfolders.vdf`, and auto-detects extra `SteamLibrary` folders across all fixed and removable drives (`C:\`, `D:\`, `E:\`, etc.) with drive labels and filesystems. |
| 🎮 **Steam & Non-Steam Support** | Lists all Steam games and non-Steam shortcuts (`shortcuts.vdf`) with their App IDs, 64-bit shortcut GameIDs, and auto-detected Steam App IDs (`steam_appid.txt` / emulator configs). |
| 🔍 **Windows Known Folders & Save DB** | Uses the [Ludusavi / PCGamingWiki database](https://github.com/mtkennerly/ludusavi-manifest) (~22,000+ games) + `SHGetKnownFolderPath` (handles relocated/OneDrive `Documents`, `AppData`, `LocalLow`, `Saved Games`, `ProgramData`), Steam Cloud `userdata`, and App-ID-filtered emulator saves (GSE, Goldberg, RUNE, CODEX). |
| 📂 **One-Click Explorer Jump** | Opens save folders directly in Windows File Explorer and highlights exact save files with `explorer /select,<file>`. |
| 🗜️ **Backup & Restore** | Creates integrity-verified `.zip` snapshots in `%LOCALAPPDATA%\SteamSaveFinder\backups` (configurable) and restores in **Merge** or **Clean Replace** mode with an automatic safety backup taken first. |
| ☁️ **Optional Google Drive Sync** | Link your Google account (`drive.file` least-privilege scope) to upload backups to `SteamSaveFinder Backups`, auto-upload new snapshots, download locally, or restore directly from Drive. |
| 🔀 **Non-Steam to Steam Transfer** | Automatically matches Non-Steam and Steam versions of the same title, maps emulator/in-game saves to Steam Cloud or the Steam version's save folder, detects already-shared `AppData` paths, and backs up existing Steam saves before copying. |
| 📡 **Steam Deck & LAN Sync** | Automatically discovers Steam Save Finder agents running on your Steam Deck or other PCs on your LAN (with optional PIN pairing) to push or pull saves directly between Windows and Steam Deck. |
| 🔄 **Built-in Auto Updater** | Checks GitHub Releases on startup, downloads new `SteamSaveFinder.exe` releases with SHA-256 verification and automatic self-replace (or fast-forward `git pull` for git installs). |

---

## 🚀 Quick Start

### Option 1: Download the Standalone `.exe` (Easiest)
Download **`SteamSaveFinder.exe`** directly from the [GitHub Releases](https://github.com/itachi1621/SteamSaveFinder/releases) page and double-click to run (no Python installation required).

### Option 2: Run from Source (`run_windows.bat`)
Requires **Python 3.10+** (with "Add Python to PATH" enabled):
```bat
git clone -b windows https://github.com/itachi1621/SteamSaveFinder.git
cd SteamSaveFinder
run_windows.bat
```
On first launch, `run_windows.bat` creates `.venv-win`, installs `PySide6` and `PyYAML`, and launches the app with no console window.

---

## 📡 Steam Deck & Remote Agent (LAN Sync)

Click **Devices** in the top bar to auto-discover a Steam Deck (or another PC) running the Steam Save Finder background agent on your local network, connect with or without a pairing PIN, and click **Device Sync** on any game to push or pull saves directly over your LAN.

You can also run the Windows app as a headless agent:
```bat
SteamSaveFinder.exe --agent --no-pin
```

---

## ☁️ Optional Google Drive Sync

Google Drive sync is completely optional and uses Python's standard library (OAuth 2.0 + PKCE and Drive API v3) with the least-privilege `drive.file` scope so the app can only see backups it creates inside `SteamSaveFinder Backups`.

1. Open **Menu > Google Drive Sync** (or click **Google Drive Setup** inside any game's **Backup & Restore** dialog).
2. Click **Import credentials.json...** with a Desktop OAuth client JSON from [Google Cloud Console](https://console.cloud.google.com/) (step-by-step instructions are included inside the dialog).
3. Click **Sign in with Google** and optionally enable **Auto-upload new local save backups**.

---

## 🛠️ Build a Single-File `.exe`

Double-click or run `build_windows.bat`:
```bat
build_windows.bat
```
This builds a standalone single-file executable with the embedded Windows icon at `dist\SteamSaveFinder.exe`.

Automated builds also run on GitHub Actions (`windows-latest`) on every push to `windows` and publish to **Releases** on `v*` tags.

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

Created by **itachi1621**. Released under the [MIT License](LICENSE).
