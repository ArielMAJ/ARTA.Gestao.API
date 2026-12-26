"""
How well a model reads the notebook, before changing the model or the prompt.

    uv run python -m evals.run                     # typed notes
    uv run python -m evals.run --as image          # the same notes, as a photo
    uv run python -m evals.run --private           # your own photos (see the README)
    uv run python -m evals.run --model google/gemini-3.8-pro --min 0.95

It uses the same code of the app, without the database, and spends credits of the AI.
"""

import argparse
import asyncio
import json
import random
import statistics
import sys
from dataclasses import dataclass, field
from datetime import date
from io import BytesIO
from pathlib import Path
from uuid import UUID

from evals.score import Score, compare
from src.ai import models
from src.ai.capture import Office, read, recognize
from src.exceptions.errors import ApiError
from src.schemas.business import PartnerOut
from src.schemas.forms import FormOut
from src.services.templates import TEMPLATES

HERE = Path(__file__).parent
TODAY = date(2026, 12, 25)
_TOWING = TEMPLATES["towing"]
FORMS = [
    FormOut(id=UUID(int=index), **form.model_dump())
    for index, form in enumerate(_TOWING.forms, 1)
]
OFFICE = Office(
    company="Guincho Exemplo",
    forms=FORMS,
    categories=_TOWING.categories,
    vocabulary=_TOWING.vocabulary,
    partners=[
        PartnerOut(
            id=UUID(int=99),
            name="Seguros Norte",
            contact="",
            notes="",
            rates={},
            archived_at=None,
        )
    ],
)


def as_photo(text: str, seed: int = 0) -> bytes:
    """A page of a notebook, a little crooked, with the note in handwriting."""
    from PIL import Image, ImageDraw, ImageFont

    chance = random.Random(seed)  # noqa: S311
    lines = text.split("\n")
    font = ImageFont.truetype(HERE / "handwriting.ttf", 54)
    page = Image.new("RGB", (1000, 140 + 72 * len(lines)), "#f7f5ee")
    pen = ImageDraw.Draw(page)
    for y in range(110, page.height, 72):
        pen.line((0, y, page.width, y), fill="#b8cbe0", width=2)
    for index, line in enumerate(lines):
        spot = 60 + chance.randint(-8, 12), 52 + 72 * index + chance.randint(-5, 5)
        pen.text(spot, line, font=font, fill="#1c3a8c")
    page = page.rotate(chance.uniform(-2.5, 2.5), expand=True, fillcolor="#8a7a68")
    file = BytesIO()
    page.save(file, "JPEG", quality=80)
    return file.getvalue()


@dataclass
class Spent:
    cost: float = 0
    tokens: int = 0
    times: list[int] = field(default_factory=list)
    second_looks: int = 0
    failures: int = 0
    models: set[str] = field(default_factory=set)


def load(private: bool) -> list[dict]:
    if not private:
        return json.loads((HERE / "cases.json").read_text())
    return json.loads((HERE / "private" / "cases.json").read_text())


async def check(case: dict, kind: str, ask, score: Score, spent: Spent) -> None:
    files = []
    text = case.get("text", "")
    if "files" in case:
        files = [
            recognize((HERE / "private" / name).read_bytes()) for name in case["files"]
        ]
    elif kind == "image":
        files, text = [recognize(as_photo(text, len(case["id"])))], ""
    try:
        found = await read(ask, text, files, OFFICE, TODAY)
    except ApiError as error:
        spent.failures += 1
        score.add("records", False, f"{case['id']}: {error.code}", warned=True)
        return
    spent.second_looks += found.asked - 1
    before = len(score.mistakes)
    compare(score, case["expected"], found.drafts, FORMS)
    for index in range(before, len(score.mistakes)):
        score.mistakes[index] = f"{case['id']}, {score.mistakes[index]}"


async def run(cases: list[dict], kind: str, model: str = "") -> tuple[Score, Spent]:
    score, spent = Score(), Spent()

    async def ask(*args, **options) -> models.Reply:
        reply = await models.generate(*args, **options, model=model)
        spent.cost += reply.cost_usd
        spent.tokens += reply.output_tokens
        spent.times.append(reply.milliseconds)
        spent.models.add(reply.model)
        return reply

    for case in cases:
        if case.get("only", kind) == kind:
            await check(case, kind, ask, score, spent)
    return score, spent


def report(score: Score, spent: Spent, kind: str) -> str:
    seconds = sum(spent.times) / 1000
    rows = [
        f"## Reading of {kind}s with {', '.join(sorted(spent.models)) or 'no model'}",
        "",
        "| What | Result |",
        "|---|---:|",
        f"| Fields read right | {score.share:.1%} |",
        f"| Wrong without a warning | {score.unnoticed} |",
        f"| Second looks | {spent.second_looks} |",
        f"| Failures | {spent.failures} |",
        f"| Cost | US$ {spent.cost:.4f} |",
        f"| Median time | {statistics.median(spent.times or [0]) / 1000:.1f} s |",
        f"| Tokens each second | {spent.tokens / seconds if seconds else 0:.0f} |",
        "",
        "| Field | Right |",
        "|---|---:|",
        *(
            f"| {name} | {score.right[name]}/{score.all[name]} |"
            for name in sorted(score.all, key=lambda n: score.right[n] / score.all[n])
        ),
    ]
    if score.mistakes:
        rows += ["", "Mistakes:", "", *(f"- {one}" for one in score.mistakes)]
    return "\n".join(rows)


def main() -> None:
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--as", dest="kind", choices=["text", "image"], default="text")
    options.add_argument("--private", action="store_true")
    options.add_argument("--model", default="")
    options.add_argument("--min", type=float, default=0, help="Fails below this share")
    chosen = options.parse_args()
    kind = "photo" if chosen.private else chosen.kind
    score, spent = asyncio.run(run(load(chosen.private), kind, chosen.model))
    print(report(score, spent, kind))
    sys.exit(score.share < chosen.min)


if __name__ == "__main__":
    main()
