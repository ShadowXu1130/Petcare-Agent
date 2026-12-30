from fastapi import APIRouter

from backend.app.api.v1.routes.agent import router as agent_router
from backend.app.api.v1.routes.chat import router as chat_router
from backend.app.api.v1.routes.care_events import router as care_events_router
from backend.app.api.v1.routes.mcp_tools import router as mcp_tools_router
from backend.app.api.v1.routes.pets import router as pets_router
from backend.app.api.v1.routes.knowledge import router as knowledge_router
from backend.app.api.v1.routes.reminders import router as reminders_router
from backend.app.api.v1.routes.memories import router as memories_router

api_router = APIRouter()
api_router.include_router(agent_router, prefix="/agent", tags=["agent"])
api_router.include_router(chat_router, prefix="/chat", tags=["chat"])
api_router.include_router(pets_router, prefix="/pets", tags=["pets"])
api_router.include_router(
    care_events_router, prefix="/care-events", tags=["care events"]
)
api_router.include_router(reminders_router, prefix="/reminders", tags=["reminders"])
api_router.include_router(mcp_tools_router, prefix="/mcp", tags=["MCP tools"])
api_router.include_router(knowledge_router, prefix="/knowledge", tags=["knowledge"])
api_router.include_router(memories_router, prefix="/memories", tags=["memories"])
