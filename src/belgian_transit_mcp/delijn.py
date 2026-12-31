"""The De Lijn Open Data API: requests, wire models, and conversion to the output models."""

import asyncio
import logging
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
from cachetools import TTLCache
from pydantic import BaseModel, Field, SecretStr, ValidationError

from belgian_transit_mcp.config import (
    BRUSSELS,
    DELIJN_CORE_URL,
    DELIJN_KEY_HEADER,
    DELIJN_RATE_PER_SEC,
    DELIJN_SEARCH_URL,
    Settings,
)
from belgian_transit_mcp.delijn_stops import DeLijnPlatform, find_stops
from belgian_transit_mcp.errors import ConfigError, NotFoundError, TransitError, UpstreamError
from belgian_transit_mcp.models import Language
from belgian_transit_mcp.names import normalise, normalise_line, word_score
from belgian_transit_mcp.stop_models import (
    StopBoard,
    StopDeparture,
    StopMessage,
    StopMessageKind,
    StopMessages,
)
from belgian_transit_mcp.stops import JUST_LEFT, Ride, Rides, Stop, StopSearch
from belgian_transit_mcp.upstream.cache import LoadingCache
from belgian_transit_mcp.upstream.client import UpstreamClient
from belgian_transit_mcp.upstream.ratelimit import RateLimiter

logger = logging.getLogger(__name__)

MAX_HITS = 100
DEPARTURES_PER_PLATFORM = 50
LINES_PER_REQUEST = 50
MAX_LINES_FOLLOWED = 6
"""A request each, so this limits what one question costs."""
BOARD_AHEAD = timedelta(hours=2)
"""How far ahead a board goes, by the timetable. Checked on 30 December 2026."""

# "2026-12-29_1510_142_1_108056": operating day, line, trip, how far along the ride, stop.
_PASSING = re.compile(r"(\d{4}-\d{2}-\d{2})_\d+_\d+_(\d+)_\d+")

# De Lijn answers 400 to a slash, and no stop needs other punctuation to be found.
_NOT_SEARCHABLE = re.compile(r"[^\w\s'-]")

type LineKey = tuple[int, int]
"""Region and internal line number. The number alone isn't unique."""

type LineDirection = tuple[LineKey, str]


@dataclass(frozen=True, slots=True)
class _Fetched[W]:
    """De Lijn doesn't say when it produced its data, so this keeps when it was requested."""

    at: datetime
    data: W


