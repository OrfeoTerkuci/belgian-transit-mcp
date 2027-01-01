"""Comparing names of stations and stops."""

import re
import unicodedata
from difflib import SequenceMatcher

# How well a name matches, best first.
EXACT = 4.0
ALL_WORDS = 3.0
WORD_STARTS = 2.0
# A typo scores its similarity, so at most 1.
MIN_SIMILARITY = 0.75

_SAINT = re.compile(r"\b(sint|saint|sainte|sankt|ste)\b")
# What people add to the name of a railway station. Not for a bus station or "gare routière", which
# are other places.
_STATION_WORDS = re.compile(
    r"(?<!\bbus )(?<!\btram )(?<!\bmetro )"
    r"\b(?:(?:the|het|la) )?"
    r"(?:(?:(?:train |railway |rail )?station|treinstation|spoorwegstation)(?: of| van)?"
    r"|the(?= .*\bstation\b)"
    r"|gare(?! routiere| des bus)(?: ferroviaire)?(?: de l| de| du| des| d)?)\b"
)
_CENTRALE = re.compile(r"\bcentrale\b(?: (?:de|du|d)\b)?")


def normalise(name: str) -> str:
    """Lowercase words without accents or punctuation, and one spelling of "saint"."""
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _SAINT.sub("st", " ".join(re.findall(r"[a-z0-9]+", plain)))


def without_station_words(name: str) -> str:
    """A normalised name without words such as "station" or "gare de". Empty if nothing is left."""
    bare = " ".join(_STATION_WORDS.sub(" ", name).split())
    # French says "gare centrale de Bruxelles", but "Bruxelles-Central".
    return bare if bare == name else _CENTRALE.sub("central", bare)


def word_score(wanted: str, name: str) -> float:
    """How well two normalised names match, without typos. 0 means not at all."""
    if wanted == name:
        return EXACT
    words = name.split()
    if all(w in words for w in wanted.split()):
        return ALL_WORDS
    if all(any(word.startswith(w) for word in words) for w in wanted.split()):
        return WORD_STARTS
    return 0


def similarity(wanted: str, name: str) -> float:
    """How much two normalised names look alike, for typos. 0 below ``MIN_SIMILARITY``."""
    matcher = SequenceMatcher(None, wanted, name)
    # The quick checks are upper bounds, and skip the slow comparison for most names.
    if matcher.real_quick_ratio() < MIN_SIMILARITY or matcher.quick_ratio() < MIN_SIMILARITY:
        return 0
    ratio = matcher.ratio()
    return ratio if ratio >= MIN_SIMILARITY else 0


def normalise_line(line: str) -> str:
    """A line's number, such as "51A", without spaces or capitals."""
    return "".join(line.split()).casefold()
