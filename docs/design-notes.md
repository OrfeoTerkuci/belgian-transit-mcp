# Design notes

How the server is built, and why. Paths are relative to `src/belgian_transit_mcp/`.

**Layers.** `server.py` holds the tools. They turn arguments into a station and a time, and ask
`irail.py`, which knows the API. De Lijn and STIB/MIVB have their own adapters, `delijn.py` and
`stib.py`. Both turn their stops into the form in `stops.py` and their answers into the models in
`stop_models.py`, and `operators.py` searches them together. With `irail.py` they share only the HTTP
client, the caches and the name comparison (`names.py`). `stations.py` and `times.py` don't
know about HTTP or MCP. `commute.py` combines trains and De Lijn for `plan_commute`, and gets everything
through `irail.py` and `operators.py`.

**Finding a station.** `StationIndex` (`stations.py`) searches the full station list locally, which
is cached for a day. iRail can match names itself, but doesn't say when a name is ambiguous.
- It compares names without accents, punctuation or capitals, in Dutch, French and English, and
  treats "Sint", "Saint" and "St" as the same word.
- It ignores words that people add, such as "station", "railway station" or "gare de". A few names have
  one themselves, such as "Vienna Main Station", and are found with and without it. "Central Station"
  alone is therefore unclear, and not the one in Prague. "Bus station" stays as it is.
- An exact name wins: "Halle" is Halle, whatever else starts that way. Part of a name only works
  if it fits one station.
- Typos are only considered if nothing else matches, and only accepted if one station is clearly
  the closest.
- Otherwise the error lists the options with their ids, and says to ask the user, unless the
  conversation already makes it clear. Guessing
  "Gent-Sint-Pieters" for "Gent" would be right most of the time, and wrong without anyone noticing.

Every result names the station that was used.

**Two operators, one set of tools.** `find_stop`, `next_departures` and `stop_diversions` search De Lijn
and STIB/MIVB at the same time, unless `operator` is given.
- A name that fits stops of both is an error that lists them, even if it is the full name at one of
  them. "Meir" is a STIB/MIVB stop in Anderlecht, but someone in Antwerp means another Meir. The start
  of a word at the other operator doesn't count: "Park" isn't unclear because of "Parkplein".
- If one operator can't be searched, such as De Lijn without a key, the other's answer still comes
  back. `left_out` names the missing one and the reason, because the user may have meant a stop there.

**Finding a De Lijn stop.** What De Lijn calls a stop is one platform or one side of the street, so
its search returns "Gent Korenmarkt" three times. `delijn_stops.py` puts those with the same name together.
- De Lijn's search also returns stops that only look or sound alike: "Groenplaats" gives Zoutleeuw
  Kerk. The server keeps those with the words of the query in their name. If there are none, it lists
  the others as similar and doesn't choose one.
- A part of a name works if it fits one stop, and if De Lijn returned everything it found.

**De Lijn departures.** The API differs from its documentation, so the wire models follow what it
really sends:
- The live time is in `real-timeTijdstip`. If it's missing, the result has no live time and no delay,
  because a delay of 0 would look like a bus that is on time.
- De Lijn lists departures for some minutes after they left. The server drops those with a live time
  more than a minute ago. Without a live time it keeps them, because the bus may be late.
- The line number is an internal one: Ghent's T1 is 4 or 7, Antwerp's X41 is 417. The server looks up
  the number on the vehicle and keeps it for a day. It needs the region of the departure for that,
  which can differ from the region of the stop.
- The search swaps latitude and longitude. In Belgium the latitude is always the larger one, so the
  server orders them itself.

**Following a De Lijn ride.** De Lijn has no trip planner, but `plan_commute` needs the arrival time. The
server takes the boards of both stops and matches the rides: same operating day, region, line, direction
and trip number (`ritnummer`).
- `doorkomstId`, such as `2026-12-29_1510_142_1_108056`, has the place of the stop in the ride as its
  fourth part. On 30 December 2026, 178 of 598 rides on the boards of nine stops were at two or more of
  them, and that number rose with the planned time in all of them. So it tells which way a ride goes.
- A ride can call at a stop twice, at two platforms with the same name or on a loop. The server takes the
  last place to get on and the first place to get off after it. None of those rides called twice at the
  same platform, so loops are only tested with made-up data.
