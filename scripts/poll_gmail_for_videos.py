#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from common import load_properties, resolve_workflow, run_mcporter_json, utc_now, write_json


VIDEO_MIME_PREFIXES = ("video/",)
VIDEO_EXTENSIONS = (".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm")


def get_nested(payload: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in payload and payload[key] not in (None, ""):
            return payload[key]
    return None


def normalize_address_list(raw_value: Any) -> list[str]:
    if raw_value is None:
        return []
    if isinstance(raw_value, dict):
        values: list[Any] = []
        for key in ("emails", "email", "address", "value"):
            current = raw_value.get(key)
            if current:
                if isinstance(current, list):
                    values.extend(current)
                else:
                    values.append(current)
        return [str(item).strip().lower() for item in values if str(item).strip()]
    if isinstance(raw_value, list):
        values = raw_value
    else:
        values = [raw_value]
    return [str(item).strip().lower() for item in values if str(item).strip()]


def extract_sender_address(raw_value: Any) -> str:
    values = normalize_address_list(raw_value)
    return values[0] if values else ""


def attachment_is_video(attachment: dict[str, Any], extensions: list[str], max_mb: int) -> bool:
    name = str(attachment.get("filename") or attachment.get("name") or "")
    mime_type = str(attachment.get("mimeType") or attachment.get("mime_type") or "")
    size_bytes = int(attachment.get("sizeBytes") or attachment.get("size_bytes") or 0)
    lower_name = name.lower()
    size_allowed = max_mb <= 0 or size_bytes == 0 or size_bytes <= max_mb * 1024 * 1024
    return (
        any(lower_name.endswith(ext.lower()) for ext in extensions)
        or mime_type.startswith(VIDEO_MIME_PREFIXES)
    ) and size_allowed


def collect_attachment_items(result: dict[str, Any]) -> list[dict[str, Any]]:
    raw_sources = [
        result.get("attachments"),
        result.get("files"),
        result.get("attachmentsArray"),
        result.get("all_attachments"),
        result.get("allAttachments"),
    ]
    numbered_attachments = [
        value
        for key, value in result.items()
        if re.fullmatch(r"attachment_\d+", str(key))
    ]
    raw_sources.extend(numbered_attachments)
    collected: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for source in raw_sources:
        items: list[Any]
        if isinstance(source, list):
            items = source
        elif isinstance(source, dict):
            items = source.get("items") or source.get("attachments") or source.get("files") or []
            if not isinstance(items, list):
                items = [source]
        else:
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            filename = str(item.get("filename") or item.get("name") or item.get("truncatedFileName") or "")
            mime_type = str(item.get("mimeType") or item.get("mime_type") or item.get("contentType") or "")
            attachment_id = str(item.get("id") or item.get("attachmentId") or item.get("attachment_id") or item.get("fileId") or "")
            dedupe_key = (filename, mime_type, attachment_id)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            collected.append(item)
    return collected


def resolve_property(email_record: dict[str, Any], properties: list[dict[str, Any]]) -> dict[str, Any] | None:
    headers = normalize_address_list(get_nested(email_record, "to", "toEmails", "deliveredTo"))
    for prop in properties:
        property_inbox = str(prop.get("destination_inbox") or prop.get("email_id") or "").lower()
        if property_inbox and property_inbox in headers:
            return prop
    return None


def sender_allowed(sender: str, property_record: dict[str, Any], sender_domains: list[str]) -> bool:
    sender = sender.lower().strip()
    if "@" not in sender:
        return False
    domain = sender.split("@", 1)[1]
    allowed = {item.lower() for item in sender_domains}
    allowed.update(item.lower() for item in property_record.get("agency_domains", []))
    return not allowed or domain in allowed


def subject_allowed(subject: str, subject_filters: list[str]) -> bool:
    if not subject_filters:
        return True
    lowered = subject.lower()
    return any(item.lower() in lowered for item in subject_filters)


def extract_urls(text: str) -> list[str]:
    cleaned = (text or "").replace("\\_", "_")
    return [match.group(0).rstrip(").,>") for match in re.finditer(r"https?://[^\s<>\"]+", cleaned)]


def infer_filename_from_text(text: str) -> str | None:
    cleaned = (text or "").replace("\\_", "_")
    match = re.search(r"([A-Za-z0-9._-]+\.(?:mp4|mov|m4v|avi|mkv|webm))", cleaned, re.IGNORECASE)
    return match.group(1) if match else None


def google_drive_download_url(url: str) -> str | None:
    parsed = urlparse(url)
    if "drive.google.com" not in parsed.netloc and "drive.usercontent.google.com" not in parsed.netloc:
        return None
    query = parse_qs(parsed.query)
    file_id = query.get("id", [None])[0]
    if not file_id:
        match = re.search(r"/file/d/([^/]+)", parsed.path)
        if match:
            file_id = match.group(1)
    if not file_id:
        return None
    return f"https://drive.google.com/uc?export=download&id={file_id}"


def body_video_links(result: dict[str, Any], extensions: list[str]) -> list[dict[str, Any]]:
    body_parts = [
        str(get_nested(result, "body_plain", "bodyText", "text") or ""),
        str(get_nested(result, "body_html", "bodyHtml", "html") or ""),
    ]
    body_text = "\n".join(part for part in body_parts if part)
    urls = extract_urls(body_text)
    body_filename = infer_filename_from_text(body_text)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for url in urls:
        if url in seen:
            continue
        download_url = google_drive_download_url(url)
        if not download_url:
            continue
        seen.add(url)
        filename = body_filename or "drive-video.mp4"
        lower_name = filename.lower()
        if not any(lower_name.endswith(ext.lower()) for ext in extensions):
            continue
        mime_type = "video/quicktime" if lower_name.endswith(".mov") else "video/mp4"
        items.append({
            "filename": filename,
            "mime_type": mime_type,
            "size_bytes": 0,
            "attachment_id": None,
            "download_url": download_url,
            "source_url": url,
            "source_type": "google_drive_link",
        })
    return items


def extract_candidates(mcp_payload: dict[str, Any], workflow: dict[str, Any], properties: list[dict[str, Any]]) -> list[dict[str, Any]]:
    monitor = workflow["email_monitor"]
    candidates: list[dict[str, Any]] = []
    for result in mcp_payload.get("results", []):
        attachments = collect_attachment_items(result)
        video_attachments = [
            {
                "filename": item.get("filename") or item.get("name") or item.get("truncatedFileName") or "video.mp4",
                "mime_type": item.get("mimeType") or item.get("mime_type") or item.get("contentType") or "video/mp4",
                "size_bytes": int(item.get("sizeBytes") or item.get("size_bytes") or item.get("size") or 0),
                "attachment_id": item.get("id") or item.get("attachmentId") or item.get("attachment_id"),
                "download_url": item.get("downloadUrl") or item.get("url") or item.get("attachment"),
            }
            for item in attachments
            if attachment_is_video(item, monitor["attachment_extensions"], monitor["max_attachment_mb"])
        ]
        if not video_attachments:
            video_attachments = body_video_links(result, monitor["attachment_extensions"])
        if not video_attachments:
            continue
        subject = str(get_nested(result, "subject") or "")
        property_record = resolve_property(result, properties)
        if not property_record:
            continue
        sender = extract_sender_address(get_nested(result, "from", "fromEmail", "sender"))
        if not sender_allowed(sender, property_record, monitor["sender_domains"]):
            continue
        if not subject_allowed(subject, monitor["subject_filters"]):
            continue
        candidates.append(
            {
                "candidate_id": str(get_nested(result, "id", "messageId") or ""),
                "message_id": str(get_nested(result, "messageId", "id") or ""),
                "thread_id": str(get_nested(result, "threadId", "thread_id") or ""),
                "subject": subject,
                "from": sender,
                "to": normalize_address_list(get_nested(result, "to", "toEmails", "deliveredTo")),
                "received_at": str(get_nested(result, "receivedAt", "internalDate", "date") or utc_now()),
                "property": property_record,
                "video_attachments": video_attachments,
                "raw_email": result,
            }
        )
    return candidates


def load_mcp_payload(workflow: dict[str, Any], mcp_response: str | None) -> dict[str, Any]:
    if mcp_response:
        from common import load_json

        return load_json(mcp_response)
    instructions = (
        "Find unread property inspection emails that either include direct video attachments "
        "or contain cloud-storage links to property walkthrough videos, including Google Drive links. "
        "Return attachment metadata and message body text when available."
    )
    return run_mcporter_json(workflow, instructions)


def main() -> int:
    parser = argparse.ArgumentParser(description="Poll Gmail MCP for property video emails.")
    parser.add_argument("--workflow", default=None, help="Path to workflow.json")
    parser.add_argument("--mcp-response", default=None, help="Offline mcporter response JSON")
    parser.add_argument("--output", default=None, help="Optional path to write normalized candidates JSON")
    args = parser.parse_args()

    workflow = resolve_workflow(args.workflow)
    properties = load_properties(workflow["paths"]["properties_config"])
    payload = load_mcp_payload(workflow, args.mcp_response)
    candidates = extract_candidates(payload, workflow, properties)
    result = {
        "workflow_name": workflow["workflow_name"],
        "captured_at": utc_now(),
        "candidate_count": len(candidates),
        "candidates": candidates,
    }
    if args.output:
        write_json(args.output, result)
    else:
        import json

        print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
