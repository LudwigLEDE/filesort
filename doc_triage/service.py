"""UI-neutral document discovery and classification workflow."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from doc_triage.cache import CacheError, TriageCache
from doc_triage.file_ops import (
    FileOperationError,
    build_destination,
    canonical_entity_component,
    sha256_file,
    unique_destination,
)
from doc_triage.llm import OllamaClient, OllamaResponseError
from doc_triage.models import DocumentClassification
from doc_triage.parser import (
    SUPPORTED_EXTENSIONS,
    ExtractionError,
    extract_document,
    truncate_for_llm,
)
from doc_triage.rules import RulesError, apply_rules, load_rules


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
    group_by_entity: bool = True
    cache_path: Path | None = None
    rules_path: Path | None = None


@dataclass(frozen=True, slots=True)
class PlannedDocument:
    source: Path
    destination: Path
    classification: DocumentClassification
    original_sha256: str
    used_ocr: bool = False
    confidence: float = 0.0
    confidence_label: str = "Low"
    review_reasons: tuple[str, ...] = ()
    rules_applied: tuple[str, ...] = ()
    cache_hit: bool = False
    corrected: bool = False
    duplicate_of: Path | None = None
    group_id: str = ""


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
        return [
            (item.source, item.destination)
            for item in self.documents
            if item.duplicate_of is None
        ]


@dataclass(slots=True)
class _Candidate:
    source: Path
    classification: DocumentClassification
    sha256: str
    used_ocr: bool
    text_length: int
    rules_applied: tuple[str, ...] = ()
    cache_hit: bool = False
    corrected: bool = False
    duplicate_of: Path | None = None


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


def _confidence(candidate: _Candidate) -> tuple[float, str, tuple[str, ...]]:
    score = 0.94
    reasons: list[str] = []
    classification = candidate.classification
    if classification.document_date == "UNKNOWN":
        score -= 0.18
        reasons.append("No reliable document date")
    entity_key = classification.sender_or_entity.casefold().replace("_", " ")
    if "unknown" in entity_key:
        score -= 0.22
        reasons.append("Unknown sender or organization")
    if candidate.used_ocr:
        score -= 0.08
        reasons.append("Classification depends on OCR")
    if candidate.text_length < 100:
        score -= 0.16
        reasons.append("Very little text was available")
    if candidate.rules_applied:
        score = max(score, 0.96)
        reasons.append("Validated custom rule applied")
    if candidate.corrected:
        score = max(score, 0.98)
        reasons.append("Reused a remembered correction")
    if candidate.duplicate_of:
        score = 1.0
        reasons = [f"Exact duplicate of {candidate.duplicate_of.name}"]
    score = round(max(0.05, min(score, 1.0)), 2)
    label = "High" if score >= 0.8 else "Medium" if score >= 0.6 else "Low"
    return score, label, tuple(reasons)


def _scan_series_key(path: Path) -> str:
    stem = path.stem.casefold()
    stem = re.sub(r"^\d{4}[-_]\d{2}[-_]\d{2}[_ -]*", "", stem)
    stem = re.sub(r"(?:[_ -](?:page|seite|scan|img|image)?[_ -]*\d+)+$", "", stem)
    return re.sub(r"[^a-z0-9]+", " ", stem).strip()


def _group_id(path: Path, classification: DocumentClassification) -> str:
    entity = canonical_entity_component(classification.sender_or_entity)
    date = classification.document_date
    series = _scan_series_key(path)
    if date != "UNKNOWN":
        return f"{entity} · {date}"
    return f"{entity} · {series or 'Documents'}"


def remember_correction(
    sha256: str,
    classification: DocumentClassification,
    *,
    cache_path: Path | None,
) -> None:
    if cache_path is None:
        return
    with TriageCache(cache_path) as cache:
        cache.remember_correction(sha256, classification)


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
    max_bytes = options.max_file_mb * 1024 * 1024
    try:
        rules = load_rules(options.rules_path)
        cache = TriageCache(options.cache_path) if options.cache_path else None
    except (RulesError, CacheError) as exc:
        raise TriageServiceError(str(exc)) from exc
    candidates: list[_Candidate] = []
    hashes: dict[str, _Candidate] = {}

    try:
        for index, path in enumerate(documents, start=1):
            if is_cancelled and is_cancelled():
                raise PlanningCancelled("Document planning was cancelled")
            if on_progress:
                on_progress(index, len(documents), path)
            try:
                size = path.stat().st_size
                if size > max_bytes:
                    raise ExtractionError(
                        f"File is {size / 1024 / 1024:.1f} MiB; "
                        f"limit is {options.max_file_mb} MiB"
                    )
                original_hash = sha256_file(path)
                primary = hashes.get(original_hash)
                if primary:
                    candidate = _Candidate(
                        source=path.resolve(strict=True),
                        classification=primary.classification,
                        sha256=original_hash,
                        used_ocr=primary.used_ocr,
                        text_length=primary.text_length,
                        rules_applied=primary.rules_applied,
                        cache_hit=True,
                        corrected=primary.corrected,
                        duplicate_of=primary.source,
                    )
                    candidates.append(candidate)
                    continue

                cached = cache.get(
                    original_hash,
                    model=client.model,
                    ocr_language=options.ocr_language,
                ) if cache else None
                if cached:
                    classification = cached.classification
                    used_ocr = cached.used_ocr
                    text_length = 1000
                    cache_hit = True
                    corrected = cached.corrected
                else:
                    extracted = extract_document(path, ocr_language=options.ocr_language)
                    classification = client.classify(
                        truncate_for_llm(extracted.text), original_path=path
                    )
                    used_ocr = extracted.used_ocr
                    text_length = len(extracted.text)
                    cache_hit = False
                    corrected = False
                    if cache:
                        cache.put(
                            original_hash,
                            model=client.model,
                            ocr_language=options.ocr_language,
                            classification=classification,
                            used_ocr=used_ocr,
                        )
                classification, applied = apply_rules(
                    classification, original_path=path, rules=rules
                )
                if sha256_file(path) != original_hash:
                    raise FileOperationError("File changed while it was being analyzed")
                candidate = _Candidate(
                    source=path.resolve(strict=True),
                    classification=classification,
                    sha256=original_hash,
                    used_ocr=used_ocr,
                    text_length=text_length,
                    rules_applied=applied,
                    cache_hit=cache_hit,
                    corrected=corrected,
                )
                candidates.append(candidate)
                hashes[original_hash] = candidate
            except (OSError, ExtractionError, OllamaResponseError, FileOperationError) as exc:
                result.failures.append(PlanningFailure(path=path, message=str(exc)))
    finally:
        if cache:
            cache.close()

    # Clear scanner filename drift for obvious numbered page series by reusing the
    # strongest classification in that series. Files are never merged automatically.
    series: dict[str, list[_Candidate]] = {}
    for candidate in candidates:
        key = _scan_series_key(candidate.source)
        if key:
            series.setdefault(key, []).append(candidate)
    for members in series.values():
        if len(members) < 2:
            continue
        best = max(members, key=lambda item: _confidence(item)[0])
        for member in members:
            if _confidence(member)[0] < 0.6 and not member.corrected:
                member.classification = best.classification

    reserved: set[Path] = set()
    primary_destinations: dict[str, Path] = {}
    for candidate in candidates:
        if candidate.duplicate_of:
            destination = primary_destinations[candidate.sha256]
        else:
            destination = unique_destination(
                build_destination(
                    candidate.source,
                    output_root,
                    candidate.classification,
                    group_by_entity=options.group_by_entity,
                ),
                reserved,
            )
            primary_destinations[candidate.sha256] = destination
        confidence, label, reasons = _confidence(candidate)
        result.documents.append(
            PlannedDocument(
                source=candidate.source,
                destination=destination,
                classification=candidate.classification,
                original_sha256=candidate.sha256,
                used_ocr=candidate.used_ocr,
                confidence=confidence,
                confidence_label=label,
                review_reasons=reasons,
                rules_applied=candidate.rules_applied,
                cache_hit=candidate.cache_hit,
                corrected=candidate.corrected,
                duplicate_of=candidate.duplicate_of,
                group_id=_group_id(candidate.source, candidate.classification),
            )
        )
    return result
