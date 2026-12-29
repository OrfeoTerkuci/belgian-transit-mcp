# trains-mcp

[![CI](https://github.com/OrfeoTerkuci/trains-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/OrfeoTerkuci/trains-mcp/actions/workflows/ci.yml)

An [MCP](https://modelcontextprotocol.io) server that gives an AI assistant live information about
Belgian trains: stations, departures and arrivals, trips between two stations, one train with all
its stops, and disruptions. The data comes from the free [iRail](https://irail.be) API. You don't
need a key.

With a free key, it also covers the buses and trams of De Lijn in Flanders: stops, live departures
and diversions. See [De Lijn API key](docs/delijn-key.md).

- **Names in three languages.** "Bruxelles-Midi", "Brussel-Zuid" and "Brussels South" are the same
  station, and a small typo is fine. If a name fits several stations, the server lists them instead
  of guessing.
- **Live.** Every train has its scheduled time, its expected time, the delay, the platform, and
  whether it's cancelled.
- **Clear times.** Times are Belgian local time and always come with their offset, also around the
  switch to and from daylight saving time.

It plans trips by train only, from station to station. For De Lijn it knows what leaves from a stop,
not how to get somewhere. No addresses, no fares, and no STIB/MIVB or TEC.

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
| "Is Rivierenhof Zuid in Deurne served at the moment?" | `stop_diversions(stop="Deurne Rivierenhof Zuid")` |

These show how the tools are meant to be used. Whether Claude picks them this way hasn't been
measured yet.

## Quick start

You need [uv](https://docs.astral.sh/uv/). uvx downloads the server and runs it, with no clone
and no virtual environment to manage, and installs Python 3.13 if necessary:

```powershell
uvx --from git+https://github.com/OrfeoTerkuci/trains-mcp trains-mcp check
```

`check` sends a few live requests to iRail and prints one line per kind of data. It also tests the
optional [De Lijn key](docs/delijn-key.md) if there is one. The exit code is 1 if a request fails.

Without a command, the server talks MCP over stdin and stdout, so on its own it just waits for a
client. Register it with your MCP client as shown below.

## Using it from an MCP client

### Claude Desktop

1. Open `claude_desktop_config.json` through **Settings → Developer → Edit Config**. On Windows it
   is `%APPDATA%\Claude\claude_desktop_config.json`. The Microsoft Store version keeps it under
   `%LOCALAPPDATA%\Packages\Claude_<id>\LocalCache\Roaming\Claude\`.
2. Add `trains` under `mcpServers`, next to any servers that are already there. For example:

   ```json
   {
     "mcpServers": {
       "trains": {
         "command": "uvx",
         "args": ["--from", "git+https://github.com/OrfeoTerkuci/trains-mcp", "trains-mcp"]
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
claude mcp add trains -- uvx --from git+https://github.com/OrfeoTerkuci/trains-mcp trains-mcp
```

## Tools

| Tool | Arguments | Returns |
|---|---|---|
| `find_station` | `query`, `limit` (1–50, default 5) | Matching stations, best first: id, names in Dutch, French and English, coordinates, and whether the match is exact. |
| `next_trains` | `station`, `direction` (`departures` or `arrivals`), `at`, `limit` (1–50, default 10), `language` | The next trains: destination or origin, scheduled and expected time, delay, cancellation, platform and platform change, and expected crowding if known. |
| `plan_trip` | `origin`, `destination`, `depart_at` or `arrive_by`, `limit` (1–10, default 5), `language` | Trips with their duration, number of changes, alerts, and every leg: train, times, platforms, delay, and the time left to change. |
| `follow_train` | `train`, `date`, `language` | One train: whether it's running, the last stop it reached, the next one, and all its stops with scheduled and expected times, delay, cancellation, platform and platform change. |
| `disruptions` | `kind` (`all`, `disturbance` or `planned`), `station`, `language` | Current problems and planned works, with links. |
| `find_stop` | `query`, `limit` (1–50, default 5) | De Lijn stops, best match first: name, coordinates, and the platforms or directions that belong to it. |
| `next_departures` | `stop`, `line`, `limit` (1–50, default 10) | The next buses and trams: line, destination, platform, timetable time, live time, delay and cancellation. |
| `stop_diversions` | `stop`, `language` | Works, diversions and disruptions at a De Lijn stop: text, period, lines and platforms. |

The last three need a [De Lijn key](docs/delijn-key.md). Without one they return an error that says
how to add it, and the train tools work as usual.

- **Stations** are a name or an id from `find_station`.
- **Stops** are a Dutch name with the town first, such as `Gent Korenmarkt`, or the number on the sign
  at the stop. A part of a name works if it fits one stop.
- **`line`** is what the vehicle shows, such as `T1` or `51a`.
- **Times** need a date and a time, such as `2026-12-28T09:00`. Without an offset, that is Belgian
  time. Without a time, the tools start from now.
- **Trains** are a type and number as the other tools return them, such as `IC 2607`, or just the
  number. iRail ignores the type, so `L 2607` gives the same train.
- **`date`** is today or later, such as `2026-12-28`.
- **`language`** is `en` (default), `nl`, `fr` or `de`, for the station names and messages in the
  result.

All tools are read-only and return structured output.

### Limits

- Without a time, `next_trains` covers the next hour. With a time, iRail returns about 50 trains
  from then on.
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

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `IRAIL_RATE_PER_SEC` | `2` | Requests per second to iRail, at most 3. |
| `TRAINS_MCP_LIVE_TTL` | `30` | Seconds to cache departures, arrivals, trips and followed trains, also for De Lijn. |
| `TRAINS_MCP_DISRUPTIONS_TTL` | `300` | Seconds to cache disruptions and De Lijn's messages. |
| `TRAINS_MCP_STATIONS_TTL` | `86400` | Seconds to cache the station list, and De Lijn's stops and line numbers. |
| `DELIJN_API_KEY` | | Optional key for De Lijn. A [stored key](docs/delijn-key.md) wins over it. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. |

The server checks these at startup. An invalid value stops it with a message naming the variable.

## Design notes

[Design notes](docs/design-notes.md) covers station and stop matching, times, validation, retries, rate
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
`["--directory", "C:\\path\\to\\trains-mcp", "run", "trains-mcp"]` as `args`.

The tests never call the network. respx mocks every HTTP request, and any request without a mock
fails the test. The fixtures in `tests/fixtures/` are real iRail responses from 24 December 2026,
trimmed but with their values unchanged. They have no fully cancelled train and no trip with a
walking part, so the tests for those cases change a recorded response. To record the fixtures again:

```powershell
uv run python scripts/record_fixtures.py
```

The ones in `tests/fixtures/delijn/` are from 29 December 2026, with the links left out.
`scripts/record_delijn_fixtures.py` records them again, and needs a De Lijn key.

CI (GitHub Actions) is set up to run the same checks on Ubuntu and Windows with Python 3.13, and on
Ubuntu with Python 3.14.

## Roadmap

These are not in the first version:
- A door-to-door commute tool: from an address to the nearest station, with walking or bus time.
- The composition of a train: carriages, toilets, space for bikes.
- An eval that measures whether Claude uses the tools well.
- Publishing to PyPI, so a plain `uvx trains-mcp` works.

## Contributing

Maintained in my spare time; issues and PRs welcome, responses best-effort.
See [CONTRIBUTING.md](CONTRIBUTING.md) for setup and checks, and [SECURITY.md](SECURITY.md) to
report a vulnerability.

## Licence and data

The code is under the MIT licence. See [LICENSE](LICENSE).

The data comes from the [iRail API](https://docs.irail.be), run by volunteers, and originates from
SNCB/NMBS. The [iRail station list](https://github.com/iRail/stations) is in the public domain
(CC0). Bus and tram data comes from [De Lijn's open data](https://data.delijn.be). This project is
not affiliated with iRail, SNCB/NMBS or De Lijn. iRail allows 3 requests per second
per IP address; please keep to that if you change the code.
