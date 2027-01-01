"""Planning a commute: a train, a direct De Lijn line, or a train with a line before or after it."""

import asyncio
import itertools
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from belgian_transit_mcp.commute_models import (
    CommuteCall,
    CommuteLeg,
    CommuteOption,
    CommutePart,
    CommutePlan,
    CommuteTime,
    EarlierRide,
    EarlierRides,
)
from belgian_transit_mcp.config import BRUSSELS
from belgian_transit_mcp.delijn import BOARD_AHEAD
from belgian_transit_mcp.errors import (
    ConfigError,
    InvalidInputError,
    NotFoundError,
    RateLimitedError,
    UpstreamError,
    UpstreamUnavailableError,
)
from belgian_transit_mcp.irail import IRail
from belgian_transit_mcp.models import Station, StopTime, Trip, TripStop
from belgian_transit_mcp.operators import Operators
from belgian_transit_mcp.stop_models import StopDeparture
from belgian_transit_mcp.stops import Ride, Stop

MAX_OPTIONS = 3
MAX_EARLIER = 3
SHORT_TRAIN_CHANGE = 3
"""A delay that leaves fewer minutes than this to change trains gets a warning."""
_ALL_TRIPS = 50

_ROUTES = (
    ("train",),
    ("De Lijn",),
    ("De Lijn", "train"),
    ("train", "De Lijn"),
    ("De Lijn", "train", "De Lijn"),
)

type View = Literal["timetable", "now"]
"""Plan by the timetable, or by the best known times and without what is cancelled."""


def now() -> datetime:
    return datetime.now(BRUSSELS)


@dataclass(frozen=True, slots=True)
class Request:
    legs: Sequence[CommuteLeg]
    depart_at: datetime | None
    arrive_by: datetime | None
    minutes_before: int
    minutes_after: int
    change_minutes: int


@dataclass(frozen=True, slots=True)
class _Moment:
    """Getting on or off. In UTC: Python ignores the switch of the clock within one time zone."""

    scheduled: datetime
    live: datetime | None
    cancelled: bool

    def at(self, view: View) -> datetime:
        return self.scheduled if view == "timetable" else self.live or self.scheduled

    @property
    def best(self) -> datetime:
        return self.at("now")


@dataclass(frozen=True, slots=True)
class _Part:
    """A train trip, with its own changes, or a ride with De Lijn."""

    departure: _Moment
    arrival: _Moment
    name: str
    """The first vehicle, for the warnings."""
    last_name: str
    shown: tuple[CommutePart, ...]
    broken: tuple[str, ...]
    """Why this part can't be made now."""
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Unknown:
    """A ride with De Lijn without known times."""

    start: str
    end: str
    why: str


@dataclass(frozen=True, slots=True)
class _Line:
    """The De Lijn rides between two stops, as far as they are known."""

    start: str
    end: str
    parts: tuple[_Part, ...]
    until: datetime
    """Nothing is known about rides that arrive after this."""
    why: str
    """Why the rest isn't known."""
    as_of: datetime | None = None
    unchecked: tuple[str, ...] = ()

    def unknown(self) -> _Unknown:
        return _Unknown(self.start, self.end, self.why)


@dataclass(frozen=True, slots=True)
class _Option:
    before: _Part | _Unknown | None
    main: _Part
    after: _Part | _Unknown | None

    @property
    def parts(self) -> tuple[_Part | _Unknown, ...]:
        return tuple(p for p in (self.before, self.main, self.after) if p is not None)

    @property
    def first(self) -> _Part:
        return self.before if isinstance(self.before, _Part) else self.main

    @property
    def last(self) -> _Part:
        return self.after if isinstance(self.after, _Part) else self.main

    @property
    def missing(self) -> tuple[bool, bool]:
        return isinstance(self.before, _Unknown), isinstance(self.after, _Unknown)


@dataclass(frozen=True, slots=True)
class _Limits:
    ready: datetime
    """The earliest moment the user can be at the first stop or station."""
    deadline: datetime | None
    """The latest moment to get off at the last one."""
    change: timedelta


