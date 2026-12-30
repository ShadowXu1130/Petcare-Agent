"""Preview or prune expired, explicitly completed LangGraph threads."""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import distinct, select

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.agent.checkpoint import SQLAlchemyCheckpointSaver
from backend.app.db.database import repository_connect
from backend.app.db.models import AgentGraphThread


def positive_integer(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("value must be positive")
    return parsed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--retention-days",
        type=positive_integer,
        default=positive_integer(
            os.getenv("PETCARE_AGENT_CHECKPOINT_RETENTION_DAYS", "30")
        ),
    )
    parser.add_argument("--limit", type=positive_integer, default=1000)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--household-id", default="default")
    scope.add_argument("--all-households", action="store_true")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Delete the previewed completed threads. Omit for a read-only preview.",
    )
    args = parser.parse_args()

    cutoff = datetime.now(timezone.utc) - timedelta(days=args.retention_days)
    if args.all_households:
        with repository_connect() as connection:
            households = list(
                connection.execute(
                    select(distinct(AgentGraphThread.household_id)).order_by(
                        AgentGraphThread.household_id
                    )
                ).scalars()
            )
    else:
        households = [args.household_id]

    results = []
    remaining = args.limit
    for household_id in households:
        if remaining < 1:
            break
        saver = SQLAlchemyCheckpointSaver(household_id=household_id)
        select_threads = saver.prune_completed if args.apply else saver.list_completed
        thread_ids = select_threads(before=cutoff, limit=remaining)
        results.append(
            {
                "household_id": household_id,
                "thread_count": len(thread_ids),
                "thread_ids": thread_ids,
            }
        )
        remaining -= len(thread_ids)

    print(
        json.dumps(
            {
                "mode": "apply" if args.apply else "preview",
                "retention_days": args.retention_days,
                "cutoff": cutoff.isoformat(),
                "total_threads": sum(item["thread_count"] for item in results),
                "households": results,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
