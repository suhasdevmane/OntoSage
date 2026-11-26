import csv
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
from names import check_none_left, printed
THESIS = HERE.parent
STUDY = THESIS / "data" / "study"
TURNS = STUDY / "turns.csv"
CHECKS = STUDY / "turn_checks.csv"
LABELS = STUDY / "live_answer_labels.csv"
GEN = THESIS / "generated"

GROUPS = [
    ("readings", "Readings and statistics", "current or past readings; averages, extremes and counts",
     ["sensor_data", "analytics"]),
    ("compare", "Comparisons", "two or more places, floors or periods side by side", ["compare"]),
    ("trend", "Trends and forecasts", "how a quantity changed, and what it will be", ["trend"]),
    ("anomaly", "Anomalies", "unusual readings in a place or piece of equipment", ["anomaly"]),
    ("standard", "Comparison with a standard", "readings set against a comfort or air-quality band",
     ["compliance"]),
    ("advice", "Advice", "what to change or which setting to use", ["recommend"]),
    ("model", "What the building's model holds", "spaces, equipment and sensors, and what is measured",
     ["metadata", "discovery"]),
    ("outputs", "Reports, exports and charts", "a summary report, a file or a plot",
     ["report", "export", "visualization"]),
    ("docs", "Building description and documents", "amenities, policies, procedures and contacts",
     ["capability"]),
    ("records", "Registers and records", "dated compliance records and the state of assets",
     ["register", "asset_state", "readiness_check"]),
    ("events", "Events", "bookings, work orders and entrance counts", ["events"]),
    ("coverage", "Coverage", "what can be measured in a place, and whether its sensor reports",
     ["observability"]),
    ("ranking", "Ranking spaces", "choosing a space that meets several conditions", ["deliberate"]),
    ("diagnosis", "Diagnosis", "why a past condition occurred", ["diagnosis"]),
    ("plans", "Floor plans and geometry", "plans, locations, areas and adjacency", ["floor_plan", "spatial_query"]),
    ("people", "Reports from people", "faults, complaints and suggestions filed as tickets",
     ["maintenance", "complaint", "feedback", "safety_report", "suggestion"]),
    ("commands", "Commands and personal settings", "commands, automation, alerts and preferences",
     ["control", "automation_capability", "alert", "preference_management"]),
    ("multistep", "Multi-step requests", "requests that need several lanes", ["planner"]),
    ("assistant", "The assistant and the conversation", "what the assistant can do; what was said earlier",
     ["self_description", "session_recall", "fact_conflict"]),
    ("outside", "Outside the building's data", "open-domain questions and general guidance",
     ["general", "general_guidance", "scope_boundary"]),
    ("byrule", "Refusals set by rule", "identifying a person; past compliance", ["privacy_refusal", "comfort_history"]),
    ("clarify", "Clarification and greetings", "the response step asks what was meant, or greets",
     ["clarification", "greeting"]),
]
LABEL_ORDER = ["W", "WL", "FD", "U", "OT"]
REGISTER_FORM = "S1-3"
WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3}


def macro_values(pattern, prefix):
    vals = {}
    for f in THESIS.glob(pattern):
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\\expandafter\\def\\csname " + prefix + r"@([^\\]+)\\endcsname\{((?:[^{}]|\{[^{}]*\})*)\}",
                         line.strip())
            if m:
                vals[m.group(1)] = m.group(2)
    if not vals:
        sys.exit(f"no {prefix} macros found under {pattern}: is the data folder complete?")
    return vals


def num(s):
    return int(str(s).replace("{,}", "").replace(",", "").split()[0])


