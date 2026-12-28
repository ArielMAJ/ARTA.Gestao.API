"""
Who takes care of the platform can open the app as one of its users, from the
backoffice. ARTA.SSO gives them a login with a mark, and here is what it can do. To
look, everything that the user sees. To change, only the work of the company, and never
what gives access, costs money or speaks in the name of the person.
"""

from contextvars import ContextVar

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from src.database.engine import system
from src.database.models import Event, Membership, Person
from src.exceptions.errors import Forbidden
from src.schemas.visits import Visit

BY_SUPPORT = "by_support"
"""In the details of an event, so that the company knows that it wasn't the user"""

is_visit: ContextVar[bool] = ContextVar("is_visit", default=False)

_COMPANY = "/companies/{company_id}"
ONLY_LOOKS = {f"POST {_COMPANY}/price"}
"""What isn't a GET and changes nothing"""
CAN_CHANGE = {
    f"PUT {_COMPANY}",
    f"PUT {_COMPANY}/settings",
    f"POST {_COMPANY}/forms",
    f"PUT {_COMPANY}/forms/{{form_id}}",
    f"POST {_COMPANY}/forms/{{form_id}}/archive",
    f"POST {_COMPANY}/partners",
    f"PUT {_COMPANY}/partners/{{partner_id}}",
    f"POST {_COMPANY}/partners/{{partner_id}}/archive",
    f"POST {_COMPANY}/services",
    f"POST {_COMPANY}/services/mark-all",
    f"PUT {_COMPANY}/services/{{service_id}}",
    f"DELETE {_COMPANY}/services/{{service_id}}",
    f"PUT {_COMPANY}/services/{{service_id}}/status",
    f"POST {_COMPANY}/services/{{service_id}}/restore",
    f"POST {_COMPANY}/expenses",
    f"PUT {_COMPANY}/expenses/{{expense_id}}",
    f"DELETE {_COMPANY}/expenses/{{expense_id}}",
    f"POST {_COMPANY}/expenses/{{expense_id}}/restore",
    f"PUT {_COMPANY}/drafts/{{capture_id}}/settled",
    f"PUT {_COMPANY}/chats/{{chat_id}}",
    f"DELETE {_COMPANY}/chats/{{chat_id}}",
    f"POST {_COMPANY}/chats/{{chat_id}}/messages",
}
"""Written one by one: what is new stays closed until someone thinks about it"""
CLOSED = {
    # Reading it says to the team that the person saw the answer
    f"GET {_COMPANY}/support/tickets/{{ticket_id}}",
}


def require(visit: Visit, method: str, route: str) -> None:
    what = f"{method} {route}"
    if what in ONLY_LOOKS or (method in ("GET", "HEAD") and what not in CLOSED):
        return
    if not visit.can_change and what in CAN_CHANGE:
        raise Forbidden("This visit is only to look.", code="VISIT_ONLY_LOOKS")
    if what not in CAN_CHANGE:
        raise Forbidden("Only the user can do this.", code="ONLY_THE_USER")


async def begin(person_id: int, name: str, email: str, visit: Visit) -> None:
    """Each company of the person sees in its history that someone looked."""
    async with system() as db:
        # Someone who never opened the app. For the others it isn't a login
        await db.execute(
            insert(Person)
            .values(id=person_id, name=name, email=email)
            .on_conflict_do_nothing()
        )
        companies = await db.scalars(
            select(Membership.company_id).where(Membership.person_id == person_id)
        )
        db.add_all(
            Event(
                company_id=company_id,
                person_id=person_id,
                module="logins",
                action="visited",
                details={BY_SUPPORT: True, "can_change": visit.can_change},
            )
            for company_id in companies
        )
