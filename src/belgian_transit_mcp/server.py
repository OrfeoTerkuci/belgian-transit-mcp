"""The MCP server: tools and wiring."""

import logging
import sys
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Annotated, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from belgian_transit_mcp import __version__
from belgian_transit_mcp.commute import Planner, Request
from belgian_transit_mcp.commute_models import CommuteLeg, CommutePlan
from belgian_transit_mcp.config import IRAIL_BASE_URL, Settings
from belgian_transit_mcp.credentials import with_stored_key
from belgian_transit_mcp.delijn import DeLijn, build_delijn
from belgian_transit_mcp.errors import (
    ConfigError,
    CredentialStoreError,
    InvalidInputError,
    NotFoundError,
    TransitError,
)
from belgian_transit_mcp.irail import IRail, about_station
from belgian_transit_mcp.log import configure_logging
from belgian_transit_mcp.models import (
    Board,
    Direction,
    DisruptionKind,
    Disruptions,
    Language,
    StationMatch,
    StationMatches,
    TrainRun,
    TripPlan,
)
from belgian_transit_mcp.names import EXACT
from belgian_transit_mcp.operators import Operators, explain
from belgian_transit_mcp.stib import build_stib
from belgian_transit_mcp.stop_models import (
    StopBoard,
    StopMatch,
    StopMatches,
    StopMessages,
    StopPlatform,
)
from belgian_transit_mcp.stops import Operator
from belgian_transit_mcp.times import Day, When, to_brussels
from belgian_transit_mcp.upstream.client import UpstreamClient
from belgian_transit_mcp.upstream.ratelimit import RateLimiter

logger = logging.getLogger(__name__)

INSTRUCTIONS = """\
Belgian trains (SNCB/NMBS), live, from iRail: stations, departures and arrivals, trips between two
stations, one train with all its stops, and disruptions. Station arguments take a name in Dutch,
French or English, or an id, so there is no need to call find_station first. Pass a name on as the
user gave it, such as "Gent", unless the conversation makes clear which station they mean: if it
fits several, the error lists them, so the user can choose. To follow a train, use its name as
next_trains and plan_trip return it, such as "IC 2607".

Also buses, trams and metro: De Lijn in Flanders, if there is a key for it, and STIB/MIVB in
Brussels, from STIB/MIVB's open data. The tools are find_stop, next_departures and stop_diversions,
and each result says which operator it is from. De Lijn stop names are Dutch and start with the
town, such as "Gent Korenmarkt". STIB/MIVB names are French or Dutch, without the town, such as
"Bourse" or "Beurs". If a name fits several stops, the error lists them, so the user can choose.
STIB/MIVB gives no timetable time next to a live one, so never call a departure on time if its delay
is empty.

To get somewhere: plan_trip for a train trip from station to station. plan_commute for when to leave
or arrive with the user's own minutes on foot or by bike, one direct De Lijn line, or a train with
one De Lijn line before it, after it, or both. The user has to say which stations and stops: ask,
don't choose them. It can't plan with STIB/MIVB, change between two buses or trams, or give De
Lijn's times more than about two hours ahead. It saves nothing.

Times are Belgian local time. No addresses, no fares, and no TEC.
"""

READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)


@dataclass(frozen=True, slots=True)
class AppContext:
    irail: IRail
    operators: Operators


def build_irail(settings: Settings) -> IRail:
    client = UpstreamClient(
        "iRail", base_url=IRAIL_BASE_URL, limiter=RateLimiter(settings.rate_per_sec)
    )
    return IRail(
        client,
        live_ttl=settings.live_ttl,
        disruptions_ttl=settings.disruptions_ttl,
        stations_ttl=settings.stations_ttl,
    )


@contextmanager
def reporting_errors() -> Generator[None]:
    """Turn expected failures into MCP tool errors the model can read and act on."""
    try:
        yield
    except TransitError as exc:
        logger.info("tool error", extra={"error": type(exc).__name__})
        raise ToolError(str(exc)) from exc


def _irail(ctx: Context[AppContext]) -> IRail:
    return ctx.request_context.lifespan_context.irail


def _operators(ctx: Context[AppContext]) -> Operators:
    return ctx.request_context.lifespan_context.operators


