"""UI-neutral document discovery and classification workflow."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from doc_triage.file_ops import (
    FileOperationError,
    build_destination,
    sha256_file,
    unique_destination,
)
from doc_triage.llm import OllamaClient, OllamaError
from doc_triage.models import DocumentClassification
from doc_triage.parser import (
    SUPPORTED_EXTENSIONS,
    ExtractionError,
    extract_document,
    truncate_for_llm,
)


class TriageServiceError(RuntimeError):
    """Raised for invalid source/output configuration."""


class PlanningCancelled(TriageServiceError):
    """Raised when an interactive frontend cancels planning."""


@dataclass(frozen=True, slots=True)
class PlanningOptions:
    recursive: bool = True
    include_hidden: bool = False
    ocr_language: str = "eng"
    max_file_mb: int = 100


@dataclass(frozen=True, slots=True)
class PlannedDocument:
    source: Path
    destination: Path
    classification: DocumentClassification
    original_sha256: str
    used_ocr: bool = False


@dataclass(frozen=True, slots=True)
class PlanningFailure:
    path: Path
    message: str


@dataclass(slots=True)
class PlanningResult:
    documents: list[PlannedDocument] = field(default_factory=list)
    failures: list[PlanningFailure] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def paths(self) -> list[tuple[Path, Path]]:
        return [(item.source, item.destination) for item in self.documents]


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def default_output_root(source: Path) -> Path:
    source = source.expanduser().resolve(strict=True)
    return (source if source.is_dir() else source.parent) / "Organized"


def discover_documents(
    source: Path,
    *,
    output_root: Path,
    recursive: bool = True,
    include_hidden: bool = False,
) -> tuple[list[Path], list[str]]:
    """Discover supported, non-symlink documents without entering the output tree."""
    source = source.expanduser().resolve(strict=True)
    if source.is_file():
        if source.suffix.lower() not in SUPPORTED_EXTENSIONS:
            supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            raise TriageServiceError(f"Unsupported file type. Supported extensions: {supported}")
        return [source], []
    if not source.is_dir():
        raise TriageServiceError(f"Source is not a file or directory: {source}")

    documents: list[Path] = []
    warnings: list[str] = []
    output_resolved = output_root.expanduser().resolve(strict=False)
    output_is_inside_source = _is_relative_to(output_resolved, source)

    def onerror(error: OSError) -> None:
        warnings.append(f"Could not scan {error.filename}: {error.strerror}")

    for directory, dirnames, filenames in os.walk(source, topdown=True, onerror=onerror):
        current = Path(directory)
        dirnames[:] = sorted(
            name
            for name in dirnames
            if (include_hidden or not name.startswith("."))
            and not Path(current, name).is_symlink()
            and not (
                output_is_inside_source
                and _is_relative_to(Path(current, name).resolve(strict=False), output_resolved)
            )
        )
        if not recursive:
            dirnames.clear()
        for filename in sorted(filenames):
            if not include_hidden and filename.startswith("."):
                continue
            path = current / filename
            if path.is_symlink() or path.suffix.lower() not in SUPPORTED_EXTENSIONS:
                continue
            documents.append(path)
    return documents, warnings


def plan_documents(
    source: Path,
    *,
    output_root: Path,
    client: OllamaClient,
    options: PlanningOptions,
    discovered_documents: list[Path] | None = None,
    on_progress: Callable[[int, int, Path], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
) -> PlanningResult:
    """Extract, classify, hash, and safely plan a batch without modifying the disk."""
    if discovered_documents is None:
        documents, warnings = discover_documents(
            source,
            output_root=output_root,
            recursive=options.recursive,
            include_hidden=options.include_hidden,
        )
    else:
        documents, warnings = discovered_documents, []
    result = PlanningResult(warnings=warnings)
    reserved: set[Path] = set()
    max_bytes = options.max_file_mb * 1024 * 1024

    for index, path in enumerate(documents, start=1):
        if is_cancelled and is_cancelled():
            raise PlanningCancelled("Document planning was cancelled")
        if on_progress:
            on_progress(index, len(documents), path)
        try:
            size = path.stat().st_size
            if size > max_bytes:
                raise ExtractionError(
                    f"File is {size / 1024 / 1024:.1f} MiB; limit is {options.max_file_mb} MiB"
                )
            original_hash = sha256_file(path)
            extracted = extract_document(path, ocr_language=options.ocr_language)
            classification = client.classify(truncate_for_llm(extracted.text), original_path=path)
            if sha256_file(path) != original_hash:
                raise FileOperationError("File changed while it was being analyzed")
            destination = unique_destination(
                build_destination(path, output_root, classification), reserved
            )
            result.documents.append(
                PlannedDocument(
                    source=path.resolve(strict=True),
                    destination=destination,
                    classification=classification,
                    original_sha256=original_hash,
                    used_ocr=extracted.used_ocr,
                )
            )
        except (OSError, ExtractionError, OllamaError, FileOperationError) as exc:
            result.failures.append(PlanningFailure(path=path, message=str(exc)))
    return result
