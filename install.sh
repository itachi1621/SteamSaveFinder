#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ID="io.github.steamsavefinder.SteamSaveFinder"

chmod +x "$ROOT/steam-save-finder"

mkdir -p "$HOME/.local/bin" \
         "$HOME/.local/share/applications" \
         "$HOME/.local/share/icons/hicolor/scalable/apps" \
         "$HOME/.local/share/icons/hicolor/256x256/apps"

ln -sf "$ROOT/steam-save-finder" "$HOME/.local/bin/steam-save-finder"
cp "$ROOT/assets/icons/hicolor/scalable/apps/${APP_ID}.svg" \
   "$HOME/.local/share/icons/hicolor/scalable/apps/${APP_ID}.svg"
cp "$ROOT/assets/icons/hicolor/256x256/apps/${APP_ID}.png" \
   "$HOME/.local/share/icons/hicolor/256x256/apps/${APP_ID}.png"

cat > "$HOME/.local/share/applications/${APP_ID}.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Steam Save Finder
Comment=List installed Steam and non-Steam games across drives and jump to their save files
Exec=$ROOT/steam-save-finder
Icon=$APP_ID
Terminal=false
Categories=Game;Utility;
Keywords=steam;proton;save;saves;compatdata;games;
StartupNotify=true
StartupWMClass=$APP_ID
EOF

command -v update-desktop-database >/dev/null 2>&1 && \
  update-desktop-database "$HOME/.local/share/applications" || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && \
  gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

echo "Installed Steam Save Finder:"
echo "  CLI:     $HOME/.local/bin/steam-save-finder"
echo "  Desktop: $HOME/.local/share/applications/${APP_ID}.desktop"
