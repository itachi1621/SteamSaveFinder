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
DO_UPDATE=0
BRANCH=""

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
    --update)
      DO_UPDATE=1; shift 1 ;;
    --branch)
      BRANCH="$2"; shift 2 ;;
    --uninstall)
      systemctl --user disable --now steam-save-finder-agent.service 2>/dev/null || true
      rm -f "$SERVICE_FILE"
      systemctl --user daemon-reload 2>/dev/null || true
      echo "Removed steam-save-finder-agent.service."
      exit 0 ;;
    -h|--help)
      echo "Usage: $0 [--no-pin | --pin 123456 | --pin auto] [--port 8765] [--name 'Steam Deck'] [--update [--branch main|testing]] [--uninstall]"
      exit 0 ;;
    *)
      echo "Unknown option: $1"; exit 1 ;;
  esac
done

if [[ "$DO_UPDATE" -eq 1 ]]; then
  echo "Updating Steam Save Finder in $ROOT..."
  git -C "$ROOT" fetch origin
  TARGET_BRANCH="${BRANCH:-$(git -C "$ROOT" rev-parse --abbrev-ref HEAD)}"
  if [[ -n "$BRANCH" ]]; then
    if git -C "$ROOT" show-ref --verify --quiet "refs/heads/$BRANCH"; then
      git -C "$ROOT" checkout "$BRANCH"
    else
      git -C "$ROOT" checkout -b "$BRANCH" "origin/$BRANCH"
    fi
  fi
  git -C "$ROOT" branch --set-upstream-to="origin/$TARGET_BRANCH" "$TARGET_BRANCH" 2>/dev/null || true
  git -C "$ROOT" pull --ff-only origin "$TARGET_BRANCH"
  if systemctl --user is-active --quiet steam-save-finder-agent.service 2>/dev/null; then
    systemctl --user restart steam-save-finder-agent.service
    echo "Updated and restarted steam-save-finder-agent.service!"
  else
    echo "Updated! Run $0 to install/start the background service if needed."
  fi
  exit 0
fi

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
RestartSec=3

[Install]
WantedBy=default.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now steam-save-finder-agent.service

echo "Steam Save Finder agent installed and running!"
echo "  Service: $SERVICE_FILE"
echo "  Port:    $PORT"
echo "  Logs:    journalctl --user -u steam-save-finder-agent -f"
echo "  Update:  $0 --update"
echo "  Remove:  $0 --uninstall"
