<div align="center">

<img src="assets/io.github.steamsavefinder.SteamSaveFinder.svg" alt="Steam Save Finder Icon" width="112" height="112"/>

# Steam Save Finder

**Find, back up, restore, and transfer your Steam and non-Steam game saves across every drive.**

[![Platform](https://img.shields.io/badge/Platform-Linux%20(GTK4)-3584e4?style=flat-square&logo=linux&logoColor=white)](https://github.com/itachi1621/SteamSaveFinder)
[![Windows](https://img.shields.io/badge/Windows%20Edition-branch%20%7C%20.exe-0078d4?style=flat-square&logo=windows&logoColor=white)](https://github.com/itachi1621/SteamSaveFinder/tree/windows)
[![Releases](https://img.shields.io/github/v/release/itachi1621/SteamSaveFinder?style=flat-square&color=2ec27e)](https://github.com/itachi1621/SteamSaveFinder/releases)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)](#-requirements)
[![License](https://img.shields.io/badge/License-MIT-613583?style=flat-square)](LICENSE)

[🚀 Quick Start](#-quick-start) · [✨ Features](#-features) · [☁️ Google Drive Sync](#-optional-google-drive-sync) · [🐳 Docker](#-running-with-docker) · [🪟 Windows Version](https://github.com/itachi1621/SteamSaveFinder/tree/windows)

</div>

---

## ✨ Features

| Feature | What it does |
| :--- | :--- |
| 💾 **Multi-Drive Discovery** | Reads Steam's `libraryfolders.vdf`, auto-detects extra libraries on mounted drives (`/mnt/*`, `/media/*`, `/run/media/*`), and lets you add custom folders via **Drives & Libraries** (`Ctrl+D`). |
| 🎮 **Steam & Non-Steam Support** | Lists **Steam Native**, **Steam Proton**, **Non-Steam Proton**, and **Non-Steam Native** games with their App IDs, 64-bit shortcut GameIDs, and auto-detected Steam App IDs (`steam_appid.txt` / emulator configs). |
| 🔍 **Smart Save Detection** | Uses the community [Ludusavi / PCGamingWiki database](https://github.com/mtkennerly/ludusavi-manifest) (~22,000+ games), Steam Cloud `userdata`, Proton prefixes (`compatdata`), Steam emulator save folders (GSE, Goldberg, RUNE, CODEX), standard Linux save dirs, and in-game folders. |
| 📂 **One-Click File Jump** | Jump straight to any save folder (highlighting single save files via `org.freedesktop.FileManager1`), open the game install folder or Proton `steamuser` directory, or copy IDs and paths in one click. |
| 🗜️ **Backup & Restore** | Snapshot save folders into integrity-verified `.zip` archives with notes, and restore in **Merge** or **Clean Replace** mode with an automatic safety backup taken first. |
| ☁️ **Optional Google Drive Sync** | Connect a Google account (`drive.file` least-privilege scope) to upload backups to `SteamSaveFinder Backups`, auto-upload new snapshots, download locally, or restore directly from Drive. |
| 🔀 **Non-Steam to Steam Transfer** | Automatically detects matching Non-Steam and Steam game pairs (even across different drives), maps Proton prefix or emulator saves to the Steam version, and backs up existing Steam saves before copying. |
| 📡 **Steam Deck & LAN Sync** | Run the lightweight background agent on your Steam Deck (`install-deck-agent.sh`, survives SteamOS updates) with automatic LAN discovery and optional PIN pairing to push or pull saves directly between PC and Deck. |
| 🔄 **Built-in Auto Updater** | Checks GitHub on startup for new commits on your current branch and supports one-click **Pull Update & Restart** or automatic fast-forward `git pull`. |

---

## 📦 Requirements

- Linux with Python 3.10+
- GTK 4 & libadwaita (`python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`)
- `python3-yaml` (for downloading and indexing the Ludusavi save database)

<details>
<summary><strong>Install system packages (Ubuntu / Debian, Fedora, Arch)</strong></summary>

**Ubuntu / Debian**
```bash
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 python3-yaml
```

**Fedora**
```bash
sudo dnf install python3-gobject gtk4 libadwaita python3-pyyaml
```

**Arch Linux**
```bash
sudo pacman -S python-gobject gtk4 libadwaita python-yaml
```

</details>

---

## 🚀 Quick Start

Run directly from the repository:
```bash
git clone https://github.com/itachi1621/SteamSaveFinder.git
cd SteamSaveFinder
./steam-save-finder
```

Install the desktop launcher, app icon (SVG + 256x256 PNG), and `~/.local/bin/steam-save-finder` command:
```bash
./install.sh
```

Uninstall the launcher, icons, and CLI symlink later (your save backups are always preserved):
```bash
./uninstall.sh          # pass --purge to also clear app config and cache
```

---

## 📡 Steam Deck & Remote Agent (LAN Sync)

You can run Steam Save Finder as a headless background service on your **Steam Deck** (or another PC) so your main app discovers it automatically on your local network and pushes/pulls saves directly without needing cloud storage.

On your **Steam Deck** (Desktop Mode terminal):
```bash
git clone https://github.com/itachi1621/SteamSaveFinder.git
cd SteamSaveFinder
./install-deck-agent.sh             # open LAN mode (no PIN)
# or require a 6-digit pairing PIN:
./install-deck-agent.sh --pin auto
```
The service installs into `~/.config/systemd/user/`, survives SteamOS updates, runs across both Gaming Mode and Desktop Mode, and automatically detects Steam Deck microSD libraries (`/run/media/mmcblk*`).

Then on your PC, click the **Remote Devices** button in the header bar (or **Device Sync** on any game) to connect and push/pull saves.

---

## ☁️ Optional Google Drive Sync

Google Drive sync is completely optional and uses only Python's standard library (OAuth 2.0 + PKCE and Drive API v3) with the least-privilege `drive.file` permission, meaning the app can only see backups it creates inside its own `SteamSaveFinder Backups` folder.

1. Open **Menu > Google Drive Sync** (or click **Google Drive Setup** inside any game's **Backup & Restore** dialog).
2. Click **Import credentials.json...** using a free Desktop OAuth client file from [Google Cloud Console](https://console.cloud.google.com/) (a quick 4-step guide is built into the dialog).
3. Click **Sign in with Google** and optionally enable **Auto-upload New Backups**.

---

## 🐳 Running with Docker

Pull the prebuilt image from GitHub Container Registry (or build locally with `docker build -t steam-save-finder .`):
```bash
docker pull ghcr.io/itachi1621/steamsavefinder:latest
```

Run with X11, your home directory, any secondary drives (e.g. `/mnt/storage`), and your host D-Bus session (so **Open in File Manager** opens your host file manager):
```bash
xhost +local:docker

docker run --rm \
  --user "$(id -u):$(id -g)" \
  -e DISPLAY="$DISPLAY" \
  -e HOME="$HOME" \
  -e XDG_RUNTIME_DIR="/run/user/$(id -u)" \
  -e DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$(id -u)/bus" \
  -v /tmp/.X11-unix:/tmp/.X11-unix:ro \
  -v "/run/user/$(id -u)/bus:/run/user/$(id -u)/bus" \
  -v "$HOME:$HOME" \
  -v /mnt/storage:/mnt/storage \
  --device /dev/dri:/dev/dri \
  ghcr.io/itachi1621/steamsavefinder:latest
```

> 💡 **Tips:**
> - Mount extra game drives at the same path inside the container (`-v /mnt/storage:/mnt/storage`) so Steam's `libraryfolders.vdf` paths match.
> - On Wayland, also pass `-e WAYLAND_DISPLAY="$WAYLAND_DISPLAY"` and `-v "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY:$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"`.
> - Without GPU passthrough, remove `--device /dev/dri:/dev/dri` and pass `-e GSK_RENDERER=cairo`.

---

## ⌨️ Keyboard Shortcuts

| Shortcut | Action |
| :--- | :--- |
| `Ctrl+F` / `Ctrl+K` | Focus search bar (search by title, App ID, or drive) |
| `Ctrl+R` / `F5` | Rescan all drives, Steam libraries, and non-Steam shortcuts |
| `Ctrl+D` | Open **Drives & Libraries** dialog |
| Double-click game row | Jump straight to the game's primary save folder |

---

## 🧪 Running Tests

```bash
python3 -m unittest discover -s tests -v
```

---

## 👤 Credits & License

Created by **itachi1621**. Released under the [MIT License](LICENSE).
