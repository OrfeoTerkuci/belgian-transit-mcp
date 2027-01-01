"""Bus, tram and metro stops, in the form that every operator's own data is turned into."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from belgian_transit_mcp.errors import InvalidInputError, NotFoundError
from belgian_transit_mcp.names import ALL_WORDS, EXACT

if TYPE_CHECKING:
    from belgian_transit_mcp.stop_models import StopDeparture

type Operator = Literal["De Lijn", "STIB/MIVB"]

MAX_OPTIONS = 12

JUST_LEFT = timedelta(minutes=1)
"""A departure stays in the list this long after its live time."""


@dataclass(frozen=True, slots=True)
class Platform:
    """One platform, or one side of the street."""

    key: str
    """What the operator's API needs to find it."""
    number: str
    label: str | None
    latitude: float
    longitude: float


@dataclass(frozen=True, slots=True)
class Stop:
    operator: Operator
    name: str
    platforms: tuple[Platform, ...]


@dataclass(frozen=True, slots=True)
class StopSearch:
    """What a search at one operator found, best match first."""

    operator: Operator
    matches: tuple[tuple[Stop, float], ...]
    """Stops with the words of the query in their name, and how well they match."""
    similar: tuple[Stop, ...]
    """Stops that only look or sound alike."""
    complete: bool
    """False if the operator found more than it returned."""


@dataclass(frozen=True, slots=True)
class Ride:
    """One bus or tram, at the stop to get on and at the stop to get off."""

    departure: "StopDeparture"
    arrival: "StopDeparture"


@dataclass(frozen=True, slots=True)
class Rides:
    """The direct rides between two stops."""

    start: str
    end: str
    as_of: datetime
    until: datetime
    """Rides that arrive later than this aren't known yet."""
    rides: tuple[Ride, ...]
    unchecked: tuple[str, ...] = ()
    """Lines that may also go there, but whose rides couldn't be followed to the end."""


def resolve(query: str, searches: Sequence[StopSearch]) -> Stop:
    """The one stop that is meant. Raises if there is none, or if it isn't clear which."""
    if not any(search.matches for search in searches):
        raise _not_found(query, searches)

    exact_at = {s.operator for s in searches if any(score == EXACT for _, score in s.matches)}
    rivals = [
        stop
        for search in searches
        for stop, score in search.matches
        if score == EXACT
        # A full name wins over a longer one, but not over another operator's: "Meir" is a stop in
        # Brussels, and also what people call De Lijn's "Antwerpen Meir".
        or (search.operator not in exact_at and score >= (ALL_WORDS if exact_at else 0))
    ]
    complete = all(search.complete for search in searches if search.matches)
    if len(rivals) == 1 and (exact_at or complete):
        return rivals[0]

    operators = {stop.operator for stop in rivals}
    how = "its full name and its operator" if len(operators) > 1 else "its full name"
    raise InvalidInputError(
        f"{query!r} can be more than one stop. {_options(rivals, searches)} Ask the user which "
        f"one, unless the conversation already makes it clear. Then call again with {how}."
    )


def _not_found(query: str, searches: Sequence[StopSearch]) -> NotFoundError:
    operators = " or ".join(search.operator for search in searches)
    similar = [stop for search in searches for stop in search.similar]
    if similar:
        return NotFoundError(
            f"No {operators} stop is called {query!r}. Similar names. {_options(similar, searches)}"
        )
    how = {
        "De Lijn": "De Lijn names are Dutch, with the town first, e.g. Gent Korenmarkt.",
        "STIB/MIVB": "STIB/MIVB names are French or Dutch, without the town, e.g. Bourse or Beurs.",
    }
    return NotFoundError(
        f"No {operators} stop matches {query!r}. {' '.join(how[s.operator] for s in searches)}"
    )


def _options(stops: Collection[Stop], searches: Sequence[StopSearch]) -> str:
    """The stops of each operator, such as "De Lijn: Gent Zuid; Gent Zuidpark."."""
    parts: list[str] = []
    for search in searches:
        names = [stop.name for stop in stops if stop.operator == search.operator]
        if names:
            more = len(names) > MAX_OPTIONS or not search.complete
            listed = "; ".join(names[:MAX_OPTIONS]) + ("; and more" if more else "")
            parts.append(f"{search.operator}: {listed}.")
    return " ".join(parts)
