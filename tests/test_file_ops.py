import json
from pathlib import Path

import pytest

from doc_triage.file_ops import (
    FileOperationError,
    build_destination,
    create_operations,
    execute_operations,
    rollback_manifest,
    sanitize_component,
    unique_destination,
)
from doc_triage.models import DocumentClassification, ManifestStatus


def classification() -> DocumentClassification:
    return DocumentClassification(
        category="Bills/Utilities",
        document_date="2025-01-09",
        sender_or_entity="Acme: Power",
        summary_title="January / electricity",
        suggested_filename="2025-01-09_Acme_Power_January_electricity.pdf",
    )


def test_safe_destination_cannot_create_nested_llm_paths(tmp_path: Path) -> None:
    source = tmp_path / "scan.PDF"
    destination = build_destination(source, tmp_path / "out", classification())
    assert destination == (
        tmp_path / "out" / "Bills_Utilities" / "2025-01-09_Acme_Power_January_electricity.pdf"
    )


def test_sanitize_empty_component() -> None:
    assert sanitize_component("///:::...", fallback="Unknown") == "Unknown"


def test_unique_destination_reserves_batch_names(tmp_path: Path) -> None:
    reserved: set[Path] = set()
    candidate = tmp_path / "file.pdf"
    assert unique_destination(candidate, reserved).name == "file.pdf"
    assert unique_destination(candidate, reserved).name == "file_2.pdf"


def test_move_transaction_and_rollback(tmp_path: Path) -> None:
    source = tmp_path / "in" / "original.txt"
    source.parent.mkdir()
    source.write_text("private content", encoding="utf-8")
    destination = tmp_path / "out" / "Personal" / "renamed.txt"
    manifest = tmp_path / "manifest.json"

    operations = create_operations([(source, destination)])
    execute_operations(operations, manifest)
    assert not source.exists()
    assert destination.read_text(encoding="utf-8") == "private content"

    assert rollback_manifest(manifest) == 1
    assert source.read_text(encoding="utf-8") == "private content"
    assert not destination.exists()
    data = json.loads(manifest.read_text(encoding="utf-8"))
    assert data["status"] == ManifestStatus.ROLLED_BACK


def test_copy_transaction_and_rollback(tmp_path: Path) -> None:
    source = tmp_path / "original.txt"
    source.write_text("private content", encoding="utf-8")
    destination = tmp_path / "out" / "copy.txt"
    manifest = tmp_path / "manifest.json"

    execute_operations(create_operations([(source, destination)], copy=True), manifest)
    assert source.exists() and destination.exists()
    assert rollback_manifest(manifest) == 1
    assert source.exists() and not destination.exists()


def test_rollback_refuses_modified_destination(tmp_path: Path) -> None:
    source = tmp_path / "original.txt"
    source.write_text("first", encoding="utf-8")
    destination = tmp_path / "out" / "renamed.txt"
    manifest = tmp_path / "manifest.json"
    execute_operations(create_operations([(source, destination)]), manifest)
    destination.write_text("changed", encoding="utf-8")

    with pytest.raises(FileOperationError, match="modified"):
        rollback_manifest(manifest)
    assert destination.exists()


def test_batch_failure_automatically_restores_completed_moves(tmp_path: Path) -> None:
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_text("first", encoding="utf-8")
    second.write_text("second", encoding="utf-8")
    first_destination = tmp_path / "out" / "first-renamed.txt"
    second_destination = tmp_path / "out" / "second-renamed.txt"
    manifest = tmp_path / "manifest.json"
    operations = create_operations([(first, first_destination), (second, second_destination)])
    second_destination.parent.mkdir()
    second_destination.write_text("unrelated race winner", encoding="utf-8")

    with pytest.raises(FileOperationError, match="Destination appeared"):
        execute_operations(operations, manifest)

    assert first.read_text(encoding="utf-8") == "first"
    assert second.read_text(encoding="utf-8") == "second"
    assert not first_destination.exists()
    assert second_destination.read_text(encoding="utf-8") == "unrelated race winner"
