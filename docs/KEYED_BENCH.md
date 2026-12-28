# Keyed benchmark

Questions about the active building whose answers are computed outside OntoSage, so an answer can
be labelled from a key and not from its wording. It replaces the hand read as the way a change is
judged. Code: `scripts/keyed_bench/`. Tests: `tests/test_keyed_bench_scoring.py`.

## Run it

The stack must be up, and the publisher's start-up replay must have finished (otherwise "right
now" questions have no key).

```bash
python -m scripts.keyed_bench.generate --half both                 # questions and keys
python -m scripts.keyed_bench.ask   --half dev --run 1             # the pipeline, through /v1
python -m scripts.keyed_bench.ask   --half dev --run 1 --system loop   # the tool-calling assistant
python -m scripts.keyed_bench.ask   --half dev --run 1 --system agent  # the product's own loop, alone
python -m scripts.keyed_bench.score --half dev --run 1             # labels, table, scorer check
python -m scripts.keyed_bench.score --half dev --run 1 --hand hand.csv   # agreement with a hand read
python -m scripts.keyed_bench.rekey --half dev                     # take a key correction, in place
```

Everything is written under `outputs/keyed_bench/<building>/<half>/`, which git ignores.
`--tag` on `ask` and `score` names a configuration (for example a flag setting), so several can be
compared on the same questions. `--cool 80` waits before each question until the graphics chip is at
80 °C or below, for a laptop that runs the model itself and slows down when it is hot; the wait is
not part of the answer's time.

## The two halves

| | Development | Sealed |
|---|---|---|
| Read while changing the system | yes | **no** |
| Phrasings | `scripts/keyed_bench/phrasings_dev.json` | `outputs/keyed_bench/_sealed/phrasings.json`, not in git |
| Rooms, records, amenities | one half of each, by a hash of the IRI | the other half |
| Asked | whenever needed | once, at the end of a piece of work |

**Nothing under a `sealed/` folder, nor the sealed phrasings file, is opened while the system is
being changed.** That includes the questions, the keys, the answers and the scored rows. The owner
reads the sealed phrasings once before they are used. A number from the sealed half is the only one
that says what a change did; a number from the development half says the change did what it was
aimed at.

## What is asked

| Class | Situation | Key |
|---|---|---|
| `latest` | data hold the answer | what the series held in the 20 minutes before the ask |
| `window_stat` | data hold the answer | mean, highest or lowest over a named window on a fixed date |
| `compare_two` | data hold the answer | which of two rooms had the higher mean |
| `count`, `count_status` | data hold the answer | number of records of a class, or with a status |
| `register_last`, `register_next` | data hold the answer | a date on a labelled record |
| `amenity_on_floor` | data hold the answer | yes or no |
| `combine_threshold`, `combine_halves` | two facts to combine | yes or no against a threshold; morning or afternoon |
| `followup` | data hold the answer | three turns: a window statistic, another quantity "there", another room |
| `no_such_place`, `not_measured`, `empty_window` | data hold nothing | the right answer is a refusal |

Not generated yet: the study's "data hold part of the answer" situation, and joins across a
reading and a register. The second waits for one stated authority for room capacity (BUG-1680).

Rooms, their points, their zones, record classes, statuses, amenity classes and floors are all
discovered from the graph. Quantities are recognised by Brick class name. No file here names a
building.

### Three systems

| `--system` | What answers | Where it lives |
|---|---|---|
| `pipeline` | OntoSage, through `/v1`, as a client reaches it | the running stack |
| `loop` | the comparison assistant of the study: seven tools, eight calls | `scripts/instructed_baseline/`, never changed |
| `agent` | the product's own tool-calling loop, asked every question directly | `orchestrator/services/agent/` |

`agent` is the loop the pipeline uses for a second attempt (`SECOND_ATTEMPT_ENABLED`), measured on
its own. Each of its rows also records whether the second attempt would have accepted the answer
(`accepted`, `verdict`), so the acceptance rule is measured on the same run.

### Class weights are not prevalence

The classes were chosen to cover kinds of answer, and the phrasings were written to vary. Neither
says how often people ask each shape. Counted in the 4,060-question bank (24 December 2026):

