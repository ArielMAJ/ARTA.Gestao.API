"""An answer while it is written, for who is looking at it now."""

import asyncio
from typing import Any

Event = dict[str, Any]


class Writer:
    def __init__(self) -> None:
        self.text = ""
        self.used: list[str] = []
        self._events: asyncio.Queue[Event | None] = asyncio.Queue()
        self._is_new_round = False

    def new_round(self) -> None:
        """What it says after using a tool takes the place of what it said before"""
        self._is_new_round = True

    def hear(self, piece: str | None) -> None:
        if (piece is None or self._is_new_round) and self.text:
            self.text = ""
            self.tell("clear")
        if piece:
            self._is_new_round = False
            self.text += piece
            self.tell("text", text=piece)

    def use(self, tool: str) -> None:
        if tool not in self.used:
            self.used.append(tool)
        self.tell("tool", name=tool)

    def tell(self, kind: str, **more: Any) -> None:
        self._events.put_nowait({"type": kind, **more})

    def close(self) -> None:
        self._events.put_nowait(None)

    async def next(self) -> Event | None:
        """Nothing when it is over"""
        return await self._events.get()
