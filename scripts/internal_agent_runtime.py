#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

from common import issue_to_alert, load_json, read_text, utc_now


def load_internal_agent_specs(workflow: dict[str, Any]) -> dict[str, dict[str, Any]]:
    config_path = workflow["paths"]["internal_agents_config"]
    payload = load_json(config_path)
    return {item["id"]: item for item in payload.get("agents", [])}


def get_internal_agent_spec(workflow: dict[str, Any], agent_id: str) -> dict[str, Any]:
    specs = load_internal_agent_specs(workflow)
    if agent_id not in specs:
        raise KeyError(f"Unknown internal agent: {agent_id}")
    spec = dict(specs[agent_id])
    provider_stage = spec.get("provider_stage")
    if provider_stage:
        provider_config = workflow["providers"][provider_stage]
        spec["provider"] = provider_config["provider"]
        spec["model"] = provider_config["model"]
        spec["worker_agent_id"] = provider_config.get("worker_agent_id")
        spec["prompt_file"] = provider_config["prompt_file"]
        spec["schema_file"] = provider_config.get("schema_file")
        spec["estimated_cost_usd"] = provider_config["estimated_cost_usd"]
    return spec


def render_prompt(spec: dict[str, Any], context: dict[str, Any]) -> str:
    prompt_file = spec.get("prompt_file")
    base_prompt = read_text(prompt_file) if prompt_file else ""
    context_json = json.dumps(context, indent=2, sort_keys=True)
    return f"{base_prompt}\n\nContext:\n{context_json}\n"


def normalize_model_provider_name(provider_name: str | None) -> str:
    mapping = {
        "google": "gemini",
        "gemini": "gemini",
        "anthropic": "claude",
        "claude": "claude",
        "openai": "openai",
        "mock": "mock",
        "fixture": "fixture",
    }
    return mapping.get(str(provider_name or "").lower(), str(provider_name or "mock"))


def parse_json_text(raw_text: str) -> Any:
    raw_text = raw_text.strip()
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        lines = [line for line in raw_text.splitlines() if line.strip()]
        for start in range(len(lines)):
            candidate = "\n".join(lines[start:]).strip()
            if not candidate or candidate[0] not in "[{":
                continue
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
        start_array = raw_text.find("[")
        end_array = raw_text.rfind("]")
        start = raw_text.find("{")
        end = raw_text.rfind("}")
        if start != -1 and end != -1 and end > start and (start_array == -1 or start < start_array):
            return json.loads(raw_text[start:end + 1])
        if start_array != -1 and end_array != -1 and end_array > start_array:
            return json.loads(raw_text[start_array:end_array + 1])
        raise


def extract_usage_from_raw_meta(raw_meta: dict[str, Any]) -> dict[str, int]:
    agent_meta = raw_meta.get("agentMeta", {}) if isinstance(raw_meta, dict) else {}
    usage = agent_meta.get("lastCallUsage") or agent_meta.get("usage") or {}
    return {
        "input": int(usage.get("input", 0) or 0),
        "output": int(usage.get("output", 0) or 0),
        "cacheRead": int(usage.get("cacheRead", 0) or 0),
        "cacheWrite": int(usage.get("cacheWrite", 0) or 0),
        "total": int(usage.get("total", 0) or 0),
    }


def build_worker_contract(workflow: dict[str, Any], spec: dict[str, Any]) -> str:
    if spec["id"] == "video_analyzer":
        schema_text = read_text(spec["schema_file"]) if spec.get("schema_file") else ""
        return f"Return exactly one JSON object matching this schema:\n{schema_text}\n"
    if spec["id"] == "report_generator":
        alerts_schema = read_text(workflow["providers"]["alert_detection"]["schema_file"])
        return (
            "Return exactly one JSON object with this shape:\n"
            "{\n"
            '  "markdown": "<owner-facing markdown report>",\n'
            '  "alerts": <JSON array matching the alerts schema>\n'
            "}\n\n"
            f"Alerts schema:\n{alerts_schema}\n"
        )
    if spec["id"] == "alert_detector":
        schema_text = read_text(spec["schema_file"]) if spec.get("schema_file") else ""
        return f"Return exactly one JSON array matching this schema:\n{schema_text}\n"
    return "Return exactly one valid JSON payload.\n"


