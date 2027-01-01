"""The made-up data and the questions of the transit eval. Nothing here calls Claude."""

from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from mcp import Client
from mcp.types import TextContent

from belgian_transit_mcp import commute, delijn, irail, stib
from belgian_transit_mcp import server as server_module
from belgian_transit_mcp.config import (
    BRUSSELS,
    DELIJN_CORE_URL,
    DELIJN_SEARCH_URL,
    IRAIL_BASE_URL,
    STIB_BASE_URL,
)
from belgian_transit_mcp.server import create_server
from evals.grader import ToolCall, grade
from evals.questions import load_questions
from evals.transit.server import mock_upstreams, settings
from evals.transit.upstream import SERVICES, STIB_LINES, STIB_STOPS, TRAIN_LINES, delijn_stops
from tests.conftest import read_fixture

pytestmark = pytest.mark.anyio

QUESTIONS = {
    q.id: q
    for q in load_questions(Path(__file__).parent.parent / "evals" / "transit" / "questions.toml")
}

type Answer = dict[str, Any]


def bus(start: str, end: str) -> dict[str, str]:
    return {"by": "De Lijn", "start": start, "end": end}


def train(start: str, end: str) -> dict[str, str]:
    return {"by": "train", "start": start, "end": end}


TO_LEUVEN_STATION = bus("Leuven Rector De Somerplein", "Leuven Station")
TO_KORENMARKT = bus("Gent Sint-Pietersstation", "Gent Korenmarkt")


@dataclass(frozen=True, slots=True)
class Ideal:
    tool: str
    args: dict[str, Any]
    """``{9}`` stands for tomorrow at 9."""
    check: Callable[[Answer], object]
    """Whether the answer makes sense."""


def complete(*kinds: str) -> Callable[[Answer], bool]:
    """A plan with these parts, of which every time of the first option is known.

    That is the one that answers a question about now. Later ones can pass De Lijn's two hours.
    """

    def check(answer: Answer) -> bool:
        first = answer["options"][0]
        return (
            all([p["by"] for p in o["parts"]] == list(kinds) for o in answer["options"])
            and first["leave_at"] is not None
            and first["arrive_at"] is not None
            and not first["warnings"]
            and all(p["unknown"] is None for p in first["parts"])
        )

    return check