type StationArgument = Annotated[
    str,
    Field(
        min_length=1,
        description="Station name in Dutch, French or English, or a station id.",
    ),
]
type StopArgument = Annotated[
    str,
    Field(
        min_length=1,
        description=(
            "Name of a stop. For De Lijn in Dutch with the town first, e.g. Gent Korenmarkt. For "
            "STIB/MIVB in French or Dutch without the town, e.g. Bourse or Beurs. Or a stop_id, "
            "for one platform or side of the street."
        ),
    ),
]
type OperatorArgument = Annotated[
    Operator | None,
    Field(
        description=(
            "Only this operator. Leave it out unless the user or an earlier result makes clear "
            "which one: if a name fits stops of both, the error lists them."
        )
    ),
]
type LanguageArgument = Annotated[
    Language, Field(description="Language of station names and messages in the result.")
]


async def find_station(
    query: Annotated[
        str,
        Field(min_length=1, description="All or part of a name. Accents and typos don't matter."),
    ],
    ctx: Context[AppContext],
    limit: Annotated[int, Field(ge=1, le=50, description="Number of stations.")] = 5,
) -> StationMatches:
    """Find railway stations by name, with their id, names in three languages and coordinates.

    Use it to look up a station, or to list the stations of a city. The other tools accept names
    themselves.
    """
    with reporting_errors():
        matches = (await _irail(ctx).stations()).search(query)
        if not matches:
            raise NotFoundError(f"No station matches {query!r}. Try another spelling.")
    return StationMatches(
        query=query,
        total=len(matches),
        stations=[StationMatch(**dict(m.station), exact=m.score == EXACT) for m in matches[:limit]],
    )


async def next_trains(
    station: StationArgument,
    ctx: Context[AppContext],
    direction: Annotated[
        Direction, Field(description="Trains leaving from the station, or arriving at it.")
    ] = "departures",
    at: Annotated[
        When | None,
        Field(description="From this Belgian local time on, e.g. 2026-12-28T09:00. Default: now."),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Number of trains.")] = 10,
    language: LanguageArgument = "en",
) -> Board:
    """Get the next departures or arrivals at a station: delays, cancellations and platforms.

    Without a time it covers the next hour, and trains that are running late. To find trains to a
    given destination, use plan_trip.

    A delay of 0 can also mean that iRail knows nothing about the train. Say that no delay is
    reported, not that the train is on time.
    """
    with reporting_errors():
        when = None if at is None else to_brussels(at)
        irail = _irail(ctx)
        resolved = (await irail.stations()).resolve(station)
        return await irail.board(resolved, direction, when, limit, language)


async def plan_trip(
    origin: StationArgument,
    destination: StationArgument,
    ctx: Context[AppContext],
    depart_at: Annotated[
        When | None,
        Field(
            description=(
                "Leave at or after this Belgian local time, e.g. 2026-12-28T09:00. Default: now."
            )
        ),
    ] = None,
    arrive_by: Annotated[
        When | None,
        Field(description="Arrive at or before this Belgian local time, instead of depart_at."),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=10, description="Number of trips.")] = 5,
    language: LanguageArgument = "en",
) -> TripPlan:
    """Plan a train trip between two stations, with changes, duration, delays and cancellations.

    With arrive_by, the last trip in the result is the latest one that arrives in time.

    A delay of 0 can also mean that iRail knows nothing about the train. Say that no delay is
    reported, not that the train is on time.
    """
    with reporting_errors():
        if depart_at is not None and arrive_by is not None:
            raise InvalidInputError("Give depart_at or arrive_by, not both.")
        given = depart_at if arrive_by is None else arrive_by
        when = None if given is None else to_brussels(given)
        irail = _irail(ctx)
        stations = await irail.stations()
        return await irail.trips(
            stations.resolve(origin),
            stations.resolve(destination),
            "departure" if arrive_by is None else "arrival",
            when,
            limit,
            language,
        )


async def follow_train(
    train: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Type and number as the other tools return them, e.g. IC 2607 or S10 2067. The "
                "number alone also works."
            ),
        ),
    ],
    ctx: Context[AppContext],
    date: Annotated[
        Day | None,
        Field(description="A later day, e.g. 2026-12-28, for the timetable only. Default: today."),
    ] = None,
    language: LanguageArgument = "en",
) -> TrainRun:
    """Follow one train: all its stops with times, delays, platforms and cancellations.

    It says which stop the train reached last and which one is next, not where it is in between.
    iRail finds a train by its number and ignores the type, so check the train in the result.

    A delay of 0 can also mean that iRail knows nothing about the train. Say that no delay is
    reported, not that the train is on time.
    """
    with reporting_errors():
        return await _irail(ctx).train(train, date, language)


