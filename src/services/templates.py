# ruff: noqa: E501
"""
How a company begins. The first one is what a towing and taxi company of Bahia writes in
its notebook, and it is only a suggestion: everything can be changed afterwards.
"""

from dataclasses import dataclass, field

from src.schemas.forms import Category, FormIn


def _field(key: str, label: str, type: str = "text", **more) -> dict:
    return {"key": key, "label": label, "type": type, **more}


_WHO = [
    _field(
        "protocol",
        "Protocolo",
        in_list=True,
        help="Número do atendimento informado pela assistência",
    ),
    _field("authorization", "ME", help="Número da autorização do serviço"),
    _field("customer_name", "Cliente", in_list=True),
    _field("customer_phone", "Contato", "phone"),
]
_VEHICLE = [
    _field("vehicle_model", "Veículo", in_list=True, help="Marca e modelo"),
    _field("vehicle_plate", "Placa", "plate", in_list=True),
    _field("vehicle_color", "Cor"),
]
_TRIP = [
    _field("origin", "Origem", "place", in_list=True),
    _field("destination", "Destino", "place", in_list=True),
    _field(
        "km",
        "Km rodado",
        "number",
        unit="km",
        help="Quilometragem em estrada pavimentada",
    ),
    _field(
        "dirt_km",
        "Km de terra",
        "number",
        unit="km",
        help="Quilometragem em estrada não pavimentada",
    ),
]
_PRICES = [
    _field("exit_fee", "Valor da saída", "money", from_partner=True),
    _field(
        "included_km",
        "Km incluídos na saída",
        "number",
        unit="km",
        default="40",
        from_partner=True,
    ),
    _field("km_rate", "Valor do km", "money", from_partner=True),
    _field("dirt_km_rate", "Valor do km de terra", "money", from_partner=True),
]
_HOURS = [
    _field(
        "worked_hours",
        "Horas trabalhadas",
        "number",
        unit="h",
        help="Horas de trabalho no local. Sigla: HT",
    ),
    _field("worked_hour_rate", "Valor da hora trabalhada", "money", from_partner=True),
    _field(
        "idle_hours",
        "Horas paradas",
        "number",
        unit="h",
        help="Horas de espera. Sigla: HP",
    ),
    _field("idle_hour_rate", "Valor da hora parada", "money", from_partner=True),
]
_EXIT_AND_KM = [
    {"kind": "fixed", "label": "Saída", "amount": "exit_fee"},
    {
        "kind": "per_unit",
        "label": "Km excedente",
        "quantity": "km",
        "rate": "km_rate",
        "included": "included_km",
    },
    {
        "kind": "per_unit",
        "label": "Km de terra",
        "quantity": "dirt_km",
        "rate": "dirt_km_rate",
    },
]
_HOUR_LINES = [
    {
        "kind": "per_unit",
        "label": "Hora trabalhada",
        "quantity": "worked_hours",
        "rate": "worked_hour_rate",
    },
    {
        "kind": "per_unit",
        "label": "Hora parada",
        "quantity": "idle_hours",
        "rate": "idle_hour_rate",
    },
]

TOWING_WORDS = """\
- Em "200,00 x 3,50" o primeiro número é a saída e o segundo é o valor do km.
- Quem paga costuma ser uma assistência, seguradora ou locadora. "Serviço particular" é \
pago pelo próprio cliente.
- O número grande ao lado de quem paga é o protocolo. ME é o número da autorização. Um \
protocolo pode ter vários ME, e cada ME com valor próprio é um serviço separado, com o \
mesmo protocolo, veículo e trajeto.
- HT é hora trabalhada, e HP é hora parada. "1HP" é uma hora parada.
- Patins, carga e resgate são do tipo Socorro e resgate quando têm um ME só deles. Sem \
ME próprio, são um adicional do serviço.
- Km de terra é o rodado em estrada de chão, com outro preço. Fica separado do km rodado, \
e não entra nos km incluídos na saída.
- "Desl." é deslocamento, com o mesmo preço do km da viagem. O km rodado é a soma dos dois.
- Algumas seguradoras dão uma senha para cada item, que vem depois de um traço: em \
"Saída – 55", "Km – 23 – 171km" e "Desl. 195km – 48", as senhas são 55, 23 e 48. Elas \
não são valores nem km, e vão para as observações, como "Senha da saída: 55".
- "File" com um número é só a referência de um comentário no sistema da assistência. Não \
é valor, km nem protocolo, e não precisa ir para lugar nenhum, nem para as observações.
- "Base" é o pátio da empresa. SAJ é Santo Antônio de Jesus, SSA é Salvador e FSA é Feira \
de Santana. "p/" é para, e uma seta também.
- "Retorno" é quando o caminhão aproveita a volta de outro serviço. "Pacote" é um valor \
fechado."""