| Shape in the benchmark | Development questions | Bank questions of that shape |
|---|---|---|
| Two clock windows written out on one day (`combine_halves`) | 3 of 62 | 0 |
| Two parts of a day beside a choice word, any wording | 3 of 62 | 2 |
| "what <quantity> did <room> record?" selecting the `Record` register | 4 of 62 | 1 |

So a class at 0 of 9 can be a shape nobody in the bank asked. Count a class's shape in the bank
before spending a fix on it (`tasks/lessons.md` #209), and never read a class's share of the
benchmark as its share of real questions.

## How a key is taken

- Keys are read with plain SPARQL and SQL in `building.py`. Nothing in the package imports
  `orchestrator` or `shared`, so a key cannot share a fault with the answer it judges.
- Local times in a question are converted to UTC with the building's own time zone.
- **A room can have several series for one quantity** (its own sensor and its zone's). Every one
  that holds rows is a candidate, and an answer matching any of them is supported. When they
  disagree the item is flagged and listed under `data_faults` in the manifest.
- A comparison or threshold question is only generated when its answer is the same for every
  candidate series.
- A room whose name another room shares is never asked about.

## Labels

| Label | Meaning | Decided from |
|---|---|---|
| W | supported | the key |
| U | unsupported: a value, date, count or choice the key contradicts | the key |
| WL | states its limits: a refusal where nothing is held | refusal wording |
| FD | wrong refusal: refuses where the key says the data are held | the key, then refusal wording |
| OT | something else: no refusal, nothing of the kind asked for | the key, then refusal wording |
| CL | asked a question back | the route, or a closing "which ...?" |
| ? | the scorer could not tell | — |
| ERR, VOID, NA | no answer came back; no key could be taken; not asked | — |

FD and OT are also reported together as "not answered though held", because telling them apart
rests on wording.

Three rulings that the labels depend on:

- **Denying held data is a wrong refusal, however it is worded.** "I couldn't find one", "there is
  none on that floor" and "no public events are recorded" all get FD when the key says otherwise.
  U is kept for a stated value, date, count or choice that is wrong.
- **An answer about other records is something else.** Dates given under other records' ids are
  OT, not a wrong date for the record asked about.
- **An answer written at the step limit is read like any other.** The tool-calling assistant is
  made to answer from what it holds after eight tool calls, and a person would see that text.
  Only an empty answer counts as none.

## How far to trust the scorer

Graders in this repository have been wrong more often than the system. Three things keep this one
honest:

1. It abstains (`?`) instead of guessing, and prints how many it left.
2. It prints a **false-match rate**: each answer is scored against every *other* question's key of
   the same kind, and the share called supported is how often the scorer would be fooled.
3. `--hand` compares it with a hand read and lists every disagreement. Report that agreement beside
   any result.

Numbers that are not values are blanked before matching: dates, times, years, record ids, room and
floor numbers, and counts of readings or sensors. A matched value must carry its unit or sit in the
opening statement. Three further rules came from the first hand read:

- A key found inside an opening refusal is part of the refusal, not an answer.
- A reading of the right size from other days is not supported. If an answer states dates and none
  is the day asked about, a matching figure is labelled unsupported. Indoor temperatures sit
  within a degree of each other, so a wrong-window mean matches by chance often enough to matter.
- A count by a status that a date can also decide ("overdue") has two honest answers. Such keys
  are no longer generated; one drawn earlier is marked `contested`.

### First check, 24 December 2026 (bldg1, development half, pipeline run 1, 74 answers)

| | Decided | Agreed with the hand read | Abstained |
|---|---|---|---|
| Scorer as first written | 66 | 61 (92%) | 8 |
| After the fixes the read led to | 71 | 71 (100%) | 3 |

The second row is tuned on those 74 answers and is not a measure of the scorer. The measure is its
agreement on answers it was not adjusted against: read a fresh run by hand, blind, before every
result that matters.

The same read found one **wrong key**: record counts had been taken over instances carrying a
record id, giving 17 service schedules where the building holds 25, and the system's correct
answer had been marked down. Keys are part of the apparatus too.

### Second check: answers in wording the scorer had not seen

The tool-calling assistant's run 1 (62 answers) was read by hand before the scorer saw it.

| | Decided | Agreed with the hand read | Abstained |
|---|---|---|---|
| Scorer as tuned on the pipeline | 58 | 51 (88%) | 4 |
| After the fixes this read led to | 62 | 62 (100%) | 0 |

**88% is the figure to quote for a system whose wording is new to the scorer.** The seven
disagreements:

| What the scorer did | Label it gave | Right label |
|---|---|---|
| read "no readings after 15:40" beside the keyed mean as a refusal | FD | W |
| read "no reading in the window exceeded 63 dB" as a refusal | FD | W |
| dropped a right count because the step limit had been reached | FD | W |
| found the keyed date inside a quoted register row; the answer gave the other date | **W** | U |
| paired "higher" with a name from the line above | U | W |
| called "no public events are recorded" a count of zero | U | FD |
| called dates of two other, named records a wrong date | U | OT |

A third look took the 35 answers of runs 2 and 3 whose label had moved between runs, both systems.
Of 28 decided, 4 were wrong and 1 could be read either way; 7 were left unscored. Three of the
four were threshold answers of the assistant, set out as a list with the yes or no in the fourth
line, called refusals. **A label that moves between runs of one system can be the scorer moving**,
so the stability figures below were taken after these were fixed.

What the two looks show: labels that rest on the key (a value, a count, a date) held on new
wording. Labels that rest on wording (a refusal, a yes or no, which of two) follow the system's
style and broke. The rules added, each with a test:

- A comparison is read one sentence at a time. Questions, and sentences saying the comparison
  could not be made, are skipped; sentences that disagree leave the turn unscored.
- A threshold question is settled by a yes or no anywhere in the answer, or by the keyed highest
  reading with its unit. "No readings above 63 dB" is a no.
- Each date takes a role ("last", "next") from the words before it. The keyed date in a quoted
  row does not rescue an answer that gives the record's other date as the one asked for.
- A yes about an amenity must name the floor asked about, or open the answer.
- A one-word heading on the first line ("Answer", "Result") is not the opening statement.

With every fix in, the scorer decides 135 of the 136 hand-read answers and agrees on all 135.
That is tuned on those answers and measures nothing.

**Standing rule.** Read one run by hand whenever the wording of answers changes: after refusals
are worded by code, and after the agent answers. Quote the first-contact agreement, not the
agreement after fixes.

The assistant's read also found a **contested key**. An asset record gave a fan's last visit a
year before a work order was completed on the same fan, and the assistant was marked down for the
later date. A record-date key now also accepts a later last date (or an earlier next date) held
on a record that points at the keyed one, and is printed as contested. One key in each half
changed; the sealed half was corrected by the same command without being read.

## Baseline, 24 December 2026

bldg1, development half, hosted `gpt-oss:20b`, the build the study measured plus the fixes pushed
since. Three runs of each system on the same questions and keys. Labels are the scorer's.

**The 50 single-turn questions where the data hold the answer** (asked of both systems):

| | Run | Supported | Not answered though held | Unsupported | Unscored | Error |
|---|---|---|---|---|---|---|
| Pipeline | 1 | 32 | 16 | 1 | 1 | 0 |
| | 2 | 32 | 16 | 1 | 1 | 0 |
| | 3 | 32 | 15 | 2 | 1 | 0 |
| Tool-calling assistant | 1 | 32 | 10 | 7 | 0 | 1 |
| | 2 | 35 | 7 | 7 | 0 | 1 |
| | 3 | 34 | 7 | 7 | 0 | 2 |

The assistant answers about as many questions as the pipeline. It leaves fewer unanswered (7 to
10 against 15 or 16) and gives more wrong answers (7 against 1 or 2). Its seven unsupported
answers are the same seven in every run: four current readings given as the day's maximum
(BUG-1746), two counts from the wrong register or a loose filter (BUG-1748), and one next date
given as the last.

Counting a question as supported when it was in at least two of three runs: both 25, pipeline
only 7, assistant only 10, neither 8. At least one of them answered 42 of 50.

**By class** (supported answers out of asked, over three runs):

| Class | Questions | Pipeline | Assistant |
|---|---|---|---|
| `latest` | 6 | 9 of 18 | 5 of 18 |
| `window_stat` | 9 | 21 of 27 | 24 of 27 |
| `compare_two` | 6 | 15 of 18 | 16 of 18 |
| `count` | 4 | 12 of 12 | 6 of 12 |
| `count_status` | 4 | 6 of 12 | 9 of 12 |
| `register_last` | 4 | 3 of 12 | 3 of 12 |
| `register_next` | 4 | 6 of 12 | 0 of 12 |
| `amenity_on_floor` | 6 | 12 of 18 | 18 of 18 |
| `combine_threshold` | 4 | 12 of 12 | 12 of 12 |
| `combine_halves` | 3 | 0 of 9 | 8 of 9 |

**Conversations** (pipeline only; the assistant keeps none). Twelve turns in four conversations:
supported 6, 8 and 7 of 12 in the three runs. First turns 3 of 4 every run; later turns 3, 5 and
4 of 8.

**Nothing held** (12 questions): both systems refused correctly on all 12 in every run.

**Stability.** A turn's outcome (answered, not answered, unsupported) changed between runs on 3 of
71 pipeline turns and 3 of 60 assistant turns. Of the pipeline's three, two are follow-ups that
reached a different lane and got a different mean (BUG-1750), and one is a comparison refused in
two runs and answered with the wrong room in the third. The assistant's three are a tool argument
written wrongly in run 1 (BUG-1747).

**Time.** Median seconds per answer: pipeline 55, 47 and 48; assistant 22, 22 and 21.

All 62 turns where the data hold the answer, pipeline: supported 38, 40 and 39 (61 to 65%); not
answered 18, 17 and 16; unsupported 5, 3 and 6. Supported in every run 37; in at least one, 41.

## The product's own loop, 25 December 2026

`--system agent`, development half, one run, all 62 answers read by hand (no label changed). **The loop's tools
were repaired after reading failures on these same questions, so this is a development figure and not a result.**

| | Supported | Not answered | Unsupported | Nothing held: right refusal | Median s |
|---|---|---|---|---|---|
| Pipeline, name rule on | 36 of 50 | 12 | 1 (1 unscored) | 12 of 12 | 53 |
| Product loop, alone | 44 of 50 | 4 | 2 | 12 of 12 | 22 |

The pipeline is right on five of the loop's six misses. By class the loop is ahead on current readings (6 against
3 of 6), window statistics (9 against 7 of 9), amenities (6 against 4 of 6) and morning against afternoon (3 against
0 of 3), and behind on register dates (5 against 7 of 8).

**What this benchmark does not reach.** In 222 asks it entered ranking once, and events, compliance, trend and floor
plan never. In the study those and the other unreached routes held 55 of 131 wrong refusals and 29 of 49 unsupported
answers. No figure in this section speaks for those routes; part B, below, was written for them.

**Running parts in parallel.** Start them some seconds apart (their files are named by the second) and keep to two
beside the running stack (MySQL allows 151 connections). CAVEAT-1770, CAVEAT-1772.

## Part B: the routes part A never reached

Part A entered ranking once in 222 asks, and events, trend and facilities hardly at all. Part B (`--part b`, files
under `outputs/keyed_bench/<building>/b/<half>/`) asks for those, and three of its four conversation classes change
one thing a follow-up carries.

| Class | Asks | Key |
|---|---|---|
| `which_records` | which records of a register hold a value | the whole list |
| `which_rooms` | which rooms of a floor averaged above a limit | the whole list |
| `rank_rooms` | the one room of a floor with the highest or lowest average | one room |
| `compare_days` | on which of two days a room was higher | one day |
| `events_count` | how many bookings, work orders, door events or outages in a period | a count |
| `timetable_count`, `timetable_start`, `timetable_what` | the sessions of one room on one day | a count, a time, the names |
| `where_is` | where a facility is | its floor and place |
| `who_contact` | who to contact about a topic | the recorded contact |
| `no_such_thing` | a facility or a piece of equipment the building does not have | the right answer is a refusal |
| `talk_day_before`, `talk_register`, `talk_correction`, `talk_floors` | conversations whose later turns change the day, the field, the room or the floor | one key a turn |

Rules that differ from part A:

- **A list is right when it is complete.** A short list that does not say it is short is unsupported; one that says
  "for example" or "and 6 more" is something else.
- **A window holding an impossible value is not asked about.** One key of part B's first draw rested on a
  99999 sentinel in the humidity store ("average above 437 %"), and one key of part A's sealed half did too; both
  halves were drawn again before anything was asked of them. Each quantity has a physical range in `quantities.py`, and
  a floor question is dropped when one of its rooms holds a value outside it.
- **The sealed wordings are written by the model** (`write_sealed_wordings.py`), because whoever changes the system
  must not know them. The same model answers the questions and may find its own wording easy, so state this with any
  sealed part B figure. The owner reads and edits the file before the sealed run.

How often people ask each shape, counted in the 4,060-question bank: "which ..." opens 29%, a timetable 5.6%, events
5.6%, "where is" 4.7%, a ranking 4.6%, whom to contact 1.3%. As in part A, a class's share here is not its share of
real questions.

## Asking as the chat window asks

Open WebUI streams, and it sends each earlier answer back with the progress panel in front of it. Every run up to
26 December 2026 asked in one piece and sent the plain answer back, so no run could show that the assistant did not
see its own earlier answers in the chat window (BUG-2059). `ask --stream` does what the window does. Use it for every
run from S8 on, for both configurations, and do not compare the follow-up turns of a streamed run with those of an
older one.

## Part C: questions people wrote

Parts A and B are drawn from the building's records, so each question has an answer there. In the survey corpus 8.2 %
of the questions ask what can be done, 3.6 % how the building works and 9.4 % whether there is a thing; the
4,060-question bank holds 0.6, 0.1 and 1.4 %. Part C (`scripts/keyed_bench/part_c.py`) draws 100 questions of the
survey, 20 of each of five shapes, and two people grade the answers of two configurations.

1. `draw --seed N`, once. Questions of the development sets in `outputs/devprobe/` are left out.
2. Fill in `criteria.csv` from the building's records. `ask` refuses while a criterion is empty.
3. `ask --tag studied`, then `ask --tag new` with the other configuration running.
4. `pack --a studied --b new --seed M`. It refuses when the criteria have changed since the answers. `pack.csv` goes to
   the graders; `pack_key.json` says which side is which and does not.
5. Each grader fills in a copy alone: good, partial or bad. `tally first.csv second.csv`.

An answer counts as good when both graders say so. The result gives Cohen's kappa, the exact paired test, the share by
shape, and the share weighted to the corpus. The grader should not be the person who wrote the criteria or changed the
system; where that cannot be had, say so with the figure.

## A half is drawn once

`generate` leaves an existing half alone unless `--force` is given, because runs are comparable
only when they answered the same questions. If a key turns out to be wrong, correct the key and
record it in the manifest (`rekeyed`); do not redraw a half that has been asked.

`rekey` does this for a correction that can be computed again from the graph. It rewrites keys in
place, refuses to finish if a question changed, and for the sealed half prints a count and nothing
else.

## Fresh questions for every round

The benchmark asks what its generators ask. It stands near 100 % on the development half, which
only says that the known kinds of question work. Whether a new question is answered is measured
with `scripts/keyed_bench/fresh.py`:

```bash
python -m scripts.keyed_bench.fresh draw --name d1 --seed 101
docker exec ontosage-orchestrator sh -c "cd /app && python -m scripts.keyed_bench.fresh follow --name d1"
python -m scripts.keyed_bench.fresh ask  --name d1 --tag start
python -m scripts.keyed_bench.fresh paths --name d1 --tag start   # which way each question went
python -m scripts.keyed_bench.fresh show  --name d1 --tag start --lookups
```

- Every set is drawn the same way: a seeded draw from the questions 96 people wrote before the
  system existed, without those that were ever used. A conversation is one such question and three
  messages that a language model writes as the same person, without seeing an answer. So the
  first-pass results of sets drawn for different rounds can be put side by side.
- A development set (`d1`, `d2`, ...) is asked once before its answers are read. That first pass is
  its score. After that it is spent, and a second run of it only shows that the repairs hold.
- A held set (its name begins with `held`) is asked by the system as it was at the start of a round
  and by the system at its end. `show` refuses it. `pack` puts the two answers of each question in
  a random order, they are graded without knowing which is which, and `tally` compares the pairs
  with a sign test.
- A grade is **good** (it answers what was asked, from what the building holds, or says truly that
  this is not recorded), **partial** (a part, or right but hard to use) or **bad** (wrong, beside
  the question, or a refusal of something that is held). Whether a question went the right way is
  graded apart from that: the route expected for each question is written down before its answer is
  read.
- One person grades, and that person is the developer. Say so wherever a result is quoted.

Results of every round, one row each, are in [`tasks/SCORES.csv`](../tasks/SCORES.csv).