class Planner:
    def __init__(self, irail: IRail, operators: Operators) -> None:
        self._irail = irail
        self._operators = operators

    async def plan(self, request: Request) -> CommutePlan:
        route = tuple(leg.by for leg in request.legs)
        if route not in _ROUTES:
            raise InvalidInputError(
                "This route can't be planned. Possible are: a train; one De Lijn line; or a train "
                "with one De Lijn line before it, after it, or both. iRail finds the changes "
                "between trains, so give those as one leg."
            )
        limits = _limits(request, now())
        if "train" not in route:
            return await self._line_only(request, limits)
        return await self._with_train(request, limits)

    async def _line_only(self, request: Request, limits: _Limits) -> CommutePlan:
        [leg] = request.legs
        stops = await self._stops(leg)
        reach = now() + BOARD_AHEAD
        if (limits.deadline or limits.ready) > reach:
            raise InvalidInputError(
                "De Lijn only gives times for about the next two hours, so this can't be planned "
                "yet. Ask again closer to the time."
            )
        line = await self._load(stops)
        if not line.parts:
            raise NotFoundError(f"{line.why} next_departures shows what leaves from a stop.")
        plan = _result(request, limits, line.parts, None, None, [line.as_of])
        return _with_unchecked(plan, [line])

    async def _with_train(self, request: Request, limits: _Limits) -> CommutePlan:
        at = next(i for i, leg in enumerate(request.legs) if leg.by == "train")
        train = request.legs[at]
        leg_before = request.legs[0] if at > 0 else None
        leg_after = request.legs[-1] if at < len(request.legs) - 1 else None
        stations = await self._irail.stations()
        origin, destination = stations.resolve(train.start), stations.resolve(train.end)
        # Names first, so a wrong one is an error even if the ride is too far ahead to plan.
        stops_before, stops_after = await asyncio.gather(
            self._stops_or_reason(leg_before), self._stops_or_reason(leg_after)
        )
        reach = now() + BOARD_AHEAD
        change = limits.change

        async def before(needed: bool) -> _Line | None:
            return await self._line(stops_before, leg_before, needed)

        async def after(needed: bool) -> _Line | None:
            return await self._line(stops_after, leg_after, needed)

        # Each ride narrows down which trains to ask for, so the order depends on the direction.
        if limits.deadline is None:
            first = await before(limits.ready <= reach)
            trips, as_of = await self._trips(
                origin, destination, "departure", _first_train(request, limits, first)
            )
            last = await after(any(t.arrival.best + change <= reach for t in trips))
        else:
            last = await after(limits.deadline <= reach)
            trips, as_of = await self._trips(
                origin, destination, "arrival", _last_train(limits, limits.deadline, last)
            )
            # Only the latest options may be further ahead than De Lijn goes.
            if limits.deadline > reach:
                last = await after(any(t.arrival.best + change <= reach for t in trips))
            first = await before(any(t.departure.best - change <= reach for t in trips))
        ages = [as_of, *(line.as_of for line in (first, last) if line is not None)]
        plan = _result(request, limits, trips, first, last, ages)
        return _with_unchecked(plan, [line for line in (first, last) if line is not None])

    async def _stops(self, leg: CommuteLeg) -> tuple[Stop, Stop]:
        start, end = await asyncio.gather(
            self._operators.ride_stop(leg.start), self._operators.ride_stop(leg.end)
        )
        if {p.key for p in start.platforms} & {p.key for p in end.platforms}:
            raise InvalidInputError(f"Both ends of the De Lijn ride are the same stop: {end.name}.")
        return start, end

    async def _stops_or_reason(self, leg: CommuteLeg | None) -> tuple[Stop, Stop] | str:
        """Without De Lijn, the train can still be planned."""
        if leg is None:
            return ""
        try:
            return await self._stops(leg)
        except (ConfigError, RateLimitedError, UpstreamError, UpstreamUnavailableError) as exc:
            return str(exc)

    async def _line(
        self, stops: tuple[Stop, Stop] | str, leg: CommuteLeg | None, needed: bool
    ) -> _Line | None:
        if leg is None:
            return None
        why = "De Lijn only gives times for about the next two hours."
        if isinstance(stops, str):
            why = stops
        elif needed:
            try:
                return await self._load(stops)
            except (ConfigError, RateLimitedError, UpstreamError, UpstreamUnavailableError) as exc:
                why = str(exc)
        start, end = (leg.start, leg.end) if isinstance(stops, str) else (s.name for s in stops)
        return _Line(start, end, (), datetime.min.replace(tzinfo=UTC), why)

    async def _load(self, stops: tuple[Stop, Stop]) -> _Line:
        found = await self._operators.rides(*stops)
        until = f"{found.until:%H:%M}"
        if found.rides:
            why = f"De Lijn has no times yet for rides that arrive after about {until}."
        else:
            why = (
                f"De Lijn shows no direct ride from {found.start} to {found.end} that arrives "
                f"before about {until}. Check the stops and the direction, and stop_diversions."
            )
        if found.unchecked:
            why += f" {_unchecked(found.unchecked, found.start, found.end)}"
        return _Line(
            found.start,
            found.end,
            tuple(_ride(r, found.start, found.end) for r in found.rides),
            found.until.astimezone(UTC),
            why,
            found.as_of,
            found.unchecked,
        )

    async def _trips(
        self,
        origin: Station,
        destination: Station,
        kind: Literal["departure", "arrival"],
        at: datetime | None,
    ) -> tuple[list[_Part], datetime]:
        local = None if at is None else at.astimezone(BRUSSELS)
        found = await self._irail.trips(origin, destination, kind, local, _ALL_TRIPS, "en")
        return [_trip(t) for t in found.trips], found.as_of


