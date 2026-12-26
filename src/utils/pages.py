"""How every list is asked in parts."""

from typing import Annotated

from fastapi import Query

from src.utils import cursor

Offset = Annotated[int, Query(ge=0, le=1_000_000)]
After = Annotated[str, Query(max_length=cursor.LONGEST, pattern=r"^[A-Za-z0-9_-]*$")]
"""The `next` of the page before. It comes instead of `offset`"""
Limit = Annotated[int, Query(ge=1, le=100)]
