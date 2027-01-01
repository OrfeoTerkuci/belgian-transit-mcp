"""The question file: what to ask, and which tool calls a correct run makes."""

import tomllib
from collections.abc import Mapping
from datetime import time
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

type Scalar = str | int | bool
type OneOrMore[T] = T | Annotated[tuple[T, ...], Field(min_length=1)]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Contains(_Model):
    """Every entry must occur in the argument. ``a|b`` means either one will do."""

    contains: tuple[str, ...]


class Present(_Model):
    """``true``: the argument must be given, with any value. ``false``: it must be left out."""

    present: bool


class Optional(_Model):
    """The argument may be left out. If it's given, it must follow this rule."""

    optional: "Rule"


class Tomorrow(_Model):
    """A Belgian time on the day after the question was asked, or one of several."""

    tomorrow: OneOrMore[time]


class Leg(_Model):
    """One leg of a route. A field that is left out isn't graded."""

    by: str
    start: OneOrMore[str] | None = None
    end: OneOrMore[str] | None = None


type Rule = (
    Scalar
    | Annotated[tuple[Scalar, ...], Field(min_length=1)]
    | Annotated[tuple[Leg, ...], Field(min_length=1)]
    | Contains
    | Present
    | Optional
    | Tomorrow
)
"""A value, a list of acceptable values, all legs of a route in order, or one of the rules above."""


class ExpectedCall(_Model):
    tool: str
    args: dict[str, Rule] = {}
    """Arguments not listed here aren't graded. A name ``a|b`` means either argument."""
    fails: bool = False
    """The server should refuse this call, so it must have failed. Only for ``expect``."""


class AllowedCall(ExpectedCall):
    max: Annotated[int, Field(ge=1)] | None = None
    """Limit on successful calls. ``None``: as many as it likes."""


def _by_name(value: object) -> object:
    return {"tool": value} if isinstance(value, str) else value


class Question(_Model):
    id: str
    group: str
    prompt: str
    expect: tuple[ExpectedCall, ...] = ()
    """Each needs a matching call, in any order. Empty: a correct run needs no tool."""
    allow: tuple[Annotated[AllowedCall, BeforeValidator(_by_name)], ...] = (
        AllowedCall(tool="find_station"),
        AllowedCall(tool="find_stop"),
    )
    """Calls that may be made as well. A tool's name allows any call to it."""
    strict: bool = False
    """No other call to an expected tool may succeed. Without this, extra ones don't matter."""
    max_calls: Annotated[int, Field(ge=1)] | None = None
    """Limit on successful calls, not counting those to ``allow``."""
    gap: str | None = None
    """The missing server feature that this question needs. Scored separately."""
    note: str | None = None


class QuestionFile(_Model):
    place: dict[str, tuple[str, ...]] = {}
    """Every accepted name of a station or stop. A rule ``{ place = "..." }`` stands for them."""
    question: tuple[Question, ...]

    @model_validator(mode="before")
    @classmethod
    def _fill_in_places(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "place" not in data:
            return data
        return {**data, "question": _with_places(data.get("question"), data["place"])}

    @model_validator(mode="after")
    def _ids_are_unique(self) -> "QuestionFile":
        ids = [q.id for q in self.question]
        if len(ids) != len(set(ids)):
            raise ValueError("question ids must be unique")
        return self


def _with_places(value: Any, places: Mapping[str, Any]) -> Any:
    if isinstance(value, list):
        return [_with_places(item, places) for item in value]
    if not isinstance(value, dict):
        return value
    if value.keys() == {"place"}:
        if value["place"] not in places:
            raise ValueError(f"unknown place: {value['place']}")
        return places[value["place"]]
    return {key: _with_places(item, places) for key, item in value.items()}


def load_questions(path: Path) -> tuple[Question, ...]:
    return QuestionFile.model_validate(tomllib.loads(path.read_text(encoding="utf-8"))).question
