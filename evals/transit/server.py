"""The transit server of this checkout, answering from made-up data.

The tools, descriptions, parsing and errors are the real ones; only HTTP is replaced. respx
rejects any request without a mock, so nothing reaches iRail, De Lijn or STIB/MIVB.
``create_server`` is called directly, which skips the credential store: no De Lijn key is read.
"""

import sys

import respx
from httpx import Request, Response

from belgian_transit_mcp.config import (
    DELIJN_CORE_URL,
    DELIJN_SEARCH_URL,
    IRAIL_BASE_URL,
    IRAIL_MAX_RATE,
    STIB_BASE_URL,
    Settings,
)
from belgian_transit_mcp.log import configure_logging
from belgian_transit_mcp.server import create_server
from evals.transit.upstream import Clock, DeLijn, IRail, Stib, now


def mock_upstreams(router: respx.MockRouter, clock: Clock = now) -> None:
    irail, delijn, stib = IRail(clock), DeLijn(clock), Stib(clock)

    def path(request: Request, base: str) -> str:
        return str(request.url.copy_with(query=None)).removeprefix(base)

    def from_irail(request: Request) -> Response:
        return irail.answer(path(request, IRAIL_BASE_URL), dict(request.url.params))

    def search(request: Request) -> Response:
        return delijn.search(request.url.path.rpartition("/")[2])

    def from_delijn(request: Request) -> Response:
        return delijn.answer(path(request, DELIJN_CORE_URL))

    def from_stib(request: Request) -> Response:
        return stib.answer(path(request, STIB_BASE_URL))

    router.get(url__startswith=f"{IRAIL_BASE_URL}/").mock(side_effect=from_irail)
    router.get(url__startswith=f"{DELIJN_SEARCH_URL}/zoek/haltes/").mock(side_effect=search)
    router.get(url__startswith=f"{DELIJN_CORE_URL}/").mock(side_effect=from_delijn)
    router.get(url__startswith=f"{STIB_BASE_URL}/").mock(side_effect=from_stib)


def settings() -> Settings:
    return Settings.model_validate({"delijn_api_key": "made-up", "rate_per_sec": IRAIL_MAX_RATE})


def main() -> None:
    configure_logging("WARNING")
    with respx.mock(assert_all_called=False) as router:
        mock_upstreams(router)
        create_server(settings()).run()


if __name__ == "__main__":
    sys.exit(main())