class DeLijn:
    """Answers the tools' questions from De Lijn, through a cache per kind of data."""

    def __init__(
        self, client: UpstreamClient, *, live_ttl: float, messages_ttl: float, stops_ttl: float
    ) -> None:
        self._client = client
        self._searches = LoadingCache[_StopHits](stops_ttl, name="stops")
        self._boards = LoadingCache[_Fetched[_BoardResponse]](live_ttl, name="stop departures")
        self._messages = LoadingCache[_Fetched[_MessagesResponse]](
            messages_ttl, name="stop messages"
        )
        self._serving = LoadingCache[_ServingResponse](stops_ttl, name="lines at stops")
        self._followed = LoadingCache[_LineRides](live_ttl, name="rides of lines")
        self._lines: TTLCache[LineKey, str | None] = TTLCache(4096, stops_ttl)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def count_stops(self, name: str) -> int:
        """How many stops match a name. One small request, so it also serves to test the key."""
        return (await self._search(name, 1)).total

    async def find_stops(self, query: str) -> StopSearch:
        text = " ".join(_NOT_SEARCHABLE.sub(" ", query).split())
        if not text:
            return StopSearch("De Lijn", (), (), complete=True)
        hits = await self._searches.get_or_load(
            text.casefold(), lambda: self._search(text, MAX_HITS)
        )
        return find_stops(
            query, (h.platform() for h in hits.stops), complete=hits.total <= len(hits.stops)
        )

    async def board(self, stop: Stop, line: str | None, limit: int) -> StopBoard:
        keys = _keys(stop)
        board = await self._boards.get_or_load(keys, lambda: self._load_board(keys))
        found = [
            (platform.number, d)
            for entry in board.data.entries
            for platform in entry.platforms
            for d in platform.departures
        ]
        names = await self._line_names({wire.line_key for _, wire in found})
        labels = {p.number: p.label for p in stop.platforms}
        departures = sorted(
            (
                d
                for stop_id, wire in found
                if not _gone(
                    d := _departure(
                        wire, names[wire.line_key], wire.destination, stop_id, labels.get(stop_id)
                    ),
                    board.at,
                )
            ),
            key=lambda d: d.time,
        )
        if line is not None and departures:
            wanted = normalise_line(line)
            on_line = [
                d for d in departures if d.line is not None and normalise_line(d.line) == wanted
            ]
            if not on_line:
                running = ", ".join(sorted({d.line for d in departures if d.line is not None}))
                raise NotFoundError(
                    f"No departures of line {line} at {stop.name} in the next two hours or so. "
                    f"Lines that do have departures there: {running}."
                )
            departures = on_line
        return StopBoard(
            operator="De Lijn",
            stop=stop.name,
            as_of=board.at,
            coverage="About the next two hours.",
            total=len(departures),
            departures=departures[:limit],
        )

    async def rides(self, start: Stop, end: Stop) -> Rides:
        """The rides that go from one stop to the other without a change."""
        starts, ends = await asyncio.gather(
            *(
                self._boards.get_or_load(keys, lambda keys=keys: self._load_board(keys))
                for keys in (_keys(start), _keys(end))
            )
        )
        on, off = _calls(starts.data), _calls(ends.data)
        until = min(_reach(starts), _reach(ends))
        # A board has departures only, so a ride that ends at the stop isn't on it.
        ending, unchecked = await self._ending_at(end, _unexplained(on, off, end.name, until))
        found = _match(on, [*off, *ending])
        names = await self._line_names({a.line[0] for a, _ in found} | unchecked)
        labels = {p.number: p.label for stop in (start, end) for p in stop.platforms}

        def convert(call: _Call) -> StopDeparture:
            name = names[call.line[0]]
            platform = labels.get(call.stop_id)
            return _departure(call.wire, name, call.destination, call.stop_id, platform)

        return Rides(
            start=start.name,
            end=end.name,
            as_of=min(starts.at, ends.at),
            until=until,
            rides=tuple(Ride(convert(a), convert(b)) for a, b in found),
            unchecked=tuple(sorted({n for key in unchecked if (n := names[key]) is not None})),
        )

    async def _ending_at(
        self, stop: Stop, lines: Sequence[LineDirection]
    ) -> tuple[list["_Call"], set[LineKey]]:
        """The calls at a stop by these lines, also of rides that end there.

        Also returns the lines that may stop there, but couldn't be checked.
        """
        if not lines:
            return [], set()
        keys = _keys(stop)
        try:
            serving = await self._serving.get_or_load(keys, lambda: self._load_serving(keys))
        except TransitError as exc:
            logger.warning("cannot see which lines stop here", extra={"error": type(exc).__name__})
            return [], {key for key, _ in lines}
        there = {(line.key, line.direction) for p in serving.platforms for line in p.lines}
        lines = [line for line in lines if line in there]
        numbers = {p.number for p in stop.platforms}

        async def follow(line: LineDirection) -> list[_Call] | None:
            try:
                rides = await self._followed.get_or_load(line, lambda: self._load_rides(line))
            except NotFoundError:
                return []
            except TransitError as exc:
                logger.warning("cannot follow a line", extra={"error": type(exc).__name__})
                return None
            return _calls_of_line(line, rides, numbers)

        asked, skipped = lines[:MAX_LINES_FOLLOWED], lines[MAX_LINES_FOLLOWED:]
        results = await asyncio.gather(*(follow(line) for line in asked))
        failed = [line for line, calls in zip(asked, results, strict=True) if calls is None]
        calls = [call for calls in results if calls is not None for call in calls]
        return calls, {key for key, _ in (*failed, *skipped)}

    async def messages(self, stop: Stop, language: Language) -> StopMessages:
        keys = _keys(stop)
        found = await self._messages.get_or_load(keys, lambda: self._load_messages(keys))
        names = await self._line_names(
            {
                line.key
                for platform in found.data.platforms
                for message in platform.messages
                for line in message.lines
            }
        )
        # De Lijn repeats a message for every platform it applies to.
        merged: dict[tuple[object, ...], StopMessage] = {}
        labels = {p.number: p.label for p in stop.platforms}
        for platform in found.data.platforms:
            stop_id = platform.platform.number
            for wire in platform.messages:
                message = _message(wire, names, stop_id, labels.get(stop_id), language)
                same = (message.kind, message.title, message.text, message.starts_at)
                if (seen := merged.get(same)) is not None:
                    message = seen.model_copy(
                        update={
                            "stop_ids": _union(seen.stop_ids, message.stop_ids),
                            "platforms": _union(seen.platforms, message.platforms),
                            "lines": _union(seen.lines, message.lines),
                        }
                    )
                merged[same] = message
        return StopMessages(
            operator="De Lijn",
            stop=stop.name,
            as_of=found.at,
            messages=list(merged.values()),
        )

    async def _search(self, name: str, limit: int) -> "_StopHits":
        return await self._get(
            f"{DELIJN_SEARCH_URL}/zoek/haltes/{{name}}",
            {"name": name},
            _StopHits,
            {"maxAantalHits": limit},
        )

    async def _load_board(self, keys: str) -> "_Fetched[_BoardResponse]":
        data = await self._get(
            f"{DELIJN_CORE_URL}/haltes/lijst/{{stops}}/real-time",
            {"stops": keys},
            _BoardResponse,
            {"maxAantalDoorkomsten": DEPARTURES_PER_PLATFORM},
        )
        return _Fetched(now(), data)

    async def _load_serving(self, keys: str) -> "_ServingResponse":
        return await self._get(
            f"{DELIJN_CORE_URL}/haltes/lijst/{{stops}}/lijnrichtingen",
            {"stops": keys},
            _ServingResponse,
        )

    async def _load_rides(self, line: LineDirection) -> "_LineRides":
        (region, number), direction = line
        return await self._get(
            f"{DELIJN_CORE_URL}/lijnen/{{region}}/{{line}}/lijnrichtingen/{{direction}}/real-time",
            {"region": str(region), "line": str(number), "direction": direction},
            _LineRides,
        )

    async def _load_messages(self, keys: str) -> "_Fetched[_MessagesResponse]":
        data = await self._get(
            f"{DELIJN_CORE_URL}/haltes/lijst/{{stops}}/berichten",
            {"stops": keys},
            _MessagesResponse,
        )
        return _Fetched(now(), data)

    async def _line_names(self, lines: Collection[LineKey]) -> dict[LineKey, str | None]:
        """The number on the vehicle for each line, or ``None`` if De Lijn doesn't know it."""
        names = {line: self._lines[line] for line in lines if line in self._lines}
        missing = sorted(set(lines) - names.keys())
        for start in range(0, len(missing), LINES_PER_REQUEST):
            batch = missing[start : start + LINES_PER_REQUEST]
            try:
                wire = await self._get(
                    f"{DELIJN_CORE_URL}/lijnen/lijst/{{lines}}",
                    {"lines": "_".join(f"{region}_{number}" for region, number in batch)},
                    _Lines,
                )
            except NotFoundError:
                found = {}
            else:
                found = {line.key: line.public for line in wire.lines}
            for line in batch:
                names[line] = self._lines[line] = found.get(line)
        return names

    async def _get[W: BaseModel](
        self,
        template: str,
        values: Mapping[str, str],
        model: type[W],
        params: Mapping[str, str | int] | None = None,
    ) -> W:
        response = await self._client.get(template, params, path_values=values)
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise ConfigError("De Lijn rejected the API key.")
        if response.status_code == httpx.codes.NOT_FOUND:
            raise NotFoundError("De Lijn found nothing for this request.")
        if not response.is_success:
            raise UpstreamError(
                f"De Lijn returned HTTP {response.status_code}.", response.status_code
            )
        try:
            return model.model_validate_json(response.content)
        except ValidationError as exc:
            problem = exc.errors()[0]
            logger.warning(
                "unexpected response shape",
                extra={"path": template, "loc": problem["loc"], "problem": problem["msg"]},
            )
            raise UpstreamError(
                "De Lijn sent a response in an unexpected shape. Its API may have changed."
            ) from exc


