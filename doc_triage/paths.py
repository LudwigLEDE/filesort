"""Platform-specific private storage paths for KlarFold."""

from __future__ import annotations

import os
from pathlib import Path


def application_support_dir() -> Path:
    override = os.environ.get("KLARFOLD_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve(strict=False)
    return Path.home() / "Library" / "Application Support" / "KlarFold"


def default_cache_path() -> Path:
    return application_support_dir() / "cache.sqlite3"


def default_preferences_path() -> Path:
    return application_support_dir() / "preferences.json"


def default_rules_path() -> Path:
    return application_support_dir() / "rules.json"