def main():
    for p in (TURNS, CHECKS, LABELS):
        if not p.exists():
            sys.exit(f"missing input {p}")
    turns = list(csv.DictReader(TURNS.open(encoding="utf-8")))
    labels = {r["turn_id"]: r for r in csv.DictReader(LABELS.open(encoding="utf-8"))}
    checks = {r["turn_id"]: r for r in csv.DictReader(CHECKS.open(encoding="utf-8"))}
    sv = macro_values("data/article_values/post-development-study/numbers*.tex", "sv")
    fv = macro_values("data/article_values/system/freeze_facts.tex", "fv")

    errors = []
    if len(turns) != num(sv["beh_questions_total"]):
        errors.append(f"questions {len(turns)} != beh_questions_total {sv['beh_questions_total']}")
    missing = [t["turn_id"] for t in turns if t["turn_id"] not in labels]
    if missing or len(labels) != len(turns):
        errors.append(f"labels do not cover the turns one to one ({len(missing)} turns without a label)")
    by_role = defaultdict(Counter)
    for t in turns:
        by_role[t["role"]][labels[t["turn_id"]]["label"]] += 1
    for role, pre in (("task", "TA_"), ("own_question", "OWN_")):
        for lab in LABEL_ORDER:
            if by_role[role][lab] != num(sv[pre + lab]):
                errors.append(f"{role} {lab}: {by_role[role][lab]} != {pre}{lab} {sv[pre + lab]}")
    if set(checks) != {t["turn_id"] for t in turns}:
        errors.append("check records do not cover the turns one to one")
    replaced = [t for t in turns if checks.get(t["turn_id"], {}).get("relevance_replaced", "") not in ("", "0")]
    gate_fd = [t for t in replaced if labels[t["turn_id"]]["label"] == "FD"]
    if len(replaced) != num(sv["checks_live_answers_relevance_replaced"]):
        errors.append(f"relevance replacements {len(replaced)} != {sv['checks_live_answers_relevance_replaced']}")
    if f"{len(gate_fd)} of {len(replaced)}" != sv["checks_live_gate_replacements_wrong_refusal"]:
        errors.append(f"gate wrong refusals {len(gate_fd)} of {len(replaced)} != "
                      f"{sv['checks_live_gate_replacements_wrong_refusal']}")
    route_to_group = {r: g for g in GROUPS for r in g[3]}
    unknown = sorted({t["route_final"] for t in turns if t["route_final"] and t["route_final"] not in route_to_group}
                     | {t["intent"] for t in turns if t["intent"] not in route_to_group})
    if unknown:
        errors.append(f"routes or intents with no group: {unknown}")
    if errors:
        print("\n".join(errors))
        sys.exit(1)

    rows = defaultdict(Counter)
    for t in turns:
        key = route_to_group[t["route_final"]][0] if t["route_final"] else "notrec"
        lab = labels[t["turn_id"]]["label"]
        rows[key]["n"] += 1
        rows[key][lab] += 1
        rows[key]["own"] += t["role"] == "own_question"
        rows[key]["gateFD"] += t in gate_fd
    groups_used = [g for g in GROUPS if rows[g[0]]["n"]]
    own_groups = [g for g in GROUPS if rows[g[0]]["own"]]
    routes_used = {t["route_final"] for t in turns if t["route_final"]}
    intents_used = {t["intent"] for t in turns}
    rerouted = sum(1 for t in turns if t["route_final"] and t["route_final"] != t["intent"])
    notrec = rows["notrec"]["n"]
    own_total = sum(1 for t in turns if t["role"] == "own_question")
    reg_form = [t for t in turns if t["form"] == REGISTER_FORM]
    if not reg_form:
        sys.exit(f"no questions for task {REGISTER_FORM}")
    tot = Counter()
    for c in rows.values():
        tot.update(c)
    if tot["n"] != len(turns):
        sys.exit("row totals do not add up to the questions")

    def cell(c, k):
        return str(c[k]) if c[k] else r"--"

    def fdcell(c):
        if not c["FD"]:
            return r"--"
        return f"{c['FD']} ({c['gateFD']})" if c["gateFD"] else str(c["FD"])

    unreached = [g for g in GROUPS if not rows[g[0]]["n"]]
    out_of_tasks = len(turns) - num(sv["beh_task_questions"]) - num(sv["beh_own_question_turns"])
    out = [
        r"% GENERATED by analysis/05_capabilities_used.py from the study's de-identified turns and final labels.",
        r"% Do not edit; re-run python analysis/run_all.py.",
        r"\begin{table}[tbp]",
        r"\centering",
        r"\caption[The kinds of request that participants' questions reached]{The kinds of request reached by the "
        r"\sv{beh_questions_total} questions typed in the live sessions: \sv{beh_task_questions} during tasks, "
        r"\sv{beh_own_question_turns} in turns in which participants asked \sv{own_asked_live} of the "
        r"\sv{beh_own_questions_written} questions they had written (\emph{Own}), and " + str(out_of_tasks) +
        r" outside the tasks (a practice turn and two typed while a questionnaire was on screen). Each question is "
        r"counted under the lane that ran, as the turn log records it, with the final label of its answer: "
        r"\lW{} supported answer, \lWL{} stated limit, \lFD{} wrong refusal, \lU{} unsupported answer, \lOT{} "
        r"answers something else. The "
        r"grouping of lanes into 22 kinds of request is the thesis's own; it is coarser than Paper~3's "
        r"\fv{intents_total} intents (Section~\ref{p4:sec:sys-pipeline} and Table~\ref{p4:tab:subsystems} give what "
        r"each lane answers). Brackets: wrong "
        r"refusals written by the answer-relevance check. Descriptive: most questions were typed during tasks, and a "
        r"kind with few questions says little about its lane.}",
        r"\label{tab:ch5-capabilities}",
        r"\footnotesize",
        r"\setlength{\tabcolsep}{3pt}",
        r"\begin{tabularx}{\textwidth}{@{}>{\raggedright\arraybackslash}X>{\raggedright\arraybackslash}p{0.24\textwidth}"
        r"*{4}{>{\raggedleft\arraybackslash}p{0.055\textwidth}}>{\raggedleft\arraybackslash}p{0.08\textwidth}"
        r"*{2}{>{\raggedleft\arraybackslash}p{0.045\textwidth}}@{}}",
        r"\toprule",
        r"\textbf{Kind of request} & \textbf{Routes} & \textbf{Total} & \textbf{Own} & "
        r"\textbf{\lW{}} & \textbf{\lWL{}} & \textbf{\lFD{}} & \textbf{\lU{}} & \textbf{\lOT{}}\\",
        r"\midrule",
    ]
    for key, name, what, routes in GROUPS:
        c = rows[key]
        if not c["n"]:
            continue
        rt = ", ".join(r"\texttt{" + r.replace("_", r"\_") + "}" for r in routes if r in routes_used)
        out.append(f"{name} & {rt} & {c['n']} & {cell(c, 'own')} & {cell(c, 'W')} & {cell(c, 'WL')} & "
                   f"{fdcell(c)} & {cell(c, 'U')} & {cell(c, 'OT')}\\\\")
    c = rows["notrec"]
    out.append(r"\addlinespace")
    out.append(f"Route not recorded in the turn log & -- & {c['n']} & {cell(c, 'own')} & {cell(c, 'W')} & "
               f"{cell(c, 'WL')} & {fdcell(c)} & {cell(c, 'U')} & {cell(c, 'OT')}\\\\")
    out.append(r"\midrule")
    out.append(f"All questions & {len(routes_used)} routes & {tot['n']} & {tot['own']} & {tot['W']} & {tot['WL']} & "
               f"{tot['FD']} ({tot['gateFD']}) & {tot['U']} & {tot['OT']}\\\\")
    out.append(r"\midrule")
    out.append(r"\multicolumn{9}{@{}p{\linewidth}@{}}{\emph{Reached by no question whose route was recorded} ("
               + str(len(unreached)) + r" of "
               + str(len(GROUPS)) + r" kinds): " + "; ".join(g[1].lower() if not g[1].startswith("The ") else
                                                           g[1][4:] for g in unreached)
               + r". Registers were still read through other lanes (Figure~\ref{p4:fig:ui-register}).}\\")
    out += [r"\bottomrule", r"\end{tabularx}", r"\end{table}"]
    if out_of_tasks != num(sv["beh_practice_turns"]) + sum(1 for t in turns if t["role"] == "other") or \
            sum(1 for t in turns if t["role"] == "task") != num(sv["beh_task_questions"]) or \
            own_total != num(sv["beh_own_question_turns"]):
        sys.exit("roles do not reconcile with Paper 3's task, own-question and practice counts")
    GEN.mkdir(exist_ok=True)
    out = [printed(o) for o in out]
    check_none_left("\n".join(out), "tab_capabilities_used")
    (GEN / "tab_capabilities_used.tex").write_text("\n".join(out) + "\n", encoding="utf-8")

    src = "de-identified study turns and final labels, analysis/05_capabilities_used.py"
    vals = [
        ("capQuestions", len(turns), "questions typed in the live sessions (equals Paper 3's beh_questions_total)"),
        ("capOwnQuestions", own_total, "of them, turns in which participants asked their own questions (equals "
                                       "Paper 3's beh_own_question_turns)"),
        ("capIntentsUsed", len(intents_used), f"distinct intents OntoSage+ assigned to them (of {fv['intents_total']} "
                                              "in the frozen build)"),
        ("capRoutesUsed", len(routes_used), "distinct lanes (routes) that ran, as the turn log records them"),
        ("capGroupsUsed", len(groups_used), f"kinds of request reached, of the {len(GROUPS)} in the thesis's grouping"),
        ("capGroupsAll", len(GROUPS), "kinds of request in the thesis's grouping of Paper 3's lanes"),
        ("capOwnGroups", len(own_groups), "kinds of request reached by questions participants chose themselves"),
        ("capRouteNotRecorded", notrec, "questions whose turn log records no route"),
        ("capRerouted", rerouted, "questions whose recorded route differs from the intent first assigned (a "
                                  "routing rule, or an intent that names another lane as its route; the log does "
                                  "not say which)"),
        ("capRecordsRoutes", sum(1 for t in turns if t["route_final"] in ("register", "asset_state",
                                                                          "readiness_check")),
         "questions whose lane was the registers-and-records lane (register, asset_state, readiness_check)"),
        ("capRegisterFormN", len(reg_form), f"questions typed for task {REGISTER_FORM}, whose key rests on a "
                                            "constructed register record (Paper 3, Section 5.1)"),
        ("capRegisterFormPeople", sum(1 for t in reg_form if t["route_final"] == "maintenance"),
         f"of them, answered by the reports-from-people lane (maintenance), task {REGISTER_FORM}"),
        ("capRegisterFormDocs", sum(1 for t in reg_form if t["route_final"] == "capability"),
         f"of them, answered by the building-description-and-documents lane (capability), task {REGISTER_FORM}"),
        ("capRegisterFormFD", sum(1 for t in reg_form if labels[t["turn_id"]]["label"] == "FD"),
         f"of them, labelled a wrong refusal (FD), task {REGISTER_FORM}"),
    ]
    for key, name, _, _ in GROUPS:
        c = rows[key]
        if not c["n"]:
            continue
        stem = "cap" + key[0].upper() + key[1:]
        vals.append((stem + "N", c["n"], f"questions whose lane was: {name}"))
        vals.append((stem + "Own", c["own"], f"of them chosen by participants: {name}"))
        for lab in LABEL_ORDER:
            vals.append((stem + lab, c[lab], f"of them labelled {lab}: {name}"))
    vals.append(("capGateFD", tot["gateFD"], "wrong refusals written by the answer-relevance check (equals Paper 3's "
                                             "checks_live_gate_replacements_wrong_refusal)"))
    lines = ["% GENERATED by analysis/05_capabilities_used.py. Do not edit; re-run."]
    for k, v, what in vals:
        lines.append("\\expandafter\\def\\csname tv@" + k + "\\endcsname{" + str(v) + "}% " + what + "; " + src)
    (GEN / "numbers_capabilities.tex").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"capabilities: {len(turns)} questions, {len(groups_used)} of {len(GROUPS)} kinds of request, "
          f"{len(routes_used)} routes; checks against Paper 3's values passed")


if __name__ == "__main__":
    main()
