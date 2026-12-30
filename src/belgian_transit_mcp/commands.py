"""The ``setup`` and ``check`` commands.

They print to the terminal, so nothing the server runs may import this module: under the
server, stdout carries the MCP protocol.
"""

import argparse
import asyncio
import getpass
import sys
from collections.abc import Awaitable

from pydantic import SecretStr

from belgian_transit_mcp import server
from belgian_transit_mcp.config import DELIJN_KEY_HELP, DELIJN_KEY_URL, Settings
from belgian_transit_mcp.credentials import (
    delete_key,
    ensure_store,
    read_key,
    save_key,
    with_stored_key,
)
from belgian_transit_mcp.delijn import build_delijn
from belgian_transit_mcp.errors import (
    ConfigError,
    CredentialStoreError,
    NotFoundError,
    TransitError,
)
from belgian_transit_mcp.irail import IRail
from belgian_transit_mcp.log import configure_logging
from belgian_transit_mcp.stib import build_stib

CHECK_ORIGIN = "BE.NMBS.008892007"  # Gent-Sint-Pieters
CHECK_DESTINATION = "BE.NMBS.008813003"  # Brussel-Centraal
CHECK_STOP = "Groenplaats"

VARIABLE_IGNORED = "DELIJN_API_KEY is also set here. It is ignored, so you can remove it."
USE_THE_VARIABLE = "Set the DELIJN_API_KEY environment variable instead."


def run(args: argparse.Namespace) -> int:
    """Run the parsed command and return its exit code."""
    # The commands report failures themselves, so the request logs would only repeat them.
    configure_logging("ERROR")
    try:
        settings = Settings.from_env()
        if args.command == "check":
            return asyncio.run(check(settings))
        if args.reset:
            return reset(settings)
        if args.show:
            return show(settings)
        return setup(settings)
    except TransitError as exc:
        return _fail(str(exc))
    except (KeyboardInterrupt, EOFError):
        return _fail("\nCancelled.")


def setup(settings: Settings) -> int:
    """Ask for a De Lijn key, test it, and store it only if it works."""
    try:
        ensure_store()
    except CredentialStoreError as exc:
        return _fail(f"{exc} {USE_THE_VARIABLE}")
    # Without a terminal, getpass would wait forever on Windows and echo the key elsewhere.
    # stdin alone doesn't tell: Windows also reports the null device as a terminal.
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return _fail(
            "Run `belgian-transit-mcp setup` in an interactive terminal, so it can hide the key."
        )

    print(f"Get a free De Lijn key at {DELIJN_KEY_URL} (product Open Data Free).")
    print("Paste it below. It stays hidden, and is only saved if a test request works.")
    key = SecretStr(getpass.getpass("De Lijn API key: ").strip())
    if not key.get_secret_value():
        return _fail("No key entered. Nothing was saved.")

    try:
        asyncio.run(_count_stops(key, settings))
    except ConfigError as exc:
        return _fail(f"{exc} Nothing was saved.")
    except TransitError as exc:
        return _fail(f"Could not test the key: {exc} Nothing was saved.")

    try:
        save_key(key)
    except CredentialStoreError as exc:
        return _fail(f"The key works, but was not saved. {exc} {USE_THE_VARIABLE}")
    print("The key works and is saved in the system's credential store.")
    if settings.delijn_api_key is not None:
        print(VARIABLE_IGNORED)
    print("Restart your MCP client to use it.")
    return 0


def show(settings: Settings) -> int:
    """Say whether a key is set and where it comes from, without any part of the key."""
    stored = None
    try:
        stored = read_key()
    except CredentialStoreError as exc:
        print(exc)
    if stored is not None:
        print("De Lijn API key: set, from the system's credential store.")
        if settings.delijn_api_key is not None:
            print(VARIABLE_IGNORED)
    elif settings.delijn_api_key is not None:
        print("De Lijn API key: set, from the DELIJN_API_KEY environment variable.")
    else:
        print(f"De Lijn API key: not set. To set one, {DELIJN_KEY_HELP}.")
    return 0


def reset(settings: Settings) -> int:
    if delete_key():
        print("Removed the De Lijn API key from the system's credential store.")
    else:
        print("There is no stored De Lijn API key.")
    if settings.delijn_api_key is not None:
        print("DELIJN_API_KEY is set here, so that key applies now.")
    return 0


async def check(settings: Settings) -> int:
    """Ask iRail and STIB/MIVB for each kind of data, and De Lijn if there is a key.

    Returns 1 on a failure.
    """
    try:
        settings = with_stored_key(settings)
    except CredentialStoreError as exc:
        print(exc, file=sys.stderr)

    irail = server.build_irail(settings)
    reports = [
        _report("stations", _stations(irail)),
        _report("departures", _departures(irail)),
        _report("trips", _trips(irail)),
        _report("train", _train(irail)),
        _report("disruptions", _disruptions(irail)),
        _report("STIB/MIVB", _stib(settings)),
    ]
    if settings.delijn_api_key is not None:
        reports.append(_report("De Lijn", _delijn(settings.delijn_api_key, settings)))
    try:
        results = await asyncio.gather(*reports)
    finally:
        await irail.aclose()
    if settings.delijn_api_key is None:
        # The key is optional, so this is a choice and not a failure.
        print(f"[skip] De Lijn: not configured. To set a key, {DELIJN_KEY_HELP}.")
    return 0 if all(results) else 1


async def _report(what: str, answer: Awaitable[str]) -> bool:
    try:
        detail = await answer
    except TransitError as exc:
        print(f"[fail] {what}: {exc}")
        return False
    print(f"[ ok ] {what}: {detail}")
    return True


async def _stations(irail: IRail) -> str:
    return f"{len(await irail.stations())} stations"


async def _departures(irail: IRail) -> str:
    station = (await irail.stations()).resolve(CHECK_ORIGIN)
    board = await irail.board(station, "departures", None, 1, "en")
    return f"{board.total} trains from {station.name} in the next hour"


async def _trips(irail: IRail) -> str:
    stations = await irail.stations()
    origin, destination = stations.resolve(CHECK_ORIGIN), stations.resolve(CHECK_DESTINATION)
    plan = await irail.trips(origin, destination, "departure", None, 1, "en")
    return f"{plan.total} trips from {origin.name} to {destination.name}"


async def _train(irail: IRail) -> str:
    # Train numbers change with the timetable, so follow one that runs now.
    stations = await irail.stations()
    origin, destination = stations.resolve(CHECK_ORIGIN), stations.resolve(CHECK_DESTINATION)
    plan = await irail.trips(origin, destination, "departure", None, 1, "en")
    trains = [leg.train for trip in plan.trips for leg in trip.legs if leg.train is not None]
    if not trains:
        raise NotFoundError(f"No train from {origin.name} to {destination.name} to follow.")
    run = await irail.train(trains[0], None, "en")
    return f"{run.train} with {len(run.stops)} stops"


async def _disruptions(irail: IRail) -> str:
    return f"{(await irail.disruptions('en')).total} messages"


async def _stib(settings: Settings) -> str:
    stib = build_stib(settings)
    try:
        stops, platforms, messages = await stib.counts()
    finally:
        await stib.aclose()
    return f"{stops} stops, waiting times at {platforms} platforms, {messages} messages"


async def _delijn(key: SecretStr, settings: Settings) -> str:
    return f"{await _count_stops(key, settings)} stops match {CHECK_STOP}"


async def _count_stops(key: SecretStr, settings: Settings) -> int:
    delijn = build_delijn(key, settings)
    try:
        return await delijn.count_stops(CHECK_STOP)
    finally:
        await delijn.aclose()


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1
