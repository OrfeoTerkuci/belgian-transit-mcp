"""plan_commute, through the MCP server: with recorded responses, and with made-up ones for the
cases that a recording doesn't have."""

import json
import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from mcp import Client
from mcp.types import TextContent
from pydantic import SecretStr

from belgian_transit_mcp import commute, delijn
from belgian_transit_mcp.config import (
    BRUSSELS,
    DELIJN_CORE_URL,
    DELIJN_SEARCH_URL,
    IRAIL_BASE_URL,
    Settings,
)
from belgian_transit_mcp.log import configure_logging
from belgian_transit_mcp.server import create_server
from belgian_transit_mcp.upstream.ratelimit import RateLimiter
from tests.conftest import mock_stations, mock_stib, read_fixture

pytestmark = pytest.mark.anyio

SQUARE, STATION = "Leuven Rector De Somerplein", "Leuven Station"
TO_STATION = {"by": "De Lijn", "start": SQUARE, "end": STATION}
FROM_STATION = {"by": "De Lijn", "start": STATION, "end": SQUARE}
TO_BRUSSELS = {"by": "train", "start": "Leuven", "end": "Brussel-Centraal"}
TO_LEUVEN = {"by": "train", "start": "Brussel-Centraal", "end": "Leuven"}

type SetClock = Callable[[str], None]


def moment(clock: str) -> datetime:
    """A time on the evening of the recording, such as "17:05" or "17:05:30"."""
    return datetime.fromisoformat(f"2026-12-30T{clock}").replace(tzinfo=BRUSSELS)


def iso(clock: str) -> str:
    return f"{moment(clock):%Y-%m-%dT%H:%M:%S}+01:00"


@pytest.fixture(autouse=True)
def set_clock(monkeypatch: pytest.MonkeyPatch) -> SetClock:
    async def acquire(_self: object) -> None:
        pass

    def set_to(clock: str) -> None:
        for module in (commute, delijn):
            monkeypatch.setattr(module, "now", lambda: moment(clock))

    monkeypatch.setattr(RateLimiter, "acquire", acquire)
    set_to("17:00")
    return set_to


