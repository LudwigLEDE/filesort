from pathlib import Path

from typer.testing import CliRunner

from doc_triage.cli import app
from doc_triage.llm import OllamaClient
from doc_triage.models import DocumentClassification

runner = CliRunner()


def _install_fake_ollama(monkeypatch) -> None:
    monkeypatch.setattr(OllamaClient, "ensure_model_available", lambda self: None)
    monkeypatch.setattr(
        OllamaClient,
        "classify",
        lambda self, text, original_path: DocumentClassification(
            category="Personal",
            document_date="2025-03-04",
            sender_or_entity="ExampleCo",
            summary_title="Account Notice",
            suggested_filename="2025-03-04_ExampleCo_Account_Notice.txt",
        ),
    )


def test_default_dry_run_does_not_touch_disk(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("KLARFOLD_DATA_DIR", str(tmp_path / "app-data"))
    _install_fake_ollama(monkeypatch)
    source = tmp_path / "messy name.txt"
    source.write_text("A sufficiently useful local document", encoding="utf-8")

    result = runner.invoke(app, ["triage", str(source)])

    assert result.exit_code == 0, result.output
    assert "Dry run" in result.output
    assert source.exists()
    assert not (tmp_path / "Organized").exists()
    assert not list(tmp_path.glob(".triage_manifest_*.json"))


def test_execute_then_cli_rollback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("KLARFOLD_DATA_DIR", str(tmp_path / "app-data"))
    _install_fake_ollama(monkeypatch)
    source = tmp_path / "messy name.txt"
    source.write_text("A sufficiently useful local document", encoding="utf-8")

    execution = runner.invoke(app, ["triage", str(source), "--execute"])

    assert execution.exit_code == 0, execution.output
    destination = (
        tmp_path
        / "Organized"
        / "Personal"
        / "ExampleCo"
        / "2025-03-04_ExampleCo_Account_Notice.txt"
    )
    assert destination.exists()
    assert not source.exists()
    manifests = list(tmp_path.glob(".triage_manifest_*.json"))
    assert len(manifests) == 1

    rollback = runner.invoke(app, ["rollback", "--manifest", str(manifests[0])])
    assert rollback.exit_code == 0, rollback.output
    assert source.exists()
    assert not destination.exists()


def test_rejects_non_loopback_ollama_url(tmp_path: Path) -> None:
    source = tmp_path / "note.txt"
    source.write_text("private", encoding="utf-8")
    result = runner.invoke(
        app,
        ["triage", str(source), "--ollama-url", "https://example.com"],
    )
    assert result.exit_code == 2
    assert "must use localhost" in result.output
