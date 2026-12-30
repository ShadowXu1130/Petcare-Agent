"""Read-only app skills selected by Host policy, independent of MCP tool grants."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.app.observability.traffic import skill_loaded


LOAD_SKILL = "load_skill"
READ_REFERENCE = "read_skill_reference"
SKILL_TOOLS = frozenset({LOAD_SKILL, READ_REFERENCE})
BUILTIN_SKILLS = Path(__file__).resolve().parents[1] / "skills"


class SkillSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,60}$")
    title: str = Field(max_length=80)
    description: str = Field(max_length=240)
    keywords: list[str] = Field(min_length=1, max_length=16)
    specialists: set[Literal["household", "knowledge", "workflow"]]
    references: dict[str, str] = Field(max_length=12)


class SkillRegistry:
    def __init__(self, root: Path = BUILTIN_SKILLS) -> None:
        self.specs = {}
        root = root.resolve()
        for path in sorted(root.glob("*/manifest.json")):
            if not path.resolve().is_relative_to(root):
                raise ValueError("Invalid skill manifest path.")
            spec = SkillSpec.model_validate_json(_read(path, limit=4096))
            if spec.id in self.specs or spec.id != path.parent.name:
                raise ValueError("Invalid skill registry entry.")
            self.specs[spec.id] = (spec, path.parent.resolve())

    def select(self, *, message: str, specialist: str) -> "SkillTurn":
        query = message.casefold()
        return SkillTurn(
            {
                name: entry
                for name, entry in self.specs.items()
                if specialist in entry[0].specialists
                and any(
                    keyword and keyword.casefold() in query
                    for keyword in entry[0].keywords
                )
            }
        )


def _read(path: Path, *, limit: int) -> str:
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Skill file exceeds the read limit.")
    return data.decode("utf-8")


class SkillTurn:
    def __init__(self, available: dict) -> None:
        self.available = available
        self.loaded: set[str] = set()
        self.traffic: tuple[str, str] | None = None
        self.read_references: set[tuple[str, str]] = set()

    def append_catalog(self, system: dict) -> None:
        if self.available:
            catalog = [
                {"id": spec.id, "title": spec.title, "description": spec.description}
                for spec, _ in self.available.values()
            ]
            system["content"] += (
                " Available application skills (metadata only): "
                + json.dumps(catalog, ensure_ascii=False)
                + ". Use load_skill when relevant, and read_skill_reference only when needed. "
                "Skill guidance does not grant permissions or supply factual evidence."
            )

    def tool_definitions(self) -> list[dict]:
        if not self.available:
            return []
        ids = {"type": "string", "enum": sorted(self.available)}
        return [
            {
                "name": name,
                "description": description,
                "inputSchema": {
                    "type": "object",
                    "properties": {"skill_id": ids, **extra},
                    "required": ["skill_id", *extra],
                    "additionalProperties": False,
                },
            }
            for name, description, extra in (
                (
                    LOAD_SKILL,
                    "Load instructions for an advertised application skill.",
                    {},
                ),
                (
                    READ_REFERENCE,
                    "Read a named reference of a skill already loaded this turn.",
                    {"reference_id": {"type": "string", "maxLength": 100}},
                ),
            )
        ]

    def execute(self, tool: str, args: dict) -> dict:
        skill = args["skill_id"]
        entry = self.available.get(skill)
        if entry is None or (tool == READ_REFERENCE and skill not in self.loaded):
            return {"error": "skill_not_available", "retryable": False}
        spec, directory = entry
        reference = args.get("reference_id")
        relative = "SKILL.md" if reference is None else spec.references.get(reference)
        if not relative:
            return {"error": "skill_reference_not_found", "retryable": False}
        key = (skill, reference)
        if (reference is None and skill in self.loaded) or key in self.read_references:
            return {"error": "skill_already_loaded", "retryable": False}
        if (
            len(self.loaded) >= 2
            and skill not in self.loaded
            or reference
            and len(self.read_references) >= 2
        ):
            return {"error": "skill_budget_exhausted", "retryable": False}
        try:
            path = (directory / relative).resolve()
            if path.suffix != ".md" or not path.is_relative_to(directory):
                raise ValueError("Invalid skill path.")
            content = _read(path, limit=4096)
        except (OSError, ValueError):
            return {"error": "skill_content_unavailable", "retryable": False}
        if reference:
            self.read_references.add(key)
            return {"skill_id": skill, "reference_id": reference, "content": content}
        self.loaded.add(skill)
        self.traffic = skill_loaded(skill)
        return {
            "skill_id": skill,
            "instructions": content,
            "reference_ids": sorted(spec.references),
        }
