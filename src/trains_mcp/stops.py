"""De Lijn stops: one stop per name, instead of one per platform or direction."""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from trains_mcp.errors import InvalidInputError, NotFoundError
from trains_mcp.names import EXACT, normalise, word_score

MAX_OPTIONS = 12

# "Gent Korenmarkt perron 3", "Antwerpen Roosevelt perron Osy", "Mechelen Station perron 15
# (eindhalte)", "Brussel Noord opstaphalte".
_PLATFORM = re.compile(r"\s+(?:perron\s+(\S.*)|(afstaphalte|opstaphalte))$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Platform:
    """One platform, or one side of the street. De Lijn calls this a stop, with its own number."""

    region: int
    number: str
    name: str
    latitude: float
    longitude: float

    @property
    def key(self) -> str:
        return f"{self.region}_{self.number}"

    @property
    def label(self) -> str | None:
        """The "3" in "Gent Korenmarkt perron 3". ``None`` if the name doesn't have one."""
        found = _PLATFORM.search(self.name)
        return None if found is None else found[1] or found[2]

    @property
    def stop_name(self) -> str:
        return _PLATFORM.sub("", self.name)


@dataclass(frozen=True, slots=True)
class DeLijnStop:
    name: str
    platforms: tuple[Platform, ...]


@dataclass(frozen=True, slots=True)
class StopSearch:
    """What a search found, best match first."""

    query: str
    matches: tuple[tuple[DeLijnStop, float], ...]
    """Stops with the words of the query in their name, and how well they match."""
    similar: tuple[DeLijnStop, ...]
    """Other hits. De Lijn also returns stops that only look or sound alike."""
    complete: bool
    """False if De Lijn found more than it returned."""

    def resolve(self) -> DeLijnStop:
        """The one stop that is meant. Raises if there is none, or if it isn't clear which."""
        exact = [stop for stop, score in self.matches if score == EXACT]
        if len(exact) == 1:
            return exact[0]
        if len(self.matches) == 1 and self.complete:
            return self.matches[0][0]
        if self.matches:
            raise InvalidInputError(
                f"{self.query!r} can be more than one stop: "
                f"{_options([stop for stop, _ in self.matches], complete=self.complete)}. "
                "Call again with the full name of one of them."
            )
        if self.similar:
            raise NotFoundError(
                f"No De Lijn stop is called {self.query!r}. Similar: "
                f"{_options(self.similar, complete=self.complete)}."
            )
        raise NotFoundError(
            f"No De Lijn stop matches {self.query!r}. Use the Dutch name, with the town first, "
            "e.g. Gent Korenmarkt."
        )


def find_stops(query: str, platforms: Iterable[Platform], *, complete: bool) -> StopSearch:
    by_name: dict[str, list[Platform]] = {}
    for platform in platforms:
        by_name.setdefault(normalise(platform.stop_name), []).append(platform)
    stops = [DeLijnStop(group[0].stop_name, tuple(group)) for group in by_name.values()]
    wanted = normalise(query)
    # Someone who gives the number of a platform gets that platform.
    scores = [
        EXACT
        if query.strip() in {p.number for p in stop.platforms}
        else word_score(wanted, normalise(stop.name))
        for stop in stops
    ]
    scored = sorted(zip(stops, scores, strict=True), key=lambda m: -m[1])
    return StopSearch(
        query=query,
        matches=tuple(m for m in scored if m[1] > 0),
        similar=tuple(stop for stop, score in scored if score == 0),
        complete=complete,
    )


def _options(stops: Sequence[DeLijnStop], *, complete: bool) -> str:
    more = len(stops) > MAX_OPTIONS or not complete
    return "; ".join(s.name for s in stops[:MAX_OPTIONS]) + ("; and more" if more else "")