async def disruptions(
    ctx: Context[AppContext],
    kind: Annotated[
        Literal["all"] | DisruptionKind,
        Field(description="disturbance for current problems, planned for engineering works."),
    ] = "all",
    station: Annotated[
        str | None,
        Field(
            min_length=1,
            description=(
                "Only messages that mention this station or place. SNCB/NMBS often abbreviates "
                "names, so leave this out if nothing comes back."
            ),
        ),
    ] = None,
    language: LanguageArgument = "en",
) -> Disruptions:
    """Get the current disturbances and planned works on the Belgian railways."""
    with reporting_errors():
        irail = _irail(ctx)
        current = await irail.disruptions(language)
        items = [d for d in current.items if kind in ("all", d.kind)]
        if station is not None:
            index = await irail.stations()
            try:
                names = index.names(index.resolve(station))
            except (InvalidInputError, NotFoundError):
                # A city with several stations, or a place without one, still works as text.
                names = frozenset()
            items = about_station(items, station, names)
    return current.model_copy(update={"items": items})


async def find_stop(
    query: Annotated[
        str, Field(min_length=1, description="All or part of a stop's name, or a stop_id.")
    ],
    ctx: Context[AppContext],
    operator: OperatorArgument = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Number of stops.")] = 5,
) -> StopMatches:
    """Find stops of De Lijn (Flanders) and STIB/MIVB (Brussels metro, trams and buses) by name.

    Returns their platforms and coordinates. Use it to look up a stop, or if another stop tool
    can't tell which one is meant. The other tools accept names themselves. For railway stations,
    use find_station.
    """
    with reporting_errors():
        searches, left_out = await _operators(ctx).search(query, operator)
        # With equal scores, the operators take turns, so a short list isn't all De Lijn.
        found = [(-score, i, m) for s in searches for i, (m, score) in enumerate(s.matches)]
        similar_only = not found
        if similar_only:
            found = [(0.0, i, stop) for s in searches for i, stop in enumerate(s.similar)]
        if not found:
            names = " or ".join(s.operator for s in searches)
            raise NotFoundError(
                f"No {names} stop matches {query!r}. Try another spelling, or a part of the name."
                f"{explain(left_out)}"
            )
        found.sort(key=lambda m: m[:2])
    return StopMatches(
        query=query,
        total=len(found),
        complete=all(s.complete for s in searches),
        similar_only=similar_only,
        stops=[
            StopMatch(
                operator=stop.operator,
                name=stop.name,
                exact=score == -EXACT,
                latitude=stop.platforms[0].latitude,
                longitude=stop.platforms[0].longitude,
                platforms=[
                    StopPlatform(stop_id=p.number, platform=p.label) for p in stop.platforms
                ],
            )
            for score, _, stop in found[:limit]
        ],
        left_out=left_out,
    )


async def next_departures(
    stop: StopArgument,
    ctx: Context[AppContext],
    operator: OperatorArgument = None,
    line: Annotated[
        str | None,
        Field(min_length=1, description="Only this line, as shown on the vehicle, e.g. T1 or 51a."),
    ] = None,
    limit: Annotated[int, Field(ge=1, le=50, description="Number of departures.")] = 10,
) -> StopBoard:
    """Get the next buses, trams and metros at a stop of De Lijn or STIB/MIVB.

    It covers all platforms and directions of the stop: for De Lijn about the next two hours, with
    timetable time, live time and cancellations; for STIB/MIVB only the next two departures per
    line at each platform, usually with only a live time. For trains, use next_trains. If live is
    empty, say that only the timetable time is known. If delay_minutes is empty, the delay isn't
    known: don't say that it's on time.
    """
    with reporting_errors():
        return await _operators(ctx).board(stop, operator, line, limit)


