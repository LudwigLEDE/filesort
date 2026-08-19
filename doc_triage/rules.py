"""Validated, user-editable local routing rules."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from doc_triage.file_ops import build_safe_filename
from doc_triage.models import DocumentClassification


class RulesError(RuntimeError):
    pass


class CustomRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    entity_contains: str | None = None
    title_contains: str | None = None
    filename_contains: str | None = None
    category: str | None = None
    sender_or_entity: str | None = None

    @model_validator(mode="after")
    def require_match_and_action(self) -> CustomRule:
        if not any((self.entity_contains, self.title_contains, self.filename_contains)):
            raise ValueError("rule requires at least one match condition")
        if not any((self.category, self.sender_or_entity)):
            raise ValueError("rule requires category or sender_or_entity override")
        return self


class RuleSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    rules: list[CustomRule] = Field(default_factory=list)


def load_rules(path: Path | None) -> RuleSet:
    if path is None or not path.exists():
        return RuleSet()
    try:
        return RuleSet.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as exc:
        raise RulesError(f"Could not load rules {path}: {exc}") from exc


def write_example_rules(path: Path) -> Path:
    example = RuleSet(
        rules=[
            CustomRule(
                name="CRIF credit reports",
                entity_contains="CRIF",
                category="Credit_Reports",
                sender_or_entity="CRIF",
            )
        ]
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(example.model_dump(mode="json"), indent=2) + "\n", encoding="utf-8")
    return path


def apply_rules(
    classification: DocumentClassification,
    *,
    original_path: Path,
    rules: RuleSet,
) -> tuple[DocumentClassification, tuple[str, ...]]:
    current = classification
    applied: list[str] = []
    for rule in rules.rules:
        conditions = (
            (rule.entity_contains, current.sender_or_entity),
            (rule.title_contains, current.summary_title),
            (rule.filename_contains, original_path.name),
        )
        if not all(
            expected is None or expected.casefold() in actual.casefold()
            for expected, actual in conditions
        ):
            continue
        updates = current.model_dump()
        if rule.category:
            updates["category"] = rule.category
        if rule.sender_or_entity:
            updates["sender_or_entity"] = rule.sender_or_entity
        bootstrap = {
            **updates,
            "suggested_filename": (
                f"{updates['document_date']}_Entity_Document{original_path.suffix.lower()}"
            ),
        }
        validated = DocumentClassification.model_validate(bootstrap)
        updates["suggested_filename"] = build_safe_filename(validated, original_path.suffix)
        current = DocumentClassification.model_validate(updates)
        applied.append(rule.name)
    return current, tuple(applied)