@dataclass(frozen=True)
class Template:
    forms: list[FormIn]
    vocabulary: str = ""
    categories: list[Category] = field(default_factory=list)


def _categories(*pairs: tuple[str, str]) -> list[Category]:
    return [Category(key=key, label=label) for key, label in pairs]


_COMMON = (
    ("salary", "Salários"),
    ("food", "Alimentação"),
    ("accounting", "Contabilidade"),
    ("taxes", "Impostos"),
    ("outsourced", "Serviços terceirizados"),
    ("rent", "Aluguel"),
    ("water", "Água"),
    ("electricity", "Luz"),
    ("internet", "Internet"),
    ("other", "Outros"),
)

TEMPLATES = {
    "towing": Template(
        forms=[
            FormIn(
                name="Guincho",
                icon="truck",
                fields=[*_WHO, *_VEHICLE, *_TRIP, *_PRICES, *_HOURS],
                lines=[*_EXIT_AND_KM, *_HOUR_LINES],
            ),
            FormIn(
                name="Táxi",
                icon="navigation",
                fields=[
                    *_WHO,
                    _field("passengers", "Passageiros", "number"),
                    *_VEHICLE,
                    *_TRIP,
                    *_PRICES,
                    *_HOURS[2:],
                ],
                lines=[*_EXIT_AND_KM, _HOUR_LINES[1]],
            ),
            FormIn(
                name="Socorro e resgate",
                icon="life-buoy",
                fields=[
                    *_WHO,
                    *_VEHICLE,
                    _field(
                        "what",
                        "O que foi feito",
                        help="Natureza do atendimento, como patins, resgate, bateria, pneu ou pane seca",
                    ),
                    *_TRIP,
                    *_PRICES,
                    *_HOURS,
                ],
                lines=[*_EXIT_AND_KM, *_HOUR_LINES],
            ),
        ],
        vocabulary=TOWING_WORDS,
        categories=_categories(
            ("fuel", "Combustível"),
            ("parts", "Peças"),
            ("workshop", "Oficina"),
            ("toll", "Pedágio"),
            ("insurance", "Seguro"),
            *_COMMON,
        ),
    ),
    "general": Template(
        forms=[
            FormIn(
                name="Serviço",
                icon="tool",
                fields=[
                    _field("customer_name", "Cliente", in_list=True),
                    _field("customer_phone", "Contato", "phone"),
                    _field("address", "Endereço", "place", in_list=True),
                    _field("what", "O que foi feito", "long_text"),
                    _field("visit_fee", "Valor da visita", "money", from_partner=True),
                    _field("worked_hours", "Horas", "number", unit="h"),
                    _field(
                        "worked_hour_rate", "Valor da hora", "money", from_partner=True
                    ),
                    _field("materials", "Materiais", "money"),
                ],
                lines=[
                    {"kind": "fixed", "label": "Visita", "amount": "visit_fee"},
                    {**_HOUR_LINES[0], "label": "Horas"},
                    {"kind": "fixed", "label": "Materiais", "amount": "materials"},
                ],
            )
        ],
        categories=_categories(
            ("materials", "Materiais"), ("fuel", "Combustível"), *_COMMON
        ),
    ),
}