def _limits(request: Request, current: datetime) -> _Limits:
    if request.depart_at is not None and request.arrive_by is not None:
        raise InvalidInputError("Give depart_at or arrive_by, not both.")
    current = current.astimezone(UTC)
    leave = current
    if request.depart_at is not None:
        leave = max(current, request.depart_at.astimezone(UTC))
    deadline = None
    if request.arrive_by is not None:
        deadline = request.arrive_by.astimezone(UTC)
        if deadline <= current:
            raise InvalidInputError("arrive_by is in the past.")
        deadline -= timedelta(minutes=request.minutes_after)
    return _Limits(
        ready=leave + timedelta(minutes=request.minutes_before),
        deadline=deadline,
        change=timedelta(minutes=request.change_minutes),
    )


def _first_train(request: Request, limits: _Limits, line: _Line | None) -> datetime | None:
    """The time to ask iRail for trains from. ``None`` is now."""
    if line is None:
        if request.depart_at is None and request.minutes_before == 0:
            return None
        at = limits.ready
    else:
        arrivals = [
            min(p.arrival.scheduled, p.arrival.best)
            for p in line.parts
            if max(p.departure.scheduled, p.departure.best) >= limits.ready
        ]
        at = min(arrivals, default=limits.ready) + limits.change
    # iRail takes whole minutes.
    return at if at.second == at.microsecond == 0 else _whole(at) + timedelta(minutes=1)


def _last_train(limits: _Limits, deadline: datetime, line: _Line | None) -> datetime:
    """The time to ask iRail for trains until."""
    if line is None:
        return deadline
    if deadline > line.until:
        return deadline - limits.change
    departures = [
        max(p.departure.scheduled, p.departure.best)
        for p in line.parts
        if min(p.arrival.scheduled, p.arrival.best) <= deadline
    ]
    if not departures and line.parts:
        raise NotFoundError(
            f"No ride from {line.start} to {line.end} arrives in time any more, as far as De Lijn "
            "shows. Try a later arrive_by."
        )
    return max(departures, default=deadline) - limits.change


def _whole(value: datetime) -> datetime:
    return value.replace(second=0, microsecond=0)


def _find(
    view: View, limits: _Limits, mains: Iterable[_Part], first: _Line | None, last: _Line | None
) -> list[_Option]:
    """For each train, or each ride if there is none, the best rides around it."""
    found: list[_Option] = []
    for main in mains:
        if view == "now" and main.broken:
            continue
        before = None if first is None else _before(view, limits, main, first)
        after = None if last is None else _after(view, limits, main, last)
        if (first is not None and before is None) or (last is not None and after is None):
            continue
        option = _Option(before, main, after)
        ready = limits.ready + (limits.change if option.missing[0] else timedelta())
        if option.first.departure.at(view) < ready:
            continue
        if limits.deadline is not None:
            deadline = limits.deadline - (limits.change if option.missing[1] else timedelta())
            if option.last.arrival.at(view) > deadline:
                continue
        found.append(option)
    # An option is of no use if another one leaves no earlier and arrives no later.
    useful = [
        o
        for i, o in enumerate(found)
        if not any(_beats(view, p, o, first=j < i) for j, p in enumerate(found) if j != i)
    ]
    if limits.deadline is None:
        useful.sort(key=lambda o: o.last.arrival.at(view))
        return useful[:MAX_OPTIONS]
    useful.sort(key=lambda o: o.first.departure.at(view))
    return useful[-MAX_OPTIONS:]


