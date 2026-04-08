#!/usr/bin/env python3
from __future__ import annotations

from common import ensure_budget_db, resolve_workflow


def main() -> int:
    workflow = resolve_workflow()
    connection = ensure_budget_db(workflow["paths"]["budget_db"])
    connection.close()
    print(workflow["paths"]["budget_db"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