def build_delijn(key: SecretStr, settings: Settings) -> DeLijn:
    value = key.get_secret_value()
    # httpx refuses other characters in a header, with an exception that can quote the key.
    if not (value.isascii() and value.isprintable()) or " " in value:
        raise ConfigError("The De Lijn API key contains characters that a key can't have.")
    client = UpstreamClient(
        "De Lijn",
        headers={DELIJN_KEY_HEADER: value},
        # httpx would send the key along to whatever host a redirect points to.
        follow_redirects=False,
        limiter=RateLimiter(DELIJN_RATE_PER_SEC),
    )
    return DeLijn(
        client,
        live_ttl=settings.live_ttl,
        messages_ttl=settings.disruptions_ttl,
        stops_ttl=settings.stations_ttl,
    )


# What De Lijn sends. Its own docs differ from this in places, so only what the tools need is
# required, and unknown fields are ignored.


class _Coordinates(BaseModel):
    latitude: float
    longitude: float


class _Hit(BaseModel):
    region: int = Field(alias="entiteitnummer")
    number: str = Field(alias="haltenummer")
    name: str = Field(alias="omschrijving")
    position: _Coordinates = Field(alias="geoCoordinaat")

    def platform(self) -> DeLijnPlatform:
        # The search swaps latitude and longitude. In Belgium the latitude is always the larger
        # one, so this stays right if De Lijn fixes that.
        both = (self.position.latitude, self.position.longitude)
        return DeLijnPlatform(
            region=self.region,
            number=self.number,
            name=self.name,
            latitude=max(both),
            longitude=min(both),
        )