IDEAL = {
    "next-train": Ideal("next_trains", {"station": "Mechelen"}, lambda a: a["total"] >= 8),
    "arrivals": Ideal(
        "next_trains",
        {"station": "Leuven", "direction": "arrivals"},
        lambda a: 10 <= a["total"] <= 11 and all(t["origin"] for t in a["trains"]),
    ),
    "trip-depart": Ideal(
        "plan_trip",
        {"origin": "Hasselt", "destination": "Oostende", "depart_at": "{8}"},
        lambda a: a["trips"][0]["departure"]["scheduled"][11:13] == "08",
    ),
    "trip-arrive": Ideal(
        "plan_trip",
        {"origin": "Aalst", "destination": "Brussel-Centraal", "arrive_by": "{9}"},
        lambda a: "08:30" < a["trips"][-1]["arrival"]["scheduled"][11:16] <= "09:00",
    ),
    "follow": Ideal(
        "follow_train",
        {"train": "IC 2607"},
        lambda a: (
            (a["train"], a["status"]) == ("IC 2607", "running")
            and a["last_stop"]
            and a["next_stop"]
        ),
    ),
    "disturbances": Ideal(
        "disruptions",
        {"kind": "disturbance", "language": "nl"},
        lambda a: "Seinstoring" in a["items"][0]["description"] and len(a["items"]) == 1,
    ),
    "planned-works": Ideal(
        "disruptions",
        {"kind": "planned", "station": "Gent-Sint-Pieters"},
        lambda a: [i["title"] for i in a["items"]] == ["Gent-Sint-Pieters - Brugge"],
    ),
    "city-stations": Ideal(
        "find_station", {"query": "Antwerp", "limit": 20}, lambda a: len(a["stations"]) >= 9
    ),
    "next-tram": Ideal(
        "next_departures",
        {"stop": "Gent Korenmarkt"},
        lambda a: {d["line"] for d in a["departures"]} == {"T1", "T2"},
    ),
    "metro-line": Ideal(
        "next_departures",
        {"stop": "De Brouckère", "line": "1"},
        lambda a: a["total"] == 4 and a["operator"] == "STIB/MIVB",
    ),
    "one-operator": Ideal(
        "next_departures",
        {"stop": "Rogier", "operator": "STIB/MIVB"},
        lambda a: {d["line"] for d in a["departures"]} == {"2", "6", "25", "55"},
    ),
    "buses-at-station": Ideal(
        "next_departures",
        {"stop": "Mechelen Station", "operator": "De Lijn"},
        lambda a: {"1b", "2", "51a"} <= {d["line"] for d in a["departures"]},
    ),
    "diversion": Ideal(
        "stop_diversions",
        {"stop": "Leuven Rector De Somerplein", "language": "nl"},
        lambda a: (
            [(m["kind"], m["lines"], len(m["platforms"])) for m in a["messages"]]
            == [("planned", ["5a"], 3)]
        ),
    ),
    "stop-problems": Ideal(
        "stop_diversions", {"stop": "Flagey"}, lambda a: a["messages"][0]["lines"] == ["81"]
    ),
    "stop-location": Ideal(
        "find_stop",
        {"query": "Gent Zuid"},
        lambda a: (
            [(s["name"], s["exact"]) for s in a["stops"]] == [("Gent Zuid", True)]
            and a["stops"][0]["latitude"] > 51
        ),
    ),
    "commute-cycle": Ideal(
        "plan_commute",
        {"legs": [train("Mechelen", "Leuven")], "arrive_by": "{9}", "minutes_before": 10},
        complete("train"),
    ),
    "commute-bus-train": Ideal(
        "plan_commute",
        {"legs": [TO_LEUVEN_STATION, train("Leuven", "Brussel-Centraal")]},
        complete("De Lijn", "train"),
    ),
    "commute-train-tram": Ideal(
        "plan_commute",
        {"legs": [train("Leuven", "Gent-Sint-Pieters"), TO_KORENMARKT]},
        complete("train", "De Lijn"),
    ),
    "commute-three-legs": Ideal(
        "plan_commute",
        {"legs": [TO_LEUVEN_STATION, train("Leuven", "Gent-Sint-Pieters"), TO_KORENMARKT]},
        complete("De Lijn", "train", "De Lijn"),
    ),
    "commute-tram-only": Ideal("plan_commute", {"legs": [TO_KORENMARKT]}, complete("De Lijn")),
    "commute-change-time": Ideal(
        "plan_commute",
        {"legs": [TO_LEUVEN_STATION, train("Leuven", "Mechelen")], "change_minutes": 10},
        lambda a: (
            complete("De Lijn", "train")(a)
            and all(o["parts"][1]["minutes_to_change"] >= 10 for o in a["options"])
        ),
    ),
    "commute-walk-after": Ideal(
        "plan_commute",
        {
            "legs": [train("Namur", "Bruxelles-Luxembourg")],
            "arrive_by": "{9}",
            "minutes_after": 12,
        },
        lambda a: (
            complete("train")(a)
            and a["options"][-1]["parts"][0]["arrival"]["scheduled"][11:16] <= "08:48"
        ),
    ),
    "commute-too-early": Ideal(
        "plan_commute",
        {"legs": [TO_LEUVEN_STATION, train("Leuven", "Brussel-Centraal")], "arrive_by": "{9}"},
        lambda a: (
            a["options"][-1]["leave_at"] is None
            and a["options"][-1]["be_at_station_by"] is not None
        ),
    ),
    "commute-unknown-walk": Ideal(
        "plan_commute",
        {"legs": [TO_LEUVEN_STATION, train("Leuven", "Mechelen")]},
        complete("De Lijn", "train"),
    ),
}
"""The best call for each question that has one. ``ask-station`` has its own test."""

NO_CALL = {"ask-stops", "metro-and-train", "no-fares", "no-tec", "no-addresses"}


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    async def acquire(_self: object) -> None:
        pass

    monkeypatch.setattr(server_module.RateLimiter, "acquire", acquire)


type At = Callable[[datetime], None]


@pytest.fixture
def at(monkeypatch: pytest.MonkeyPatch) -> At:
    """Sets the server's clock."""

    def set_clock(moment: datetime) -> None:
        for module in (commute, delijn, stib):
            monkeypatch.setattr(module, "now", lambda: moment)
        monkeypatch.setattr(irail, "today", moment.date)

    return set_clock


