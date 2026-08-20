"""Strict structured-output client for a locally running Ollama server."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from doc_triage.file_ops import build_safe_filename
from doc_triage.models import DocumentClassification, normalize_document_date


class OllamaError(RuntimeError):
    """A user-actionable Ollama connection, model, or response error."""


class OllamaServiceError(OllamaError):
    """A server/model failure that is not specific to one document."""


class OllamaResponseError(OllamaError):
    """A single model response that failed JSON or Pydantic validation."""


def ollama_output_schema() -> dict[str, Any]:
    """Return the strict schema subset supported by Ollama's grammar compiler.

    Ollama 0.32 rejects some valid JSON Schema keywords emitted by Pydantic (notably
    regex ``pattern`` constraints) with ``failed to parse grammar``. Shape and types
    remain grammar-enforced here; the complete Pydantic model performs semantic,
    length, date, and filename validation after generation.
    """
    pydantic_schema = DocumentClassification.model_json_schema()
    properties = {
        name: {"type": definition["type"]}
        for name, definition in pydantic_schema["properties"].items()
    }
    return {
        "type": "object",
        "properties": properties,
        "required": pydantic_schema["required"],
        "additionalProperties": False,
    }


SYSTEM_PROMPT = """You classify documents for a private local filing system.
Return only JSON conforming exactly to the supplied schema.

Rules:
- Choose exactly one stable category from: Banking, Contracts, Credit_Reports, Education,
  Employment, Finance, Government, Housing, Insurance, Invoices, Legal, Medical, Other,
  Personal, Taxes.
- Creditworthiness, credit-bureau, or credit-report documents from CRIF, SCHUFA,
  Experian, Equifax, and similar entities belong in Credit_Reports.
- For Credit_Reports, sender_or_entity must be the bureau/provider organization, never
  the consumer or person who is the subject of the report.
- Use the document's actual date, not today's date. If no reliable date exists, use UNKNOWN.
- sender_or_entity must be the canonical organization or sender brand. Prefer "CRIF" over
  "CRIF GmbH" and omit legal suffixes such as GmbH, AG, Ltd, LLC, or Inc.
- summary_title must be concise and filesystem-friendly.
- suggested_filename must be DATE_Entity_Title followed by the provided original extension.
- Do not invent identifying facts. Do not add explanation or Markdown.
"""


class OllamaClient:
    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        model: str = "llama3.2",
        timeout: float = 120.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            with httpx.Client(base_url=self.base_url, timeout=self.timeout) as client:
                response = client.request(method, path, **kwargs)
                response.raise_for_status()
                return response
        except httpx.ConnectError as exc:
            raise OllamaServiceError(
                f"Cannot connect to Ollama at {self.base_url}. Start it with `ollama serve`."
            ) from exc
        except httpx.TimeoutException as exc:
            raise OllamaServiceError(
                f"Ollama did not respond within {self.timeout:g} seconds for model {self.model!r}."
            ) from exc
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:500]
            raise OllamaServiceError(
                f"Ollama returned HTTP {exc.response.status_code}: {detail}"
            ) from exc
        except httpx.RequestError as exc:
            raise OllamaServiceError(f"Ollama request failed: {exc}") from exc

    def ensure_model_available(self) -> None:
        response = self._request("GET", "/api/tags")
        try:
            names = {item["name"] for item in response.json().get("models", [])}
        except (ValueError, KeyError, TypeError) as exc:
            raise OllamaServiceError("Ollama returned an invalid model list") from exc

        requested = self.model
        requested_latest = requested if ":" in requested else f"{requested}:latest"
        if requested not in names and requested_latest not in names:
            available = ", ".join(sorted(names)) or "none"
            raise OllamaServiceError(
                f"Ollama model {requested!r} is not installed (available: {available}). "
                f"Install it with `ollama pull {requested}`."
            )

    def classify(self, text: str, *, original_path: Path) -> DocumentClassification:
        extension = original_path.suffix.lower()
        user_prompt = (
            f"Original filename: {original_path.name}\n"
            f"Required extension: {extension}\n\n"
            f"Document content:\n{text}"
        )
        payload = {
            "model": self.model,
            "stream": False,
            "format": ollama_output_schema(),
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "options": {"temperature": 0, "num_ctx": 4096},
        }
        response = self._request("POST", "/api/chat", json=payload)
        try:
            body = response.json()
            content = body["message"]["content"]
        except (ValueError, KeyError, TypeError) as exc:
            raise OllamaServiceError("Ollama returned an invalid chat response") from exc

        try:
            data = json.loads(content)
        except (json.JSONDecodeError, TypeError) as exc:
            raise OllamaResponseError(
                f"Ollama returned invalid JSON: {str(content)[:300]}"
            ) from exc
        try:
            return DocumentClassification.model_validate(data)
        except ValidationError as exc:
            errors = exc.errors(include_url=False, include_context=False, include_input=False)
            only_filename_drift = errors and all(
                error.get("loc") == ("suggested_filename",) for error in errors
            )
            raw_filename = data.get("suggested_filename") if isinstance(data, dict) else None
            if only_filename_drift and isinstance(raw_filename, str) and raw_filename.strip():
                # Small local models often omit date hyphens despite an otherwise correct
                # classification. Validate every substantive field with a safe placeholder,
                # then rebuild and revalidate the redundant filename deterministically.
                extension = original_path.suffix.lower()
                raw_date = data.get("document_date", "UNKNOWN")
                try:
                    date = normalize_document_date(raw_date)
                except ValueError:
                    date = "UNKNOWN"
                bootstrap = dict(data)
                bootstrap["suggested_filename"] = f"{date}_Entity_Document{extension}"
                try:
                    validated = DocumentClassification.model_validate(bootstrap)
                    canonical = build_safe_filename(validated, extension)
                    return DocumentClassification.model_validate(
                        {**validated.model_dump(), "suggested_filename": canonical}
                    )
                except (ValidationError, ValueError):
                    pass
            raise OllamaResponseError(
                f"Ollama output did not match the required schema: {exc}"
            ) from exc
