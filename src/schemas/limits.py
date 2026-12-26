from typing import Annotated, Self

from pydantic import Field, model_validator

from src.schemas.fields import Input


class Limits(Input):
    """Of what is sent to the AI. The same for every company."""

    short_audio: Annotated[int, Field(ge=1, le=120)] = 15
    """Seconds. Until here an audio has the price of a short one"""
    longest_audio: Annotated[int, Field(ge=5, le=120)] = 60
    """Seconds. What comes after is cut"""
    photo_mb: Annotated[float, Field(ge=0.5, le=4, allow_inf_nan=False)] = 2
    """Of each photo, which the app makes smaller before sending"""
    files: Annotated[int, Field(ge=1, le=4)] = 4
    """In one request"""
    mcp_daily: Annotated[int, Field(ge=10, le=100_000)] = 2000
    """Calls in a day of the apps that a company connected, all together"""

    @model_validator(mode="after")
    def _in_order(self) -> Self:
        if self.short_audio > self.longest_audio:
            raise ValueError("A short audio can't be longer than the longest one")
        return self
