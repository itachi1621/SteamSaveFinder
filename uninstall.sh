#!/usr/bin/env bash
set -euo pipefail

APP_ID="io.github.steamsavefinder.SteamSaveFinder"
PURGE=false

if [[ "${1:-}" == "--purge" ]]; then
  PURGE=true
elif [[ -n "${1:-}" ]]; then
  echo "Usage: $0 [--purge]"
  echo "  --purge   Also remove app config and cached save-location database (keeps your save backups)."
  exit 1
fi

rm -f "$HOME/.local/bin/steam-save-finder" \
      "$HOME/.local/share/applications/${APP_ID}.desktop" \
      "$HOME/.local/share/icons/hicolor/scalable/apps/${APP_ID}.svg" \
      "$HOME/.local/share/icons/hicolor/256x256/apps/${APP_ID}.png"

command -v update-desktop-database >/dev/null 2>&1 && \
  update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && \
  gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

echo "Removed Steam Save Finder launcher, desktop entry, and icons."

CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/steam-save-finder"
CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/steam-save-finder"
BACKUP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/steam-save-finder/backups"

if $PURGE; then
  rm -rf "$CONFIG_DIR" "$CACHE_DIR"
  echo "Removed config ($CONFIG_DIR) and cache ($CACHE_DIR)."
else
  echo "Kept config ($CONFIG_DIR) and cache ($CACHE_DIR). Pass --purge to remove them."
fi

if [[ -d "$BACKUP_DIR" ]]; then
  echo "Note: Your save backups were NOT deleted ($BACKUP_DIR)."
fi
