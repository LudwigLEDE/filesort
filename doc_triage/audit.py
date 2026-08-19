"""Polished local JSON and HTML audit reports."""

from __future__ import annotations

import html
import json
from datetime import UTC, datetime
from pathlib import Path

from doc_triage.service import PlanningResult


def _audit_data(result: PlanningResult, *, mode: str, manifest: Path | None) -> dict:
    return {
        "product": "KlarFold",
        "created_at": datetime.now(UTC).isoformat(),
        "mode": mode,
        "manifest": str(manifest) if manifest else None,
        "summary": {
            "planned": len([item for item in result.documents if not item.duplicate_of]),
            "duplicates": len([item for item in result.documents if item.duplicate_of]),
            "failures": len(result.failures),
            "cache_hits": len([item for item in result.documents if item.cache_hit]),
        },
        "documents": [
            {
                "source": str(item.source),
                "destination": str(item.destination),
                "sha256": item.original_sha256,
                "category": item.classification.category,
                "document_date": item.classification.document_date,
                "sender_or_entity": item.classification.sender_or_entity,
                "summary_title": item.classification.summary_title,
                "confidence": item.confidence,
                "confidence_label": item.confidence_label,
                "review_reasons": list(item.review_reasons),
                "rules_applied": list(item.rules_applied),
                "used_ocr": item.used_ocr,
                "cache_hit": item.cache_hit,
                "corrected": item.corrected,
                "duplicate_of": str(item.duplicate_of) if item.duplicate_of else None,
                "group": item.group_id,
            }
            for item in result.documents
        ],
        "failures": [
            {"path": str(failure.path), "message": failure.message}
            for failure in result.failures
        ],
        "warnings": result.warnings,
    }


def write_audit_reports(
    result: PlanningResult,
    *,
    directory: Path,
    mode: str,
    manifest: Path | None = None,
) -> tuple[Path, Path]:
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S_%fZ")
    json_path = directory / f".klarfold_audit_{stamp}.json"
    html_path = directory / f".klarfold_audit_{stamp}.html"
    data = _audit_data(result, mode=mode, manifest=manifest)
    json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    rows = []
    for document in data["documents"]:
        confidence = int(float(document["confidence"]) * 100)
        duplicate = f"Duplicate of {document['duplicate_of']}" if document["duplicate_of"] else ""
        reasons = "; ".join(document["review_reasons"])
        rows.append(
            "<tr>"
            f"<td>{html.escape(document['source'])}</td>"
            f"<td>{html.escape(document['category'])}</td>"
            f"<td>{html.escape(document['sender_or_entity'])}</td>"
            f"<td>{html.escape(document['document_date'])}</td>"
            "<td><span class='confidence "
            f"{document['confidence_label'].lower()}'>{confidence}%</span>"
            f"<br><small>{html.escape(reasons)}</small></td>"
            f"<td>{html.escape(document['destination'])}<br><small>{html.escape(duplicate)}</small></td>"
            "</tr>"
        )
    summary = data["summary"]
    document_rows = "\n".join(rows) or "<tr><td colspan='6'>No documents</td></tr>"
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>KlarFold audit report</title><style>
:root{{--ink:#102a43;--teal:#168f83;--bg:#f5f7f9;--line:#d9e2ec;
--amber:#b7791f;--red:#b42318}}
body{{font:14px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
margin:0;background:var(--bg);color:#18212b}}
main{{max-width:1400px;margin:auto;padding:36px}} h1{{color:var(--ink);margin-bottom:4px}}
.subtitle{{color:#52606d}} .cards{{display:flex;gap:12px;margin:24px 0;flex-wrap:wrap}}
.card{{background:white;border:1px solid var(--line);border-radius:12px;
padding:16px 22px;min-width:120px}}
.card strong{{font-size:24px;display:block;color:var(--ink)}}
table{{width:100%;border-collapse:collapse;background:white}}
th,td{{text-align:left;vertical-align:top;padding:12px;
border-bottom:1px solid var(--line)}} th{{background:#eaf4f3;color:var(--ink)}}
small{{color:#66788a}} .confidence{{font-weight:700}}
.high{{color:var(--teal)}} .medium{{color:var(--amber)}} .low{{color:var(--red)}}
</style></head><body><main><h1>KlarFold audit report</h1>
<div class="subtitle">{html.escape(data['created_at'])} · {html.escape(mode)}</div>
<div class="cards"><div class="card"><strong>{summary['planned']}</strong>planned</div>
<div class="card"><strong>{summary['duplicates']}</strong>duplicates</div>
<div class="card"><strong>{summary['cache_hits']}</strong>cache hits</div>
<div class="card"><strong>{summary['failures']}</strong>failures</div></div>
<table><thead><tr><th>Original</th><th>Category</th><th>Entity</th><th>Date</th><th>Confidence</th><th>Destination</th></tr></thead>
<tbody>{document_rows}</tbody></table></main></body></html>"""
    html_path.write_text(page, encoding="utf-8")
    return json_path, html_path
