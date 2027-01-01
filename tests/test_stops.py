import pytest

from belgian_transit_mcp.delijn_stops import DeLijnPlatform, find_stops
from belgian_transit_mcp.errors import InvalidInputError, NotFoundError
from belgian_transit_mcp.names import ALL_WORDS, EXACT, WORD_STARTS
from belgian_transit_mcp.stops import Operator, Platform, Stop, StopSearch, resolve


def search(query: str, *names: str, complete: bool = True) -> StopSearch:
    platforms = [
        DeLijnPlatform(1, str(100000 + i), name, 51.2, 4.4) for i, name in enumerate(names)
    ]
    return find_stops(query, platforms, complete=complete)


def one(query: str, *names: str, complete: bool = True) -> Stop:
    return resolve(query, [search(query, *names, complete=complete)])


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
    found = DeLijnPlatform(1, "100000", name, 51.2, 4.4)
    assert (found.stop_name, found.label) == (stop, platform)


def test_platforms_and_directions_are_one_stop() -> None:
    names = ("Gent Zuid perron 1", "Gent Zuid perron 2", "Gent Zuid", "Gent Zuidpark")
    stop = one("gent zuid", *names)
    assert stop.name == "Gent Zuid"
    assert len(stop.platforms) == 3


@pytest.mark.parametrize("query", ["Groenplaats", "groenplaats antwerpen", "Antwerpen Groen"])
def test_part_of_a_name_that_fits_one_stop(query: str) -> None:
    assert one(query, "Antwerpen Groenplaats", "Zoutleeuw Kerk").name == ("Antwerpen Groenplaats")


def test_part_of_a_name_that_fits_several() -> None:
    with pytest.raises(InvalidInputError, match="Gent Korenmarkt; Mechelen Korenmarkt"):
        one("Korenmarkt", "Gent Korenmarkt perron 2", "Mechelen Korenmarkt")


def test_the_user_chooses() -> None:
    with pytest.raises(InvalidInputError, match=r"Ask the user which one.+ with its full name\.$"):
        one("Korenmarkt", "Gent Korenmarkt perron 2", "Mechelen Korenmarkt")


def test_full_name_wins_over_longer_ones() -> None:
    names = ("Aarschot Parkeerpark Aarschot Station", "Aarschot Station perron 1")
    assert one("Aarschot Station", *names).name == "Aarschot Station"


def test_stop_that_only_looks_like_it_is_not_guessed() -> None:
    with pytest.raises(NotFoundError, match=r"Similar names\. De Lijn: Antwerpen Groenplaats"):
        one("Groenplats", "Antwerpen Groenplaats")


def test_one_match_in_an_incomplete_list_is_not_enough() -> None:
    with pytest.raises(InvalidInputError, match="and more"):
        one("Zuid", "Gent Zuid", complete=False)
    assert one("Gent Zuid", "Gent Zuid", complete=False).name == "Gent Zuid"


def test_number_of_a_platform() -> None:
    assert one("100000", "Gent Zuid").name == "Gent Zuid"


def test_nothing_found() -> None:
    with pytest.raises(NotFoundError, match="names are Dutch"):
        one("xqzv")


def result(operator: Operator, *matches: tuple[str, float], complete: bool = True) -> StopSearch:
    platform = Platform("1", "1", None, 50.8, 4.3)
    stops = tuple((Stop(operator, name, (platform,)), score) for name, score in matches)
    return StopSearch(operator, stops, (), complete=complete)


class TestTwoOperators:
    def test_full_name_does_not_win_over_part_of_a_name_at_the_other(self) -> None:
        searches = [
            result("De Lijn", ("Antwerpen Meir", ALL_WORDS), ("Aalst Meirstraat", WORD_STARTS)),
            result("STIB/MIVB", ("MEIR", EXACT), ("MEIRE", WORD_STARTS)),
        ]
        with pytest.raises(InvalidInputError) as info:
            resolve("Meir", searches)
        assert "De Lijn: Antwerpen Meir. STIB/MIVB: MEIR. " in str(info.value)
        assert str(info.value).endswith(
            "Ask the user which one, unless the conversation already makes it clear. Then call "
            "again with its full name and its operator."
        )

    def test_full_name_wins_over_the_start_of_a_word_at_the_other(self) -> None:
        searches = [
            result("De Lijn", ("Gent Parkplein", WORD_STARTS)),
            result("STIB/MIVB", ("PARK", EXACT)),
        ]
        assert resolve("Park", searches).operator == "STIB/MIVB"

    def test_only_one_has_it(self) -> None:
        # An incomplete list without any match says nothing about the other operator's stop.
        searches = [
            result("De Lijn", complete=False),
            result("STIB/MIVB", ("BOURSE / BEURS", WORD_STARTS)),
        ]
        assert resolve("Bours", searches).name == "BOURSE / BEURS"

    def test_neither(self) -> None:
        with pytest.raises(NotFoundError, match="No De Lijn or STIB/MIVB stop matches 'xqzv'"):
            resolve("xqzv", [result("De Lijn"), result("STIB/MIVB")])
