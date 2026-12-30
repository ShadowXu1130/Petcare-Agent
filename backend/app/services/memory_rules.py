"""Normalize supported preferences and explicit changes without inferring business facts."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class MemoryMeaning:
    topic: str | None = None
    value: str | None = None
    dependency: str | None = None


def classify_memory(content: str) -> MemoryMeaning:
    value = content.casefold().strip().rstrip("。.!！")
    value = re.sub(r"^(?:请)?(?:记住|remember)\s*[:：]\s*", "", value)
    if language := re.fullmatch(
        r"(?:请)?(?:用|使用)(中文|英文|英语|法语|日语)(?:回复|回答)", value
    ):
        return MemoryMeaning(
            "response-language", {"英文": "英语"}.get(language[1], language[1])
        )
    if length := re.fullmatch(r"(?:请)?(?:回答|回复)(简洁|详细)(?:一点|一些)?", value):
        return MemoryMeaning("response-length", length[1])
    if zone := re.fullmatch(
        r"(?:我的)?时区(?:是|为)\s*([a-z_+-]+(?:/[a-z_+-]+)+)", value
    ):
        return MemoryMeaning("timezone", zone[1])
    if re.fullmatch(
        r"(?:我)?(?:已经|已)?(?:入职了?|开始新工作了?)|i (?:started|have started) a new job",
        value,
    ):
        return MemoryMeaning("employment", "employed")
    departure = (
        r"(?:我)?(?:已经|刚刚|已)?(?:从.{1,40})?(?:离职了?|辞职了?)"
        r"|i\s+(?:(?:have|recently)\s+)*(?:quit|left)(?:\s+(?:my|the))?\s+(?:\w+\s+){0,2}(?:job|work|company)"
    )
    if re.fullmatch(departure, value):
        return MemoryMeaning("employment", "left")
    chinese = re.fullmatch(r"(.{1,55}?)(不喜欢|喜欢|偏好)(.{1,100})", value)
    english = re.fullmatch(
        r"([a-z][\w -]{0,50}?) (does not like|doesn't like|dislikes|likes|prefers) (.{1,100})",
        value,
    )
    if match := chinese or english:
        subject, preference, target = match.groups()
        dependency = (
            "employment"
            if re.search(
                r"(?:公司|办公室|单位)附近|near (?:my |the )?(?:office|workplace)",
                target,
            )
            else None
        )
        target = re.sub(r"\s+", " ", target.strip())
        subject = re.sub(r"\s+", " ", subject.strip())
        polarity = (
            "negative"
            if preference in {"不喜欢", "does not like", "doesn't like", "dislikes"}
            else "positive"
        )
        return MemoryMeaning(f"preference:{subject}:{target}", polarity, dependency)
    if re.search(
        r"(?:公司|办公室|单位)(?:附近|周边)|office (?:lunch|nearby)|near (?:my |the )?(?:office|workplace)",
        value,
    ):
        return MemoryMeaning(dependency="employment")
    return MemoryMeaning()
