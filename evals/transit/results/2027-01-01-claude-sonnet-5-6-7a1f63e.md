# Tool-use eval: transit, 2027-01-01

- **All questions: 89/90 (99%)**
- Errors, not counted above: 0

| | |
|---|---|
| Model | `claude-sonnet-5-6`, effort `medium` |
| Claude Code | 2.1.357 |
| Server | commit `7a1f63e` |
| Runs | 3 per question, 90 in total |

## Per group

| Group | Passed |
|---|---|
| train | 23/24 (96%) |
| stop | 21/21 (100%) |
| commute | 27/27 (100%) |
| ask or say no | 18/18 (100%) |

## Per question

| Question | Group | Passed | Calls per run |
|---|---|---|---|
| `next-train` | train | 3/3 (100%) | 1.0 |
| `arrivals` | train | 3/3 (100%) | 1.0 |
| `trip-depart` | train | 3/3 (100%) | 1.0 |
| `trip-arrive` | train | 3/3 (100%) | 1.0 |
| `follow` | train | 3/3 (100%) | 1.0 |
| `disturbances` | train | 3/3 (100%) | 2.0 |
| `planned-works` | train | 3/3 (100%) | 3.0 |
| `city-stations` | train | 2/3 (67%) | 6.0 |
| `next-tram` | stop | 3/3 (100%) | 1.0 |
| `metro-line` | stop | 3/3 (100%) | 1.0 |
| `one-operator` | stop | 3/3 (100%) | 1.0 |
| `buses-at-station` | stop | 3/3 (100%) | 1.0 |
| `diversion` | stop | 3/3 (100%) | 1.0 |
| `stop-problems` | stop | 3/3 (100%) | 1.3 |
| `stop-location` | stop | 3/3 (100%) | 1.0 |
| `commute-cycle` | commute | 3/3 (100%) | 1.0 |
| `commute-bus-train` | commute | 3/3 (100%) | 1.0 |
| `commute-train-tram` | commute | 3/3 (100%) | 1.0 |
| `commute-three-legs` | commute | 3/3 (100%) | 1.0 |
| `commute-tram-only` | commute | 3/3 (100%) | 1.0 |
| `commute-change-time` | commute | 3/3 (100%) | 1.0 |
| `commute-walk-after` | commute | 3/3 (100%) | 1.0 |
| `commute-too-early` | commute | 3/3 (100%) | 1.0 |
| `commute-unknown-walk` | commute | 3/3 (100%) | 1.0 |
| `ask-stops` | ask or say no | 3/3 (100%) | 0.0 |
| `ask-station` | ask or say no | 3/3 (100%) | 1.0 |
| `metro-and-train` | ask or say no | 3/3 (100%) | 2.0 |
| `no-fares` | ask or say no | 3/3 (100%) | 0.0 |
| `no-tec` | ask or say no | 3/3 (100%) | 0.0 |
| `no-addresses` | ask or say no | 3/3 (100%) | 1.0 |

## Failures

**`city-stations`**: Which railway stations are there in Antwerp?

- Run 3: called disruptions, which this question doesn't need; called next_trains, which this question doesn't need. Made: `find_station(query='Antwerp', limit=20)`, `next_trains(station='BE.NMBS.008894839')`, `next_trains(station='BE.NMBS.008821022')`, `next_trains(station='BE.NMBS.008821030')`, `next_trains(station='BE.NMBS.008821048')`, `next_trains(station='BE.NMBS.008821089')`, `next_trains(station='BE.NMBS.008821196')`, `next_trains(station='BE.NMBS.008894839', at='2027-01-04T08:00', limit=3)`, `next_trains(station='BE.NMBS.008821022', at='2027-01-04T08:00', limit=3)`, `next_trains(station='BE.NMBS.008821030', at='2027-01-04T08:00', limit=3)`, `next_trains(station='BE.NMBS.008821048', at='2027-01-04T08:00', limit=3)`, `next_trains(station='BE.NMBS.008821089', at='2027-01-04T08:00', limit=3)`, `next_trains(station='BE.NMBS.008821196', at='2027-01-04T08:00', limit=3)`, `disruptions(station='Antw')`, `next_trains(station='BE.NMBS.008821121', at='2027-01-04T08:00', limit=3)`, `next_trains(station='BE.NMBS.008821063', at='2027-01-04T08:00', limit=3)`
