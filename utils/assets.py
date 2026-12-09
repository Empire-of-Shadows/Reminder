"""Central lookup for ImperialReminder's in-bot artwork under ``assets/``."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
REMINDERS_DIR = ASSETS_DIR / "reminders"


def reminder_asset(filename: str) -> Optional[Path]:
    path = REMINDERS_DIR / filename
    return path if path.is_file() else None
