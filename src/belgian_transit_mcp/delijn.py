"""The De Lijn Open Data API: requests, wire models, and conversion to the output models."""

import logging
import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime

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
from belgian_transit_mcp.errors import ConfigError, NotFoundError, UpstreamError
from belgian_transit_mcp.models import Language
from belgian_transit_mcp.names import normalise_line
from belgian_transit_mcp.stop_models import (
    StopBoard,
    StopDeparture,
    StopMessage,
    StopMessageKind,
    StopMessages,
)
from belgian_transit_mcp.stops import JUST_LEFT, Stop, StopSearch
from belgian_transit_mcp.upstream.cache import LoadingCache
from belgian_transit_mcp.upstream.client import UpstreamClient
from belgian_transit_mcp.upstream.ratelimit import RateLimiter

logger = logging.getLogger(__name__)

MAX_HITS = 100
DEPARTURES_PER_PLATFORM = 50
LINES_PER_REQUEST = 50

# De Lijn answers 400 to a slash, and no stop needs other punctuation to be found.
_NOT_SEARCHABLE = re.compile(r"[^\w\s'-]")

type LineKey = tuple[int, int]
"""Region and internal line number. The number alone isn't unique."""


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
                    d := _departure(wire, names[wire.line_key], stop_id, labels.get(stop_id)),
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


class _Departure(BaseModel):
    # The line's region, which can differ from the one of the stop.
    region: int = Field(alias="entiteitnummer")
    line: int = Field(alias="lijnnummer")
    destination: str | None = Field(alias="bestemming", default=None)
    scheduled: datetime = Field(alias="dienstregelingTijdstip")
    live: datetime | None = Field(alias="real-timeTijdstip", default=None)
    status: str | None = None
    flags: list[str] = Field(alias="predictionStatussen", default=[])

    @property
    def line_key(self) -> LineKey:
        return self.region, self.line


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
    wire: _Departure, line: str | None, stop_id: str, platform: str | None
) -> StopDeparture:
    cancelled = wire.status == "CANCELLED" or "GESCHRAPT" in wire.flags
    live = None if cancelled else wire.live
    delay = None if live is None else round((live - wire.scheduled).total_seconds() / 60)
    return StopDeparture(
        operator="De Lijn",
        line=line,
        destination=wire.destination,
        stop_id=stop_id,
        platform=platform,
        scheduled=_belgian(wire.scheduled),
        live=None if live is None else _belgian(live),
        delay_minutes=delay,
        cancelled=cancelled,
    )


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
