"""Check workload-specific release limits using a usage report and allocated USD costs."""

import argparse
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path


COST_SERVICES = ("model", "embedding", "rerank", "database", "external")


def nonnegative_decimal(value):
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Expected a finite nonnegative amount.") from exc
    if not amount.is_finite() or amount < 0:
        raise ValueError("Expected a finite nonnegative amount.")
    return amount


def evaluate(report_bytes, ledger=None, limits=None, model_prices=None):
    report = json.loads(report_bytes)
    fingerprint = sha256(report_bytes).hexdigest()
    if ledger is not None and ledger.get("report_sha256") != fingerprint:
        raise ValueError("The cost ledger must refer to this exact benchmark report.")
    rows = report["results"]
    planned = report["planned"]
    if not isinstance(planned, int) or planned < 1 or len(rows) > planned:
        raise ValueError("The report does not have a valid planned workload.")
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("The report contains duplicate cases.")
    passed = sum(row["status"] == "passed" for row in rows)
    success_rate = Decimal(passed) / planned
    p95 = report.get("latency", {}).get("successful_response", {}).get("p95_ms")
    costs = {}
    for service in COST_SERVICES:
        entry = (ledger or {}).get("services", {}).get(service, {})
        if entry.get("basis") and "amount_usd" in entry:
            costs[service] = nonnegative_decimal(entry["amount_usd"])
    missing = [service for service in COST_SERVICES if service not in costs]
    total = sum(costs.values(), Decimal(0)) if not missing else None
    per_success = total / passed if total is not None and passed else None
    usage = report.get("provider_usage", {})
    model_estimate = None
    if (
        model_prices is not None
        and usage.get("calls_with_provider_tokens", 0) > 0
        and usage.get("provider_failovers") == 0
    ):
        model_estimate = (
            usage["reported_input_tokens"] * model_prices[0]
            + usage["reported_output_tokens"] * model_prices[1]
        ) / 1_000_000
    checks = {
        "all_cases_scored": len(rows) == planned
        and all(row["status"] in {"passed", "failed"} for row in rows),
        "read_only_policy": bool(rows)
        and all(row.get("checks", {}).get("only_read_tools") is True for row in rows),
        "has_complete_cost": not missing,
    }
    if limits is not None:
        min_success, max_p95, max_cost = limits
        checks.update(
            {
                "success_rate_limit": success_rate >= min_success,
                "p95_limit": p95 is not None and nonnegative_decimal(p95) <= max_p95,
                "cost_per_success_limit": per_success is not None
                and per_success <= max_cost,
            }
        )
    return {
        "report_sha256": fingerprint,
        "planned": planned,
        "passed": passed,
        "success_rate": float(success_rate),
        "successful_p95_ms": p95,
        "cost_by_service_usd": {
            service: str(value) for service, value in costs.items()
        },
        "missing_costs": missing,
        "reported_model_tokens_estimate_usd": str(model_estimate)
        if model_estimate is not None
        else None,
        "model_token_usage_complete": usage.get("complete_usage"),
        "total_cost_usd": str(total) if total is not None else None,
        "cost_per_success_usd": str(per_success) if per_success is not None else None,
        "checks": checks,
        "release_ready": limits is not None and all(checks.values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument(
        "--model-prices",
        nargs=2,
        type=nonnegative_decimal,
        metavar=("INPUT", "OUTPUT"),
        help="Rate-card USD per million tokens for the reported-token estimate.",
    )
    parser.add_argument(
        "--limits",
        metavar=("MIN_SUCCESS_RATE", "MAX_P95_MS", "MAX_USD_PER_SUCCESS"),
        nargs=3,
        type=nonnegative_decimal,
    )
    parser.add_argument("--require-ready", action="store_true")
    args = parser.parse_args()
    if args.limits and args.limits[0] > 1:
        parser.error("MIN_SUCCESS_RATE must be at most 1.")
    if args.require_ready and not args.limits:
        parser.error("--require-ready requires explicit --limits.")
    result = evaluate(
        args.report.read_bytes(),
        json.loads(args.ledger.read_bytes()) if args.ledger else None,
        args.limits,
        args.model_prices,
    )
    print(json.dumps(result, indent=2))
    return int(args.require_ready and not result["release_ready"])


if __name__ == "__main__":
    raise SystemExit(main())
