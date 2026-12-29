"""The data the De Lijn tools return, as strict as the models in ``models.py``."""

from typing import Literal

from pydantic import AwareDatetime, Field

from trains_mcp.models import OutputModel

type StopMessageKind = Literal["planned", "disruption", "general"]


class StopPlatform(OutputModel):
    stop_id: str = Field(description="The number on the sign at the stop.")
    platform: str | None = Field(
        description="None if De Lijn doesn't name it. It is then often one side of the street."
    )


class StopMatch(OutputModel):
    name: str = Field(description="Pass to the other De Lijn tools.")
    exact: bool = Field(description="True if the query is the stop's full name or a stop_id.")
    latitude: float
    longitude: float
    platforms: list[StopPlatform]


class StopMatches(OutputModel):
    query: str
    total: int = Field(description="Number of stops found, also those past the limit.")
    complete: bool = Field(description="False if there are more: use a longer name to see them.")
    similar_only: bool = Field(
        description="True if no name contains the query, so these only look like it."
    )
    stops: list[StopMatch] = Field(description="Best match first.")


class StopDeparture(OutputModel):
    line: str | None = Field(description="As shown on the vehicle; None if De Lijn doesn't say.")
    destination: str | None
    stop_id: str
    platform: str | None = Field(description="None if De Lijn doesn't name it.")
    scheduled: AwareDatetime = Field(description="According to the timetable.")
    live: AwareDatetime | None = Field(
        description=(
            "De Lijn's prediction. None if there is no live time, so only the timetable is known, "
            "or if it's cancelled. Often equal to scheduled, above all for later departures."
        )
    )
    delay_minutes: int | None = Field(
        description="Negative if early. None if there is no live time: that isn't on time."
    )
    cancelled: bool


class StopBoard(OutputModel):
    stop: str
    as_of: AwareDatetime = Field(description="When this was requested from De Lijn.")
    total: int = Field(description="Departures found, also those past the limit.")
    departures: list[StopDeparture] = Field(description="Earliest first, by live time if known.")


class StopMessage(OutputModel):
    kind: StopMessageKind = Field(
        description="planned for works and diversions, disruption for a current problem."
    )
    title: str
    text: str
    starts_at: AwareDatetime | None
    ends_at: AwareDatetime | None = Field(description="None if the end isn't known.")
    lines: list[str] = Field(description="The lines it's about, as shown on the vehicle.")
    stop_ids: list[str] = Field(description="The parts of the stop it applies to.")
    platforms: list[str] = Field(description="Their platforms, if they have a name.")


class StopMessages(OutputModel):
    stop: str
    as_of: AwareDatetime = Field(description="When this was requested from De Lijn.")
    messages: list[StopMessage]