def invoke_openclaw_worker(workflow: dict[str, Any], spec: dict[str, Any], context: dict[str, Any], prompt_text: str) -> tuple[Any, dict[str, Any]]:
    raise RuntimeError(
        "This standalone repository does not bundle live OpenClaw workers. "
        "Run with --analysis-mode mock or --analysis-mode fixture, or add direct provider SDK adapters "
        "for Gemini/OpenAI/Claude and replace invoke_openclaw_worker()."
    )


def validate_analysis(payload: dict[str, Any]) -> None:
    required = [
        "analysis_id",
        "property_id",
        "visit_id",
        "model_provider",
        "rooms",
        "issues",
        "overall_condition_score",
        "summary",
    ]
    missing = [key for key in required if key not in payload]
    if missing:
        raise ValueError(f"Analysis payload missing keys: {missing}")


def validate_alert_list(alerts: list[dict[str, Any]]) -> None:
    required = [
        "alert_id",
        "visit_id",
        "property_id",
        "severity",
        "location",
        "description",
        "recommended_action",
        "timeframe",
    ]
    for index, alert in enumerate(alerts):
        missing = [key for key in required if key not in alert]
        if missing:
            raise ValueError(f"Alert at index {index} missing keys: {missing}")


def validate_report_payload(payload: dict[str, Any]) -> None:
    if "markdown" not in payload or not isinstance(payload["markdown"], str):
        raise ValueError("Report payload must contain a markdown string")
    alerts = payload.get("alerts", [])
    if not isinstance(alerts, list):
        raise ValueError("Report payload alerts must be a list")
    validate_alert_list(alerts)


def mock_video_analysis(context: dict[str, Any], provider_name: str) -> dict[str, Any]:
    candidate = context["candidate"]
    property_record = candidate["property"]
    visit_id = candidate.get("visit_id") or str(uuid4())
    first_attachment = candidate["video_attachments"][0]
    evidence = context.get("video_evidence") or {}
    frame_paths = (
        evidence.get("worker_frame_paths")
        or evidence.get("analysis_frame_paths")
        or evidence.get("frame_paths")
        or []
    )
    frame_names = [Path(path).name for path in frame_paths]
    bathroom_evidence_frames = []
    exterior_evidence_frames = []
    if frame_names:
        bathroom_evidence_frames.append({
            "frame": frame_names[0],
            "caption": "Visible bathroom wet-area surfaces with staining or discoloration near the tub area.",
            "confidence": 0.72,
        })
    if len(frame_names) > 1:
        exterior_evidence_frames.append({
            "frame": frame_names[-1],
            "caption": "Exterior entry threshold area showing trim wear near the doorway.",
            "confidence": 0.58,
        })
    payload = {
        "analysis_id": str(uuid4()),
        "property_id": property_record["id"],
        "visit_id": visit_id,
        "model_provider": provider_name,
        "video_source": {
            "message_id": candidate["message_id"],
            "attachment_name": first_attachment["filename"],
            "attachment_mime_type": first_attachment["mime_type"],
        },
        "overall_condition_score": 7,
        "summary": "The walkthrough shows generally serviceable interiors with a bathroom moisture issue and minor exterior wear.",
        "rooms": [
            {
                "name": "living_room",
                "condition_score": 8,
                "observations": [
                    "Flooring appears intact.",
                    "Walls show light cosmetic scuffing."
                ]
            },
            {
                "name": "kitchen",
                "condition_score": 7,
                "observations": [
                    "Cabinet faces appear aligned.",
                    "Countertop surfaces show ordinary use."
                ]
            },
            {
                "name": "bathroom",
                "condition_score": 5,
                "observations": [
                    "Caulk and grout around the tub show discoloration.",
                    "Ceiling area suggests possible moisture staining."
                ]
            }
        ],
        "issues": [
            {
                "issue_id": str(uuid4()),
                "severity": "high",
                "location": "bathroom",
                "description": "Possible moisture intrusion near the tub and bathroom ceiling.",
                "recommended_action": "Inspect for active leak sources and remediate any water damage.",
                "timeframe": "within_7_days",
                "evidence": "Visible staining and discoloration around wet-area surfaces.",
                "evidence_frames": bathroom_evidence_frames,
            },
            {
                "issue_id": str(uuid4()),
                "severity": "low",
                "location": "exterior entry",
                "description": "Minor trim wear is visible near the front entry threshold.",
                "recommended_action": "Include in routine maintenance touch-up work.",
                "timeframe": "within_30_days",
                "evidence": "Paint wear and finish breakdown at the threshold edge.",
                "evidence_frames": exterior_evidence_frames,
            }
        ],
        "missing_coverage": [
            "attic",
            "mechanical closet"
        ],
        "created_at": utc_now()
    }
    validate_analysis(payload)
    return payload


