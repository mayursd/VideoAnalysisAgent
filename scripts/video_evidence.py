#!/usr/bin/env python3
from __future__ import annotations

import argparse
import math
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from common import ensure_dir, load_json, resolve_workflow, safe_name, utc_now, write_json


def pick_video_attachment(candidate: dict[str, Any]) -> dict[str, Any]:
    attachments = candidate.get("video_attachments") or []
    if not attachments:
        raise ValueError("Candidate has no video attachments")
    return attachments[0]


def maybe_existing_local_video(candidate: dict[str, Any], attachment: dict[str, Any]) -> Path | None:
    candidate_path = candidate.get("local_video_path")
    if candidate_path:
        path = Path(candidate_path)
        if path.exists():
            return path
    attachment_path = attachment.get("local_path")
    if attachment_path:
        path = Path(str(attachment_path))
        if path.exists():
            return path
    return None


def google_drive_file_id(url: str) -> str | None:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    file_id = query.get("id", [None])[0]
    if file_id:
        return file_id
    match = re.search(r"/file/d/([^/]+)", parsed.path)
    return match.group(1) if match else None


def stream_response_to_file(response: Any, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as handle:
        shutil.copyfileobj(response, handle)
    return target


def content_is_binary_download(response: Any) -> bool:
    content_type = (response.headers.get("Content-Type") or "").lower()
    content_disposition = (response.headers.get("Content-Disposition") or "").lower()
    return (
        content_type.startswith("video/")
        or "octet-stream" in content_type
        or "attachment" in content_disposition
    )


def parse_drive_confirm_request(html_text: str, base_url: str) -> str | None:
    form_match = re.search(r'<form[^>]+action="([^"]+)"', html_text, re.IGNORECASE)
    if not form_match:
        return None
    action = urljoin(base_url, form_match.group(1))
    fields = dict(re.findall(r'<input[^>]+name="([^"]+)"[^>]+value="([^"]*)"', html_text, re.IGNORECASE))
    if not fields:
        return None
    return f"{action}?{urlencode(fields)}"


def download_google_drive_video(url: str, target: Path, timeout_seconds: int) -> Path:
    file_id = google_drive_file_id(url)
    if not file_id:
        raise OSError(f"Unable to parse Google Drive file id from {url}")
    initial_url = f"https://drive.google.com/uc?export=download&id={file_id}"
    request = urllib.request.Request(initial_url, headers={"User-Agent": "OpenClaw-Property-Video/1.0"})
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        if content_is_binary_download(response):
            return stream_response_to_file(response, target)
        html_text = response.read().decode("utf-8", errors="replace")
    confirm_url = parse_drive_confirm_request(html_text, initial_url)
    if not confirm_url:
        raise OSError("Google Drive download confirmation form not found")
    confirm_request = urllib.request.Request(confirm_url, headers={"User-Agent": "OpenClaw-Property-Video/1.0"})
    with urllib.request.urlopen(confirm_request, timeout=timeout_seconds) as response:
        if not content_is_binary_download(response):
            preview = response.read(240).decode("utf-8", errors="replace")
            raise OSError(f"Google Drive returned non-video content instead of file bytes: {preview}")
        return stream_response_to_file(response, target)


def download_video(url: str, target: Path, timeout_seconds: int) -> Path:
    parsed = urlparse(url)
    if "drive.google.com" in parsed.netloc or "drive.usercontent.google.com" in parsed.netloc:
        return download_google_drive_video(url, target, timeout_seconds)
    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "OpenClaw-Property-Video/1.0"})
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        return stream_response_to_file(response, target)


