"""Strict structured-output client for a locally running Ollama server."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError

from doc_triage.models import DocumentClassification


class OllamaError(RuntimeError):
    """A user-actionable Ollama connection, model, or response error."""


SYSTEM_PROMPT = """You classify documents for a private local filing system.
Return only JSON conforming exactly to the supplied schema.

Rules:
- Choose a short, stable category such as Invoices, Taxes, Medical, Contracts, or Personal.
- Use the document's actual date, not today's date. If no reliable date exists, use UNKNOWN.
- sender_or_entity and summary_title must be concise and filesystem-friendly.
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
            raise OllamaError(
                f"Cannot connect to Ollama at {self.base_url}. Start it with `ollama serve`."
            ) from exc
        except httpx.TimeoutException as exc:
            raise OllamaError(
                f"Ollama did not respond within {self.timeout:g} seconds for model {self.model!r}."
            ) from exc
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:500]
            raise OllamaError(f"Ollama returned HTTP {exc.response.status_code}: {detail}") from exc
        except httpx.RequestError as exc:
            raise OllamaError(f"Ollama request failed: {exc}") from exc

    def ensure_model_available(self) -> None:
        response = self._request("GET", "/api/tags")
        try:
            names = {item["name"] for item in response.json().get("models", [])}
        except (ValueError, KeyError, TypeError) as exc:
            raise OllamaError("Ollama returned an invalid model list") from exc

        requested = self.model
        requested_latest = requested if ":" in requested else f"{requested}:latest"
        if requested not in names and requested_latest not in names:
            available = ", ".join(sorted(names)) or "none"
            raise OllamaError(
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
            "format": DocumentClassification.model_json_schema(),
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
            raise OllamaError("Ollama returned an invalid chat response") from exc

        try:
            data = json.loads(content)
        except (json.JSONDecodeError, TypeError) as exc:
            raise OllamaError(f"Ollama returned invalid JSON: {str(content)[:300]}") from exc
        try:
            return DocumentClassification.model_validate(data)
        except ValidationError as exc:
            raise OllamaError(f"Ollama output did not match the required schema: {exc}") from exc
