#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from build_property_report import build_report_artifacts
from common import ensure_dir, load_json, resolve_workflow, write_json
from internal_agent_runtime import execute_internal_agent


def run_report_generator(
    workflow: dict,
    candidate: dict,
    analysis: dict,
    output_dir: str | Path,
    mode: str = "worker",
    fixture_dir: str | None = None,
) -> tuple[dict, dict]:
    output_dir = ensure_dir(output_dir)
    report_payload, execution = execute_internal_agent(
        workflow,
        "report_generator",
        {"candidate": candidate, "analysis": analysis},
        mode=mode,
        fixture_dir=fixture_dir,
    )
    manifest = build_report_artifacts(
        candidate,
        analysis,
        output_dir,
        published_reports_dir=workflow["paths"].get("reports_dir"),
        report_markdown=report_payload["markdown"],
        alert_records=report_payload.get("alerts"),
    )
    manifest["report_agent_execution_path"] = str(Path(output_dir) / "report_generator.execution.json")
    manifest_path = Path(output_dir) / "report_manifest.json"
    write_json(Path(output_dir) / "report_generator.execution.json", execution)
    write_json(manifest_path, manifest)
    return manifest, execution


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 3 report generator wrapper.")
    parser.add_argument("--workflow", default=None, help="Path to workflow.json")
    parser.add_argument("--candidate", required=True, help="Candidate JSON path")
    parser.add_argument("--analysis", required=True, help="Analysis JSON path")
    parser.add_argument("--output-dir", required=True, help="Directory for report artifacts")
    parser.add_argument("--mode", choices=["worker", "mock", "fixture"], default="mock")
    parser.add_argument("--fixture-dir", default=None, help="Fixture directory for report outputs")
    args = parser.parse_args()

    workflow = resolve_workflow(args.workflow)
    candidate = load_json(args.candidate)
    analysis = load_json(args.analysis)
    manifest, _ = run_report_generator(
        workflow,
        candidate,
        analysis,
        args.output_dir,
        mode=args.mode,
        fixture_dir=args.fixture_dir,
    )
    manifest_path = Path(args.output_dir) / "report_manifest.json"
    write_json(manifest_path, manifest)
    print(manifest_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
