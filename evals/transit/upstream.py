"""Made-up answers of iRail, De Lijn and STIB/MIVB, in the form that they really send.

Every ride comes from a fixed timetable that repeats day and night, so there is always something
about to leave, "tomorrow" works too, and a ride has the same times at each of its stops. Stations
and most stops are the recorded ones from ``tests/fixtures/``. The times, trains, lines at each
stop, works and disruptions are made up.
"""

import json
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

from httpx import Response

from belgian_transit_mcp.config import BRUSSELS
from belgian_transit_mcp.names import normalise, similarity

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"

type Clock = Callable[[], datetime]
type Json = dict[str, Any]


def now() -> datetime:
    return datetime.now(BRUSSELS)


@cache
def _fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


# --- Trains ------------------------------------------------------------------------------------

HALF_HOUR = 1800
TRAINS_A_DAY = 48
NOW_RUNNING = 7
"""Of every line, the train whose number ends in 07 (or 57 the other way) is on its way now."""

_HASSELT = "008831005"
_DIEST = "008831401"
_AARSCHOT = "008833209"
_LEUVEN = "008833001"
_LANDEN = "008833605"
_LIEGE = "008841004"
_BRUSSELS_NORTH = "008812005"
_BRUSSELS_CENTRAL = "008813003"
_BRUSSELS_SOUTH = "008814001"
_BRUSSELS_LUXEMBOURG = "008811304"
_BRUSSELS_SCHUMAN = "008811916"
_GHENT = "008892007"
_BRUGES = "008891009"
_OSTEND = "008891702"
_AALST = "008895000"
_DENDERLEEUW = "008895802"
_ANTWERP = "008821006"
_BERCHEM = "008821121"
_MECHELEN = "008822004"
_NAMUR = "008863008"


@dataclass(frozen=True, slots=True)
class _TrainLine:
    """A train every half hour, in one direction."""

    kind: str
    series: int
    phase: int
    """Minutes past the hour and the half hour at which it leaves its first station."""
    stops: tuple[tuple[str, int, int], ...]
    """Station, and minutes from the start to the arrival and the departure."""
    late: int = 0
    """Minutes of delay of the trains around now."""


def _both_ways(line: _TrainLine, phase_back: int) -> tuple[_TrainLine, _TrainLine]:
    total = line.stops[-1][1]
    back = tuple((s, total - leave, total - arrive) for s, arrive, leave in reversed(line.stops))
    return line, _TrainLine(line.kind, line.series + 50, phase_back, back)


TRAIN_LINES = (
    *_both_ways(
        _TrainLine(
            "IC",
            1500,
            8,
            (
                (_HASSELT, 0, 0),
                (_DIEST, 13, 14),
                (_AARSCHOT, 23, 24),
                (_LEUVEN, 35, 37),
                (_BRUSSELS_NORTH, 54, 55),
                (_BRUSSELS_CENTRAL, 59, 60),
                (_BRUSSELS_SOUTH, 64, 67),
                (_GHENT, 95, 98),
                (_BRUGES, 121, 123),
                (_OSTEND, 137, 137),
            ),
        ),
        11,
    ),
    *_both_ways(
        _TrainLine(
            "IC",
            500,
            0,
            (
                (_LEUVEN, 0, 0),
                (_BRUSSELS_NORTH, 17, 18),
                (_BRUSSELS_CENTRAL, 22, 23),
                (_BRUSSELS_SOUTH, 27, 30),
                (_GHENT, 58, 58),
            ),
        ),
        21,
    ),
    *_both_ways(
        _TrainLine(
            "IC",
            2600,
            5,
            (
                (_ANTWERP, 0, 0),
                (_BERCHEM, 5, 6),
                (_MECHELEN, 20, 22),
                (_LEUVEN, 46, 49),
                (_LANDEN, 72, 73),
                (_LIEGE, 100, 100),
            ),
            late=2,
        ),
        17,
    ),
    *_both_ways(
        _TrainLine(
            "S1",
            1700,
            14,
            (
                (_ANTWERP, 0, 0),
                (_BERCHEM, 6, 7),
                (_MECHELEN, 30, 31),
                (_BRUSSELS_NORTH, 55, 56),
                (_BRUSSELS_CENTRAL, 60, 61),
                (_BRUSSELS_SOUTH, 65, 65),
            ),
            late=3,
        ),
        3,
    ),
    *_both_ways(
        _TrainLine(
            "IC",
            3400,
            19,
            (
                (_GHENT, 0, 0),
                (_AALST, 25, 26),
                (_DENDERLEEUW, 33, 34),
                (_BRUSSELS_SOUTH, 48, 51),
                (_BRUSSELS_CENTRAL, 55, 56),
                (_BRUSSELS_NORTH, 60, 60),
            ),
        ),
        25,
    ),
    *_both_ways(
        _TrainLine(
            "IC",
            2100,
            12,
            ((_NAMUR, 0, 0), (_BRUSSELS_LUXEMBOURG, 52, 53), (_BRUSSELS_SCHUMAN, 56, 56)),
        ),
        6,
    ),
)


