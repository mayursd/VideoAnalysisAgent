#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
from uuid import uuid4

from alert_detector import normalize_alerts
from budget_gate import calculate_actual_cost, check_budget, record_cost
from common import chicago_timestamp_slug, ensure_dir, load_json, resolve_workflow, safe_report_name, utc_now, write_json
from report_generator import run_report_generator
from send_report_email import deliver_report_email
from video_analyzer import run_video_analyzer
from video_evidence import build_video_evidence


def next_run_dir(root: Path, candidate: dict[str, Any]) -> Path:
    base_name = f"{safe_report_name(candidate['property']['name'])}_{chicago_timestamp_slug()}"
    path = root / base_name
    counter = 2
    while path.exists():
        path = root / f"{base_name}_{counter:02d}"
        counter += 1
    path.mkdir(parents=True, exist_ok=False)
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="Coordinate the property-video internal workflow.")
    parser.add_argument("--workflow", default=None, help="Path to workflow.json")
    parser.add_argument("--candidate-batch", required=True, help="Candidate batch JSON path")
    parser.add_argument("--analysis-mode", choices=["worker", "mock", "fixture"], default="mock")
    parser.add_argument("--fixture-dir", default=None, help="Optional fixture directory for analysis mode")
    parser.set_defaults(record_estimated_cost=True)
    parser.set_defaults(send_report_email=True)
    parser.add_argument(
        "--record-estimated-cost",
        dest="record_estimated_cost",
        action="store_true",
        help="Record estimated provider spend in SQLite token_log (default: on).",
    )
    parser.add_argument(
        "--no-record-estimated-cost",
        dest="record_estimated_cost",
        action="store_false",
        help="Disable estimated cost recording for this run.",
    )
    parser.add_argument(
        "--send-report-email",
        dest="send_report_email",
        action="store_true",
        help="Send the generated report to the property's owner_email (default: on).",
    )
    parser.add_argument(
        "--no-send-report-email",
        dest="send_report_email",
        action="store_false",
        help="Disable report email delivery for this run.",
    )
    args = parser.parse_args()

    workflow = resolve_workflow(args.workflow)
    batch = load_json(args.candidate_batch)
    runs_root = ensure_dir(workflow["paths"]["runs_dir"])
    summary_runs: list[dict[str, Any]] = []

    providers = workflow["providers"]
    budget_db = workflow["paths"]["budget_db"]
    budget_config = workflow["paths"]["budget_config"]

    for raw_candidate in batch.get("candidates", []):
        candidate = dict(raw_candidate)
        candidate["visit_id"] = candidate.get("visit_id") or str(uuid4())
        run_dir = next_run_dir(runs_root, candidate)
        candidate_path = write_json(run_dir / "candidate.json", candidate)

        run_summary: dict[str, Any] = {
            "run_dir": str(run_dir),
            "visit_id": candidate["visit_id"],
            "property_id": candidate["property"]["id"],
            "message_id": candidate["message_id"],
            "steps": [],
            "status": "processing",
            "started_at": utc_now(),
        }

        video_evidence = build_video_evidence(candidate, run_dir, workflow)
        candidate["local_video_path"] = video_evidence.get("local_video_path")
        candidate["video_evidence_manifest"] = video_evidence.get("manifest_path")
        candidate_path = write_json(run_dir / "candidate.json", candidate)
        run_summary["steps"].append({
            "stage": "video_evidence",
            "output": str(run_dir / "video_evidence.json"),
            "status": video_evidence.get("status"),
            "frame_count": video_evidence.get("frame_count", 0),
        })
        if args.analysis_mode == "worker" and video_evidence.get("status") != "ready":
            run_summary["status"] = "blocked_video_evidence"
            run_summary["finished_at"] = utc_now()
            write_json(run_dir / "run_summary.json", run_summary)
            summary_runs.append(run_summary)
            continue

        analysis_check = check_budget(
            budget_db,
            budget_config,
            providers["video_analysis"]["provider"],
            float(providers["video_analysis"]["estimated_cost_usd"]),
        )
        run_summary["steps"].append({"stage": "budget_check_video_analysis", **analysis_check})
        if not analysis_check["allowed"]:
            run_summary["status"] = "blocked_budget_video_analysis"
            write_json(run_dir / "run_summary.json", run_summary)
            summary_runs.append(run_summary)
            continue

        analysis_path = run_dir / "analysis.json"
        analysis, analysis_execution = run_video_analyzer(
            workflow,
            candidate,
            analysis_path,
            video_evidence=video_evidence,
            mode=args.analysis_mode,
            fixture_dir=args.fixture_dir,
        )
        run_summary["steps"].append({
            "stage": "video_analyzer",
            "output": str(analysis_path),
            "execution": str(analysis_path.with_suffix(".execution.json")),
            "status": "completed",
            "role": analysis_execution["role"],
            "provider": analysis_execution.get("provider"),
        })
        if args.record_estimated_cost:
            analysis_cost = calculate_actual_cost(workflow, "video_analysis", analysis_execution)
            record_cost(
                budget_db,
                providers["video_analysis"]["provider"],
                float(analysis_cost["cost_usd"]),
                "video_analysis",
                candidate["visit_id"],
                int(analysis_cost["tokens_in"]),
                int(analysis_cost["tokens_out"]),
                model=analysis_cost.get("model"),
                cache_read_tokens=int(analysis_cost["cache_read_tokens"]),
                cache_write_tokens=int(analysis_cost["cache_write_tokens"]),
                cost_source=str(analysis_cost["cost_source"]),
            )
            run_summary["steps"][-1]["cost"] = analysis_cost

        report_check = check_budget(
            budget_db,
            budget_config,
            providers["report_generation"]["provider"],
            float(providers["report_generation"]["estimated_cost_usd"]),
        )
        run_summary["steps"].append({"stage": "budget_check_report_generation", **report_check})
        if not report_check["allowed"]:
            run_summary["status"] = "blocked_budget_report_generation"
            write_json(run_dir / "run_summary.json", run_summary)
            summary_runs.append(run_summary)
            continue

        report_manifest, report_execution = run_report_generator(
            workflow,
            candidate,
            analysis,
            run_dir / "report",
            mode=args.analysis_mode,
            fixture_dir=args.fixture_dir,
        )
        report_manifest_path = run_dir / "report" / "report_manifest.json"
        run_summary["steps"].append({
            "stage": "report_generator",
            "output": str(report_manifest_path),
            "execution": str(run_dir / "report" / "report_generator.execution.json"),
            "status": "completed",
            "role": report_execution["role"],
            "provider": report_execution.get("provider"),
        })
        if args.record_estimated_cost:
            report_cost = calculate_actual_cost(workflow, "report_generation", report_execution)
            record_cost(
                budget_db,
                providers["report_generation"]["provider"],
                float(report_cost["cost_usd"]),
                "report_gen",
                candidate["visit_id"],
                int(report_cost["tokens_in"]),
                int(report_cost["tokens_out"]),
                model=report_cost.get("model"),
                cache_read_tokens=int(report_cost["cache_read_tokens"]),
                cache_write_tokens=int(report_cost["cache_write_tokens"]),
                cost_source=str(report_cost["cost_source"]),
            )
            run_summary["steps"][-1]["cost"] = report_cost

        alert_check = check_budget(
            budget_db,
            budget_config,
            providers["alert_detection"]["provider"],
            float(providers["alert_detection"]["estimated_cost_usd"]),
        )
        run_summary["steps"].append({"stage": "budget_check_alert_detection", **alert_check})
        if not alert_check["allowed"]:
            run_summary["status"] = "blocked_budget_alert_detection"
            write_json(run_dir / "run_summary.json", run_summary)
            summary_runs.append(run_summary)
            continue

        alerts, alert_execution = normalize_alerts(
            candidate,
            analysis,
            report_manifest,
            workflow,
            mode=args.analysis_mode,
            fixture_dir=args.fixture_dir,
        )
        alerts_payload = {
            "created_at": utc_now(),
            "visit_id": candidate["visit_id"],
            "property_id": candidate["property"]["id"],
            "alerts": alerts,
        }
        alerts_path = write_json(run_dir / "alerts.json", alerts_payload)
        write_json(run_dir / "alerts.execution.json", alert_execution)
        run_summary["steps"].append({
            "stage": "alert_detector",
            "output": str(alerts_path),
            "execution": str(run_dir / "alerts.execution.json"),
            "status": "completed",
            "role": alert_execution["role"],
            "provider": alert_execution.get("provider"),
        })
        if args.record_estimated_cost:
            alert_cost = calculate_actual_cost(workflow, "alert_detection", alert_execution)
            record_cost(
                budget_db,
                providers["alert_detection"]["provider"],
                float(alert_cost["cost_usd"]),
                "alert_detection",
                candidate["visit_id"],
                int(alert_cost["tokens_in"]),
                int(alert_cost["tokens_out"]),
                model=alert_cost.get("model"),
                cache_read_tokens=int(alert_cost["cache_read_tokens"]),
                cache_write_tokens=int(alert_cost["cache_write_tokens"]),
                cost_source=str(alert_cost["cost_source"]),
            )
            run_summary["steps"][-1]["cost"] = alert_cost

        report_email_path = run_dir / "report_email.json"
        if args.send_report_email:
            try:
                report_email = deliver_report_email(
                    workflow,
                    candidate,
                    report_manifest,
                    alerts_payload,
                )
                write_json(report_email_path, report_email)
                run_summary["steps"].append({
                    "stage": "report_delivery",
                    "output": str(report_email_path),
                    "status": report_email.get("status", "unknown"),
                    "recipient": report_email.get("recipient"),
                    "reason": report_email.get("reason"),
                })
                if report_email.get("status") == "failed":
                    run_summary["status"] = "completed_with_report_delivery_error"
            except Exception as exc:
                write_json(report_email_path, {
                    "status": "failed",
                    "error": str(exc),
                    "created_at": utc_now(),
                })
                run_summary["steps"].append({
                    "stage": "report_delivery",
                    "output": str(report_email_path),
                    "status": "failed",
                    "error": str(exc),
                })
                run_summary["status"] = "completed_with_report_delivery_error"
        else:
            run_summary["steps"].append({
                "stage": "report_delivery",
                "status": "skipped",
                "reason": "disabled_by_flag",
            })

        if run_summary["status"] == "processing":
            run_summary["status"] = "completed"
        run_summary["finished_at"] = utc_now()
        run_summary["artifacts"] = {
            "candidate": str(candidate_path),
            "analysis": str(analysis_path),
            "report_manifest": str(report_manifest_path),
            "alerts": str(alerts_path),
            "report_email": str(report_email_path) if args.send_report_email else None,
        }
        write_json(run_dir / "run_summary.json", run_summary)
        summary_runs.append(run_summary)

    coordinator_summary = {
        "workflow_name": workflow["workflow_name"],
        "created_at": utc_now(),
        "candidate_batch": str(Path(args.candidate_batch)),
        "run_count": len(summary_runs),
        "completed_count": sum(1 for item in summary_runs if item["status"] == "completed"),
        "runs": summary_runs,
    }
    coordinator_path = write_json(Path(args.candidate_batch).with_name(f"{Path(args.candidate_batch).stem}.coordinator-summary.json"), coordinator_summary)
    print(coordinator_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
