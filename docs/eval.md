# Tool-use eval

The tests show that the tools work. The eval in [`evals/`](../evals/) measures whether
Claude uses them well: does it pick the right tool, with the right arguments? It has 30 questions
in Dutch, English and French ([`questions.toml`](../evals/transit/questions.toml)), each with the
tool calls a correct run makes.

- **Running:** each question goes through `claude -p` three times, with only this checkout's
  server and no other tools, settings, memory or `CLAUDE.md`. Claude Code still adds the date, the
  operating system and the account's email address.
- **Data:** the server runs its real code on made-up responses. The timetable is relative to the
  current time, so there is always something about to leave. Nothing reaches iRail, De Lijn or
  STIB/MIVB.
- **Grading:** plain code compares tool names and arguments. No model judges the answers.
- **Asking or saying no:** in six questions, Claude has to ask something first, or can't get the
  whole answer from the tools.

## Score

The first run was on 1 January 2027, with `claude-sonnet-5-6` at medium effort, Claude Code 2.1.357
and server `dee6415`. No run ended in an error.

| Questions | First score | Regraded | After the fixes |
|---|---|---|---|
| 8 about trains | 21/24 (88%) | 24/24 (100%) | 23/24 (96%) |
| 7 about stops | 21/21 (100%) | 21/21 (100%) | 21/21 (100%) |
| 9 about a commute | 26/27 (96%) | 26/27 (96%) | 27/27 (100%) |
| 6 where Claude has to ask or say no | 16/18 (89%) | 16/18 (89%) | 18/18 (100%) |
| **All 30** | **84/90 (93%)** | **87/90 (97%)** | **89/90 (99%)** |
| Every run | [results](../evals/transit/results/2027-01-01-claude-sonnet-5-6-dee6415.md) | [results](../evals/transit/results/2027-01-01-claude-sonnet-5-6-dee6415-regraded.md) | [results](../evals/transit/results/2027-01-01-claude-sonnet-5-6-7a1f63e.md) |

The regraded score is from the same calls. I corrected one question after seeing the results, and
Claude was not run again. Compare later runs with that column, because they use the same rules.

The last column is a new run on the same day, with the same model and server `7a1f63e`, which fixes
what the first run showed. The questions now also accept names such as "Mechelen station", which
changes none of the regraded scores. Two points more can be chance.

## What failed

In the first run:

- **`planned-works`, all 3 runs.** For "Are there planned works around Gent-Sint-Pieters?", Claude
  found the works with `disruptions`, but also asked `stop_diversions` about the De Lijn stop at the
  station. My expectation was too narrow: the question doesn't say it's only about trains. Checking
  that stop as well is now allowed, so these runs pass in the regraded score.
- **`ask-station`, 2 of 3 runs.** For "When is the next train from Gent?", Claude should ask which
  station. Instead it looked up Gent-Sint-Pieters and Gent-Dampoort, and led with the first. Both
  answers did name the other stations. This is partly the server's fault, because it contradicts
  itself: its instructions say that the user can choose, but the error that lists the stations ends
  with "Call again with the full name or id of one of them." Claude did what the error says.
  Since then, the error says to ask the user.
- **`commute-three-legs`, 1 of 3 runs.** Claude planned a bus, a train and a tram in two overlapping
  parts, instead of one plan with three legs. It then looked up the bus separately.

In the run after the fixes:

- **`city-stations`, 1 of 3 runs.** For "Which railway stations are there in Antwerp?", Claude found
  the stations, but then also looked up the trains at most of them. Few have any in the made-up
  timetable, so it warned about stations without trains.

All three `ask-station` runs now ask which station, and all three `commute-three-legs` runs make one
plan.

## What it doesn't tell you

- **Whether the answer is right.** Only the calls are graded. For the questions where no tool can
  help, that means it checks that Claude didn't call one, not what it said. For the price of a ticket,
  it gave an estimate from memory in all three runs, and said so.
  In one run of `commute-bus-train`, a pass, Claude said that the first bus it found left at 15:51.
  There were earlier ones, but `plan_commute` only showed the last bus that makes each train. Since
  then, it lists earlier ones too.
- **Every choice that Claude makes for the user.** For a trip between two addresses, it assumed a
  street in Antwerp and picked the station. Looking up those trains is allowed, so the runs passed.
- **How it does on real data.** The made-up network has only a few lines and stops, and
  little goes wrong in it.
- **Small differences.** With three runs per question, a change of a few points can be chance.

## Running it

You need [Claude Code](https://code.claude.com/docs), signed in. It uses your plan's limits: during
the first run, the five-hour limit went from 44% to 59%. It never runs in CI or as part of `pytest`.

```powershell
uv run python -m evals transit --only next-train --runs 1   # try one question
uv run python -m evals transit --save                       # all of them, results in evals/transit/results/
```

Claude's answers are only saved in `evals/.runs/`, which git ignores, because they could contain the
account's email address.

After a change to the questions, `--regrade` with the path of a JSON file grades its saved calls
again, without running Claude.

Timeouts, login problems and usage limits are reported as errors, not as wrong answers. To repeat
only those runs, add `--resume` with the path of the results' JSON file.
