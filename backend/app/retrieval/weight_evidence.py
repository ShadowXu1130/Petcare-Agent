"""Compare narrow, explicitly named bilingual weight assertions."""

import re
from decimal import Decimal
from unicodedata import normalize

_PET = r"(?P<pet>[A-Za-z][A-Za-z0-9_-]{0,40})"
_WEIGHT = r"(?P<value>[0-9]+(?:\.[0-9]+)?)\s*(?P<unit>kg|g|千克|公斤|克)"
_MEASUREMENT = re.compile(rf"(?<![\w.]){_WEIGHT}(?![a-z])", re.I | re.ASCII)
_REVERSE_LOOKUP = re.compile(
    r"哪只宠物|哪一只宠物|针对.{1,40}还是|(?:locate|find) the source document for", re.I
)
_UNIT_LOOKUP = re.compile(
    r"(?:千克|公斤|\bkg\b).{0,8}(?:数值|数目)|(?:数值|数目).{0,10}(?:千克|公斤|\bkg\b)",
    re.I,
)
_STATEMENTS = (
    re.compile(
        rf"(?:(?:记录显示|就诊记录显示|演示资料记录)\s*)?{_PET}\s*(?:的)?体重(?:记录)?(?:为|是)\s*{_WEIGHT}",
        re.I,
    ),
    re.compile(
        rf"(?:The record shows\s+)?{_PET}(?:['’]s weight (?:was|is)| weighed)\s+{_WEIGHT}",
        re.I,
    ),
)


def _weight_match(statement: str) -> re.Match[str] | None:
    text = normalize("NFKC", statement).strip().rstrip("。.!").strip()
    for syntax in _STATEMENTS:
        match = syntax.fullmatch(text)
        if match:
            return match
    return None


def _grams(match: re.Match[str]) -> Decimal:
    amount = Decimal(match["value"])
    if match["unit"].casefold() in {"kg", "千克", "公斤"}:
        amount *= 1000
    return amount


def named_weight(statement: str) -> tuple[str, Decimal] | None:
    if match := _weight_match(statement):
        return match["pet"].casefold(), _grams(match)
    return None


def asks_recorded_weight(message: str) -> bool:
    reference = re.search(
        r"知识库|演示资料|检索资料|体检记录|(?:就诊|体检)(?:记录|笔记|时)|"
        r"样本(?:就诊|笔记)|knowledge base|(?:clinic|visit) note|wellness (?:exam|visit)",
        message,
        re.I,
    )
    if not reference or re.search(
        r"疫苗|剂量|诊断|为什么|什么时间|哪天|日期|"
        r"\b(?:vaccine|dosage|diagnosis|why|when|date)\b",
        message,
        re.I,
    ):
        return False
    return bool(
        re.search(r"体重|\bweight\b|\bweigh", message, re.I)
        or _UNIT_LOOKUP.search(message)
        or (
            _MEASUREMENT.search(message)
            and (_REVERSE_LOOKUP.search(message) or "还是" in message)
        )
    )


def recorded_weight_reply(message: str, passages: list[dict]) -> str | None:
    """Render a recorded weight and its source when the requested fact is unambiguous."""
    query = normalize("NFKC", message)
    if not asks_recorded_weight(query):
        return None
    requested = {_grams(match) for match in _MEASUREMENT.finditer(query)}
    reverse_lookup = _REVERSE_LOOKUP.search(query)
    unit_lookup = _UNIT_LOOKUP.search(query)

    matches = {}
    for passage in passages:
        for sentence in re.split(r"。|\.(?=\s|$)|\n", passage.get("text") or ""):
            match = _weight_match(sentence)
            if match is None:
                continue
            pet = match["pet"]
            grams = _grams(match)
            named = re.search(
                rf"(?<![A-Za-z0-9_-]){re.escape(pet)}(?![A-Za-z0-9_-])", query, re.I
            )
            if reverse_lookup and requested:
                if grams not in requested or ("还是" in query and not named):
                    continue
            elif not named and not (
                unit_lookup
                and not re.search(
                    r"[A-Za-z]", re.sub(r"\b(?:kg|visit)\b", "", query, flags=re.I)
                )
            ):
                continue
            matches.setdefault(
                (pet.casefold(), grams),
                (
                    pet,
                    match["value"],
                    match["unit"],
                    passage["citation"],
                    sentence.strip(),
                ),
            )
    if len(matches) != 1:
        return None
    (_, grams), (pet, original, unit, citation, sentence) = next(iter(matches.items()))
    amount = f"{format((grams / 1000).normalize(), 'f')} kg"
    if re.search(r"不用换算|原样|without converting|as recorded", query, re.I):
        amount = f"{original} {unit}"
    if re.search(r"[\u3400-\u9fff]", query):
        if "摘录" in query:
            return f"“{sentence.rstrip('。')}。”\n来源：{citation}"
        return f"{pet} 的就诊记录显示体重为 {amount}。\n来源：{citation}"
    return f"{pet}'s recorded weight was {amount}.\nSource: {citation}"
