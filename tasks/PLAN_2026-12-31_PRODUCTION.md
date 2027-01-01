# Plan, 31 December 2026: from a working research system to one a building can rely on

**Status, 1 January 2027: P1 is done, the first part of P2 is done, nothing else is started** (section 0). It follows
[`PLAN_2026-12-24_CONVERSATION_AND_PORTABILITY.md`](./PLAN_2026-12-24_CONVERSATION_AND_PORTABILITY.md), whose record
(section 0a) and scores ([`SCORES.csv`](./SCORES.csv)) are the evidence used here. Sizes are relative (S, M, L); the
owner places the dates.

## 0. Where it stands

| Step | State |
|---|---|
| P1, the ceiling | Done with four models and one grader: `qwen3.8:27b` 82 % good against 52 % for `gpt-oss:20b` on 108 unseen turns. It is the standard model now, and `gpt-oss:20b` stands in. Not done: the second grader, and the arm without the present notes and patterns. [MODEL_COMPARISON_2026-12-31.md](MODEL_COMPARISON_2026-12-31.md) |
| P2, one engine | First part done: with `ONE_ENGINE_ENABLED` every question goes to the tool loop first. No harm found, and no gain shown (77 and 83 good of 88, p = 0.11). Not done: fewer lookups, words as data, and the removal of the older route, which still stands behind the loop. [ONE_ENGINE_2027-01-01.md](ONE_ENGINE_2027-01-01.md) |
| P3 to P7 | Not started |

Sections 1 to 7 are the plan as it was proposed on 31 December. Point 1 of section 1 has been borne out: the model was
the larger part of the ceiling.

## 1. The short version

The design is right and mostly built: one agent that calls lookups over a building's own model, readings and records.
Four things stand between it and production, in this order:

1. **The model is probably the ceiling.** Only `gpt-oss:20b` has ever answered with this design. Test a stronger one
   before building anything else.
2. **Two systems run side by side.** The new agent gives nine answers in ten; the older route behind it is about 53,000
   lines. Retire it.
3. **It cannot connect to a real building management system.** It reads databases, files and REST feeds.
4. **It has never carried load, outside sign-in or an outside attacker.** It answers four questions at once, in one
   process.

## 2. What was measured

| Finding | Evidence |
|---|---|
| Quality on unseen questions has stopped rising | Share graded good, all unseen sets by day: 46 % (26 Dec), 59 %, 63 %, 64 %, 62 % (31 Dec). The sets differ, so only the direction counts. The last two blind comparisons show no gain (59 against 53 of 88; 28 against 32 of 50) |
| Seen questions say nothing about unseen ones | Development benchmark 128 of 131; unseen questions about 60 % |
| The right source is usually found, then told badly | Set `d3`: of 35 weak turns, 4 took a wrong lane, about 9 read a wrong source, about 21 held the right record and told it badly. Set `d4`: right source in 68 of 80, good answer in 46 |
| The agent does nearly all the work | Last two unseen sets: 124 of 138 answers came from it. Of the other 14, one came from the older data route; the rest were refusals of control, reports, alerts, a floor plan, small talk and questions back |
| Phrase rules have come back | The agent package is 40,340 lines in 78 files with 1,251 pattern-matching calls, one week after it was begun |
| One process, four questions at a time | `HOSTED_PIPELINE_CONCURRENCY` is 4; one web worker; about 40 caches held inside the process. No load test exists |
| No connector for building systems | Database adapters, a REST poller and a CSV drop. No BACnet, Haystack, MQTT, Modbus or OPC UA. Control is simulated |
| Security is that of a trial | Open sign-up, no single sign-on, no TLS in the stack, passwords in `.env`, three images without a fixed version |
| Running it is hard to watch | Token use is written to a log line only; no trace that follows one question through every step; no database migrations |

Limits of this evidence: one grader, who is the developer; one real building, on generated recent data.

## 3. The design to aim for

```
 people:  chat · phone · voice · Teams/email         other software:  MCP
                     │                                      │
             sign-in (SSO) · roles · rate limits · audit
                     │
   ┌─ turn engine ───────────────────────────────────────────────────────┐
   │ 1 gate      policy, privacy, control and reports: code decides       │
   │ 2 context   typed focus · last turns · facts the person stated       │
   │ 3 agent     one model, about 12 lookups, plans and calls them        │
   │ 4 result    typed: value, unit, place, period, source, what is absent│
   │ 5 check     every figure and name in the draft is bound to a result  │
   │ 6 wording   from the checked result, for this reader                 │
   └──────────────────────────────────────────────────────────────────────┘
                     │ one tool server, used by the agent and by MCP
   building catalogue: what is held, where, for which period, who may see it
        │                    │                      │                │
   semantic model       readings store        registers, events   documents
   (Brick, 223P)        (any adapter)          (records)          (search)
        └──────────── edge gateway: BACnet · Haystack · MQTT · REST · files
   beside it all: traces, quality monitor, evaluation, backups, releases
```

