#!/usr/bin/env python3
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from common import ensure_dir, load_json, resolve_workflow, write_json


ROOT = Path(__file__).resolve().parent.parent


def create_demo_video(video_path: Path, ffmpeg_path: str) -> Path:
    if video_path.exists():
        return video_path
    ensure_dir(video_path.parent)
    command = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=1280x720:rate=1",
        "-t",
        "8",
        str(video_path),
    ]
    subprocess.run(command, check=True, capture_output=True, text=True)
    return video_path


def create_demo_batch(workflow: dict) -> Path:
    properties = load_json(workflow["paths"]["properties_config"]).get("properties", [])
    property_record = properties[0]
    ffmpeg_path = workflow.get("video_evidence", {}).get("ffmpeg_path", "/opt/homebrew/bin/ffmpeg")
    video_path = create_demo_video(ROOT / "demo_assets" / "sample_walkthrough.mp4", ffmpeg_path)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    batch_path = Path(workflow["paths"]["runs_dir"]) / f"candidate-batch-{timestamp}.json"
    candidate = {
        "candidate_id": f"demo-{timestamp}",
        "message_id": f"demo-{timestamp}",
        "thread_id": f"demo-thread-{timestamp}",
        "visit_id": str(uuid4()),
        "subject": f"Demo walkthrough for {property_record['name']}",
        "from": property_record.get("owner_email") or "demo@example.com",
        "to": [property_record.get("email_id") or "demo@example.com"],
        "received_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "property": property_record,
        "video_attachments": [
            {
                "filename": video_path.name,
                "mime_type": "video/mp4",
                "size_bytes": video_path.stat().st_size,
                "attachment_id": None,
                "download_url": None,
                "local_path": str(video_path),
                "source_type": "local_demo_video",
            }
        ],
        "raw_email": {
            "subject": f"Demo walkthrough for {property_record['name']}",
            "body_plain": "Synthetic local demo video.",
        },
    }
    payload = {
        "workflow_name": workflow["workflow_name"],
        "stage": "demo_batch",
        "created_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "candidate_count": 1,
        "candidates": [candidate],
        "source": "local_demo",
    }
    write_json(batch_path, payload)
    return batch_path


def main() -> int:
    workflow = resolve_workflow()
    batch_path = create_demo_batch(workflow)
    command = [
        sys.executable,
        str(ROOT / "scripts" / "pipeline_coordinator.py"),
        "--candidate-batch",
        str(batch_path),
        "--analysis-mode",
        "mock",
    ]
    subprocess.run(command, check=True)
    print(batch_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