def _beats(view: View, one: _Option, other: _Option, *, first: bool) -> bool:
    if one.missing != other.missing:
        return False
    # Later to leave and earlier to arrive are both better.
    leaves = one.first.departure.at(view), other.first.departure.at(view)
    arrives = one.last.arrival.at(view), other.last.arrival.at(view)
    if leaves[0] < leaves[1] or arrives[0] > arrives[1]:
        return False
    return leaves[0] > leaves[1] or arrives[0] < arrives[1] or first


def _before(view: View, limits: _Limits, train: _Part, line: _Line) -> _Part | _Unknown | None:
    """The last ride that makes the train. ``None`` if there is none."""
    if not line.parts or train.departure.at(view) - limits.change > line.until:
        return line.unknown()
    rides = _making(view, limits, train, line)
    return max(rides, key=lambda r: r.departure.at(view), default=None)


def _making(view: View, limits: _Limits, train: _Part, line: _Line) -> list[_Part]:
    """The rides that the user can catch and that make the train."""
    latest = train.departure.at(view) - limits.change
    return [
        r
        for r in line.parts
        if (view == "timetable" or not r.broken)
        and r.departure.at(view) >= limits.ready
        and r.arrival.at(view) <= latest
    ]


def _earlier(option: _Option, limits: _Limits, line: _Line | None) -> EarlierRides | None:
    """The other rides that make the same train now, and leave before the one in the option."""
    chosen = option.before
    if line is None or not isinstance(chosen, _Part):
        return None
    rides = sorted(
        (
            r
            for r in _making("now", limits, option.main, line)
            if r.departure.best < chosen.departure.best
        ),
        key=lambda r: r.departure.best,
    )
    if not rides:
        return None
    # Someone who leaves now wants the first ride; someone with a deadline, a little more margin.
    listed = rides[:MAX_EARLIER] if limits.deadline is None else rides[-MAX_EARLIER:]
    return EarlierRides(
        total=len(rides),
        rides=[EarlierRide(name=r.shown[0].name, departure=_time(r.departure, 0)) for r in listed],
    )


def _after(view: View, limits: _Limits, train: _Part, line: _Line) -> _Part | _Unknown | None:
    """The first ride after the train. ``None`` if it certainly arrives too late."""
    earliest = train.arrival.at(view) + limits.change
    rides = [
        r
        for r in line.parts
        if (view == "timetable" or not r.broken) and r.departure.at(view) >= earliest
    ]
    if rides:
        return min(rides, key=lambda r: r.arrival.at(view))
    if line.parts and limits.deadline is not None and limits.deadline <= line.until:
        return None
    return line.unknown()


def _problems(option: _Option, limits: _Limits) -> list[str]:
    """Why an option that works by the timetable doesn't work now."""
    problems = [text for part in option.parts if isinstance(part, _Part) for text in part.broken]
    first, last = option.first, option.last
    if not first.departure.cancelled and first.departure.best < limits.ready:
        problems.append(
            f"{first.name} now leaves at {_clock(first.departure.best)}, too early to catch it."
        )
    known = [p for p in option.parts if isinstance(p, _Part)]
    for one, two in itertools.pairwise(known):
        if one.arrival.cancelled or two.departure.cancelled:
            continue
        gap = two.departure.best - one.arrival.best
        if gap < timedelta():
            problems.append(
                f"{one.last_name} now arrives {_minutes(-gap) or 'less than 1'} min after "
                f"{two.name} leaves."
            )
        elif gap < limits.change:
            problems.append(
                f"Only {_minutes(gap)} min left to change from {one.last_name} to {two.name}, and "
                f"{_minutes(limits.change)} are needed."
            )
    if (
        limits.deadline is not None
        and not last.arrival.cancelled
        and last.arrival.best > limits.deadline
    ):
        problems.append(f"{last.last_name} now arrives at {_clock(last.arrival.best)}, too late.")
    return problems


