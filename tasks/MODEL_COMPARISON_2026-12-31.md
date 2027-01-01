# A second language model beside gpt-oss:20b (31 December 2026)

Step 1 of [PLAN_2026-12-31_PRODUCTION.md](PLAN_2026-12-31_PRODUCTION.md). The question: does a
newer open model that we can host ourselves answer OntoSage's users better than `gpt-oss:20b`?

## The rule, written before any answer was seen

**Same for every model.** The same OntoSage code and settings, the same building (1), one Ollama
version (0.40.26), the same kind of card (RTX 4090, 24 GB) in the same machine, a context of
32,768 tokens. `gpt-oss:20b` is asked again on this card; its earlier scores are not reused.

1. **Does it fit and can it call tools?** The model and its context lie wholly on the card, with at
   least two requests at once. It accepts the effort levels OntoSage sends. Ten questions with one
   right tool call each are a smoke test, not a score.
2. **Does it break what works?** The development half of the keyed benchmark (131 turns, scored by
   script). `gpt-oss:20b` is near the ceiling there because the system was tuned on it, so this can
   only rule a model out: more than 4 turns fewer than `gpt-oss:20b` needs a reason, or it is out.
3. **Is it better on questions nobody has seen?** The set `held4`: 60 single questions and 12
   conversations of 4 turns, 108 turns, drawn by seed from the survey's unused questions. The two
   answers to a turn are put side by side in a random order and graded good, partly or bad without
   knowing which model wrote which.

**The challenger wins** if it has more good answers with an exact paired p below 0.05, and not more
bad ones. With 108 turns only a gap of about 13 points or more can show. A smaller gap is reported
as no difference found. Speed is reported beside it and does not decide unless the median answer
takes more than twice as long.

**More than one challenger.** Every model that passes steps 1 and 2 is graded in one sitting: all
answers to a turn side by side, their order drawn at random for each conversation. Each challenger
is compared with `gpt-oss:20b`, and the p values are corrected for the number of challengers (Holm).
Where the answers to a turn disagree on a fact, the fact is looked up in the building's own data
before grading. (Added at 13:40, before any answer of any model had been read.)

**The laptop's heat.** OntoSage itself runs on the laptop, whose processor slows to about a fifth of
its speed when hot. So the seconds of these runs are not a comparison of the models; speed is
measured apart, on a few questions with the models taking turns. An answer lost to the loop's
140 s limit is asked again, for any model. `gpt-oss:20b` lost none (longest turn of `held4`: 85 s).
(Added at 14:55, before any answer had been read.)

**A void run.** The first run of `qwen3.8:27b` (14:37 to 15:56) does not count and is asked again in
full. OntoSage asks the model's server "are you there?" and waits 5 s. The gateway in front of the
model put that check in the same queue as the answers, and a 24 GB card has room for only two answers
of this model at once. With both being written the check timed out, OntoSage took the server for dead
and refused questions for 20 s: 51 times in that run. It was reproduced with two long answers (three
checks of three timed out) and is gone since the check no longer queues (12 of 12 answered, at most
0.15 s). The benchmark scores of the void run were seen, 118 of 131, with most of the misses marked
`provider_failed`; its `held4` answers were not read. The runs of `gpt-oss:20b` have no answer marked
that way. (Added at 16:02.)

**What this cannot show.** The grader is one person who also changes the system. The prompts, the
time limits and the token limit of the loop were tuned on `gpt-oss:20b`, so a challenger starts at
a disadvantage. One building, closed for the holiday, with generated readings.

## Results

### 1. Fit and tool calls (RTX 4090, 24 GB, context 32,768)

| Model | Card memory in use | Requests at once | Reads | Writes | Four requests together | Right first tool call, of 10 |
|---|---|---|---|---|---|---|
| `gpt-oss:20b` | 13 GB | 4 | about 15,000 tokens/s | 188 tokens/s | 5.1 s | 7 to 8 |
| `qwen3.8:27b` | 21.9 GB | 2 | 2,600 | 105 to 140 | 16.9 s | 8 |
| `inkling-2-mini` (26B) | 21.9 GB | 2 | 4,300 | 175 to 214 | 10.4 to 12.1 s | 6 |
| `muse-glimmer-1.5:30b` | 20.1 GB | 2 | 3,450 | 162 | 11.9 s | 6 |

