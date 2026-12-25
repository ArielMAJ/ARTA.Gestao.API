import pytest

from src.utils import cnpj, plate


@pytest.mark.parametrize(
    "text",
    [
        "11.222.333/0001-81",
        "11222333000181",
        # With letters, the example of the tax office
        "12.ABC.345/01DE-35",
        "12abc34501de35",
    ],
)
def test_real_cnpj(text):
    assert cnpj.is_valid(cnpj.clean(text))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "11.222.333/0001-82",
        "00000000000000",
        "11111111111111",
        "1122233300018",
        "12ABC34501DE3A",
        "12ABC34501DE36",
        "112223330001811",
    ],
)
def test_wrong_cnpj(text):
    assert not cnpj.is_valid(cnpj.clean(text))


@pytest.mark.parametrize("text", ["abc1234", "ABC-1D23", " abc 1d23 "])
def test_plate(text):
    assert plate.is_valid(plate.clean(text))


@pytest.mark.parametrize("text", ["", "AB1234", "ABCD123", "1ABC234", "ABC12D3"])
def test_wrong_plate(text):
    assert not plate.is_valid(plate.clean(text))