- A board has departures only, so a ride that ends at a stop isn't on it. Line 91 to Leuven Station isn't
  on the board of Leuven Station. For lines with rides on the first board that aren't explained by the
  second, the server asks which lines serve the stop (`lijnrichtingen`, kept for a day), and then for the
  rides of those lines (`lijnen/…/real-time`). That has every stop of a ride with De Lijn's own live time,
  the last one included, so the arrival isn't derived from the delay at the first stop.
- That is a request per line, so it skips lines that come from the stop, unless their destination looks
  like it, and rides that would arrive after the two hours. It follows at most six lines, first the ones
  that leave first. Lines it couldn't check are named in the result.
- Boards go two hours ahead by the timetable, or less if a platform has more than 50 departures. A ride
  that arrives after that isn't on the second board. The result then says that it isn't known, not that
  there is none.

**De Lijn messages.** Diversions come from `berichten` (messages), not from `omleidingen`
(diversions): only the messages say what it means for this stop, such as "No service at this stop
until 31/01/27", and they include current disruptions. De Lijn repeats a message for every platform,
so the server merges those.

**STIB/MIVB stops.** The portal's stop list has every platform with its French and Dutch name, so the
server doesn't need the 17 MB timetable file. It searches the list locally, and shows both names, as in
"BOURSE / BEURS", so nobody has to choose a language.
- Platforms with the same Dutch name are one stop. At Kraainem, the metro has another French name
  (Crainhem) than the buses, and both names find it.
- Ids in the stop list can end in a letter that the live data leaves out: "0470F" is "0470" there. The
  server drops the letter. On 29 December 2026, 65 numbers occurred with more than one ending, each
  time for the same place. Leading zeros are the same in both and stay.
- Four of the 2,184 platforms with live times weren't in the stop list. Their departures can't be
  shown.

**STIB/MIVB departures.** The portal has no request for one stop, only the whole network at once. The
server keeps that, looks up each stop in it, and parses only the rows of that stop, so one bad row
doesn't break the others.
- It gives a live time only, so `scheduled` and `delay_minutes` are empty. `coverage` in the result says
  so, and that there are at most two departures per line at each platform.
- "Theoretical time" means a timetable time. It goes into `scheduled`, not `live`.
- "Line diverted" comes with the moment the data was produced instead of a departure time. Three
  downloads within two minutes showed that. The server lists the line in `diverted_lines` and shows no
  time. An entry without a destination has the same kind of time, and is left out.
- "Do not embark" and "Blocked vehicle" come with a real prediction, so those stay in the list, with
  the text in `notice`. A flag that the server doesn't know goes there too.

**STIB/MIVB messages.** They have no title, kind or period, only a text, lines and platforms. The server
doesn't guess the rest from the text: `kind` is always `general`.

**Times.** iRail takes the time on a Belgian clock and returns Unix timestamps.
- An argument without an offset is Belgian time; one with an offset is converted.
- A date without a time is rejected. It would silently become midnight.
- A time that the switch to daylight saving time skips is rejected.
- Results carry their offset, so the hour that occurs twice in October is clear in the output. In
  the input it isn't: iRail has no way to say which of the two is meant.

**Arriving on time.** For `arrive_by`, the server returns the last trips that iRail finds, not the
first, because someone who has to be there by 9:00 rarely wants the 7:55 arrival. iRail's own
`results` parameter keeps the first ones, so the server doesn't use it.

**Planning a commute.** `plan_commute` takes the route as a list of legs, each marked as train or De Lijn.
With only an origin and a destination, the server would have to guess whether "Leuven Station" is a stop or
a station.
- For each train, it takes the last ride that still makes it and the first ride after it. It leaves out
  an option if another one leaves no earlier and arrives no later.
- The last ride is right for "when do I leave", but not for "I take the bus now". `earlier_rides`
  therefore counts the other rides that make the same train, and lists up to three: the first ones to
  leave, or with `arrive_by` the last ones before the ride shown. They come from the same boards, so
  they cost no extra requests. Cancelled rides and ones that the user can't catch any more aren't in it.
- It does this twice: by the best known times without what is cancelled, and by the timetable. What only
  works by the timetable goes into `not_possible`, with the reason. That way someone hears that their usual
  bus is too late, instead of only seeing another one.
- The time to change between a stop and a station isn't in the data. It is 5 minutes unless the user
  gives another number, and the result says so. iRail chooses the changes between trains itself, so
  there the result only gives the minutes, and a warning if a delay leaves fewer than 3.
- If a ride isn't known, `leave_at` or `arrive_at` is empty, so the time of the train can't pass for the
  whole trip. This also happens without a key or if De Lijn fails, because the train is still useful.
