"""
Which page the person was looking at when they asked the AI for something, said to the
model. Each one only says what this person can already see and change.
"""

from uuid import UUID

from src.ai.capture import office_of
from src.exceptions.errors import Forbidden, NotFound
from src.services import business, companies, forms
from src.services.access import Member
from src.utils.enums import Role

_HEX = "[0-9a-f]"
_ID = rf"{_HEX}{{8}}(-{_HEX}{{4}}){{3}}-{_HEX}{{12}}"
ABOUT = (
    rf"^((services|expenses|partners|forms)/{_ID}"
    r"|services|expenses|partners|categories|vocabulary|company|team|history)$"
)

ONE = "Estou com este registro aberto ({module}), e o pedido é só sobre ele:\n{whole}"
GONE = "Esta conversa começou em um registro que não existe mais ou que não posso ver."
NEW = ("service", "expense", "partner", "form")
WHERE = rf"^({ABOUT[1:-1]}|new/({'|'.join(NEW)}))$"
"""Where a conversation can begin: also in what is being filled in"""


def is_about_one(about: str) -> bool:
    """Or about the settings. In a list, a photo can be of something new."""
    return about not in ("", "services", "expenses", "partners")


PAGES = {
    "services": "Estou na lista de serviços. O pedido é sobre serviços.",
    "expenses": "Estou na lista de despesas. O pedido é sobre despesas.",
    "partners": "Estou na lista de pagadores. O pedido é sobre pagadores e os preços "
    "combinados com eles.",
    "categories": "Estou nas categorias de despesa: {known}. O pedido é sobre elas.",
    "vocabulary": "Estou no vocabulário da empresa, que explica como ela escreve. Ele "
    "está assim:\n{known}\nO pedido é só sobre ele. O que é novo é uma linha a mais.",
    "company": "Estou nos dados da empresa:\n{known}\nO pedido é só sobre eles.",
    "team": "Estou na equipe da empresa. O pedido é sobre quem tem acesso a ela.",
    "history": "Estou no histórico da empresa. O pedido pode ser para restaurar algo "
    "que foi excluído, ou uma pergunta sobre o que mudou.",
}
FOR_ADMINS = ("categories", "vocabulary", "company", "history")


def _require_admin(member: Member) -> None:
    if member.role is not Role.ADMIN:
        raise Forbidden()


async def what_is_open(member: Member, about: str) -> str:
    module, _, own = about.partition("/")
    if own:
        return ONE.format(module=module, whole=await _one(member, module, UUID(own)))
    if module in FOR_ADMINS:
        _require_admin(member)
    if module in ("partners", "team"):
        member.require_everything()
    known = ""
    if module == "company":
        known = (await companies.current(member)).model_dump_json()
    elif module in ("categories", "vocabulary"):
        office = await office_of(member)
        known = (
            ", ".join(one.label for one in office.categories)
            if module == "categories"
            else office.vocabulary or "(vazio)"
        )
    # Not `format`, as what the company wrote can have braces
    return PAGES[module].replace("{known}", known)


async def _one(member: Member, module: str, own: UUID) -> str:
    if module == "services":
        found = await business.service(member, own)
    elif module == "expenses":
        found = await business.expense(member, own)
    else:
        return await _of_the_company(member, module, own)
    if not found.can_edit:
        raise Forbidden()
    return found.model_dump_json(exclude={"lines", "shared_with"})


async def _of_the_company(member: Member, module: str, own: UUID) -> str:
    if module == "partners":
        member.require_everything()
        all_of_them = await business.partners(member)
    else:
        _require_admin(member)
        all_of_them = await forms.forms(member)
    found = next((one for one in all_of_them if one.id == own), None)
    if not found:
        raise NotFound()
    return found.model_dump_json()
