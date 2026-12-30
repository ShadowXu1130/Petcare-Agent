"""Check the current stdio tool definitions against a reviewed baseline."""

import argparse
import asyncio
import json
from pathlib import Path
import sys
from dataclasses import asdict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.app.services.mcp_compatibility import compare_contracts
from mcp_server.server import server


async def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--baseline", type=Path, default=ROOT / "mcp_server/contract-baseline.json"
    )
    cli.add_argument("--write-baseline", action="store_true")
    args = cli.parse_args()
    current = {
        tool.name: {
            "inputSchema": tool.input_schema,
            "outputSchema": tool.output_schema,
        }
        for tool in await server.list_tools()
    }
    if args.write_baseline:
        args.baseline.write_text(
            json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        )
        return 0
    before = json.loads(args.baseline.read_text())
    changes = compare_contracts(before, current)
    print(
        json.dumps([asdict(change) for change in changes], ensure_ascii=False, indent=2)
    )
    return int(any(change.severity != "compatible" for change in changes))


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
