from enum import StrEnum


class Role(StrEnum):
    ADMIN = "admin"
    """Of the company: everything, also its settings, forms and people"""
    MANAGER = "manager"
    """Every service, expense, partner and report"""
    STAFF = "staff"
    """What they wrote, and the services that were shared with them"""
    PLATFORM = "platform"
    """Who takes care of the platform and isn't in the company. Sees all, changes
    nothing, and each visit is written down"""

    @property
    def sees_everything(self) -> bool:
        return self is not Role.STAFF


class ServiceStatus(StrEnum):
    SCHEDULED = "scheduled"
    DONE = "done"
    """Done, and not yet written in the system of who pays"""
    BILLED = "billed"
    """`Lançado`: written there, and waiting for the payment"""
    PAID = "paid"
    CANCELLED = "cancelled"


class Source(StrEnum):
    MANUAL = "manual"
    CAPTURE = "capture"
    ASSISTANT = "assistant"
    MCP = "mcp"
