import pytest

from trains_mcp.errors import InvalidInputError, NotFoundError
from trains_mcp.stops import Platform, StopSearch, find_stops


def search(query: str, *names: str, complete: bool = True) -> StopSearch:
    platforms = [Platform(1, str(100000 + i), name, 51.2, 4.4) for i, name in enumerate(names)]
    return find_stops(query, platforms, complete=complete)


@pytest.mark.parametrize(
    ("name", "stop", "platform"),
    [
        ("Gent Korenmarkt perron 3", "Gent Korenmarkt", "3"),
        ("Mechelen Station perron 15 (eindhalte)", "Mechelen Station", "15 (eindhalte)"),
        ("Antwerpen Roosevelt perron A5", "Antwerpen Roosevelt", "A5"),
        ("Antwerpen Roosevelt perron Osy", "Antwerpen Roosevelt", "Osy"),
        ("Brussel Noord opstaphalte", "Brussel Noord", "opstaphalte"),
        ("Antwerpen Groenplaats", "Antwerpen Groenplaats", None),
        ("Aalst Perronstraat", "Aalst Perronstraat", None),
    ],
)
def test_platform_is_split_from_the_name(name: str, stop: str, platform: str | None) -> None:
    found = Platform(1, "100000", name, 51.2, 4.4)
    assert (found.stop_name, found.label) == (stop, platform)


def test_platforms_and_directions_are_one_stop() -> None:
    names = ("Gent Zuid perron 1", "Gent Zuid perron 2", "Gent Zuid", "Gent Zuidpark")
    stop = search("gent zuid", *names).resolve()
    assert stop.name == "Gent Zuid"
    assert len(stop.platforms) == 3


@pytest.mark.parametrize("query", ["Groenplaats", "groenplaats antwerpen", "Antwerpen Groen"])
def test_part_of_a_name_that_fits_one_stop(query: str) -> None:
    assert search(query, "Antwerpen Groenplaats", "Zoutleeuw Kerk").resolve().name == (
        "Antwerpen Groenplaats"
    )


def test_part_of_a_name_that_fits_several() -> None:
    found = search("Korenmarkt", "Gent Korenmarkt perron 2", "Mechelen Korenmarkt")
    with pytest.raises(InvalidInputError, match="Gent Korenmarkt; Mechelen Korenmarkt"):
        found.resolve()


def test_full_name_wins_over_longer_ones() -> None:
    names = ("Aarschot Parkeerpark Aarschot Station", "Aarschot Station perron 1")
    assert search("Aarschot Station", *names).resolve().name == "Aarschot Station"


def test_stop_that_only_looks_like_it_is_not_guessed() -> None:
    with pytest.raises(NotFoundError, match="Similar: Antwerpen Groenplaats"):
        search("Groenplats", "Antwerpen Groenplaats").resolve()


def test_one_match_in_an_incomplete_list_is_not_enough() -> None:
    with pytest.raises(InvalidInputError, match="and more"):
        search("Zuid", "Gent Zuid", complete=False).resolve()
    assert search("Gent Zuid", "Gent Zuid", complete=False).resolve().name == "Gent Zuid"


def test_number_of_a_platform() -> None:
    assert search("100000", "Gent Zuid").resolve().name == "Gent Zuid"


def test_nothing_found() -> None:
    with pytest.raises(NotFoundError, match="Dutch name"):
        search("xqzv").resolve()