Most of the missed first calls looked the place up first, which does no harm.

### 2. The keyed benchmark (development half, scored by script)

| Model | Right, data held (131) | Right refusals, nothing held (15) | Invented |
|---|---|---|---|
| `gpt-oss:20b` | 128 | 15 | 0 |
| `qwen3.8:27b` | 130 | 15 | 0 |
| `muse-glimmer-1.5:30b` | 131 | 13, one unclear | 1 |
| `inkling-2-mini` | 129 | 14 | 1 |

No model is ruled out here.

### 3. Unseen questions (`held4`, 108 turns, four answers side by side)

| Model | Good | Partly | Bad | Good, single questions (60) | Good, conversation turns (48) |
|---|---|---|---|---|---|
| `gpt-oss:20b` | 41 (38 %) | 47 | 20 | 22 | 19 |
| `qwen3.8:27b` | 86 (80 %) | 14 | 8 | 49 | 37 |
| `inkling-2-mini` | 76 (70 %) | 21 | 11 | 41 | 35 |
| `muse-glimmer-1.5:30b` | 66 (61 %) | 12 | 30 | 38 | 28 |

| Pair | Good only with the first / the second | Exact p (Holm) | Bad only with the first / the second | Exact p |
|---|---|---|---|---|
| Qwen, `gpt-oss:20b` | 50 / 5 | < 0.0001 | 5 / 17 | 0.017 |
| Inkling, `gpt-oss:20b` | 42 / 7 | < 0.0001 | 6 / 15 | 0.078 |
| Muse, `gpt-oss:20b` | 34 / 9 | 0.0002 | 22 / 12 | 0.12 |
| Qwen, Inkling | 20 / 10 | 0.099 | | |
| Qwen, Muse | 29 / 9 | 0.0017 | | |

By the rule above Qwen and Inkling pass. Muse has more good answers than `gpt-oss:20b` but also more bad ones, so it does
not. Nineteen of its 30 bad answers are one fault: a remark about what it will do next, shown as the answer (BUG-2756).
Without those 19 turns it has 66 good of 89 (74 %), still below Qwen.

**Who gave the answer matters.** OntoSage uses the tool loop's answer in most turns and a fixed route in the rest.

| Model | Loop's answer used: good, bad | Fixed route: good, bad |
|---|---|---|
| `gpt-oss:20b` | 36 and 17 of 96 | 5 and 3 of 12 |
| `qwen3.8:27b` | 82 and 2 of 94 | 4 and 6 of 14 |
| `inkling-2-mini` | 71 and 3 of 90 | 5 and 8 of 18 |
| `muse-glimmer-1.5:30b` | 60 and 24 of 92 | 6 and 6 of 16 |

With Qwen six of the eight bad answers come from the fixed routes (BUG-2755). The turns differ between the two columns, so
this is a sign and not a test.

### 4. The control asked again, and a second grading

The first run of `gpt-oss:20b` was made on a hot laptop (81 to 89 °C), and its 38 % was lower than the 56 to 76 % of earlier
unseen sets. So it was asked again on the cool laptop (57 to 58 °C), and its two runs and Qwen's answers were graded once
more, side by side, in a new random order.

| Second grading | Good | Partly | Bad |
|---|---|---|---|
| `gpt-oss:20b`, first run (hot) | 52 (48 %) | 40 | 16 |
| `gpt-oss:20b`, second run (cool) | 56 (52 %) | 38 | 14 |
| `qwen3.8:27b` | 89 (82 %) | 12 | 7 |

- Heat does not explain the gap: 14 turns good only in the cool run, 10 only in the hot one, p = 0.54.
- The first grading was too hard on `gpt-oss:20b`: the same answers went from 41 to 52 good. The grader gave the same grade
  both times in 83 of 108 turns (kappa 0.63); for Qwen in 102 of 108 (kappa 0.83).
