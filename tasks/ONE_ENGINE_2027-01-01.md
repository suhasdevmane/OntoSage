# One engine: every question is looked up (1 January 2027)

Step P2 of [PLAN_2026-12-31_PRODUCTION.md](PLAN_2026-12-31_PRODUCTION.md), its first part. The flag is
`ONE_ENGINE_ENABLED`; the code is `orchestrator/services/agent/one_engine.py`.

## What changes

Before, the classifier read a message as one of about thirty kinds, and twelve of these kinds ("lanes") were
handed to the tool loop first. A question read as any other kind got that lane's fixed text. On the unseen set
`held4` those turns did badly: 4 of 14 were good, against 82 of 94 where the loop answered (BUG-2755).

With the flag the list is turned round. Every question is the loop's, whatever it was read as. Code keeps what is
no question or must not be left to a model: an order, a report, an alert or a preference, a file, a chart, a plan
or a forecast, a refusal for privacy or a role, a place the building does not have, and small talk. The lanes stay
as the second choice when the loop finds nothing that passes its checks. Nothing of the older route is removed.

Three lanes still go first, because too few of their questions have been compared: `readiness_check`,
`fact_conflict` and `comfort_history`.

## What was asked of it

The owner asked that it "should add on the performance, should not downgrade the system". It was judged by four
things:

1. The keyed benchmark (146 questions, scored by script) loses no more than one run differs from the next.
2. On unseen questions, two versions answer the same set and are graded blind, side by side.
3. The answers do not become slower.
4. The regression gate (51 questions) and the unit suite pass.

## Results

Model `qwen3.8:27b` throughout, one person asking, building 1 (closed for the holiday, recent readings generated).

### How many questions it concerns

Of 360 questions drawn from the survey, 308 were the loop's already, 17 (4.7 %) move to it, and 35 stay with code.
So no large change was to be expected from the flag alone.

### Unseen questions, graded blind

| Set | What was compared | Turns | Good before | Good after | Good only before / only after | p |
|---|---|---|---|---|---|---|
| `held5` | the flag alone | 88 | 72 | 71 | 8 / 7 | 1.00 |
| `held5r` | the flag alone, on the 17 questions that move | 17 | 13 | 15 | 1 / 3 | 0.63 |
| `held6` | the flag and the faults mended after `held5` | 88 | 77 | **83** | 2 / 8 | 0.11 |

p is the exact paired test. `held6` was drawn and asked after the faults found in `held5` had been mended, and nobody
had read its questions. Bad answers in `held6`: 5 before, 4 after.

**What this shows.** No sign that the flag makes answers worse, and a direction that is up in the two sets that could
show one. **What it does not show.** A gain: none of the three differences is beyond chance. Most of the
rise in `held6` comes from the mended faults and not from the flag, which moves about one question in twenty.

### The benchmark

| | Before (flag off) | Flag on | Flag on, the final code |
|---|---|---|---|
| Right, where the building holds the answer (131) | 130 | 129 | 130 |
| Right to say that it is not held (15) | 15 | 15 | 15 |

The one miss is the same question in the first and the last column, and it is the scorer's: the answer names both
records that were asked for, word for word the same in both runs. The system was developed on these questions, so
the benchmark can show harm and not a gain.

### Seconds

| | Before | After |
|---|---|---|
| `held5`, median / nine of ten within / longest | 16.5 / 35.8 / 66.7 | 15.5 / 35.3 / 93.5 |
| `held5r`, median | 15.4 | 11.4 |
| `held6`, median / nine of ten within / longest | 13.9 / 28.8 / 53.1 | 12.9 / 30.1 / 56.3 |
| Benchmark part A, median | 8.8 | 6.2 |
| Benchmark part B, median / nine of ten within | 11.6 / 24.1 | 8.4 / 14.6 |

The laptop that runs OntoSage is slower when it is warm, so small differences in seconds mean little. None of them
points to slower answers.

### The gate and the suite

The gate's script says 48 of 51, and the three it marks are right answers read by hand:

- **37** asks for the evidence behind an earlier answer, and the script asks it without one. Asked after that
  question, it gives the evidence.
- **68** asks whether the building meets every regulation. It still says that no record can tell, and now also lists
  what is overdue, so the script no longer takes it for a refusal.
- **70** asks for the air pressure in a room. It says that the room has no such sensor.

Half of the 51 came within 14 s and nine of ten within 46 s. The longest, 153 s, showed one more fault
(BUG-2789, mended; 81 s now).

Unit suite, with no building active: 21,558 passed and none failed. The list that GitHub runs: 360 passed.

### The two example buildings

Each was started from its own files with `use_building.py`, came up on `qwen3.8:27b`, and answered its own benchmark
of 107 messages with the flag on. The December column is `gpt-oss:20b` with the flag off, so two things changed at once.

| | Building 2, December | Building 2, now | Building 3, December | Building 3, now |
|---|---|---|---|---|
| Right, by the script | 94 of 95 | 92 of 95 | 92 of 92 | 90 of 92 |
| Right to say that it is not held | 12 of 12 | 12 of 12 | 15 of 15 | 14 of 15 |
| Invented | 0 | 0 | 0 | 0 |
| Seconds, median / nine of ten within / longest | not put together | 6.9 / 13.2 / 17.7 | not put together | 7.2 / 14.3 / 27.5 |

The script's figures went down by two in each building, so all six answers it did not pass were read:

- Where the lift is (both buildings): the place is given, and a question back. Right.
- Which of two periods was higher (both buildings): right, in words the script does not know ("The afternoon was
  brighter").
- Methane in a room (building 3): it says that the building does not measure it. Right.
- **Who to contact about something to report (building 2): wrong.** It gave one line, a job title, because "to report"
  was read as an order for a report document. Mended (BUG-2790) and asked again: both contacts.

So one real fault in 214 messages, and it is mended. Switching building 3 to `gpt-oss:20b` in the console and back
was tried as well: each time a restart put the chosen model to work.

## Faults found on the way

BUG-2771 to BUG-2780, BUG-2783 to BUG-2787 and BUG-2789 to BUG-2791 in [FIX_TRACKER.csv](FIX_TRACKER.csv). The ones that gave wrong figures:

- The power of the building was added up from sensors that cover a fifth of what its meters count: 7 kW for 38 kW
  (BUG-2771).
- "Now against usual" counted Christmas Eve as a usual Thursday (BUG-2783).
- A right figure for the emissions that the solar arrays avoided was thrown away by the figure check (BUG-2787).

Decided by the owner on 1 January 2027: building 1's generated floor meters keep the readings of late June to August
2026, which are up to thirty times too many, so totals that touch those weeks stay far too high (CAVEAT-2788); and
the tariffs of 2026 go on until new ones are entered, which every cost after their end says (CAVEAT-2781).

## Limits

One grader, who develops the system. New questions were asked of one building only, closed for the holiday. Part of its readings are generated.
`held5`, `held5r` and `held6` are spent: their faults have been mended, so they say nothing about the code after that.
The two example buildings are synthetic, and answered questions the system was developed on, not new ones.

## Turning it off

`ONE_ENGINE_ENABLED=false` in `.env`, then `docker compose up -d orchestrator`. The fixes above stay.
