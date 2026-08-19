"""Safe path planning, manifest persistence, execution, and rollback."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import unicodedata
import uuid
from collections.abc import Iterable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from doc_triage.models import (
    DocumentClassification,
    FileOperation,
    ManifestStatus,
    OperationKind,
    OperationState,
    TransactionManifest,
)


class FileOperationError(RuntimeError):
    """Raised when planning, execution, or rollback cannot be completed safely."""


_UNSAFE = re.compile(r"[^\w.() -]+", re.UNICODE)
_SEPARATORS = re.compile(r"[\s_]+")
_RESERVED_MAC_NAMES = {".DS_Store", ".", ".."}
_LEGAL_ENTITY_SUFFIXES = {
    "ag",
    "bv",
    "co",
    "company",
    "corp",
    "corporation",
    "gbr",
    "gmbh",
    "inc",
    "incorporated",
    "kg",
    "limited",
    "llc",
    "ltd",
    "mbh",
    "nv",
    "ohg",
    "plc",
    "sa",
    "sarl",
    "se",
    "ug",
}
_CATEGORY_ALIASES = {
    "bank": "Banking",
    "banking": "Banking",
    "bank statement": "Banking",
    "bank statements": "Banking",
    "bill": "Invoices",
    "bills": "Invoices",
    "contract": "Contracts",
    "contracts": "Contracts",
    "credit": "Credit_Reports",
    "credit bureau": "Credit_Reports",
    "credit bureaus": "Credit_Reports",
    "credit report": "Credit_Reports",
    "credit reports": "Credit_Reports",
    "credit score": "Credit_Reports",
    "education": "Education",
    "employment": "Employment",
    "finance": "Finance",
    "financial": "Finance",
    "government": "Government",
    "healthcare": "Medical",
    "housing": "Housing",
    "insurance": "Insurance",
    "insurances": "Insurance",
    "invoice": "Invoices",
    "invoices": "Invoices",
    "legal": "Legal",
    "medical": "Medical",
    "other": "Other",
    "personal": "Personal",
    "tax": "Taxes",
    "taxes": "Taxes",
}
_CREDIT_BUREAU_FAMILIES = {"CRIF", "Equifax", "Experian", "SCHUFA"}


def sanitize_component(value: str, *, fallback: str, max_length: int = 100) -> str:
    """Return a single macOS-safe path component with predictable separators."""
    normalized = unicodedata.normalize("NFKC", value).replace("/", " ").replace(":", " ")
    normalized = normalized.replace("\\", " ").strip(" .")
    normalized = _UNSAFE.sub("", normalized)
    normalized = _SEPARATORS.sub("_", normalized).strip("._")
    if not normalized or normalized in _RESERVED_MAC_NAMES:
        normalized = fallback
    # APFS commonly limits a UTF-8 filename component to 255 bytes.
    encoded = normalized.encode("utf-8")
    if len(encoded) > max_length:
        encoded = encoded[:max_length]
        while True:
            try:
                normalized = encoded.decode("utf-8").rstrip("._")
                break
            except UnicodeDecodeError:
                encoded = encoded[:-1]
    return normalized or fallback


def canonical_category_component(value: str) -> str:
    """Normalize common model category variants into a stable filing taxonomy."""
    key = re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()
    if key in _CATEGORY_ALIASES:
        return _CATEGORY_ALIASES[key]
    return sanitize_component(value, fallback="Other", max_length=80)


def _routing_key(value: str) -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", ascii_value.casefold()).strip()


def canonical_entity_component(value: str) -> str:
    """Build a stable company/sender folder, dropping trailing legal-form suffixes."""
    key = _routing_key(value)
    if "crif" in key.split():
        return "CRIF"
    if "schufa" in key.split():
        return "SCHUFA"
    if "experian" in key.split():
        return "Experian"
    if "equifax" in key.split():
        return "Equifax"
    if any(
        phrase in key
        for phrase in (
            "bundeswehr",
            "bundesminister der verteidigung",
            "bundesministerium der verteidigung",
            "bundesamt fur das personalmanagement",
        )
    ):
        return "Bundeswehr"

    normalized = sanitize_component(value, fallback="Unknown_Entity", max_length=80)
    parts = normalized.split("_")
    trimmed = list(parts)
    while len(trimmed) > 1 and trimmed[-1].casefold().rstrip(".") in _LEGAL_ENTITY_SUFFIXES:
        trimmed.pop()
    return "_".join(trimmed) or normalized


def optimized_category_component(classification: DocumentClassification) -> str:
    """Correct obvious category drift using high-confidence sender-family rules."""
    entity = canonical_entity_component(classification.sender_or_entity)
    if entity in _CREDIT_BUREAU_FAMILIES:
        return "Credit_Reports"
    if entity == "Bundeswehr":
        return "Employment"

    key = _routing_key(classification.sender_or_entity)
    if any(phrase in key for phrase in ("finanzamt", "tax authority", "steuerverwaltung")):
        return "Taxes"
    if any(
        phrase in key
        for phrase in (
            "bank",
            "sparkasse",
            "kreditinstitut",
            "credit union",
        )
    ):
        return "Banking"
    if any(
        phrase in key
        for phrase in (
            "krankenkasse",
            "versicherung",
            "insurance",
        )
    ):
        return "Insurance"
    if any(
        phrase in key
        for phrase in (
            "arztpraxis",
            "clinic",
            "hospital",
            "klinik",
        )
    ):
        return "Medical"
    return canonical_category_component(classification.category)


def build_safe_filename(classification: DocumentClassification, original_suffix: str) -> str:
    suffix = original_suffix.lower()
    if not suffix.startswith(".") or not re.fullmatch(r"\.[a-z0-9]{1,10}", suffix):
        raise FileOperationError(f"Unsafe or missing source extension: {original_suffix!r}")
    date = classification.document_date
    entity = canonical_entity_component(classification.sender_or_entity)
    title = sanitize_component(classification.summary_title, fallback="Document", max_length=120)
    stem = sanitize_component(
        f"{date}_{entity}_{title}", fallback="UNKNOWN_Document", max_length=230
    )
    # Preserve room for the suffix even with a long multibyte stem.
    max_stem_bytes = 255 - len(suffix.encode("utf-8"))
    while len(stem.encode("utf-8")) > max_stem_bytes:
        stem = stem[:-1].rstrip("._")
    return f"{stem}{suffix}"


def build_destination(
    source: Path,
    output_root: Path,
    classification: DocumentClassification,
    *,
    group_by_entity: bool = True,
) -> Path:
    category = optimized_category_component(classification)
    filename = build_safe_filename(classification, source.suffix)
    if not group_by_entity:
        return output_root / category / filename
    entity = canonical_entity_component(classification.sender_or_entity)
    return output_root / category / entity / filename


def unique_destination(candidate: Path, reserved: set[Path] | None = None) -> Path:
    reserved = reserved if reserved is not None else set()
    candidate = candidate.resolve(strict=False)
    if not candidate.exists() and candidate not in reserved:
        reserved.add(candidate)
        return candidate
    for index in range(2, 10_000):
        alternative = candidate.with_name(f"{candidate.stem}_{index}{candidate.suffix}")
        if not alternative.exists() and alternative not in reserved:
            reserved.add(alternative)
            return alternative
    raise FileOperationError(f"Could not find an available filename for {candidate}")


def sha256_file(path: Path, *, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(chunk_size):
                digest.update(chunk)
    except OSError as exc:
        raise FileOperationError(f"Could not hash {path}: {exc}") from exc
    return digest.hexdigest()


def create_operations(
    plans: Iterable[tuple[Path, Path]], *, copy: bool = False
) -> list[FileOperation]:
    operation_kind = OperationKind.COPY if copy else OperationKind.MOVE
    operations = []
    seen_sources: set[Path] = set()
    for old, new in plans:
        old = old.resolve(strict=True)
        new = new.resolve(strict=False)
        if old in seen_sources:
            raise FileOperationError(f"Source appears more than once: {old}")
        if old == new:
            raise FileOperationError(f"Source and destination are identical: {old}")
        if new.exists():
            raise FileOperationError(f"Destination already exists: {new}")
        seen_sources.add(old)
        operations.append(
            FileOperation(
                old_path=str(old),
                new_path=str(new),
                original_sha256=sha256_file(old),
                operation=operation_kind,
            )
        )
    return operations


def default_manifest_path(base_directory: Path) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    return base_directory / f".triage_manifest_{stamp}.json"


def _write_manifest(path: Path, manifest: TransactionManifest) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(manifest.model_dump(mode="json"), handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        with suppress(OSError):
            temporary.unlink(missing_ok=True)
        raise FileOperationError(f"Could not write transaction manifest {path}: {exc}") from exc


def load_manifest(path: Path) -> TransactionManifest:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return TransactionManifest.model_validate(data)
    except OSError as exc:
        raise FileOperationError(f"Could not read manifest {path}: {exc}") from exc
    except (json.JSONDecodeError, ValidationError) as exc:
        raise FileOperationError(f"Invalid manifest {path}: {exc}") from exc


def execute_operations(operations: list[FileOperation], manifest_path: Path) -> Path:
    if not operations:
        raise FileOperationError("There are no operations to execute")
    manifest_path = manifest_path.resolve(strict=False)
    if manifest_path.exists():
        raise FileOperationError(f"Manifest already exists: {manifest_path}")
    manifest = TransactionManifest(
        created_at=datetime.now(UTC).isoformat(),
        operations=operations,
    )
    _write_manifest(manifest_path, manifest)

    try:
        for operation in manifest.operations:
            if not operation.old.is_file():
                raise FileOperationError(f"Source disappeared before execution: {operation.old}")
            if sha256_file(operation.old) != operation.original_sha256:
                raise FileOperationError(f"Source changed before execution: {operation.old}")
            if operation.new.exists():
                raise FileOperationError(f"Destination appeared before execution: {operation.new}")
            operation.new.parent.mkdir(parents=True, exist_ok=True)
            operation.state = OperationState.STARTED
            _write_manifest(manifest_path, manifest)
            try:
                if operation.operation == OperationKind.COPY:
                    shutil.copy2(operation.old, operation.new)
                else:
                    shutil.move(operation.old, operation.new)
            except (OSError, shutil.Error) as exc:
                action = operation.operation.value
                raise FileOperationError(
                    f"Could not {action} {operation.old} to {operation.new}: {exc}"
                ) from exc
            operation.state = OperationState.COMPLETED
            _write_manifest(manifest_path, manifest)
        manifest.status = ManifestStatus.COMPLETED
        _write_manifest(manifest_path, manifest)
        return manifest_path
    except (Exception, KeyboardInterrupt) as exc:
        manifest.status = ManifestStatus.FAILED
        manifest.error = str(exc)
        with suppress(FileOperationError):
            _write_manifest(manifest_path, manifest)
        try:
            rollback_errors = _rollback_manifest(manifest, manifest_path, automatic=True)
        except FileOperationError as rollback_exc:
            rollback_errors = [str(rollback_exc)]
        detail = (
            f"; automatic rollback errors: {'; '.join(rollback_errors)}" if rollback_errors else ""
        )
        raise FileOperationError(f"Transaction failed: {exc}{detail}") from exc


def _rollback_manifest(
    manifest: TransactionManifest, manifest_path: Path, *, automatic: bool = False
) -> list[str]:
    errors: list[str] = []
    for operation in reversed(manifest.operations):
        old_exists = operation.old.exists()
        new_exists = operation.new.exists()

        if operation.state == OperationState.STARTED and not new_exists:
            try:
                if not old_exists or sha256_file(operation.old) != operation.original_sha256:
                    raise FileOperationError(
                        f"Interrupted operation has neither an intact original nor destination: "
                        f"{operation.old}"
                    )
                operation.state = OperationState.ROLLED_BACK
                _write_manifest(manifest_path, manifest)
            except (OSError, FileOperationError) as exc:
                errors.append(str(exc))
            continue

        should_revert = operation.state in {
            OperationState.STARTED,
            OperationState.COMPLETED,
        }
        if not should_revert:
            continue
        try:
            if not new_exists:
                raise FileOperationError(f"Rollback source is missing: {operation.new}")
            if sha256_file(operation.new) != operation.original_sha256:
                raise FileOperationError(f"Refusing to rollback modified file: {operation.new}")

            if operation.state == OperationState.STARTED and old_exists:
                if sha256_file(operation.old) != operation.original_sha256:
                    raise FileOperationError(
                        f"Refusing to remove interrupted destination because the original "
                        f"changed: {operation.old}"
                    )
                operation.new.unlink()
                operation.state = OperationState.ROLLED_BACK
                _write_manifest(manifest_path, manifest)
                continue

            if operation.operation == OperationKind.COPY:
                if not old_exists or sha256_file(operation.old) != operation.original_sha256:
                    raise FileOperationError(
                        f"Refusing to remove copy because the original is missing or changed: "
                        f"{operation.old}"
                    )
                operation.new.unlink()
            else:
                if old_exists:
                    raise FileOperationError(
                        f"Refusing to overwrite an existing original path: {operation.old}"
                    )
                operation.old.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(operation.new, operation.old)
            operation.state = OperationState.ROLLED_BACK
            _write_manifest(manifest_path, manifest)
        except (OSError, shutil.Error, FileOperationError) as exc:
            errors.append(str(exc))

    manifest.status = ManifestStatus.PARTIAL_ROLLBACK if errors else ManifestStatus.ROLLED_BACK
    if errors:
        prefix = "Automatic rollback" if automatic else "Rollback"
        manifest.error = f"{prefix} incomplete: {'; '.join(errors)}"
    else:
        manifest.error = None
    _write_manifest(manifest_path, manifest)
    return errors


def rollback_manifest(manifest_path: Path) -> int:
    manifest_path = manifest_path.expanduser().resolve(strict=True)
    manifest = load_manifest(manifest_path)
    if manifest.status == ManifestStatus.ROLLED_BACK:
        return 0
    errors = _rollback_manifest(manifest, manifest_path)
    if errors:
        raise FileOperationError("Rollback was incomplete: " + "; ".join(errors))
    return sum(operation.state == OperationState.ROLLED_BACK for operation in manifest.operations)