class _StopHits(BaseModel):
    total: int = Field(alias="aantalHits")
    stops: list[_Hit] = Field(alias="haltes", default=[])


class _LineRef(BaseModel):
    region: int = Field(alias="entiteitnummer")
    number: int = Field(alias="lijnnummer")

    @property
    def key(self) -> LineKey:
        return self.region, self.number


class _Line(_LineRef):
    public: str | None = Field(alias="lijnnummerPubliek", default=None)


class _Lines(BaseModel):
    lines: list[_Line] = Field(alias="lijnen")


class _DirectedLine(_LineRef):
    direction: str = Field(alias="richting")


class _PlatformLines(BaseModel):
    lines: list[_DirectedLine] = Field(alias="lijnrichtingen", default=[])


class _ServingResponse(BaseModel):
    platforms: list[_PlatformLines] = Field(alias="halteLijnrichtingen")


class _Passing(BaseModel):
    scheduled: datetime = Field(alias="dienstregelingTijdstip")
    live: datetime | None = Field(alias="real-timeTijdstip", default=None)
    status: str | None = None
    flags: list[str] = Field(alias="predictionStatussen", default=[])
    # Only for matching the same ride at two stops, so a board without them still works.
    passing: str | None = Field(alias="doorkomstId", default=None)

    @property
    def cancelled(self) -> bool:
        return self.status == "CANCELLED" or "GESCHRAPT" in self.flags


class _Departure(_Passing):
    # The line's region, which can differ from the one of the stop.
    region: int = Field(alias="entiteitnummer")
    line: int = Field(alias="lijnnummer")
    destination: str | None = Field(alias="bestemming", default=None)
    direction: str | None = Field(alias="richting", default=None)
    trip: str | None = Field(alias="ritnummer", default=None)

    @property
    def line_key(self) -> LineKey:
        return self.region, self.line


class _PassingAtStop(_Passing):
    number: str = Field(alias="haltenummer")


class _LineRide(BaseModel):
    trip: str = Field(alias="ritnummer")
    passings: list[_PassingAtStop] = Field(alias="doorkomsten", default=[])


class _LineRides(BaseModel):
    """Every stop of the rides of one line in one direction, the last stop included."""

    rides: list[_LineRide] = Field(alias="ritDoorkomsten", default=[])


