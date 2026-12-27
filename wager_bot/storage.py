from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any


class ServerSetupStore:
    """Small JSON store for one automatic leaderboard message per Discord server."""

    def __init__(self, path: str | None = None):
        self.path = Path(path or os.getenv("SETUP_STATE_FILE", "data/server_setups.json"))
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _read(self) -> dict[str, dict[str, int]]:
        if not self.path.exists():
            return {}
        try:
            parsed = json.loads(self.path.read_text(encoding="utf-8"))
            return parsed if isinstance(parsed, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def all(self) -> dict[str, dict[str, int]]:
        with self._lock:
            return self._read()

    def set(self, guild_id: int, channel_id: int, message_id: int, owner_id: int) -> None:
        with self._lock:
            data = self._read()
            data[str(guild_id)] = {
                "channel_id": channel_id,
                "message_id": message_id,
                "owner_id": owner_id,
            }
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
            temporary.replace(self.path)

    def remove(self, guild_id: int) -> None:
        with self._lock:
            data = self._read()
            if str(guild_id) in data:
                del data[str(guild_id)]
                self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")


class DisclaimerStateStore:
    """Persistent state for the single scheduled server disclaimer message."""

    def __init__(self, path: str | None = None):
        self.path = Path(path or os.getenv("DISCLAIMER_STATE_FILE", "data/disclaimer_state.json"))
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict[str, int | float]:
        with self._lock:
            if not self.path.exists():
                return {}
            try:
                parsed = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {}
            if not isinstance(parsed, dict):
                return {}
            return {
                key: value
                for key, value in parsed.items()
                if key in {"active_message_id", "sent_at", "next_send_at"}
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            }

    def save(self, state: dict[str, int | float]) -> None:
        with self._lock:
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
            temporary.replace(self.path)