"""Docker health check for the standalone reminder worker."""

import os

from backend.app.workers.worker_status import heartbeat_is_healthy


def main() -> int:
    try:
        max_age_seconds = int(
            os.getenv("PETCARE_WORKER_HEARTBEAT_MAX_AGE_SECONDS", "30")
        )
    except ValueError:
        return 1
    return 0 if heartbeat_is_healthy(max_age_seconds=max_age_seconds) else 1


if __name__ == "__main__":
    raise SystemExit(main())
