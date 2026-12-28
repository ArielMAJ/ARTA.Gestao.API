from datetime import datetime

from src.schemas.fields import Output


class Visit(Output):
    """Who takes care of the platform opened the app as the user."""

    by: str
    can_change: bool
    """Otherwise it is only to look"""
    ends_at: datetime
