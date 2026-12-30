"""STIB/MIVB, from the Belgian Mobility open data portal: requests, wire models, conversion.

The portal has no request for one stop: it returns the waiting times and the messages of the whole
network at once. So the server keeps those, and looks up every stop in them.
"""

import logging
import re
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import override

import httpx
from pydantic import AwareDatetime, BaseModel, Field, Json, TypeAdapter, ValidationError

from belgian_transit_mcp.config import BRUSSELS, STIB_BASE_URL, STIB_MIN_LIVE_TTL, Settings
from belgian_transit_mcp.errors import NotFoundError, RateLimitedError, UpstreamError
from belgian_transit_mcp.models import Language
from belgian_transit_mcp.names import EXACT, normalise, normalise_line, similarity, word_score
from belgian_transit_mcp.stop_models import StopBoard, StopDeparture, StopMessage, StopMessages
from belgian_transit_mcp.stops import JUST_LEFT, Platform, Stop, StopSearch
from belgian_transit_mcp.upstream.cache import LoadingCache
from belgian_transit_mcp.upstream.client import UpstreamClient
from belgian_transit_mcp.upstream.ratelimit import RateLimiter
from belgian_transit_mcp.upstream.retry import RETRYABLE_STATUSES, RetryPolicy, parse_retry_after

logger = logging.getLogger(__name__)

COVERAGE = (
    "Only the next two departures of each line at each platform. STIB/MIVB gives a live time "
    "without a timetable time, so the delay isn't known. If live is empty, scheduled is the "
    "timetable time."
)

THEORETICAL = "Theoretical time"
DIVERTED = "Line diverted"

