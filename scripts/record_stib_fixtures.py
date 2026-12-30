"""Record test fixtures from the live STIB/MIVB data. It doesn't need a key.

    uv run python scripts/record_stib_fixtures.py

It takes 3 of the 100 requests a day that are allowed without a key. Only a few stops are kept, but
values are never changed. The tests check exact times and lines, so they need an update after
recording again.
"""

import json
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from belgian_transit_mcp.config import STIB_BASE_URL, USER_AGENT

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "stib"
PAUSE_SECONDS = 1

STOPS = {
    "BOURSE",  # another name in Dutch, Beurs
    "KRAAINEM",  # one Dutch name and two French ones
    "CRAINHEM",
    "KRAAINEM-SHOPPING",
    "MEIR",  # also a stop of De Lijn, in Antwerp
    "SUEDE",  # two ids for one platform, 2671 and 2671F; and a theoretical time
    # To record again, look for stops with these messages, and a departure without a destination.
    "BOONDAEL GARE",  # Do not embark
    "PORTE DE NAMUR",  # Blocked vehicle
    "DELTA",  # Line diverted
}


def trim(
    stops: dict[str, Any], waiting: dict[str, Any], messages: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """Keep what is about the chosen stops."""
    kept = [s for s in stops["results"] if json.loads(s["name"])["fr"] in STOPS]
    ids = {s["id"][:4] for s in kept}
    return {
        "stops": {"results": sorted(kept, key=lambda s: s["id"])},
        "waiting_times": {"results": [r for r in waiting["results"] if r["pointid"] in ids]},
        "messages": {
            "results": [
                m
                for m in messages["results"]
                if any(p["id"][:4] in ids for p in json.loads(m["points"]))
            ]
        },
    }


def get(client: httpx.Client, path: str) -> dict[str, Any]:
    time.sleep(PAUSE_SECONDS)
    response = client.get(f"{STIB_BASE_URL}{path}")
    response.raise_for_status()
    return response.json()


def write(fixtures: dict[str, dict[str, Any]]) -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for name, data in fixtures.items():
        text = json.dumps(data, indent=1, ensure_ascii=False)
        (FIXTURES / f"{name}.json").write_text(text + "\n", encoding="utf-8", newline="\n")
        print(f"wrote tests/fixtures/stib/{name}.json")


def main() -> int:
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=15) as client:
        stops = get(client, "/static/StopDetails")
        waiting = get(client, "/rt/WaitingTimes")
        write(trim(stops, waiting, get(client, "/rt/TravellersInformation")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
