from contextlib import asynccontextmanager, suppress
import asyncio
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from backend.app.api.v1.router import api_router
from backend.app.db.database import initialize_database
from backend.app.workers.external_action_worker import run_external_action_worker
from backend.app.workers.reminder_worker import run_reminder_worker
from backend.app.workers.memory_worker import run_memory_worker
from backend.app.workers.read_task_worker import run_read_task_worker


@asynccontextmanager
async def lifespan(_: FastAPI):
    initialize_database()
    worker_mode = os.getenv("PETCARE_REMINDER_WORKER_MODE", "embedded").strip().lower()
    if worker_mode not in {"embedded", "external", "disabled"}:
        raise RuntimeError(
            "PETCARE_REMINDER_WORKER_MODE must be embedded, external, or disabled"
        )
    worker = (
        asyncio.create_task(run_reminder_worker(), name="pet-reminder-worker")
        if worker_mode == "embedded"
        else None
    )
    recovery_worker = asyncio.create_task(
        run_external_action_worker(), name="pet-external-action-worker"
    )
    memory_worker = asyncio.create_task(run_memory_worker(), name="pet-memory-worker")
    read_task_worker = asyncio.create_task(
        run_read_task_worker(), name="pet-read-task-worker"
    )
    try:
        yield
    finally:
        workers = [
            task
            for task in (worker, recovery_worker, memory_worker, read_task_worker)
            if task is not None
        ]
        for task in workers:
            task.cancel()
        for task in workers:
            with suppress(asyncio.CancelledError):
                await task


app = FastAPI(title="PetCare Agent", lifespan=lifespan)
app.include_router(api_router, prefix="/api/v1")

PROJECT_ROOT = Path(__file__).resolve().parents[2]
app.mount(
    "/app",
    StaticFiles(directory=PROJECT_ROOT / "frontend", html=True),
    name="frontend",
)


@app.get("/health", tags=["health"])
def health_check() -> dict[str, str]:
    return {"status": "ok"}
