"""Continue approved read tasks whose process lost its lease."""

import asyncio
import logging

from fastapi import HTTPException

from backend.app.api.v1.routes.agent import run_leased_read_task
from backend.app.core.tenancy import load_households
from backend.app.services.read_tasks import interrupted_read_tasks, settle_read_task

logger = logging.getLogger(__name__)


async def recover_interrupted_read_tasks() -> None:
    rows = await asyncio.to_thread(interrupted_read_tasks)
    if not rows:
        return
    households = {entry.id: entry.api_key for entry in load_households()}
    for row in rows:
        tenant, task_id, lease = row["household_id"], row["id"], row["lease_id"]
        api_key = households.get(tenant)
        try:
            if api_key is None:
                await asyncio.to_thread(settle_read_task, tenant, task_id, lease)
                continue
            await run_leased_read_task(task_id, tenant, api_key, prior_lease_id=lease)
        except HTTPException as exc:
            if exc.status_code in {403, 410}:
                await asyncio.to_thread(settle_read_task, tenant, task_id, lease)
            elif exc.status_code not in {404, 409, 503}:
                logger.warning("Read task recovery failed (HTTP %s).", exc.status_code)


async def run_read_task_worker() -> None:
    while True:
        try:
            await recover_interrupted_read_tasks()
        except Exception as exc:
            logger.warning("Read task scan failed (%s).", type(exc).__name__)
        await asyncio.sleep(10)
