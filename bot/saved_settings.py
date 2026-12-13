"""Remembers settings changed while the bot runs, so they survive a restart.

`v` (volume) and `sv` (service) used to change the running bot only, so a
restart or reboot put them back to the values in config.json. They are now
written to a small file next to config.json every time they change, and read
back at startup. The file is never required: if it is missing or damaged the
bot simply starts with the config.json values.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any, Dict, Optional

FILE_NAME = "saved_settings.json"


class SavedSettings:
    def __init__(self, directory: str) -> None:
        self.path = os.path.join(directory, FILE_NAME)
        self._lock = threading.Lock()

    def load(self) -> Dict[str, Any]:
        try:
            with open(self.path, "r", encoding="UTF-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            logging.warning(f"Saved settings could not be read ({e}); ignoring them")
            return {}
        return data if isinstance(data, dict) else {}

    def get(self, key: str, default: Any = None) -> Any:
        return self.load().get(key, default)

    def update(self, **values: Any) -> None:
        """Merges values into the file. Never raises: losing a saved setting must not break a command."""
        try:
            with self._lock:
                data = self.load()
                data.update(values)
                temporary = self.path + ".tmp"
                with open(temporary, "w", encoding="UTF-8") as f:
                    json.dump(data, f, indent=4, ensure_ascii=False)
                os.replace(temporary, self.path)
        except Exception as e:
            logging.warning(f"Could not save settings {sorted(values)}: {e}")

    def saved_volume(self, maximum: int) -> Optional[int]:
        value = self.get("volume")
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return value if 0 <= value <= maximum else None

    def saved_service(self) -> Optional[str]:
        value = self.get("service")
        return value if isinstance(value, str) and value else None
