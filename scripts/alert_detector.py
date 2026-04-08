#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from common import load_json, resolve_workflow, utc_now, write_json
from internal_agent_runtime import execute_internal_agent, validate_alert_list


def normalize_alerts(candidate: dict, analysis: dict, report_manifest: dict | None, workflow: dict, mode: str = "worker", fixture_dir: str | None = None) -> tuple[list[dict], dict]:
    context = {
        "candidate": candidate,
        "analysis": analysis,
        "report_manifest": report_manifest,
    }
    if report_manifest and report_manifest.get("markdown_path"):
        path = Path(report_manifest["markdown_path"])
        if path.exists():
            context["report_markdown"] = path.read_text(encoding="utf-8")
    alerts, execution = execute_internal_agent(
        workflow,
        "alert_detector",
        context,
        mode=mode,
        fixture_dir=fixture_dir,
    )
    for alert in alerts:
        alert.setdefault("visit_id", analysis["visit_id"])
        alert.setdefault("property_id", candidate["property"]["id"])
        alert.setdefault("resolved", False)
    validate_alert_list(alerts)
    return alerts, execution


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 4 alert normalization.")
    parser.add_argument("--workflow", default=None, help="Path to workflow.json")
    parser.add_argument("--candidate", required=True, help="Candidate JSON path")
    parser.add_argument("--analysis", required=True, help="Analysis JSON path")
    parser.add_argument("--report-manifest", default=None, help="Optional report manifest path")
    parser.add_argument("--output", required=True, help="Output alerts JSON path")
    parser.add_argument("--mode", choices=["worker", "mock", "fixture"], default="mock")
    parser.add_argument("--fixture-dir", default=None, help="Fixture directory for alert outputs")
    args = parser.parse_args()

    workflow = resolve_workflow(args.workflow)
    candidate = load_json(args.candidate)
    analysis = load_json(args.analysis)
    report_manifest = load_json(args.report_manifest) if args.report_manifest else None
    alerts, execution = normalize_alerts(
        candidate,
        analysis,
        report_manifest,
        workflow,
        mode=args.mode,
        fixture_dir=args.fixture_dir,
    )
    payload = {
      "created_at": utc_now(),
      "visit_id": analysis["visit_id"],
      "property_id": candidate["property"]["id"],
      "alerts": alerts,
    }
    write_json(args.output, payload)
    write_json(Path(args.output).with_suffix(".execution.json"), execution)
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