_STOP_ID = re.compile(r"(\d{4})[A-Z]*", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _Fetched[T]:
    """The portal doesn't say when its data was produced, so this keeps when it was requested."""

    at: datetime
    data: T


class StibMivb:
    """Answers the tools' questions from the network-wide data, through a cache per kind."""

    def __init__(
        self, client: UpstreamClient, *, live_ttl: float, messages_ttl: float, stops_ttl: float
    ) -> None:
        self._client = client
        self._stops = LoadingCache[_StopIndex](stops_ttl, name="STIB/MIVB stops")
        self._waiting = LoadingCache[_Fetched[dict[str, list[_WaitingTimes]]]](
            live_ttl, name="STIB/MIVB waiting times"
        )
        self._messages = LoadingCache[_Fetched[list[_Message]]](
            messages_ttl, name="STIB/MIVB messages"
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def counts(self) -> tuple[int, int, int]:
        """The number of stops, of platforms with waiting times, and of messages."""
        stops = await self._index()
        waiting = await self._waiting_times()
        return len(stops), len(waiting.data), len((await self._all_messages()).data)

    async def find_stops(self, query: str) -> StopSearch:
        return (await self._index()).search(query)

    async def board(self, stop: Stop, line: str | None, limit: int) -> StopBoard:
        waiting = await self._waiting_times()
        departures: list[StopDeparture] = []
        diverted: set[str] = set()
        for platform in stop.platforms:
            for row in waiting.data.get(platform.key, []):
                for passing in _parse(_PASSINGS, row.passings, "passingtimes"):
                    if passing.notice == DIVERTED:
                        # Its time is the moment the data was produced, not a departure.
                        diverted.add(row.line)
                    elif (d := _departure(passing, row.line, platform)) is not None:
                        departures.append(d)
        departures = sorted(
            # Without a live time nobody knows if it left on time, so it may still come.
            (d for d in departures if d.live is None or d.live >= waiting.at - JUST_LEFT),
            key=lambda d: d.time,
        )
        if line is not None and (departures or diverted):
            departures, diverted = _on_line(line, stop, departures, diverted)
        return StopBoard(
            operator="STIB/MIVB",
            stop=stop.name,
            as_of=waiting.at,
            coverage=COVERAGE,
            total=len(departures),
            departures=departures[:limit],
            diverted_lines=sorted(diverted),
        )

    async def messages(self, stop: Stop, language: Language) -> StopMessages:
        found = await self._all_messages()
        keys = {p.key for p in stop.platforms}
        # A text that applies to several platforms or lines can come as several messages.
        merged: dict[str, StopMessage] = {}
        for wire in found.data:
            here = keys & {_key(point.id) for point in wire.points}
            if not here:
                continue
            text = " ".join(
                translated
                for part in _parse(_CONTENT, wire.content, "content")
                for texts in part.text
                if (translated := _translated(texts, language))
            )
            seen = merged.get(text)
            merged[text] = StopMessage(
                operator="STIB/MIVB",
                kind="general",
                title=None,
                text=text,
                starts_at=None,
                ends_at=None,
                lines=_union(seen.lines if seen else [], [line.id for line in wire.lines]),
                stop_ids=_union(seen.stop_ids if seen else [], sorted(here)),
                platforms=[],
            )
        return StopMessages(
            operator="STIB/MIVB",
            stop=stop.name,
            as_of=found.at,
            messages=list(merged.values()),
        )

    async def _index(self) -> "_StopIndex":
        return await self._stops.get_or_load("all", self._load_stops)

    async def _waiting_times(self) -> "_Fetched[dict[str, list[_WaitingTimes]]]":
        return await self._waiting.get_or_load("all", self._load_waiting_times)

    async def _all_messages(self) -> "_Fetched[list[_Message]]":
        return await self._messages.get_or_load("all", self._load_messages)

    async def _load_stops(self) -> "_StopIndex":
        return _StopIndex((await self._get("/static/StopDetails", _Stops)).results)

    async def _load_waiting_times(self) -> "_Fetched[dict[str, list[_WaitingTimes]]]":
        rows = (await self._get("/rt/WaitingTimes", _AllWaitingTimes)).results
        by_platform: dict[str, list[_WaitingTimes]] = {}
        for row in rows:
            by_platform.setdefault(_key(row.point), []).append(row)
        return _Fetched(now(), by_platform)

    async def _load_messages(self) -> "_Fetched[list[_Message]]":
        rows = (await self._get("/rt/TravellersInformation", _Messages)).results
        return _Fetched(now(), rows)

    async def _get[W: BaseModel](self, path: str, model: type[W]) -> W:
        response = await self._client.get(path)
        if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
            wait = parse_retry_after(response.headers.get("Retry-After"))
            when = (
                "Try again in a minute. If it still fails then, the limit for today is reached."
                if wait is None
                else f"Try again after about {_duration(wait)}."
            )
            raise RateLimitedError(
                "The limit for STIB/MIVB data is reached: 100 requests a day and 10 a minute "
                f"without a key. {when}",
                wait,
            )
        if not response.is_success:
            raise UpstreamError(
                f"The STIB/MIVB data portal returned HTTP {response.status_code}.",
                response.status_code,
            )
        return _parse(TypeAdapter(model), response.content, path)


def build_stib(settings: Settings) -> StibMivb:
    client = UpstreamClient(
        "The STIB/MIVB data portal",
        base_url=STIB_BASE_URL,
        # Every attempt counts towards a small daily limit. After a 429, another one is wasted.
        policy=RetryPolicy(max_attempts=2, retry_statuses=RETRYABLE_STATUSES - {429}),
        limiter=RateLimiter(2.0),
    )
    return StibMivb(
        client,
        live_ttl=max(settings.live_ttl, STIB_MIN_LIVE_TTL),
        messages_ttl=max(settings.disruptions_ttl, STIB_MIN_LIVE_TTL),
        stops_ttl=settings.stations_ttl,
    )


# What the portal sends. Several fields are JSON inside a string. Those of the waiting times and
# messages are only parsed for the stop that is asked for, so a bad one elsewhere does no harm.


class _Name(BaseModel):
    fr: str
    nl: str

    @override
    def __str__(self) -> str:
        return self.fr if self.fr == self.nl else f"{self.fr} / {self.nl}"


class _Coordinates(BaseModel):
    latitude: float
    longitude: float


class _StopDetails(BaseModel):
    id: str
    name: Json[_Name]
    position: Json[_Coordinates] = Field(alias="gpscoordinates")


class _Stops(BaseModel):
    results: list[_StopDetails]


class _WaitingTimes(BaseModel):
    point: str = Field(alias="pointid")
    line: str = Field(alias="lineid")
    passings: str = Field(alias="passingtimes")


class _AllWaitingTimes(BaseModel):
    results: list[_WaitingTimes]


class _Passing(BaseModel):
    destination: _Name | None = None
    expected: AwareDatetime | None = Field(alias="expectedArrivalTime", default=None)
    message: dict[str, str] | None = None

    @property
    def notice(self) -> str | None:
        texts = self.message or {}
        return texts.get("en") or next(iter(texts.values()), None)


class _Ref(BaseModel):
    id: str


class _Message(BaseModel):
    content: str
    lines: Json[list[_Ref]]
    points: Json[list[_Ref]]


class _Messages(BaseModel):
    results: list[_Message]


class _Content(BaseModel):
    text: list[dict[str, str]]


_PASSINGS = TypeAdapter(list[_Passing])
_CONTENT = TypeAdapter(list[_Content])


class _StopIndex:
    """Finds stops by their French or Dutch name, or by the id of a platform."""

    def __init__(self, details: Sequence[_StopDetails]) -> None:
        # The metro and the buses at Kraainem have the same Dutch name, but another French one.
        groups: dict[str, list[_StopDetails]] = {}
        for stop in details:
            groups.setdefault(normalise(stop.name.nl), []).append(stop)
        self._stops: list[tuple[Stop, frozenset[str]]] = []
        self._by_key: dict[str, Stop] = {}
        for group in groups.values():
            platforms: dict[str, Platform] = {}
            for d in group:
                key = _key(d.id)
                # "2670" and "2670F" are the same place, and the live data has only "2670".
                platforms.setdefault(
                    key, Platform(key, key, None, d.position.latitude, d.position.longitude)
                )
            [(name, _)] = Counter(str(d.name) for d in group).most_common(1)
            names = frozenset(normalise(n) for d in group for n in (d.name.fr, d.name.nl))
            self._stops.append((Stop("STIB/MIVB", name, tuple(platforms.values())), names))
            for key, platform in platforms.items():
                self._by_key[key] = Stop("STIB/MIVB", name, (platform,))

    def __len__(self) -> int:
        return len(self._stops)

    def search(self, query: str) -> StopSearch:
        if _STOP_ID.fullmatch(query.strip()):
            platform = self._by_key.get(_key(query.strip().upper()))
            return _found([] if platform is None else [(platform, EXACT)], [])
        wanted = normalise(query)
        if not wanted:
            return _found([], [])
        scored = [
            (stop, EXACT if wanted == normalise(stop.name) else _best(wanted, names))
            for stop, names in self._stops
        ]
        matches = sorted((m for m in scored if m[1] > 0), key=lambda m: (-m[1], m[0].name))
        if matches:
            return _found(matches, [])
        alike = [
            (stop, max(similarity(wanted, name) for name in names)) for stop, names in self._stops
        ]
        alike = sorted((m for m in alike if m[1] > 0), key=lambda m: (-m[1], m[0].name))
        return _found([], [stop for stop, _ in alike])


def _found(matches: Iterable[tuple[Stop, float]], similar: Iterable[Stop]) -> StopSearch:
    return StopSearch("STIB/MIVB", tuple(matches), tuple(similar), complete=True)


def _best(wanted: str, names: Iterable[str]) -> float:
    return max(word_score(wanted, name) for name in names)


def now() -> datetime:
    return datetime.now(BRUSSELS)


def _key(stop_id: str) -> str:
    """The stop list has "0470F" where the live data has "0470"."""
    found = _STOP_ID.fullmatch(stop_id)
    return stop_id if found is None else found[1]


def _departure(passing: _Passing, line: str, platform: Platform) -> StopDeparture | None:
    if passing.expected is None or (passing.destination is None and passing.message is None):
        # Without a destination it isn't a departure: its time is when the data was produced.
        return None
    time = passing.expected.astimezone(BRUSSELS).replace(microsecond=0)
    theoretical = passing.notice == THEORETICAL
    return StopDeparture(
        operator="STIB/MIVB",
        line=line,
        destination=None if passing.destination is None else str(passing.destination),
        stop_id=platform.number,
        platform=platform.label,
        scheduled=time if theoretical else None,
        live=None if theoretical else time,
        delay_minutes=None,
        cancelled=False,
        notice=None if theoretical else passing.notice,
    )


def _on_line(
    line: str, stop: Stop, departures: list[StopDeparture], diverted: set[str]
) -> tuple[list[StopDeparture], set[str]]:
    wanted = normalise_line(line)
    on_line = [d for d in departures if d.line is not None and normalise_line(d.line) == wanted]
    diverted_line = {name for name in diverted if normalise_line(name) == wanted}
    if not on_line and not diverted_line:
        running = ", ".join(sorted({d.line for d in departures if d.line is not None} | diverted))
        raise NotFoundError(
            f"No departures of line {line} at {stop.name} at the moment. "
            f"STIB/MIVB has these lines there now: {running}."
        )
    return on_line, diverted_line


def _translated(texts: dict[str, str], language: Language) -> str:
    # There are no German texts, and now and then the English one is missing.
    return next((t for lang in (language, "en", "fr", "nl") if (t := texts.get(lang, ""))), "")


def _union(first: Iterable[str], second: Iterable[str]) -> list[str]:
    return list(dict.fromkeys((*first, *second)))


def _duration(seconds: float) -> str:
    if seconds < 120:
        return f"{round(seconds)} seconds"
    if seconds < 7200:
        return f"{round(seconds / 60)} minutes"
    return f"{round(seconds / 3600)} hours"


def _parse[T](adapter: TypeAdapter[T], data: str | bytes, what: str) -> T:
    try:
        return adapter.validate_json(data)
    except ValidationError as exc:
        problem = exc.errors()[0]
        logger.warning(
            "unexpected response shape",
            extra={"path": what, "loc": problem["loc"], "problem": problem["msg"]},
        )
        raise UpstreamError(
            "STIB/MIVB sent a response in an unexpected shape. Its API may have changed."
        ) from exc