class World:
    """What De Lijn and iRail answer."""

    def __init__(self, router: respx.MockRouter) -> None:
        self.boards: dict[str, Any] = {"square": [], "station": []}
        self.trains: list[dict[str, Any]] = []
        mock_stations(router)
        mock_stib(router)
        self.search = router.get(url__startswith=f"{DELIJN_SEARCH_URL}/zoek/haltes/").mock(
            side_effect=self._search
        )
        self.board = router.get(url__regex=rf"{DELIJN_CORE_URL}/haltes/lijst/.+/real-time").mock(
            side_effect=self._board
        )
        router.get(url__regex=rf"{DELIJN_CORE_URL}/lijnen/lijst/.+").respond(
            200, json=read_fixture("commute/lines")
        )
        self.serving: dict[str, Any] = {"halteLijnrichtingen": []}
        self.rides: dict[str, Any] = {"ritDoorkomsten": []}
        self.lines_at_stop = router.get(
            url__regex=rf"{DELIJN_CORE_URL}/haltes/lijst/.+/lijnrichtingen"
        ).mock(side_effect=lambda _: httpx.Response(200, json=self.serving))
        self.line_rides = router.get(
            url__regex=rf"{DELIJN_CORE_URL}/lijnen/3/\d+/lijnrichtingen/[A-Z]+/real-time"
        ).mock(side_effect=self._line_rides)
        self.trips = router.get(f"{IRAIL_BASE_URL}/connections").mock(side_effect=self._trips)

    def recorded(self, trips: str) -> None:
        self.boards = {name: read_fixture(f"commute/board_{name}") for name in self.boards}
        self.trains = read_fixture(f"commute/{trips}")["connection"]
        self.serving = read_fixture("commute/lines_at_station")

    def _line_rides(self, request: httpx.Request) -> httpx.Response:
        recorded = "/3/91/lijnrichtingen/HEEN/" in request.url.path
        rides = read_fixture("commute/rides_ending") if recorded else self.rides
        return httpx.Response(200, json=rides)

    def _search(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "Somerplein" in path or "Station" in path:
            name = "square" if "Somerplein" in path else "station"
            return httpx.Response(200, json=read_fixture(f"commute/search_{name}"))
        return httpx.Response(200, json={"aantalHits": 0, "haltes": []})

    def _board(self, request: httpx.Request) -> httpx.Response:
        board = self.boards["square" if "305442" in request.url.path else "station"]
        if isinstance(board, list):
            platforms = [{"haltenummer": number, "doorkomsten": [row]} for number, row in board]
            board = {"halteDoorkomstenLijst": [{"halteDoorkomsten": platforms}]}
        return httpx.Response(200, json=board)

    def _trips(self, _request: httpx.Request) -> httpx.Response:
        timestamp = int(moment("17:00").timestamp())
        return httpx.Response(200, json={"timestamp": timestamp, "connection": self.trains})

    def call(
        self,
        stop: str,
        clock: str,
        *,
        trip: int,
        order: int,
        live: str | None = None,
        cancelled: bool = False,
        number: str | None = None,
    ) -> None:
        """One call of line 1 at a stop."""
        number = number or {"square": "305442", "station": "303132"}[stop]
        row: dict[str, Any] = {
            "doorkomstId": f"2026-12-30_3001_{trip}_{order}_{number}",
            "entiteitnummer": "3",
            "lijnnummer": 1,
            "richting": "HEEN",
            "ritnummer": str(trip),
            "bestemming": "Kessel-Lo",
            "dienstregelingTijdstip": f"2026-12-30T{clock}:00",
            "predictionStatussen": ["GEENREALTIME" if live is None else "REALTIME"],
        }
        if live is not None:
            row["real-timeTijdstip"] = f"2026-12-30T{live}:00"
        if cancelled:
            row |= {"status": "CANCELLED", "predictionStatussen": ["GESCHRAPT", "GEENREALTIME"]}
        self.boards[stop].append((number, row))

    def bus(
        self,
        start: str,
        end: str,
        *,
        back: bool = False,
        late: int | None = None,
        cancelled: bool = False,
    ) -> None:
        """A ride from the square to the station, or back. ``late`` is ``None`` without live."""
        trip = len(self.boards["square"]) + 1
        stops = ("station", "square") if back else ("square", "station")
        for order, (stop, clock) in enumerate(zip(stops, (start, end), strict=True), 5):
            live = None if late is None else f"{moment(clock) + timedelta(minutes=late):%H:%M}"
            self.call(stop, clock, trip=trip, order=order, live=live, cancelled=cancelled)

    def ends_at_station(self, start: str, end: str, *, late: int | None = None) -> None:
        """A ride of line 1 that ends at the station, so it isn't on the board there."""
        self.bus(start, end, late=late)
        _, row = self.boards["station"].pop()
        self.serves(1)
        ride = {"ritnummer": row["ritnummer"], "doorkomsten": [row | {"haltenummer": "303132"}]}
        self.rides["ritDoorkomsten"].append(ride)

    def serves(self, *lines: int) -> None:
        rows = [{"entiteitnummer": "3", "lijnnummer": str(n), "richting": "HEEN"} for n in lines]
        self.serving = {"halteLijnrichtingen": [{"lijnrichtingen": rows}]}

    def train(
        self,
        start: str,
        end: str,
        *,
        late: int = 0,
        cancelled: bool = False,
        via: tuple[str, str, int] | None = None,
    ) -> None:
        """A trip, with a change at Brussel-Noord if ``via`` has its arrival, departure and
        the delay of that arrival."""

        def end_of(clock: str, name: str, delay: int = late) -> dict[str, Any]:
            return {
                "time": str(int(moment(clock).timestamp())),
                "delay": str(delay * 60),
                "canceled": "1" if cancelled else "0",
                "stationinfo": {
                    "id": "BE.NMBS.000000000",
                    "name": name,
                    "standardname": name,
                    "locationX": "4",
                    "locationY": "50",
                },
                "vehicleinfo": {"shortname": f"IC {clock.replace(':', '')}"},
            }

        connection = {"departure": end_of(start, "A"), "arrival": end_of(end, "B")}
        if via is not None:
            arrival, departure, delay = via
            connection["vias"] = {
                "via": [
                    {
                        "arrival": end_of(arrival, "Brussel-Noord", delay),
                        "departure": end_of(departure, "Brussel-Noord", 0),
                    }
                ]
            }
        self.trains.append(connection)

    def asked(self) -> tuple[str, str]:
        """Which trains the last request to iRail was for."""
        params = self.trips.calls.last.request.url.params
        return params["timesel"], params.get("time", "now")


@pytest.fixture
def world(respx_mock: respx.MockRouter) -> World:
    return World(respx_mock)


@pytest.fixture
async def client(world: World) -> AsyncIterator[Client]:
    settings = Settings(delijn_api_key=SecretStr("test-key"))
    async with Client(create_server(settings), raise_exceptions=True) as c:
        yield c


async def plan(client: Client, *legs: object, **arguments: object) -> dict[str, Any]:
    result = await client.call_tool("plan_commute", {"legs": list(legs), **arguments})
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def error(client: Client, *legs: object, **arguments: object) -> str:
    result = await client.call_tool("plan_commute", {"legs": list(legs), **arguments})
    assert result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


def summary(options: list[dict[str, Any]]) -> list[tuple[str | None, str | None]]:
    """When to leave and arrive, as "17:05"."""
    return [
        (
            None if o["leave_at"] is None else o["leave_at"]["time"][11:16],
            None if o["arrive_at"] is None else o["arrive_at"]["time"][11:16],
        )
        for o in options
    ]


class TestRecorded:
    """The recordings are from 30 December 2026, 20:13."""

    @pytest.fixture(autouse=True)
    def at_that_time(self, set_clock: SetClock) -> None:
        set_clock("20:13")

    async def test_one_line(self, client: Client, world: World) -> None:
        world.recorded("trips_from_leuven")
        result = await plan(client, TO_STATION, minutes_before=5)
        assert summary(result["options"]) == [
            ("20:17", "20:26"),
            ("20:17", "20:27"),
            ("20:21", "20:30"),
        ]
        assert result["options"][0] == {
            "leave_at": {"time": "2026-12-30T20:17:12+01:00", "basis": "estimate"},
            "be_at_station_by": None,
            "arrive_at": {"time": "2026-12-30T20:26:12+01:00", "basis": "live"},
            "parts": [
                {
                    "by": "De Lijn",
                    "name": "3",
                    "towards": "Pellenberg Kliniek",
                    "departure": {
                        "place": SQUARE,
                        "platform": "A",
                        "scheduled": "2026-12-30T20:21:00+01:00",
                        "live": "2026-12-30T20:22:12+01:00",
                        "delay_minutes": 1,
                        "cancelled": False,
                    },
                    "arrival": {
                        "place": STATION,
                        "platform": "7",
                        "scheduled": "2026-12-30T20:25:00+01:00",
                        "live": "2026-12-30T20:26:12+01:00",
                        "delay_minutes": 1,
                        "cancelled": False,
                    },
                    "minutes_to_change": None,
                    "spare_minutes": None,
                    "unknown": None,
                    "earlier_rides": None,
                }
            ],
            "warnings": [],
        }
        assert (result["not_possible"], result["notes"]) == ([], [])
        assert not world.trips.called

    async def test_line_that_ends_at_the_stop(self, client: Client, world: World) -> None:
        """Line 91 ends at the station, so the station's board doesn't have it."""
        world.recorded("trips_from_leuven")
        result = await plan(client, TO_STATION, minutes_before=5)
        [ride] = [o["parts"][0] for o in result["options"] if o["parts"][0]["name"] == "91"]
        assert ride["towards"] == STATION
        assert ride["departure"]["live"] == "2026-12-30T20:22:52+01:00"
        assert ride["arrival"] == {
            "place": STATION,
            "platform": "15",
            "scheduled": "2026-12-30T20:20:00+01:00",
            "live": "2026-12-30T20:27:09+01:00",
            "delay_minutes": 7,
            "cancelled": False,
        }

    async def test_line_and_train(self, client: Client, world: World) -> None:
        world.recorded("trips_from_leuven")
        result = await plan(client, TO_STATION, TO_BRUSSELS, minutes_after=10)
        # Line 43 should be at the station at 20:19, so iRail is asked for trains 5 minutes later.
        assert world.asked() == ("departure", "2024")
        first = result["options"][0]
        assert summary([first]) == [("20:26", "21:08")]
        bus, train = first["parts"]
        assert (bus["name"], train["name"]) == ("4b", "IC 542")
        assert (train["minutes_to_change"], train["spare_minutes"]) == (5, 0)
        # iRail reports no delay, which isn't the same as on time.
        assert (train["departure"]["live"], train["departure"]["delay_minutes"]) == (None, None)

    async def test_train_and_line(self, client: Client, world: World) -> None:
        world.recorded("trips_to_leuven")
        # The recording only has the first rides, which leave before the first train arrives.
        result = await plan(client, TO_LEUVEN, FROM_STATION)
        assert world.asked() == ("departure", "now")
        assert summary(result["options"])[0] == ("20:16", None)
        assert "after about 22:13" in result["options"][0]["parts"][1]["unknown"]


class TestRidesThatEndThere:
    async def test_only_known_from_the_line(self, client: Client, world: World) -> None:
        world.ends_at_station("17:05", "17:10", late=3)
        world.train("17:20", "17:45")
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert summary(result["options"]) == [("17:08", "17:45")]
        # The arrival is De Lijn's own prediction there.
        assert result["options"][0]["parts"][0]["arrival"]["live"] == iso("17:13")
        assert result["options"][0]["parts"][1]["spare_minutes"] == 2

    async def test_some_rides_go_further(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10")
        world.ends_at_station("17:15", "17:20")
        world.bus("17:25", "17:30")
        result = await plan(client, TO_STATION)
        assert summary(result["options"]) == [
            ("17:05", "17:10"),
            ("17:15", "17:20"),
            ("17:25", "17:30"),
        ]

    async def test_no_request_for_lines_that_do_not_stop_there(
        self, client: Client, world: World
    ) -> None:
        world.call("square", "17:05", trip=7, order=5)
        world.serves(2)
        assert "no direct ride" in await error(client, TO_STATION)
        assert world.lines_at_stop.call_count == 1
        assert not world.line_rides.called

    async def test_no_request_for_a_ride_past_the_two_hours(
        self, client: Client, world: World
    ) -> None:
        world.bus("17:05", "17:25")
        world.call("square", "18:45", trip=7, order=5)
        world.serves(1)
        await plan(client, TO_STATION)
        assert not world.lines_at_stop.called

    async def test_other_way_round(self, client: Client, world: World) -> None:
        """The line starts at the station, so getting off there isn't possible."""
        world.call("square", "17:10", trip=7, order=5)
        world.serves(1)
        world.call("station", "17:05", trip=7, order=1)
        _, row = world.boards["station"].pop()
        ride = {"ritnummer": "7", "doorkomsten": [row | {"haltenummer": "303132"}]}
        world.rides["ritDoorkomsten"].append(ride)
        assert "no direct ride" in await error(client, TO_STATION)
        assert world.line_rides.called

    @pytest.mark.parametrize(("destination", "options"), [(STATION, 1), ("Elsewhere", 0)])
    async def test_line_that_comes_from_there(
        self, client: Client, world: World, destination: str, options: int
    ) -> None:
        """Only followed if it seems to go back, as on a loop."""
        world.call("station", "17:05", trip=7, order=1)
        world.call("square", "17:10", trip=7, order=5)
        world.boards["square"][0][1]["bestemming"] = destination
        world.call("station", "17:20", trip=7, order=9)
        _, row = world.boards["station"].pop()
        ride = {"ritnummer": "7", "doorkomsten": [row | {"haltenummer": "303132"}]}
        world.rides["ritDoorkomsten"].append(ride)
        world.serves(1)
        if options:
            result = await plan(client, TO_STATION)
            assert summary(result["options"]) == [("17:10", "17:20")]
        else:
            await error(client, TO_STATION)
        assert world.line_rides.call_count == options

    @pytest.mark.parametrize("failing", ["lines_at_stop", "line_rides"])
    async def test_failure_is_mentioned(self, client: Client, world: World, failing: str) -> None:
        world.bus("17:05", "17:10")
        world.ends_at_station("17:15", "17:20")
        getattr(world, failing).mock(return_value=httpx.Response(403))
        result = await plan(client, TO_STATION)
        assert summary(result["options"]) == [("17:05", "17:10")]
        assert result["notes"] == [
            f"Rides of these lines from {SQUARE} may also go to {STATION}, but couldn't be "
            "checked: 1."
        ]

    async def test_failure_without_other_rides(self, client: Client, world: World) -> None:
        world.ends_at_station("17:15", "17:20")
        world.line_rides.mock(return_value=httpx.Response(403))
        assert "couldn't be checked: 1." in await error(client, TO_STATION)

    async def test_number_of_requests_is_limited(
        self, client: Client, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(delijn, "MAX_LINES_FOLLOWED", 1)
        world.ends_at_station("17:15", "17:20")
        world.call("square", "17:30", trip=9, order=5)
        world.boards["square"][-1][1]["lijnnummer"] = 2
        world.serves(1, 2)
        result = await plan(client, TO_STATION)
        assert summary(result["options"]) == [("17:15", "17:20")]
        assert world.line_rides.call_count == 1
        assert "couldn't be checked: 2." in result["notes"][0]


class TestMatching:
    async def test_other_direction_and_other_trips_do_not_count(
        self, client: Client, world: World
    ) -> None:
        world.bus("17:10", "17:15", back=True)
        world.call("square", "17:20", trip=50, order=5)
        world.call("station", "17:25", trip=51, order=9)
        assert "no direct ride" in await error(client, TO_STATION)

    async def test_line_that_passes_a_stop_twice(self, client: Client, world: World) -> None:
        for stop, clock, order in (
            ("station", "17:05", 2),
            ("square", "17:10", 5),
            ("station", "17:20", 9),
            ("square", "17:40", 14),
            ("station", "17:50", 18),
        ):
            world.call(stop, clock, trip=7, order=order)
        assert summary((await plan(client, TO_STATION))["options"]) == [
            ("17:10", "17:20"),
            ("17:40", "17:50"),
        ]
        # From the first time at the station, not the square's first call before it.
        assert summary((await plan(client, FROM_STATION))["options"]) == [
            ("17:05", "17:10"),
            ("17:20", "17:40"),
        ]

    async def test_two_platforms_with_the_same_name(self, client: Client, world: World) -> None:
        world.call("square", "17:10", trip=7, order=5)
        world.call("square", "17:12", trip=7, order=6, number="305443")
        world.call("station", "17:20", trip=7, order=9)
        world.call("station", "17:22", trip=7, order=10, number="303128")
        assert summary((await plan(client, TO_STATION))["options"]) == [("17:12", "17:20")]

    async def test_platform_that_is_skipped(self, client: Client, world: World) -> None:
        world.call("square", "17:10", trip=7, order=5)
        world.call("square", "17:12", trip=7, order=6, number="305443", cancelled=True)
        world.call("station", "17:20", trip=7, order=9, cancelled=True)
        world.call("station", "17:22", trip=7, order=10, number="303128")
        result = await plan(client, TO_STATION)
        assert summary(result["options"]) == [("17:10", "17:22")]

    async def test_departures_without_a_trip_are_an_error(
        self, client: Client, world: World
    ) -> None:
        world.bus("17:10", "17:15")
        for _, row in world.boards["square"]:
            row["doorkomstId"] = "something else"
        assert "unexpected shape" in await error(client, TO_STATION)


class TestChanges:
    async def test_last_bus_that_makes_the_train(self, client: Client, world: World) -> None:
        for start, end in (("17:05", "17:10"), ("17:15", "17:20"), ("17:25", "17:30")):
            world.bus(start, end)
        world.train("17:27", "17:50")
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert summary(result["options"]) == [("17:15", "17:50")]
        train = result["options"][0]["parts"][1]
        assert (train["minutes_to_change"], train["spare_minutes"]) == (7, 2)
        assert result["change_minutes"] == 5
        assert "counts as 5 minutes" in result["notes"][0]

    async def test_own_changing_time(self, client: Client, world: World) -> None:
        for start, end in (("17:05", "17:10"), ("17:15", "17:20")):
            world.bus(start, end)
        world.train("17:27", "17:50")
        result = await plan(client, TO_STATION, TO_BRUSSELS, change_minutes=8)
        assert summary(result["options"]) == [("17:05", "17:50")]
        assert result["options"][0]["parts"][1]["spare_minutes"] == 9

    async def test_both_ends(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10")
        world.train("17:20", "17:45")
        world.bus("17:48", "17:53", back=True)
        world.bus("17:52", "17:57", back=True)
        result = await plan(
            client, TO_STATION, TO_BRUSSELS, FROM_STATION, minutes_before=3, minutes_after=4
        )
        # Three minutes isn't enough for the 17:48.
        assert summary(result["options"]) == [("17:02", "18:01")]
        option = result["options"][0]
        assert [p["spare_minutes"] for p in option["parts"]] == [None, 5, 2]
        assert option["leave_at"]["basis"] == option["arrive_at"]["basis"] == "estimate"

    async def test_no_live_time_is_marked(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10")
        world.bus("17:15", "17:20", late=0)
        first, second = (await plan(client, TO_STATION))["options"]
        assert (first["leave_at"]["basis"], first["arrive_at"]["basis"]) == ("timetable",) * 2
        assert first["parts"][0]["departure"]["delay_minutes"] is None
        assert second["leave_at"]["basis"] == "live"
        assert second["parts"][0]["departure"]["delay_minutes"] == 0

    async def test_useless_options_are_left_out(self, client: Client, world: World) -> None:
        # Both trains give the same bus, so only the later one is of use.
        world.train("17:05", "17:30")
        world.train("17:10", "17:35")
        world.bus("17:45", "17:50", back=True)
        result = await plan(client, TO_LEUVEN, FROM_STATION)
        assert summary(result["options"]) == [("17:10", "17:50")]


def earlier(option: dict[str, Any]) -> tuple[int, list[tuple[str, str]]] | None:
    """How many earlier rides there are, and when the listed ones leave."""
    found = option["parts"][0]["earlier_rides"]
    if found is None:
        return None
    times = [(r["departure"]["time"][11:16], r["departure"]["basis"]) for r in found["rides"]]
    return found["total"], times


class TestEarlierRides:
    async def test_other_rides_that_make_the_train(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10")
        world.bus("17:10", "17:15", late=1)
        world.bus("17:15", "17:20")
        world.train("17:27", "17:50")
        [option] = (await plan(client, TO_STATION, TO_BRUSSELS))["options"]
        # The latest time to leave is still the answer, but the first bus is there too.
        assert option["leave_at"]["time"] == iso("17:15")
        assert earlier(option) == (2, [("17:05", "timetable"), ("17:11", "live")])
        assert option["parts"][0]["earlier_rides"]["rides"][0]["name"] == "1"
        assert option["parts"][1]["earlier_rides"] is None
        # One question to each board: nothing extra for the earlier rides.
        assert world.board.call_count == 2
        assert world.trips.call_count == 1

    async def test_only_what_the_user_can_catch(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10")
        world.bus("17:10", "17:15", late=-3)
        world.bus("17:12", "17:17", cancelled=True)
        world.bus("17:13", "17:18")
        world.bus("17:14", "17:19", late=9)
        world.bus("17:15", "17:20")
        world.train("17:27", "17:50")
        result = await plan(client, TO_STATION, TO_BRUSSELS, minutes_before=8)
        [option] = result["options"]
        assert option["parts"][0]["departure"]["scheduled"] == iso("17:15")
        assert earlier(option) == (1, [("17:13", "timetable")])

    async def test_none(self, client: Client, world: World) -> None:
        world.bus("17:15", "17:20")
        world.train("17:27", "17:50")
        [option] = (await plan(client, TO_STATION, TO_BRUSSELS))["options"]
        assert earlier(option) is None

    @pytest.mark.parametrize(
        ("arguments", "listed"),
        [
            ({}, ["17:02", "17:04", "17:06"]),
            ({"arrive_by": iso("18:00")}, ["17:06", "17:08", "17:10"]),
        ],
    )
    async def test_a_long_list_is_cut(
        self, client: Client, world: World, arguments: dict[str, str], listed: list[str]
    ) -> None:
        for minute in range(2, 14, 2):
            world.bus(f"17:{minute:02}", f"17:{minute + 5:02}")
        world.train("17:27", "17:50")
        [option] = (await plan(client, TO_STATION, TO_BRUSSELS, **arguments))["options"]
        assert option["leave_at"]["time"] == iso("17:12")
        assert earlier(option) == (5, [(clock, "timetable") for clock in listed])

    async def test_not_for_what_is_not_possible(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10")
        world.bus("17:15", "17:20", cancelled=True)
        world.train("17:27", "17:50")
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert earlier(result["not_possible"][0]) is None


class TestDelays:
    async def test_late_bus_breaks_the_change(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10", late=0)
        world.bus("17:15", "17:20", late=4)
        world.train("17:27", "17:50")
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert summary(result["options"]) == [("17:05", "17:50")]
        [broken] = result["not_possible"]
        assert broken["warnings"] == [
            "Only 3 min left to change from Line 1 to IC 1727, and 5 are needed."
        ]
        assert broken["parts"][1]["spare_minutes"] == -2

    async def test_late_bus_misses_the_train(self, client: Client, world: World) -> None:
        world.bus("17:15", "17:20", late=10)
        world.train("17:27", "17:50")
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert result["options"] == []
        assert result["not_possible"][0]["warnings"] == [
            "Line 1 now arrives 3 min after IC 1727 leaves."
        ]
        assert "No option works" in result["notes"][0]

    async def test_late_train_misses_the_bus(self, client: Client, world: World) -> None:
        world.train("17:05", "17:30", late=6)
        world.bus("17:36", "17:41", back=True)
        world.bus("17:46", "17:51", back=True)
        result = await plan(client, TO_LEUVEN, FROM_STATION)
        assert summary(result["options"]) == [("17:11", "17:51")]
        assert summary(result["not_possible"]) == [("17:11", "17:41")]
        assert "Only 0 min left" in result["not_possible"][0]["warnings"][0]

    async def test_late_train_makes_a_later_bus_possible(
        self, client: Client, world: World
    ) -> None:
        world.bus("17:05", "17:10")
        world.bus("17:15", "17:20")
        world.train("17:18", "17:40", late=10)
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert summary(result["options"]) == [("17:15", "17:50")]
        assert result["not_possible"] == []

    async def test_early_bus_can_not_be_caught(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10", late=-3)
        world.bus("17:15", "17:20", late=0)
        result = await plan(client, TO_STATION, minutes_before=4)
        assert summary(result["options"]) == [("17:11", "17:20")]
        assert result["not_possible"][0]["warnings"] == [
            "Line 1 now leaves at 17:02, too early to catch it."
        ]

    async def test_missed_change_between_trains(self, client: Client, world: World) -> None:
        world.train("17:10", "18:00", via=("17:30", "17:35", 8))
        world.train("17:20", "18:10", via=("17:40", "17:45", 3))
        result = await plan(client, TO_BRUSSELS)
        [option], [broken] = result["options"], result["not_possible"]
        assert broken["warnings"] == ["The change to IC 1735 at Brussel-Noord is missed."]
        assert option["warnings"] == [
            "A delay leaves only 2 min to change to IC 1745 at Brussel-Noord."
        ]


class TestCancelled:
    async def test_bus(self, client: Client, world: World) -> None:
        world.bus("17:05", "17:10")
        world.bus("17:15", "17:20", cancelled=True)
        world.train("17:27", "17:50")
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert summary(result["options"]) == [("17:05", "17:50")]
        assert result["not_possible"][0]["warnings"] == [
            f"Line 1 of 17:15 from {SQUARE} is cancelled."
        ]
        assert result["not_possible"][0]["parts"][1]["minutes_to_change"] is None

    async def test_train(self, client: Client, world: World) -> None:
        world.train("17:10", "17:35", cancelled=True)
        world.train("17:30", "17:55")
        result = await plan(client, TO_BRUSSELS)
        assert summary(result["options"]) == [("17:30", "17:55")]
        assert "IC 1710 of 17:10 is cancelled at A." in result["not_possible"][0]["warnings"]


class TestArriveBy:
    async def test_latest_options_that_arrive_in_time(self, client: Client, world: World) -> None:
        for start, end in (("17:05", "17:10"), ("17:25", "17:30"), ("17:45", "17:50")):
            world.bus(start, end)
        for start, end in (("17:15", "17:40"), ("17:35", "18:00"), ("17:55", "18:20")):
            world.train(start, end)
        result = await plan(
            client, TO_STATION, TO_BRUSSELS, arrive_by=iso("18:10"), minutes_after=5
        )
        assert world.asked() == ("arrival", "1805")
        assert summary(result["options"]) == [("17:05", "17:45"), ("17:25", "18:05")]

    async def test_line_after_the_train_sets_the_time(self, client: Client, world: World) -> None:
        world.train("17:15", "17:40")
        world.bus("17:50", "17:55", back=True)
        world.bus("18:00", "18:05", back=True)
        result = await plan(client, TO_LEUVEN, FROM_STATION, arrive_by=iso("18:00"))
        # For the 17:50, minus the time to change.
        assert world.asked() == ("arrival", "1745")
        assert summary(result["options"]) == [("17:15", "17:55")]

    async def test_delay_makes_it_too_late(self, client: Client, world: World) -> None:
        world.train("17:10", "17:35")
        world.train("17:30", "17:55", late=8)
        result = await plan(client, TO_BRUSSELS, arrive_by=iso("18:00"))
        assert summary(result["options"]) == [("17:10", "17:35")]
        assert result["not_possible"][0]["warnings"] == ["IC 1730 now arrives at 18:03, too late."]

    async def test_what_already_left_is_no_option(self, client: Client, world: World) -> None:
        world.train("16:30", "16:55")
        world.train("17:05", "17:30")
        text = await error(client, TO_BRUSSELS, arrive_by=iso("17:40"), minutes_before=10)
        assert "too late to leave" in text

    async def test_no_ride_in_time(self, client: Client, world: World) -> None:
        world.bus("18:00", "18:05", back=True)
        text = await error(client, TO_LEUVEN, FROM_STATION, arrive_by=iso("17:50"))
        assert "No ride from Leuven Station" in text


class TestFurtherAhead:
    async def test_only_the_train(self, client: Client, world: World) -> None:
        world.train("19:30", "19:55")
        result = await plan(client, TO_STATION, TO_BRUSSELS, arrive_by=iso("20:00"))
        [option] = result["options"]
        assert option["leave_at"] is None
        assert option["be_at_station_by"] == iso("19:25")
        assert option["arrive_at"] == {"time": iso("19:55"), "basis": "timetable"}
        bus, train = option["parts"]
        assert (bus["departure"], bus["arrival"]) == (None, None)
        assert "next two hours" in bus["unknown"]
        assert train["name"] == "IC 1930"
        assert "its duration isn't counted" in result["notes"][1]
        assert not world.board.called

    async def test_line_after_the_train(self, client: Client, world: World) -> None:
        world.train("19:30", "19:52")
        world.train("19:33", "19:58")
        result = await plan(client, TO_LEUVEN, FROM_STATION, arrive_by=iso("20:00"))
        assert world.asked() == ("arrival", "1955")
        # The second leaves no time to change, whatever the bus does.
        assert summary(result["options"]) == [("19:30", None)]
        assert "an earlier train is needed" in result["notes"][1]

    async def test_board_reaches_part_of_the_way(self, client: Client, world: World) -> None:
        world.bus("18:40", "18:45")
        world.train("18:55", "19:20")
        world.train("19:10", "19:35")
        result = await plan(client, TO_STATION, TO_BRUSSELS, depart_at=iso("18:30"))
        assert summary(result["options"]) == [("18:40", "19:20"), (None, "19:35")]
        assert "after about 19:00" in result["options"][1]["parts"][0]["unknown"]

    async def test_earlier_trains_still_get_their_bus(self, client: Client, world: World) -> None:
        world.train("18:00", "18:25")
        world.train("18:30", "18:56")
        world.bus("18:35", "18:40", back=True)
        result = await plan(client, TO_LEUVEN, FROM_STATION, arrive_by=iso("19:10"))
        assert summary(result["options"]) == [("18:00", "18:40"), ("18:30", None)]

    async def test_line_alone_is_an_error(self, client: Client, world: World) -> None:
        for arguments in ({"depart_at": iso("19:01")}, {"arrive_by": iso("19:01")}):
            assert "can't be planned yet" in await error(client, TO_STATION, **arguments)
        assert not world.board.called

    async def test_full_board_reaches_less_far(
        self, client: Client, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(delijn, "DEPARTURES_PER_PLATFORM", 1)
        world.bus("17:05", "17:10")
        world.train("17:30", "17:55")
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert "after about 17:05" in result["options"][0]["parts"][0]["unknown"]

    async def test_wrong_name_is_still_an_error(self, client: Client, world: World) -> None:
        leg = {"by": "De Lijn", "start": "Xqzv", "end": STATION}
        text = await error(client, leg, TO_BRUSSELS, arrive_by=iso("22:00"))
        assert "No De Lijn stop matches 'Xqzv'" in text


class TestWithoutDeLijn:
    async def test_no_key(self, world: World) -> None:
        world.train("17:30", "17:55")
        async with Client(create_server(Settings()), raise_exceptions=True) as client:
            assert "belgian-transit-mcp setup" in await error(client, TO_STATION)
            result = await plan(client, TO_STATION, TO_BRUSSELS)
            assert summary(result["options"]) == [(None, "17:55")]
            unknown = result["options"][0]["parts"][0]["unknown"]
            assert unknown.startswith(f"{SQUARE} to {STATION}: De Lijn needs a free API key")
            assert summary((await plan(client, TO_BRUSSELS))["options"]) == [("17:30", "17:55")]

    async def test_departures_fail(self, client: Client, world: World) -> None:
        world.train("17:30", "17:55")
        world.board.mock(return_value=httpx.Response(403))
        result = await plan(client, TO_STATION, TO_BRUSSELS)
        assert "HTTP 403" in result["options"][0]["parts"][0]["unknown"]
        assert "HTTP 403" in await error(client, TO_STATION)


@pytest.mark.parametrize(
    ("legs", "arguments", "message"),
    [
        ([], {}, "legs"),
        ([TO_STATION, FROM_STATION], {}, "This route can't be planned"),
        ([TO_BRUSSELS, TO_LEUVEN], {}, "This route can't be planned"),
        ([{"by": "STIB/MIVB", "start": "Bourse", "end": "Meir"}], {}, "legs"),
        ([{"by": "De Lijn", "start": "Bourse", "end": SQUARE}], {}, "is a stop of STIB/MIVB"),
        ([{"by": "De Lijn", "start": SQUARE, "end": SQUARE}], {}, "the same stop"),
        ([TO_BRUSSELS], {"arrive_by": iso("16:00")}, "in the past"),
        (
            [TO_BRUSSELS],
            {"arrive_by": iso("18:00"), "depart_at": iso("17:00")},
            "not both",
        ),
        ([TO_BRUSSELS], {"depart_at": "2026-12-30"}, "give a date and a time"),
        ([TO_BRUSSELS], {"minutes_before": -1}, "minutes_before"),
    ],
)
async def test_invalid_arguments(
    client: Client, legs: list[object], arguments: dict[str, object], message: str
) -> None:
    assert message in await error(client, *legs, **arguments)


@pytest.mark.usefixtures("restore_logging")
async def test_logs_do_not_say_where_someone_travels(
    client: Client, world: World, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging("DEBUG")
    logging.getLogger("mcp").setLevel(logging.WARNING)
    world.bus("17:05", "17:10")
    world.train("17:30", "17:55")
    await plan(client, TO_STATION, TO_BRUSSELS)
    await error(client, FROM_STATION)
    log = capsys.readouterr().err
    assert any("{stops}" in str(json.loads(line).get("path")) for line in log.splitlines())
    for private in ("Leuven", "Somerplein", "305442", "008833001"):
        assert private not in log
