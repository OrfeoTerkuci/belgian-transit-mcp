"""Record test fixtures for plan_commute, from De Lijn and iRail at the same moment.

    uv run python scripts/record_commute_fixtures.py

It needs a De Lijn key: see docs/delijn-key.md. Links are left out and the boards keep only some of
the rides, but values are never changed. The tests check exact times, so they need an update after
recording again.
"""

import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from belgian_transit_mcp.config import (
    BRUSSELS,
    DELIJN_CORE_URL,
    DELIJN_KEY_HEADER,
    DELIJN_SEARCH_URL,
    IRAIL_BASE_URL,
    USER_AGENT,
    Settings,
)
from belgian_transit_mcp.credentials import with_stored_key

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "commute"
PAUSE_SECONDS = 1
RIDES = 12

# This line ends at the station, so it is on the board of the square only.
ENDING = ("3", 91, "HEEN")

STOPS = {"square": "Leuven Rector De Somerplein", "station": "Leuven Station"}
LEUVEN = "BE.NMBS.008833001"
BRUSSELS_CENTRAL = "BE.NMBS.008813003"


def get(client: httpx.Client, url: str, **params: str | int) -> dict[str, Any]:
    time.sleep(PAUSE_SECONDS)
    response = client.get(url, params=params)
    response.raise_for_status()
    return without_links(response.json())


def without_links(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: without_links(v) for k, v in value.items() if k != "links"}
    if isinstance(value, list):
        return [without_links(v) for v in value]
    return value


def departures(board: dict[str, Any]) -> list[list[dict[str, Any]]]:
    return [
        platform["doorkomsten"]
        for entry in board["halteDoorkomstenLijst"]
        for platform in entry["halteDoorkomsten"]
    ]


def ride(departure: dict[str, Any]) -> tuple[object, ...]:
    keys = ("entiteitnummer", "lijnnummer", "richting", "ritnummer")
    return (departure["doorkomstId"][:10], *(departure[k] for k in keys))


def record_delijn(client: httpx.Client) -> None:
    boards: dict[str, dict[str, Any]] = {}
    keys = ""
    for name, query in STOPS.items():
        hits = get(client, f"{DELIJN_SEARCH_URL}/zoek/haltes/{quote(query)}", maxAantalHits=100)
        hits["haltes"] = [h for h in hits["haltes"] if h["omschrijving"].startswith(query)]
        hits["aantalHits"] = len(hits["haltes"])
        write(f"search_{name}", hits)
        keys = "_".join(f"{h['entiteitnummer']}_{h['haltenummer']}" for h in hits["haltes"])
        url = f"{DELIJN_CORE_URL}/haltes/lijst/{keys}/real-time"
        boards[name] = get(client, url, maxAantalDoorkomsten=50)

    at = {
        name: {ride(d): d["dienstregelingTijdstip"] for rows in departures(board) for d in rows}
        for name, board in boards.items()
    }
    # Rides at both stops, in either direction, and one other per platform.
    shared = sorted(at["square"].keys() & at["station"].keys(), key=lambda r: at["square"][r])
    kept = set(shared[:RIDES])
    for name, board in boards.items():
        for rows in departures(board):
            others = [d for d in rows if ride(d) not in shared][:1]
            rows[:] = [d for d in rows if ride(d) in kept or d in others or ride(d)[1:4] == ENDING]
        write(f"board_{name}", board)

    # The station's key is the last one.
    write("lines_at_station", get(client, f"{DELIJN_CORE_URL}/haltes/lijst/{keys}/lijnrichtingen"))
    region, line, direction = ENDING
    url = f"{DELIJN_CORE_URL}/lijnen/{region}/{line}/lijnrichtingen/{direction}/real-time"
    rides = get(client, url)
    for found in rides["ritDoorkomsten"]:
        found["doorkomsten"] = found["doorkomsten"][-4:]
    write("rides_ending", rides)

    lines = sorted(
        {
            (d["entiteitnummer"], d["lijnnummer"])
            for board in boards.values()
            for rows in departures(board)
            for d in rows
        }
    )
    keys = "_".join(f"{region}_{number}" for region, number in lines)
    write("lines", get(client, f"{DELIJN_CORE_URL}/lijnen/lijst/{keys}"))


def record_irail(client: httpx.Client) -> None:
    for name, start, end in (
        ("trips_from_leuven", LEUVEN, BRUSSELS_CENTRAL),
        ("trips_to_leuven", BRUSSELS_CENTRAL, LEUVEN),
    ):
        params = {"from": start, "to": end, "timesel": "departure", "lang": "en", "format": "json"}
        write(name, get(client, f"{IRAIL_BASE_URL}/connections", **params))


def write(name: str, data: dict[str, Any]) -> None:
    text = json.dumps(data, indent=1, ensure_ascii=False)
    (FIXTURES / f"{name}.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"wrote tests/fixtures/commute/{name}.json")


def main() -> int:
    key = with_stored_key(Settings.from_env()).delijn_api_key
    if key is None:
        print("No De Lijn API key: run `belgian-transit-mcp setup` first.")
        return 1
    FIXTURES.mkdir(parents=True, exist_ok=True)
    print(f"recording at {datetime.now(BRUSSELS):%Y-%m-%d %H:%M}")
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(headers=headers, timeout=15) as client:
        record_irail(client)
    with httpx.Client(
        headers={**headers, DELIJN_KEY_HEADER: key.get_secret_value()}, timeout=15
    ) as client:
        record_delijn(client)
    return 0


if __name__ == "__main__":
    sys.exit(main())
