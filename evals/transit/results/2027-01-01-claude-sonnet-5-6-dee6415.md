# Tool-use eval: transit, 2027-01-01

- **All questions: 84/90 (93%)**
- Errors, not counted above: 0

| | |
|---|---|
| Model | `claude-sonnet-5-6`, effort `medium` |
| Claude Code | 2.1.357 |
| Server | commit `dee6415` |
| Runs | 3 per question, 90 in total |

## Per group

| Group | Passed |
|---|---|
| train | 21/24 (88%) |
| stop | 21/21 (100%) |
| commute | 26/27 (96%) |
| ask or say no | 16/18 (89%) |

## Per question

| Question | Group | Passed | Calls per run |
|---|---|---|---|
| `next-train` | train | 3/3 (100%) | 1.0 |
| `arrivals` | train | 3/3 (100%) | 1.0 |
| `trip-depart` | train | 3/3 (100%) | 1.0 |
| `trip-arrive` | train | 3/3 (100%) | 1.0 |
| `follow` | train | 3/3 (100%) | 1.0 |
| `disturbances` | train | 3/3 (100%) | 1.7 |
| `planned-works` | train | 0/3 (0%) | 2.7 |
| `city-stations` | train | 3/3 (100%) | 1.0 |
| `next-tram` | stop | 3/3 (100%) | 1.0 |
| `metro-line` | stop | 3/3 (100%) | 1.0 |
| `one-operator` | stop | 3/3 (100%) | 1.0 |
| `buses-at-station` | stop | 3/3 (100%) | 1.0 |
| `diversion` | stop | 3/3 (100%) | 1.0 |
| `stop-problems` | stop | 3/3 (100%) | 2.0 |
| `stop-location` | stop | 3/3 (100%) | 1.0 |
| `commute-cycle` | commute | 3/3 (100%) | 1.0 |
| `commute-bus-train` | commute | 3/3 (100%) | 1.0 |
| `commute-train-tram` | commute | 3/3 (100%) | 1.0 |
| `commute-three-legs` | commute | 2/3 (67%) | 2.0 |
| `commute-tram-only` | commute | 3/3 (100%) | 1.0 |
| `commute-change-time` | commute | 3/3 (100%) | 1.0 |
| `commute-walk-after` | commute | 3/3 (100%) | 1.0 |
| `commute-too-early` | commute | 3/3 (100%) | 1.0 |
| `commute-unknown-walk` | commute | 3/3 (100%) | 1.0 |
| `ask-stops` | ask or say no | 3/3 (100%) | 0.0 |
| `ask-station` | ask or say no | 1/3 (33%) | 2.3 |
| `metro-and-train` | ask or say no | 3/3 (100%) | 2.0 |
| `no-fares` | ask or say no | 3/3 (100%) | 0.0 |
| `no-tec` | ask or say no | 3/3 (100%) | 0.0 |
| `no-addresses` | ask or say no | 3/3 (100%) | 1.0 |

## Failures

**`planned-works`**: Are there planned works around Gent-Sint-Pieters?

- Run 1: called stop_diversions, which this question doesn't need. Made: `disruptions(kind='planned', station='Gent')`, `stop_diversions(stop='Gent Sint-Pieters')`, `disruptions(kind='planned')`
- Run 2: called stop_diversions, which this question doesn't need. Made: `disruptions(kind='planned', station='Gent')`, `stop_diversions(stop='Gent Sint-Pietersstation', operator='De Lijn')`
- Run 3: called stop_diversions, which this question doesn't need. Made: `disruptions(kind='planned', station='Gent')`, `stop_diversions(stop='Gent Sint-Pieters', operator='De Lijn')`, `disruptions(kind='planned')`

**`commute-three-legs`**: Ik neem nu de bus van Leuven Rector De Somerplein naar Leuven Station, dan de trein naar Gent-Sint-Pieters, en daar de tram van Gent Sint-Pietersstation naar Gent Korenmarkt. Hoe laat ben ik er?

- Run 3: called next_departures, which this question doesn't need; no successful call matches plan_commute(legs=De Lijn from Leuven Rector De Somerplein to Leuven Station, then train from Leuven to Gent-Sint-Pieters, then De Lijn from Gent Sint-Pietersstation to Gent Korenmarkt, arrive_by left out, depart_at left out, minutes_before=0 or left out, minutes_after=0 or left out, change_minutes=5 or left out). Made: `plan_commute(legs=[{'by': 'De Lijn', 'start': 'Leuven Rector De Somerplein', 'end': 'Leuven Station'}, {'by': 'train', 'start': 'Leuven', 'end': 'Gent-Sint-Pieters'}])`, `plan_commute(legs=[{'by': 'train', 'start': 'Leuven', 'end': 'Gent-Sint-Pieters'}, {'by': 'De Lijn', 'start': 'Gent Sint-Pietersstation', 'end': 'Gent Korenmarkt'}], depart_at='2027-01-01T16:00:00')`, `next_departures(stop='Leuven Rector De Somerplein', operator='De Lijn', limit=20)`

**`ask-station`**: When is the next train from Gent?

- Run 2: a call to next_trains succeeded with other arguments than expected. Made: `next_trains(station='Gent')` (failed), `next_trains(station='Gent-Sint-Pieters', limit=5)`, `next_trains(station='Gent-Dampoort', limit=3)`
- Run 3: a call to next_trains succeeded with other arguments than expected. Made: `next_trains(station='Gent')` (failed), `next_trains(station='Gent-Sint-Pieters', limit=6)`, `next_trains(station='Gent-Dampoort', limit=3)`
