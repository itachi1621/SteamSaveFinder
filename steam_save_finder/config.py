"""Persistent user configuration for Steam Save Finder."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

CONFIG_DIR = os.path.join(
    os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
    "steam-save-finder",
)
CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")


@dataclass
class Config:
    extra_libraries: list[str] = field(default_factory=list)
    show_tools: bool = False
    sort_by: str = "name"  # "name" | "last_played" | "size" | "appid"
    window_width: int = 1220
    window_height: int = 780
    backup_dir: str = ""
    gdrive_client_id: str = ""
    gdrive_client_secret: str = ""
    gdrive_auto_upload: bool = False
    auto_check_updates: bool = True
    auto_pull_updates: bool = False
    remote_devices: list[dict] = field(default_factory=list)
    agent_port: int = 8765
    agent_require_pin: bool = False
    agent_pin: str = ""
    agent_name: str = ""

    @property
    def effective_backup_dir(self) -> str:
        if self.backup_dir and self.backup_dir.strip():
            return os.path.expanduser(self.backup_dir.strip())
        return os.path.join(
            os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
            "steam-save-finder",
            "backups",
        )

    @classmethod
    def load(cls) -> "Config":
        try:
            with open(CONFIG_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        libs = [p for p in data.get("extra_libraries", []) if isinstance(p, str) and p.strip()]
        sort_by = data.get("sort_by", "name")
        if sort_by not in ("name", "last_played", "size", "appid"):
            sort_by = "name"
        return cls(
            extra_libraries=libs,
            show_tools=bool(data.get("show_tools", False)),
            sort_by=sort_by,
            window_width=max(700, int(data.get("window_width", 1220))),
            window_height=max(500, int(data.get("window_height", 780))),
            backup_dir=str(data.get("backup_dir", "") or ""),
            gdrive_client_id=str(data.get("gdrive_client_id", "") or ""),
            gdrive_client_secret=str(data.get("gdrive_client_secret", "") or ""),
            gdrive_auto_upload=bool(data.get("gdrive_auto_upload", False)),
            auto_check_updates=bool(data.get("auto_check_updates", True)),
            auto_pull_updates=bool(data.get("auto_pull_updates", False)),
            remote_devices=[d for d in data.get("remote_devices", []) if isinstance(d, dict)],
            agent_port=max(1024, min(65535, int(data.get("agent_port", 8765)))),
            agent_require_pin=bool(data.get("agent_require_pin", False)),
            agent_pin=str(data.get("agent_pin", "") or ""),
            agent_name=str(data.get("agent_name", "") or ""),
        )

    def save(self) -> None:
        try:
            os.makedirs(CONFIG_DIR, exist_ok=True)
            payload = {
                "extra_libraries": self.extra_libraries,
                "show_tools": self.show_tools,
                "sort_by": self.sort_by,
                "window_width": self.window_width,
                "window_height": self.window_height,
                "backup_dir": self.backup_dir,
                "gdrive_client_id": self.gdrive_client_id,
                "gdrive_client_secret": self.gdrive_client_secret,
                "gdrive_auto_upload": self.gdrive_auto_upload,
                "auto_check_updates": self.auto_check_updates,
                "auto_pull_updates": self.auto_pull_updates,
                "remote_devices": self.remote_devices,
                "agent_port": self.agent_port,
                "agent_require_pin": self.agent_require_pin,
                "agent_pin": self.agent_pin,
                "agent_name": self.agent_name,
            }
            with open(CONFIG_FILE, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
        except OSError:
            pass
