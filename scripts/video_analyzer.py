#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path

from common import load_json, resolve_workflow, write_json
from internal_agent_runtime import execute_internal_agent, validate_analysis


def run_video_analyzer(
    workflow: dict,
    candidate: dict,
    output_path: str | Path,
    video_evidence: dict | None = None,
    mode: str = "worker",
    fixture_dir: str | None = None,
) -> tuple[dict, dict]:
    analysis, execution = execute_internal_agent(
        workflow,
        "video_analyzer",
        {"candidate": candidate, "video_evidence": video_evidence or {}},
        mode=mode,
        fixture_dir=fixture_dir,
    )
    validate_analysis(analysis)
    analysis["prompt_file"] = execution.get("prompt_file")
    analysis["schema_file"] = execution.get("schema_file")
    output_path = Path(output_path)
    write_json(output_path, analysis)
    write_json(output_path.with_suffix(".execution.json"), execution)
    return analysis, execution


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 2 video analyzer")
    parser.add_argument("--workflow", default=None, help="Path to workflow.json")
    parser.add_argument("--candidate", required=True, help="Candidate JSON path")
    parser.add_argument("--output", required=True, help="Output analysis JSON path")
    parser.add_argument("--evidence", default=None, help="Optional video evidence JSON path")
    parser.add_argument("--mode", choices=["worker", "mock", "fixture"], default="mock")
    parser.add_argument("--fixture-dir", default=None, help="Fixture directory for analysis JSON")
    args = parser.parse_args()

    workflow = resolve_workflow(args.workflow)
    candidate = load_json(args.candidate)
    video_evidence = load_json(args.evidence) if args.evidence else {}
    analysis, _ = run_video_analyzer(
        workflow,
        candidate,
        args.output,
        video_evidence=video_evidence,
        mode=args.mode,
        fixture_dir=args.fixture_dir,
    )
    print(args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
