from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, BeforeValidator, EmailStr, Field

from src.schemas.fields import Input, Output, text
from src.schemas.limits import Limits
from src.schemas.plans import Code, FromBrowser, PlanState
from src.schemas.visits import Visit
from src.utils.currencies import CURRENCIES
from src.utils.enums import Role


def _known_currency(value: str) -> str:
    if value not in CURRENCIES:
        raise ValueError("BAD_CURRENCY")
    return value


Email = Annotated[
    EmailStr,
    BeforeValidator(lambda v: v.strip().lower() if isinstance(v, str) else v),
    Field(max_length=255),
]
LinkToken = Annotated[str, Field(min_length=20, max_length=100)]


class LoginIn(Input):
    email: text(255, 1)
    password: Annotated[str, Field(min_length=1, max_length=128)]


class RegisterIn(Input):
    name: text(255, 3)
    email: Email
    password: Annotated[str, Field(min_length=8, max_length=128)]


class EmailIn(Input):
    email: Email


class TokenIn(Input):
    token: LinkToken


class NewPasswordIn(TokenIn):
    password: Annotated[str, Field(min_length=8, max_length=128)]


class TokenOut(Output):
    access_token: str
    expires_at: datetime
    is_email_sent: bool | None = None
    """Of a new account: false when the link to confirm it couldn't be sent"""


Provider = Literal["google", "apple", "github", "arta"]
"""Accounts of somewhere else that open the ones of here"""


class OpenLogin(Output):
    """One place where the account is open"""

    id: str
    device: str | None
    location: str | None
    started_at: int | None
    """In seconds, as the next one"""
    used_at: int
    is_this: bool


class LoginsToEnd(Input):
    this_too: bool = False


Signed = Annotated[dict[str, Any], Field(max_length=20)]
"""What the browser says after the face or the finger. ARTA.SSO checks all of it"""


class PasskeyIn(Input):
    passkey: Signed


class PasskeyOut(Output):
    """A device, or an account such as iCloud, that opens this one with a face"""

    id: int
    device: str | None
    """Where it was made. Empty when it was in another one, such as with a phone"""
    is_synced: bool
    """If it goes to the other devices of the person"""
    created_at: datetime
    used_at: datetime | None


Proof = Literal["passkey", "password", "email"]


class Confirmation(Output):
    """If the person showed who they are a moment ago, or how they can."""

    is_confirmed: bool
    ways: list[Proof]


class ConfirmationIn(Input):
    passkey: Signed | None = None
    password: Annotated[str | None, Field(min_length=1, max_length=128)] = None
    email_code: Annotated[str | None, Field(pattern=r"^[0-9]{1,20}$")] = None

    def is_one(self) -> bool:
        """Not a validator, as its error would have the password"""
        proofs = (self.passkey, self.password, self.email_code)
        return sum(proof is not None for proof in proofs) == 1


class ChangedPasswordIn(Input):
    password: Annotated[str, Field(min_length=8, max_length=128)]


class ArtaLogin(Output):
    authorize_url: str
    client_id: str


class LoginMethods(Output):
    """The types of login that are on."""

    password: bool
    google: ArtaLogin | None = None
    apple: ArtaLogin | None = None
    github: ArtaLogin | None = None
    arta: ArtaLogin | None = None
    """Where to send the person, in each one"""
    passkey: Literal["everyone", "some"] | None = None
    """Who can log in with a face or a finger, as the page doesn't know who is there"""
    registration: Literal["list", "nobody", "full"] | None = None
    """Who can't create an account now. Empty when everyone can"""


class ArtaCodeIn(Input):
    """What came back from the other account, and what only who began it has (PKCE)."""

    code: Annotated[str, Field(min_length=20, max_length=100)]
    verifier: Annotated[str, Field(pattern=r"^[A-Za-z0-9._~-]{43,128}$")]


class CodeIn(Input):
    code: LinkToken


class ArtaTicketIn(Input):
    ticket: Annotated[str, Field(min_length=20, max_length=100)]


class ArtaProofIn(ArtaTicketIn):
    """One way to show that the account that is here is of the same person."""

    password: Annotated[str | None, Field(min_length=1, max_length=128)] = None
    email_code: Annotated[str | None, Field(pattern=r"^[0-9]{1,20}$")] = None
    login: ArtaCodeIn | None = None
    """With another account, which already opens the one of here"""

    def is_one(self) -> bool:
        """Not a validator, as its error would have the password"""
        proofs = (self.password, self.email_code, self.login)
        return sum(proof is not None for proof in proofs) == 1


class ArtaAnswer(Output):
    """The login, or a ticket to send with a proof that the account here is theirs."""

    access_token: str | None = None
    expires_at: datetime | None = None
    missing: str | None = None
    ways: list[str] = []
    """How to prove it: `password`, `email`, or what already opens the account"""
    ticket: str | None = None
    email: str | None = None
    is_email_sent: bool | None = None


