import pytest

from belgian_transit_mcp.errors import InvalidInputError, NotFoundError
from belgian_transit_mcp.models import Station, StationNames
from belgian_transit_mcp.names import normalise, without_station_words
from belgian_transit_mcp.stations import StationIndex
from tests.conftest import read_fixture


@pytest.fixture(scope="module")
def index() -> StationIndex:
    """The full station list of 24 December 2026."""
    nl, fr, en = (
        {s["id"]: s for s in read_fixture(f"stations_{lang}")["station"]}
        for lang in ("nl", "fr", "en")
    )
    return StationIndex(
        Station(
            id=i,
            name=s["standardname"],
            names=StationNames(nl=nl[i]["name"], fr=fr[i]["name"], en=s["name"]),
            latitude=float(s["locationY"]),
            longitude=float(s["locationX"]),
        )
        for i, s in en.items()
    )


def test_normalise() -> None:
    assert normalise("Liège-Saint-Lambert") == "liege st lambert"
    assert normalise("Gent-Sint-Pieters") == normalise("GENT st. pieters")


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("Leuven", "Leuven"),
        ("Louvain", "Leuven"),
        ("BE.NMBS.008833001", "Leuven"),
        ("Bergen", "Mons"),
        ("Hal", "Halle"),
        ("Bruges", "Brugge"),
        ("Bruxelles-Midi", "Brussel-Zuid/Bruxelles-Midi"),
        ("brussel zuid", "Brussel-Zuid/Bruxelles-Midi"),
        ("Brussels Midi", "Brussel-Zuid/Bruxelles-Midi"),
        ("Gand Saint-Pierre", "Gent-Sint-Pieters"),
        ("Gent St-Pieters", "Gent-Sint-Pieters"),
        ("Ghent Sint-Pieters", "Gent-Sint-Pieters"),
        ("liege guillemins", "Liège-Guillemins"),
        ("Brussels Airport", "Brussels Airport - Zaventem"),
        # Typos
        ("Leuvn", "Leuven"),
        ("Mechlen", "Mechelen"),
        ("Gent-Sint-Pietrs", "Gent-Sint-Pieters"),
        ("Brussel-Zuit", "Brussel-Zuid/Bruxelles-Midi"),
    ],
)
def test_resolves_a_name(index: StationIndex, query: str, name: str) -> None:
    assert index.resolve(query).name == name


@pytest.mark.parametrize(
    ("query", "options"),
    [
        ("Gent", ["Gent-Dampoort (BE.NMBS.008893120)", "Gent-Sint-Pieters (BE.NMBS.008892007)"]),
        ("Luik", ["Liège-Guillemins", "Liège-Saint-Lambert"]),
        ("Berchem", ["Antwerpen-Berchem", "Sint-Agatha-Berchem"]),
        ("Brussels", ["Brussel-Centraal", "Brussel-Zuid", "Brussel-Noord"]),
    ],
)
def test_does_not_guess(index: StationIndex, query: str, options: list[str]) -> None:
    with pytest.raises(InvalidInputError, match="more than one station") as info:
        index.resolve(query)
    assert all(option in str(info.value) for option in options)


def test_the_user_chooses(index: StationIndex) -> None:
    with pytest.raises(InvalidInputError, match="Ask the user which one, unless"):
        index.resolve("Gent")


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("Mechelen station", "Mechelen"),
        ("Leuven Station", "Leuven"),
        ("station Leuven", "Leuven"),
        ("het station van Mechelen", "Mechelen"),
        ("treinstation Mechelen", "Mechelen"),
        ("the Ostend railway station", "Oostende"),
        ("Bruges train station", "Brugge"),
        ("gare de Namur", "Namur"),
        ("la gare d'Ostende", "Oostende"),
        ("Gare de La Louvière-Centre", "La Louvière-Centre"),
        ("gare De Panne", "De Panne"),
        ("gare centrale de Bruxelles", "Brussel-Centraal/Bruxelles-Central"),
        ("Antwerpen centraal station", "Antwerpen-Centraal"),
        ("Mechlen station", "Mechelen"),
        # These have such a word in their real name.
        ("Vienna Main Station", "Wien Hbf"),
        ("Prague Central Station", "Praha Hlavní Nádraží"),
        ("Prague Gare centrale", "Praha Hlavní Nádraží"),
        ("Praag hoofdstation", "Praha Hlavní Nádraží"),
        ("Berlin Ostbahnhof", "Berlin Ostbahnhof"),
    ],
)
def test_words_for_a_station_are_ignored(index: StationIndex, query: str, name: str) -> None:
    assert index.resolve(query).name == name


@pytest.mark.parametrize(
    ("query", "options"),
    [
        ("Gent station", ["Gent-Dampoort", "Gent-Sint-Pieters"]),
        ("gare de Liège", ["Liège-Guillemins", "Liège-Saint-Lambert"]),
        # Not Prague, the only one with these words in its name.
        ("Central Station", ["Antwerpen-Centraal", "Brussel-Centraal"]),
        ("gare centrale", ["Antwerpen-Centraal", "Brussel-Centraal"]),
    ],
)
def test_words_for_a_station_do_not_make_a_choice(
    index: StationIndex, query: str, options: list[str]
) -> None:
    with pytest.raises(InvalidInputError, match="more than one station") as info:
        index.resolve(query)
    assert all(option in str(info.value) for option in options)


def test_words_for_a_station_never_change_the_result(index: StationIndex) -> None:
    """For every name in the list, in three languages."""
    for station in (m.station for id_ in station_ids() for m in index.search(id_)):
        names = station.names
        for name in {station.name, names.nl, names.fr, names.en}:
            assert best(index, name) >= {station.id}
            for form in ("{} station", "station {}", "{} railway station", "gare de {}"):
                longer = form.format(name)
                assert best(index, longer) == best(index, name), longer


def best(index: StationIndex, query: str) -> set[str]:
    """The stations that match as well as the first one."""
    matches = index.search(query)
    return {m.station.id for m in matches if m.score == matches[0].score}


def station_ids() -> list[str]:
    return [s["id"] for s in read_fixture("stations_en")["station"]]


def test_what_station_words_are() -> None:
    assert without_station_words("gare de l ouest") == "ouest"
    assert without_station_words("leuven bus station") == "leuven bus station"


def test_a_long_list_of_options_is_cut(index: StationIndex) -> None:
    with pytest.raises(InvalidInputError, match=r"; and \d+ more\. Ask the user"):
        index.resolve("Sint")


@pytest.mark.parametrize(
    "query",
    [
        "Retie",
        "Retie station",
        "BE.NMBS.009999999",
        "...",
        "Xyzzy",
        "station",
        "gare",
        "Leuven bus station",
        "gare routière de Namur",
    ],
)
def test_no_match(index: StationIndex, query: str) -> None:
    with pytest.raises(NotFoundError, match="No station matches"):
        index.resolve(query)


def test_search_puts_the_best_match_first(index: StationIndex) -> None:
    names = [m.station.name for m in index.search("Brugge")]
    assert names[0] == "Brugge"
    assert len(names) > 1
