"""The STIB/MIVB side of the stop tools, through the MCP server and with recorded responses."""

import json
import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any

import httpx
import pytest
import respx
from mcp import Client
from mcp.types import TextContent
from pydantic import SecretStr

from belgian_transit_mcp import delijn, stib
from belgian_transit_mcp.config import (
    BRUSSELS,
    DELIJN_CORE_URL,
    DELIJN_SEARCH_URL,
    STIB_BASE_URL,
    Settings,
)
from belgian_transit_mcp.log import configure_logging
from belgian_transit_mcp.server import create_server
from belgian_transit_mcp.upstream.ratelimit import RateLimiter
from tests.conftest import mock_stib, read_fixture

pytestmark = pytest.mark.anyio

OPERATOR = "STIB/MIVB"


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    async def acquire(_self: object) -> None:
        pass

    monkeypatch.setattr(RateLimiter, "acquire", acquire)


@pytest.fixture(autouse=True)
def _when_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded = datetime(2026, 12, 29, 17, 15, 10, tzinfo=BRUSSELS)
    for module in (delijn, stib):
        monkeypatch.setattr(module, "now", lambda: recorded)


@pytest.fixture
def routes(respx_mock: respx.MockRouter) -> dict[str, respx.Route]:
    return mock_stib(respx_mock)


@pytest.fixture
async def client(routes: dict[str, respx.Route]) -> AsyncIterator[Client]:
    """Without a De Lijn key."""
    async with Client(create_server(Settings()), raise_exceptions=True) as c:
        yield c


@pytest.fixture
async def client_with_key(routes: dict[str, respx.Route]) -> AsyncIterator[Client]:
    settings = Settings(delijn_api_key=SecretStr("test-key"))
    async with Client(create_server(settings), raise_exceptions=True) as c:
        yield c


async def call(client: Client, tool: str, **arguments: object) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def error(client: Client, tool: str, **arguments: object) -> str:
    result = await client.call_tool(tool, arguments)
    assert result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


def mock_delijn_stop(router: respx.MockRouter, name: str) -> respx.Route:
    """De Lijn's search, with one recorded stop under another name."""
    data = read_fixture("delijn/search_groenplaats")
    data["haltes"] = data["haltes"][:1]
    data["haltes"][0]["omschrijving"] = name
    data["aantalHits"] = 1
    return router.get(url__startswith=f"{DELIJN_SEARCH_URL}/zoek/haltes/").respond(200, json=data)


def change_passings(
    route: respx.Route, point: str, line: str, change: Callable[[list[dict[str, Any]]], None]
) -> None:
    data = read_fixture("stib/waiting_times")
    [row] = [r for r in data["results"] if (r["pointid"], r["lineid"]) == (point, line)]
    passings = json.loads(row["passingtimes"])
    change(passings)
    row["passingtimes"] = json.dumps(passings)
    route.respond(200, json=data)


class TestFindStop:
    @pytest.mark.parametrize("query", ["Bourse", "beurs", "BOURSE / BEURS"])
    async def test_french_and_dutch_name(self, client: Client, query: str) -> None:
        result = await call(client, "find_stop", query=query, operator=OPERATOR)
        [stop] = result["stops"]
        assert (stop["operator"], stop["name"], stop["exact"]) == (OPERATOR, "BOURSE / BEURS", True)
        assert (stop["latitude"], stop["longitude"]) == (50.847747, 4.348951)
        assert stop["platforms"][0] == {"stop_id": "0601", "platform": None}
        assert result["left_out"] == []

    async def test_two_french_names(self, client: Client) -> None:
        for query in ("Crainhem", "Kraainem"):
            result = await call(client, "find_stop", query=query, operator=OPERATOR)
            assert result["stops"][0]["name"] == "KRAAINEM"
            assert len(result["stops"][0]["platforms"]) == 6

    async def test_two_ids_for_one_platform(self, client: Client) -> None:
        result = await call(client, "find_stop", query="Suède", operator=OPERATOR)
        assert [p["stop_id"] for p in result["stops"][0]["platforms"]] == ["2539", "2671"]

    async def test_typo_lists_what_looks_alike(self, client: Client) -> None:
        result = await call(client, "find_stop", query="Bource", operator=OPERATOR)
        assert result["similar_only"] is True
        assert result["stops"][0]["name"] == "BOURSE / BEURS"
        text = await error(client, "next_departures", stop="Bource", operator=OPERATOR)
        assert (
            "No STIB/MIVB stop is called 'Bource'. Similar names. STIB/MIVB: BOURSE / BEURS" in text
        )

    @pytest.mark.parametrize("query", ["xqzv", "9999", "/?"])
    async def test_nothing_found(self, client: Client, query: str) -> None:
        text = await error(client, "find_stop", query=query, operator=OPERATOR)
        assert f"No STIB/MIVB stop matches '{query}'" in text


