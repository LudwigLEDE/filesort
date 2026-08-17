import pytest
from pydantic import ValidationError

from doc_triage.models import DocumentClassification


def classification(**updates: str) -> DocumentClassification:
    values = {
        "category": "Invoices",
        "document_date": "2025-02-03",
        "sender_or_entity": "Acme",
        "summary_title": "Service Invoice",
        "suggested_filename": "2025-02-03_Acme_Service_Invoice.pdf",
    }
    values.update(updates)
    if "document_date" in updates and "suggested_filename" not in updates:
        values["suggested_filename"] = f"{updates['document_date']}_Acme_Service_Invoice.pdf"
    return DocumentClassification.model_validate(values)


def test_accepts_unknown_date() -> None:
    assert classification(document_date="UNKNOWN").document_date == "UNKNOWN"


@pytest.mark.parametrize("date", ["2025-2-03", "2025-02-30", "03-02-2025", ""])
def test_rejects_invalid_date(date: str) -> None:
    with pytest.raises(ValidationError):
        classification(document_date=date)


def test_forbids_extra_fields() -> None:
    with pytest.raises(ValidationError):
        DocumentClassification.model_validate(
            {
                **classification().model_dump(),
                "explanation": "not allowed",
            }
        )
