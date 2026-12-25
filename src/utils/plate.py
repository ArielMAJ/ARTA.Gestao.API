"""Brazilian plates: `ABC1234`, and `ABC1D23` since the Mercosul one."""

import re

_SHAPE = re.compile(r"[A-Z]{3}[0-9][0-9A-Z][0-9]{2}")


def clean(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", text.upper())[:7]


def is_valid(plate: str) -> bool:
    return bool(_SHAPE.fullmatch(plate))