class TestNextDepartures:
    async def test_live_time_without_timetable_or_delay(self, client: Client) -> None:
        result = await call(client, "next_departures", stop="Bourse", operator=OPERATOR)
        assert (result["operator"], result["stop"]) == (OPERATOR, "BOURSE / BEURS")
        assert "next two departures of each line" in result["coverage"]
        assert "delay isn't known" in result["coverage"]
        assert result["departures"][0] == {
            "operator": OPERATOR,
            "line": "4",
            "destination": "GARE DU NORD / NOORDSTATION",
            "stop_id": "0606",
            "platform": None,
            "scheduled": None,
            "live": "2026-12-29T17:16:52+01:00",
            "delay_minutes": None,
            "cancelled": False,
            "notice": None,
        }
        times = [d["live"] for d in result["departures"]]
        assert times == sorted(times)
        assert result["total"] == 8

    async def test_theoretical_time_is_not_live(self, client: Client) -> None:
        result = await call(client, "next_departures", stop="Zweden", line="82", limit=50)
        [timetable] = [d for d in result["departures"] if d["live"] is None]
        assert timetable["scheduled"] == "2026-12-29T17:18:06+01:00"
        assert (timetable["delay_minutes"], timetable["notice"]) == (None, None)
        assert all(d["scheduled"] is None for d in result["departures"] if d["live"])

    @pytest.mark.parametrize(
        ("stop", "line", "notice"),
        [("Boondael Gare", "25", "Do not embark"), ("Porte de Namur", "6", "Blocked vehicle")],
    )
    async def test_notice(self, client: Client, stop: str, line: str, notice: str) -> None:
        result = await call(client, "next_departures", stop=stop, line=line)
        flagged = [d for d in result["departures"] if d["notice"] is not None]
        assert {d["notice"] for d in flagged} == {notice}
        assert all(d["live"] for d in flagged)

    async def test_unknown_notice_is_passed_on(
        self, client: Client, routes: dict[str, respx.Route]
    ) -> None:
        def change(passings: list[dict[str, Any]]) -> None:
            passings[0]["message"] = {"fr": "Autre chose"}

        change_passings(routes["waiting_times"], "0601", "4", change)
        result = await call(client, "next_departures", stop="0601", line="4")
        assert result["departures"][0]["notice"] == "Autre chose"

    async def test_diverted_line_is_not_a_departure(self, client: Client) -> None:
        # The recorded time of these is the moment the data was produced.
        result = await call(client, "next_departures", stop="Delta", line="72")
        assert result["diverted_lines"] == ["72"]
        assert [d["live"] for d in result["departures"]] == ["2026-12-29T17:48:04+01:00"]
        result = await call(client, "next_departures", stop="3556", line="72")
        assert (result["diverted_lines"], result["departures"]) == (["72"], [])

    async def test_passing_without_a_destination_is_left_out(self, client: Client) -> None:
        result = await call(client, "next_departures", stop="Delta", limit=50)
        assert all(d["destination"] for d in result["departures"])

    async def test_leaves_out_what_already_left(
        self, client: Client, routes: dict[str, respx.Route]
    ) -> None:
        def change(passings: list[dict[str, Any]]) -> None:
            passings[0]["expectedArrivalTime"] = "2026-12-29T17:14:00.000+01:00"

        change_passings(routes["waiting_times"], "0601", "4", change)
        result = await call(client, "next_departures", stop="0601", line="4")
        assert [d["live"] for d in result["departures"]] == ["2026-12-29T17:25:52+01:00"]

    @pytest.mark.parametrize("stop", ["2671", "2671F"])
    async def test_one_platform(self, client: Client, stop: str) -> None:
        result = await call(client, "next_departures", stop=stop, limit=50)
        assert result["total"] == 12
        assert {d["stop_id"] for d in result["departures"]} == {"2671"}

    async def test_id_with_a_letter_in_the_stop_list_only(self, client: Client) -> None:
        # The stop list has 2967B, the waiting times 2967.
        result = await call(client, "next_departures", stop="Porte de Namur", line="71", limit=50)
        assert {d["stop_id"] for d in result["departures"]} == {"2967", "3518"}

    async def test_unknown_line_lists_the_others(self, client: Client) -> None:
        text = await error(client, "next_departures", stop="Bourse", line="999")
        assert "No departures of line 999 at BOURSE / BEURS at the moment" in text
        assert "10, 4" in text

    async def test_no_departures(self, client: Client, routes: dict[str, respx.Route]) -> None:
        routes["waiting_times"].respond(200, json={"results": []})
        result = await call(client, "next_departures", stop="Bourse", line="4")
        assert (result["total"], result["departures"]) == (0, [])

    async def test_waiting_times_are_fetched_once_for_all_stops(
        self, client: Client, routes: dict[str, respx.Route]
    ) -> None:
        for stop in ("Bourse", "Delta", "Suede"):
            await call(client, "next_departures", stop=stop)
        assert routes["waiting_times"].call_count == 1
        assert routes["stops"].call_count == 1

    async def test_short_cache_setting_does_not_use_up_the_limit(
        self, routes: dict[str, respx.Route]
    ) -> None:
        settings = Settings(live_ttl=0)
        async with Client(create_server(settings), raise_exceptions=True) as client:
            await call(client, "next_departures", stop="Bourse")
            await call(client, "next_departures", stop="Bourse")
        assert routes["waiting_times"].call_count == 1

    async def test_bad_data_elsewhere_does_no_harm(
        self, client: Client, routes: dict[str, respx.Route]
    ) -> None:
        data = read_fixture("stib/waiting_times")
        for row in data["results"]:
            if row["pointid"] == "3520":
                row["passingtimes"] = "not JSON"
        routes["waiting_times"].respond(200, json=data)
        assert (await call(client, "next_departures", stop="Bourse"))["total"] == 8
        assert "unexpected shape" in await error(client, "next_departures", stop="Delta")


