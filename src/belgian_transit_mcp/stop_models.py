"""The data the stop tools return, as strict as the models in ``models.py``."""

from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, Field

from belgian_transit_mcp.models import OutputModel
from belgian_transit_mcp.stops import Operator

type StopMessageKind = Literal["planned", "disruption", "general"]


class LeftOut(OutputModel):
    """An operator that should have been searched, but couldn't be."""

    operator: Operator
    reason: str


class StopResult(OutputModel):
    left_out: list[LeftOut] = Field(
        default=[],
        description=(
            "Operators that could not be searched, so a stop of theirs may be missing here. "
            "Mention it if the user could mean one of theirs."
        ),
    )


class StopPlatform(OutputModel):
    stop_id: str = Field(description="For De Lijn, the number on the sign at the stop.")
    platform: str | None = Field(
        description=(
            "None if De Lijn doesn't name it, and always for STIB/MIVB. It is then often one side "
            "of the street."
        )
    )


class StopMatch(OutputModel):
    operator: Operator
    name: str = Field(
        description="Pass to the other stop tools. For STIB/MIVB: French / Dutch, if they differ."
    )
    exact: bool = Field(description="True if the query is the stop's full name or a stop_id.")
    latitude: float
    longitude: float
    platforms: list[StopPlatform]


class StopMatches(StopResult):
    query: str
    total: int = Field(description="Number of stops found, also those past the limit.")
    complete: bool = Field(description="False if there are more: use a longer name to see them.")
    similar_only: bool = Field(
        description="True if no name contains the query, so these only look like it."
    )
    stops: list[StopMatch] = Field(description="Best match first.")


class StopDeparture(OutputModel):
    operator: Operator
    line: str | None = Field(description="As shown on the vehicle; None if De Lijn doesn't say.")
    destination: str | None
    stop_id: str
    platform: str | None = Field(description="None if the operator doesn't name it.")
    scheduled: AwareDatetime | None = Field(
        description=(
            "According to the timetable. None if STIB/MIVB gives a live time: it then doesn't give "
            "this one."
        )
    )
    live: AwareDatetime | None = Field(
        description=(
            "The operator's prediction. None if there is no live time, so only the timetable is "
            "known, or if it's cancelled. For De Lijn often equal to scheduled, above all for "
            "later departures."
        )
    )
    delay_minutes: int | None = Field(
        description=(
            "Negative if early. None if it isn't known, as always for STIB/MIVB: that isn't on "
            "time."
        )
    )
    cancelled: bool = Field(description="STIB/MIVB doesn't say if a departure is cancelled.")
    notice: str | None = Field(
        default=None,
        description=(
            "STIB/MIVB's remark, to pass on. With Do not embark, passengers can't get on. With "
            "Blocked vehicle, the vehicle is stuck, so expect it later than its live time."
        ),
    )

    @property
    def time(self) -> datetime:
        """The best known time."""
        time = self.live or self.scheduled
        if time is None:
            raise ValueError("a departure needs a time")
        return time


class StopBoard(StopResult):
    operator: Operator
    stop: str
    as_of: AwareDatetime = Field(description="When this was requested from the operator.")
    coverage: str = Field(description="How far the list goes, and what the operator leaves out.")
    total: int = Field(description="Departures found, also those past the limit.")
    departures: list[StopDeparture] = Field(description="Earliest first, by live time if known.")
    diverted_lines: list[str] = Field(
        default=[],
        description=(
            "Lines that STIB/MIVB shows as diverted at a platform of this stop, without a "
            "departure there. stop_diversions may say more."
        ),
    )


class StopMessage(OutputModel):
    operator: Operator
    kind: StopMessageKind = Field(
        description=(
            "planned for works and diversions, disruption for a current problem. Always general "
            "for STIB/MIVB, which doesn't say."
        )
    )
    title: str | None = Field(description="None for STIB/MIVB.")
    text: str
    starts_at: AwareDatetime | None = Field(
        description="None if not given. STIB/MIVB only has dates in the text."
    )
    ends_at: AwareDatetime | None = Field(description="None if the end isn't known.")
    lines: list[str] = Field(description="The lines it's about, as shown on the vehicle.")
    stop_ids: list[str] = Field(description="The parts of the stop it applies to.")
    platforms: list[str] = Field(description="Their platforms, if they have a name.")


class StopMessages(StopResult):
    operator: Operator
    stop: str
    as_of: AwareDatetime = Field(description="When this was requested from the operator.")
    messages: list[StopMessage]
