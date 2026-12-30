"""Short-lived projected tool results, scoped to the authenticated household."""

import hashlib
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from time import time
from uuid import uuid4

from backend.app.db import database
from backend.app.db.repositories.knowledge_repository import KnowledgeRepository
from backend.app.services.memory_privacy import forget_filter


TTL_SECONDS = 3600
MAX_BYTES = 512_000
MAX_PER_HOUSEHOLD = 24
_ID = re.compile(r"[0-9a-f]{32}")
_lock = Lock()


def _directory(household_id: str) -> Path:
    tenant = hashlib.sha256(household_id.encode()).hexdigest()
    return database.DATA_DIRECTORY / "tool-artifacts" / tenant


def save_tool_artifact(household_id: str, tool_name: str, result) -> str | None:
    payload = json.dumps(
        {"tool_name": tool_name, "result": result}, ensure_ascii=False, allow_nan=False
    ).encode()
    if len(payload) > MAX_BYTES:
        return None
    directory = _directory(household_id)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _lock:
        active = []
        for path in directory.glob("*.json"):
            try:
                if time() - path.stat().st_mtime >= TTL_SECONDS:
                    path.unlink(missing_ok=True)
                else:
                    active.append(path)
            except FileNotFoundError:
                continue
        if len(active) >= MAX_PER_HOUSEHOLD:
            return None
        artifact_id = uuid4().hex
        temporary = None
        try:
            with NamedTemporaryFile(dir=directory, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
            temporary.replace(directory / f"{artifact_id}.json")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    return artifact_id


def read_tool_artifact(household_id: str, artifact_id: str) -> dict | None:
    if not _ID.fullmatch(artifact_id):
        return None
    path = _directory(household_id) / f"{artifact_id}.json"
    try:
        if time() - path.stat().st_mtime >= TTL_SECONDS:
            path.unlink(missing_ok=True)
            return None
        with path.open("rb") as handle:
            payload = handle.read(MAX_BYTES + 1)
        artifact = json.loads(payload) if len(payload) <= MAX_BYTES else None
        if not isinstance(artifact, dict):
            return None
        if forget_filter(household_id, include_expired=True).matches_payload(artifact):
            return None
        if artifact.get("tool_name") in {"search_knowledge", "get_knowledge_source"}:
            result = artifact.get("result")
            if not isinstance(result, dict):
                return None
            if not KnowledgeRepository().evidence_is_current(
                household_id=household_id, passages=result.get("results", [])
            ):
                return None
        return artifact
    except (FileNotFoundError, ValueError):
        return None


def tool_artifact_ids(tool_results) -> list[str]:
    return list(
        dict.fromkeys(
            result["artifact_id"]
            for _, result in tool_results
            if isinstance(result, dict)
            and isinstance(result.get("artifact_id"), str)
            and _ID.fullmatch(result["artifact_id"])
        )
    )
