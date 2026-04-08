#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_WORKFLOW_PATH = ROOT / "config" / "workflow.json"
DEFAULT_SQL_SCHEMA_PATH = ROOT / "sql" / "schema.sql"
CHICAGO_TZ = ZoneInfo("America/Chicago")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def chicago_now() -> datetime:
    return datetime.now(CHICAGO_TZ).replace(microsecond=0)


def chicago_timestamp_slug() -> str:
    return chicago_now().strftime("%Y-%m-%d_%H-%M-%S")


def load_json(path: os.PathLike[str] | str) -> Any:
    with Path(path).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: os.PathLike[str] | str, payload: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)
        handle.write("\n")
    return path


def read_text(path: os.PathLike[str] | str) -> str:
    return Path(path).read_text(encoding="utf-8")


def write_text(path: os.PathLike[str] | str, content: str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def ensure_dir(path: os.PathLike[str] | str) -> Path:
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    return target


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "item"


def safe_name(value: str) -> str:
    return slugify(value)[:80]


def safe_report_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", value).strip("_")
    return cleaned[:120] or "Property"


def resolve_workflow(path: os.PathLike[str] | str | None = None) -> dict[str, Any]:
    workflow = load_json(path or DEFAULT_WORKFLOW_PATH)
    for key, value in list(workflow.get("paths", {}).items()):
        raw_path = Path(value)
        workflow["paths"][key] = str(raw_path if raw_path.is_absolute() else (ROOT / raw_path))
    video_evidence = workflow.get("video_evidence", {})
    for key in ("ffmpeg_path", "ffprobe_path", "worker_stage_root"):
        if key not in video_evidence:
            continue
        raw_path = Path(video_evidence[key])
        video_evidence[key] = str(raw_path if raw_path.is_absolute() else (ROOT / raw_path))
    for provider_config in workflow.get("providers", {}).values():
        for key in ("prompt_file", "schema_file"):
            if key not in provider_config or not provider_config[key]:
                continue
            raw_path = Path(provider_config[key])
            provider_config[key] = str(raw_path if raw_path.is_absolute() else (ROOT / raw_path))
    return workflow


def load_properties(path: os.PathLike[str] | str) -> list[dict[str, Any]]:
    payload = load_json(path)
    return payload.get("properties", [])


def monthly_window(now: datetime | None = None) -> tuple[str, str]:
    current = now or datetime.now(timezone.utc)
    start = current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if start.month == 12:
      end = start.replace(year=start.year + 1, month=1)
    else:
      end = start.replace(month=start.month + 1)
    return start.isoformat(), end.isoformat()


def ensure_budget_db(db_path: os.PathLike[str] | str, schema_path: os.PathLike[str] | str = DEFAULT_SQL_SCHEMA_PATH) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.executescript(read_text(schema_path))
    existing_columns = {
        row["name"]
        for row in connection.execute("PRAGMA table_info(token_log)").fetchall()
    }
    column_migrations = {
        "model": "ALTER TABLE token_log ADD COLUMN model TEXT",
        "cache_read_tokens": "ALTER TABLE token_log ADD COLUMN cache_read_tokens INTEGER NOT NULL DEFAULT 0",
        "cache_write_tokens": "ALTER TABLE token_log ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0",
        "cost_source": "ALTER TABLE token_log ADD COLUMN cost_source TEXT NOT NULL DEFAULT 'estimated'",
    }
    for column_name, statement in column_migrations.items():
        if column_name not in existing_columns:
            connection.execute(statement)
    connection.commit()
    return connection


def spent_this_month(connection: sqlite3.Connection, provider: str) -> float:
    start, end = monthly_window()
    row = connection.execute(
        """
        SELECT COALESCE(SUM(cost_usd), 0) AS spent
        FROM token_log
        WHERE provider = ?
          AND called_at >= ?
          AND called_at < ?
        """,
        (provider, start, end),
    ).fetchone()
    return float(row["spent"] if row else 0.0)


def format_currency(value: float) -> str:
    return f"${value:,.2f}"


def html_document(title: str, body_html: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{escape(title)}</title>
  <style>
    body {{
      font-family: Georgia, serif;
      margin: 2rem auto;
      max-width: 900px;
      color: #1f2933;
      line-height: 1.5;
    }}
    h1, h2, h3 {{ color: #102a43; }}
    table {{
      border-collapse: collapse;
      width: 100%;
      margin: 1rem 0;
    }}
    th, td {{
      border: 1px solid #d9e2ec;
      padding: 0.6rem;
      text-align: left;
      vertical-align: top;
    }}
    .severity-critical {{ color: #9b1c1c; font-weight: bold; }}
    .severity-high {{ color: #b54708; font-weight: bold; }}
    .severity-medium {{ color: #7c5e10; font-weight: bold; }}
    .severity-low {{ color: #1f2933; }}
    .meta {{ color: #486581; }}
    .issue-card {{
      border: 1px solid #d9e2ec;
      border-radius: 10px;
      padding: 1rem;
      margin: 1rem 0 1.5rem;
      background: #f8fbff;
      break-inside: avoid;
      page-break-inside: avoid;
    }}
    .issue-evidence {{
      margin: 1rem 0 0;
    }}
    .issue-evidence + .issue-evidence {{
      margin-top: 1.25rem;
    }}
    .issue-evidence img {{
      display: block;
      max-width: 100%;
      max-height: 360px;
      border-radius: 8px;
      border: 1px solid #bcccdc;
    }}
    .issue-evidence figcaption {{
      color: #486581;
      font-size: 0.92rem;
      margin-top: 0.45rem;
    }}
    .issue-evidence-caption {{
      display: block;
      font-weight: 600;
      color: #102a43;
    }}
    .issue-evidence-meta {{
      display: block;
      margin-top: 0.2rem;
    }}
  </style>
</head>
<body>
{body_html}
</body>
</html>
"""


def render_markdown_to_basic_html(markdown_text: str) -> str:
    lines = markdown_text.splitlines()
    html_lines: list[str] = []
    in_list = False
    for raw_line in lines:
        line = raw_line.rstrip()
        if not line:
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            continue
        if line.startswith("# "):
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append(f"<h1>{escape(line[2:])}</h1>")
        elif line.startswith("## "):
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append(f"<h2>{escape(line[3:])}</h2>")
        elif line.startswith("### "):
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append(f"<h3>{escape(line[4:])}</h3>")
        elif line.startswith("- "):
            if not in_list:
                html_lines.append("<ul>")
                in_list = True
            html_lines.append(f"<li>{escape(line[2:])}</li>")
        else:
            if in_list:
                html_lines.append("</ul>")
                in_list = False
            html_lines.append(f"<p>{escape(line)}</p>")
    if in_list:
        html_lines.append("</ul>")
    return "\n".join(html_lines)


def build_mcporter_args(workflow: dict[str, Any], instructions: str) -> list[str]:
    monitor = workflow["email_monitor"]
    query_payload = {
        "instructions": instructions,
        "query": monitor["gmail_query"],
    }
    config_path = os.environ.get("MCPORTER_CONFIG_PATH")
    if not config_path:
        raise RuntimeError(
            "Live Gmail monitoring requires MCPORTER_CONFIG_PATH to point at a mcporter.json file. "
            "Use --mcp-response for offline/demo runs."
        )
    return [
        os.environ.get("MCPORTER_BIN", "/opt/homebrew/bin/mcporter"),
        "call",
        f"{monitor['mcp_server']}.{monitor['tool']}",
        "--config",
        str(config_path),
        "--args",
        json.dumps(query_payload),
        "--output",
        "json",
        "--timeout",
        "60000",
    ]


def run_mcporter_json(workflow: dict[str, Any], instructions: str) -> dict[str, Any]:
    env = os.environ.copy()
    env.setdefault("MCPORTER_CALL_TIMEOUT", "60000")
    result = subprocess.run(
        build_mcporter_args(workflow, instructions),
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def issue_to_alert(issue: dict[str, Any], property_id: str, visit_id: str) -> dict[str, Any]:
    return {
        "alert_id": issue.get("issue_id") or str(uuid4()),
        "visit_id": visit_id,
        "property_id": property_id,
        "severity": issue["severity"],
        "location": issue["location"],
        "description": issue["description"],
        "recommended_action": issue["recommended_action"],
        "timeframe": issue["timeframe"],
        "resolved": False,
    }