- iRail sends a delay of 0 both for a train that is on time and for one it knows nothing about. Here a
  time only counts as live if there is a delay. The train tools return the 0 as it is, and their
  descriptions say what it can mean.
- One question costs at most one request for trips and, for each De Lijn ride, two searches, two boards,
  the lines at a stop, six lines and the line numbers. Searches, lines at a stop and numbers are kept for a
  day.

**Changes.** `transfer_minutes` is computed from the expected times, not the timetable. A delay that
breaks a connection shows up as a negative number.

**Following a train.** iRail finds a train by its number and ignores the type: "L 3638" returns
IC 3638. The server therefore sends the number only, and the result has the train's real name. A
name written together, such as "S53687", goes to iRail as it is, because the line and the number
can't be told apart without knowing the lines.

iRail marks the stops that a train has reached, but those marks can't be used as they are:
- Cancelled stops are marked too, so a train that starts halfway seems to have passed them all. The
  server leaves cancelled stops out of the progress.
- Hours after a train has arrived, the marks are gone, as if it still has to leave. If no stop is
  marked and the expected arrival at the last stop has passed, the train has arrived.
- A train with fewer than two stops left that aren't cancelled counts as cancelled.

The result names the last stop reached and the next one. Anything more precise would be a guess.

Only today is live. For other days iRail returns the timetable, with every delay at 0, so the result
says `live: false` and has no progress. Past days are refused: a delay of 0 would look like a fact.

For a few trains iRail returns a 500 every time, which looks the same as an outage. The error
therefore also points to `next_trains`, which does show the train.

**Validation at the boundary.** iRail sends every number and flag as a string. Lenient Pydantic wire
models parse them and ignore unknown fields, so additions don't break anything. They are converted
to strict output models: frozen, no extra fields, times with an offset, real URLs. A response that
is missing a field becomes an "unexpected shape" error rather than a `KeyError`.

**Retries.** `UpstreamClient` (`upstream/client.py`) retries 429, 500, 502, 503 and 504 responses,
connection errors and timeouts: up to three attempts with exponential backoff and full jitter. It
follows a `Retry-After` header, unless that asks for longer than 8 seconds; then it reports the wait
instead of holding the tool call open. Other 4xx responses are not retried.

iRail also answers 504 for a date outside its timetable. The server can't tell that from an outage,
so for dates more than 60 days away the error names the date as a possible cause.

**Rate limiting.** iRail allows 3 requests per second per IP address, plus a burst of 5. The server
spaces its requests half a second apart and never uses the burst, since other programs may share
the address. Callers queue rather than fail, and retries go through the same limiter.

The STIB/MIVB portal allows 100 requests a day and 10 a minute without a key. Every attempt counts, so
the server tries at most twice, and not again after a 429: the error then says that the limit is
reached. An optional key with a higher limit can come later.

**Caching.** `LoadingCache` (`upstream/cache.py`) gets TTL expiry and LRU eviction from
`cachetools`, and adds single flight: concurrent requests for the same missing key share one
upstream call. iRail sends no cache lifetime, so these are choices:
- 30 seconds for live data: enough for follow-up questions, short enough for a changing delay.
- 5 minutes for disruptions, a day for stations.
- At least 30 seconds for STIB/MIVB, whatever the settings say, because of its daily limit. All stops
  share one entry.
- Failed loads are not cached. `as_of` in every live result says when iRail produced the data.

**De Lijn key.** The credential store is read first and `DELIJN_API_KEY` second, so a new key from
`setup` takes effect even if an old one is still in a client's config. A missing
or failing store doesn't stop the server, since the train tools don't need the key. It is sent in a header, never in a URL, and it is never logged or put in an error
message. The De Lijn client doesn't follow redirects, because httpx would send the header along to
another host.

**Errors.** Expected failures raise a `TransitError` subclass. The server turns these into MCP tool
errors with a message that says what to do next. Anything else is a bug and stays visible as one.

**Logging.** One JSON object per line, on stderr, because stdout carries the MCP protocol. The logs
hold the path and status of a request, but not its query string: that says where and when someone
travels. De Lijn has the stop in the path itself, so there the logs show `{stops}` instead. The
requests to STIB/MIVB are the same for every stop. Cache keys
are left out too. For the same reason, a failed tool call is logged with the type of the error, not its text,
and the MCP SDK's own log line with that text is turned off.

**User-Agent.** iRail asks callers to identify themselves. The server sends its name and version.