class _PlatformDepartures(BaseModel):
    number: str = Field(alias="haltenummer")
    departures: list[_Departure] = Field(alias="doorkomsten", default=[])


class _BoardEntry(BaseModel):
    platforms: list[_PlatformDepartures] = Field(alias="halteDoorkomsten", default=[])


class _BoardResponse(BaseModel):
    entries: list[_BoardEntry] = Field(alias="halteDoorkomstenLijst")


class _Period(BaseModel):
    start: datetime | None = Field(alias="startDatum", default=None)
    end: datetime | None = Field(alias="eindDatum", default=None)


class _Message(BaseModel):
    type: str
    title: dict[str, str] = Field(alias="titel", default={})
    text: dict[str, str] = Field(alias="omschrijving", default={})
    period: _Period = Field(alias="periode", default=_Period())
    lines: list[_LineRef] = Field(alias="lijnrichtingen", default=[])


class _PlatformRef(BaseModel):
    number: str = Field(alias="haltenummer")


class _PlatformMessages(BaseModel):
    platform: _PlatformRef = Field(alias="halte")
    messages: list[_Message] = Field(alias="berichten", default=[])


class _MessagesResponse(BaseModel):
    platforms: list[_PlatformMessages] = Field(alias="halteBerichten")


_LANGUAGES: Mapping[Language, str] = {
    "nl": "nederlands",
    "fr": "frans",
    "en": "engels",
    "de": "duits",
}
_KINDS: Mapping[str, StopMessageKind] = {"VOORZIENE_STORING": "planned", "STORING": "disruption"}


def now() -> datetime:
    return datetime.now(BRUSSELS)


def _gone(departure: StopDeparture, at: datetime) -> bool:
    """De Lijn keeps listing departures for a few minutes after they left."""
    if departure.live is None and not departure.cancelled:
        # Nobody knows if it left on time, so it may still come.
        return False
    return departure.time < at - JUST_LEFT


def _departure(
    wire: _Passing, line: str | None, destination: str | None, stop_id: str, platform: str | None
) -> StopDeparture:
    live = None if wire.cancelled else wire.live
    delay = None if live is None else round((live - wire.scheduled).total_seconds() / 60)
    return StopDeparture(
        operator="De Lijn",
        line=line,
        destination=destination,
        stop_id=stop_id,
        platform=platform,
        scheduled=_belgian(wire.scheduled),
        live=None if live is None else _belgian(live),
        delay_minutes=delay,
        cancelled=wire.cancelled,
    )


@dataclass(frozen=True, slots=True)
class _Call:
    """One ride at one platform."""

    stop_id: str
    wire: _Passing
    line: LineDirection
    destination: str | None
    ride: tuple[object, ...]
    """The same at every stop of the ride: day, region, line, direction and trip number."""
    order: int
    """Rises along the ride."""


def _calls(board: _BoardResponse) -> list[_Call]:
    calls: list[_Call] = []
    unusable = 0
    for entry in board.entries:
        for platform in entry.platforms:
            for wire in platform.departures:
                passing = _PASSING.fullmatch(wire.passing or "")
                if passing is None or wire.trip is None or wire.direction is None:
                    unusable += 1
                    continue
                line = (wire.line_key, wire.direction)
                ride = (passing[1], line, wire.trip)
                calls.append(
                    _Call(platform.number, wire, line, wire.destination, ride, int(passing[2]))
                )
    if unusable:
        logger.warning("departures without a usable trip", extra={"count": unusable})
        if not calls:
            raise UpstreamError(
                "De Lijn sent departures in an unexpected shape, so its rides can't be followed "
                "from stop to stop. Its API may have changed."
            )
    return calls


