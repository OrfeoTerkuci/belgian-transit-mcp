"""The De Lijn tools, through the MCP server and with recorded responses."""

import json
import logging
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import httpx
import pytest
import respx
from mcp import Client
from mcp.types import CallToolResult, TextContent
from pydantic import SecretStr

from belgian_transit_mcp import delijn
from belgian_transit_mcp.config import (
    BRUSSELS,
    DELIJN_CORE_URL,
    DELIJN_KEY_HEADER,
    DELIJN_SEARCH_URL,
    Settings,
)
from belgian_transit_mcp.log import configure_logging
from belgian_transit_mcp.server import create_server
from belgian_transit_mcp.upstream.ratelimit import RateLimiter
from tests.conftest import mock_irail, mock_stations, mock_stib, read_fixture

pytestmark = pytest.mark.anyio

KEY = "test-key"
BOARD_URL = rf"{DELIJN_CORE_URL}/haltes/lijst/[\d_]+/real-time"
MESSAGES_URL = rf"{DELIJN_CORE_URL}/haltes/lijst/[\d_]+/berichten"
LINES_URL = rf"{DELIJN_CORE_URL}/lijnen/lijst/[\d_]+"


@pytest.fixture(autouse=True)
def _no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    async def acquire(_self: object) -> None:
        pass

    monkeypatch.setattr(RateLimiter, "acquire", acquire)


@pytest.fixture(autouse=True)
def _when_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delijn, "now", lambda: datetime(2026, 12, 29, 17, 12, tzinfo=BRUSSELS))


@pytest.fixture
async def client(respx_mock: respx.MockRouter) -> AsyncIterator[Client]:
    # The tools also search STIB/MIVB, unless the operator is given.
    mock_stib(respx_mock)
    settings = Settings(delijn_api_key=SecretStr(KEY))
    async with Client(create_server(settings), raise_exceptions=True) as c:
        yield c


def mock_search(router: respx.MockRouter, name: str) -> respx.Route:
    return router.get(url__startswith=f"{DELIJN_SEARCH_URL}/zoek/haltes/").respond(
        200, json=read_fixture(f"delijn/search_{name}")
    )


def mock_core(router: respx.MockRouter, url: str, data: object) -> respx.Route:
    return router.get(url__regex=url).respond(200, json=data)


async def call(client: Client, tool: str, **arguments: object) -> dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return result.structured_content


async def error(client: Client, tool: str, **arguments: object) -> str:
    result: CallToolResult = await client.call_tool(tool, arguments)
    assert result.is_error
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


class TestFindStop:
    async def test_groups_platforms(self, client: Client, respx_mock: respx.MockRouter) -> None:
        mock_search(respx_mock, "mechelen")
        result = await call(client, "find_stop", query="Mechelen Station")
        assert [(s["name"], s["exact"], len(s["platforms"])) for s in result["stops"]] == [
            ("Mechelen Station", True, 15),
            ("Mechelen Nekkerspoel station", False, 2),
        ]
        assert result["stops"][0]["platforms"][0] == {"stop_id": "105169", "platform": "1"}

    async def test_leaves_out_hits_that_only_look_alike(
        self, client: Client, respx_mock: respx.MockRouter
    ) -> None:
        mock_search(respx_mock, "groenplaats")
        result = await call(client, "find_stop", query="Groenplaats")
        assert [s["name"] for s in result["stops"]] == ["Antwerpen Groenplaats"]
        assert result["similar_only"] is False
        # De Lijn's search swaps the two.
        assert (result["stops"][0]["latitude"], result["stops"][0]["longitude"]) == (
            51.21862,
            4.4017,
        )

    async def test_typo_lists_what_looks_alike(
        self, client: Client, respx_mock: respx.MockRouter
    ) -> None:
        mock_search(respx_mock, "groenplaats")
        result = await call(client, "find_stop", query="Groenplats")
        assert result["similar_only"] is True
        assert result["stops"][0]["name"] == "Antwerpen Groenplaats"

    async def test_nothing_found(self, client: Client, respx_mock: respx.MockRouter) -> None:
        mock_search(respx_mock, "nothing")
        assert "No De Lijn or STIB/MIVB stop matches 'xqzv'" in await error(
            client, "find_stop", query="xqzv"
        )

    async def test_punctuation_is_not_sent(
        self, client: Client, respx_mock: respx.MockRouter
    ) -> None:
        route = mock_search(respx_mock, "nothing")
        await error(client, "find_stop", query="Kerk/Dorp?")
        assert route.calls.last.request.url.path.endswith("/zoek/haltes/Kerk Dorp")
        await error(client, "find_stop", query="/?")
        assert route.call_count == 1