- Qwen against the cool run: 41 good only with Qwen, 8 only with `gpt-oss:20b`, p < 0.0001. Bad answers: 4 against 11,
  p = 0.12, so "fewer bad answers" is not shown here.
- Through the tool loop Qwen has 85 good and 2 bad of 94; through the fixed routes 4 good and 5 bad of 14.
- More lookups are not the reason. With two or three lookups in a turn Qwen has 33 good of 37, `gpt-oss:20b` 20 of 39.

**The size to quote is the smaller one: about 30 points (52 % to 82 %).**

### 5. Speed, one person asking, cool laptop

| | `gpt-oss:20b` | `qwen3.8:27b` | `inkling-2-mini` |
|---|---|---|---|
| 24 benchmark questions, twice: median of the mean seconds | 4.0 | 6.9 | 5.7 |
| the same: 90 % within | 8.6 | 15.1 | 15.6 |
| 12 open questions, twice: medians | 5.3 and 4.3 | 29.1 and 19.3 | not measured |
| the same: inside 20 s | 20 of 24 | 12 of 24 | not measured |
| `held4` as first run, two askers: median | 16.9 (hot) | 24.7 | 33.8 |

On open questions Qwen takes about four times as long, which is beyond the "twice as long" of the rule. So the rule alone
does not make Qwen the winner; it leaves a choice between better answers and shorter waits. The time goes into writing: two
or three model calls a question, each 300 to 750 tokens in the log lines read. Setting `AGENT_REASONING_EFFORT=low` gave medians of 18.7 and 17.0 s
and 15 of 24 inside 20 s; what it does to the answers is not measured. `gpt-oss:20b` was timed after the two others in
the benchmark questions and in turns with Qwen in the open ones.

## Recommendation

**Use `qwen3.8:27b` for OntoSage, and keep `gpt-oss:20b` as the reserve.** Wrong and half answers are what holds the system
back, and the last two rounds of changes to the code showed no gain on unseen questions. The wait is the price, and the
lookups are shown while they run.

| | For | Against |
|---|---|---|
| **`qwen3.8:27b`** | most good answers (82 %); 2 bad of 94 through the loop; no invented figure on the benchmark; follow-up questions 39 of 48 good against 28 | about four times the wait on open questions; two requests at once on a 24 GB card instead of four; needs a card of its own |
| `inkling-2-mini` | 70 % good, not shown to be worse than Qwen (p 0.099); writes fastest of the three new ones | one invented figure; most model calls a turn (3.7), so not faster in practice; same memory as Qwen |
| `muse-glimmer-1.5:30b` | 131 of 131 on the benchmark | 30 bad of 108; stops at "I'll check"; one invented figure |
| `gpt-oss:20b` | fastest; 13 GB; four at once; all refusals right | about half of its answers to unseen questions are good |

**Not enough for many people at once.** One 24 GB card writes two Qwen answers at a time. The bar in the plan (95 % inside
20 s with 50 people asking) needs more or larger cards, and a load test.

## What to hold against this comparison

- The grader is the developer, and the blinding was not complete. The first pack was read for ten questions before clock times
  and typography were masked, and Qwen's style can be recognised by its length and closing offers. A second person should grade
  a sample before the figures go into the article.
- Muse and Inkling were graded once only, in the harsher sitting.
- Benchmark questions were tuned on; `held4` is now seen and may not be used again as unseen.
- One building, closed for the holiday, with generated readings.
- One conversation met alerts left by an earlier run (CAVEAT-2757); its two turns were graded equal for all models.

## Afterwards (31 December, evening)

`qwen3.8:27b` is the model of every building's settings since then, and `gpt-oss:20b` is saved beside it
and stands in. Both are changed on the console's **AI & Models** page. How a model is served, reached and
chosen is in [docs/MODELS.md](../docs/MODELS.md). The one restart that changes them took 48 and 81 seconds.