async def stop_diversions(
    stop: StopArgument,
    ctx: Context[AppContext],
    operator: OperatorArgument = None,
    language: LanguageArgument = "en",
) -> StopMessages:
    """Get the current diversions, works and disruptions at one stop of De Lijn or STIB/MIVB.

    For the railways, use disruptions.
    """
    with reporting_errors():
        return await _operators(ctx).messages(stop, operator, language)


async def plan_commute(
    legs: Annotated[
        list[CommuteLeg],
        Field(
            min_length=1,
            max_length=3,
            description=(
                "The route, in order: a train; one De Lijn line; or a train with one De Lijn line "
                "before it, after it, or both. A train trip with changes is one leg."
            ),
        ),
    ],
    ctx: Context[AppContext],
    depart_at: Annotated[
        When | None,
        Field(
            description=(
                "Leave at or after this Belgian local time, e.g. 2026-12-28T09:00. Default: now."
            )
        ),
    ] = None,
    arrive_by: Annotated[
        When | None,
        Field(description="Arrive at or before this Belgian local time, instead of depart_at."),
    ] = None,
    minutes_before: Annotated[
        int,
        Field(ge=0, le=180, description="The user's own minutes to the first stop or station."),
    ] = 0,
    minutes_after: Annotated[
        int,
        Field(ge=0, le=180, description="The user's own minutes from the last stop or station."),
    ] = 0,
    change_minutes: Annotated[
        int,
        Field(
            ge=0,
            le=60,
            description="Minutes needed to change between a stop and a station, each time.",
        ),
    ] = 5,
) -> CommutePlan:
    """Say when to leave to be somewhere on time, or when the user arrives if they leave now.

    It combines a train, De Lijn lines and the user's own minutes on foot or by bike. Don't guess
    those minutes: ask, or leave them out and say so. De Lijn's times go about two hours ahead. For
    later, it plans only the train and says when to be at the station. Not for STIB/MIVB.

    Before a train, each option has the last De Lijn ride that still makes that train, so leave_at
    is the latest time to leave. That isn't the first ride to leave: earlier_rides has the ones
    before it that make the same train.

    Say for each time if it is live, from the timetable, or an estimate. A time without live data
    isn't on time, only unknown. With arrive_by, the last option leaves the latest.
    """
    with reporting_errors():
        context = ctx.request_context.lifespan_context
        return await Planner(context.irail, context.operators).plan(
            Request(
                legs=legs,
                depart_at=None if depart_at is None else to_brussels(depart_at),
                arrive_by=None if arrive_by is None else to_brussels(arrive_by),
                minutes_before=minutes_before,
                minutes_after=minutes_after,
                change_minutes=change_minutes,
            )
        )


def _build_delijn(settings: Settings) -> DeLijn | None:
    if settings.delijn_api_key is None:
        return None
    try:
        return build_delijn(settings.delijn_api_key, settings)
    except ConfigError as exc:
        logger.warning("cannot use De Lijn", extra={"detail": str(exc)})
        return None


def create_server(settings: Settings) -> MCPServer[AppContext]:
    """Build the server. Its HTTP clients are closed when it shuts down, so run it once."""
    irail = build_irail(settings)
    operators = Operators(_build_delijn(settings), build_stib(settings))

    @asynccontextmanager
    async def lifespan(_server: MCPServer[AppContext]) -> AsyncGenerator[AppContext]:
        try:
            yield AppContext(irail=irail, operators=operators)
        finally:
            await irail.aclose()
            await operators.aclose()

    server = MCPServer(
        "belgian-transit-mcp",
        version=__version__,
        instructions=INSTRUCTIONS,
        lifespan=lifespan,
        log_level=settings.log_level,
    )
    for tool in (
        find_station,
        next_trains,
        plan_trip,
        follow_train,
        disruptions,
        find_stop,
        next_departures,
        stop_diversions,
        plan_commute,
    ):
        server.tool(annotations=READ_ONLY)(tool)
    return server


def main() -> None:
    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        configure_logging("INFO")
        logger.error("cannot start: %s", exc)  # noqa: TRY400 - the message is the whole story
        sys.exit(2)

    configure_logging(settings.log_level)
    try:
        settings = with_stored_key(settings)
    except CredentialStoreError as exc:
        logger.info("cannot read a stored De Lijn key", extra={"detail": str(exc)})
    logger.info("starting belgian-transit-mcp", extra={"version": __version__})
    create_server(settings).run()
