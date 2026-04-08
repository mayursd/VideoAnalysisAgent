#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import shutil
from html import escape
from pathlib import Path
from typing import Any
from uuid import uuid4

from common import chicago_timestamp_slug, html_document, issue_to_alert, load_json, render_markdown_to_basic_html, safe_report_name, utc_now, write_json, write_text


def evenly_spaced_items(values: list[str], count: int) -> list[str]:
    if count <= 0 or not values:
        return []
    if len(values) <= count:
        return values[:]
    if count == 1:
        return [values[len(values) // 2]]
    last_index = len(values) - 1
    indexes = sorted({round((last_index * idx) / (count - 1)) for idx in range(count)})
    return [values[index] for index in indexes]


def extract_model_image_index(value: str) -> int | None:
    match = re.fullmatch(r"image[\s_-]*(\d+)(?:\.(?:jpg|jpeg|png|webp))?", value.strip().lower())
    if not match:
        return None
    try:
        index = int(match.group(1))
    except ValueError:
        return None
    return index if index > 0 else None


def build_frame_catalog(candidate: dict[str, Any]) -> dict[str, str]:
    manifest_path = candidate.get("video_evidence_manifest")
    if not manifest_path:
        return {}
    path = Path(str(manifest_path))
    if not path.exists():
        return {}
    payload = load_json(path)
    catalog: dict[str, str] = {}
    for key in ("frame_paths", "analysis_frame_paths", "worker_frame_paths"):
        for raw_path in payload.get(key, []):
            raw = str(raw_path)
            catalog[Path(raw).name] = raw
            catalog[raw] = raw
    worker_paths = [str(item) for item in payload.get("worker_frame_paths", [])]
    analysis_paths = [str(item) for item in payload.get("analysis_frame_paths", [])]
    frame_paths = [str(item) for item in payload.get("frame_paths", [])]
    for worker_path, analysis_path in zip(worker_paths, analysis_paths):
        catalog[Path(worker_path).name] = analysis_path

    render_paths = analysis_paths or frame_paths or worker_paths
    for index, render_path in enumerate(render_paths, start=1):
        catalog[f"image{index}"] = render_path
        catalog[f"image{index}.jpg"] = render_path
        catalog[f"image_{index}"] = render_path
        catalog[f"image_{index}.jpg"] = render_path
    for index, render_path in enumerate(analysis_paths, start=1):
        catalog[f"frame-{index:02d}.jpg"] = render_path
        catalog[f"frame-{index:02d}"] = render_path
    return catalog


def load_issue_evidence(candidate: dict[str, Any], analysis: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    frame_catalog = build_frame_catalog(candidate)
    issues = analysis["issues"]
    mapping: dict[str, list[dict[str, Any]]] = {}
    any_explicit_frames = False

    for issue in issues:
        issue_items: list[dict[str, Any]] = []
        for frame_ref in issue.get("evidence_frames", []):
            raw_frame_ref = str(frame_ref.get("frame") or "")
            resolved_path = frame_catalog.get(raw_frame_ref, raw_frame_ref)
            if resolved_path == raw_frame_ref:
                image_index = extract_model_image_index(raw_frame_ref)
                if image_index is not None:
                    resolved_path = frame_catalog.get(f"image{image_index}", raw_frame_ref)
            issue_items.append({
                "path": resolved_path,
                "label": Path(resolved_path).name,
                "caption": str(frame_ref.get("caption") or ""),
                "confidence": float(frame_ref.get("confidence") or 0.0),
            })
        if issue_items:
            any_explicit_frames = True
        mapping[issue["issue_id"]] = issue_items

    if any_explicit_frames:
        return mapping

    fallback_paths = evenly_spaced_items(list(dict.fromkeys(frame_catalog.values())), len(issues))
    for issue, frame_path in zip(issues, fallback_paths):
        mapping[issue["issue_id"]] = [{
            "path": frame_path,
            "label": Path(frame_path).name,
            "caption": "Representative evidence frame selected from extracted walkthrough images.",
            "confidence": 0.40,
        }]
    return mapping


def build_markdown(candidate: dict[str, Any], analysis: dict[str, Any], issue_evidence: dict[str, list[dict[str, Any]]] | None = None) -> str:
    property_record = candidate["property"]
    issue_evidence = issue_evidence or {}
    property_name = str(property_record.get("name") or property_record.get("id") or "Unknown property")
    property_address = str(property_record.get("address") or "Not provided")
    property_inbox = str(property_record.get("email_id") or "Not provided")
    room_lines = "\n".join(
        f"- {room['name']}: score {room['condition_score']}/10; {'; '.join(room['observations'])}"
        for room in analysis["rooms"]
    )
    issue_blocks: list[str] = []
    for issue in analysis["issues"]:
        block = f"- [{issue['severity']}] {issue['location']}: {issue['description']} Action: {issue['recommended_action']} ({issue['timeframe']})"
        evidence_items = issue_evidence.get(issue.get("issue_id", ""), [])
        if evidence_items:
            block += f" Evidence image: {evidence_items[0]['label']}"
            if evidence_items[0].get("caption"):
                block += f" Caption: {evidence_items[0]['caption']}"
        issue_blocks.append(block)
    issue_lines = "\n".join(issue_blocks) or "- No actionable issues detected."
    missing = "\n".join(f"- {item}" for item in analysis.get("missing_coverage", [])) or "- None"
    return f"""# Property Inspection Report

## Property
- Name: {property_name}
- Address: {property_address}
- Inbox: {property_inbox}
- Visit message id: {candidate['message_id']}

## Executive Summary
{analysis['summary']}

## Overall Condition Score
{analysis['overall_condition_score']}/10

## Rooms Covered
{room_lines}

## Prioritized Issues
{issue_lines}

## Missing Coverage
{missing}

## Recommendations
- Review all high-severity items first.
- Use the attached alert list for follow-up scheduling.
- Store this run with the visit record for trend tracking.
"""


def build_report_html(
    candidate: dict[str, Any],
    analysis: dict[str, Any],
    markdown: str,
    issue_evidence: dict[str, list[dict[str, Any]]] | None = None,
) -> str:
    issue_evidence = issue_evidence or {}
    property_record = candidate["property"]
    base_html = render_markdown_to_basic_html(markdown)
    if not analysis["issues"]:
        return html_document(f"{property_record['name']} inspection report", base_html)

    issue_sections: list[str] = ["<h2>Prioritized Issues With Evidence</h2>"]
    for issue in analysis["issues"]:
        severity = escape(issue["severity"])
        evidence_html = ""
        fallback_evidence_html = '<p class="meta">No representative frame attached for this issue.</p>'
        for evidence_item in issue_evidence.get(issue.get("issue_id", ""), []):
            path = Path(str(evidence_item["path"]))
            if not path.exists():
                continue
            caption = escape(str(evidence_item.get("caption") or "Representative evidence frame"))
            confidence = float(evidence_item.get("confidence") or 0.0)
            evidence_html += (
                "<figure class=\"issue-evidence\">"
                f"<img src=\"{escape(path.resolve().as_uri())}\" alt=\"Representative evidence for {escape(issue['location'])}\">"
                "<figcaption>"
                f"<span class=\"issue-evidence-caption\">{caption}</span>"
                f"<span class=\"issue-evidence-meta\">{escape(path.name)} · confidence {confidence:.2f}</span>"
                "</figcaption>"
                "</figure>"
            )
        issue_sections.append(
            "<section class=\"issue-card\">"
            f"<h3 class=\"severity-{severity}\">{escape(issue['location'])} ({severity})</h3>"
            f"<p><strong>Description:</strong> {escape(issue['description'])}</p>"
            f"<p><strong>Recommended action:</strong> {escape(issue['recommended_action'])}</p>"
            f"<p><strong>Timeframe:</strong> {escape(issue['timeframe'])}</p>"
            f"<p class=\"meta\"><strong>Evidence summary:</strong> {escape(issue['evidence'])}</p>"
            f"{evidence_html or fallback_evidence_html}"
            "</section>"
        )
    return html_document(
        f"{property_record['name']} inspection report",
        base_html + "\n" + "\n".join(issue_sections),
    )


def append_issue_evidence_markdown(
    markdown: str,
    analysis: dict[str, Any],
    issue_evidence: dict[str, list[dict[str, Any]]] | None = None,
) -> str:
    issue_evidence = issue_evidence or {}
    if not analysis["issues"]:
        return markdown
    lines = [markdown.rstrip(), "", "## Prioritized Issue Evidence"]
    for issue in analysis["issues"]:
        lines.append(f"- {issue['location']} ({issue['severity']})")
        evidence_items = issue_evidence.get(issue.get("issue_id", ""), [])
        if evidence_items:
            for item in evidence_items:
                lines.append(f"- Evidence frame: {item['label']}")
                lines.append(f"- Evidence caption: {item['caption']}")
                lines.append(f"- Evidence confidence: {item['confidence']:.2f}")
                lines.append(f"- Evidence path: {item['path']}")
        else:
            lines.append("- Evidence frame: not attached")
    return "\n".join(lines) + "\n"


def build_alerts(candidate: dict[str, Any], analysis: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        issue_to_alert(issue, candidate["property"]["id"], analysis["visit_id"])
        for issue in analysis["issues"]
    ]


def render_pdf_with_reportlab(
    candidate: dict[str, Any],
    analysis: dict[str, Any],
    issue_evidence: dict[str, list[dict[str, Any]]],
    output_path: Path,
) -> Path | None:
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import LETTER
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import inch
        from reportlab.lib.utils import ImageReader
        from reportlab.platypus import Image as RLImage
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer
    except Exception:
        return None

    property_record = candidate["property"]
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=24,
        textColor=colors.HexColor("#102A43"),
        spaceAfter=10,
    )
    heading_style = ParagraphStyle(
        "ReportHeading",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        textColor=colors.HexColor("#102A43"),
        spaceBefore=10,
        spaceAfter=6,
    )
    issue_style = ParagraphStyle(
        "IssueHeading",
        parent=styles["Heading3"],
        fontName="Helvetica-Bold",
        fontSize=12,
        leading=15,
        textColor=colors.HexColor("#B54708"),
        spaceBefore=8,
        spaceAfter=4,
    )
    body_style = ParagraphStyle(
        "ReportBody",
        parent=styles["BodyText"],
        fontName="Helvetica",
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#1F2933"),
        spaceAfter=5,
    )
    meta_style = ParagraphStyle(
        "ReportMeta",
        parent=body_style,
        textColor=colors.HexColor("#486581"),
        fontSize=9,
        leading=12,
        spaceAfter=4,
    )
    small_style = ParagraphStyle(
        "ReportSmall",
        parent=body_style,
        fontSize=9,
        leading=11,
        spaceAfter=3,
    )

    story: list[Any] = []
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=LETTER,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.7 * inch,
        bottomMargin=0.7 * inch,
        title=f"{property_record['name']} inspection report",
        author="OpenClaw Property Video Pipeline",
    )

    story.append(Paragraph("Property Inspection Report", title_style))
    story.append(Paragraph(f"<b>Property:</b> {escape(str(property_record.get('name') or 'Unknown property'))}", body_style))
    story.append(Paragraph(f"<b>Address:</b> {escape(str(property_record.get('address') or 'Not provided'))}", body_style))
    story.append(Paragraph(f"<b>Inbox:</b> {escape(str(property_record.get('email_id') or 'Not provided'))}", body_style))
    story.append(Paragraph(f"<b>Visit message id:</b> {escape(str(candidate.get('message_id') or 'Not provided'))}", meta_style))
    story.append(Spacer(1, 0.12 * inch))

    story.append(Paragraph("Executive Summary", heading_style))
    story.append(Paragraph(escape(str(analysis.get("summary") or "No summary available.")), body_style))
    story.append(Paragraph(f"<b>Overall Condition Score:</b> {escape(str(analysis.get('overall_condition_score') or 'n/a'))}/10", body_style))

    rooms = analysis.get("rooms", [])
    if rooms:
        story.append(Paragraph("Rooms Covered", heading_style))
        for room in rooms:
            observations = "; ".join(str(item) for item in room.get("observations", [])) or "No observations recorded."
            story.append(
                Paragraph(
                    f"<b>{escape(str(room.get('name') or 'Unknown room'))}</b>: "
                    f"score {escape(str(room.get('condition_score') or 'n/a'))}/10; "
                    f"{escape(observations)}",
                    body_style,
                )
            )

    missing_coverage = analysis.get("missing_coverage", [])
    if missing_coverage:
        story.append(Paragraph("Missing Coverage", heading_style))
        for item in missing_coverage:
            story.append(Paragraph(f"• {escape(str(item))}", body_style))

    story.append(Paragraph("Prioritized Issues With Evidence", heading_style))
    issues = analysis.get("issues", [])
    if not issues:
        story.append(Paragraph("No actionable issues detected.", body_style))
    for issue in issues:
        severity = str(issue.get("severity") or "unknown").upper()
        location = escape(str(issue.get("location") or "Unknown location"))
        story.append(Paragraph(f"{location} ({severity})", issue_style))
        story.append(Paragraph(f"<b>Description:</b> {escape(str(issue.get('description') or ''))}", body_style))
        story.append(Paragraph(f"<b>Recommended action:</b> {escape(str(issue.get('recommended_action') or ''))}", body_style))
        story.append(Paragraph(f"<b>Timeframe:</b> {escape(str(issue.get('timeframe') or ''))}", body_style))
        story.append(Paragraph(f"<b>Evidence summary:</b> {escape(str(issue.get('evidence') or ''))}", meta_style))

        evidence_items = issue_evidence.get(str(issue.get("issue_id") or ""), [])
        attached = False
        for evidence_item in evidence_items:
            image_path = Path(str(evidence_item.get("path") or ""))
            if not image_path.exists():
                continue
            try:
                width_px, height_px = ImageReader(str(image_path)).getSize()
            except Exception:
                continue
            max_width = 5.7 * inch
            max_height = 4.7 * inch
            if not width_px or not height_px:
                continue
            scale = min(max_width / width_px, max_height / height_px)
            image = RLImage(str(image_path), width=width_px * scale, height=height_px * scale)
            image.hAlign = "LEFT"
            story.append(image)
            caption = str(evidence_item.get("caption") or "Representative evidence frame")
            confidence = float(evidence_item.get("confidence") or 0.0)
            story.append(Paragraph(escape(caption), small_style))
            story.append(Paragraph(f"{escape(image_path.name)} · confidence {confidence:.2f}", meta_style))
            attached = True
        if not attached:
            story.append(Paragraph("No representative frame attached for this issue.", meta_style))
        story.append(Spacer(1, 0.16 * inch))

    doc.build(story)
    return output_path


def maybe_render_pdf(
    html: str,
    output_path: Path,
    candidate: dict[str, Any] | None = None,
    analysis: dict[str, Any] | None = None,
    issue_evidence: dict[str, list[dict[str, Any]]] | None = None,
) -> Path | None:
    try:
        from weasyprint import HTML  # type: ignore
    except Exception:
        if candidate and analysis and issue_evidence is not None:
            return render_pdf_with_reportlab(candidate, analysis, issue_evidence, output_path)
        return None
    try:
        HTML(string=html).write_pdf(str(output_path))
        return output_path
    except Exception:
        if candidate and analysis and issue_evidence is not None:
            return render_pdf_with_reportlab(candidate, analysis, issue_evidence, output_path)
        return None


def publish_report_exports(
    candidate: dict[str, Any],
    report_dir: str | Path | None,
    markdown_path: Path,
    html_path: Path,
    pdf_path: Path | None,
) -> dict[str, str | None]:
    if not report_dir:
        return {
            "published_markdown_path": None,
            "published_html_path": None,
            "published_pdf_path": None,
        }
    export_dir = Path(report_dir)
    export_dir.mkdir(parents=True, exist_ok=True)
    base_name = f"{safe_report_name(candidate['property']['name'])}_{chicago_timestamp_slug()}"
    published_markdown_path = export_dir / f"{base_name}.md"
    published_html_path = export_dir / f"{base_name}.html"
    shutil.copy2(markdown_path, published_markdown_path)
    shutil.copy2(html_path, published_html_path)
    published_pdf_path: Path | None = None
    if pdf_path and pdf_path.exists():
        published_pdf_path = export_dir / f"{base_name}.pdf"
        shutil.copy2(pdf_path, published_pdf_path)
    return {
        "published_markdown_path": str(published_markdown_path),
        "published_html_path": str(published_html_path),
        "published_pdf_path": str(published_pdf_path) if published_pdf_path else None,
    }


def build_report_artifacts(
    candidate: dict[str, Any],
    analysis: dict[str, Any],
    output_dir: str | Path,
    published_reports_dir: str | Path | None = None,
    report_markdown: str | None = None,
    alert_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    candidate = dict(candidate)
    issue_evidence = load_issue_evidence(candidate, analysis)
    base_markdown = report_markdown or build_markdown(candidate, analysis, issue_evidence=issue_evidence)
    markdown = append_issue_evidence_markdown(base_markdown, analysis, issue_evidence=issue_evidence)
    html = build_report_html(candidate, analysis, markdown, issue_evidence=issue_evidence)
    alerts = alert_records if alert_records is not None else build_alerts(candidate, analysis)

    markdown_path = write_text(output_dir / "report.md", markdown)
    html_path = write_text(output_dir / "report.html", html)
    alerts_path = write_json(output_dir / "alerts.from_report.json", alerts)
    pdf_path = maybe_render_pdf(
        html,
        output_dir / "report.pdf",
        candidate=candidate,
        analysis=analysis,
        issue_evidence=issue_evidence,
    )
    published_paths = publish_report_exports(
        candidate,
        published_reports_dir,
        markdown_path,
        html_path,
        pdf_path,
    )

    manifest = {
        "report_id": str(uuid4()),
        "visit_id": analysis["visit_id"],
        "property_id": candidate["property"]["id"],
        "created_at": utc_now(),
        "markdown_path": str(markdown_path),
        "html_path": str(html_path),
        "pdf_path": str(pdf_path) if pdf_path else None,
        "alerts_path": str(alerts_path),
        "overall_score": analysis["overall_condition_score"],
        "issue_evidence": issue_evidence,
        **published_paths,
    }
    write_json(output_dir / "report_manifest.json", manifest)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Build markdown/html/pdf report artifacts.")
    parser.add_argument("--candidate", required=True, help="Candidate JSON path")
    parser.add_argument("--analysis", required=True, help="Structured analysis JSON path")
    parser.add_argument("--output-dir", required=True, help="Output report directory")
    args = parser.parse_args()

    candidate = load_json(args.candidate)
    analysis = load_json(args.analysis)
    manifest = build_report_artifacts(candidate, analysis, args.output_dir)
    write_json(Path(args.output_dir) / "report_manifest.json", manifest)
    print(Path(args.output_dir) / "report_manifest.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
