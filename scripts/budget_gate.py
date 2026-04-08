#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
from typing import Any
from uuid import uuid4

from common import ensure_budget_db, load_json, resolve_workflow, spent_this_month, utc_now


def check_budget(db_path: str, budget_config_path: str, provider: str, estimated_cost: float) -> dict:
    budget = load_json(budget_config_path)
    cap = float(budget["monthly_caps_usd"][provider])
    connection = ensure_budget_db(db_path)
    spent = spent_this_month(connection, provider)
    connection.close()
    return {
        "provider": provider,
        "cap_usd": cap,
        "spent_usd": spent,
        "estimated_cost_usd": estimated_cost,
        "remaining_usd": round(cap - spent, 4),
        "allowed": spent + estimated_cost <= cap,
        "checked_at": utc_now(),
    }


def record_cost(
    db_path: str,
    provider: str,
    estimated_cost: float,
    job_type: str,
    visit_id: str | None,
    tokens_in: int,
    tokens_out: int,
    model: str | None = None,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cost_source: str = "estimated",
) -> dict:
    connection = ensure_budget_db(db_path)
    payload = {
        "id": str(uuid4()),
        "visit_id": visit_id,
        "provider": provider,
        "model": model,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cache_read_tokens": cache_read_tokens,
        "cache_write_tokens": cache_write_tokens,
        "cost_usd": estimated_cost,
        "cost_source": cost_source,
        "job_type": job_type,
        "called_at": utc_now(),
    }
    connection.execute(
        """
        INSERT INTO token_log (
          id,
          visit_id,
          provider,
          model,
          tokens_in,
          tokens_out,
          cache_read_tokens,
          cache_write_tokens,
          cost_usd,
          cost_source,
          job_type,
          called_at
        )
        VALUES (
          :id,
          :visit_id,
          :provider,
          :model,
          :tokens_in,
          :tokens_out,
          :cache_read_tokens,
          :cache_write_tokens,
          :cost_usd,
          :cost_source,
          :job_type,
          :called_at
        )
        """,
        payload,
    )
    connection.commit()
    connection.close()
    return payload


def extract_usage_from_execution(execution: dict[str, Any]) -> dict[str, int]:
    usage = execution.get("usage")
    if not isinstance(usage, dict):
        raw_meta = execution.get("raw_meta", {})
        agent_meta = raw_meta.get("agentMeta", {}) if isinstance(raw_meta, dict) else {}
        usage = agent_meta.get("lastCallUsage") or agent_meta.get("usage") or {}
    return {
        "input": int(usage.get("input", 0) or 0),
        "output": int(usage.get("output", 0) or 0),
        "cache_read": int(usage.get("cacheRead", 0) or 0),
        "cache_write": int(usage.get("cacheWrite", 0) or 0),
    }


def calculate_actual_cost(workflow: dict[str, Any], provider_stage: str, execution: dict[str, Any]) -> dict[str, Any]:
    provider_config = workflow["providers"][provider_stage]
    pricing = provider_config.get("pricing_usd_per_1m_tokens") or {}
    usage = extract_usage_from_execution(execution)
    if not pricing or not any(usage.values()):
        return {
            "cost_usd": float(provider_config["estimated_cost_usd"]),
            "tokens_in": 0,
            "tokens_out": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
            "cost_source": "estimated_fallback",
            "model": execution.get("model") or provider_config.get("model"),
            "usage": usage,
        }

    input_cost = (usage["input"] / 1_000_000.0) * float(pricing.get("input", 0.0))
    output_cost = (usage["output"] / 1_000_000.0) * float(pricing.get("output", 0.0))
    cache_read_cost = (usage["cache_read"] / 1_000_000.0) * float(pricing.get("cached_input", 0.0))
    total_cost = round(input_cost + output_cost + cache_read_cost, 6)
    return {
        "cost_usd": total_cost,
        "tokens_in": usage["input"],
        "tokens_out": usage["output"],
        "cache_read_tokens": usage["cache_read"],
        "cache_write_tokens": usage["cache_write"],
        "cost_source": "actual_usage",
        "model": execution.get("model") or provider_config.get("model"),
        "usage": usage,
    }


def summarize_budget(db_path: str, budget_config_path: str) -> dict:
    budget = load_json(budget_config_path)
    connection = ensure_budget_db(db_path)
    summary = {}
    for provider, cap in budget["monthly_caps_usd"].items():
        spent = spent_this_month(connection, provider)
        summary[provider] = {
            "cap_usd": float(cap),
            "spent_usd": spent,
            "remaining_usd": round(float(cap) - spent, 4),
        }
    connection.close()
    return {
        "generated_at": utc_now(),
        "providers": summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Provider budget gate for property-video workflow.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check_parser = subparsers.add_parser("check")
    check_parser.add_argument("--workflow", default=None)
    check_parser.add_argument("--provider", required=True)
    check_parser.add_argument("--estimated-cost", required=True, type=float)

    record_parser = subparsers.add_parser("record")
    record_parser.add_argument("--workflow", default=None)
    record_parser.add_argument("--provider", required=True)
    record_parser.add_argument("--estimated-cost", required=True, type=float)
    record_parser.add_argument("--job-type", required=True)
    record_parser.add_argument("--visit-id", default=None)
    record_parser.add_argument("--tokens-in", type=int, default=0)
    record_parser.add_argument("--tokens-out", type=int, default=0)
    record_parser.add_argument("--model", default=None)
    record_parser.add_argument("--cache-read-tokens", type=int, default=0)
    record_parser.add_argument("--cache-write-tokens", type=int, default=0)
    record_parser.add_argument("--cost-source", default="estimated")

    summary_parser = subparsers.add_parser("summary")
    summary_parser.add_argument("--workflow", default=None)

    args = parser.parse_args()
    workflow = resolve_workflow(args.workflow)
    db_path = workflow["paths"]["budget_db"]
    budget_config_path = workflow["paths"]["budget_config"]

    if args.command == "check":
        payload = check_budget(db_path, budget_config_path, args.provider, args.estimated_cost)
    elif args.command == "record":
        payload = record_cost(
            db_path,
            args.provider,
            args.estimated_cost,
            args.job_type,
            args.visit_id,
            args.tokens_in,
            args.tokens_out,
            model=args.model,
            cache_read_tokens=args.cache_read_tokens,
            cache_write_tokens=args.cache_write_tokens,
            cost_source=args.cost_source,
        )
    else:
        payload = summarize_budget(db_path, budget_config_path)
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
