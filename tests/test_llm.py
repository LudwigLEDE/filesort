import json
from pathlib import Path

import httpx
import pytest

from doc_triage.llm import OllamaClient, OllamaError


def response(data: dict) -> httpx.Response:
    return httpx.Response(200, json=data, request=httpx.Request("GET", "http://localhost"))


def test_model_check_accepts_implicit_latest(monkeypatch) -> None:
    client = OllamaClient(model="llama3.2")
    monkeypatch.setattr(
        client,
        "_request",
        lambda *args, **kwargs: response({"models": [{"name": "llama3.2:latest"}]}),
    )
    client.ensure_model_available()


def test_model_check_reports_pull_command(monkeypatch) -> None:
    client = OllamaClient(model="llama3.2")
    monkeypatch.setattr(
        client,
        "_request",
        lambda *args, **kwargs: response({"models": []}),
    )
    with pytest.raises(OllamaError, match="ollama pull llama3.2"):
        client.ensure_model_available()


def test_classify_sends_json_schema_and_validates_result(monkeypatch) -> None:
    client = OllamaClient()
    captured = {}
    classification = {
        "category": "Taxes",
        "document_date": "2024-12-31",
        "sender_or_entity": "TaxOffice",
        "summary_title": "Annual Assessment",
        "suggested_filename": "2024-12-31_TaxOffice_Annual_Assessment.pdf",
    }

    def fake_request(method, path, **kwargs):
        captured.update(kwargs["json"])
        return response({"message": {"content": json.dumps(classification)}})

    monkeypatch.setattr(client, "_request", fake_request)
    result = client.classify("private text", original_path=Path("scan.pdf"))

    assert result.category == "Taxes"
    assert captured["stream"] is False
    assert captured["format"]["additionalProperties"] is False
    assert "pattern" not in captured["format"]["properties"]["suggested_filename"]
    assert captured["options"]["temperature"] == 0


def test_classify_rejects_non_json_output(monkeypatch) -> None:
    client = OllamaClient()
    monkeypatch.setattr(
        client,
        "_request",
        lambda *args, **kwargs: response({"message": {"content": "not json"}}),
    )
    with pytest.raises(OllamaError, match="invalid JSON"):
        client.classify("private text", original_path=Path("scan.pdf"))


def test_classify_repairs_only_redundant_filename_formatting(monkeypatch) -> None:
    client = OllamaClient()
    classification = {
        "category": "Invoices",
        "document_date": "2026-08-01",
        "sender_or_entity": "Acme Corp",
        "summary_title": "Office Supplies",
        "suggested_filename": "20260801_Acme_Corp_Office_Supplies.pdf",
    }
    monkeypatch.setattr(
        client,
        "_request",
        lambda *args, **kwargs: response({"message": {"content": json.dumps(classification)}}),
    )

    result = client.classify("private text", original_path=Path("scan.PDF"))

    assert result.suggested_filename == "2026-08-01_Acme_Office_Supplies.pdf"
