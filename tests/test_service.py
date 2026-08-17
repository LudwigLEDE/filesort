from pathlib import Path

import pytest

from doc_triage.models import DocumentClassification
from doc_triage.service import (
    PlanningCancelled,
    PlanningOptions,
    discover_documents,
    plan_documents,
)


class FakeClient:
    def classify(self, text: str, *, original_path: Path) -> DocumentClassification:
        return DocumentClassification(
            category="Personal",
            document_date="2025-04-05",
            sender_or_entity="Example",
            summary_title="Local Document",
            suggested_filename="2025-04-05_Example_Local_Document.txt",
        )


def test_discovery_skips_hidden_symlinks_and_output_tree(tmp_path: Path) -> None:
    (tmp_path / "visible.txt").write_text("visible", encoding="utf-8")
    (tmp_path / ".hidden.txt").write_text("hidden", encoding="utf-8")
    output = tmp_path / "Organized"
    output.mkdir()
    (output / "old.txt").write_text("already organized", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(tmp_path / "visible.txt")

    documents, warnings = discover_documents(tmp_path, output_root=output)

    assert documents == [tmp_path / "visible.txt"]
    assert warnings == []


def test_shared_planner_records_hash_and_destination(tmp_path: Path) -> None:
    source = tmp_path / "messy.txt"
    source.write_text("private local document", encoding="utf-8")

    result = plan_documents(
        source,
        output_root=tmp_path / "Organized",
        client=FakeClient(),  # type: ignore[arg-type]
        options=PlanningOptions(),
    )

    assert not result.failures
    assert len(result.documents) == 1
    planned = result.documents[0]
    assert len(planned.original_sha256) == 64
    assert planned.destination.name == "2025-04-05_Example_Local_Document.txt"
    assert source.exists()
    assert not (tmp_path / "Organized").exists()


def test_shared_planner_can_be_cancelled(tmp_path: Path) -> None:
    source = tmp_path / "note.txt"
    source.write_text("private", encoding="utf-8")
    with pytest.raises(PlanningCancelled):
        plan_documents(
            source,
            output_root=tmp_path / "Organized",
            client=FakeClient(),  # type: ignore[arg-type]
            options=PlanningOptions(),
            is_cancelled=lambda: True,
        )