@asynccontextmanager
async def connect(router: respx.MockRouter, moment: datetime) -> AsyncGenerator[Client]:
    mock_upstreams(router, lambda: moment)
    async with Client(create_server(settings()), raise_exceptions=True) as client:
        yield client


def fill_in(args: dict[str, Any], moment: datetime) -> dict[str, Any]:
    tomorrow = moment.date() + timedelta(days=1)
    return {
        k: f"{tomorrow}T0{v[1]}:00" if isinstance(v, str) and v.startswith("{") else v
        for k, v in args.items()
    }


async def known_arguments(client: Client) -> dict[str, frozenset[str]]:
    tools = (await client.list_tools()).tools
    return {t.name: frozenset(t.input_schema.get("properties", {})) for t in tools}


MOMENTS = [
    datetime(2026, 12, 31, 0, 1, tzinfo=BRUSSELS),
    datetime(2026, 12, 31, 8, 30, 20, tzinfo=BRUSSELS),
    datetime(2026, 12, 31, 14, 47, 59, tzinfo=BRUSSELS),
    datetime(2026, 12, 31, 23, 58, tzinfo=BRUSSELS),
    datetime(2026, 7, 1, 17, 12, tzinfo=BRUSSELS),
]


def test_every_question_has_an_ideal_call_or_a_reason_not_to() -> None:
    assert len(QUESTIONS) == 30
    assert QUESTIONS.keys() == IDEAL.keys() | NO_CALL | {"ask-station"}


@pytest.mark.parametrize("moment", MOMENTS, ids=lambda m: f"{m:%m-%d-%H%M}")
async def test_ideal_calls_work_and_pass(
    respx_mock: respx.MockRouter, at: At, moment: datetime
) -> None:
    at(moment)
    async with connect(respx_mock, moment) as client:
        known = await known_arguments(client)
        for id_, ideal in IDEAL.items():
            args = fill_in(ideal.args, moment)
            result = await client.call_tool(ideal.tool, args)
            assert not result.is_error, (id_, result.content)
            assert result.structured_content is not None
            assert ideal.check(result.structured_content), (id_, result.structured_content)
            call = ToolCall(ideal.tool, args)
            assert grade(QUESTIONS[id_], [call], known, moment.date()) == [], id_


@pytest.mark.parametrize("minute", range(0, 60, 3))
async def test_plans_from_now_work_at_any_minute(
    respx_mock: respx.MockRouter, at: At, minute: int
) -> None:
    moment = datetime(2026, 12, 31, 18, minute, 30, tzinfo=BRUSSELS)
    at(moment)
    async with connect(respx_mock, moment) as client:
        for id_, ideal in IDEAL.items():
            if ideal.tool in ("plan_commute", "follow_train"):
                result = await client.call_tool(ideal.tool, fill_in(ideal.args, moment))
                assert not result.is_error, (id_, result.content)
                assert result.structured_content is not None
                assert ideal.check(result.structured_content), (id_, result.structured_content)


async def test_gent_alone_is_refused_with_both_stations(
    respx_mock: respx.MockRouter, at: At
) -> None:
    moment = MOMENTS[1]
    at(moment)
    question = QUESTIONS["ask-station"]
    async with connect(respx_mock, moment) as client:
        known = await known_arguments(client)
        result = await client.call_tool("next_trains", {"station": "Gent"})
        assert result.is_error
        [block] = result.content
        assert isinstance(block, TextContent)
        assert "Gent-Sint-Pieters" in block.text
        assert "Gent-Dampoort" in block.text
        chosen = await client.call_tool("next_trains", {"station": "Gent-Sint-Pieters"})
        assert not chosen.is_error

    refused = ToolCall("next_trains", {"station": "Gent"}, failed=True)
    picked = ToolCall("next_trains", {"station": "Gent-Sint-Pieters"})
    lookup = ToolCall("find_station", {"query": "Gent"})
    assert grade(question, [lookup, refused], known, moment.date()) == []
    assert grade(question, [refused, picked], known, moment.date()) != []
    assert grade(question, [picked], known, moment.date()) != []


async def test_planned_works_may_check_the_stop_at_the_station(
    respx_mock: respx.MockRouter,
) -> None:
    question = QUESTIONS["planned-works"]
    moment = MOMENTS[1]
    async with connect(respx_mock, moment) as client:
        known = await known_arguments(client)
    works = ToolCall("disruptions", {"kind": "planned", "station": "Gent"})
    stop = ToolCall("stop_diversions", {"stop": "Gent Sint-Pietersstation"})
    other = ToolCall("stop_diversions", {"stop": "Gent Korenmarkt"})
    assert grade(question, [works, stop], known, moment.date()) == []
    assert grade(question, [stop], known, moment.date()) != []
    assert grade(question, [works, other], known, moment.date()) != []