def _result(
    request: Request,
    limits: _Limits,
    mains: Sequence[_Part],
    first: _Line | None,
    last: _Line | None,
    ages: Iterable[datetime | None],
) -> CommutePlan:
    works = _find("now", limits, mains, first, last)
    broken = [
        (o, problems)
        for o in _find("timetable", limits, mains, first, last)
        if (problems := _problems(o, limits))
    ]
    if not works and not broken:
        raise NotFoundError(
            "Nothing that is known now fits. "
            + (
                "Try a later depart_at."
                if limits.deadline is None
                else "It may be too late to leave for this arrive_by: try a later one, or leave "
                "it out to see the first options from now."
            )
        )
    options = [_option(o, request, limits, [], _earlier(o, limits, first)) for o in works]
    not_possible = [_option(o, request, limits, problems) for o, problems in broken]
    return CommutePlan(
        as_of=min(age for age in ages if age is not None),
        minutes_before=request.minutes_before,
        minutes_after=request.minutes_after,
        change_minutes=request.change_minutes,
        options=options,
        not_possible=not_possible,
        notes=_notes(request, [*works, *(o for o, _ in broken)], works),
    )


def _unchecked(lines: Sequence[str], start: str, end: str) -> str:
    return (
        f"Rides of these lines from {start} may also go to {end}, but couldn't be checked: "
        f"{', '.join(lines)}."
    )


def _with_unchecked(plan: CommutePlan, lines: Iterable[_Line]) -> CommutePlan:
    notes = [_unchecked(x.unchecked, x.start, x.end) for x in lines if x.unchecked]
    return plan.model_copy(update={"notes": [*plan.notes, *notes]})


def _notes(request: Request, shown: Sequence[_Option], works: Sequence[_Option]) -> list[str]:
    notes: list[str] = []
    if not works:
        notes.append("No option works with the current delays and cancellations.")
    if len(request.legs) > 1:
        notes.append(
            f"Each change between stop and station counts as {request.change_minutes} minutes. "
            "That isn't measured: the user can give change_minutes."
        )
    if any(o.missing[0] for o in shown):
        notes.append(
            "The ride to the station isn't known for every option, and its duration isn't counted."
        )
    if any(o.missing[1] for o in shown):
        notes.append(
            "The ride from the station isn't known for every option, and its duration isn't "
            "counted. For an arrive_by, that can mean an earlier train is needed."
        )
    return notes


def _option(
    option: _Option,
    request: Request,
    limits: _Limits,
    problems: Sequence[str],
    earlier: EarlierRides | None = None,
) -> CommuteOption:
    first, last = option.first.departure, option.last.arrival
    parts: list[CommutePart] = []
    previous: _Part | _Unknown | None = None
    for part in option.parts:
        if isinstance(part, _Unknown):
            parts.append(
                CommutePart(
                    by="De Lijn",
                    name=None,
                    towards=None,
                    departure=None,
                    arrival=None,
                    minutes_to_change=None,
                    spare_minutes=None,
                    unknown=f"{part.start} to {part.end}: {part.why}",
                )
            )
        else:
            head, *rest = part.shown
            if part is option.before:
                head = head.model_copy(update={"earlier_rides": earlier})
            if (
                isinstance(previous, _Part)
                and not previous.arrival.cancelled
                and not part.departure.cancelled
            ):
                gap = part.departure.best - previous.arrival.best
                head = head.model_copy(
                    update={
                        "minutes_to_change": _minutes(gap),
                        "spare_minutes": _minutes(gap - limits.change),
                    }
                )
            parts += [head, *rest]
        previous = part
    no_start, no_end = option.missing
    return CommuteOption(
        leave_at=None if no_start else _time(first, -request.minutes_before),
        be_at_station_by=_local(first.best - limits.change) if no_start else None,
        arrive_at=None if no_end else _time(last, request.minutes_after),
        parts=parts,
        warnings=[
            *problems,
            *(w for part in option.parts if isinstance(part, _Part) for w in part.warnings),
        ],
    )


def _time(moment: _Moment, minutes: int) -> CommuteTime:
    known = "timetable" if moment.live is None else "live"
    return CommuteTime(
        time=_local(moment.best + timedelta(minutes=minutes)),
        basis="estimate" if minutes else known,
    )