def mock_report_markdown(context: dict[str, Any]) -> dict[str, Any]:
    candidate = context["candidate"]
    analysis = context["analysis"]
    property_record = candidate["property"]
    property_name = str(property_record.get("name") or property_record.get("id") or "Unknown property")
    property_address = str(property_record.get("address") or "Not provided")
    property_inbox = str(property_record.get("email_id") or "Not provided")
    room_lines = "\n".join(
        f"- {room['name']}: score {room['condition_score']}/10; {'; '.join(room['observations'])}"
        for room in analysis["rooms"]
    )
    issue_lines = "\n".join(
        f"- [{issue['severity']}] {issue['location']}: {issue['description']} Action: {issue['recommended_action']} ({issue['timeframe']})"
        for issue in analysis["issues"]
    ) or "- No actionable issues detected."
    alerts = [issue_to_alert(issue, property_record["id"], analysis["visit_id"]) for issue in analysis["issues"]]
    markdown = f"""# Property Inspection Report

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

## Recommendations
- Review all high-severity items first.
- Use the attached alert list for follow-up scheduling.
- Store this run with the visit record for trend tracking.
"""
    return {
        "markdown": markdown,
        "alerts": alerts
    }


def mock_alerts(context: dict[str, Any]) -> list[dict[str, Any]]:
    candidate = context["candidate"]
    analysis = context["analysis"]
    alerts = [issue_to_alert(issue, candidate["property"]["id"], analysis["visit_id"]) for issue in analysis["issues"]]
    validate_alert_list(alerts)
    return alerts


def load_fixture_payload(agent_id: str, context: dict[str, Any], fixture_dir: str | None) -> Any:
    if not fixture_dir:
        raise ValueError(f"{agent_id} fixture mode requires --fixture-dir")
    root = Path(fixture_dir)
    property_id = context["candidate"]["property"]["id"]
    candidate_names = [
        f"{property_id}.{agent_id}.json",
        f"default.{agent_id}.json",
    ]
    for name in candidate_names:
        path = root / name
        if path.exists():
            return load_json(path)
    raise FileNotFoundError(f"No fixture payload found for {agent_id} in {root}")


def build_execution_record(spec: dict[str, Any], prompt_text: str, context: dict[str, Any], mode: str) -> dict[str, Any]:
    return {
        "agent_id": spec["id"],
        "kind": spec["kind"],
        "role": spec["role"],
        "description": spec.get("description"),
        "provider": spec.get("provider"),
        "model": spec.get("model"),
        "worker_agent_id": spec.get("worker_agent_id"),
        "mode": mode,
        "prompt_file": spec.get("prompt_file"),
        "schema_file": spec.get("schema_file"),
        "estimated_cost_usd": spec.get("estimated_cost_usd"),
        "executed_at": utc_now(),
        "input_keys": sorted(context.keys()),
        "prompt_preview": prompt_text[:4000],
    }


def execute_internal_agent(
    workflow: dict[str, Any],
    agent_id: str,
    context: dict[str, Any],
    mode: str = "mock",
    fixture_dir: str | None = None,
) -> tuple[Any, dict[str, Any]]:
    spec = get_internal_agent_spec(workflow, agent_id)
    prompt_text = render_prompt(spec, context)
    worker_meta: dict[str, Any] = {}
    if mode == "fixture":
        output = load_fixture_payload(agent_id, context, fixture_dir)
    elif mode == "worker":
        if not spec.get("worker_agent_id"):
            raise ValueError(f"{agent_id} has no worker_agent_id configured")
        output, worker_meta = invoke_openclaw_worker(workflow, spec, context, prompt_text)
    elif agent_id == "video_analyzer":
        output = mock_video_analysis(context, spec.get("provider", "mock"))
    elif agent_id == "report_generator":
        output = mock_report_markdown(context)
    elif agent_id == "alert_detector":
        output = mock_alerts(context)
    else:
        raise ValueError(f"Unsupported internal AI agent: {agent_id}")

    if agent_id == "video_analyzer":
        output["model_provider"] = normalize_model_provider_name(spec.get("provider", output.get("model_provider")))
        validate_analysis(output)
    elif agent_id == "alert_detector":
        validate_alert_list(output)
    elif agent_id == "report_generator":
        validate_report_payload(output)

    execution = build_execution_record(spec, prompt_text, context, mode)
    execution.update(worker_meta)
    return output, execution
