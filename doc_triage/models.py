"""Validated data models shared by the CLI, LLM client, and file operations."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def normalize_document_date(value: str) -> str:
    """Return a zero-padded ISO date, accepting common day-first formats.

    The canonical form is ``YYYY-MM-DD``. Local models frequently emit day-first
    locale formats (notably German ``DD.MM.YYYY``); these are parsed and converted
    rather than rejected. ``UNKNOWN`` passes through unchanged.
    """
    if value == "UNKNOWN":
        return value
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
        if parsed.strftime("%Y-%m-%d") != value:
            raise ValueError("must use zero-padded YYYY-MM-DD format")
        return value
    except ValueError:
        pass
    for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError("must be a real date in YYYY-MM-DD format or UNKNOWN")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PersistedModel(BaseModel):
    """Strict about fields, but permits JSON strings to deserialize into enums."""

    model_config = ConfigDict(extra="forbid")


class DocumentClassification(StrictModel):
    """The exact JSON object requested from Ollama."""

    category: str = Field(min_length=1, max_length=80)
    document_date: str
    sender_or_entity: str = Field(min_length=1, max_length=120)
    summary_title: str = Field(min_length=1, max_length=180)
    suggested_filename: str = Field(
        min_length=1,
        max_length=255,
        pattern=r"^(?:UNKNOWN|\d{4}-\d{2}-\d{2})_.+_.+\.[A-Za-z0-9]{1,10}$",
    )

    @field_validator("category", "sender_or_entity", "summary_title", "suggested_filename")
    @classmethod
    def reject_control_characters(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        if any(ord(character) < 32 for character in value):
            raise ValueError("must not contain control characters")
        return value

    @field_validator("document_date")
    @classmethod
    def validate_document_date(cls, value: str) -> str:
        return normalize_document_date(value)

    @model_validator(mode="after")
    def validate_suggested_filename(self) -> DocumentClassification:
        if any(separator in self.suggested_filename for separator in ("/", "\\", ":")):
            raise ValueError("suggested_filename must be a filename, not a path")
        if not self.suggested_filename.startswith(f"{self.document_date}_"):
            raise ValueError("suggested_filename must begin with document_date")
        return self


class OperationKind(StrEnum):
    MOVE = "move"
    COPY = "copy"


class OperationState(StrEnum):
    PENDING = "pending"
    STARTED = "started"
    COMPLETED = "completed"
    ROLLED_BACK = "rolled_back"


class ManifestStatus(StrEnum):
    PENDING = "pending"
    COMPLETED = "completed"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"
    PARTIAL_ROLLBACK = "partial_rollback"


class FileOperation(PersistedModel):
    old_path: str
    new_path: str
    original_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    operation: OperationKind
    state: OperationState = OperationState.PENDING

    @property
    def old(self) -> Path:
        return Path(self.old_path)

    @property
    def new(self) -> Path:
        return Path(self.new_path)


class TransactionManifest(PersistedModel):
    version: int = 1
    created_at: str
    status: ManifestStatus = ManifestStatus.PENDING
    operations: list[FileOperation]
    error: str | None = None


class TriageResult(StrictModel):
    original_path: str
    proposed_path: str
    classification: DocumentClassification
