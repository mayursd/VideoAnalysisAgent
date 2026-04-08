#!/usr/bin/env python3
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from common import ensure_dir, resolve_workflow, utc_now, write_json
from poll_gmail_for_videos import extract_candidates, load_mcp_payload
from common import load_properties


def main() -> int:
    parser = argparse.ArgumentParser(description="Stage 1 wrapper for candidate email detection.")
    parser.add_argument("--workflow", default=None, help="Path to workflow.json")
    parser.add_argument("--mcp-response", default=None, help="Offline mcporter response JSON")
    args = parser.parse_args()

    workflow = resolve_workflow(args.workflow)
    properties = load_properties(workflow["paths"]["properties_config"])
    payload = load_mcp_payload(workflow, args.mcp_response)
    candidates = extract_candidates(payload, workflow, properties)

    runs_dir = ensure_dir(workflow["paths"]["runs_dir"])
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    batch_path = runs_dir / f"candidate-batch-{timestamp}.json"
    result = {
        "workflow_name": workflow["workflow_name"],
        "stage": "email_monitor",
        "created_at": utc_now(),
        "candidate_count": len(candidates),
        "candidates": candidates,
        "source": "offline_mcp_response" if args.mcp_response else "live_mcporter",
    }
    write_json(batch_path, result)
    print(batch_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
