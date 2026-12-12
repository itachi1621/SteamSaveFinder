#!/usr/bin/env bash
set -euo pipefail

# Installs Steam Save Finder's headless background agent as a user-level systemd service.
# Works on Steam Deck (SteamOS) and standard Linux desktops, survives SteamOS updates,
# and runs across both Gaming Mode and Desktop Mode.

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE_DIR="$HOME/.config/systemd/user"
SERVICE_FILE="$SERVICE_DIR/steam-save-finder-agent.service"

PORT="8765"
PIN_FLAG="--no-pin"
NAME=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port)
      PORT="$2"; shift 2 ;;
    --pin)
      PIN_FLAG="--pin $2"; shift 2 ;;
    --no-pin)
      PIN_FLAG="--no-pin"; shift 1 ;;
    --name)
      NAME="$2"; shift 2 ;;
    --uninstall)
      systemctl --user disable --now steam-save-finder-agent.service 2>/dev/null || true
      rm -f "$SERVICE_FILE"
      systemctl --user daemon-reload 2>/dev/null || true
      echo "Removed steam-save-finder-agent.service."
      exit 0 ;;
    -h|--help)
      echo "Usage: $0 [--no-pin | --pin 123456 | --pin auto] [--port 8765] [--name 'Steam Deck'] [--uninstall]"
      exit 0 ;;
    *)
      echo "Unknown option: $1"; exit 1 ;;
  esac
done

chmod +x "$ROOT/steam-save-finder"
mkdir -p "$SERVICE_DIR"

EXEC_CMD="$ROOT/steam-save-finder --agent --port $PORT $PIN_FLAG"
if [[ -n "$NAME" ]]; then
  EXEC_CMD="$EXEC_CMD --name \"$NAME\""
fi

cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=Steam Save Finder Background Agent
After=network-online.target

[Service]
Type=simple
ExecStart=$EXEC_CMD
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now steam-save-finder-agent.service

echo "Steam Save Finder agent installed and running!"
echo "  Service: $SERVICE_FILE"
echo "  Port:    $PORT"
echo "  Logs:    journalctl --user -u steam-save-finder-agent -f"
echo "  Remove:  $0 --uninstall"
