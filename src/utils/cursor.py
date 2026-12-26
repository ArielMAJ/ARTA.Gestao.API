"""
Where a list goes on, by the last one that was seen. A number of the ones that were
already seen would repeat or skip some when others are added or deleted meanwhile.
"""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import ColumnElement, literal, tuple_

from src.exceptions.errors import ApiError

LONGEST = 200


def make(*seen: object) -> str:
    text = " ".join(str(one).replace(" ", "T") for one in seen)
    return urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _read(text: str, kind: type) -> date | UUID:
    if kind is UUID:
        return UUID(text)
    found = kind.fromisoformat(text)
    # Without a time zone it would depend on where this runs
    return found.astimezone(UTC) if isinstance(found, datetime) else found


def after(columns: Sequence, text: str) -> list[ColumnElement[bool]]:
    """The rows that come after it, in a list from the newest by these columns."""
    try:
        parts = urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode().split(" ")
        seen = [
            literal(_read(part, column.type.python_type), column.type)
            for part, column in zip(parts, columns, strict=True)
        ]
    except (ValueError, OverflowError):
        raise ApiError(code="WRONG_INPUT", status=422) from None
    # The second one says the same, in a way that uses the index of the first column
    return [tuple_(*columns) < tuple_(*seen), columns[0] <= seen[0]]