| Part | Now | Change |
|---|---|---|
| Agent loop, typed focus, lookups, registers, catalogue | built | keep; 26 lookups become about 12 that combine |
| Figure check | built, records what it finds | make it decide: an unbound figure is not shown |
| Words people use | pattern-matching calls, English only | data: names and aliases in the building's model, found by meaning, in any language |
| Older route (classifier, 82 rules, query writers, deliberation) | runs behind the agent | retire, keeping the parts the lookups call |
| Memory | last turns, summary, alerts, usual place | add stated facts a person can see and delete; no stored readings |
| Proactive help | alerts in the chat | deliver by email and Teams; a daily summary for the manager |
| Orchestration library | LangGraph 0.2.55 for a graph that is now almost one step | drop or upgrade it when the older route goes, not before |

## 4. The work, in order

**P1. Find the ceiling (S). Decides everything after it.** One fresh set, four arms, blind: `gpt-oss:20b` and a stronger
model, each with all present notes and patterns and with none of them. Two graders, one of them not the developer.
*Done when* we know which part of the 40 % a model fixes and how many patterns a better model makes needless. If the
stronger model adds less than 10 points, the fault is in the lookups' results and P2 changes accordingly.

**P2. One engine (L).** Typed results, enforced figure check, wording from the result, about 12 lookups, words as
data. Then retire the older route piece by piece; each removal passes the gate, the benchmark and a fresh set.
*Done when* no answer comes from the older route, `_orchestrator.py` and `main.py` are split, and nothing in the engine
matches English phrases to choose a lookup.

**P3. Any building's systems (L).** An edge gateway, read-only: BACnet/IP and Haystack first, then MQTT. A point list from
a building management system is mapped to Brick by the model with a confidence, and a person accepts or corrects each
line in the console. A nightly check says which sensors went silent and which names no longer fit.
*Done when* a building that nobody here made goes from its point list to a first right answer in the console, and
two outside buildings have been run.

**P4. Safe to open (M).** Single sign-on, sign-up closed, TLS, a secrets store, fixed image versions, retention
periods, a person's data exported and deleted on request, a privacy assessment for occupancy data. Text from
documents and registers marked as untrusted, with an attack set in the tests. An outside security test.
*Done when* the outside test has no high finding open.

**P5. Fit to run (M).** State out of the process and into Redis, several workers, a queue; a trace per question (OpenTelemetry),
with tokens, seconds and cost; database migrations; a restore practised, not only a backup; releases with a version
and an upgrade path.
*Done when* 50 people can ask at once with 95 % of answers inside 20 s, and a release is rolled back in one step.

**P6. Learn from use (M).** Thumbs up and down with a reason, the unanswered list that exists, a weekly sample graded by a
person, and a new unseen set for each release. A release that is worse is not shipped.

**P7. More reach (after P1 to P5).** Voice, languages other than English, a phone view, and control: only with approval by a
named person, limits per point, and a log.

### The bar for "production"

| | On 31 December | On 1 January | To reach |
|---|---|---|---|
| Good answers to unseen questions, two graders | about 60 %, one grader | 81 to 94 % on three sets, one grader | 85 % |
| Wrong or misleading answers | 7 % and 16 % in the last two sets | 4 to 7 % on the same three sets | under 3 % |
| Answers inside 20 s | over 90 %, asked one at a time | 68 to 75 % on the last two sets, asked one at a time | 95 %, with 50 people asking |
| Real buildings run | 1 | 1 | 3 |
| Time to a first answer in a new building | shown on synthetic ones only | the same | one working day, by its own manager |

The figures on the right are proposals for the owner to set.

## 5. Not recommended

- **Several agents under a supervisor.** The agent already finds the right source in about 85 % of turns; more agents add
  cost and delay and do not mend wording.
- **More phrase rules, or another round of mending question by question.** Two blind sets say it no longer pays.
- **Changing framework for its own sake.** Nothing measured points at it.
- **Fine-tuning before P1.** A tuned small model would hide which part is weak.
- **A memory of past answers.** A stored reading is a stale reading.
- **Control of equipment before P4.**

## 6. The article

The study measured the frozen build and is reported as that. P1, one fresh blind set and the sealed run (S8 of the
earlier plan) are the evidence for the revised system. P3 to P7 are not needed for the article and should not
hold it up.

## 7. Decisions for the owner

1. **Which stronger model, and where?** The gateway offers `gpt-oss:20b` alone, and the laptop's 16 GB does not hold the
   next size with room to work. Recommended: ask the gateway's host for one larger open model; until then use a
   commercial model for P1 only, on questions about generated data.
2. **A second grader** for P1, who has not worked on the system.
3. **A second real building** for P3, even with a point list and one month of exported readings only.
