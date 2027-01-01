"""What ``plan_commute`` takes and returns, as strict as the models in ``models.py``."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from belgian_transit_mcp.models import OutputModel

type Basis = Literal["live", "timetable", "estimate"]


class CommuteLeg(BaseModel):
    """One part of the route, as the user asks for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    by: Literal["train", "De Lijn"]
    start: Annotated[
        str,
        Field(
            min_length=1,
            description=(
                "Where to get on. For a train a station, in Dutch, French or English. For De Lijn "
                "a stop, in Dutch with the town first, e.g. Gent Korenmarkt, or a stop_id."
            ),
        ),
    ]
    end: Annotated[str, Field(min_length=1, description="Where to get off, named the same way.")]


class CommuteTime(OutputModel):
    time: AwareDatetime
    basis: Basis = Field(
        description=(
            "live: with the current prediction or delay. timetable: nothing live is known, which "
            "doesn't mean on time. estimate: one of those, plus the user's own minutes."
        )
    )


class CommuteCall(OutputModel):
    """Getting on or off."""

    place: str
    platform: str | None = Field(description="None if not known.")
    scheduled: AwareDatetime
    live: AwareDatetime | None = Field(
        description=(
            "None if only the timetable is known. For trains also None if iRail reports no delay, "
            "because it doesn't say if that means on time or unknown."
        )
    )
    delay_minutes: int | None = Field(
        description="Negative if early. None if live is None: that isn't on time."
    )
    cancelled: bool


class EarlierRide(OutputModel):
    name: str | None = Field(description="The line, e.g. T1. None if De Lijn doesn't say.")
    departure: CommuteTime


class EarlierRides(OutputModel):
    """Rides before the one shown that the user can still catch, and that make the same train."""

    total: int = Field(description="Also those that aren't listed.")
    rides: list[EarlierRide] = Field(
        description=(
            "At most three, in order: the first ones to leave, or with arrive_by the last ones "
            "before the ride shown."
        )
    )


class CommutePart(OutputModel):
    """One vehicle, or a walk between two stations."""

    by: Literal["train", "De Lijn", "walk"]
    name: str | None = Field(description="The train or line, e.g. IC 1508 or T1.")
    towards: str | None
    departure: CommuteCall | None = Field(description="None if unknown says why.")
    arrival: CommuteCall | None = Field(description="None if unknown says why.")
    minutes_to_change: int | None = Field(
        description="Time between the previous arrival and this departure, by the best known times."
    )
    spare_minutes: int | None = Field(
        description=(
            "What is left of minutes_to_change after changing between stop and station. None "
            "between trains, where the time needed isn't known."
        )
    )
    unknown: str | None = Field(
        default=None, description="Why this ride's times aren't known. Tell the user."
    )
    earlier_rides: EarlierRides | None = Field(
        default=None,
        description=(
            "Only for a De Lijn ride before a train. The ride shown is the last one that makes "
            "the train, not the first one that leaves. None if no earlier ride makes it too, and "
            "always None in not_possible."
        ),
    )


class CommuteOption(OutputModel):
    leave_at: CommuteTime | None = Field(
        description=(
            "The latest time to leave for this option. None if the ride to the station isn't known "
            "yet."
        )
    )
    be_at_station_by: AwareDatetime | None = Field(
        description="Only set if leave_at is None. It leaves the changing time before the train."
    )
    arrive_at: CommuteTime | None = Field(
        description="None if the ride from the station isn't known yet: it still comes on top."
    )
    parts: list[CommutePart]
    warnings: list[str] = Field(description="Pass these on.")


class CommutePlan(OutputModel):
    as_of: AwareDatetime = Field(description="The age of the oldest data used here.")
    minutes_before: int = Field(description="The user's own estimate, not checked.")
    minutes_after: int = Field(description="The user's own estimate, not checked.")
    change_minutes: int = Field(description="Minutes counted for each change of stop and station.")
    options: list[CommuteOption] = Field(
        description="At most three that work with what is known now, earliest first."
    )
    not_possible: list[CommuteOption] = Field(
        description=(
            "Would work by the timetable, but not now: cancelled, or a delay breaks a change. "
            "The warnings say why. Never recommend these."
        )
    )
    notes: list[str] = Field(description="What isn't known or was assumed. Pass these on.")
