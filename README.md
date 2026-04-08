# Property Video Agent

Standalone property walkthrough pipeline with:

- email candidate detection
- video evidence extraction with `ffmpeg`
- structured analysis
- report generation in Markdown, HTML, and PDF
- alert normalization
- SQLite budget and usage tracking

## Repo Layout

- `config/`: workflow, property, budget, and internal stage config
- `prompts/`: plain-text prompts
- `schemas/`: JSON schemas for analysis and alerts
- `sql/`: SQLite schema
- `scripts/`: runnable stage scripts and helpers
- `Runs/`: generated per-run artifacts
- `Report/`: published owner-facing reports
- `state/`: generated SQLite state

## Quick Start

1. Install Python dependencies.

```bash
python3 -m pip install -e .
```

2. Make sure `ffmpeg` and `ffprobe` are installed and available at the paths in `config/workflow.json`.

3. Run the included standalone demo.

```bash
python3 scripts/demo_run.py
```

That creates:

- a tiny synthetic demo video in `demo_assets/`
- a candidate batch in `Runs/`
- a full run directory in `Runs/<PropertyName_Timestamp>/`
- final reports in `Report/`

## Daily Commands

Offline/demo email monitor:

```bash
python3 scripts/email_monitor.py --mcp-response /path/to/fake_mcp_response.json
```

Coordinator:

```bash
python3 scripts/pipeline_coordinator.py --candidate-batch Runs/candidate-batch-YYYYMMDDTHHMMSSZ.json
```

## Live Gmail Mode

Live Gmail polling is supported only if you already have a working `mcporter.json` and `mcporter` installation.

Set:

```bash
export MCPORTER_CONFIG_PATH=/absolute/path/to/mcporter.json
```

Then run:

```bash
python3 scripts/email_monitor.py
```

## Current Runtime Mode

This standalone repo is clone-and-run in `mock` mode by default.

- report generation works locally
- PDF generation works with the built-in ReportLab fallback
- video evidence extraction is real
- SQLite usage recording is real

What is not bundled yet:

- direct Gemini SDK adapter
- direct OpenAI SDK adapter
- direct Claude SDK adapter

The `worker` mode path is intentionally disabled in this repo until direct provider adapters are added.

