"""Run bounded extraction batches over completed chat turns."""

import asyncio
import logging

from backend.app.services.memory_suggestions import extract_pending_suggestions
from backend.app.services.agent_stream_journal import AgentStreamJournal
from backend.app.services.read_tasks import purge_read_tasks

from backend.app.db.repositories.memory_repository import MemoryRepository
from backend.app.services.memory_privacy import memory_households

logger = logging.getLogger(__name__)


def purge_expired_memories() -> None:
    repository = MemoryRepository()
    for household_id in memory_households():
        repository.purge_expired(household_id=household_id)


async def run_memory_worker() -> None:
    cycles = 0
    while True:
        try:
            await asyncio.to_thread(extract_pending_suggestions)
            if cycles % 6 == 0:
                await asyncio.to_thread(AgentStreamJournal.purge_expired)
                await asyncio.to_thread(purge_read_tasks)
            if cycles % 360 == 0:
                await asyncio.to_thread(purge_expired_memories)
            cycles += 1
        except Exception as exc:
            logger.warning("Memory suggestion scan failed (%s).", type(exc).__name__)
        await asyncio.sleep(10)
