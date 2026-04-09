#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from common import load_json, resolve_workflow, utc_now, write_json


PLACEHOLDER_EMAIL_DOMAINS = {"example.com", "example.org", "example.net"}


def is_valid_recipient(email: str | None) -> bool:
    if not email:
        return False
    candidate = email.strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", candidate):
        return False
    domain = candidate.rsplit("@", 1)[-1].lower()
    return domain not in PLACEHOLDER_EMAIL_DOMAINS


def normalize_email_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = [item.strip() for item in value.split(",")]
    elif isinstance(value, list):
        raw_items = [str(item).strip() for item in value if item is not None]
    else:
        raw_items = [str(value).strip()]
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not is_valid_recipient(item):
            continue
        lowered = item.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        cleaned.append(item)
    return cleaned


def refresh_candidate_property(candidate: dict[str, Any], workflow: dict[str, Any]) -> dict[str, Any]:
    property_id = candidate.get("property", {}).get("id")
    if not property_id:
        return candidate
    properties_path = workflow.get("paths", {}).get("properties_config")
    if not properties_path:
        return candidate
    payload = load_json(properties_path)
    for item in payload.get("properties", []):
        if item.get("id") == property_id:
            refreshed = dict(candidate)
            refreshed["property"] = item
            return refreshed
    return candidate


def property_delivery_recipients(candidate: dict[str, Any], workflow: dict[str, Any]) -> dict[str, list[str]]:
    property_record = candidate.get("property", {})
    delivery = workflow.get("report_delivery", {})

    direct_recipients = normalize_email_list(property_record.get("report_recipients"))
    if not direct_recipients:
        direct_recipients = normalize_email_list(property_record.get("owner_email"))

    cc = normalize_email_list(property_record.get("report_cc"))
    bcc = normalize_email_list(property_record.get("report_bcc"))

    direct_lower = {item.lower() for item in direct_recipients}
    cc_lower = {item.lower() for item in cc}

    for global_cc in normalize_email_list(delivery.get("cc")):
        lowered = global_cc.lower()
        if lowered not in cc_lower and lowered not in direct_lower:
            cc.append(global_cc)
            cc_lower.add(lowered)

    bcc_lower = {item.lower() for item in bcc}
    for global_bcc in normalize_email_list(delivery.get("bcc")):
        lowered = global_bcc.lower()
        if lowered not in bcc_lower and lowered not in direct_lower and lowered not in cc_lower:
            bcc.append(global_bcc)
            bcc_lower.add(lowered)

    cc = [item for item in cc if item.lower() not in direct_lower]
    cc_lower = {item.lower() for item in cc}
    bcc = [item for item in bcc if item.lower() not in direct_lower and item.lower() not in cc_lower]

    return {"to": direct_recipients, "cc": cc, "bcc": bcc}


def local_pdf_path(report_manifest: dict[str, Any]) -> Path | None:
    for raw_path in [report_manifest.get("published_pdf_path"), report_manifest.get("pdf_path")]:
        if not raw_path or not isinstance(raw_path, str) or re.match(r"^https?://", raw_path):
            continue
        path = Path(raw_path)
        if path.exists():
            return path
    return None