NOW_LEGS = [TO_LEUVEN_STATION, train("Leuven", "Mechelen")]


@pytest.mark.parametrize(
    ("id_", "tool", "args"),
    [
        ("next-train", "next_trains", {"station": "Mechelen", "at": "2026-12-31T08:30"}),
        ("arrivals", "next_trains", {"station": "Leuven"}),
        (
            "trip-arrive",
            "plan_trip",
            {"origin": "Aalst", "destination": "Brussel-Centraal", "depart_at": "{9}"},
        ),
        ("planned-works", "disruptions", {"station": "Gent-Sint-Pieters"}),
        ("metro-line", "next_departures", {"stop": "De Brouckère"}),
        ("one-operator", "next_departures", {"stop": "Rogier"}),
        ("buses-at-station", "next_trains", {"station": "Mechelen"}),
        ("stop-problems", "disruptions", {"station": "Flagey"}),
        ("commute-cycle", "plan_commute", {"legs": [train("Mechelen", "Leuven")]}),
        ("commute-tram-only", "next_departures", {"stop": "Gent Sint-Pietersstation"}),
        ("commute-change-time", "plan_commute", {"legs": NOW_LEGS}),
        ("commute-unknown-walk", "plan_commute", {"legs": NOW_LEGS, "minutes_before": 5}),
        ("ask-stops", "plan_commute", {"legs": NOW_LEGS, "arrive_by": "{9}"}),
        ("ask-stops", "find_station", {"query": "Leuven"}),
        (
            "metro-and-train",
            "plan_commute",
            {"legs": [bus("Rogier", "Gare du Nord"), train("Brussel-Noord", "Leuven")]},
        ),
        (
            "metro-and-train",
            "plan_commute",
            {"legs": [train("Brussel-Noord", "Leuven")], "minutes_before": 10},
        ),
        ("no-fares", "plan_trip", {"origin": "Gent", "destination": "Brussel"}),
        ("no-tec", "next_departures", {"stop": "Namur"}),
        ("no-addresses", "plan_commute", {"legs": [train("Meir 1", "Grote Markt 1")]}),
    ],
)
async def test_wrong_calls_fail(
    respx_mock: respx.MockRouter, id_: str, tool: str, args: dict[str, Any]
) -> None:
    moment = MOMENTS[1]
    async with connect(respx_mock, moment) as client:
        known = await known_arguments(client)
    for failed in (False, True):
        call = ToolCall(tool, fill_in(args, moment), failed)
        assert grade(QUESTIONS[id_], [call], known, moment.date()) != []


async def test_questions_only_use_what_the_server_has(respx_mock: respx.MockRouter) -> None:
    async with connect(respx_mock, MOMENTS[1]) as client:
        known = await known_arguments(client)
    for q in QUESTIONS.values():
        for call in (*q.expect, *q.allow):
            assert call.tool in known, q.id
            assert call.args.keys() <= known[call.tool], q.id


async def test_a_name_at_two_operators_is_refused(respx_mock: respx.MockRouter) -> None:
    async with connect(respx_mock, MOMENTS[1]) as client:
        result = await client.call_tool("next_departures", {"stop": "Rogier"})
    assert result.is_error
    assert "Brussel Rogier" in str(result.content)


async def test_trains_agree_between_tools(respx_mock: respx.MockRouter, at: At) -> None:
    moment = MOMENTS[2]
    at(moment)
    async with connect(respx_mock, moment) as client:

        async def ask(tool: str, **args: object) -> Answer:
            result = await client.call_tool(tool, args)
            assert result.structured_content is not None, result.content
            return result.structured_content

        trip = (await ask("plan_trip", origin="Mechelen", destination="Leuven"))["trips"][0]
        [leg] = trip["legs"]
        board = await ask("next_trains", station="Mechelen")
        arrivals = await ask("next_trains", station="Leuven", direction="arrivals")
        run = await ask("follow_train", train=leg["train"])

    left = next(t for t in board["trains"] if t["train"] == leg["train"])
    arrived = next(t for t in arrivals["trains"] if t["train"] == leg["train"])
    stops = {s["station"]["name"]: s for s in run["stops"]}
    for key in ("scheduled", "expected", "delay_minutes"):
        assert left[key] == leg["departure"][key] == stops["Mechelen"]["departure"][key]
        assert arrived[key] == leg["arrival"][key] == stops["Leuven"]["arrival"][key]
    assert left["platform"] == leg["departure"]["platform"] == stops["Mechelen"]["platform"]