def _match(starts: Iterable[_Call], ends: Iterable[_Call]) -> list[tuple[_Call, _Call]]:
    """Pair each ride's calls at two stops: where to get on, and the first chance to get off.

    A ride can call at a stop more than once: at two platforms with the same name, or on a loop. For
    each place to get off, only the last place to get on before it counts.
    """
    ends_of: dict[tuple[object, ...], list[_Call]] = {}
    for call in ends:
        ends_of.setdefault(call.ride, []).append(call)
    pairs: dict[tuple[object, ...], tuple[_Call, _Call]] = {}
    # The last one wins, and one that isn't cancelled wins over one that is.
    for start in sorted(starts, key=lambda c: (not c.wire.cancelled, c.order)):
        later = [c for c in ends_of.get(start.ride, []) if c.order > start.order]
        if later:
            end = min(later, key=lambda c: (c.wire.cancelled, c.order))
            pairs[*start.ride, end.order] = (start, end)
    return list(pairs.values())


def _calls_of_line(
    line: LineDirection, found: _LineRides, stop_ids: Collection[str]
) -> list[_Call]:
    return [
        _Call(p.number, p, line, None, (passing[1], line, ride.trip), int(passing[2]))
        for ride in found.rides
        for p in ride.passings
        if p.number in stop_ids and (passing := _PASSING.fullmatch(p.passing or "")) is not None
    ]


def _unexplained(
    starts: Collection[_Call], ends: Collection[_Call], end_name: str, until: datetime
) -> list[LineDirection]:
    """The lines with rides that should be on the other board if they go on from there.

    They end there, or don't go there at all. The line that leaves first comes first.
    """
    pairs = _match(starts, ends)
    order = {end.ride: end.order for end in ends}
    # These lines come from the other stop. They can only go back to it on a loop.
    coming = {s.line for s in starts if s.ride in order and order[s.ride] < s.order}
    coming -= {start.line for start, _ in pairs}
    last: dict[tuple[object, ...], int] = {}
    longest: dict[LineDirection, timedelta] = {}
    for start, end in pairs:
        last[start.ride] = max(last.get(start.ride, 0), end.order)
        took = end.wire.scheduled - start.wire.scheduled
        longest[start.line] = max(longest.get(start.line, took), took)
    lines = [
        start.line
        for start in sorted(starts, key=lambda c: c.wire.scheduled)
        if last.get(start.ride, 0) <= start.order
        and (start.line not in coming or _same_place(start.destination, end_name))
        # Otherwise it arrives too late to be on the board yet.
        and _belgian(start.wire.scheduled) + longest.get(start.line, timedelta()) <= until
    ]
    return list(dict.fromkeys(lines))


def _same_place(destination: str | None, stop: str) -> bool:
    one, other = normalise(destination or ""), normalise(stop)
    return one != "" and (word_score(one, other) > 0 or word_score(other, one) > 0)


def _reach(board: _Fetched[_BoardResponse]) -> datetime:
    """The time up to which a board has every departure."""
    full = [
        _belgian(max(d.scheduled for d in platform.departures))
        for entry in board.data.entries
        for platform in entry.platforms
        if len(platform.departures) >= DEPARTURES_PER_PLATFORM
    ]
    return min([board.at + BOARD_AHEAD, *full])


def _message(
    wire: _Message,
    names: Mapping[LineKey, str | None],
    stop_id: str,
    platform: str | None,
    language: Language,
) -> StopMessage:
    def translated(texts: Mapping[str, str]) -> str:
        return texts.get(_LANGUAGES[language]) or texts.get(_LANGUAGES["nl"]) or ""

    start, end = wire.period.start, wire.period.end
    return StopMessage(
        operator="De Lijn",
        kind=_KINDS.get(wire.type, "general"),
        title=translated(wire.title),
        text=translated(wire.text),
        starts_at=None if start is None else _belgian(start),
        ends_at=None if end is None else _belgian(end),
        lines=_union([], [n for line in wire.lines if (n := names[line.key]) is not None]),
        stop_ids=[stop_id],
        platforms=[] if platform is None else [platform],
    )


def _belgian(value: datetime) -> datetime:
    """De Lijn sends Belgian time without an offset."""
    return value.replace(tzinfo=BRUSSELS) if value.tzinfo is None else value.astimezone(BRUSSELS)


def _keys(stop: Stop) -> str:
    return "_".join(sorted(p.key for p in stop.platforms))


def _union(first: Iterable[str], second: Iterable[str]) -> list[str]:
    return list(dict.fromkeys((*first, *second)))