@dataclass(frozen=True, slots=True)
class _Train:
    line: _TrainLine
    number: int
    start: int
    delay: int
    """In seconds."""

    @property
    def name(self) -> str:
        return f"{self.line.kind} {self.number}"

    @property
    def vehicle(self) -> Json:
        id_ = f"{self.line.kind}{self.number}"
        return {
            "name": f"BE.NMBS.{id_}",
            "shortname": self.name,
            "number": str(self.number),
            "type": self.line.kind,
            "locationX": "0",
            "locationY": "0",
            "@id": f"http://irail.be/vehicle/{id_}",
        }

    def position(self, station: str) -> int | None:
        return next((i for i, stop in enumerate(self.line.stops) if stop[0] == station), None)

    def arrival(self, i: int) -> int:
        return self.start + self.line.stops[i][1] * 60

    def departure(self, i: int) -> int:
        return self.start + self.line.stops[i][2] * 60

    def platform(self, i: int) -> Json:
        name = str((self.line.series // 50 + i) % 9 + 1)
        return {"platform": name, "platforminfo": {"name": name, "normal": "1"}}


class IRail:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._opened = int(clock().timestamp())

    def answer(self, path: str, params: Mapping[str, str]) -> Response:
        lang = params["lang"] if params["lang"] in ("nl", "fr") else "en"
        match path:
            case "/stations":
                return Response(200, json=_fixture(f"stations_{lang}"))
            case "/liveboard":
                body = self._liveboard(params, lang)
            case "/connections":
                body = self._connections(params, lang)
            case "/vehicle":
                body = self._vehicle(params, lang)
            case "/disturbances":
                body = {"disturbance": _disturbances(self._clock(), params["lang"])}
            case _:
                raise LookupError(f"no made-up answer for iRail's {path}")
        if body is None:
            missing = "unknown_train" if path == "/vehicle" else "no_trip"
            return Response(404, json=_fixture(missing))
        return Response(200, json={"version": "1.4", "timestamp": str(self._now()), **body})

    def _now(self) -> int:
        return int(self._clock().timestamp())

    def _at(self, params: Mapping[str, str]) -> int | None:
        if "date" not in params:
            return None
        return int(_belgian(params["date"], params["time"]).timestamp())

    def _trains(self, line: _TrainLine, since: int, until: int) -> Iterator[_Train]:
        """The trains that leave their first station in this period."""
        phase = line.phase * 60
        # Numbers count from here, so that "IC 2607" is always on its way. The same train can
        # therefore have another number in another run, but never within one.
        # The latest that left at least a quarter of an hour before the server started.
        running = (self._opened - 900 - phase) // HALF_HOUR
        for slot in range(-(-(since - phase) // HALF_HOUR), (until - phase) // HALF_HOUR + 1):
            number = line.series + (slot - running + NOW_RUNNING) % TRAINS_A_DAY
            late = line.late * 60 if -4 <= slot - running <= 4 else 0
            yield _Train(line, number, slot * HALF_HOUR + phase, late)

    def _all_trains(self, since: int, until: int) -> Iterator[_Train]:
        for line in TRAIN_LINES:
            yield from self._trains(line, since - 4 * 3600, until)

    def _liveboard(self, params: Mapping[str, str], lang: str) -> Json:
        station = params["id"].removeprefix("BE.NMBS.")
        leaving = params["arrdep"] == "departure"
        at = self._at(params)
        since = self._now() if at is None else at
        until = since + (3600 if at is None else 12 * 3600)
        found: list[tuple[int, _Train, int]] = []
        for train in self._all_trains(since, until):
            i = train.position(station)
            if i is None or i == (len(train.line.stops) - 1 if leaving else 0):
                continue
            time = train.departure(i) if leaving else train.arrival(i)
            # Without a time, trains that should have been gone but are late are still there.
            if since <= time + (train.delay if at is None else 0) and time < until:
                found.append((time, train, i))
        found.sort(key=lambda f: (f[0], f[1].number))
        kind, passed = ("departure", "left") if leaving else ("arrival", "arrived")
        trains = [
            {
                "id": str(n),
                **_station(train.line.stops[-1 if leaving else 0][0], lang),
                "time": str(time),
                "delay": str(train.delay),
                "canceled": "0",
                passed: "0",
                "isExtra": "0",
                "vehicle": train.vehicle["name"],
                "vehicleinfo": train.vehicle,
                **train.platform(i),
            }
            for n, (time, train, i) in enumerate(found[:50])
        ]
        return {
            **_station(station, lang),
            f"{kind}s": {"number": str(len(trains)), kind: trains},
        }

    def _connections(self, params: Mapping[str, str], lang: str) -> Json | None:
        origin, destination = (params[p].removeprefix("BE.NMBS.") for p in ("from", "to"))
        at = self._at(params) or self._now()
        by_departure = params["timesel"] == "departure"
        since, until = (at, at + 4 * 3600) if by_departure else (at - 4 * 3600, at)
        found: list[tuple[int, _Train, int, int]] = []
        for train in self._all_trains(since, until):
            i, j = train.position(origin), train.position(destination)
            if i is None or j is None or i >= j:
                continue
            time = train.departure(i) if by_departure else train.arrival(j)
            if since <= time <= until:
                found.append((time, train, i, j))
        if not found:
            return None
        found.sort(key=lambda f: (f[0], f[1].number))
        kept = found[:6] if by_departure else found[-6:]
        return {
            "connection": [
                {
                    "id": str(n),
                    "departure": self._end(train, i, lang, leaving=True),
                    "arrival": self._end(train, j, lang, leaving=False),
                    "duration": str(train.arrival(j) - train.departure(i)),
                    "remarks": {"number": "0", "remark": []},
                    "alerts": {"number": "0", "alert": []},
                }
                for n, (_, train, i, j) in enumerate(kept)
            ]
        }

    def _end(self, train: _Train, i: int, lang: str, *, leaving: bool) -> Json:
        time = train.departure(i) if leaving else train.arrival(i)
        passed = time + train.delay < self._now()
        return {
            "delay": str(train.delay),
            **_station(train.line.stops[i][0], lang),
            "time": str(time),
            "vehicle": train.vehicle["name"],
            "vehicleinfo": train.vehicle,
            **train.platform(i),
            "canceled": "0",
            "direction": {"name": _station(train.line.stops[-1][0], lang)["station"]},
            "left" if leaving else "arrived": str(int(passed)),
            "walking": "0",
        }

    def _vehicle(self, params: Mapping[str, str], lang: str) -> Json | None:
        digits = re.sub(r"^[A-Z]+", "", params["id"])
        moment = self._clock()
        if (day := params.get("date")) is None:
            since, until = self._now() - 12 * 3600, self._now() + 12 * 3600
        else:
            since = int(_belgian(day, "0000").timestamp())
            until = since + 86399
        same = [
            t
            for line in TRAIN_LINES
            for t in self._trains(line, since, until)
            if str(t.number) == digits
        ]
        if not same:
            return None
        train = min(same, key=lambda t: abs(t.start - moment.timestamp()))
        stops: list[Json] = []
        for i, (station, _, _) in enumerate(train.line.stops):
            arrival, departure = train.arrival(i), train.departure(i)
            first, last = i == 0, i == len(train.line.stops) - 1
            stops.append(
                {
                    "id": str(i),
                    **_station(station, lang),
                    "time": str(departure),
                    **train.platform(i),
                    "scheduledDepartureTime": str(departure),
                    "scheduledArrivalTime": str(arrival),
                    "delay": str(train.delay),
                    "canceled": "0",
                    "departureDelay": "0" if last else str(train.delay),
                    "departureCanceled": "0",
                    "arrivalDelay": "0" if first else str(train.delay),
                    "arrivalCanceled": "0",
                    "left": str(int(not last and departure + train.delay < self._now())),
                    "arrived": str(int(arrival + train.delay < self._now())),
                    "isExtraStop": "0",
                }
            )
        return {
            "vehicle": train.vehicle["name"],
            "vehicleinfo": train.vehicle,
            "stops": {"number": str(len(stops)), "stop": stops},
        }


def _belgian(day: str, time: str) -> datetime:
    return datetime.strptime(f"{day}{time}", "%d%m%y%H%M").replace(tzinfo=BRUSSELS)


@cache
def _stations(lang: str) -> dict[str, Json]:
    return {s["id"]: s for s in _fixture(f"stations_{lang}")["station"]}


def _station(number: str, lang: str) -> Json:
    station = _stations(lang)[f"BE.NMBS.{number}"]
    return {
        "station": station["name"],
        "stationinfo": {"@id": f"http://irail.be/stations/NMBS/{number}", **station},
    }


def _disturbances(moment: datetime, lang: str) -> list[Json]:
    saturday = moment + timedelta(days=(5 - moment.weekday()) % 7 + 14)
    weekend = f"{saturday:%d/%m} - {saturday + timedelta(days=1):%d/%m}"
    texts: Mapping[str, tuple[str, str, str]] = {
        "en": (
            "Signal failure between Dinant and Namur. Delays of up to 15 minutes are possible.",
            f"During the weekend of {weekend} Infrabel is working on the track. Some trains "
            "between Gent-Sint-Pieters and Brugge are replaced by buses.",
            f"During the weekend of {weekend} Infrabel is working on the track. Buses replace "
            "the L trains between Tamines and Charleroi-Central.",
        ),
        "nl": (
            "Seinstoring tussen Dinant en Namen. Vertragingen tot 15 minuten zijn mogelijk.",
            f"Tijdens het weekend van {weekend} werkt Infrabel aan het spoor. Bussen vervangen een "
            "deel van de treinen tussen Gent-Sint-Pieters en Brugge.",
            f"Tijdens het weekend van {weekend} werkt Infrabel aan het spoor. Bussen vervangen de "
            "L-treinen tussen Tamines en Charleroi-Central.",
        ),
        "fr": (
            "Panne de signalisation entre Dinant et Namur. Retards possibles jusqu'à 15 minutes.",
            f"Pendant le week-end du {weekend}, Infrabel travaille sur la voie. Des bus remplacent "
            "une partie des trains entre Gand-Saint-Pierre et Bruges.",
            f"Pendant le week-end du {weekend}, Infrabel travaille sur la voie. Des bus remplacent "
            "les trains L entre Tamines et Charleroi-Central.",
        ),
    }
    titles = (
        ("disturbance", "Dinant - Namur / Namen"),
        ("planned", "Gent-Sint-Pieters - Brugge"),
        ("planned", "Tamines - Charleroi-Central"),
    )
    published = int((moment - timedelta(minutes=40)).timestamp())
    return [
        {
            "id": str(i),
            "title": title,
            "description": text,
            "type": kind,
            "link": "https://www.belgiantrain.be/",
            "timestamp": str(published),
            "richtext": text,
            "descriptionLinks": {"number": "0", "descriptionLink": []},
        }
        for i, ((kind, title), text) in enumerate(
            zip(titles, texts.get(lang, texts["en"]), strict=True)
        )
    ]


# --- De Lijn -----------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Line:
    region: int
    number: int
    public: str
    kind: str = "BUS"

    @property
    def ref(self) -> Json:
        return {"entiteitnummer": str(self.region), "lijnnummer": str(self.number)}


@dataclass(frozen=True, slots=True)
class _Service:
    """One line in one direction."""

    line: _Line
    direction: str
    description: str
    destination: str
    period: int
    """Minutes between two rides."""
    phase: int
    """Minutes past the hour of one of them, at the first stop here."""
    stops: tuple[tuple[str, int], ...]
    """Stop, and minutes from the first one."""
    late: int = 0
    """Seconds of delay of the rides that leave within half an hour."""
    ends_here: bool = False
    """Whether the last stop here is the end of the line."""


_T1 = _Line(2, 1, "T1", "TRAM")
_T2 = _Line(2, 2, "T2", "TRAM")
_LEUVEN_1 = _Line(3, 1, "1")
_LEUVEN_91 = _Line(3, 91, "91")
_LEUVEN_5A = _Line(3, 5, "5a")

SERVICES = (
    # Gent: a tram between the station and Korenmarkt, and one between Korenmarkt and Zuid.
    _Service(
        *(_T1, "HEEN", "Flanders Expo - Gent - Evergem", "Evergem Brielken"),
        period=6,
        phase=1,
        stops=(("204911", 0), ("200552", 9)),
        late=60,
    ),
    _Service(
        *(_T1, "TERUG", "Evergem - Gent - Flanders Expo", "Gent Flanders Expo"),
        period=6,
        phase=4,
        stops=(("200780", 0), ("204912", 9)),
    ),
    _Service(
        *(_T2, "HEEN", "Gent - Zwijnaarde", "Zwijnaarde Bibliotheek"),
        period=10,
        phase=3,
        stops=(("200781", 0), ("200901", 6)),
    ),
    _Service(
        *(_T2, "TERUG", "Zwijnaarde - Gent", "Gent Korenmarkt"),
        period=10,
        phase=8,
        stops=(("200902", 0), ("200781", 6)),
        ends_here=True,
    ),
    # Leuven: two lines from the square to the station, one of which ends there, and one back.
    _Service(
        *(_LEUVEN_1, "HEEN", "Bertem - Leuven - Kessel-Lo", "Kessel-Lo Sparrenboslaan"),
        period=12,
        phase=2,
        stops=(("305442", 0), ("303124", 4)),
        late=60,
    ),
    _Service(
        *(_LEUVEN_91, "HEEN", "Brussel - Leuven", "Leuven Station"),
        period=12,
        phase=8,
        stops=(("305442", 0), ("304909", 4)),
        ends_here=True,
    ),
    _Service(
        *(_LEUVEN_1, "TERUG", "Kessel-Lo - Leuven - Bertem", "Bertem Alsemberg"),
        period=12,
        phase=5,
        stops=(("303126", 0), ("305443", 4)),
    ),
    _Service(
        *(_LEUVEN_5A, "TERUG", "Heverlee - Leuven - Bierbeek", "Bierbeek Sint-Kamillus"),
        period=30,
        phase=9,
        stops=(("303128", 0),),
    ),
    # Mechelen
    _Service(
        *(_Line(1, 901, "1b"), "HEEN", "Station - Nekkerspoel - Pasbrug", "Mechelen Pasbrug"),
        period=15,
        phase=2,
        stops=(("105169", 0), ("105192", 12)),
        late=120,
    ),
    _Service(
        *(_Line(1, 902, "2"), "HEEN", "AZ Sint-Maarten - Station - Gandhi", "Mechelen Gandhi"),
        period=20,
        phase=7,
        stops=(("105221", 0),),
    ),
    _Service(
        *(_Line(1, 510, "51a"), "HEEN", "Mechelen - Heist-op-den-Berg - Geel", "Geel Station"),
        period=30,
        phase=11,
        stops=(("108056", 0),),
    ),
    # Stops whose name also fits another operator, or a street.
    _Service(
        *(_Line(3, 232, "232"), "HEEN", "Brussel - Grimbergen", "Grimbergen Verbrande Brug"),
        period=30,
        phase=13,
        stops=(("300901", 0),),
    ),
    _Service(
        *(_Line(1, 3, "T3", "TRAM"), "HEEN", "Antwerpen - Merksem", "Merksem Keizershoek"),
        period=8,
        phase=5,
        stops=(("102670", 0), ("100901", 2)),
    ),
)

_MADE_UP_STOPS = (
    ("2", "200901", "Gent Zuid perron 1", 51.0473, 3.7311),
    ("2", "200902", "Gent Zuid perron 2", 51.0475, 3.7316),
    ("3", "300901", "Brussel Rogier", 50.8556, 4.3588),
    ("1", "100901", "Antwerpen Meir", 51.2183, 4.4093),
)
"""Real places, but their numbers are made up: they weren't recorded."""

DIVERTED = "Leuven Rector De Somerplein"


@cache
def delijn_stops() -> tuple[Json, ...]:
    recorded = [
        hit
        for name in (
            "commute/search_square",
            "commute/search_station",
            "delijn/search_gent",
            "delijn/search_mechelen",
            "delijn/search_korenmarkt",
            "delijn/search_groenplaats",
        )
        for hit in _fixture(name)["haltes"]
    ]
    made_up = [
        {
            "entiteitnummer": region,
            "haltenummer": number,
            "omschrijving": name,
            # De Lijn's search swaps the two.
            "geoCoordinaat": {"latitude": longitude, "longitude": latitude},
            "halteToegankelijkheden": [],
            "hoofdHalte": None,
            "bedieningsTypes": None,
        }
        for region, number, name, latitude, longitude in _MADE_UP_STOPS
    ]
    return tuple({hit["haltenummer"]: hit for hit in (*recorded, *made_up)}.values())


@dataclass(frozen=True, slots=True)
class _Ride:
    service: _Service
    start: datetime
    late: int

    @property
    def trip(self) -> str:
        return str(1 + (self.start.hour * 60 + self.start.minute) // self.service.period)

    def time(self, i: int) -> datetime:
        return self.start + timedelta(minutes=self.service.stops[i][1])

    def passing(self, i: int) -> Json:
        stop = self.service.stops[i][0]
        line = self.service.line.region * 1000 + self.service.line.number
        scheduled = self.time(i).astimezone(BRUSSELS)
        live = (self.time(i) + timedelta(seconds=self.late)).astimezone(BRUSSELS)
        return {
            "doorkomstId": f"{self.start:%Y-%m-%d}_{line}_{self.trip}_{i + 10}_{stop}",
            "dienstregelingTijdstip": f"{scheduled:%Y-%m-%dT%H:%M:%S}",
            "real-timeTijdstip": f"{live:%Y-%m-%dT%H:%M:%S}",
            "predictionStatussen": ["REALTIME"],
        }


class DeLijn:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._opened = clock()

    def search(self, text: str) -> Response:
        words = normalise(text).split()
        stops = delijn_stops()
        hits = [s for s in stops if s["haltenummer"] == text] or [
            s
            for s in stops
            if words
            and all(
                any(n.startswith(w) for n in normalise(s["omschrijving"]).split()) for w in words
            )
        ]
        # De Lijn also finds names that only look alike.
        hits = hits or [
            s
            for s in stops
            if similarity(" ".join(words), normalise(s["omschrijving"].partition(" perron")[0]))
        ]
        return Response(200, json={"aantalHits": len(hits), "haltes": hits})

    def answer(self, path: str) -> Response:
        match path.strip("/").split("/"):
            case ["haltes", "lijst", keys, "real-time"]:
                entries = [{"halteDoorkomsten": [self._board(s)]} for s in _numbers(keys)]
                return Response(200, json={"halteDoorkomstenLijst": entries})
            case ["haltes", "lijst", keys, "lijnrichtingen"]:
                serving = [_serving(stop) for stop in _numbers(keys)]
                return Response(200, json={"halteLijnrichtingen": serving})
            case ["haltes", "lijst", keys, "berichten"]:
                messages = [self._messages(stop) for stop in _numbers(keys)]
                return Response(200, json={"halteBerichten": messages})
            case ["lijnen", "lijst", keys]:
                return Response(200, json={"lijnen": _line_details(keys)})
            case ["lijnen", region, number, "lijnrichtingen", direction, "real-time"]:
                return Response(200, json=self._rides_of(int(region), int(number), direction))
        raise LookupError(f"no made-up answer for De Lijn's {path}")

    def _rides(self, service: _Service) -> Iterator[_Ride]:
        """The rides that are on their way or leave in the next two hours."""
        moment, period = int(self._clock().timestamp()), service.period * 60
        phase = service.phase * 60
        first = (moment - 1800 - phase) // period
        for slot in range(first, (moment + 7200 - phase) // period + 1):
            start = datetime.fromtimestamp(slot * period + phase, BRUSSELS)
            soon = start - self._opened < timedelta(minutes=30)
            yield _Ride(service, start, service.late if soon else 0)

    def _in_time(self, ride: _Ride, i: int) -> bool:
        moment, scheduled = self._clock(), ride.time(i)
        live = scheduled + timedelta(seconds=ride.late)
        return moment <= live and scheduled <= moment + timedelta(hours=2)

    def _board(self, stop: str) -> Json:
        found: list[Json] = []
        for service in SERVICES:
            for i, (number, _) in enumerate(service.stops):
                # A board only has departures, so not a ride that ends here.
                ends = i == len(service.stops) - 1 and service.ends_here
                if number != stop or ends:
                    continue
                found += [
                    {
                        **ride.passing(i),
                        "entiteitnummer": str(service.line.region),
                        "lijnnummer": service.line.number,
                        "richting": service.direction,
                        "ritnummer": ride.trip,
                        "bestemming": service.destination,
                        "plaatsBestemming": service.destination,
                        "vias": [],
                        "bestemmingKort": service.destination,
                    }
                    for ride in self._rides(service)
                    if self._in_time(ride, i)
                ]
        found.sort(key=lambda d: d["dienstregelingTijdstip"])
        return {"haltenummer": stop, "doorkomsten": found}

    def _rides_of(self, region: int, number: int, direction: str) -> Json:
        rides = [
            {
                "ritnummer": ride.trip,
                "bestemming": service.destination,
                "plaatsBestemming": service.destination,
                "vias": [],
                "bestemmingKort": service.destination,
                "doorkomsten": [
                    {**ride.passing(i), "haltenummer": stop}
                    for i, (stop, _) in enumerate(service.stops)
                ],
            }
            for service in SERVICES
            if (service.line.region, service.line.number, service.direction)
            == (region, number, direction)
            for ride in self._rides(service)
            if self._in_time(ride, len(service.stops) - 1)
        ]
        return {"ritDoorkomsten": rides}

    def _messages(self, stop: str) -> Json:
        here = next(s for s in delijn_stops() if s["haltenummer"] == stop)
        if not here["omschrijving"].startswith(DIVERTED):
            return {"halte": _stop_ref(here), "berichten": []}
        start = self._opened.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=9)
        end = start + timedelta(days=30, hours=23, minutes=59, seconds=59)
        until = f"{end:%d/%m/%y %H:%M}"
        texts = {
            "nederlands": f"Lijn 5a: omleiding door werken -> Geen bediening hier tot {until}",
            "frans": f"Ligne 5a: déviation pour travaux -> Pas de desserte ici jusqu'au {until}",
            "engels": f"Line 5a: diversion because of works -> No service here until {until}",
            "duits": f"Linie 5a: Umleitung wegen Bauarbeiten -> Keine Bedienung hier bis {until}",
        }
        [service] = [s for s in SERVICES if s.line == _LEUVEN_5A]
        message = {
            "id": "00000000-0000-4000-8000-000000000001",
            "titel": {
                "nederlands": "Werken Bondgenotenlaan",
                "frans": "Travaux Bondgenotenlaan",
                "engels": "Works on Bondgenotenlaan",
                "duits": "Bauarbeiten Bondgenotenlaan",
            },
            "omschrijving": texts,
            "omschrijvingMedium": texts,
            "omschrijvingKort": texts,
            "periode": {
                "startDatum": f"{start:%Y-%m-%dT%H:%M:%S}",
                "eindDatum": f"{end:%Y-%m-%dT%H:%M:%S}",
            },
            "lijnrichtingen": [_directed(service)],
            "haltes": [_stop_ref(here)],
            "type": "VOORZIENE_STORING",
            "subType": "WERKEN",
        }
        return {"halte": _stop_ref(here), "berichten": [message]}


def _numbers(keys: str) -> Sequence[str]:
    """The stop numbers in "3_303124_3_303126"."""
    return keys.split("_")[1::2]


def _stop_ref(stop: Json) -> Json:
    return {
        "entiteitnummer": stop["entiteitnummer"],
        "haltenummer": stop["haltenummer"],
        "halteToegankelijkheden": [],
        "hoofdHalte": None,
        "bedieningsTypes": None,
    }


def _directed(service: _Service) -> Json:
    return {**service.line.ref, "richting": service.direction, "omschrijving": service.description}


def _serving(stop: str) -> Json:
    here = next(s for s in delijn_stops() if s["haltenummer"] == stop)
    lines = [_directed(x) for x in SERVICES if stop in {s for s, _ in x.stops}]
    return {"halte": _stop_ref(here), "lijnrichtingen": lines}


def _line_details(keys: str) -> list[Json]:
    parts = [int(part) for part in keys.split("_")]
    wanted = set(zip(parts[::2], parts[1::2], strict=True))
    services = {(s.line.region, s.line.number): s for s in reversed(SERVICES)}
    return [
        {
            **service.line.ref,
            "lijnnummerPubliek": service.line.public,
            "omschrijving": service.description,
            "publiek": True,
            "vervoertype": service.line.kind,
            "bedieningtype": "NORMAAL",
        }
        for key, service in services.items()
        if key in wanted
    ]


# --- STIB/MIVB ---------------------------------------------------------------------------------

STIB_STOPS = (
    ("8041", "DE BROUCKERE", 50.8506, 4.3527),
    ("8042", "DE BROUCKERE", 50.8507, 4.3529),
    ("0611", "DE BROUCKERE", 50.8511, 4.3522),
    ("0616", "DE BROUCKERE", 50.8512, 4.3524),
    ("8371", "ROGIER", 50.8557, 4.3583),
    ("8372", "ROGIER", 50.8558, 4.3585),
    ("6177", "ROGIER", 50.8561, 4.3591),
    ("6178", "ROGIER", 50.8562, 4.3593),
    ("3572", "FLAGEY", 50.8276, 4.3722),
    ("3573", "FLAGEY", 50.8277, 4.3725),
    ("2374", "FLAGEY", 50.8273, 4.3717),
)
"""Id, name (the same in both languages), latitude and longitude. The ids are made up."""

STIB_LINES = (
    ("8041", "1", "GARE DE L'OUEST", "WESTSTATION", 6, 1),
    ("8042", "1", "STOCKEL", "STOKKEL", 6, 4),
    ("8041", "5", "ERASME", "ERASMUS", 6, 3),
    ("8042", "5", "HERRMANN-DEBROUX", "HERRMANN-DEBROUX", 6, 0),
    ("0611", "4", "GARE DU NORD", "NOORDSTATION", 8, 5),
    ("0616", "10", "CHURCHILL", "CHURCHILL", 8, 2),
    ("8371", "2", "SIMONIS", "SIMONIS", 6, 2),
    ("8372", "6", "ROI BAUDOUIN", "KONING BOUDEWIJN", 6, 5),
    ("6177", "25", "BOONDAEL GARE", "BOONDAAL STATION", 10, 4),
    ("6178", "55", "DA VINCI", "DA VINCI", 10, 7),
    ("3572", "81", "MONTGOMERY", "MONTGOMERY", 8, 3),
    ("3573", "81", "MARIUS RENARD", "MARIUS RENARD", 8, 6),
    ("2374", "71", "DELTA", "DELTA", 7, 2),
)
"""Stop, line, destination in French and Dutch, minutes between two, and minutes past the hour."""


class Stib:
    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    def answer(self, path: str) -> Response:
        match path:
            case "/static/StopDetails":
                results = [
                    *_fixture("stib/stops")["results"],
                    *(
                        {
                            "gpscoordinates": _text({"latitude": latitude, "longitude": longitude}),
                            "id": id_,
                            "name": _text({"fr": name, "nl": name}),
                        }
                        for id_, name, latitude, longitude in STIB_STOPS
                    ),
                ]
            case "/rt/WaitingTimes":
                results = [self._waiting(*line) for line in STIB_LINES]
            case "/rt/TravellersInformation":
                results = [self._message()]
            case _:
                raise LookupError(f"no made-up answer for STIB/MIVB's {path}")
        return Response(200, json={"results": results})

    def _waiting(self, stop: str, line: str, fr: str, nl: str, period: int, phase: int) -> Json:
        seconds = period * 60
        slot = (int(self._clock().timestamp()) - phase * 60) // seconds + 1
        times = [
            datetime.fromtimestamp((slot + i) * seconds + phase * 60, BRUSSELS) for i in range(2)
        ]
        passings = [
            {
                "destination": {"fr": fr, "nl": nl},
                "expectedArrivalTime": time.isoformat(timespec="milliseconds"),
                "lineId": line,
            }
            for time in times
        ]
        return {"pointid": stop, "lineid": line, "passingtimes": _text(passings)}

    def _message(self) -> Json:
        until = self._clock() + timedelta(days=12)
        texts = {
            "en": f"Works. Until {until:%d/%m}, tram 81 to MONTGOMERY stops 50 m further on.",
            "fr": f"Travaux. Jusqu'au {until:%d/%m}, l'arrêt du tram 81 vers MONTGOMERY est "
            "déplacé de 50 m.",
            "nl": f"Werken. Tot en met {until:%d/%m} is de halte van tram 81 naar MONTGOMERY 50 m "
            "verplaatst.",
        }
        return {
            "id": "1",
            "content": _text([{"text": [texts], "type": "Description"}]),
            "type": "LongText",
            "lines": _text([{"id": "81"}]),
            "priority": 5,
            "points": _text([{"id": "3572"}]),
        }


def _text(value: object) -> str:
    """STIB/MIVB sends JSON inside strings."""
    return json.dumps(value, ensure_ascii=False)
