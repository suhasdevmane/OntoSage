# Plan, 24 December 2026 (v3, revised 25 December): one conversational agent over a building's data, measured on three buildings

**Status, 31 December: W0, W6 and S1 are done; S3 and S5 are built and measured on the three buildings; charts and
files (S6) and the console half of S7 are built. Section 0a is the record and the table in section 6 says what is owed.** Direction agreed by the
owner on 24 December; order of work revised on 25 December after a review (section 0d). The evidence in sections 1 to 4
is v2's and still stands; sections 5 and 6 are the revised plan. Every new part is behind a flag that is off in the
code and on in the three buildings' settings. Effort is in working days; the owner places the dates.

Scope: the system. The documentation site and the article follow; section 8 says what this hands to them.

---

## 0. Decisions recorded (owner, 24 December)

| | Decision |
|---|---|
| IMWUT | The article was returned for length, not content: under 10,000 words, not counting tables, figures and appendices. Resubmission 1 February 2027. |
| Direction | The hybrid of v1 is agreed and extended: the end state is one conversational agent that owns the turn, with tool calling, persistent memory and a managed context. |
| Buildings | bldg1 (Abacws, real), bldg2 and bldg3 (synthetic). No outside building. bldg4 stays a test fixture. |
| Budget | 20 working days on the system, then 5 on the article. Overnight autonomous sessions are available. |

---

## 0a. Progress