class ConnectedLogins(Output):
    """How the person can come back."""

    arta: bool
    providers: list[Provider]
    has_password: bool


class ProviderIn(Input):
    provider: Provider = "arta"


Color = Literal[
    *("blue", "sky", "teal", "green"),
    *("lime", "yellow", "amber", "orange"),
    *("brown", "red", "pink", "magenta"),
    *("purple", "indigo", "stone", "graphite"),
]
"""The app has the same ones, with what each one looks like"""


Currency = Annotated[str, Field(max_length=3), AfterValidator(_known_currency)]
Kind = Literal["personal", "company"]
KINDS: tuple[Kind, ...] = ("personal", "company")
"""Only changes the words and the plan that is suggested"""


class CompanyIn(FromBrowser):
    kind: Kind = "company"
    tax_id: text(40) = ""
    """Of any country, as it was written. It can be the same of another one"""
    name: text(120, 2)
    phone: text(30) = ""
    city: text(80) = ""
    color: Color = "blue"
    currency: Currency = "BRL"
    template: Literal["towing", "general"] = "towing"
    """What it begins with. Everything can be changed afterwards"""
    first_form: text(60) = ""
    """The one that stays when the plan allows fewer than the template has"""
    invite_code: Code | None = None
    """Of the company that invited this one"""
    with_plan: bool = False
    """The person knows that this one isn't free, and begins with a plan"""


class CompanyChange(Input):
    name: text(120, 2)
    phone: text(30) = ""
    city: text(80) = ""
    color: Color = "blue"
    currency: Currency | None = None
    """Empty to keep the one that it has"""


class CompanyDetails(CompanyChange):
    """With what the AI neither reads nor changes. Empty (null) keeps what it has."""

    kind: Kind | None = None
    tax_id: text(40) | None = None


class CompanyDeletion(Input):
    """Its name written again, so that nobody deletes it by accident."""

    name: text(120, 1)


class MyCompany(Output):
    id: UUID
    kind: str
    tax_id: str
    """Empty for who isn't an admin, as it can be the one of a person"""
    name: str
    phone: str
    city: str
    color: str
    currency: str
    role: Role
    suspended: bool
    needs_plan: bool = False
    """It isn't the free one of who created it"""
    plan_state: PlanState = "open"
    """Without a plan, one that isn't free is only to look"""


class MyInvitation(Output):
    id: UUID
    company_name: str
    role: Role
    invited_by: str


class Me(Output):
    id: int
    name: str
    email: str
    must_confirm_email: bool
    features: list[str]
    companies: list[MyCompany]
    invitations: list[MyInvitation]
    deleted_companies: list[MyCompany]
    """Of which this person is an admin, and can still bring back"""
    free_kinds: list[Kind]
    """What this person can still create without a plan"""
    visit: Visit | None = None
    """When it isn't the person, but who takes care of the platform"""
    limits: Limits
    """Of what is sent to the AI, for the app to stop before"""


class PersonOut(Output):
    id: int
    name: str
    email: str
    role: Role
    joined_at: datetime
    seen_at: datetime


class InvitationIn(Input):
    email: Email
    role: Literal[Role.ADMIN, Role.MANAGER, Role.STAFF]


class InvitationOut(Output):
    id: UUID
    email: str
    role: Role
    expires_at: datetime


class NewInvitation(InvitationOut):
    link: str
    """Only shown once. It works without emails, sent by WhatsApp for example"""
    emailed: bool


class TeamOut(Output):
    people: list[PersonOut]
    invitations: list[InvitationOut]


class RoleIn(Input):
    role: Literal[Role.ADMIN, Role.MANAGER, Role.STAFF]


class AdminCompany(Output):
    id: UUID
    kind: str
    tax_id: str
    cnpj: str
    """The old name of `tax_id`, until the backoffice uses the new one"""
    name: str
    currency: str
    people: int
    created_at: datetime
    suspended: bool
    ai_daily_limit: int | None
    credits: int | None = None
    """Left, with the free ones. Empty when ARTA.Credits doesn't answer"""
    plan: str | None = None
    """The id of the last answer of ARTA.Billing"""
    ai_calls: int
    ai_cost_usd: float


class PersonOfCompany(Output):
    id: int
    name: str
    email: str
    role: Role
    seen_at: datetime


class WholeCompany(AdminCompany):
    phone: str
    city: str
    services_of_the_month: int
    team: list[PersonOfCompany]


class CompanyOfPerson(Output):
    id: UUID
    name: str
    role: Role
    plan: str | None
    suspended: bool


class AdminCompanyChange(Input):
    suspended: bool
    ai_daily_limit: Annotated[int, Field(ge=0, le=10_000)] | None = None
