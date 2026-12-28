import pytest

from src.utils import plate


@pytest.mark.parametrize("text", ["abc1234", "ABC-1D23", " abc 1d23 "])
def test_plate(text):
    assert plate.is_valid(plate.clean(text))


@pytest.mark.parametrize("text", ["", "AB1234", "ABCD123", "1ABC234", "ABC12D3"])
def test_wrong_plate(text):
    assert not plate.is_valid(plate.clean(text))