def ffprobe_video(video_path: Path, ffprobe_path: str) -> dict[str, Any]:
    command = [
        ffprobe_path,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    import json

    return json.loads(result.stdout)


def choose_interval_seconds(duration_seconds: float, max_frames: int, min_interval_seconds: int) -> int:
    if duration_seconds <= 0:
        return min_interval_seconds
    target = math.ceil(duration_seconds / max_frames) if max_frames > 0 else min_interval_seconds
    return max(min_interval_seconds, target)


def select_evenly_spaced(paths: list[str], limit: int) -> list[str]:
    if limit <= 0 or len(paths) <= limit:
        return paths
    if limit == 1:
        return [paths[len(paths) // 2]]
    last_index = len(paths) - 1
    indexes = sorted({round((last_index * i) / (limit - 1)) for i in range(limit)})
    return [paths[index] for index in indexes]


def stage_worker_frames(frame_paths: list[str], worker_stage_root: str | None, candidate: dict[str, Any]) -> tuple[list[str], str | None]:
    if not worker_stage_root or not frame_paths:
        return [], None
    stage_dir = (
        Path(worker_stage_root)
        / safe_name(candidate.get("property", {}).get("id") or "property")
        / safe_name(candidate.get("message_id") or "message")
    )
    ensure_dir(stage_dir)
    staged_paths: list[str] = []
    for index, source in enumerate(frame_paths, start=1):
        source_path = Path(source)
        target_path = stage_dir / f"frame-{index:02d}{source_path.suffix.lower() or '.jpg'}"
        shutil.copy2(source_path, target_path)
        staged_paths.append(str(target_path.resolve()))
    return staged_paths, str(stage_dir.resolve())


def extract_frames(
    video_path: Path,
    evidence_dir: Path,
    ffmpeg_path: str,
    duration_seconds: float,
    max_frames: int,
    min_interval_seconds: int,
    max_width_px: int,
) -> tuple[list[str], int]:
    ensure_dir(evidence_dir)
    for existing in evidence_dir.glob("thumb*.jpg"):
        existing.unlink()

    interval_seconds = choose_interval_seconds(duration_seconds, max_frames, min_interval_seconds)
    vf_parts = [f"fps=1/{interval_seconds}"]
    if max_width_px > 0:
        vf_parts.append(f"scale='min({max_width_px},iw)':-2")
    command = [
        ffmpeg_path,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(video_path),
        "-vf",
        ",".join(vf_parts),
        "-q:v",
        "3",
        str(evidence_dir / "thumb%04d.jpg"),
    ]
    subprocess.run(command, check=True, capture_output=True, text=True)
    frame_paths = [str(path.resolve()) for path in sorted(evidence_dir.glob("thumb*.jpg"))]
    if not frame_paths:
        fallback = [
            ffmpeg_path,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            str(evidence_dir / "thumb0001.jpg"),
        ]
        subprocess.run(fallback, check=True, capture_output=True, text=True)
        frame_paths = [str(path.resolve()) for path in sorted(evidence_dir.glob("thumb*.jpg"))]
    return frame_paths, interval_seconds


def build_video_evidence(candidate: dict[str, Any], run_dir: str | Path, workflow: dict[str, Any]) -> dict[str, Any]:
    run_dir = Path(run_dir)
    config = workflow.get("video_evidence", {})
    ffmpeg_path = config.get("ffmpeg_path", "ffmpeg")
    ffprobe_path = config.get("ffprobe_path", "ffprobe")
    timeout_seconds = int(config.get("download_timeout_seconds", 120))
    max_frames = int(config.get("max_frames", 12))
    min_interval_seconds = int(config.get("min_frame_interval_seconds", 8))
    max_width_px = int(config.get("max_width_px", 1280))
    analysis_frame_limit = int(config.get("analysis_frame_limit", 8))
    worker_stage_root = config.get("worker_stage_root")

    attachment = pick_video_attachment(candidate)
    manifest: dict[str, Any] = {
        "created_at": utc_now(),
        "message_id": candidate.get("message_id"),
        "property_id": candidate.get("property", {}).get("id"),
        "attachment_name": attachment.get("filename"),
        "attachment_mime_type": attachment.get("mime_type"),
        "status": "pending",
        "local_video_path": None,
        "frame_paths": [],
        "analysis_frame_paths": [],
    }

    local_video_path = maybe_existing_local_video(candidate, attachment)
    if local_video_path:
        manifest["source_type"] = "local_path"
        manifest["local_video_path"] = str(local_video_path.resolve())
    else:
        download_url = attachment.get("download_url")
        if not download_url:
            manifest["status"] = "missing_video_source"
            write_json(run_dir / "video_evidence.json", manifest)
            return manifest
        target_name = safe_name(attachment.get("filename") or "video") + ".mp4"
        target_path = ensure_dir(run_dir / "video") / target_name
        try:
            download_video(str(download_url), target_path, timeout_seconds)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            manifest["status"] = "download_failed"
            manifest["download_url"] = str(download_url)
            manifest["error"] = str(exc)
            write_json(run_dir / "video_evidence.json", manifest)
            return manifest
        manifest["source_type"] = "download_url"
        manifest["download_url"] = str(download_url)
        manifest["local_video_path"] = str(target_path.resolve())

    video_path = Path(str(manifest["local_video_path"]))
    try:
        probe = ffprobe_video(video_path, ffprobe_path)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        manifest["status"] = "ffprobe_failed"
        manifest["error"] = str(exc)
        write_json(run_dir / "video_evidence.json", manifest)
        return manifest

    format_info = probe.get("format", {})
    streams = probe.get("streams", [])
    video_stream = next((stream for stream in streams if stream.get("codec_type") == "video"), {})
    duration_seconds = float(format_info.get("duration") or 0.0)
    manifest["ffprobe"] = {
        "duration_seconds": duration_seconds,
        "bit_rate": format_info.get("bit_rate"),
        "size_bytes": format_info.get("size"),
        "video_codec": video_stream.get("codec_name"),
        "width": video_stream.get("width"),
        "height": video_stream.get("height"),
    }

    try:
        frame_paths, interval_seconds = extract_frames(
            video_path,
            run_dir / "evidence",
            ffmpeg_path,
            duration_seconds,
            max_frames,
            min_interval_seconds,
            max_width_px,
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        manifest["status"] = "frame_extraction_failed"
        manifest["error"] = str(exc)
        write_json(run_dir / "video_evidence.json", manifest)
        return manifest

    manifest["status"] = "ready"
    manifest["frame_dir"] = str((run_dir / "evidence").resolve())
    manifest["frame_count"] = len(frame_paths)
    manifest["frame_interval_seconds"] = interval_seconds
    manifest["frame_paths"] = frame_paths
    manifest["analysis_frame_paths"] = select_evenly_spaced(frame_paths, analysis_frame_limit)
    worker_frame_paths, worker_stage_dir = stage_worker_frames(manifest["analysis_frame_paths"], worker_stage_root, candidate)
    manifest["worker_stage_dir"] = worker_stage_dir
    manifest["worker_frame_paths"] = worker_frame_paths
    manifest["manifest_path"] = str((run_dir / "video_evidence.json").resolve())
    write_json(run_dir / "video_evidence.json", manifest)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare local video evidence for analyzer workers.")
    parser.add_argument("--workflow", default=None, help="Path to workflow.json")
    parser.add_argument("--candidate", required=True, help="Candidate JSON path")
    parser.add_argument("--run-dir", required=True, help="Run directory for evidence outputs")
    args = parser.parse_args()

    workflow = resolve_workflow(args.workflow)
    candidate = load_json(args.candidate)
    manifest = build_video_evidence(candidate, args.run_dir, workflow)
    print(write_json(Path(args.run_dir) / "video_evidence.json", manifest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
