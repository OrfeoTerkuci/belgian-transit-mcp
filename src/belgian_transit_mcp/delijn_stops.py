"""De Lijn stops: one stop per name, instead of one per platform or direction."""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from belgian_transit_mcp.names import EXACT, normalise, word_score
from belgian_transit_mcp.stops import Platform, Stop, StopSearch

# "Gent Korenmarkt perron 3", "Antwerpen Roosevelt perron Osy", "Mechelen Station perron 15
# (eindhalte)", "Brussel Noord opstaphalte".
_PLATFORM = re.compile(r"\s+(?:perron\s+(\S.*)|(afstaphalte|opstaphalte))$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DeLijnPlatform:
    """One platform, or one side of the street. De Lijn calls this a stop, with its own number."""

    region: int
    number: str
    name: str
    latitude: float
    longitude: float

    @property
    def label(self) -> str | None:
        """The "3" in "Gent Korenmarkt perron 3". ``None`` if the name doesn't have one."""
        found = _PLATFORM.search(self.name)
        return None if found is None else found[1] or found[2]

    @property
    def stop_name(self) -> str:
        return _PLATFORM.sub("", self.name)


def find_stops(query: str, platforms: Iterable[DeLijnPlatform], *, complete: bool) -> StopSearch:
    by_name: dict[str, list[DeLijnPlatform]] = {}
    for platform in platforms:
        by_name.setdefault(normalise(platform.stop_name), []).append(platform)
    stops = [
        Stop(
            "De Lijn",
            group[0].stop_name,
            tuple(
                Platform(f"{p.region}_{p.number}", p.number, p.label, p.latitude, p.longitude)
                for p in group
            ),
        )
        for group in by_name.values()
    ]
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
        operator="De Lijn",
        matches=tuple(m for m in scored if m[1] > 0),
        similar=tuple(stop for stop, score in scored if score == 0),
        complete=complete,
    )