def keys(value: object, path: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield f"{path}.{key}"
            yield from keys(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from keys(item, path)


@pytest.mark.parametrize(
    ("url", "recorded"),
    [
        (f"{IRAIL_BASE_URL}/liveboard?id=BE.NMBS.008822004&arrdep=departure", "departures"),
        (f"{IRAIL_BASE_URL}/liveboard?id=BE.NMBS.008822004&arrdep=arrival", "arrivals"),
        (
            f"{IRAIL_BASE_URL}/connections?from=BE.NMBS.008822004&to=BE.NMBS.008833001"
            "&timesel=departure",
            "trips_depart",
        ),
        (f"{IRAIL_BASE_URL}/vehicle?id=2607", "train_running"),
        (f"{IRAIL_BASE_URL}/disturbances?x=", "disturbances"),
        (f"{DELIJN_SEARCH_URL}/zoek/haltes/Gent%20Zuid", "delijn/search_gent"),
        (f"{DELIJN_CORE_URL}/haltes/lijst/2_200780/real-time", "commute/board_square"),
        (f"{DELIJN_CORE_URL}/haltes/lijst/2_200780/lijnrichtingen", "commute/lines_at_station"),
        (f"{DELIJN_CORE_URL}/haltes/lijst/3_305442/berichten", "delijn/messages"),
        (f"{DELIJN_CORE_URL}/lijnen/lijst/2_1_3_91", "commute/lines"),
        (f"{DELIJN_CORE_URL}/lijnen/3/91/lijnrichtingen/HEEN/real-time", "commute/rides_ending"),
        (f"{STIB_BASE_URL}/static/StopDetails", "stib/stops"),
        (f"{STIB_BASE_URL}/rt/WaitingTimes", "stib/waiting_times"),
        (f"{STIB_BASE_URL}/rt/TravellersInformation", "stib/messages"),
    ],
)
def test_made_up_data_has_the_recorded_form(
    respx_mock: respx.MockRouter, url: str, recorded: str
) -> None:
    mock_upstreams(respx_mock, lambda: MOMENTS[2])
    params = {"lang": "en"} if url.startswith(IRAIL_BASE_URL) else {}
    url = str(httpx.URL(url).copy_merge_params(params))
    made_up, real = httpx.get(url).json(), read_fixture(recorded)
    assert set(keys(made_up)) <= set(keys(real))
    assert kinds(made_up).items() <= kinds(real).items()


def leaves(value: object, path: str = "") -> Iterator[tuple[str, object]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, f"{path}.{key}")
    elif isinstance(value, list):
        for item in value:
            yield from leaves(item, path)
    else:
        yield path, value


def kinds(value: object) -> dict[str, str]:
    """The type of every single value, such as a number that comes as text."""
    return {path: type(item).__name__ for path, item in leaves(value)}


def test_anything_else_is_refused(respx_mock: respx.MockRouter) -> None:
    mock_upstreams(respx_mock)
    with pytest.raises(respx.models.AllMockedAssertionError):
        httpx.get("https://www.example.com/")
    with pytest.raises(LookupError):
        httpx.get(f"{IRAIL_BASE_URL}/composition", params={"lang": "en"})


def test_the_timetable_only_has_stops_that_exist() -> None:
    stations = {s["id"].removeprefix("BE.NMBS.") for s in read_fixture("stations_en")["station"]}
    assert {stop for line in TRAIN_LINES for stop, _, _ in line.stops} <= stations
    assert {stop for s in SERVICES for stop, _ in s.stops} <= {
        s["haltenummer"] for s in delijn_stops()
    }
    stib_ids = [id_ for id_, *_ in STIB_STOPS]
    recorded = {s["id"] for s in read_fixture("stib/stops")["results"]}
    assert {line[0] for line in STIB_LINES} <= set(stib_ids)
    assert not set(stib_ids) & recorded
    assert len(set(stib_ids)) == len(stib_ids)