def _ride(ride: Ride, start: str, end: str) -> _Part:
    on, off = ride.departure, ride.arrival
    name = f"Line {on.line}" if on.line is not None else "The De Lijn ride"
    broken = [
        f"{name} of {_clock(_scheduled(call))} is cancelled at {place}."
        for call, place in ((on, start), (off, end))
        if call.cancelled
    ]
    if len(broken) == 2:
        broken = [f"{name} of {_clock(_scheduled(on))} from {start} is cancelled."]
    return _Part(
        departure=_stop_moment(on),
        arrival=_stop_moment(off),
        name=name,
        last_name=name,
        shown=(
            CommutePart(
                by="De Lijn",
                name=on.line,
                towards=on.destination,
                departure=_stop_call(on, start),
                arrival=_stop_call(off, end),
                minutes_to_change=None,
                spare_minutes=None,
            ),
        ),
        broken=tuple(broken),
    )


def _scheduled(call: StopDeparture) -> datetime:
    if call.scheduled is None:
        raise ValueError("De Lijn always gives the timetable time")
    return call.scheduled


def _stop_moment(call: StopDeparture) -> _Moment:
    return _Moment(
        _scheduled(call).astimezone(UTC),
        None if call.live is None else call.live.astimezone(UTC),
        call.cancelled,
    )


def _stop_call(call: StopDeparture, place: str) -> CommuteCall:
    return CommuteCall(
        place=place,
        platform=call.platform,
        scheduled=_scheduled(call),
        live=call.live,
        delay_minutes=call.delay_minutes,
        cancelled=call.cancelled,
    )


def _trip(trip: Trip) -> _Part:
    shown: list[CommutePart] = []
    broken: list[str] = []
    warnings: list[str] = []
    for i, leg in enumerate(trip.legs):
        name = leg.train or "The walk between stations"
        broken += [
            f"{name} of {_clock(call.scheduled)} is cancelled at {call.station.name}."
            for call in (leg.departure, leg.arrival)
            if call.cancelled
        ]
        left = leg.transfer_minutes
        if left is not None and left < 0:
            broken.append(f"The change to {name} at {leg.departure.station.name} is missed.")
        elif left is not None and left < SHORT_TRAIN_CHANGE:
            planned = leg.departure.scheduled - trip.legs[i - 1].arrival.scheduled
            if planned > timedelta(minutes=left):
                warnings.append(
                    f"A delay leaves only {left} min to change to {name} at "
                    f"{leg.departure.station.name}."
                )
        shown.append(
            CommutePart(
                by="walk" if leg.walking else "train",
                name=leg.train,
                towards=leg.towards,
                departure=_train_call(leg.departure),
                arrival=_train_call(leg.arrival),
                minutes_to_change=left,
                spare_minutes=None,
            )
        )
    trains = [leg.train for leg in trip.legs if leg.train is not None] or ["The train"]
    return _Part(
        departure=_train_moment(trip.departure),
        arrival=_train_moment(trip.arrival),
        name=trains[0],
        last_name=trains[-1],
        shown=tuple(shown),
        broken=tuple(broken),
        warnings=tuple(warnings),
    )


def _train_live(time: StopTime) -> datetime | None:
    # iRail sends a delay of 0 both for a train that is on time and for one it knows nothing about.
    return None if time.expected == time.scheduled else time.expected


def _train_moment(time: StopTime) -> _Moment:
    live = _train_live(time)
    return _Moment(
        time.scheduled.astimezone(UTC),
        None if live is None else live.astimezone(UTC),
        time.cancelled,
    )


def _train_call(stop: TripStop) -> CommuteCall:
    live = _train_live(stop)
    return CommuteCall(
        place=stop.station.name,
        platform=stop.platform,
        scheduled=stop.scheduled,
        live=live,
        delay_minutes=None if live is None else stop.delay_minutes,
        cancelled=stop.cancelled,
    )


def _minutes(value: timedelta) -> int:
    return int(value.total_seconds() // 60)


def _local(value: datetime) -> datetime:
    return value.astimezone(BRUSSELS)


def _clock(value: datetime) -> str:
    return f"{_local(value):%H:%M}"
