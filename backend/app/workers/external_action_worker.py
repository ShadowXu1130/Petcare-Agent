"""Recover approved external actions using durable leases and receipts."""

import asyncio
import logging
from datetime import datetime, timezone

from backend.app.api.v1.routes.agent import recover_external_action
from backend.app.db.repositories.conversation_repository import ConversationRepository

logger = logging.getLogger(__name__)


def recover_due_external_actions() -> None:
    for item in ConversationRepository().due_external_actions(
        now=datetime.now(timezone.utc)
    ):
        try:
            recover_external_action(item["conversation_id"], item["household_id"])
        except Exception as exc:
            logger.warning("External action recovery failed (%s).", type(exc).__name__)


async def run_external_action_worker() -> None:
    while True:
        try:
            await asyncio.to_thread(recover_due_external_actions)
        except Exception as exc:
            logger.warning(
                "External action recovery scan failed (%s).", type(exc).__name__
            )
        await asyncio.sleep(10)
