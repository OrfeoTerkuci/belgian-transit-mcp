"""Record test fixtures from the live De Lijn API. It needs a key: see docs/delijn-key.md.

    uv run python scripts/record_delijn_fixtures.py

Links are left out and lists are kept short, but values are never changed. The tests check exact
times and lines, so they need an update after recording again.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from belgian_transit_mcp.config import (
    DELIJN_CORE_URL,
    DELIJN_KEY_HEADER,
    DELIJN_SEARCH_URL,
    USER_AGENT,
    Settings,
)
from belgian_transit_mcp.credentials import with_stored_key

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "delijn"
PAUSE_SECONDS = 1

SEARCHES = {
    "search_groenplaats": "Groenplaats",  # one stop, plus hits that only look alike
    "search_korenmarkt": "Korenmarkt",  # a stop in two cities
    "search_mechelen": "Mechelen Station",  # platforms in two of De Lijn's regions
    "search_gent": "Gent Sint-Pietersstation",
    "search_nothing": "xqzv",
}
# To record again, look for stops with a planned diversion and a current disruption.
MESSAGE_STOPS = "1_102833_1_102834_1_103761_2_204911_2_201242"


def get(client: httpx.Client, url: str, **params: int) -> dict[str, Any]:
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


def record(client: httpx.Client) -> None:
    for name, query in SEARCHES.items():
        url = f"{DELIJN_SEARCH_URL}/zoek/haltes/{quote(query)}"
        write(name, get(client, url, maxAantalHits=100))

    mechelen = json.loads((FIXTURES / "search_mechelen.json").read_text(encoding="utf-8"))
    stops = "_".join(f"{s['entiteitnummer']}_{s['haltenummer']}" for s in mechelen["haltes"])
    board = get(client, f"{DELIJN_CORE_URL}/haltes/lijst/{stops}/real-time", maxAantalDoorkomsten=3)
    write("departures_mechelen", board)

    lines = sorted(
        {
            (d["entiteitnummer"], d["lijnnummer"])
            for stop in board["halteDoorkomstenLijst"]
            for passing in stop["halteDoorkomsten"]
            for d in passing["doorkomsten"]
        }
    )
    keys = "_".join(f"{region}_{number}" for region, number in lines)
    write("lines_mechelen", get(client, f"{DELIJN_CORE_URL}/lijnen/lijst/{keys}"))

    messages = get(client, f"{DELIJN_CORE_URL}/haltes/lijst/{MESSAGE_STOPS}/berichten")
    write("messages", messages)
    lines = sorted(
        {
            (d["entiteitnummer"], d["lijnnummer"])
            for stop in messages["halteBerichten"]
            for message in stop["berichten"]
            for d in message["lijnrichtingen"]
        }
    )
    keys = "_".join(f"{region}_{number}" for region, number in lines)
    write("lines_messages", get(client, f"{DELIJN_CORE_URL}/lijnen/lijst/{keys}"))


def write(name: str, data: dict[str, Any]) -> None:
    text = json.dumps(data, indent=1, ensure_ascii=False)
    (FIXTURES / f"{name}.json").write_text(text + "\n", encoding="utf-8", newline="\n")
    print(f"wrote tests/fixtures/delijn/{name}.json")


def main() -> int:
    key = with_stored_key(Settings.from_env()).delijn_api_key
    if key is None:
        print("No De Lijn API key: run `belgian-transit-mcp setup` first.")
        return 1
    FIXTURES.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT, DELIJN_KEY_HEADER: key.get_secret_value()}
    with httpx.Client(headers=headers, timeout=15) as client:
        record(client)
    return 0


if __name__ == "__main__":
    sys.exit(main())