class TestNextDepartures:
    @pytest.fixture(autouse=True)
    def board(self, respx_mock: respx.MockRouter) -> respx.Route:
        mock_search(respx_mock, "mechelen")
        mock_core(respx_mock, LINES_URL, read_fixture("delijn/lines_mechelen"))
        return mock_core(respx_mock, BOARD_URL, read_fixture("delijn/departures_mechelen"))

    async def test_late_departure_with_public_line_number(
        self, client: Client, board: respx.Route
    ) -> None:
        result = await call(client, "next_departures", stop="Mechelen Station", line="50")
        # The internal number of line 50 is 500.
        assert result["departures"] == [
            {
                "operator": "De Lijn",
                "line": "50",
                "destination": "Antwerpen Zuid",
                "stop_id": "105221",
                "platform": "10",
                "scheduled": "2026-12-29T16:50:00+01:00",
                "live": "2026-12-29T17:12:46+01:00",
                "delay_minutes": 23,
                "cancelled": False,
                "notice": None,
            }
        ]
        assert board.calls.last.request.headers[DELIJN_KEY_HEADER] == KEY

    async def test_no_live_time(self, client: Client) -> None:
        result = await call(client, "next_departures", stop="Mechelen Station", line="51A")
        first = next(d for d in result["departures"] if d["platform"] == "11")
        assert first["scheduled"] == "2026-12-29T17:12:00+01:00"
        assert (first["live"], first["delay_minutes"], first["cancelled"]) == (None, None, False)

    async def test_line_from_another_region_than_the_stop(self, client: Client) -> None:
        # Platform 13 belongs to region 1, but line 25 to region 3.
        result = await call(client, "next_departures", stop="Mechelen Station", line="25")
        assert [d["platform"] for d in result["departures"]] == ["13"]

    async def test_all_platforms_in_order(self, client: Client) -> None:
        result = await call(client, "next_departures", stop="Mechelen Station", limit=5)
        assert len(result["departures"]) == 5
        assert result["total"] > 5
        times = [d["live"] or d["scheduled"] for d in result["departures"]]
        assert times == sorted(times)

    async def test_leaves_out_what_already_left(self, client: Client) -> None:
        # One of line 51a left at 17:05, ten minutes early. The others have no live time.
        result = await call(client, "next_departures", stop="Mechelen Nekkerspoel station")
        assert result["departures"][0]["live"] == "2026-12-29T17:11:21+01:00"
        assert [d["live"] for d in result["departures"] if d["line"] == "51a"] == [None]

    async def test_cancelled(self, client: Client, respx_mock: respx.MockRouter) -> None:
        data = read_fixture("delijn/departures_mechelen")
        departure = data["halteDoorkomstenLijst"][0]["halteDoorkomsten"][0]["doorkomsten"][0]
        departure["status"] = "CANCELLED"
        departure["predictionStatussen"] = ["GESCHRAPT", "GEENREALTIME"]
        mock_core(respx_mock, BOARD_URL, data)
        result = await call(client, "next_departures", stop="Mechelen Station", line="2")
        [cancelled] = [d for d in result["departures"] if d["cancelled"]]
        assert (cancelled["live"], cancelled["delay_minutes"]) == (None, None)

    async def test_unknown_line_lists_the_others(self, client: Client) -> None:
        text = await error(client, "next_departures", stop="Mechelen Station", line="999")
        assert "No departures of line 999 at Mechelen Station" in text
        assert "51a" in text

    async def test_line_that_de_lijn_does_not_know(
        self, client: Client, respx_mock: respx.MockRouter
    ) -> None:
        respx_mock.get(url__regex=LINES_URL).respond(404)
        result = await call(client, "next_departures", stop="Mechelen Station")
        assert {d["line"] for d in result["departures"]} == {None}

    async def test_no_departures(self, client: Client, respx_mock: respx.MockRouter) -> None:
        mock_core(respx_mock, BOARD_URL, {"halteDoorkomstenLijst": [{"halteDoorkomsten": []}]})
        result = await call(client, "next_departures", stop="Mechelen Station", line="2")
        assert (result["total"], result["departures"]) == (0, [])

    async def test_repeated_question_costs_no_request(
        self, client: Client, respx_mock: respx.MockRouter
    ) -> None:
        await call(client, "next_departures", stop="Mechelen Station")
        count = len(respx_mock.calls)
        await call(client, "next_departures", stop="mechelen station", line="2")
        assert len(respx_mock.calls) == count == 4

    async def test_ambiguous_stop(self, client: Client, respx_mock: respx.MockRouter) -> None:
        mock_search(respx_mock, "korenmarkt")
        text = await error(client, "next_departures", stop="Korenmarkt")
        assert "Gent Korenmarkt; Mechelen Korenmarkt" in text


