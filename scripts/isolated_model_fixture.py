"""Run live model benchmarks against a disposable fictional household."""

import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch


def select_benchmark_model(profile: str | None):
    if profile is None:
        return contextlib.nullcontext()
    # Pin the selected provider for attribution within this benchmark process.
    return patch.dict(
        os.environ,
        {"AGENT_ACTIVE_MODEL_PROFILE": profile, "AGENT_BACKUP_MODEL_PROFILE": ""},
    )


@contextlib.contextmanager
def isolated_model_fixture():
    from backend.app.db import database
    from scripts import seed_demo_data

    with tempfile.TemporaryDirectory(prefix="petcare-eval-") as root:
        directory = Path(root)
        db = directory / "synthetic.db"
        key = "isolated-evaluation-household-key"
        with (
            patch.dict(
                os.environ,
                {
                    "PETCARE_DATABASE_BACKEND": "sqlite",
                    "PETCARE_DATA_DIRECTORY": root,
                    "PETCARE_DATABASE_PATH": str(db),
                    "PETCARE_HOUSEHOLDS_JSON": json.dumps(
                        [
                            {
                                "id": "default",
                                "name": "Synthetic model evaluation",
                                "api_key": key,
                            }
                        ]
                    ),
                    "PETCARE_API_KEY": key,
                    "PETCARE_MCP_SERVERS_JSON": "{}",
                    "PETCARE_MCP_HTTP_URL": "",
                    "PETCARE_MCP_POSTGRES_RLS": "0",
                    "PETCARE_AMAP_KEY": "",
                    "KNOWLEDGE_RETRIEVER": "bm25",
                    "KNOWLEDGE_RERANKER": "none",
                    "PETCARE_REMINDER_WORKER_MODE": "disabled",
                },
            ),
            patch.object(database, "DATABASE_PATH", db),
            patch.object(database, "DATA_DIRECTORY", directory),
            patch.object(seed_demo_data, "DEMO_DATABASE_PATH", db),
            patch.object(seed_demo_data, "DEMO_DATA_DIRECTORY", directory),
        ):
            # Remove any production tool approvals so only the built-in MCP server is used.
            os.environ.pop("PETCARE_MCP_TOOL_APPROVALS_JSON", None)
            with (
                patch.object(sys, "argv", ["seed_demo_data.py"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                seed_demo_data.main()
            yield