def render_delivery_context(
    candidate: dict[str, Any],
    report_manifest: dict[str, Any],
    alerts_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    property_record = candidate.get("property", {})
    alerts = alerts_payload.get("alerts", []) if alerts_payload else []
    analysis_issue_count = len(report_manifest.get("issue_evidence", {}))
    return {
        "property_name": property_record.get("name", "Property"),
        "property_address": property_record.get("address", "Unknown address"),
        "visit_id": report_manifest.get("visit_id") or candidate.get("visit_id", ""),
        "overall_score": report_manifest.get("overall_score", "n/a"),
        "issue_count": analysis_issue_count,
        "alert_count": len(alerts),
        "generated_at": report_manifest.get("created_at", utc_now()),
        "published_pdf_path": report_manifest.get("published_pdf_path") or report_manifest.get("pdf_path") or "",
    }


def build_email_body(delivery: dict[str, Any], context: dict[str, Any]) -> str:
    return str(
        delivery.get(
            "body_template",
            (
                "Hello,\n\n"
                "Attached is the latest property inspection report for {property_name}.\n\n"
                "Property: {property_name}\n"
                "Address: {property_address}\n"
                "Visit ID: {visit_id}\n"
                "Overall condition score: {overall_score}/10\n"
                "Issues flagged: {issue_count}\n"
                "Alerts created: {alert_count}\n"
                "Generated at: {generated_at}\n\n"
                "Regards,\n"
                "Property Video Agent"
            ),
        ).format(**context)
    )


def env_value(env_name: str | None) -> str | None:
    if not env_name:
        return None
    value = os.environ.get(env_name)
    return value.strip() if value and value.strip() else None


def env_bool(env_name: str | None, default: bool) -> bool:
    value = env_value(env_name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def env_int(env_name: str | None, default: int) -> int:
    value = env_value(env_name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def smtp_settings(workflow: dict[str, Any]) -> dict[str, Any]:
    delivery = workflow.get("report_delivery", {})
    smtp_config = delivery.get("smtp", {})
    port = env_int(smtp_config.get("port_env"), int(smtp_config.get("port", 587)))
    use_ssl = env_bool(smtp_config.get("use_ssl_env"), bool(smtp_config.get("use_ssl", False)))
    use_starttls = env_bool(smtp_config.get("use_starttls_env"), bool(smtp_config.get("use_starttls", not use_ssl)))
    host = env_value(smtp_config.get("host_env", "PROPERTY_VIDEO_SMTP_HOST"))
    username = env_value(smtp_config.get("username_env", "PROPERTY_VIDEO_SMTP_USERNAME"))
    password = env_value(smtp_config.get("password_env", "PROPERTY_VIDEO_SMTP_PASSWORD"))
    if password:
        password = password.replace(" ", "")
    from_email = env_value(smtp_config.get("from_email_env", "PROPERTY_VIDEO_SMTP_FROM_EMAIL"))
    reply_to = env_value(smtp_config.get("reply_to_env", "PROPERTY_VIDEO_SMTP_REPLY_TO"))
    return {
        "host": host,
        "port": port,
        "username": username,
        "password": password,
        "from_email": from_email,
        "reply_to": reply_to,
        "use_ssl": use_ssl,
        "use_starttls": use_starttls,
        "from_name": env_value(smtp_config.get("from_name_env")) or delivery.get("from_name", "Property Video Agent"),
    }


def smtp_ready(settings: dict[str, Any]) -> tuple[bool, str | None]:
    for required_key in ("host", "port", "from_email"):
        if not settings.get(required_key):
            return False, f"missing_{required_key}"
    if settings.get("username") and not settings.get("password"):
        return False, "missing_password"
    if settings.get("password") and not settings.get("username"):
        return False, "missing_username"
    return True, None


def build_email_payload(
    workflow: dict[str, Any],
    candidate: dict[str, Any],
    report_manifest: dict[str, Any],
    alerts_payload: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    delivery = workflow.get("report_delivery", {})
    context = render_delivery_context(candidate, report_manifest, alerts_payload)
    recipients = property_delivery_recipients(candidate, workflow)
    payload = {
        "to": recipients["to"],
        "cc": recipients["cc"],
        "bcc": recipients["bcc"],
        "subject": str(delivery.get("subject_template", "Property inspection report: {property_name}").format(**context)),
        "body": build_email_body(delivery, context),
        "from_name": delivery.get("from_name", "Property Video Agent"),
    }
    return payload, context


def build_message(
    smtp_cfg: dict[str, Any],
    payload: dict[str, Any],
    pdf_path: Path,
) -> EmailMessage:
    message = EmailMessage()
    from_name = smtp_cfg.get("from_name") or payload.get("from_name") or ""
    from_email = smtp_cfg["from_email"]
    message["Subject"] = payload["subject"]
    message["From"] = f"{from_name} <{from_email}>" if from_name else from_email
    message["To"] = ", ".join(payload.get("to", []))
    if payload.get("cc"):
        message["Cc"] = ", ".join(payload["cc"])
    if smtp_cfg.get("reply_to"):
        message["Reply-To"] = smtp_cfg["reply_to"]
    message.set_content(payload["body"])

    pdf_bytes = pdf_path.read_bytes()
    message.add_attachment(
        pdf_bytes,
        maintype="application",
        subtype="pdf",
        filename=pdf_path.name,
    )
    return message


def smtp_send_message(
    smtp_cfg: dict[str, Any],
    message: EmailMessage,
    recipients: list[str],
) -> dict[str, Any]:
    context = ssl.create_default_context()
    if smtp_cfg["use_ssl"]:
        with smtplib.SMTP_SSL(smtp_cfg["host"], smtp_cfg["port"], context=context, timeout=60) as server:
            if smtp_cfg.get("username"):
                server.login(smtp_cfg["username"], smtp_cfg["password"])
            send_result = server.send_message(message, to_addrs=recipients)
    else:
        with smtplib.SMTP(smtp_cfg["host"], smtp_cfg["port"], timeout=60) as server:
            server.ehlo()
            if smtp_cfg["use_starttls"]:
                server.starttls(context=context)
                server.ehlo()
            if smtp_cfg.get("username"):
                server.login(smtp_cfg["username"], smtp_cfg["password"])
            send_result = server.send_message(message, to_addrs=recipients)
    return {"smtp_refused_recipients": send_result}


def deliver_report_email(
    workflow: dict[str, Any],
    candidate: dict[str, Any],
    report_manifest: dict[str, Any],
    alerts_payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    candidate = refresh_candidate_property(candidate, workflow)
    delivery = workflow.get("report_delivery", {})
    payload, context = build_email_payload(workflow, candidate, report_manifest, alerts_payload)
    smtp_cfg = smtp_settings(workflow)
    ready, reason = smtp_ready(smtp_cfg)
    pdf_path = local_pdf_path(report_manifest)

    if not delivery.get("enabled", True):
        return {
            "status": "skipped",
            "reason": "report_delivery_disabled",
            "recipient": candidate.get("property", {}).get("owner_email"),
            "recipients": payload.get("to", []),
            "cc": payload.get("cc", []),
            "bcc": payload.get("bcc", []),
            "attachment_paths": [str(pdf_path)] if pdf_path else [],
            "transport": "smtp",
            "context": context,
        }
    if not payload["to"]:
        return {
            "status": "skipped",
            "reason": "invalid_or_missing_report_recipients",
            "recipient": candidate.get("property", {}).get("owner_email"),
            "recipients": payload.get("to", []),
            "cc": payload.get("cc", []),
            "bcc": payload.get("bcc", []),
            "attachment_paths": [str(pdf_path)] if pdf_path else [],
            "transport": "smtp",
            "context": context,
        }
    if not pdf_path:
        return {
            "status": "skipped",
            "reason": "missing_local_pdf",
            "recipient": payload["to"][0],
            "recipients": payload.get("to", []),
            "cc": payload.get("cc", []),
            "bcc": payload.get("bcc", []),
            "attachment_paths": [],
            "transport": "smtp",
            "context": context,
        }
    if not ready:
        return {
            "status": "skipped",
            "reason": reason,
            "recipient": payload["to"][0],
            "recipients": payload.get("to", []),
            "cc": payload.get("cc", []),
            "bcc": payload.get("bcc", []),
            "attachment_paths": [str(pdf_path)],
            "transport": "smtp",
            "context": context,
            "smtp": {
                "host_configured": bool(smtp_cfg.get("host")),
                "from_email_configured": bool(smtp_cfg.get("from_email")),
                "username_configured": bool(smtp_cfg.get("username")),
                "password_configured": bool(smtp_cfg.get("password")),
                "port": smtp_cfg.get("port"),
                "use_ssl": smtp_cfg.get("use_ssl"),
                "use_starttls": smtp_cfg.get("use_starttls"),
            },
        }

    message = build_message(smtp_cfg, payload, pdf_path)
    all_recipients = payload.get("to", []) + payload.get("cc", []) + payload.get("bcc", [])
    send_result = smtp_send_message(smtp_cfg, message, all_recipients)
    return {
        "status": "sent",
        "recipient": payload["to"][0],
        "recipients": payload.get("to", []),
        "cc": payload.get("cc", []),
        "bcc": payload.get("bcc", []),
        "attachment_paths": [str(pdf_path)],
        "transport": "smtp",
        "payload": {
            "to": payload.get("to", []),
            "cc": payload.get("cc", []),
            "bcc": payload.get("bcc", []),
            "subject": payload["subject"],
            "body": payload["body"],
            "from_name": payload.get("from_name"),
            "from_email": smtp_cfg["from_email"],
            "reply_to": smtp_cfg.get("reply_to"),
        },
        "context": context,
        "smtp_result": send_result,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Send the generated property report via SMTP.")
    parser.add_argument("--workflow", default=None, help="Path to workflow.json")
    parser.add_argument("--candidate", required=True, help="Candidate JSON path")
    parser.add_argument("--report-manifest", required=True, help="Report manifest JSON path")
    parser.add_argument("--alerts", default=None, help="Optional alerts JSON path")
    parser.add_argument("--output", default=None, help="Optional output path for the send result JSON")
    args = parser.parse_args()

    workflow = resolve_workflow(args.workflow)
    candidate = load_json(args.candidate)
    report_manifest = load_json(args.report_manifest)
    alerts_payload = load_json(args.alerts) if args.alerts else None
    result = deliver_report_email(workflow, candidate, report_manifest, alerts_payload)
    output_path = Path(args.output) if args.output else Path(args.report_manifest).with_name("report_email.json")
    write_json(output_path, result)
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
