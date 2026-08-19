"""Private SQLite cache, correction memory, and duplicate metadata."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from doc_triage.models import DocumentClassification

CACHE_SCHEMA_VERSION = 1


class CacheError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class CachedClassification:
    classification: DocumentClassification
    used_ocr: bool
    corrected: bool


class TriageCache:
    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve(strict=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.connection = sqlite3.connect(self.path, timeout=10)
            self.connection.execute("PRAGMA journal_mode=WAL")
            self.connection.execute("PRAGMA foreign_keys=ON")
            self._initialize()
        except sqlite3.Error as exc:
            raise CacheError(f"Could not open cache {self.path}: {exc}") from exc

    def _initialize(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS classifications (
                sha256 TEXT NOT NULL,
                model TEXT NOT NULL,
                ocr_language TEXT NOT NULL,
                schema_version INTEGER NOT NULL,
                classification_json TEXT NOT NULL,
                used_ocr INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (sha256, model, ocr_language, schema_version)
            );
            CREATE TABLE IF NOT EXISTS corrections (
                sha256 TEXT PRIMARY KEY,
                classification_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        self.connection.commit()

    def get(self, sha256: str, *, model: str, ocr_language: str) -> CachedClassification | None:
        correction = self.connection.execute(
            "SELECT classification_json FROM corrections WHERE sha256 = ?", (sha256,)
        ).fetchone()
        if correction:
            return CachedClassification(
                DocumentClassification.model_validate_json(correction[0]), False, True
            )
        row = self.connection.execute(
            """SELECT classification_json, used_ocr FROM classifications
               WHERE sha256 = ? AND model = ? AND ocr_language = ? AND schema_version = ?""",
            (sha256, model, ocr_language, CACHE_SCHEMA_VERSION),
        ).fetchone()
        if not row:
            return None
        return CachedClassification(
            DocumentClassification.model_validate_json(row[0]), bool(row[1]), False
        )

    def put(
        self,
        sha256: str,
        *,
        model: str,
        ocr_language: str,
        classification: DocumentClassification,
        used_ocr: bool,
    ) -> None:
        self.connection.execute(
            """INSERT OR REPLACE INTO classifications
               (sha256, model, ocr_language, schema_version, classification_json,
                used_ocr, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                sha256,
                model,
                ocr_language,
                CACHE_SCHEMA_VERSION,
                classification.model_dump_json(),
                int(used_ocr),
                datetime.now(UTC).isoformat(),
            ),
        )
        self.connection.commit()

    def remember_correction(
        self, sha256: str, classification: DocumentClassification
    ) -> None:
        self.connection.execute(
            "INSERT OR REPLACE INTO corrections VALUES (?, ?, ?)",
            (sha256, classification.model_dump_json(), datetime.now(UTC).isoformat()),
        )
        self.connection.commit()

    def stats(self) -> dict[str, int]:
        classifications = self.connection.execute(
            "SELECT COUNT(*) FROM classifications"
        ).fetchone()[0]
        corrections = self.connection.execute("SELECT COUNT(*) FROM corrections").fetchone()[0]
        return {"classifications": classifications, "corrections": corrections}

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> TriageCache:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
