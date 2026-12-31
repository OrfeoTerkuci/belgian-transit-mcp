"""The bus, tram and metro operators together: one search, and one answer if one of them fails."""

import asyncio
from collections.abc import Sequence
from typing import Protocol

from belgian_transit_mcp.config import DELIJN_KEY_HELP
from belgian_transit_mcp.errors import (
    ConfigError,
    InvalidInputError,
    NotFoundError,
    TransitError,
    UpstreamUnavailableError,
)
from belgian_transit_mcp.models import Language
from belgian_transit_mcp.names import EXACT
from belgian_transit_mcp.stop_models import LeftOut, StopBoard, StopMessages
from belgian_transit_mcp.stops import Operator, Rides, Stop, StopSearch, resolve


class StopOperator(Protocol):
    """What ``DeLijn`` and ``StibMivb`` have in common."""

    async def find_stops(self, query: str) -> StopSearch: ...
    async def board(self, stop: Stop, line: str | None, limit: int) -> StopBoard: ...
    async def messages(self, stop: Stop, language: Language) -> StopMessages: ...
    async def aclose(self) -> None: ...


class RideOperator(StopOperator, Protocol):
    """An operator whose rides can be followed from stop to stop, which is only ``DeLijn``."""

    async def rides(self, start: Stop, end: Stop) -> Rides: ...


class Operators:
    def __init__(self, delijn: RideOperator | None, stib: StopOperator) -> None:
        """``delijn`` is ``None`` without a usable key. The rest doesn't need one."""
        self._delijn = delijn
        self._all: dict[Operator, StopOperator | None] = {"De Lijn": delijn, "STIB/MIVB": stib}

    async def aclose(self) -> None:
        for operator in self._all.values():
            if operator is not None:
                await operator.aclose()

    async def search(
        self, query: str, only: Operator | None
    ) -> tuple[list[StopSearch], list[LeftOut]]:
        """Search one operator, or all. Raises only if none of them could be searched."""
        if only is not None:
            return [await self._search(only, query)], []

        async def attempt(operator: Operator) -> StopSearch | LeftOut:
            try:
                return await self._search(operator, query)
            except TransitError as exc:
                return LeftOut(operator=operator, reason=str(exc))

        results = await asyncio.gather(*(attempt(operator) for operator in self._all))
        searches = [r for r in results if isinstance(r, StopSearch)]
        left_out = [r for r in results if isinstance(r, LeftOut)]
        if not searches:
            raise UpstreamUnavailableError(f"No stops could be searched.{explain(left_out)}")
        return searches, left_out

    async def board(
        self, name: str, only: Operator | None, line: str | None, limit: int
    ) -> StopBoard:
        stop, left_out = await self._resolve(name, only)
        board = await self._get(stop.operator).board(stop, line, limit)
        return board.model_copy(update={"left_out": left_out})

    async def messages(self, name: str, only: Operator | None, language: Language) -> StopMessages:
        stop, left_out = await self._resolve(name, only)
        messages = await self._get(stop.operator).messages(stop, language)
        return messages.model_copy(update={"left_out": left_out})

    async def ride_stop(self, name: str) -> Stop:
        """The De Lijn stop that is meant, to get on or off."""
        try:
            return resolve(name, [await self._search("De Lijn", name)])
        except NotFoundError:
            try:
                elsewhere = await self._search("STIB/MIVB", name)
            except TransitError:
                elsewhere = None
            if elsewhere is not None and any(score == EXACT for _, score in elsewhere.matches):
                raise InvalidInputError(
                    f"{name!r} is a stop of STIB/MIVB. This tool only plans with trains and De "
                    "Lijn. next_departures shows what leaves there."
                ) from None
            raise

    async def rides(self, start: Stop, end: Stop) -> Rides:
        """De Lijn's direct rides between two stops."""
        if self._delijn is None:
            raise _no_key()
        return await self._delijn.rides(start, end)

    async def _resolve(self, name: str, only: Operator | None) -> tuple[Stop, list[LeftOut]]:
        searches, left_out = await self.search(name, only)
        try:
            return resolve(name, searches), left_out
        except (InvalidInputError, NotFoundError) as exc:
            if not left_out:
                raise
            raise type(exc)(f"{exc}{explain(left_out)}") from exc

    async def _search(self, operator: Operator, query: str) -> StopSearch:
        return await self._get(operator).find_stops(query)

    def _get(self, operator: Operator) -> StopOperator:
        found = self._all[operator]
        if found is None:
            raise _no_key()
        return found


def _no_key() -> ConfigError:
    return ConfigError(
        "De Lijn needs a free API key, and no usable one is set. To add one, the user can "
        f"{DELIJN_KEY_HELP} in the MCP server's environment, and then restart the MCP client."
    )


def explain(left_out: Sequence[LeftOut]) -> str:
    """The operators that are missing from an answer, to add to an error message."""
    return "".join(f" {item.operator} was left out: {item.reason}" for item in left_out)