class TestStopDiversions:
    async def test_messages_of_the_stop(self, client: Client) -> None:
        result = await call(client, "stop_diversions", stop="1894", operator=OPERATOR)
        assert (result["operator"], result["stop"]) == (OPERATOR, "BOURSE / BEURS")
        # The third one is about the whole network.
        assert [m["lines"] for m in result["messages"][:2]] == [["46"], ["89"]]
        assert len(result["messages"]) == 3
        first = result["messages"][0]
        assert first.pop("text").startswith("Winter Wonders. Until 2 Jan")
        assert first == {
            "operator": OPERATOR,
            "kind": "general",
            "title": None,
            "starts_at": None,
            "ends_at": None,
            "lines": ["46"],
            "stop_ids": ["1894"],
            "platforms": [],
        }

    @pytest.mark.parametrize(
        ("language", "start"),
        [("fr", "Plaisirs d"), ("nl", "Winterpret"), ("de", "Winter Wonders")],
    )
    async def test_language(self, client: Client, language: str, start: str) -> None:
        result = await call(client, "stop_diversions", stop="1894", language=language)
        assert result["messages"][0]["text"].startswith(start)

    async def test_same_text_in_two_messages(
        self, client: Client, routes: dict[str, respx.Route]
    ) -> None:
        def message(line: str, point: str) -> dict[str, str]:
            return {
                "content": json.dumps([{"text": [{"en": "Works."}], "type": "Description"}]),
                "lines": json.dumps([{"id": line}]),
                "points": json.dumps([{"id": point}]),
            }

        data = {"results": [message("4", "0601"), message("10", "0606"), message("1", "8151")]}
        routes["messages"].respond(200, json=data)
        result = await call(client, "stop_diversions", stop="Bourse")
        [merged] = result["messages"]
        assert (merged["lines"], merged["stop_ids"]) == (["4", "10"], ["0601", "0606"])


