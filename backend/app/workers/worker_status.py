"""Read and write the reminder worker's local heartbeat."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path

DEFAULT_HEARTBEAT_PATH = Path("/tmp/petcare-reminder-worker-heartbeat.json")
HEALTHY_STATUSES = {"ok", "idle"}


def heartbeat_path() -> Path:
    configured = os.getenv("PETCARE_WORKER_HEARTBEAT_PATH", "").strip()
    return Path(configured) if configured else DEFAULT_HEARTBEAT_PATH


def write_heartbeat(state: dict[str, object]) -> None:
    """Atomically publish a privacy-safe snapshot for health checks and operators."""
    path = heartbeat_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = {**state, "updated_at": datetime.now(timezone.utc).isoformat()}
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(
        json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    temporary.replace(path)


def heartbeat_is_healthy(*, max_age_seconds: int = 30) -> bool:
    """Return whether the loop has recently completed a non-error poll cycle."""
    try:
        snapshot = json.loads(heartbeat_path().read_text(encoding="utf-8"))
        updated_at = datetime.fromisoformat(snapshot["updated_at"])
        if updated_at.tzinfo is None or snapshot.get("status") not in HEALTHY_STATUSES:
            return False
        age_seconds = (datetime.now(timezone.utc) - updated_at).total_seconds()
        return -5 <= age_seconds <= max_age_seconds
    except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return False
