# belgian-transit-mcp

[![CI](https://github.com/OrfeoTerkuci/belgian-transit-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/OrfeoTerkuci/belgian-transit-mcp/actions/workflows/ci.yml)

An [MCP](https://modelcontextprotocol.io) server that gives an AI assistant live information about
Belgian trains: stations, departures and arrivals, trips between two stations, one train with all
its stops, and disruptions. The data comes from the free [iRail](https://irail.be) API. You don't
need a key.

It also covers stops, live departures and diversions of two other operators:
- **STIB/MIVB**, the metro, trams and buses of Brussels. You don't need a key.
- **De Lijn**, the buses and trams of Flanders, with a free [De Lijn API key](docs/delijn-key.md).

- **Names in three languages.** "Bruxelles-Midi", "Brussel-Zuid" and "Brussels South" are the same
  station, and a small typo is fine. So is "Leuven station" or "gare de Namur". If a name fits several
  stations, the server lists them instead of guessing.
- **Live.** Every train has its scheduled time, its expected time, the delay, the platform, and
  whether it's cancelled.
- **Clear times.** Times are Belgian local time and always come with their offset, also around the
  switch to and from daylight saving time.

It plans trips by train, by one direct De Lijn line, or by a train with a De Lijn line before or after
it. You say which stations and stops. For STIB/MIVB it only knows what leaves from a stop, not how to get
somewhere. No addresses, no fares, and no TEC.

## Example questions

| You ask | A matching call |
|---|---|
| "When is the next train from Leuven?" | `next_trains(station="Leuven")` |
| "Welke treinen komen om 18 uur aan in Gent-Sint-Pieters?" | `next_trains(station="Gent-Sint-Pieters", direction="arrivals", at="2026-12-28T18:00")` |
| "I need to be in Leuven by 9 on Monday, coming from Gent-Sint-Pieters." | `plan_trip(origin="Gent-Sint-Pieters", destination="Leuven", arrive_by="2026-12-28T09:00")` |
| "Where is the IC 2607 now, and when does it reach Leuven?" | `follow_train(train="IC 2607")` |
| "Y a-t-il des travaux autour de Charleroi ?" | `disruptions(kind="planned", station="Charleroi", language="fr")` |
| "Which stations does Antwerp have?" | `find_station(query="Antwerp", limit=20)` |
| "When is the next tram 4 at the Korenmarkt in Ghent?" | `next_departures(stop="Gent Korenmarkt", line="T4")` |
| "Quand passe le prochain tram 4 à la Bourse ?" | `next_departures(stop="Bourse", line="4")` |
| "Is Rivierenhof Zuid in Deurne served at the moment?" | `stop_diversions(stop="Deurne Rivierenhof Zuid")` |
| "I walk 5 minutes to Leuven Rector De Somerplein, take the bus to the station and then the train to Brussel-Centraal. When do I leave to be there by 18:30?" | `plan_commute(legs=[{"by": "De Lijn", "start": "Leuven Rector De Somerplein", "end": "Leuven Station"}, {"by": "train", "start": "Leuven", "end": "Brussel-Centraal"}], arrive_by="2026-12-30T18:30", minutes_before=5)` |

These show how the tools are meant to be used. Whether Claude picks the right tool with the right
arguments is measured with similar questions: in the [tool-use eval](#tool-use-eval), 89 of 90 runs
passed (99%).

## Quick start

You need [uv](https://docs.astral.sh/uv/). uvx downloads the server and runs it, with no clone
and no virtual environment to manage, and installs Python 3.13 if necessary:

```powershell
uvx --from git+https://github.com/OrfeoTerkuci/belgian-transit-mcp belgian-transit-mcp check
```

`check` sends a few live requests to iRail and STIB/MIVB, and prints a line for each result. It also
tests the optional [De Lijn key](docs/delijn-key.md) if there is one. The exit code is 1 if a request fails.

Without a command, the server talks MCP over stdin and stdout, so on its own it just waits for a
client. Register it with your MCP client as shown below.

## Using it from an MCP client

### Claude Desktop

1. Open `claude_desktop_config.json` through **Settings → Developer → Edit Config**. On Windows it
   is `%APPDATA%\Claude\claude_desktop_config.json`. The Microsoft Store version keeps it under
   `%LOCALAPPDATA%\Packages\Claude_<id>\LocalCache\Roaming\Claude\`.
2. Add `belgian-transit` under `mcpServers`, next to any servers that are already there. For
   example:

   ```json
   {
     "mcpServers": {
       "belgian-transit": {
         "command": "uvx",
         "args": ["--from", "git+https://github.com/OrfeoTerkuci/belgian-transit-mcp", "belgian-transit-mcp"]
       }
     }
   }
   ```

3. Quit Claude Desktop completely and start it again. Closing the window isn't enough, because it
   keeps running in the system tray. Quitting also stops any sessions that are still running in it.

If the server doesn't show up, Claude Desktop may not find `uvx` on its `PATH`. In that case, use
the full path as `command`; `where.exe uvx` prints it. The server's log is under
**Settings → Developer**.

### Claude Code

```powershell
claude mcp add belgian-transit -- uvx --from git+https://github.com/OrfeoTerkuci/belgian-transit-mcp belgian-transit-mcp
```

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `find_station` | `query`, `limit` (1–50, default 5) | Matching stations, best first: id, names in Dutch, French and English, coordinates, and whether the match is exact. |
| `next_trains` | `station`, `direction` (`departures` or `arrivals`), `at`, `limit` (1–50, default 10), `language` | The next trains: destination or origin, scheduled and expected time, delay, cancellation, platform and platform change, and expected crowding if known. |
| `plan_trip` | `origin`, `destination`, `depart_at` or `arrive_by`, `limit` (1–10, default 5), `language` | Trips with their duration, number of changes, alerts, and every leg: train, times, platforms, delay, and the time left to change. |
| `follow_train` | `train`, `date`, `language` | One train: whether it's running, the last stop it reached, the next one, and all its stops with scheduled and expected times, delay, cancellation, platform and platform change. |
| `disruptions` | `kind` (`all`, `disturbance` or `planned`), `station`, `language` | Current problems and planned works, with links. |
| `find_stop` | `query`, `operator`, `limit` (1–50, default 5) | Stops of De Lijn and STIB/MIVB, best match first: name, coordinates, and the platforms or directions that belong to it. |
| `next_departures` | `stop`, `operator`, `line`, `limit` (1–50, default 10) | The next buses, trams and metros: line, destination and platform, with the timetable time, live time, delay and cancellation as far as the operator gives them. |
| `stop_diversions` | `stop`, `operator`, `language` | Works, diversions and disruptions at a stop: text, lines and platforms, and for De Lijn the period. |
| `plan_commute` | `legs` (1–3, each with `by`, `start` and `end`), `depart_at` or `arrive_by`, `minutes_before`, `minutes_after`, `change_minutes` (default 5) | At most three options: when to leave and arrive, every ride, and the spare minutes at each change. The De Lijn ride before a train is the last one that makes it, with up to three earlier ones. Also what the timetable promises but isn't possible now, and why. |

`find_stop`, `next_departures` and `stop_diversions` cover De Lijn and STIB/MIVB, and every result says which operator it is from. De Lijn
needs a [key](docs/delijn-key.md). Without one, or if one operator can't be reached, you still get
the other's answer, and `left_out` says what is missing and why.

- **Stations** are a name or an id from `find_station`.
- **Stops** of De Lijn are a Dutch name with the town first, such as `Gent Korenmarkt`, or the number
  on the sign at the stop. Those of STIB/MIVB are a French or Dutch name without the town, such as
  `Bourse` or `Beurs`, or a `stop_id` from `find_stop`. A part of a name works if it fits one stop.
- **`operator`** is `De Lijn` or `STIB/MIVB`. Without it, both are searched. If a name fits stops of
  both, such as `Meir`, the error lists them.
- **`line`** is what the vehicle shows, such as `T1`, `51a` or `4`.
- **Times** need a date and a time, such as `2026-12-28T09:00`. Without an offset, that is Belgian
  time. Without a time, the tools start from now.
- **Trains** are a type and number as the other tools return them, such as `IC 2607`, or just the
  number. iRail ignores the type, so `L 2607` gives the same train.
- **`legs`** of `plan_commute` are a `train`, one `De Lijn` line, or a train with one De Lijn line before
  it, after it, or both. A train trip with changes is one leg.
- **`minutes_before`** and **`minutes_after`** are your own minutes on foot or by bike, and
  `change_minutes` is what you need between a stop and a station. The server can't check them.
- **`date`** is today or later, such as `2026-12-28`.
- **`language`** is `en` (default), `nl`, `fr` or `de`, for the station names and messages in the
  result.

All tools are read-only and return structured output.

### Limits

- Without a time, `next_trains` covers the next hour. With a time, iRail returns about 50 trains
  from then on.
- A delay of 0 can mean that a train is on time, or that iRail knows nothing about it. iRail sends the
  same for both.
- iRail fails for dates too far from today, because it doesn't have that timetable. It doesn't say
  where the limit is.
- `follow_train` knows the last stop and the next one, not where the train is in between.
- `follow_train` is only live for today. For a later day it returns the timetable, without
  platforms, delays or cancellations, and `live` is false. After midnight, a train that left the
  evening before probably can't be followed live, because iRail counts it as the previous day's.
- iRail can't follow every train that `next_trains` lists. Some international trains, such as
  certain ICE and Eurostar trains, aren't found. For a few others, such as the S9 trains on
  24 December 2026, iRail returns a server error each time.
- SNCB/NMBS abbreviates station names in its messages, as in "Brux.-Midi/Brus.-Zuid". The `station`
  filter of `disruptions` can therefore miss some.
- In the hour that occurs twice when daylight saving time ends, you can't choose which of the two
  you mean, because iRail only takes the time on the clock.

For De Lijn:
- A live time is De Lijn's prediction, and its accuracy hasn't been measured. On 29 December 2026
  around 17:00, about 93% of 1,264 departures at 104 stops had one. Of those, 83% were equal to the
  timetable, mostly for departures more than half an hour away.
- Without a live time, `live` and `delay_minutes` are empty: only the timetable is known.
- Departures go about two hours ahead. You can't ask for a later time.
- Stop names are Dutch only. A French or English name finds nothing.

For `plan_commute`:
- It doesn't choose stations or stops, and doesn't look for other routes. It can't change between two
  buses or trams, and STIB/MIVB isn't included yet.
- De Lijn's times go about two hours ahead. For later, it plans only the train and says when to be at the
  station. The bus or tram ride then isn't counted, so with `arrive_by` you may need an earlier train.
- Without a De Lijn key, or if De Lijn fails, it also plans only the train.
- Each time is marked as live, from the timetable, or an estimate that includes your own minutes. iRail
  sends the same for a train that is on time and one it knows nothing about, so a train without a delay
  counts as timetable.
- For rides that end where you get off, it asks De Lijn for the whole line, for at most six lines per
  question. If that fails or there are more, the result names the lines it couldn't check. A line that
  comes from that stop and goes back to it, as on a loop, can be missed if its destination has another name.
- It saves nothing: no places, no routes. It gives no reminders.

For STIB/MIVB:
- It gives a live time, but no timetable time and no delay. `scheduled` and `delay_minutes` are then
  empty, which doesn't mean that the vehicle is on time. How accurate the live times are hasn't been
  measured.
- Some times are only from the timetable: 2% of them on 29 December 2026 around 17:15. Those are in
  `scheduled`, and `live` is empty.
- It only gives the next two departures of each line at each platform. You can't ask for a later time.
- It doesn't say if a departure is cancelled. `notice` has its remarks, such as "Do not embark" or
  "Blocked vehicle". Lines that it shows as diverted at the stop are in `diverted_lines`.
- Its messages have no separate period or kind. The dates are in the text, which is in English, French
  or Dutch.
- Stop names are as STIB/MIVB writes them, sometimes abbreviated, such as "CIM. DE BRUXELLES". A stop
  that is out of service can be missing from its list.
- Without a key, the portal allows 100 requests a day and 10 a minute. The server fetches the whole
  network at once and keeps it for 30 seconds, so only the number of moments you ask at counts, not
  the number of stops. Past the limit, the tools say so.

## Tool-use eval

The tests show that the tools work. The eval measures whether Claude uses them well. It asks 30
questions in Dutch, English and French, three times each. The server runs its real code on made-up
responses, and plain code compares the tool calls with the expected ones.

On 1 January 2027, with `claude-sonnet-5-6` at medium effort:

| Questions | First score | Regraded | After the fixes |
|---|---|---|---|
| 8 about trains | 21/24 (88%) | 24/24 (100%) | 23/24 (96%) |
| 7 about stops | 21/21 (100%) | 21/21 (100%) | 21/21 (100%) |
| 9 about a commute | 26/27 (96%) | 26/27 (96%) | 27/27 (100%) |
| 6 where Claude has to ask or say no | 16/18 (89%) | 16/18 (89%) | 18/18 (100%) |
| **All 30** | **84/90 (93%)** | **87/90 (97%)** | **89/90 (99%)** |

The first two scores are from the same calls. The regraded one also allows checking the De Lijn stop
for a question about works around a station, which three runs did. Of the other three failed runs,
two chose a station in Ghent instead of asking which one, and one split a commute into two plans.
The last column is a new run, after fixing what the first one showed in the server.

Only the tool calls are graded, not whether the answer is right. With three runs per question, a
change of a few points can be chance. [More about the eval](docs/eval.md): what failed, its limits and
how to run it.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `IRAIL_RATE_PER_SEC` | `2` | Requests per second to iRail, at most 3. |
| `BELGIAN_TRANSIT_MCP_LIVE_TTL` | `30` | Seconds to cache departures, arrivals, trips and followed trains, also for De Lijn and STIB/MIVB. For STIB/MIVB at least 30. |
| `BELGIAN_TRANSIT_MCP_DISRUPTIONS_TTL` | `300` | Seconds to cache disruptions, and the messages of De Lijn and STIB/MIVB. For STIB/MIVB at least 30. |
| `BELGIAN_TRANSIT_MCP_STATIONS_TTL` | `86400` | Seconds to cache the station list, De Lijn's stops and line numbers, and STIB/MIVB's stops. |
| `DELIJN_API_KEY` | | Optional key for De Lijn. A [stored key](docs/delijn-key.md) wins over it. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |

The server checks these at startup. An invalid value stops it with a message naming the variable.

## Design notes

[Design notes](docs/design-notes.md) covers station and stop matching, commutes, times, validation, retries, rate
limiting, caching, the De Lijn key, errors and logging.

## Development

In a clone of this repository:

```powershell
uv sync
uv run pytest
uv run ruff check
uv run ruff format --check
uv run ty check --error-on-warning
```

To try your own copy in an MCP client, use `uv` as `command`, with
`["--directory", "C:\\path\\to\\belgian-transit-mcp", "run", "belgian-transit-mcp"]` as `args`.

The tests never call the network. respx mocks every HTTP request, and any request without a mock
fails the test. The fixtures in `tests/fixtures/` are real iRail responses from 24 December 2026,
trimmed but with their values unchanged. They have no fully cancelled train and no trip with a
walking part, so the tests for those cases change a recorded response. To record the fixtures again:

```powershell
uv run python scripts/record_fixtures.py
```

The ones in `tests/fixtures/delijn/` are from 29 December 2026, with the links left out.
`scripts/record_delijn_fixtures.py` records them again, and needs a De Lijn key. The ones in
`tests/fixtures/stib/` are from the same day, for a few stops, and `scripts/record_stib_fixtures.py`
records them without a key. The ones in `tests/fixtures/commute/` are from 30 December 2026, from De Lijn
and iRail at the same moment, and `scripts/record_commute_fixtures.py` records them. Delays, cancellations
and loops for `plan_commute` are mostly made up in its tests.

CI (GitHub Actions) is set up to run the same checks on Ubuntu and Windows with Python 3.13, and on
Ubuntu with Python 3.14.

## Roadmap

These are not there yet:
- STIB/MIVB in `plan_commute`.
- Saved places, so you don't have to repeat your stations, stops and minutes.
- The composition of a train: carriages, toilets, space for bikes.
- Publishing to PyPI, so a plain `uvx belgian-transit-mcp` works.

## Contributing

Maintained in my spare time; issues and PRs welcome, responses best-effort.
See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and checks, and [SECURITY.md](SECURITY.md) to
report a vulnerability.

## Licence and data

The code is under the MIT licence. See [LICENSE](LICENSE).

The data comes from the [iRail API](https://docs.irail.be), run by volunteers, and originates from
SNCB/NMBS. The [iRail station list](https://github.com/iRail/stations) is in the public domain
(CC0). iRail allows 3 requests per second per IP address; please keep to that if you change the code.

De Lijn's data comes from [its open data](https://data.delijn.be).

STIB/MIVB's data comes from the [Belgian Mobility open data portal](https://data.belgianmobility.io),
under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) and the portal's
[terms](https://data.belgianmobility.io/en/terms.html):
- Source: STIB/MIVB – Open Data – the date in `as_of`, when the server requested it.
- The recorded responses in `tests/fixtures/stib/`: Source: STIB/MIVB – Open Data – 29 December 2026.
  They are reduced to a few stops.

This project is not affiliated with iRail, SNCB/NMBS, De Lijn, STIB/MIVB or Belgian Mobility.