| Date | What |
|---|---|
| 24 Dec | **W6 done.** `CLAUDE.md` cut from 24,258 to 6,596 words; the dated history is kept word for word in `docs/history/CLAUDE_STATE_HISTORY_2026-09_to_2026-11.md`. |
| 24 Dec | **W0 built.** `scripts/keyed_bench/` (generate, ask, score), `docs/KEYED_BENCH.md`, 46 unit tests. Both halves drawn for bldg1: 66 instances and 74 asks each, identical on regeneration. Sealed half unread. |
| 24 Dec | **W0 baseline started** on the development half: three runs each of the pipeline and the tool-calling assistant, one after another. |
| 24 Dec | **Pipeline, run 1, all 74 answers read by hand.** Data held (62 turns): supported 39 (63%), not answered though held 18 (29%: 15 refused, 3 something else), unsupported 5 (8%). Nothing held (12 turns): 12 correct refusals. Median 55 s, 90th percentile 109 s. Weakest classes: register dates 3 of 8, morning against afternoon 0 of 3, follow-up turns after the first 3 of 8, current readings 3 of 6. |
| 24 Dec | **The read corrected the apparatus.** One wrong key (a record count: 17 where the building holds 25; the system had been right) and five scorer faults. Scorer against the hand read: 61 of 66 decided as first written; 71 of 71 after the fixes, which is tuned on that read. The unseen check is the assistant's run 1. Sealed half redrawn with the corrected generator before any fix to the system. 54 unit tests. |
| 24 Dec | **Six baseline runs done and scored** (three per system, no failed run). On the 50 single-turn questions where the data hold the answer: pipeline supported 32, 32, 32; assistant 32, 35, 34. Not answered: pipeline 16, 16, 15; assistant 10, 7, 7. Unsupported: pipeline 1, 1, 2; assistant 7, 7, 7. At least one of them answers 42 of 50. Nothing held: 12 of 12 correct refusals, both, every run. Outcome changed between runs on 3 of 71 pipeline turns and 3 of 60 assistant turns. Median 47 to 55 s against 21 to 22 s. Full tables in `docs/KEYED_BENCH.md`. |
| 24 Dec | **Scorer on wording it had not seen: 51 of 58 (88%).** The assistant's run 1 was read by hand before scoring. One of the seven errors called a wrong date supported. A second look at 35 answers of runs 2 and 3 found 4 more errors, three in threshold answers. All fixed, 85 unit tests. One more unsound key (two registers disagree on a date), corrected in both halves in place; no question changed, sealed half unread. |
| 24 Dec | **W0 finished**, except the owner's read of the sealed phrasings. Tracker rows BUG-1746 to NOTE-1752. |
| 24 Dec | **Name rule** (`RECORD_LABEL_SELECTS_REGISTER`, off): single-turn supported 37 and 36 of 50 in two runs against 32, 32, 32. Record dates 7 of 8 against 3 of 8. Reach 7 of 4,060 bank questions. |
| 24 Dec | **Built, off by default:** the answer kind (record-only, no flag), the second attempt with its own tools (`SECOND_ATTEMPT_ENABLED`), two clock windows on one day (`COMPARISON_CLOCK_WINDOWS_ENABLED`; no bank question has that shape). |
| 25 Dec | **Review** (section 0d). The product's tool loop alone: 44 of 50 supported, 2 unsupported, 12 of 12 right refusals, 22 s, one run, tuned on these questions. The second attempt's trigger and acceptance rule are not fit as built. The new lookups fail on bldg2 and bldg3 until a room and its zone are read as one place. |
| 25 Dec | **S1 done except its three runs.** The faults of 0d.6 are fixed with tests (BUG-1753 to BUG-1797), the loop reads three modelling styles, and the zones of the two synthetic buildings are on their stated floors. One database pool per server. |
| 25 Dec | **S2: part B drawn** (54 instances, 72 asks per half). Loop alone, first run on it: 59 of 69 supported on the hosted model, 62 of 69 on the same model run locally. |
| 25 Dec | **S5: loop first, through the live endpoint, development halves, one run (mixed code versions).** Part A: supported 59 of 62, 12 of 12 right refusals. Part B: 59 of 69, 1 of 3. Median 26 to 27 s. Its misses gave BUG-1798 to BUG-1813, each a general fault and each fixed. |
| 25 Dec | **S5: time.** The hosted gateway makes about 28 tokens a second in all, so the classifier beside the loop made each of the loop's calls two to three times slower. With `AGENT_FIRST_NO_WAIT` the loop runs alone first and the question is classified only if it must be. |
| 25 Dec | **S5: loop first and alone, both development halves, one run, same model run locally.** Part A: supported 61 of 62, 1 unsupported, 12 of 12 right refusals, median 11.7 s. Part B: 69 of 69, 3 of 3, median 14.3 s. The system was changed on these questions, so this shows that the faults found are gone and nothing about questions it has not seen. |
| 25 Dec | **S5: where the slow turns came from.** Housekeeping inside the server, not the model: the anomaly sweep held the interpreter for minutes each hour, a 220 MB backup was rewritten every ten minutes, and the building's map was read again every quarter of an hour unchanged (BUG-1814 to BUG-1825). All of it is in the studied configuration too. |
| 25 Dec | **The switched-off configuration on part B, same day, same local model:** 32 of 69 supported, 17 wrong refusals, 8 unsupported, 7 something else, 5 not decided by the scorer, 3 of 3 right refusals, median 53.7 s. Tuned-on questions for the loop, so the size of the difference says nothing about unseen ones. |
| 25 Dec | **S5: 28 conversations held through the live endpoint** (people of eight roles, two to six turns each), read by hand. They found what single questions do not: BUG-1828 to BUG-1862. The largest were lookups that refused what the building holds (electricity metered per floor, 73 points placed by relations the map did not read), a floor's temperature taken from its supply air, and replies to a question back that went to another lane. |
| 25 Dec | **S5: speed.** Two efforts for the loop (low for its first call only), first lookups known from the shape of a question, and a 140 s limit. Part B on the hosted model: 65 of 69 supported, 1 unsupported, 3 of 3 right refusals, median 8.7 s (one run, tuned-on). |
| 25 Dec | **S5: ten questions about the day itself found a P1.** The building was closed from 24 December and five of ten answers said or implied it was open (BUG-1958). A benchmark drawn from fixed records could not show it. |
| 26 Dec | **S5: forty everyday questions, new, read by hand.** About 24 were good on first asking. The rest gave BUG-1961 to BUG-1976 and three lookups the loop lacked: what is due, what changed, what is measured. The weak ones asked again after the fixes: 15 of 16 good (tuned-on). First-pass share on unseen plain questions is therefore about 60 %, well below the 94 to 100 % of the development halves. |
| 26 Dec | **S5: four more sets of forty everyday questions, each new, read by hand by the developer.** Good on first asking: A 24 of 40, B 20, C about 14, D 24. The benchmark stood at 94 to 100 % on the same days. The benchmark draws from records that hold the answer; people ask what the assistant can do, how the building works and what a figure means. BUG-1977 to BUG-2050. |
| 26 Dec | **S5: the benchmark after the everyday fixes** (`s0026`, one run, tuned-on questions): part B 68 of 69 supported and 3 of 3 right refusals, median 9.4 s; part A 61 of 62 and 12 of 12, median 9.1 s. |
| 26 Dec | **S5: 40 questions from the pre-development survey, unseen, three configurations, one run each, graded by the developer, not blind.** Worked examples and search by meaning: 19 good, 11 partial, 10 bad. Examples alone: 14, 11, 15. Search alone: 16, 11, 13. Three in forty does not decide; see the next set. Their causes gave BUG-2051 to BUG-2074. |
| 26 Dec | **S5: the chat window is not what the probes asked** (BUG-2059). It streams and sends each earlier answer back with the progress panel in front, so in 314 of 413 stored answers of real chats the assistant read the panel in place of its own last answer. The studied build had this too: its classifier read the first 200 characters of each earlier answer, of which the panel took about 160. The benchmark and the conversations now have `--stream`. |
| 26 Dec | **S8 prepared.** Part C (`scripts/keyed_bench/part_c.py`): 100 unseen survey questions in five shapes, criteria written before anything is asked, two graders who cannot see which system answered. Not drawn. |
| 26 Dec | **One sealed Gate A question is spent** (CAVEAT-2069): a random draw of survey questions contained it. If Gate A is run, say 115 questions and not 116. |
| 26 Dec | **S5: 50 more survey questions, unseen, two settings, the answers shuffled and the setting hidden from the grader (the developer).** Search by meaning alone: 29 good, 13 partial, 8 bad, median 18.7 s. With the worked examples: 29, 12, 9, median 19.7 s (exact p = 1.0). The examples stay off. The causes of the misses gave BUG-2075 to BUG-2083. |
| 26 Dec | **S5: three sets of conversations nobody had prepared for** (8 to 10 people each, 3 to 5 turns, streamed as the chat window does), graded by the developer turn by turn. Good, partial, bad: 15, 5, 12 of 32; 18, 8, 14 of 40; 14, 8, 18 of 40. Under half of the turns are good, against about 58 % of single questions and 94 to 100 % of the benchmark. Most bad turns are short follow-ups. BUG-2084 to BUG-2127, and BUG-2129 to BUG-2135. |
| 26 Dec | **S5: a follow-up is said in full before anything is looked up** (`AGENT_FOLLOW_UPS_IN_FULL`). The third set held again after its fixes: 15 good, 16 partial, 9 bad. The bad answers are halved and the good ones are as many as before; tuned on this set. |
| 26 Dec | **S5: the draft read beside the question** (`AGENT_REREADS_ITS_ANSWER`, off by default). On 179 graded answers the model objected to 18 of 27 bad ones and 12 of 65 good ones that it is asked about, median 3.3 s. |
| 26 Dec | **S5: a fourth set of conversations, unseen, asked with and without that step, answers shuffled and the setting hidden from the grader (the developer).** Good, partial, bad of 40 turns: without 18, 11, 11; with 21, 8, 11. The step asked for another look in 2 turns, and neither is among those that came out better, so the difference is not its work. It stays off. |
| 26 Dec | **S5: what the fourth set found** (BUG-2136 to BUG-2145). Questions that ask for advice went past the lookups to a lane that read up to 28,000 rows into one model call; a register's note beside a row was never read; rows marked defective were in no answer about what is wrong; PM2.5 by floor was read from PM1 sensors; the energy of one month was answered with the bill of another. |
| 26 Dec | **S5: a fifth set of conversations, unseen, first pass, graded by the developer.** 18 good, 12 partial, 10 bad of 40 turns. The five sets stand at 47, 45, 35, 45 and 45 % good, so mending causes one at a time does not raise the share on conversations nobody has seen. In one conversation a single wrong first answer cost all four turns. |
| 26 Dec | **S5: what the fifth set found** (BUG-2146 to BUG-2160). Held again after the fixes, the lift is named as out of service before the way is given, a report takes what is wrong from three turns before, and the competency is valid for 36 months and not 36 days. The second reading found two wrong answers that the first had passed over: the biggest overspend, and manuals recorded as outstanding told as held. |
| 26 Dec | **S5: a sixth set of conversations, unseen, first pass, asked twice and graded blind by the developer against criteria fixed beforehand.** With the present effort 14 good, 11 partial, 15 bad of 40 turns (35 %), median 31 s. With high reasoning effort 13, 7 and 20, median 73 s. High effort is dropped. The six sets stand at 47, 45, 35, 45, 45 and 35 % good. |
| 26 Dec | **S5: what the sixth set found** (BUG-2161 to CAVEAT-2169). Document sections are searched, the closure is said only where it bears, tags name units, a log can be asked for a kind of room, and what is usual is read past a gap. Checked by tests and by single lookups; **the set was not asked again, so no gain is claimed**. Open: the search still misses plain questions, and lookups disagree on how many meeting rooms there are. |
| 27 Dec | **S3: buildings nobody here made.** The Brick project's published example models were read by the lookups: rooms, areas, meters, abbreviations, setpoints and US units were read in part or wrongly (BUG-2171 to BUG-2177). A reading is now taken in its sensor's own unit, ranges are converted to it, and `building.yaml` can state units and the time zone once. The documented way to add a building failed at its first command (BUG-2179); three scripts replace it (`new_building.py`, `read_back.py`, `use_building.py`), followed once from a clean export with a published model and no code change. Benchmark on the code before these changes (`s27`, one run, tuned-on questions): part A 60 of 62 and 12 of 12, part B 67 of 69 and 3 of 3. |
| 27 Dec | **S3: a wholly invented building read offline.** 11 rooms, 37 sensors, US units, New York time, made as a manager would supply it: one model file, exported readings, three documents. Its readings were loaded by the documented steps into a narrow MySQL table, a wide MySQL table and TimescaleDB; the lookups gave the true figures from all three. Not yet booted. |
| 27 Dec | **S5: two more sets of conversations, unseen, first pass, graded by the developer.** About 76 % of the turns of one and 21 of 31 (68 %) of the other were good, against 35 to 47 % for the first six sets. The sets differ in their questions, so this is a direction and no measured gain. Their causes are the tracker rows dated 27 December. |
| 27 Dec | **S5: an answer repeated from the cache.** An alert, a report or a saved preference that a second manager asked for within the hour was called done with nothing done, and a current reading could be an hour old. Both are fixed; the studied build had them. |
| 27 Dec | **S5: the benchmark after both conversation sets** (`s31`, one run, tuned-on questions, so a check that nothing moved and no evidence of a gain). Part A: 61 of 62 supported, 11 of 12 correct refusals with one unscored, median 3.2 s. Part B: 66 of 69, 3 of 3 refusals, two wrong refusals, median 4.2 s. The scorer misread one of the four misses (it says 2 of 12, which is right); the other three were faults and are mended (BUG-2241 to BUG-2243), and their questions were asked again. The regression gate found two more that the benchmark could not: a named person's whereabouts were looked for before being refused, and one answer gave a verdict in law. Both are mended. |
| 27 Dec | **S5: the regression gate, run again alone.** 47 of 51 by its own reading. The four it flags were read by hand: two known misreads (#37, #70), one honest decline in new words (#68) and one right refusal it did not know (#73, now taught to it). Reading them led to three more faults: a person whose name is on a register was looked up (BUG-2248), a right "no" was replaced by "the documents do not mention it" (BUG-2249), and "zero bookings" was said of a room booked all day, from a search that read no bookings (BUG-2250). All three are mended and were asked again. |
| 27 Dec | **Local checkpoint commit** `ea0fdb6` on `development` (303 files, all three buildings parked, unit suite and CI list green). Not pushed. |
| 27 Dec | **S3: bldg2 on the current code.** Three weeks of readings and events were added to its synthetic stores with the project's own scripts (additive only), because its publisher had been off since the summer. Benchmark drawn from its own graph and stores (`t1`, one run): part A 47 of 49 supported, 8 of 9 correct refusals with one unscored, none invented, median 3.2 s; part B 46 of 46 and 3 of 3, median 3.6 s. The two misses were one fault (BUG-2254), mended. **Unseen single questions, first pass, graded by the developer: 19 of 30 good.** The faults were of names and of words, and none was of bldg2 alone: "room 101" was not found where the model says RM101, the warmest floor came from one room, a contract that had ended was still told as running (BUG-2257 to BUG-2272). |
| 27 Dec | **S3: bldg2 again after the fixes** (`t2`, one run, tuned-on questions). Part A 49 of 49, 8 correct refusals and one unscored; part B 45 of 46, median 3.7 s. |
| 27 Dec | **S3: bldg3 on the current code.** The same three weeks of synthetic readings and events were added. First run (`u1`, re-scored after three misreadings of the scorer were mended): part A 47 of 48, part B 42 of 44, 3 of 3 refusals. After the fixes (`u2`): 48 of 48 and 44 of 44, 12 of 12 and 3 of 3 refusals, none invented, median 3.2 and 3.6 s. This is the development half. **Unseen questions, first pass, graded by the developer: about 26 of 30 single questions good, and about half of the turns of ten conversations.** Follow-ups are still the weakest part. The worst fault was in all three buildings: sensors that had stopped for weeks were not named as stopped (BUG-2273 to BUG-2288). |
| 27 Dec | **S6, first part: charts and files.** Asked for a chart or a file, the loop answers as it does any question and the program draws, or writes to a CSV, what its lookups returned (`AGENT_DRAWS`, off by default). Before, an older lane chose its own sensors: a chart after a question about electricity showed something else. Eight conversations on bldg3, the charts looked at by hand, five faults mended (BUG-2289 to BUG-2297). |
| 27 Dec | **S3: the invented building booted and asked, from its files alone.** `new_building.py`, a model, three documents and a table of exported readings; no code was changed to make it start. Two set-up faults stopped the first boot (BUG-2301: refused its own generated passwords for ever; BUG-2302: the address of a database elsewhere was ignored) and both are mended. Five rounds of unseen questions, first pass, graded by the developer against figures worked out from the exported readings: about half to 60 % good in the first, 60 to 70 % in the later ones. The faults (BUG-2303 to BUG-2351) were mostly ones that all buildings share and that Abacws had hidden: opening hours that differ by day, US units and dates, machines judged by a range meant for rooms, a meter's power read as its use, a day cut at the hour of asking, and a wording step that deleted sentences with figures. The last ten mended rules touch between 0 and 37 of the 4,060 bank questions, so more rounds on this building would teach little. |
| 27 Dec | **S5: ten conversations of unlike roles on Abacws, unseen** (46 turns, first pass, graded by the developer). 17 were good (37 %): fewer than in the two sets before, because half of the turns were follow-ups that leaned on the turn before, on a room that does not exist, on a month without records or on a contract past its end. The faults are BUG-2352 to BUG-2379: floors ranked on unlike readings, a question filed as a repair, contracts given with the subjects of others, half a week given as a week, a closure given as the answer to everything. The failed turns were asked again until they were right, which shows that the causes are mended and is no rate for new questions. |
| 27 Dec | **S5: two more sets of conversations, unseen, on the two synthetic buildings** (first pass, graded by the developer against figures read from the stores and registers). The twelfth set: about 21 of 38 turns good on bldg2 and 23 of 38 on bldg3. The thirteenth, on bldg3 after those fixes: 24 of 37. The worst faults: the people of a building given as those of one room, "is the building healthy: yes" with 56 jobs unfinished, a turn that ended without an answer after "each floor", a toilet out of use not said to a wheelchair user, and a building with a stopped power meter told to record no electricity (BUG-2380 to BUG-2418). Asked again after the fixes nearly all are right, which is no rate for new questions. |
| 27 Dec | **S3: both synthetic buildings on the evening's code** (one run each, development half, tuned-on questions). bldg3 (`u3`): part A 48 of 48, part B 44 of 44, 12 of 12 and 3 of 3 refusals, none invented, median 9.1 and 9.7 s. bldg2 (`t3`): part A 48 of 49 supported and the 49th unscored but right by hand, 9 of 9 refusals; part B 43 of 43 and 3 of 3; none invented, median 8.4 and 10.8 s. The model gateway was two to three times slower than in the morning, so these times are not comparable with `t2` and `u2`. |
| 27 Dec | **S5: three more sets of conversations, first pass, graded by the developer.** The fourteenth, unseen, on bldg2: about 18 of 37 turns good. The thirteenth on bldg2, which had been tuned on bldg3: about 28 of 37. **The fifteenth, unseen, on Abacws: about 25 of 35 (71 %)**, against 17 of 46 for the first unseen set there the same morning. The two sets are of different questions, so the difference is a sign and not a measurement. The worst faults: a contract that had ended told as paying for a breakdown today, expired contracts counted by their mark only, two meters mixed in one comparison, hours counted over a limit nobody gave, and the jobs of four other machines given as the lift's history (BUG-2421 to BUG-2450). Asked again after the fixes the failed turns are right, which is no rate for new questions. |
| 27 Dec | **S5: the regression gate on the evening's code, on Abacws.** 48 of 51 as recorded; the three flagged were read. Two are known misreadings by the gate (a question about an earlier answer asked with no earlier answer, and a refusal worded as an answer). The third, whether the building meets every regulation, rightly gave no yes or no but said that nothing else was recorded while fire safety checks were overdue. That was mended after the gate and asked again by hand (BUG-2454). |
| 27 Dec | **S5: rooms that were too hot, cold, humid or stuffy, and the gate again.** "Which rooms were too hot last week?" fell from up to 115 s to 12 s, and its follow-ups now keep the reading (BUG-2456). The same work found a worse fault: asked which rooms on a floor were over a limit, the floor's own sensor answered "none of the rooms" where 53 rooms had been (BUG-2457; one room counted by hand in the store and the same). The regression gate was run a second time on this code: 48 of 51 as recorded, the same three flagged, and all three answers are right when read. |
| 28 Dec | **Third autonomous round: how it was judged.** Questions are drawn from 4,200 of the pre-development survey that are kept for development (no sealed half among them) by one script (`scripts/keyed_bench/fresh.py`), so every set has the same make-up: 40 single questions and 10 conversations of 4 turns. Every score is a row of `tasks/SCORES.csv`. A set `held1` of 110 turns was answered by the code this round began with and put away unread. |
| 28 Dec | **Three unseen sets, first pass, graded by the developer.** Good, partial, bad of 80 turns: `d1` on the code of the start 53, 17, 10 (66 %); `d2` after the causes of `d1` were mended 45, 25, 10 (56 %); `d3` after those of `d2` 45, 22, 13 (56 %). The right source was reached in 70, 67 and 66 of 80. **Mending what one set shows does not raise the share on the next.** Of the 35 weak turns of `d3`, 4 went to a wrong lane, about 9 read a wrong source and about 21 had the right record in hand and told it badly. |
| 28 Dec | **The draft read again by the same model** (`AGENT_REREADS_ITS_ANSWER`), measured on `d3`: it changed 15 of 72 drafts, 5 for the better, 6 for the worse and 4 neither way, for 4.5 s a turn. It is off. |
| 28 Dec | **A fourth unseen set on building 1, and one on each of the others.** `d4`, building 1, after the causes of `d3`: 46, 24, 10 of 80 (58 %), the right source in 68. `e2`, building 2, never asked before: 25, 14, 1 of 40 (62 %), the right source in 37. `e3`, building 3, never asked before: 26, 8, 6 of 40 (65 %), the right source in 36. The two synthetic buildings do as well as the real one, on the same code and with no building named in it. |
| 28 Dec | **What did not help, and is off or gone**: the model's reading of its own draft; a rule against "you" in every answer; a reminder beside the question; the model's high effort setting; worked examples beside the question (`AGENT_EXAMPLES_ENABLED`). Each was measured on questions already asked, and none did better than leaving it out. |
| 28 Dec | **What changed in the lookups**: `is_it_running` reads whether equipment runs from its own readings; quiet places, spikes, use by hour, and a saving idea looked up before it is filed; the functions a building has or lacks (`ontosage:BuildingFunction`, 104, 98 and 96 rows) with "(NOT in this building)" said in the name; readings set against the recommended limit in one verdict; closed water loops kept apart from water used; the peak of a day not yet over called so. Tracker: BUG-2476 to BUG-2576. |
| 28 Dec | **The set held back, answered by both versions and graded blind** (`held1`, 50 single questions and 15 conversations, 110 turns). The code this round began with: 68 good, 30 partial, 12 bad (62 %). The code after the round: 84, 15, 11 (76 %). Paired, 23 turns are good only at the end and 7 only at the start (exact p 0.005); with a conversation as one unit 20 and 5 (p 0.004). Single questions rose from 31 to 41 of 50, conversation turns from 37 to 43 of 60, and the second rise alone is not significant (p 0.21). Limits: one grader, who is the developer; some answers gave away their side by the clock times in them; the code and the synthetic data changed together; and the level (76 %) is not to be set beside `d1` to `d4`, which were graded alone. The evidence is the difference. |
| 28 Dec | **What `held1` still got wrong, by cause, mended after it was graded**: a question said as a statement was filed as a repair; "who should I talk to" was read as an order for a document; a general question was refused for holding the word "the"; an alert on how crowded a place is was denied, or sent to the helpdesk; a yearly target was compared with one meter reading; and 20 % would have been watched as 20 people. BUG-2568 to BUG-2576. The questions were asked again as a check, which is not a score. |
| 28 Dec | **The benchmark and the regression gate on the final code of the round, on Abacws** (one run each, questions already seen). Benchmark `s34`: the scorer calls 129 of 131 turns with data supported (part A 60 of 62, part B 69 of 69) and 14 of 15 turns without data rightly refused, none invented; the three it does not accept were read by hand and are right ("12 recorded, of those 2 are defective" against a key of 2, a "yes" after the question was repeated, and a refusal in other words). Only those three were read by hand. Median 15.7 and 22.5 s, on a slow model server. Gate: 48 of 51 as recorded, the three known misreadings (#37, #68, #70) read and right. |
| 28 Dec | **The owner's answers, applied to building 1.** Floor area 10,000 m² (the text that added up to 20,371 m² is replaced by the measured area of each floor); main lift 1,000 kg, as its published access guide says; closed from 23 December to 4 January. The generated people counts and arrivals now follow the opening hours and closures the building records, for any building (`services/building_calendar.py`); 2.24 million readings of the closure were set to 0, with a backup. Twelve short conversations were asked on the running building and read: all right after one repair. The benchmark was not run again: no part that answers questions changed. CO2, noise, light, energy and bookings still ignore the closure (CAVEAT-2579). |
| 30 Dec | **S7, first part: a building from the console alone.** Every step of a new building now has a page: files of any kind put in their place, checked, and kept in their earlier versions; a model made from three lists; the registers as spreadsheets; readings from an export; opening hours and closures; drawings; who may read what; accounts shared by the console and the chat; the questions that got no answer. A building nobody here had made (a small house, synthetic) was set up from an empty folder through the browser alone, asked, taken out and put back from one zip file. The walk found what the tests had not: BUG-2580 to BUG-2647. |
| 30 Dec | **The pages of the site for a building manager**: getting started, a new building, using OntoSage, every file and register (written by `scripts/files_reference.py` from the same configuration the console reads), and looking things up. They tell the reader to clone `development`, because `main` has none of this yet. |
| 31 Dec | **Round 4 of the questions, and what it did not show.** Two sets nobody had asked were answered by the pushed code (73abbd7) and by the new one, and graded blind. `held2` (40 single questions and 12 conversations, 88 turns), on the round half done: 59 good before and 53 after; paired, 10 only after and 16 only before (p 0.33): no gain. `held3` (50 single questions), on the round nearly done: 28 good before and 32 after; paired, 5 and 1 (p 0.22): within chance. Over the single questions of both sets the two versions stand level (56 and 54 of 90). So round 4 mended named faults and is not shown to raise the share of good answers to new questions, unlike round 3 (`held1`). What `held3` still got wrong was mended after it was graded and no unseen set covers that. Both sets are spent. |
| 31 Dec | **Conversations read whole, to find causes** (24 written here, three turns each). First answers were mostly right and the second question lost the day, the room or the thing: "upstairs", "the first one", "and the quietest?", a room asked for twice, a holiday said before everything else. Mended by changing what a lookup returns and seldom by a note beside it (lessons #245 and #246). BUG-2652 onwards. |
| 31 Dec | **What a reader sees**: charts say in words what they draw, stores have names a reader knows (`label` in the database registry), and the pictures of the site were taken again. With the access rules switched on, people had been refused single-room temperatures and outdoor readings that the rules allow; they are answered now. The 1,000 ppm of CO2 is cited as what it is (CAVEAT-1720). |
| 31 Dec | **The checks on the final code of the round, on Abacws.** Unit suite, no building active: 21,255 passed, none failed; the list GitHub runs: 360 passed. Benchmark `s35` (questions already seen, one run): the scorer calls 128 of 131 turns with data supported (part A 60 of 62, part B 68 of 69) and 14 of 15 turns without data rightly refused, none invented. Read by hand, the three of part A are right; the one of part B ran out of time while the network was away for a minute, and was right when asked again. That turn showed two faults, mended: a timed-out answer was kept in the cache for an hour, and it began by blaming the building's records (BUG-2748, BUG-2749). Gate: 48 of 51 as recorded, the three known misreadings (#37, #68, #70) read and right. |

W0 was finished when: the six baseline runs were scored; the scorer's agreement with a hand read of
run 1 was printed; the owner has read the sealed phrasings
(`outputs/keyed_bench/_sealed/phrasings.json`). The last is still owed and is needed only before
the sealed run.

### 0b. What the baseline changes in this plan

1. **The assistant is not the better system as it stands.** It answers as many of the 50 as the
   pipeline and gives seven wrong answers where the pipeline gives one or two. "Agent first" (W3)
   stays a per-class decision taken on numbers. On these numbers the pipeline keeps `count`,
   `register_next` and `latest`; the assistant would take `combine_halves` (8 of 9 against 0 of 9)
   and `amenity_on_floor`; the rest are level.
2. **A second attempt (W2) is worth 8 or 9 questions in 50 and costs 5 wrong answers** if the
   assistant is used as it is: supported 32 to 40 or 41, unsupported 1 or 2 to 6 or 7. The same
   five every run: three current readings given as the day's maximum, one status count, one date.
   So the tool results are fixed in W1 (BUG-1746, BUG-1747, BUG-1748) before the second attempt is
   switched on, and W2's test is unchanged: unsupported answers must not rise.
3. **Eight of the 50 are answered by neither**: three current readings, four register dates and a
   status count. These need W1's catalogue (which register holds a labelled record; a filter on a
   named field) and a readings result that carries the latest value.
4. **Lanes to fix first, by this baseline**: register dates (pipeline 9 of 24), the morning and
   afternoon of one room (0 of 9), current readings (9 of 18), the window lost in a follow-up
   (later turns 3 to 5 of 8), and one mean computed two ways (BUG-1750, P1).
5. **The scorer must be read against by hand each time answer wording changes** (CAVEAT-1751):
   after W1's refusal wording and after W3's agent. Half a day each, taken from W5 if needed.

### 0c. What W1 found already built (read before writing anything in W1 or W5)

- **Kinds of nothing are typed already**: `retrieval_outcome` (seven states, one authorised
  wording each) and `turn_outcome` (whether the machinery ran). Two producers stamp the first.
  The rest of the lanes word their own nothing, which is the measured fault. W1's result object
  is therefore `services/answer_kind.py`: one reading of the facts a turn already records
  (referent gate, retrieval outcome, relevance check, publication and disclosure gates), giving
  a kind and whether it is **established**. It words nothing and changes no answer.
- **Per-stage timing and model usage are already on `/v1`** as `ontosage_plan_trace`
  (`stage_ms`, `llm`). CAVEAT-1738 said there was none; the benchmark's asker had not read the
  field. W5 starts from that trace and does not build one.
- **The asker read two payload fields under the wrong names** (`turn_outcome`,
  `retrieval_outcome` without the `ontosage_` prefix), so the six baseline runs hold None for
  both. Corrected; runs taken from now on also keep the plan trace, the evidence record and the
  sources.
- **The register selector already lets a record id choose its register** (`class_for_record_id`).
  W1's first change gives a record's name the same standing, behind
  `RECORD_LABEL_SELECTS_REGISTER`.

### 0d. Review of 25 December: what the evidence changes (v3)

Everything built since 24 December was read again and measured, on the running bldg1 and, offline, on
the files of bldg2 and bldg3. Nothing in product code was changed by the review.

**1. The product's own tool loop is now better than the pipeline on the questions it was measured on.**
Development half, the 50 single-turn questions the data can answer and the 12 they cannot:

| | Supported | Not answered | Unsupported | Unscored or error | Nothing held: right refusal | Median s |
|---|---|---|---|---|---|---|
| Pipeline (name rule on) | 36 | 12 | 1 | 1 | 12 of 12 | 53 |
| Study's tool-calling assistant (3 runs) | 32, 35, 34 | 10, 7, 7 | 7, 7, 7 | 1, 1, 2 | 12 of 12 | 21 to 22 |
| **Product loop, alone (1 run)** | **44** | 4 | 2 | 0 | 12 of 12 | 22 |

All 62 answers were read by hand; no label changed. The pipeline is right on five of the loop's six
misses, so one of the two is right on 49 of 50. **This is not yet a result**: the tools were repaired
after reading failures on these same questions, it is one run, and it says nothing about the routes
the benchmark does not reach (point 3). It is enough to change the order of work: the loop should
answer first, and not only when the pipeline has failed.

**2. The second attempt, as built, would waste most of that.** Its trigger reads the wording of the
first answer. It fires on 5 of the 12 unanswered questions and on 8 of the 12 *correct* refusals. The
relevance check cannot help: it gave no verdict at all on 9 of the 13 failures, most of them on the
building-model, register and spatial lanes. With the trigger as built the total is 41 of 50; answering first gives 44.

**3. The benchmark does not reach the routes that failed worst in the study.** In 222 asks it entered ranking once, and
events, compliance, trend and floor plan never. In the study those routes and
the other unreached ones held **55 of the 131 wrong refusals and 29 of the 49 unsupported answers**. The
three largest registers (1,682 timetabled sessions, 679 access events, 270 alarms) are never asked about.

**4. The new lookups would have failed on both other buildings.** Run over each building's own files in
memory, they found CO2 and humidity in 0 of 11 sampled rooms, although every room there has both. A room
and its HVAC zone share one name in those buildings, the lookup takes the first match, and the first is
the zone. Read as one place, CO2, humidity, light, noise and people go from 0 to 52 of 52 rooms (bldg2)
and 0 to 132 of 132 (bldg3). The check takes about a minute and needs no building swap.

Also found there: no room in bldg2 or bldg3 has a label; 269 of bldg2's 751 points have neither label
nor place; bldg3 has no registers at all, so four benchmark classes cannot be asked of it; `.env2` lacks
16 settings the running building has, the model gateway among them; their images are 3 to 5 months old.

**5. bldg1's data give two answers to one question.** Rooms holding two series for one quantity: CO2 33,
temperature 30, humidity 30, illuminance 24, people 12. Over the same eight hours the two CO2 averages
differ by a median of 35 ppm and by up to 199 ppm. No fact in the graph says which to use.

**6. Faults in the uncommitted code, all mine, to fix first:**

| Fault | Seen in |
|---|---|
| A place is the first name match; a room and its zone are not read as one place | bldg2, bldg3 offline |
| The acceptance rule is no use as built: it rejected 9 answers, all correct (for repeating the question's own times or limit), and accepted both wrong ones | loop run |
| "Found" is true if any lookup returned something, so three correct "no readings" answers were stamped *answered* | loop run |
| A record named in the question cannot be looked up without first guessing its register (3 of the 6 misses) | loop run |
| A filter on "status" picks one of several status fields and reports none (2 of the 6 misses) | loop run |
| A comparison was answered with one side missing (1 of the 6 misses) | loop run |
| Statistics are computed by loading up to 400,000 rows into the orchestrator, not by the store | code read |
| On a conversation resumed from stored state, the attempt could be given the previous turn's rewritten question (CAVEAT-1759) | code read |

**7. The running system is near two limits.** Redis holds 3.93 of its 4.00 GB, almost all of it stored
conversations and most of those from test runs, under a policy that may evict any key, login sessions included; one stored conversation is
25 MB. MySQL allows 151 connections and one orchestrator may open up to ten for each of about 20 stores:
three extra processes exhausted it during this review.

**8. Tests.** 16,260 unit tests pass with bldg1 active. One failure and 30 errors are all in four files
that read `bldg1/` or `docker-compose.bldg1.yml`, which do not exist while bldg1 is active. The parked run
that decides a commit has not been made.

**What this review got wrong on the way.** The loop run was launched wrongly twice: its three
parallel parts first overwrote each other's question file, then starved one part of database connections. The
first was repeated in full, and the 11 affected questions of the second were asked again alone.

---

## 1. The short version

1. **The costly failure is the wrong refusal.** A third of the answers people saw in the study said the building
   held no data when it did (131 of 391). After one, 30 of 42 decisions were "I could not find out". The same
   failure was reproduced today on a fresh question.
2. **Wrong refusals come from a few routes.** Two routes produced 38% of them (building model 26, events 24). The
   events route gave 24 wrong refusals in 30 answers; the compliance route gave 16 unsupported answers in 20.
   The plain readings route was right 84% of the time (section 2.6).
3. **A 1,500-line tool-calling loop on the same model, data and tools gave more supported answers** (52 against 38
   of 100), and the two systems fail on different questions (either one: 64; both refuse wrongly: 8).
4. **The loop's own wrong refusals end in the shared lookup services.** 17 of its 31 stopped at point binding or
   at reading rows (section 2.7). Swapping the router for an agent does not fix those; fixing the services does,
   for both.
5. **No instrument here can say whether a change helped,** and the two synthetic buildings have not been run
   since August.

**The plan in one line (v2; section 5 has the current order):** build the keyed benchmark first; give the building one catalogue of what it holds and
every lane one typed result; let the tool-calling agent take the turn whenever a lane refuses, then first
wherever it measures at least as well; manage memory and context as explicit, budgeted parts; run the sealed
benchmark on three buildings with the new parts on and off.

**What "agentic" means here, and what it does not.** It means one loop that plans, calls typed tools, checks what
came back and answers, with the lanes as its tools. It does not mean adopting components because they are
current. Each part below is tied to a failure that was measured. Section 4.2 lists what is adopted, what
already exists and stays, and what is refused.

---

## 2. Evidence

### 2.1 The study (frozen build `v3.0-study`; numbers from the public supplement)

| Measure | Value |
|---|---|
| Decisions matching the data | 95 of 180 |
| ...where the data held the whole answer (S1) | 7 of 30 |
| ...where the data held nothing (S3) | 30 of 30 |
| Live answers: wrong refusal / supported / states its limits / unsupported / something else | 131 / 83 / 92 / 49 / 36 of 391 |
| Wrong refusals whose evidence panel said "observed" or "calculated" | 110 of the 127 that carried a panel |
| Answer-relevance check: replacements, and how many were wrong refusals | 26 live, 19 (labels provisional at that count) |
| Median answer time (90th percentile) | 26 s (59 s) |

### 2.2 OntoSage against the tool-calling assistant, cross-tabulated

Computed on 24 December from `OntoSage_IMWUT_supplementary/08_Data/post_development_study/labels/offline_answer_labels.csv`
(the 100 comparison questions, agreed labels). Rows are OntoSage's label, columns the assistant's.

| OntoSage \ Assistant B | W | WL | FD | U | OT | PF | total |
|---|---|---|---|---|---|---|---|
| W (supported) | 7 | 0 | 7 | 4 | 0 | 1 | 19 |
| WL (states its limits) | 0 | 19 | 0 | 0 | 0 | 0 | 19 |
| FD (wrong refusal) | 11 | 2 | 8 | 7 | 2 | 0 | 30 |
| U (unsupported) | 3 | 1 | 14 | 3 | 0 | 0 | 21 |
| OT (something else) | 4 | 5 | 2 | 0 | 0 | 0 | 11 |

- Supported or correctly limited: OntoSage 38, Assistant B 52, both 26, **either 64**.
- Assistant B agreed with every one of OntoSage's 19 correct refusals.
- "Let B answer whenever OntoSage refuses or answers something else" would have given **60** supported or
  correctly limited answers, and **28** unsupported (up from 21).
- Neither dominates. B gave no supported answer on 12 of the 19 questions OntoSage answered correctly (one a
  provider failure); on the 30-question stability set B changed label across three runs on 27% of questions,
  OntoSage on 13%.

**A design estimate, not a result.** These 100 questions are spent.

### 2.3 Live inspection on the local model, 24 December

Build `7852e71`, bldg1, local `gpt-oss:20b`, caches flushed per question, asked as an occupant account through
`/v1/chat/completions`. Twelve questions written for the inspection, each checked against GraphDB and MySQL
directly. The publisher was replaying two weeks of readings, so four "now" or "last week" questions are marked
and not counted.

| # | Question (described) | What came back | Against the data |
|---|---|---|---|
| 1 | Temperature in a named room now | A reading 13 days old, given as "most recent"; staleness only inside the panel | affected by the replay |
| 2 | Mean CO2 in a named room, three named hours | 1,028 ppm from "1 CO2 sensor" | The room has two CO2 series; the other gives 1,001 ppm for the same hours. The answer names neither |
| 3 | Which of two named rooms was warmer, four named hours | A winner, with a mean (24.50) above its own stated maximum (23.78) | **Unsupported**: the series the graph locates in that room has mean 23.94, max 24.67 |
| 4 | When a named plant item was last serviced | "The register does not record [it]" | **Wrong refusal**: the service schedule holds the date |
| 5 | People in a named meeting room at a named time | A table of meeting rooms per floor | **Something else**: the people counter read 11 |
| 6 | Any meeting room over capacity now | "I couldn't work out occupancy against seat count..." | affected by the replay; not readable by an occupant |
| 7 | A quantity the room has no sensor for | Correct refusal, names what is measured there | correct (102 s) |
| 8 | How the car park is ventilated | Travel and parking information | **Something else**: an operating-regime record holds it, under "Parking level ventilation" |
| 9 | Active alarms now | Seven alarms, grouped by floor | correct |
| 10 | Building mean CO2 now, with the sensor count | "the answer I drafted was about something else, so I have not shown it" | affected by the replay |
| 11 | Nearest accessible toilet to a named room | Correct, with its limits stated | correct |
| 12 | Floor using most electricity last week | "No readings were found for the requested sensor(s)" | affected by the replay |

Of the eight the replay did not touch: three correct, one plausible but unverifiable, **four wrong**. One
reader, twelve questions: an inspection, not a measurement.

One four-turn conversation: all three follow-up rewrites were correct, and two of the three follow-ups still
failed in the lane chosen afterwards. **Reference resolution worked; routing after it did not.**

Time per answer: 11 s to 109 s, median 54 s on the local model with the replay running. One refusal took 102 s,
of which 51 s was a single model call before classification. No per-stage timing is recorded.

### 2.4 Code shape

| Measure | Count |
|---|---|
| `orchestrator/` Python | 175,141 lines in 330 files |
| `workflow/_orchestrator.py` | 12,610 lines; `_response_node` alone 1,489 |
| `services/routing_contract.py` | 4,849 lines, 88 compiled patterns, 82 ordered rules |
| Regular-expression call sites in `orchestrator/` | 1,715 in 174 files |
| Model call sites | 41 in 18 files |
| Intents | 43 |
| Tests that read product source with `inspect.getsource` | 234 of 922 files |
| Tracker rows not closed | 314 of 1,432 (17 open P1, about half of them about measurement) |

Understanding a question is spread over 1,715 English patterns, and 234 test files pin source text. So a
refactor inside the existing files is expensive and an additive path is cheap. The plan is shaped by both.

### 2.5 The three buildings

| Building | Files in its input folder | TTL files | Documents | Last live run |
|---|---|---|---|---|
| bldg1 (real) | 118 | 76 | 41 | 24 December |
| bldg2 (synthetic) | 38 | 25 | 10 | 27 August |
| bldg3 (synthetic) | 34 | 20 | 1 | 27 August |

The three do differ in how they model a sensor's place (bldg1 mostly `brick:hasLocation`, bldg2 and bldg3 with
more `brick:isPointOf`), so they exercise more than names. What they cannot show is a modelling style the
author did not choose. The article should claim exactly that much: no bldg1 literal in code, three buildings
onboarded from input files alone, two of them synthetic.

A data fault found today that the conformance report does not look for: **one room can be two graph entities
with two series for the same quantity** (probe 2: 27 ppm apart over the same three hours).

### 2.6 The study's answers by route (computed 24 December from the public supplement)

`data/turns.csv` joined to `labels/live_answer_labels.csv`; routes with 12 or more answers.

| Route | Answers | Supported | States limits | Wrong refusal | Unsupported | Something else | Median s |
|---|---|---|---|---|---|---|---|
| building model (`metadata`) | 68 | 11 | 22 | **26** | 6 | 3 | 17 |
| readings (`sensor_data`) | 43 | 8 | 28 | 6 | 0 | 1 | 22 |
| compare | 42 | 18 | 2 | 11 | 7 | 4 | 31 |
| capability | 33 | 13 | 6 | 6 | 3 | 5 | 10 |
| ranking (`deliberate`) | 31 | 13 | 5 | 11 | 0 | 2 | 74 |
| events | 30 | 0 | 2 | **24** | 4 | 0 | 42 |
| analytics | 23 | 3 | 6 | 8 | 5 | 1 | 25 |
| trend | 23 | 3 | 4 | 11 | 1 | 4 | 44 |
| compliance | 20 | 0 | 0 | 3 | **16** | 1 | 36 |
| fault-report intake (`maintenance`) | 16 | 0 | 3 | 8 | 0 | 5 | 26 |
| spatial | 12 | 1 | 5 | 2 | 1 | 3 | 16 |
| observability | 12 | 2 | 1 | 8 | 0 | 1 | 31 |

Eight routes carry 82% of the wrong refusals. The mix reflects the study's twelve task forms, so it orders the
work; it is not a census of use. Several of these were worked on in November (BUG-1682, 1685, 1686, 1689).

### 2.7 Where the tool-calling assistant's own wrong refusals ended

From the released run records (`offline_runs/runs/e6_comparison_A_B.jsonl`, 100 questions):

- Median two tool calls per answer; 14 answers ran to the step limit.
- Tools used: `find_points` 85, `find_spaces` 64, `search_documents` 63, `query_records` 52, `get_readings` 46,
  `find_amenities_or_topics` 13, `resolve_terms` 2.
- Of its 31 wrong refusals, the last tool called was `find_points` in 9, `get_readings` in 8,
  `search_documents` in 6, `find_spaces` in 5.

So 17 of 31 ended where a point is bound or its rows are read, in services OntoSage's lanes also use. And the
assistant almost never asked what a lay word means (`resolve_terms` twice in 100 questions).

### 2.8 Same-day comparison on the hosted model

The eight questions the replay does not touch, asked of both systems through the hosted gateway (`gpt-oss:20b`),
caches flushed, the tool-calling assistant in native mode. The replay was still loading MySQL, so times are
inflated for both.

| # | Question (described) | OntoSage | Tool-calling assistant |
|---|---|---|---|
| 2 | Mean CO2, named room and hours | 1,028 ppm, names no sensor (72 s) | 1,028.3 ppm, names the point and its 180 readings (86 s) |
| 3 | Warmer of two rooms | Correct on this ask (156 s). On the local ask the same rows were narrated with the minimum called the maximum | Correct (84 s) |
| 4 | Last service of a plant item | **Wrong refusal** again (24 s) | Correct: the date, from the service schedule (25 s) |
| 5 | People in a meeting room at a time | **Wrong refusal** ("No readings were found"). On the local ask it answered something else. Two asks, two routes | Correct: 11 (32 s) |
| 7 | A quantity not measured there | Correct refusal (67 s) | Correct refusal (17 s) |
| 8 | How the car park is ventilated | **Something else** again (11 s) | Answered from the asset register (38 s) |
| 9 | Active alarms | Correct: eight listed (134 s); seven on the local ask | **Wrong refusal**: looked for a sensor point, not the alarm records (41 s) |
| 11 | Nearest accessible toilet | Correct (34 s) | Partly: the floor, no position (43 s) |

OntoSage: four right, one unverifiable, three wrong. The assistant: six right, one partial, one wrong. **At
least one of them was right on all eight.** Median 70 s against 40 s. Eight questions, one reader: it shows the
pattern of section 2.2 holding on fresh questions on today's build, and nothing more.

Three further observations. The same question took different routes on two asks (5). The same rows were
narrated correctly once and wrongly once (3), and the alarm count differed between asks (9). And the assistant
names the point and the row count where the pipeline's panel says only "Sensor reading" (2).

### 2.9 What the conversation already has

| Part | Exists today | Gap |
|---|---|---|
| Tool calling | Not in `llm_manager`. The loop in `scripts/instructed_baseline/` calls the hosted gateway directly; on the local provider it falls back to a JSON-step loop that failed on 11 of 12 questions today | One provider-neutral method. Checked today: local `gpt-oss:20b` returns a native tool call through Ollama's chat API |
| Structured output | `llm_manager.generate_structured` | Not used for the narration or for a final answer |
| Thread state | Redis `conversation:<id>`, count-bounded, no expiry; LangGraph 0.2.55 with no checkpointer | No typed record of what the conversation is about |
| Persistence across sessions | Postgres `turn_memory`: per-turn summaries, carried results, a rolling `session_summary` | Works; keep |
| Long-term user memory | Qdrant `user_memory`: past questions with the intent and entities they were given, read into the classifier's prompt each turn (figures redacted) | It replays past routing decisions with no record of whether they were right. No stated facts about the user. The user cannot see or delete it |
| Context window | A character budget (`prompt_char_budget`, 2.75 characters per token); history = a model-written summary plus the last five messages | No token accounting per call; a 64,436-character prompt was once sent to a 16,384-token model |
| Follow-up resolution | A model rewrite plus six deterministic resolvers | Rewrites were right today; the state they resolve against is prose |
| Checks | Referent check (right 15 of 15 in the study), relevance check, claim binding in record mode | Not applied at one boundary; claim binding cannot enforce because lanes do not record what they computed |
| Tracing | Logs; Prometheus and Grafana containers | No per-turn record of stages, tool calls, tokens and seconds |
| Evaluation | Hand reads; a 51-case regression gate | No keyed benchmark |

Most of what a conversational agent needs is present in some form. The missing parts are tool calling, a typed
state, a token budget, and an instrument.

---

## 3. Diagnosis

1. **A lane's "nothing" is local, and is worded as the building's.**
2. **One early decision decides what data can be read.** A miss at the top cannot be repaired below it.
3. **The answer's status is carried by prose,** so the panel and the text disagree, refusal detectors disagree,
   claim binding cannot enforce, and a narrator can write a mean above its own maximum.
4. **Nothing holds, in one place, what the building has.** The modality map, the record registry, the facet
   catalogue and the record-span reader each know part. So a lane cannot ask "is this held anywhere", the
   agent cannot plan from it, and the onboarding report and a benchmark generator would each rebuild it.
5. **Places and series have no single identity.**
6. **There is no keyed instrument.**
7. **Latency is sequential model calls, one of them unbounded.**

---

## 4. Target

### 4.1 Shape

```
turn
 └─ conversation state      typed focus · rolling summary · last turns · stated user facts   (budgeted)
     └─ fast path?          only routes measured reliable and cheap: report filing, control
     │                      refusal, greeting, floor plan, fault overview
     └─ agent loop          plans, calls tools, checks, answers          (tool calling, temperature 0)
          ├─ catalogue      what is held, where, for which window        (one service, four users)
          ├─ lookup tools   find spaces · find points · read rows · query records · search documents
          └─ lanes as tools window statistic · comparison · ranking · forecast · register read ·
                            nearest amenity · floor plan
     └─ result object(s)    kind · scope · rows · what was searched
          └─ checks         referent · arithmetic · scope · claim binding (enforcing)
               └─ wording from the kind · evidence panel from the same object
     └─ memory write        focus and turn summary always; a user fact only when the user states one
```

The catalogue has four users: a lane proving an absence, the agent planning, the onboarding report, and the
benchmark generator. That is why it is built once, early.

The studied configuration stays reachable: with every new flag off, the system is the build the study measured
plus the fixes already pushed. The benchmark runs both ways, which is what lets the article compare them.

### 4.2 Parts: adopted, kept, refused

| Part | Decision | Why |
|---|---|---|
| Native tool calling, provider-neutral | **Adopt** | The loop answered 9 of the pipeline's 11 off-target questions; today it runs on one provider only |
| Lanes exposed as tools | **Adopt** | The loop failed on 12 of 19 questions the lanes got right; as tools it can use them |
| One building catalogue | **Adopt** | Diagnosis 4 |
| One typed result; refusal wording from code | **Adopt** | Diagnoses 1 and 3 |
| Structured output for narration and final answers | **Adopt** | Already available; lets code check a reply before it is shown |
| Token budget with compaction of tool results and history | **Adopt** | An agent loop carries tool results across steps; six results of 6,000 characters do not fit beside history in a 16k window |
| Typed conversation focus | **Adopt** | Two of three follow-ups failed after a correct rewrite |
| Stated user facts (usual room, role, units) the user can list and delete | **Adopt** | "Nearest" answers assume a location (BUG-1419); a memory people cannot inspect is a liability in a building |
| Per-turn trace: stages, tool calls, tokens, seconds | **Adopt** | No timing exists; needed for the benchmark's cost columns |
| Keyed benchmark | **Adopt** | Diagnosis 6 |
| Redis thread state, Postgres turn memory, session summary | **Keep** | They work |
| Referent check, relevance check, claim binder | **Keep**, moved to one boundary | The referent check was right every time it acted |
| LangGraph as the outer graph, at its present version | **Keep** | A version change touches every node for no measured gain |
| Memory of past questions that primes routing | **Measure, then keep or switch off** | It replays decisions without knowing if they were right |
| Several agents under a supervisor | **Refuse** | Nothing measured calls for it; it multiplies model calls on a system whose median is already 26 s |
| A different agent framework, or a checkpointer migration | **Refuse** | Same reason as the version change |
| A vector memory of past answers | **Refuse** | A stored reading is a stale reading |
| A model change or fine-tuning | **Refuse for now** | It would break comparison with the study. The gateway offers one model |

---

## 5. Workstreams (v3, 25 December; replaces the v2 list)

**The change in one line:** the tool loop answers first and the lanes become its specialists; the other two
buildings are run before the conversation work and not after it; and the benchmark is widened before anything
more is fixed.

Two rules carry over. Every part lands behind a flag, default off. The sealed half is run once, at the end.
Two are new:

- **Count a shape in the 4,060-question bank before fixing it** (lesson #209).
- **Every lookup is tested on all three buildings' files, offline, in the unit suite.** A swap is then a
  confirmation and not the first test.

### S1. Make the loop sound (1 day, bldg1 running)

The eight faults in 0d.6, each with a test that fails first:

- One place: a name resolves to the room and its zone together; two different rooms sharing a name is a
  question back to the reader, never the first match.
- `find_record(name or id)`: looks in every register, using the name index already built.
- A filter value is looked for in every status-like field, and the result says which field held it.
- `compare(places or periods, quantity, statistic)`: computed in code; both sides or a stated gap.
- Statistics by the store's own aggregate, through the lane that already does this.
- Acceptance: figures from the question are allowed; a refusal is never "found"; every place asked about must
  appear in a lookup.
- The offline check on all three buildings joins the unit suite.

*Done when:* the loop alone holds at least 44 of 50 over three runs with no more than 2 unsupported, and the
offline check finds every room's quantities in all three buildings.

### S2. Widen the benchmark: part B (2 days, bldg1 running)

New classes, keyed by direct SPARQL and SQL as before, both halves drawn at once and the sealed one unread:

| Class | Route it reaches | Key |
|---|---|---|
| Events in a window; the last event of a kind | events | access and alarm rows |
| What is on in a room or on a floor, and when | events, register | timetabled sessions |
| Which room on a floor is highest or lowest | ranking | store aggregates |
| Higher or lower than the period before | trend, compare | two windows |
| Share of a period above a stated limit | compliance | readings against the limit in the question |
| How do I, where is, who looks after | capability | the topic or amenity's own facts |
| Follow-ups: 12 conversations, not 4 | all | a key per turn |

Fresh wording, and each class's shape counted in the bank first so a class is never read as prevalence. Three
runs of the pipeline and of the loop. **This run is the first fair test of the loop**, because none of its
tools were tuned on these questions.

*Done when:* the per-class table for both systems exists on questions neither was tuned on.

### S3. bldg2, then bldg3 (2 days; bldg1 parked)

- At the swap: park bldg1, run the parked suite and the CI list, and, on the owner's word, commit the work so
  far as a checkpoint on `development`.
- Bring each building's env file and images up to date, boot, and run the conformance report and both parts of
  the benchmark.
- Fix what fails without naming a building, then confirm nothing moved on bldg1.
- **Modelling-style variants**, made from the same files: labels removed, `hasLocation` turned into `isPointOf`
  or `hasPoint`, zones merged into rooms, ids renamed. Answers must not change. This tests what two synthetic
  buildings by one author cannot, and needs no outside building.
- Give bldg3 a few registers through its `documents/` folder, so the claim "add files, get answers" is shown on
  a building that starts with none.

*Ready for another building means, on bldg2 and bldg3 with no code edit:* supported answers within 10 points of
bldg1 on the classes the building holds; every "nothing held" question refused; no more than 1 in 25 unsupported;
and a report that says, class by class, what can be asked and which file would add the rest.

### S4. The catalogue (1.5 days)

`holds(place, quantity or register, window)`: is it held, by which series or register, for which period, how many
rows. Smaller than in v2, because the loop's lookups already do half of it. It gives:

- **One stated authority** where a room has two series, written in the TTL and named in the answer (owner's
  decision, section 6).
- **Proof for a refusal.** "The building does not hold this" is said only when the catalogue agrees.
- **The onboarding report**: the same call over every class.

### S5. Loop first, and the conversation (4.5 days)

- **Switch by class.** The loop answers first for a class when, over three runs on part B, it is at least as good
  on supported answers and no worse on unsupported ones. The pipeline answers when the loop does not. Charts,
  exports, floor plans, forecasts, fault reports, control refusals and privacy refusals stay with their lanes,
  and privacy and policy are decided before the loop runs.
- **Conversation.** The loop receives the last turns and a typed focus (place, quantity, window, record) written
  by code after each answer. "And the temperature there?" changes one part of the focus and keeps the rest. This
  replaces the model rewrite, which lost the window of that follow-up in all
four runs (BUG-1756).
- **Context budget and memory** as in v2: token budgets per part, tool results reduced to their facts, stated user
  facts that the user can list and delete, no stored readings.

*Done when:* follow-up turns are as good as first turns on part B, and supported answers rise with no rise in
unsupported ones.

### S6. What the loop cannot do (2 days)

Only now, and only from part B's table: the classes where neither system answers. v2 would have repaired seven
lanes first; with the loop in front, some of those repairs are for a route no question will take.

### S7. Fit to run (1 day)

Redis (expiry for test chats, a policy that cannot evict sessions, a size limit on stored state); a shared database
pool under MySQL's limit; the four test files that need a parked
bldg1; model time, which is 92% of a pipeline
turn.

### S8. Final run (1.5 days)

Sealed halves of both parts, three buildings, all flags off against the new configuration, three runs each, with a
hand read. Results written up whatever they show.

**Part C, added 26 December: questions people wrote.** Parts A and B are drawn from the records, so every question has
an answer in them. People also ask what the assistant can do and how the building works, and the two parts hold almost
none of that:

| Shape | Survey corpus (6,117) | Question bank (4,060) |
|---|---|---|
| "Can you / will I be told / can I change ..." | 8.2 % | 0.6 % |
| "How do you / does it ..." | 3.6 % | 0.1 % |
| "Is there / does the building have ..." | 9.4 % | 1.4 % |
| Speaks to the assistant as "you" | 17.7 % | 2.9 % |

A development half at 94 to 100 % therefore says nothing about them: on everyday questions the first asking was good
in 60, 50, about 33 and 60 % of four new sets. Part C is 100 questions drawn from the survey corpus by a seed chosen on
the day, stratified over these shapes and the rest. The criteria are written from the building's records before any
answer is seen. Both configurations answer; two people grade without knowing which answered. A question used in
development (the sets in `outputs/devprobe/`) is not drawn. The tool is `scripts/keyed_bench/part_c.py`; it refuses to
ask while a criterion is empty and to pack once one has changed. All runs of S8 ask with `--stream`, as the chat window
does.

---

## 6. Budget, order, decisions

| Step | Days | State |
|---|---|---|
| W0 benchmark, W6 housekeeping | 3.5 | done |
| S1 make the loop sound | 1 | done |
| S2 benchmark part B | 2 | drawn, asked and scored; three clean runs of the final code are owed |
| S3 bldg2 and bldg3 | 2 | done: both benchmarked, and an unseen set asked on each |
| S4 catalogue | 1.5 | built with S1, tried on bldg1 only |
| S5 loop first, conversation | 4.5 | built; the held-back set of 28 December is the last measurement |
| S6 what the loop cannot do | 2 | charts and files built; the rest open |
| S7 fit to run | 1 | setting up and running a building through the console is done; the rest open |
| S8 final run | 1.5 | owed; the owner reads the sealed phrasings first |
| **Total** | **19** | one day of slack |

If a step overruns, cut S6, then the memory part of S5. **Never cut S2, S3 or S8.** S2 and S3 are what turn a good
development number into a claim.

**What would change this plan.** If part B shows the loop no better than the pipeline on fresh questions, S5's
switch does not happen and the loop stays a second attempt behind the catalogue's trigger. If bldg2 falls more than
10 points short for a reason that is not data, S4 and S5 wait.

**What stops.** No more single-lane fixes chosen from the current development half. The two-clock-windows fix stays
in, off, and is not extended: the loop answers that shape already. The name rule stays useful to the pipeline and
gives `find_record` its index.

**Decisions needed from the owner:**

| # | Decision | Recommendation |
|---|---|---|
| 1 | Which series answers when a room has two | Measured before generated, written as a fact in the TTL and named in the answer |
| 2 | Clear old test conversations from Redis (about 12,000 by their test prefixes) | Yes, by test prefix only, after a backup; nothing from the study or a named person |
| 3 | Park bldg1 for S3, and commit a checkpoint then | Yes. More than a day's work exists only on this machine |
| 4 | Read the sealed phrasings | Before S8; part B adds a second file |

---

## 7. Not in this plan

- More routing rules or lay terms to rescue single phrasings.
- More work on the compound-question machinery (reached by 2 of 91 held-out items).
- Several buildings served at once, new storage backends, the goal planner.
- The exposure work (secrets, open sign-up, the role header): needed before any public deployment, not for the
  benchmark or the article; it stays the owner's decision.
- A pinned clock: fixed-date questions avoid the need.

---

## 8. What this hands on

**The site.** A results page generated from the benchmark's output files for each building, and the onboarding
report as the worked example of connecting a building.

**The article.** The study measured the frozen build. It stays as it is and is reported as a study of that
build. The system described after it is the revised one, and its evidence is the sealed benchmark: the same
questions, three buildings, the studied configuration against the revised one. An article that described the
new system and attached the study to it would misstate what was evaluated, and a reviewer comparing the
supplement's run records with the text would see it. Written the other way round, the study motivates the
revision and the benchmark checks it, which is also the shorter article.

---

## 9. Risks

| Risk | What limits it |
|---|---|
| The agent raises unsupported answers (21 to 28 in section 2.2) | Claim binding enforced on its output; a class moves to the agent only when unsupported answers are no higher |
| The agent is less stable than the lanes (27% against 13%) | Temperature 0, canonical arguments, three runs per measurement, stability as a promotion criterion |
| The scorer is wrong, as graders here have been five times | Keys computed outside OntoSage; hand-read agreement printed with every number |
| Benchmark phrasings drift toward the system's vocabulary | Written before reading the rules; read by the owner; the sealed half never opened during the work |
| One day of slack | The cut order in section 6 |
| The loop's 44 of 50 is tuned on the development questions | Part B (S2) is the first fair test, and section 5 says what happens if it fails |
| The loop goes round an access rule | Privacy and policy are decided before it runs; its readings lookups ask the same policy point as the lanes |
| Synthetic buildings are read as proof of general portability | Section 2.5 states what they show and what they do not |
| The publisher's replay makes "now" answers unreliable after every boot | "Now" questions are keyed and asked only after the replay ends; the benchmark checks before it starts |