class TestTwoOperators:
    async def test_name_of_a_stop_at_both(
        self, client_with_key: Client, respx_mock: respx.MockRouter
    ) -> None:
        mock_delijn_stop(respx_mock, "Antwerpen Meir")
        text = await error(client_with_key, "next_departures", stop="Meir")
        assert "De Lijn: Antwerpen Meir. STIB/MIVB: MEIR." in text
        result = await call(client_with_key, "next_departures", stop="Meir", operator=OPERATOR)
        assert result["stop"] == "MEIR"
        result = await call(client_with_key, "find_stop", query="Meir")
        assert [(s["operator"], s["exact"]) for s in result["stops"]] == [
            (OPERATOR, True),
            ("De Lijn", False),
        ]

    async def test_one_operator_does_not_ask_the_other(
        self,
        client_with_key: Client,
        respx_mock: respx.MockRouter,
        routes: dict[str, respx.Route],
    ) -> None:
        search = mock_delijn_stop(respx_mock, "Antwerpen Meir")
        await call(client_with_key, "find_stop", query="Meir", operator=OPERATOR)
        assert not search.called
        await call(client_with_key, "find_stop", query="Meir", operator="De Lijn")
        assert routes["stops"].call_count == 1

    async def test_without_a_key_the_result_says_so(self, client: Client) -> None:
        for tool, name in (
            ("find_stop", "query"),
            ("next_departures", "stop"),
            ("stop_diversions", "stop"),
        ):
            [left_out] = (await call(client, tool, **{name: "Bourse"}))["left_out"]
            assert left_out["operator"] == "De Lijn"
            assert "belgian-transit-mcp setup" in left_out["reason"]
        text = await error(client, "next_departures", stop="Bourse", operator="De Lijn")
        assert "belgian-transit-mcp setup" in text

    async def test_rejected_key_leaves_brussels_working(
        self, client_with_key: Client, respx_mock: respx.MockRouter
    ) -> None:
        respx_mock.get(url__startswith=DELIJN_SEARCH_URL).respond(401)
        result = await call(client_with_key, "next_departures", stop="Bourse")
        assert result["total"] == 8
        assert result["left_out"] == [
            {"operator": "De Lijn", "reason": "De Lijn rejected the API key."}
        ]

    async def test_stib_failure_leaves_de_lijn_working(
        self,
        client_with_key: Client,
        respx_mock: respx.MockRouter,
        routes: dict[str, respx.Route],
    ) -> None:
        mock_delijn_stop(respx_mock, "Antwerpen Meir")
        respx_mock.get(url__startswith=f"{DELIJN_CORE_URL}/haltes/lijst/").respond(
            200, json={"halteDoorkomstenLijst": []}
        )
        routes["stops"].respond(403)
        result = await call(client_with_key, "next_departures", stop="Meir")
        assert (result["operator"], result["stop"]) == ("De Lijn", "Antwerpen Meir")
        [left_out] = result["left_out"]
        assert left_out["operator"] == OPERATOR
        assert "HTTP 403" in left_out["reason"]

    async def test_both_fail(self, client: Client, routes: dict[str, respx.Route]) -> None:
        routes["stops"].respond(403)
        text = await error(client, "find_stop", query="Bourse")
        assert "De Lijn was left out" in text
        assert "STIB/MIVB was left out" in text


class TestLimit:
    @pytest.mark.parametrize(
        ("headers", "message"),
        [
            ({}, "Try again in a minute"),
            ({"Retry-After": "40"}, "after about 40 seconds"),
            ({"Retry-After": "1500"}, "after about 25 minutes"),
            ({"Retry-After": "36000"}, "after about 10 hours"),
        ],
    )
    async def test_limit_reached_is_not_retried(
        self,
        client: Client,
        routes: dict[str, respx.Route],
        headers: dict[str, str],
        message: str,
    ) -> None:
        routes["waiting_times"].mock(return_value=httpx.Response(429, headers=headers))
        text = await error(client, "next_departures", stop="Bourse")
        assert "100 requests a day and 10 a minute" in text
        assert message in text
        assert routes["waiting_times"].call_count == 1

    async def test_unexpected_shape(self, client: Client, routes: dict[str, respx.Route]) -> None:
        routes["messages"].respond(200, json={"results": [{"content": "[]"}]})
        assert "unexpected shape" in await error(client, "stop_diversions", stop="Bourse")


async def test_requests_do_not_say_which_stop(client: Client, respx_mock: respx.MockRouter) -> None:
    await call(client, "next_departures", stop="Bourse", line="4")
    await call(client, "stop_diversions", stop="Bourse")
    assert {str(c.request.url) for c in respx_mock.calls} == {
        f"{STIB_BASE_URL}/static/StopDetails",
        f"{STIB_BASE_URL}/rt/WaitingTimes",
        f"{STIB_BASE_URL}/rt/TravellersInformation",
    }


@pytest.mark.usefixtures("restore_logging")
@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
async def test_logs_do_not_say_which_stop(
    client: Client,
    routes: dict[str, respx.Route],
    capsys: pytest.CaptureFixture[str],
    level: str,
) -> None:
    configure_logging(level)
    logging.getLogger("mcp").setLevel(logging.WARNING)

    def change(passings: list[dict[str, Any]]) -> None:
        passings[0]["expectedArrivalTime"] = "1894x"

    change_passings(routes["waiting_times"], "0606", "4", change)
    await call(client, "find_stop", query="Bourse")
    await error(client, "next_departures", stop="Bourse")
    await error(client, "next_departures", stop="0601", line="999x")
    await call(client, "stop_diversions", stop="Bourse")
    await error(client, "stop_diversions", stop="Kraainem Xqzv")
    log = capsys.readouterr().err
    assert "/rt/WaitingTimes" in log
    assert "unexpected response shape" in log
    for private in ("bourse", "beurs", "kraainem", "0601", "0606", "1894", "999x"):
        assert private not in log.lower()
