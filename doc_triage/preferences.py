"""Persistent GUI and processing preferences."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from doc_triage.paths import default_preferences_path


class PreferencesError(RuntimeError):
    pass


class AppPreferences(BaseModel):
    model_config = ConfigDict(extra="ignore")

    model: str = "llama3.2"
    ocr_language: str = "eng"
    max_file_mb: int = Field(default=100, ge=1, le=10_000)
    recursive: bool = True
    include_hidden: bool = False
    copy_files: bool = False
    group_by_entity: bool = True
    cache_enabled: bool = True
    rules_path: str = ""
    last_source: str = ""
    last_output: str = ""
    appearance: str = Field(default="system", pattern=r"^(system|light|dark)$")


def load_preferences(path: Path | None = None) -> AppPreferences:
    path = path or default_preferences_path()
    if not path.exists():
        return AppPreferences()
    try:
        return AppPreferences.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as exc:
        raise PreferencesError(f"Could not load preferences {path}: {exc}") from exc


def save_preferences(preferences: AppPreferences, path: Path | None = None) -> Path:
    path = path or default_preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(preferences.model_dump(mode="json"), handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise PreferencesError(f"Could not save preferences {path}: {exc}") from exc
    return path