class TestStopDiversions:
    @pytest.fixture(autouse=True)
    def messages(self, respx_mock: respx.MockRouter) -> None:
        mock_search(respx_mock, "gent")
        mock_core(respx_mock, LINES_URL, read_fixture("delijn/lines_messages"))
        mock_core(respx_mock, MESSAGES_URL, read_fixture("delijn/messages"))

    async def test_kinds(self, client: Client) -> None:
        result = await call(client, "stop_diversions", stop="Gent Sint-Pietersstation")
        assert [m["kind"] for m in result["messages"]] == ["planned", "disruption", "disruption"]
        assert result["messages"][1] == {
            "operator": "De Lijn",
            "kind": "disruption",
            "title": "Unexpected disruption",
            "text": "T1: Platform 1 canceled. Tram T1 to Expo at platform 1 bis",
            "starts_at": "2026-09-14T06:30:47+02:00",
            "ends_at": "2026-12-30T06:00:00+01:00",
            "lines": ["T1"],
            "stop_ids": ["204911"],
            "platforms": ["1"],
        }

    async def test_language(self, client: Client) -> None:
        result = await call(
            client, "stop_diversions", stop="Gent Sint-Pietersstation", language="fr"
        )
        assert result["messages"][1]["title"] == "Perturbation inattendue"
        assert "arrêts" in result["messages"][0]["title"]

    async def test_same_message_at_two_platforms(
        self, client: Client, respx_mock: respx.MockRouter
    ) -> None:
        data = read_fixture("delijn/messages")
        platforms = {p["halte"]["haltenummer"]: p for p in data["halteBerichten"]}
        platforms["201242"]["berichten"] = platforms["204911"]["berichten"]
        mock_core(respx_mock, MESSAGES_URL, data)
        result = await call(client, "stop_diversions", stop="Gent Sint-Pietersstation")
        assert [m["platforms"] for m in result["messages"][1:]] == [["1", "18"]]

    async def test_missing_translation_falls_back_to_dutch(
        self, client: Client, respx_mock: respx.MockRouter
    ) -> None:
        data = read_fixture("delijn/messages")
        for platform in data["halteBerichten"]:
            for message in platform["berichten"]:
                del message["titel"]["engels"]
        mock_core(respx_mock, MESSAGES_URL, data)
        result = await call(client, "stop_diversions", stop="Gent Sint-Pietersstation")
        assert result["messages"][1]["title"] == "Onverwachte hinder"

    async def test_no_messages(self, client: Client, respx_mock: respx.MockRouter) -> None:
        mock_core(respx_mock, MESSAGES_URL, {"halteBerichten": []})
        result = await call(client, "stop_diversions", stop="Gent Sint-Pietersstation")
        assert result["messages"] == []


class TestKey:
    @pytest.mark.parametrize("key", [None, SecretStr("bad key")])
    async def test_trains_work_without_a_usable_key(
        self, respx_mock: respx.MockRouter, key: SecretStr | None
    ) -> None:
        mock_stations(respx_mock)
        mock_irail(respx_mock, "/liveboard", "departures")
        mock_stib(respx_mock)
        settings = Settings(delijn_api_key=key)
        async with Client(create_server(settings), raise_exceptions=True) as client:
            await call(client, "next_trains", station="Brussel-Zuid")
            for tool, name in (
                ("find_stop", "query"),
                ("next_departures", "stop"),
                ("stop_diversions", "stop"),
            ):
                text = await error(client, tool, **{name: "Gent Korenmarkt"})
                assert "belgian-transit-mcp setup" in text
                assert "bad key" not in text

    @pytest.mark.parametrize(
        ("response", "message"),
        [
            (httpx.Response(401), "rejected the API key"),
            (httpx.Response(403), "HTTP 403"),
            (httpx.Response(200, json={"haltes": 1}), "unexpected shape"),
        ],
    )
    async def test_failures_are_tool_errors(
        self, client: Client, respx_mock: respx.MockRouter, response: httpx.Response, message: str
    ) -> None:
        respx_mock.get(url__startswith=DELIJN_SEARCH_URL).mock(return_value=response)
        text = await error(client, "find_stop", query="Gent Korenmarkt", operator="De Lijn")
        assert message in text
        assert KEY not in text


@pytest.mark.usefixtures("restore_logging")
@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
async def test_logs_do_not_say_which_stop(
    client: Client, respx_mock: respx.MockRouter, capsys: pytest.CaptureFixture[str], level: str
) -> None:
    configure_logging(level)
    logging.getLogger("mcp").setLevel(logging.WARNING)
    mock_search(respx_mock, "mechelen")
    mock_core(respx_mock, LINES_URL, read_fixture("delijn/lines_mechelen"))
    mock_core(respx_mock, BOARD_URL, read_fixture("delijn/departures_mechelen"))
    mock_core(respx_mock, MESSAGES_URL, {"wrong": "shape"})
    await call(client, "next_departures", stop="Mechelen Station")
    await error(client, "next_departures", stop="Mechelen Station", line="999x")
    await error(client, "stop_diversions", stop="Mechelen Station")
    log = capsys.readouterr().err
    paths = [p for line in log.splitlines() if (p := json.loads(line).get("path"))]
    assert any("{stops}" in path for path in paths)
    assert "unexpected response shape" in log
    for private in ("Mechelen", "105169", "999x", KEY):
        assert private not in log
