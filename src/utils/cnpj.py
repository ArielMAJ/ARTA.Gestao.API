"""
The number of a Brazilian company. Since July 2026 the first twelve can also be letters,
and each character is worth its ASCII code minus 48, which for digits is the digit.
"""

import re

_SHAPE = re.compile(r"[0-9A-Z]{12}[0-9]{2}")
_WEIGHTS = (6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)


def _check_digit(characters: str) -> str:
    weights = _WEIGHTS[-len(characters) :]
    total = sum(
        (ord(character) - 48) * weight
        for character, weight in zip(characters, weights, strict=True)
    )
    rest = total % 11
    return "0" if rest < 2 else str(11 - rest)


def clean(text: str) -> str:
    return re.sub(r"[.\-/\s]", "", text).upper()


def is_valid(cnpj: str) -> bool:
    if not _SHAPE.fullmatch(cnpj) or len(set(cnpj)) == 1:
        return False
    first = _check_digit(cnpj[:12])
    return cnpj[12:] == first + _check_digit(cnpj[:12] + first)
