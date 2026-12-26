"""The evaluations need a model. Their own code doesn't, and has to be right too."""

import json

from evals.run import FORMS, load, run
from src.ai import models
from src.ai.models import Reply


def answer(case):
    """What a perfect model would say."""
    records = []
    for one in case["expected"]:
        category = one.get("category")
        records.append(
            {
                "kind": one["kind"],
                "form": one.get("form", FORMS[0].name),
                "date": one["date"],
                "status": one.get("status", "done"),
                "partner": "Seguros Norte" if one.get("partner") else "",
                "category": category[0] if isinstance(category, list) else category,
                "written_total": 1084
                if "problems" in one
                else float(one["total"])
                if "total" in one
                else None,
                "extras": [
                    {"name": "x", "amount": float(amount)}
                    for amount in one.get("extras", [])
                ],
                **{f"f_{key}": value for key, value in one.get("values", {}).items()},
            }
        )
    return json.dumps({"records": records})


def pretend(monkeypatch, change=lambda text: text):
    cases = {case["text"]: case for case in load(private=False)}

    async def generate(system, messages, **_):
        text = change(answer(cases[messages[0].text]))
        return Reply(text, (), "pretend", 10, 10, 0.001, milliseconds=100)

    monkeypatch.setattr(models, "generate", generate)


async def test_a_perfect_reading_has_no_mistakes(monkeypatch):
    pretend(monkeypatch)
    score, spent = await run(load(private=False), "text")
    assert score.mistakes == []
    # The note whose sum is wrong on purpose, and the one with only a price
    assert spent.second_looks == 2


async def test_a_misread_digit_is_found_and_has_a_warning(monkeypatch):
    pretend(monkeypatch, lambda text: text.replace('"f_km": "340"', '"f_km": "310"'))
    score, _ = await run(load(private=False), "text")
    assert score.right["km"] == score.all["km"] - 2
    assert score.unnoticed == 0
