"""Source eligibility and conservative checks for conflicting retrieved facts."""

import re
import unicodedata
from collections.abc import Iterable
from datetime import date
from urllib.parse import urlsplit

from backend.app.retrieval.search import tokenize

_AD = re.compile(
    r"\b(?:paid promotion|sponsored content|advertorial|affiliate links?)\b|商业推广|付费推广|广告赞助",
    re.I,
)
_AD_TYPES = {"ad", "advertisement", "sponsored", "affiliate"}
_CLINICAL = re.compile(
    r"\b(?:dosage|dose|prescribe|prescription|which medication|what treatment|diagnose)\b"
    r"|用药剂量|药物剂量|吃什么药|用什么药|怎么治疗|如何治疗|给.*开药|如何诊断",
    re.I,
)
_OFFICIAL_TYPES = {
    "official_guidance",
    "professional_source",
    "veterinary_institution",
    "clinical_guideline",
}
_CLAIM_NUMBER = re.compile(r"(?<![a-z0-9.])\d+(?:\.\d+)?(?:\s*(?:mg|ml|kg|g|%))?(?!\d)")
_NEGATION = re.compile(
    r"\b(?:not|never|cannot|can['’]t)\b|不得|不能|不可以|不可|不应|禁止|没有"
)
_DATE = re.compile(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}")
_HOUSEHOLD_REFERENCE = re.compile(
    r"(?:\b(?:home|household)\s+|家庭\s*)([0-9]+)(?![\d.]|\s*(?:kg|公斤))",
    re.I,
)
_STOP = {
    "the",
    "a",
    "an",
    "is",
    "of",
    "are",
    "in",
    "how",
    "many",
    "can",
    "does",
    "what",
}


def approved_reviews(value: str) -> dict[str, date]:
    reviews = {}
    for entry in filter(None, (item.strip() for item in value.split(","))):
        digest, separator, reviewed_at = entry.partition("@")
        if not separator or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Trusted document reviews must use sha256@YYYY-MM-DD")
        reviews[digest] = date.fromisoformat(reviewed_at)
    return reviews


def source_domain(url: str | None) -> str:
    if not isinstance(url, str):
        return ""
    try:
        return (urlsplit(url or "").hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def evidence_status(
    *,
    query: str,
    source_type: str,
    title: str = "",
    text: str = "",
    source_url: str | None = None,
    trust_level: str = "",
    verified_at: str | None = None,
    trusted_domains: Iterable[str] = (),
    document_digest: str | None = None,
    trusted_reviews: dict[str, date] | None = None,
    max_age_days: int = 730,
    today: date | None = None,
) -> tuple[str | None, int, float]:
    """Return rejection reason, authority tier and review-date freshness."""
    domain = source_domain(source_url)
    trusted = bool(domain) and any(
        domain == item or domain.endswith("." + item) for item in trusted_domains
    )
    approved = (trusted_reviews or {}).get(document_digest or "")
    authority = int(
        trusted
        and approved is not None
        and (
            source_type.casefold() in _OFFICIAL_TYPES
            or trust_level.casefold() in _OFFICIAL_TYPES
        )
    )
    current = today or date.today()
    try:
        reviewed = approved if authority else date.fromisoformat(verified_at or "")
        age = (current - reviewed).days
    except (TypeError, ValueError):
        age = -1
    freshness = 2 ** (-age / max_age_days) if 0 <= age <= max_age_days else 0.0
    if {source_type.casefold(), trust_level.casefold()} & _AD_TYPES or _AD.search(
        f"{title}\n{text[:1200]}"
    ):
        return "advertisement", authority, freshness
    if _CLINICAL.search(query) and not (authority and freshness):
        return "unverified_clinical_source", authority, freshness
    return None, authority, freshness


def has_query_anchor(query: str, passages: list[dict]) -> bool:
    """Reject same-language candidates with no topic words for explicit fact lookups."""
    if not re.search(
        r"\b(?:how many|how much|what colou?r|what time|when did)\b|多少|几点|什么颜色",
        query,
        re.I,
    ):
        return True
    query_terms = (
        set(tokenize(query))
        - _STOP
        - {
            "much",
            "what",
            "color",
            "colour",
            "time",
            "when",
            "did",
            "多少",
            "几点",
            "什么",
            "颜色",
        }
    )
    query_terms = {term for term in query_terms if len(term) > 1 and not term.isdigit()}
    text = " ".join(str(item.get("text") or "") for item in passages)
    query_is_chinese = bool(re.search(r"[\u3400-\u9fff]", query))
    source_is_chinese = bool(re.search(r"[\u3400-\u9fff]", text))
    if query_is_chinese != source_is_chinese or len(query_terms) < 2:
        return True
    return bool(query_terms & set(tokenize(text)))


def household_references(text: str) -> frozenset[str]:
    """Read explicit household labels for factual matching, separate from authorization."""
    return frozenset(_HOUSEHOLD_REFERENCE.findall(unicodedata.normalize("NFKC", text)))


def conflicting_citations(query: str, passages: list[dict]) -> list[str]:
    """Find comparable statements that differ in quantity or negation."""
    query_terms = set(tokenize(query)) - _STOP
    if not query_terms:
        return []
    statements: dict[str, dict[tuple, tuple[str, str]]] = {}
    for passage in passages:
        citation = passage.get("citation")
        source_id = passage.get("source_id") or citation
        text = passage.get("text")
        if not isinstance(citation, str) or not isinstance(text, str):
            continue
        normalized = unicodedata.normalize("NFKC", text).casefold()
        passage_scope = household_references(f"{citation}\n{normalized}")
        for sentence in re.split(r"[。！？;；\n]|[.!?]\s+", normalized):
            if len(query_terms & set(tokenize(sentence))) < min(2, len(query_terms)):
                continue
            # Keep dates in the comparison key so dated observations can coexist.
            dates = tuple(_DATE.findall(sentence))
            without_dates = _DATE.sub(" date-marker ", sentence)
            numbers = tuple(
                value.replace(" ", "") for value in _CLAIM_NUMBER.findall(without_dates)
            )
            negative = bool(_NEGATION.search(sentence))
            shape = _CLAIM_NUMBER.sub(
                " number-marker ", _NEGATION.sub("", without_dates)
            )
            scope = household_references(sentence) or passage_scope
            key = " ".join(re.findall(r"\w+|[%]", shape)) + "|" + "|".join(dates)
            if scope:
                key += "|household:" + ",".join(sorted(scope))
            if len(key) < 8:
                continue
            previous = statements.setdefault(key, {})
            for prior_value, (prior_source, prior_citation) in previous.items():
                if prior_source != source_id and prior_value != (numbers, negative):
                    return list(dict.fromkeys((prior_citation, citation)))
            previous.setdefault((numbers, negative), (str(source_id), citation))
    return []
