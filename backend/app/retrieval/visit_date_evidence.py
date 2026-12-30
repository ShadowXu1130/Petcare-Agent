"""Verify explicitly dated clinic visits across Chinese and English."""

import re
from datetime import date
from unicodedata import normalize

_PET = r"(?P<pet>[a-z][a-z0-9_-]{0,40})"
_ISO = r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})"
_CHINESE_DATE = (
    r"(?P<year>[0-9]{4})年\s*(?P<month>[0-9]{1,2})月\s*(?P<day>[0-9]{1,2})日"
)
_FORMS = (
    re.compile(rf"{_PET}\s+visited (?:the clinic|the vet) on {_ISO}", re.I),
    re.compile(rf"{_PET}\s*于\s*{_CHINESE_DATE}\s*就诊", re.I),
    re.compile(rf"{_PET}\s*于\s*{_ISO}\s*就诊", re.I),
)


def named_visit_date(statement: str) -> tuple[str, date | None] | None:
    text = normalize("NFKC", statement).strip().rstrip("。.!").strip()
    for form in _FORMS:
        if match := form.fullmatch(text):
            try:
                observed = date(
                    int(match["year"]), int(match["month"]), int(match["day"])
                )
            except ValueError:
                observed = None
            return match["pet"].casefold(), observed
    return None


_ROUTINE = r"routine (?:wellness visit|checkup)|(?:例行|常规)(?:体检|(?:健康)?检查)"
_EMERGENCY = r"emergency (?:visit|consultation)|(?:急诊|紧急就诊)"
_VISIT_CATEGORY = re.compile(
    rf"(?P<routine>{_ROUTINE})|(?P<emergency>{_EMERGENCY})", re.I
)
_NEGATED_VISIT_CATEGORY = re.compile(
    rf"(?:not (?:a |an )?|并非|不是)\s*(?:{_ROUTINE}|{_EMERGENCY})", re.I
)


def asks_recorded_visit_category(query: str) -> bool:
    return bool(
        re.search(
            rf"{_ROUTINE}|{_EMERGENCY}|"
            r"\bemergency\b|(?:就诊|检查).{0,12}(?:类型|性质)|什么类型的就诊|"
            r"什么就诊|(?:type|kind) of visit",
            query,
            re.I,
        )
    ) and not re.search(
        r"剂量|用药|疫苗|诊断|手术|哪天|日期|体重|地址|挂号费|"
        r"\b(?:dose|vaccine|diagnosis|surgery|weight|date|fee|address)\b",
        query,
        re.I,
    )


def recorded_visit_category_reply(query: str, passages: list[dict]) -> str | None:
    """Render a documented visit category from an explicit, attributable statement."""
    if not asks_recorded_visit_category(query):
        return None
    generic_note = (
        re.search(r"知识库|样本笔记", query)
        and not re.search(r"[A-Za-z]", re.sub(r"\bvisit\b", "", query, flags=re.I))
    ) or re.fullmatch(
        rf"(?:was|is) the (?:knowledge base )?clinic note (?:a |an )?"
        rf"(?:{_ROUTINE}|{_EMERGENCY}|emergency)"
        rf"(?: or (?:a |an )?(?:{_ROUTINE}|{_EMERGENCY}|emergency))?\??",
        query.strip(),
        re.I,
    )
    candidates = set()
    for passage in passages:
        citation = passage["citation"]
        titled = re.match(
            rf"{_PET}\s+(?:sample\s+)?(?:clinic|visit) note\b", citation, re.I
        )
        if titled is None or not (
            generic_note
            or re.search(
                rf"(?<![\w-]){re.escape(titled['pet'])}(?![\w-])",
                query,
                re.I | re.ASCII,
            )
        ):
            continue
        for sentence in re.split(
            r"[。！？\n]|[.!?](?=\s|$)", passage.get("text") or ""
        ):
            sentence = normalize("NFKC", sentence).strip()
            if _NEGATED_VISIT_CATEGORY.fullmatch(sentence):
                return None
            match = _VISIT_CATEGORY.fullmatch(sentence)
            if match:
                candidates.add((match.lastgroup, citation))
    if len(candidates) != 1:
        return None
    category, citation = next(iter(candidates))
    if re.search(r"[\u3400-\u9fff]", query):
        label = "例行健康检查" if category == "routine" else "急诊"
        return f"就诊记录注明这是一次{label}。\n来源：{citation}"
    label = (
        "a routine wellness visit" if category == "routine" else "an emergency visit"
    )
    return f"The clinic note describes {label}.\nSource: {citation}"
