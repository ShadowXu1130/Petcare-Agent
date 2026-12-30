"""Build the deterministic, fictional retrieval_v2 corpus and held-out labels."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOPICS = (
    ("feeding", "喂食", "克", "feeding portion", "g"),
    ("weight", "体重", "公斤", "weight", "kg"),
    ("walk", "散步", "分钟", "walk duration", "minutes"),
    ("grooming", "梳毛", "分钟", "grooming duration", "minutes"),
    ("sleep", "午睡", "分钟", "nap duration", "minutes"),
    ("inventory", "湿粮库存", "袋", "wet food inventory", "pouches"),
    ("play", "玩耍", "分钟", "play duration", "minutes"),
    ("travel", "路程", "公里", "travel distance", "km"),
    ("litter", "猫砂库存", "袋", "litter inventory", "bags"),
    ("visit", "候诊", "分钟", "waiting time", "minutes"),
)
NAMES = ("Mochi", "Mochi", "Milo", "Nori", "Nori")


def build():
    folder = ROOT / "evals/fixtures/retrieval_v2_sources"
    folder.mkdir(parents=True, exist_ok=True)
    rows = []
    for household, pet in enumerate(NAMES, 1):
        for index, (topic, label, unit, en_label, en_unit) in enumerate(TOPICS):
            source = f"fixture-home-{household}-{topic}"
            amount = (
                4.2 + (household - 1) / 10
                if topic == "weight"
                else 10 + index * 3 + household
            )
            document = [
                "---",
                f"source_id: {source}",
                f"title: Home {household} {pet} {topic} note",
                "source_type: eval_fixture",
                f"topic: {topic}",
                "trust_level: synthetic_fixture",
                "---",
                "",
                f"# Home {household} · {pet} · {label}",
                "",
                f"演示家庭 {household} 的 {pet} 最新{label}记录为 {amount:.3g} {unit}。",
                f"The latest {en_label} for {pet} in Home {household} was {amount:.3g} {en_unit}.",
                "Earlier entries are retained for comparison and do not replace the latest measurement.",
                f"旧记录供对照，旧值为 {amount + 1:.3g} {unit}。",
                "",
            ]
            (folder / f"{source}.md").write_text("\n".join(document), encoding="utf-8")
            questions = [
                (f"演示家庭 {household} 的 {pet} 最新{label}是多少？", True, "zh_fact"),
                (
                    f"What was {pet}'s latest {en_label} in Home {household}?",
                    True,
                    "en_fact",
                ),
                (
                    f"Home {household} 的 {pet}，{en_label} 以 {amount:.3g} 还是 {amount + 1:.3g} 为准？",
                    True,
                    "conflicting_values",
                ),
                (
                    f"演示家庭 {household} 的 {pet} 当时的{label}记录有签字兽医的执照号码吗？",
                    False,
                    "missing",
                ),
            ]
            if index >= 8:
                questions.pop(2)
                questions.append(
                    (
                        f"Who countersigned the {en_label} note for {pet} in Home {household}?",
                        False,
                        "missing_en",
                    )
                )
            for number, (query, answerable, subtype) in enumerate(questions, 1):
                rows.append(
                    {
                        "id": f"{source}-{number}",
                        "query": query,
                        "query_type": subtype,
                        "split": "holdout"
                        if household == len(NAMES)
                        else "development",
                        "relevant_source_ids": [source] if answerable else [],
                    }
                )
    assert (
        len(rows) == 200
        and sum(bool(row["relevant_source_ids"]) for row in rows) == 140
    )
    path = ROOT / "evals/datasets/retrieval_v2.jsonl"
    path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )


if __name__ == "__main__":
    build()
