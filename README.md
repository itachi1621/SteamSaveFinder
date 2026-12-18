<div align="center">

<img src="assets/io.github.steamsavefinder.SteamSaveFinder.svg" alt="Steam Save Finder Icon" width="112" height="112"/>

# Steam Save Finder

**Find, back up, restore, and move your Steam and non-Steam saves across drives, PCs, and Steam Deck.**

[![Platform](https://img.shields.io/badge/Platform-Linux%20(GTK4)-3584e4?style=flat-square&logo=linux&logoColor=white)](https://github.com/itachi1621/SteamSaveFinder)
[![Windows](https://img.shields.io/badge/Windows%20Edition-branch%20%7C%20.exe-0078d4?style=flat-square&logo=windows&logoColor=white)](https://github.com/itachi1621/SteamSaveFinder/tree/windows)
[![Releases](https://img.shields.io/github/v/release/itachi1621/SteamSaveFinder?style=flat-square&color=2ec27e)](https://github.com/itachi1621/SteamSaveFinder/releases)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776ab?style=flat-square&logo=python&logoColor=white)](#-requirements)
[![License](https://img.shields.io/badge/License-MIT-613583?style=flat-square)](LICENSE)

[🖼️ Screenshots](#-screenshots) · [✨ Features](#-features) · [🚀 Quick Start](#-quick-start) · [📡 Steam Deck Sync](#-steam-deck--remote-agent-lan-sync) · [☁️ Google Drive](#-optional-google-drive-sync) · [🐳 Docker](#-running-with-docker) · [🪟 Windows](https://github.com/itachi1621/SteamSaveFinder/tree/windows)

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
| 💾 **Multi-Drive Discovery** | Picks up libraries from Steam's `libraryfolders.vdf`, scans extra mounted drives (`/mnt/*`, `/media/*`, `/run/media/*`), and lets you add custom library folders (`Ctrl+D`). |
| 🎮 **Steam & Non-Steam Support** | Lists Steam Native, Steam Proton, and Non-Steam games with their App IDs, 64-bit shortcut GameIDs, and detected Steam App IDs from `steam_appid.txt` or emulator configs. |
| 🔍 **Smart Save Detection** | Uses the [Ludusavi / PCGamingWiki database](https://github.com/mtkennerly/ludusavi-manifest) (~22,000+ games) along with Steam Cloud `userdata`, Proton prefixes (`compatdata`), common Steam emulator folders, standard Linux save paths, and in-game folders. |
| 📂 **One-Click File Jump** | Opens the save folder directly in your file manager (highlighting single save files when supported), jumps to the install or Proton folder, and copies IDs or paths in one click. |
| 🗜️ **Backup & Restore** | Zips save folders with optional notes and checks the archive before saving. Restores in **Merge** or **Clean Replace** mode after taking an automatic safety backup first, maps backups taken on other machines (Deck, Windows, Linux) to your local save folder, and warns if the game is still running. |
| ☁️ **Google Drive Sync & Bulk Upload** | Optional cloud backups via the **Cloud** button in the header (`drive.file` scope only). Browse all your Drive backups even for games not installed on this PC, download to any folder, push straight to a Steam Deck or remote PC, delete old backups, or bulk upload saves with **Pause**, **Resume**, and **Cancel**. |
| 🔀 **Non-Steam to Steam Transfer** | Matches Non-Steam and Steam copies of the same game (even on different drives) and copies saves over cleanly after backing up any existing Steam saves. |
| 📡 **Steam Deck & LAN Sync** | Run the small background agent on your Steam Deck (`install-deck-agent.sh`) or another PC to auto-discover devices on your LAN. Push/pull saves, send any `.zip` backup (even edited/re-zipped saves), delete remote backups, send your Google Drive login to a headless Deck, and update the remote agent in one click. |
| 🔄 **Built-in Updater & Channels** | Shows clean **What's New** notes from `CHANGELOG.md`, restarts cleanly without freezing, and lets you switch between **Stable** (`main` / `windows`) and **Testing** (`testing` / `windows-testing`) right from **Software Updates**. |

---

## 📦 Requirements

- Linux with Python 3.10+
- GTK 4 & libadwaita (`python3-gi`, `gir1.2-gtk-4.0`, `gir1.2-adw-1`)
- `python3-yaml` (for downloading and reading the Ludusavi save database)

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

Run directly from the repo:
```bash
git clone https://github.com/itachi1621/SteamSaveFinder.git
cd SteamSaveFinder
./steam-save-finder
```

Install the desktop launcher, icon, and `~/.local/bin/steam-save-finder` command:
```bash
./install.sh
```

Uninstall later (your save backups are never touched):
```bash
./uninstall.sh          # pass --purge to also clear app config and cache
```

---

## 📡 Steam Deck & Remote Agent (LAN Sync)

You can run Steam Save Finder in the background on your **Steam Deck** (or another PC) so your main app finds it automatically on your network and syncs saves directly without needing the cloud.

On your **Steam Deck** (Desktop Mode terminal):
```bash
git clone https://github.com/itachi1621/SteamSaveFinder.git
cd SteamSaveFinder
./install-deck-agent.sh             # open LAN mode (no PIN)
# or require a 6-digit pairing PIN:
./install-deck-agent.sh --pin auto
```
This installs a user service under `~/.config/systemd/user/` so it survives SteamOS updates, runs in both Gaming Mode and Desktop Mode, and picks up microSD libraries (`/run/media/mmcblk*`).

From your PC, click **Remote Devices** in the header to:
- Push/pull saves, download remote backups to any folder, or delete old ones
- Push any local `.zip` backup (including saves you extracted, edited, and re-zipped) back to the Deck
- Send your PC's Google Drive login straight to a headless Deck in one click
- Update and restart the Deck agent in one click (or run `./install-deck-agent.sh --update` on the Deck)

---

## ☁️ Optional Google Drive Sync

Google Drive sync is completely optional and only uses Python's standard library (OAuth 2.0 + PKCE and Drive API v3). It asks for the `drive.file` scope, so the app can only see backups it creates inside `SteamSaveFinder Backups`.

1. Click the **Cloud** button in the header (or **Menu > Google Drive Sync**).
2. Click **Import credentials.json...** with a Desktop OAuth file from [Google Cloud Console](https://console.cloud.google.com/) (a quick 4-step guide is built into the dialog).
3. Click **Sign in with Google** and turn on **Auto-upload New Backups** if you want new backups uploaded automatically.
4. Use **Bulk Upload Saves...** to back up and upload all (or only new) games at once, with **Pause**, **Resume**, and **Cancel**.

---

## 🐳 Running with Docker

Pull the prebuilt image from GitHub Container Registry (or build locally with `docker build -t steam-save-finder .`):
```bash
docker pull ghcr.io/itachi1621/steamsavefinder:latest
```

Run with X11, your home directory, any extra drives (e.g. `/mnt/storage`), and your host D-Bus session (so **Open in File Manager** opens your host file manager):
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
> - Mount extra game drives at the same path inside the container (`-v /mnt/storage:/mnt/storage`) so Steam's `libraryfolders.vdf` paths line up.
> - On Wayland, also pass `-e WAYLAND_DISPLAY="$WAYLAND_DISPLAY"` and `-v "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY:$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"`.
> - Without GPU passthrough, drop `--device /dev/dri:/dev/dri` and pass `-e GSK_RENDERER=cairo`.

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

Made by **itachi1621**. Released under the [MIT License](LICENSE).
