"""Comparing names of stations and stops."""

import re
import unicodedata

# How well a name matches, best first.
EXACT = 4.0
ALL_WORDS = 3.0
WORD_STARTS = 2.0

_SAINT = re.compile(r"\b(sint|saint|sainte|sankt|ste)\b")


def normalise(name: str) -> str:
    """Lowercase words without accents or punctuation, and one spelling of "saint"."""
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return _SAINT.sub("st", " ".join(re.findall(r"[a-z0-9]+", plain)))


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
