// OntoSage Admin Console, the pages about the building itself: Get started, Files, Model, Records,
// Readings, Opening hours, Access rules, Questions & reports. Loaded after app.js, whose helpers
// ($, esc, api, apiUpload, toast, open, closeModals, switchTab, showRecreateNotice) it uses.
// Every button carries data-b="<action>"; the actions are listed in B_ACTIONS below.

const ADMIN = "/api/v1/admin/";
const bState = { files: null, registers: null, register: null, job: null, sensors: null, opening: null, policies: null, reports: null };
const plural = (n, one, many) => `${Number(n || 0).toLocaleString()} ${Number(n) === 1 ? one : many || one + "s"}`;
const inWords = (name) => { const s = String(name || "").replace(/_/g, " "); return s.charAt(0).toUpperCase() + s.slice(1); };
const enc = encodeURIComponent;

// ── Talking to the server ──────────────────────────────────────────────────────
/** The data of an answer, or an Error with the server's own sentence. */
async function must(path, opts) {
  const { body } = await api(ADMIN + path, opts);
  if (!body.success) throw new Error(bSaid(body));
  return body.data;
}
function bSaid(body) {
  if (body.error) return body.error;
  if (Array.isArray(body.detail)) return body.detail.map((d) => `${(d.loc || []).slice(-1)[0] || "value"}: ${d.msg}`).join("; ");
  return typeof body.detail === "string" ? body.detail : "The server gave no reason.";
}
async function sendForm(path, fields) {
  const fd = new FormData();
  Object.entries(fields).forEach(([k, v]) => (Array.isArray(v) ? v.forEach((f) => fd.append(k, f)) : fd.append(k, v)));
  const { status, body } = await apiUpload(ADMIN + path, fd);
  if (status === 413) throw new Error("The file is larger than the console takes. Copy it into the building's folder instead.");
  if (!body.data) throw new Error(bSaid(body));
  return body;
}
/** Save a file the server makes. A link cannot carry the sign-in, so it is fetched first. */
async function fetchFile(path, name) {
  const res = await fetch(ADMIN + path, { headers: authHeaders() });
  const kind = res.headers.get("Content-Type") || "";
  if (!res.ok || kind.includes("application/json")) {
    const body = await res.json().catch(() => ({}));
    throw new Error(bSaid(body));
  }
  const said = /filename\*=UTF-8''([^;]+)/.exec(res.headers.get("Content-Disposition") || "");
  const a = document.createElement("a");
  a.href = URL.createObjectURL(await res.blob());
  a.download = said ? decodeURIComponent(said[1]) : name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}
/** Load a page's content into its box: a sign-in hint, a loading line, then the page or the error. */
async function fill(id, make, quiet) {
  const box = $(id);
  if (!state.token) { box.innerHTML = '<p class="hint">Sign in as admin to view.</p>'; return; }
  if (!quiet) box.innerHTML = '<p class="hint"><span class="dot warn"></span>Loading…</p>';
  try { box.innerHTML = await make(); }
  catch (e) { box.innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}
const linesOf = (kind, list) => (list && list.length ? `<ul class="said ${kind}">${list.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : "");
function tableOf(heads, rows, cls = "") {
  return `<div class="audit-scroll ${cls}"><table class="audit-table"><thead><tr>${heads.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
}
const sizeOf = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(0.1, n / 1024).toFixed(1) + " KB");
const dayOf = (s) => (s ? String(s).slice(0, 10) : "");
const whenOf = (s) => (s ? String(s).slice(0, 16).replace("T", " ") : "");

// ── Get started ────────────────────────────────────────────────────────────────
const STEP_WORDS = {
  identity: ["Say what the building is", "Its name, and the namespace its model is written in.", "Fill in below", "start"],
  ontology: ["Add its model", "Floors, rooms, equipment and sensors: a Brick file you have, or three lists you fill in.", "Open Model", "model"],
  timeseries: ["Connect its readings", "Send exports of readings, or connect the database that holds them.", "Open Readings", "readings"],
  documents: ["Add records and documents", "Contracts, maintenance, policies, manuals.", "Open Records", "records"],
  floor_plans: ["Add a drawing of each floor", "PDF, DWG or DXF: for areas, neighbours and routes.", "Open Files", "files"],
};
const THEN_STEPS = [
  ["opening", "Set the opening hours", "So that \"is it open?\" and \"out of hours\" have a meaning."],
  ["access", "Say who may see what", "Rules for each role, and how many rooms a figure must cover."],
  ["users", "Create accounts", "One for each person, with the role that fits."],
  ["ask", "Try some questions", "See each answer with the sources it came from."],
  ["people", "Look at what was not answered", "The questions people asked that found nothing, and where to add it."],
];
const ABILITY_WORDS = {
  readings: "Tell a reading", ranking: "Compare rooms", predict: "Look ahead", detect: "Find unusual readings",
  diagnose: "Look for a cause", bookings: "Room bookings", workorders: "Maintenance jobs", access_counts: "Counts at the doors",
  compliance_register: "Checks that are due", wayfinding: "The way to a room", privacy_policies: "Rules for each role",
};
const WEIGHT_WORDS = { stops: ["bad", "Nothing can be answered"], misleads: ["warn", "Answers may be wrong"], narrows: ["", "Fewer questions can be answered"] };

async function loadStart() {
  loadBuildingConfig();
  bZones();
  if (state.token) modelLine().then((html) => { $("start-llm").innerHTML = html; }, () => {});
  fill("start-steps", async () => stepsPage(await must("onboarding/status?part=steps")));
  fill("start-able", async () => ablePage((await must("onboarding/status?part=abilities")).capabilities || []));
  fill("start-fix", async () => fixPage((await must("onboarding/status?part=read_back")).read_back));
}
/** Said only when the language model does not answer: with it silent, no question gets an answer. */
async function modelLine() {
  const c = await must("ai-config"), p = c.model_provider;
  const model = { local: c.ollama_model, cloud: c.ollama_cloud_model, hosted: c.hosted_llm_model, openai: c.openai_model }[p];
  const { body } = await api(ADMIN + "ai-config/test", { method: "POST", body: JSON.stringify({ provider: p }) });
  const known = (body.data || {}).models || [];
  const has = !known.length || known.some((n) => n === model || n === `${model}:latest`);
  if (body.success && has) return "";
  const why = body.success ? `${providerLabel(p)} does not have the model <code>${esc(model)}</code>.` : `${providerLabel(p)}: ${esc(bSaid(body))}.`;
  const pull = body.success && p === "local" ? ` Get it with <code>ollama pull ${esc(model)}</code>, or choose another.` : "";
  return `<div class="fixes"><div class="fix"><div class="fix-says"><span class="dot bad"></span>No question can be answered</div>
    <p><b>The language model does not answer.</b> ${why}${pull}</p>
    <button class="btn small" data-goto="ai">Open AI &amp; Models →</button></div></div>`;
}
function stepsPage(d) {
  const done = d.steps.filter((s) => s.done).length;
  const lead = d.can_answer
    ? `<span class="dot ok"></span><b>${esc(d.name || d.building_id)}</b> can answer questions. ${done} of ${d.steps.length} steps are done.`
    : `<span class="dot warn"></span><b>${esc(d.name || d.building_id)}</b> cannot answer questions yet. The steps marked <b>needed</b> come first.`;
  const next = d.steps.find((s) => !s.done);
  const card = (n, title, says, state, detail, button) => `
    <li class="step ${state}">
      <span class="step-n" aria-hidden="true">${state === "done" ? "✓" : n}</span>
      <div class="step-body"><h3>${esc(title)}</h3><p>${esc(says)}</p>${detail ? `<p class="hint">${detail}</p>` : ""}</div>
      ${button}
    </li>`;
  const steps = d.steps.map((s, i) => {
    const [title, says, label, tab] = STEP_WORDS[s.key] || [s.label, "", "Open", "files"];
    const need = s.blocking && !s.done ? '<b class="need">needed</b> · ' : "";
    return card(i + 1, title, says, s.done ? "done" : s === next ? "next" : "", need + esc(s.detail) + (s.hint ? `<br>${esc(s.hint)}` : ""),
      `<button class="btn small ${s === next ? "primary" : "ghost"}" ${tab === "start" ? 'data-b="identity"' : `data-goto="${tab}"`}>${label} →</button>`);
  });
  const has = d.later || {};
  const then = THEN_STEPS.map(([tab, title, says], i) =>
    card(d.steps.length + i + 1, title, says, has[tab] ? "done" : "then", esc(has[tab] || ""), `<button class="btn small ghost" data-goto="${tab}">Open →</button>`));
  return `<p class="lead">${lead}</p><ol class="steps">${steps.join("")}</ol>
    <h3 class="sub">Then</h3><ol class="steps">${then.join("")}</ol>`;
}
function ablePage(list) {
  const order = { unlocked: 0, partial: 1, locked: 2 };
  return `<div class="able">${[...list].sort((a, b) => (order[a.state] ?? 1) - (order[b.state] ?? 1)).map((a) => {
    const open = a.state === "unlocked";
    const ask = /^\(/.test(a.example_question || "") ? "" : `<p class="ask-eg">“${esc(a.example_question)}”</p>`;
    const missing = (a.missing || []).map((m) => (typeof m === "string" ? m : m.what || m.name || JSON.stringify(m)));
    return `<div class="able-card ${open ? "on" : ""}"><h4><span class="dot ${open ? "ok" : "warn"}"></span>${esc(ABILITY_WORDS[a.name] || inWords(a.name))}</h4>${ask}
      <p class="hint">${esc(a.why || "")}${missing.length ? `<br><b>Still needed:</b> ${esc(missing.join("; "))}` : ""}</p></div>`;
  }).join("")}</div>`;
}
function fixPage(r) {
  if (!r) return '<p class="hint">Nothing could be read yet: the model comes first.</p>';
  const held = [[r.floors, "floor"], [r.rooms, "room"], [r.equipment, "piece of equipment", "pieces of equipment"], [r.sensors_with_readings, "sensor"]]
    .map(([n, one, many]) => plural(n, one, many)).join(", ");
  if (!r.rooms && !r.sensors_with_readings && !r.equipment) return '<p class="hint">There is no model yet. What to put right is listed here once there is one.</p>';
  const list = r.to_put_right || [];
  return `<p>Read from the model: <b>${held}</b>.${r.opening_hours ? ` Open ${esc(r.opening_hours)}.` : ""}</p>` +
    (list.length ? `<div class="fixes">${list.map((f) => {
      const [dot, says] = WEIGHT_WORDS[f.weight] || ["", inWords(f.weight)];
      const eg = (f.for_example || []).slice(0, 5).map((x) => `<code>${esc(x)}</code>`).join(" ");
      return `<div class="fix ${esc(f.weight)}"><div class="fix-says">${dot ? `<span class="dot ${dot}"></span>` : ""}${esc(says)}</div>
        <p><b>${esc(f.what)}</b></p><p>To do: ${esc(f.do)}</p>${eg ? `<p class="hint">For example ${eg}</p>` : ""}</div>`;
    }).join("")}</div>` : '<p><span class="dot ok"></span>Nothing in the model needs putting right.</p>');
}
function bZones() {
  const list = $("zone-list");
  if (list.children.length || !Intl.supportedValuesOf) return;
  list.innerHTML = Intl.supportedValuesOf("timeZone").map((z) => `<option value="${z}">`).join("");
  $("nb-zone").value ||= Intl.DateTimeFormat().resolvedOptions().timeZone || "";
}
/** The commands that start another building's folder. They run on the computer that has the repository. */
function newBuilding() {
  const id = $("nb-id").value.trim(), name = $("nb-name").value.trim(), zone = $("nb-zone").value.trim(), ns = $("nb-ns").value.trim();
  const wrong = [];
  if (!/^[a-z][a-z0-9_]{1,30}$/.test(id) || id === "input") wrong.push("The short name is small letters, digits and underscores, and starts with a letter.");
  if (!name || /["`$\\]/.test(name)) wrong.push("Give the building's name, without quotation marks.");
  if (!/^[A-Za-z_]+(\/[A-Za-z0-9_+-]+)*$/.test(zone)) wrong.push("Write the timezone as Europe/London.");
  if (ns && !/^https?:\/\/[^\s"`$\\]+[#/]$/.test(ns)) wrong.push("The namespace is a web address that ends with # or /.");
  const lines = [
    `python scripts/new_building.py ${id} --name "${name}" --timezone ${zone}${ns ? ` --namespace "${ns}"` : ""}`,
    "docker compose down", `python scripts/use_building.py ${id}`, "docker compose up -d"];
  $("nb-out").innerHTML = wrong.length ? linesOf("bad", wrong) : `
    <ol class="cmds">
      <li>Make its folder, with passwords of its own:<pre>${esc(lines[0])}</pre>
        <span class="hint">It names the file with the console's password, and any setting it could not know.</span></li>
      <li>Stop this building, put its files away and take out the new one's:<pre>${esc(lines.slice(1, 3).join("\n"))}</pre></li>
      <li>Start:<pre>${esc(lines[3])}</pre></li>
      <li>Open this console again, sign in with the new password, and go on here with step 1.</li>
    </ol>
    <button class="btn small" data-b="copy" data-text="${esc(lines.join("\n"))}">Copy the commands</button>
    <p class="hint">Run them in OntoSage's folder. This building's files and readings stay as they are;
      <code>python scripts/use_building.py ${esc(($("bldg-id") || {}).value || "its id")}</code> brings it back.</p>`;
}

// ── Files ──────────────────────────────────────────────────────────────────────
const APPLIES = { now: "at once", restart: "after a restart", recreate: "after the services are made again" };
async function loadFiles(quiet) {
  await fill("files-body", async () => {
    const [files, docs] = await Promise.all([must("files"), must("documents").catch(() => ({}))]);
    // A document without text in the index answers nothing (a scanned PDF): say so in its row.
    files.silent = new Set((docs.documents || []).filter((d) => d.indexed === false).map((d) => "documents/" + d.filename));
    bState.files = files;
    return filesPage();
  }, quiet);
  loadPlans();
}
/** The rooms read from each floor's drawings, and those the model does not know. */
async function loadPlans(again) {
  if (again) $("plans-body").innerHTML = '<p class="hint"><span class="dot warn"></span>Reading the drawings. A large one takes about a minute…</p>';
  try {
    const { floors } = await must("drawings" + (again ? "/read" : ""), again ? { method: "POST" } : undefined);
    $("plans").hidden = !floors.length;
    $("plans-body").innerHTML = tableOf(["Floor", "Drawings", "Rooms", "In the model", "Area"], floors.map((f) => `<tr><td>${esc(f.label || f.floor)}</td>
      <td class="mono">${f.drawings.map(esc).join("<br>")}</td><td class="num">${f.rooms}</td>
      <td>${f.found === f.rooms ? '<span class="dot ok"></span>all of them' : `<details class="more"><summary><span class="dot warn"></span>${f.found} of ${f.rooms}</summary>Not in the model by these names: ${f.not_found.map(esc).join(", ")}${f.rooms - f.found > f.not_found.length ? " …" : ""}</details>`}</td>
      <td class="num">${f.area_m2 ? f.area_m2.toLocaleString() + " m²" : '<span class="hint">not measured</span>'}</td></tr>`));
  } catch (e) { $("plans").hidden = false; $("plans-body").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}
function fileRow(f) {
  return `<tr data-file="${esc(f.name)}"><td class="mono">${esc(f.name)}</td><td>${esc(f.title)}${bState.files.silent.has(f.name) ? ' <span class="chip sim" title="It has no text that can be searched. A scanned PDF needs its text recognised first.">not searchable</span>' : ""}</td><td class="num">${sizeOf(f.bytes)}</td><td>${esc(dayOf(f.changed))}</td>
    <td class="acts">${f.edit ? `<button class="btn tiny" data-b="file-open" data-name="${esc(f.name)}">Edit</button>` : ""}
      <button class="btn tiny ghost" data-b="file-get" data-name="${esc(f.name)}">Download</button>
      <button class="btn tiny ghost" data-b="file-swap" data-name="${esc(f.name)}">Replace</button>
      ${f.remove ? `<button class="btn tiny danger" data-b="file-drop" data-name="${esc(f.name)}">Remove</button>` : ""}</td></tr>`;
}
function filesPage() {
  const d = bState.files;
  const want = ($("files-filter").value || "").trim().toLowerCase();
  const hit = (f) => !want || [f.name, f.title].join(" ").toLowerCase().includes(want);
  const parts = d.groups.map((g) => {
    const held = d.files.filter((f) => f.group === g.id && hit(f));
    const none = d.can_add.filter((f) => f.group === g.id && hit(f));
    if (!held.length && !none.length) return "";
    const rows = held.map(fileRow);
    const add = none.map((f) => `<div class="db-row"><span><b>${esc(f.title)}</b> <code>${esc(f.name)}</code>${f.needed === "yes" ? ' <b class="need">needed</b>' : ""}<br><span class="hint">${esc(f.gives)}</span></span>
      ${f.start ? `<button class="btn tiny primary" data-b="file-start" data-name="${esc(f.name)}">Write it here</button>` : '<span class="hint">Send it at the top of this page.</span>'}</div>`).join("");
    return `<details class="fgroup" ${want || held.length <= 12 ? "open" : ""}><summary><b>${esc(g.title)}</b> <span class="chip">${plural(held.length, "file")}</span> <span class="hint">${esc(g.about)}</span></summary>
      ${rows.length ? tableOf(["File", "What it is", "Size", "Changed", ""], rows, "tall") : ""}
      ${add ? `<h4 class="sub">Can be added</h4>${add}` : ""}</details>`;
  }).join("");
  const others = d.others.filter((f) => hit({ ...f, title: "" }));
  const gone = (d.removed || []).filter((f) => hit({ ...f, title: "" }));
  const back = gone.length ? `<details class="fgroup"><summary><b>Taken away</b> <span class="chip">${plural(gone.length, "file")}</span> <span class="hint">Kept, and can be put back.</span></summary>
    ${gone.map((f) => `<div class="db-row"><span class="mono">${esc(f.name)}</span><span class="hint">removed ${esc(whenOf(f.replaced))}</span><button class="btn tiny" data-b="file-undo" data-name="${esc(f.name)}" data-version="${esc(f.id)}">Put back</button></div>`).join("")}</details>` : "";
  return (parts || '<p class="hint">No file has that in its name.</p>') + back + (others.length
    ? `<p class="hint">Also in the folder, and not read by OntoSage: ${others.map((f) => `<code>${esc(f.name)}</code>`).join(" ")}</p>` : "");
}
function sentPage(list) {
  return `<div class="results">${list.map((f) => `<div class="result ${f.ok ? "ok" : "bad"}"><span class="dot ${f.ok ? "ok" : "bad"}"></span><b>${esc(f.name || f.sent)}</b>
    <span class="hint">${f.ok ? `saved, applies ${APPLIES[f.applies] || "at once"}` : "not taken"}</span>${linesOf("bad", f.wrong)}${linesOf("", f.notes)}</div>`).join("")}</div>`;
}
/** What saving a file asks for next: nothing, or a restart. */
function afterSave(list) {
  if (list.some((f) => f.ok && f.applies === "restart")) showRecreateNotice("Saved. Restart the service to apply it.");
}
async function sendFiles(files, name) {
  if (!files.length) return;
  $("files-out").innerHTML = `<p class="hint"><span class="dot warn"></span>Sending ${plural(files.length, "file")}. A large drawing takes about a minute to read…</p>`;
  const fields = { files: [...files] };
  if (name) fields.name = name;
  else if ($("files-floor").value !== "") fields.floor = $("files-floor").value;
  try {
    const body = await sendForm("files/upload", fields);
    const list = body.data.files || [];
    if (!list.length) throw new Error(bSaid(body));
    $("files-out").innerHTML = sentPage(list);
    afterSave(list);
  } catch (e) { $("files-out").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
  $("files-floor").value = "";
  loadFiles(true);
  whenIndexed();
}
/** Look at the list again once the documents that were sent have been indexed. */
async function whenIndexed() {
  for (let i = 0; i < 40; i++) {
    await new Promise((r) => setTimeout(r, 3000));
    try {
      const jobs = (await must("reindex")).jobs || [];
      if (jobs.some((j) => !j.finished_at)) continue;
    } catch (_) { return; }
    if (currentTab === "files") loadFiles(true);
    return;
  }
}
async function openFile(name, start) {
  const what = start ? "start" : "text";
  try {
    const d = await must(`files/${what}?name=${enc(name)}`);
    $("file-name").textContent = d.name;
    $("file-gives").textContent = d.gives || (bState.files.can_add.find((f) => f.name === name) || {}).gives || "";
    $("file-text").value = d.text;
    $("file-out").innerHTML = start ? '<p class="hint">This is a first version to change. Nothing is saved yet.</p>' : "";
    const olds = d.versions || [];
    $("file-olds").innerHTML = olds.length ? `<label class="inline">Earlier versions
      <select id="file-version">${olds.map((v) => `<option value="${esc(v.id)}">until ${esc(whenOf(v.replaced))}</option>`).join("")}</select></label>
      <button class="btn small ghost" data-b="file-old">Download it</button><button class="btn small ghost" data-b="file-back">Put it back</button>` : "";
    open("file-modal");
  } catch (e) { toast(e.message, "err"); }
}
async function checkFile() {
  try {
    const d = await must("files/check", { method: "POST", body: JSON.stringify({ name: $("file-name").textContent, text: $("file-text").value }) });
    $("file-out").innerHTML = (d.ok ? '<p><span class="dot ok"></span>It can be saved.</p>' : '<p><span class="dot bad"></span>It cannot be used as it is:</p>') + linesOf("bad", d.wrong) + linesOf("", d.notes);
  } catch (e) { $("file-out").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}
async function saveFile(send) {
  $("file-out").innerHTML = '<p class="hint"><span class="dot warn"></span>Saving…</p>';
  try {
    const { body } = await send();
    const d = body.data || {};
    if (!body.success) { $("file-out").innerHTML = '<p><span class="dot bad"></span>Not saved:</p>' + linesOf("bad", d.wrong && d.wrong.length ? d.wrong : [bSaid(body)]); return; }
    closeModals();
    toast(`${d.name} saved`, "ok");
    $("files-out").innerHTML = sentPage([d]);
    afterSave([d]);
    loadFiles(true);
  } catch (e) { $("file-out").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

// ── Model (from lists) ─────────────────────────────────────────────────────────
async function loadModel() {
  await fill("model-body", async () => modelPage(await must("model-lists")));
}
function modelPage(d) {
  const kinds = ["rooms", "equipment", "sensors"];
  const tiles = ["floors", ...kinds].map((k) => {
    const mine = d.counts[k];
    return `<div class="tile"><div class="tile-n">${Number((d.elsewhere[k] || 0) + (mine || 0)).toLocaleString()}</div><div>${inWords(k)}</div>
      <div class="hint">${mine === undefined ? "" : mine ? `${mine} from your lists` : "none from lists"}</div></div>`;
  }).join("");
  const held = kinds.filter((k) => (d.lists[k] || []).length).map((k) => {
    const cols = d.columns[k].map((c) => c.name);
    return `<details class="fgroup"><summary><b>${inWords(k)}</b> <span class="chip">${d.lists[k].length}</span></summary>${tableOf(cols.map(inWords), d.lists[k].slice(0, 200).map((r) => `<tr>${cols.map((c) => `<td>${esc(r[c] ?? "")}</td>`).join("")}</tr>`), "tall")}</details>`;
  }).join("");
  const words = kinds.map((k) => `<details class="fgroup"><summary><b>${inWords(k)}</b> <span class="hint">the columns, and the ${d.words[k].length} kinds that are known</span></summary>
      ${tableOf(["Column", "What to write in it"], d.columns[k].map((c) => `<tr><td>${esc(inWords(c.name))}${c.needed ? ' <b class="need">needed</b>' : ""}</td><td>${esc(c.says)}</td></tr>`))}
      <p class="words">${d.words[k].map((w) => `<span class="chip">${esc(w)}</span>`).join(" ")}</p></details>`).join("");
  const stores = d.stores.length ? `<p class="hint">Stores a sensor's readings can be in: ${d.stores.slice(0, 30).map((s) => `<code>${esc(s)}</code>`).join(" ")}</p>`
    : '<p class="hint">No store of readings is set up yet. Connect one on <button class="link" data-goto="databases">Databases</button>.</p>';
  return `<div class="tiles">${tiles}</div>${held ? `<h3 class="sub">What you sent</h3>${held}` : ""}<h3 class="sub">What the lists understand</h3>${words}${stores}`;
}
async function sendModel(save) {
  const files = [...$("model-files").files];
  if (!files.length) return toast("Choose the filled-in lists first", "err");
  $("model-out").innerHTML = '<p class="hint"><span class="dot warn"></span>Reading the lists…</p>';
  try {
    const { data: d } = await sendForm("model-lists", { files, save });
    if (!d.counts) throw new Error("The lists could not be read.");
    const held = ["rooms", "equipment", "sensors"].map((k) => plural(d.counts[k], k === "equipment" ? "piece of equipment" : k.slice(0, -1), k === "equipment" ? "pieces of equipment" : k)).join(", ");
    $("model-out").innerHTML = (d.ok
      ? `<p><span class="dot ok"></span>${d.saved ? `Saved: ${held}. They can be asked about now.` : `Nothing is wrong: ${held}. Nothing is saved yet.`}</p>`
      : `<p><span class="dot bad"></span>${plural(d.wrong_count || d.wrong.length, "line")} to put right. Nothing is saved.</p>`) + linesOf("bad", d.wrong) + linesOf("", d.notes) +
      (d.text ? `<details class="fgroup"><summary>The model this makes (<code>${esc(d.file)}</code>)</summary><pre class="ttl">${esc(d.text.slice(0, 20000))}</pre></details>` : "");
    if (d.saved) { $("model-files").value = ""; loadModel(); }
  } catch (e) { $("model-out").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}

// ── Records ────────────────────────────────────────────────────────────────────
async function loadRecords() {
  if (bState.register) return openRegister(bState.register.kind);
  await fill("records-body", async () => { bState.registers = (await must("registers")).registers; return recordsPage(); });
}
function recordsPage() {
  const want = ($("records-filter").value || "").trim().toLowerCase();
  const list = bState.registers.filter((r) => !want || [r.title, r.kind].join(" ").toLowerCase().includes(want));
  const card = (r) => `<button class="rec" data-b="reg-open" data-kind="${esc(r.kind)}"><b>${esc(r.title)}</b><span class="hint">${r.rows ? plural(r.rows, "row") : "empty"}${r.to_fill_in ? `, ${r.to_fill_in} to fill in` : ""}</span></button>`;
  const held = list.filter((r) => r.rows), none = list.filter((r) => !r.rows);
  return (held.length ? `<h3 class="sub">Kept for this building</h3><div class="recs">${held.map(card).join("")}</div>` : "") +
    (none.length ? `<h3 class="sub">Can be added</h3><div class="recs">${none.map(card).join("")}</div>` : "") ||
    '<p class="hint">No kind of record has that in its name. Anything else goes in as a document, on Files.</p>';
}
async function openRegister(kind) {
  $("records-tools").hidden = true;
  await fill("records-body", async () => { bState.register = await must(`registers/${enc(kind)}`); return registerPage(bState.register); });
}
function registerPage(r) {
  const cols = r.columns.map((c) => c.name);
  const rows = r.rows.map((x) => `<tr>${cols.map((c) => `<td>${esc(x[c] ?? "")}</td>`).join("")}</tr>`);
  const field = (c) => `<label>${esc(inWords(c.name))}${c.needed ? " *" : ""}${c.choices.length
    ? `<select data-col="${esc(c.name)}"><option value=""></option>${c.choices.map((x) => `<option>${esc(x)}</option>`).join("")}</select>`
    : `<input data-col="${esc(c.name)}" placeholder="${esc(c.says)}" />`}</label>`;
  return `<button class="link" data-b="reg-back">← All records</button>
    <div class="section-head"><h2>${esc(r.title)}</h2><div class="head-actions">
      <button class="btn small" data-b="reg-form" data-as="xlsx">Download as Excel</button><button class="btn small ghost" data-b="reg-form" data-as="csv">as CSV</button></div></div>
    <p class="hint big">Fill in the form, then send it here. The first column names a row: a row with the same name takes the place of the one that is there.</p>
    <div class="panel"><div class="sendline"><input type="file" id="reg-file" accept=".xlsx,.csv" aria-label="The filled-in form" />
      <label class="inline"><input type="radio" name="reg-how" value="" checked /> this is the whole register</label>
      <label class="inline"><input type="radio" name="reg-how" value="add" /> add to what is there</label>
      <button class="btn small ghost" data-b="reg-check">Check</button><button class="btn small primary" data-b="reg-save">Save</button></div>
      <details class="fgroup"><summary>About this register</summary><div class="form-grid">${r.about.map((a) => `<label>${esc(a.says)}<input data-about="${esc(a.name)}" value="${esc(a.value || "")}" /></label>`).join("")}</div></details>
      <div id="reg-out" aria-live="polite"></div></div>
    <details class="fgroup"><summary><b>Add or change one row</b></summary><div class="form-grid" id="reg-row">${r.columns.map(field).join("")}</div>
      <button class="btn small primary" data-b="reg-row">Save this row</button></details>
    <h3 class="sub">${plural(r.row_count, "row")}${r.row_count > r.rows.length ? `, the first ${r.rows.length} shown` : ""}</h3>
    ${rows.length ? tableOf(cols.map(inWords), rows, "tall wide") : '<p class="hint">None yet.</p>'}`;
}
const WHICH_DATES = (action) => `<p>A date in it can be read two ways. Say which: <button class="btn tiny" data-b="${action}" data-as="day-first">the day comes first</button> <button class="btn tiny" data-b="${action}" data-as="month-first">the month comes first</button></p>`;
function takenPage(d) {
  if (d.ok === undefined) return "";
  if (d.ask_dates) return WHICH_DATES("reg-dates");
  const change = [["new", d.new], ["changed", d.changed], ["taken away", d.gone]].filter(([, n]) => n).map(([w, n]) => `${n} ${w}`).join(", ") || "no change";
  return (d.ok ? `<p><span class="dot ok"></span>${d.saved ? "Saved" : "Nothing is wrong"}: ${plural(d.rows, "row")} (${change}).${d.saved ? " The text is searched again within a minute." : " Nothing is saved yet."}</p>`
    : '<p><span class="dot bad"></span>To put right. Nothing is saved.</p>') + linesOf("bad", d.wrong) + linesOf("", d.notes);
}
async function sendRegister(save, dates = "") {
  bState.regSave = save;
  const file = $("reg-file").files[0];
  if (!file) return toast("Choose the filled-in form first", "err");
  const about = {};
  document.querySelectorAll("[data-about]").forEach((i) => (about[i.dataset.about] = i.value));
  const add = document.querySelector('[name="reg-how"]:checked').value === "add";
  const kind = bState.register.kind;
  try {
    const send = (really) => sendForm(`registers/${enc(kind)}`, { file, add, save: really, about: JSON.stringify(about), dates });
    let { data: d } = await send(false);
    if (d.ok === undefined) throw new Error("The form could not be read.");
    if (save && d.ok) {
      if (d.gone && !confirm(`${plural(d.gone, "row")} of the present register ${d.gone === 1 ? "is" : "are"} not in this form and will be taken away. Save?`)) return;
      d = (await send(true)).data;
    }
    if (d.saved) { await openRegister(kind); toast("Register saved", "ok"); }
    $("reg-out").innerHTML = takenPage(d);
  } catch (e) { $("reg-out").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}
async function saveRow() {
  const row = {};
  document.querySelectorAll("#reg-row [data-col]").forEach((i) => { if (i.value.trim()) row[i.dataset.col] = i.value.trim(); });
  const kind = bState.register.kind;
  try {
    const d = await must(`registers/${enc(kind)}/row`, { method: "POST", body: JSON.stringify({ row }) });
    if (d.saved) { await openRegister(kind); toast("Row saved", "ok"); }
    $("reg-out").innerHTML = takenPage(d);
    if (!d.saved) $("reg-out").scrollIntoView({ block: "center" });
  } catch (e) { toast(e.message, "err"); }
}

// ── Readings ───────────────────────────────────────────────────────────────────
const JOB_WORDS = { looking: "Reading the files…", loading: "Loading the readings…", ready: "Read. Nothing is loaded yet.", loaded: "Loaded.", failed: "It could not be read." };
async function loadReadings() {
  bZones();
  await fill("readings-known", async () => {
    bState.sensors = await must("readings/sensors");
    $("rd-zone").value ||= bState.sensors.timezone || "";
    $("sensor-list").innerHTML = bState.sensors.names.slice(0, 5000).map((n) => `<option value="${esc(n)}">`).join("");
    return bState.sensors.names.length
      ? `<p class="hint">The model has ${plural(bState.sensors.names.length, "sensor")} that say where their readings are kept.</p>`
      : '<p><span class="dot warn"></span>The model has no sensor that says where its readings are kept, so no reading can be placed. Add the sensors on <button class="link" data-goto="model">Model</button> first.</p>';
  });
}
async function sendReadings() {
  const files = [...$("rd-files").files];
  if (!files.length) return toast("Choose the exports first", "err");
  $("rd-out").innerHTML = '<p class="hint"><span class="dot warn"></span>Sending…</p>';
  try {
    const body = await sendForm("readings", { files, zone: $("rd-zone").value.trim(), dates: $("rd-dates").value });
    if (!body.success) throw new Error(bSaid(body));
    followJob(body.data);
  } catch (e) { $("rd-out").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
}
async function followJob(d) {
  bState.job = d;
  $("rd-out").innerHTML = jobPage(d);
  if (d.state !== "looking" && d.state !== "loading") return;
  clearTimeout(followJob._t);
  followJob._t = setTimeout(async () => {
    try { followJob(await must(`readings/${enc(d.id)}`)); }
    catch (e) { $("rd-out").innerHTML = `<p class="err">${esc(e.message)}</p>`; }
  }, 1500);
}
/** What was read of one file, a line for each thing; the file's name is beside it already. */
const saidOf = (f) => [].concat(f.said || []).map((s) => esc(s.startsWith(f.name + ": ") ? s.slice(f.name.length + 2) : s.trim())).join("<br>");
function jobPage(d) {
  const busy = d.state === "looking" || d.state === "loading";
  const dot = busy ? "warn" : d.state === "failed" ? "bad" : "ok";
  let out = `<div class="panel"><p><span class="dot ${dot}"></span><b>${JOB_WORDS[d.state] || esc(d.state)}</b> <span class="hint">${d.seconds} s</span></p>`;
  if (d.error) out += `<p class="err">${esc(d.error)}</p>`;
  if (busy) return out + (d.said || []).slice(-3).map((s) => `<p class="hint">${esc(s)}</p>`).join("") + "</div>";
  (d.files || []).forEach((f) => {
    out += `<div class="result ${f.ok ? "ok" : "bad"}"><span class="dot ${f.ok ? "ok" : "bad"}"></span><b>${esc(f.name)}</b> <span class="hint">${saidOf(f)}</span>
      ${f.ask_dates ? WHICH_DATES("rd-dates") : ""}</div>`;
  });
  if (d.files) out += `<p>${plural(d.readings, "reading")} of ${plural(d.sensors, "sensor")} ${d.state === "loaded" ? "are in the store" : "can be loaded"}.</p>`;
  const stores = Array.isArray(d.stores) ? d.stores : Object.entries(d.stores || {}).map(([store, n]) => ({ store, n }));
  if (stores.length) out += `<p class="hint">Into ${stores.map((s) => `<code>${esc(typeof s === "string" ? s : s.store)}</code>${s.n ? ` (${typeof s.n === "number" ? s.n.toLocaleString() : esc(String(s.n))})` : ""}`).join(", ")}</p>`;
  (d.refused || []).forEach((r) => (out += `<p class="err">Not into <code>${esc(r.store)}</code>: ${esc(r.why)}</p>`));
  if (d.unplaced_count) {
    out += `<h4 class="sub">${plural(d.unplaced_count, "name")} that no sensor has</h4><p class="hint">Say which sensor each one is, or leave it empty and its readings stay out.</p>
      <div class="names">${d.unplaced.slice(0, 40).map((u) => `<label class="name-row"><code>${esc(u.said)}</code><input list="sensor-list" data-said="${esc(u.said)}" value="${esc((d.names || {})[u.said] || "")}" placeholder="${u.nearest ? "perhaps " + esc(u.nearest) : "the sensor's name"}" /></label>`).join("")}</div>
      <div class="sendline"><button class="btn small" data-b="rd-names">Look again with these names</button>
      <button class="btn small ghost" data-b="rd-names-get">Download as a list</button><input type="file" id="rd-names-file" accept=".csv,.xlsx" hidden /><button class="btn small ghost" data-b="rd-names-send">Send the completed list</button></div>`;
  }
  if (d.state === "ready") out += `<div class="sendline"><button class="btn primary" data-b="rd-load" ${d.can_load ? "" : "disabled"}>Load the readings</button>
    <span class="hint">${d.can_load ? "A reading that is there already is not added twice." : "Put right what is marked above first."}</span></div>`;
  return out + "</div>";
}
async function jobAgain(change) {
  try { followJob(await must(`readings/${enc(bState.job.id)}`, { method: "POST", body: JSON.stringify(change) })); }
  catch (e) { toast(e.message, "err"); }
}
function namesGiven() {
  const names = { ...(bState.job.names || {}) };
  document.querySelectorAll("[data-said]").forEach((i) => { if (i.value.trim()) names[i.dataset.said] = i.value.trim(); else delete names[i.dataset.said]; });
  return names;
}

// ── Opening hours ──────────────────────────────────────────────────────────────
async function loadOpening() {
  await fill("opening-body", async () => openingPage(await must("opening")));
}
function showOpening(d) {
  $("opening-body").innerHTML = openingPage({ ...d, places: d.places || (bState.opening || {}).places || [] });
}
const weekOf = (week) => `<ul class="week">${(week || []).map((w) => { const [day, ...rest] = w.split(": "); return `<li><b>${esc(day)}</b><span>${esc(rest.join(": "))}</span></li>`; }).join("")}</ul>`;
function openingPage(d) {
  bState.opening = d;
  const named = Object.fromEntries((d.places || []).map((p) => [p.iri, p.name]));
  const rows = (d.closures || []).map((c) => `<tr><td>${esc(c.title)}</td><td>${esc(whenOf(c.start))}</td><td>${esc(whenOf(c.end))}</td><td>${esc(named[c.of] || "The whole building")}</td><td>${esc(c.reason || "")}</td>
    <td class="acts">${c.editable ? `<button class="btn tiny" data-b="shut-edit" data-id="${esc(c.id)}">Change</button> <button class="btn tiny danger" data-b="shut-drop" data-id="${esc(c.id)}">Remove</button>` : `<span class="hint" title="Change it there">in ${esc(c.file)}</span>`}</td></tr>`);
  const places = (kind, label) => { const some = (d.places || []).filter((p) => p.kind === kind); return some.length ? `<optgroup label="${label}">${some.map((p) => `<option value="${esc(p.iri)}">${esc(p.name)}</option>`).join("")}</optgroup>` : ""; };
  return `<div class="two"><div><div class="section-head"><h2>A normal week</h2></div>
      <label class="stack">Hours <input id="op-hours" value="${esc(d.hours || "")}" placeholder="Mon-Fri 07:00-22:00; Sat-Sun 08:00-18:00" /></label>
      <p class="hint">Write days and times, with a semicolon between parts. A day that is not named is a day on which it is shut.</p>
      <button class="btn small primary" data-b="op-save">Save the hours</button></div>
    <div><p class="hint">Read as:</p><div id="op-week">${d.week && d.week.length ? weekOf(d.week) : '<p class="hint">No hours are set. OntoSage says so when it is asked.</p>'}</div></div></div>
    <div class="section-head"><h2>Closures</h2><button class="btn small" data-b="shut-new">+ Add a closure</button></div>
    <p class="hint">A holiday, or a floor or room that is shut for a time. Times are the building's own${d.timezone ? ` (${esc(d.timezone)})` : ""}.</p>
    <form class="panel" id="shut-form" hidden><input type="hidden" id="sh-id" /><div class="form-grid">
      <label>What it is <input id="sh-title" placeholder="Winter closure" /></label><label>What is shut <select id="sh-of"><option value="">The whole building</option>${places("floor", "Floors")}${places("room", "Rooms")}</select></label>
      <label>From <input id="sh-start" type="datetime-local" /></label><label>Until <input id="sh-end" type="datetime-local" /></label>
      <label class="wide-field">Why <input id="sh-reason" placeholder="University closure" /></label></div>
      <div class="sendline"><button type="button" class="btn small primary" data-b="shut-save">Save the closure</button><button type="button" class="btn small ghost" data-b="shut-hide">Cancel</button></div></form>
    ${rows.length ? tableOf(["What", "From", "Until", "Where", "Why", ""], rows) : '<p class="hint">None.</p>'}`;
}
function shutForm(c) {
  $("shut-form").hidden = false;
  [["id", ""], ["title", ""], ["of", ""], ["start", ""], ["end", ""], ["reason", ""]].forEach(([k]) => ($("sh-" + k).value = (c && c[k]) || ""));
  if (c) { $("sh-start").value = (c.start || "").slice(0, 16); $("sh-end").value = (c.end || "").slice(0, 16); }
  $("sh-title").focus();
}
async function openingDo(done, path, opts) {
  try { showOpening(await must(path, opts)); toast(done, "ok"); }
  catch (e) { toast(e.message, "err"); }
}

// ── Access rules ───────────────────────────────────────────────────────────────
const RULE_FIELDS = [
  ["id", "Short name", "text", "Letters, digits and underscores: policy_visitor"],
  ["role", "For which role", "role", "The role of the account that asks"],
  ["scope_spaces", "Where it holds", "scope", ""],
  ["min_sensors", "Sensors behind a figure, at least", "number", "For readings that show whether people are there"],
  ["min_spaces", "Rooms behind a figure, at least", "number", "For readings that show whether people are there"],
  ["tiers", "How fine a reading may be", "fine", "The shortest time one value stands for"],
  ["rate_max", "Questions, at most", "number", "0 is no limit"],
  ["rate_window_min", "within this many minutes", "number", "0 is no limit"],
  ["comment", "Why this rule exists", "wide", ""],
];
const FINE = ["0:1", "0:300", "0:900", "0:3600", "0:86400"]; // age in minutes : seconds for one value
const roleName = (r) => ({ "*": "Everyone", readonly: "Read only" }[r] || inWords(r));
const placeName = (s) => ({ any: "Everywhere", own: "Their own rooms", public: "Public rooms" }[s] || inWords(s));
const spanOf = (s) => { const [n, w] = s >= 86400 ? [s / 86400, "day"] : s >= 3600 ? [s / 3600, "hour"] : s >= 60 ? [s / 60, "minute"] : [s, "second"]; return n === 1 ? w : `${+n.toFixed(1)} ${w}s`; };
/** "15:5,60:60" in words: how far back, and how long one value covers there. */
function fineInWords(tiers) {
  const all = String(tiers || "").split(",").map((t) => t.split(":").map(Number)).filter((t) => t.length === 2 && !t.some(isNaN)).sort((a, b) => a[0] - b[0]);
  if (!all.length || (all.length === 1 && all[0][0] === 0 && all[0][1] <= 1)) return "no limit";
  return all.map(([age, res], i) => `${i === all.length - 1 ? (i ? "older" : "always") : `last ${spanOf(age * 60)}`}: one each ${spanOf(res)}`).join("<br>");
}
async function loadAccess() {
  await fill("access-body", async () => { bState.policies = await must("policies"); return accessPage(bState.policies); });
}
const rules = (d) => d.policies.filter((p) => !p.inference_class);
const rolesWithout = (d) => (rules(d).some((p) => p.role === "*") ? [] : d.roles.filter((r) => r !== "*" && !rules(d).some((p) => p.role === r)));
/** Put the rules to work, or stop that; first a rule without limits for the roles that have none. */
async function applyRules(on) {
  const left = on ? rolesWithout(bState.policies) : [];
  if (left.length) {
    if (!confirm(`These roles have no rule and would get no readings: ${left.map(roleName).join(", ")}.\n\nAdd a rule for Everyone, without limits, for the roles that have none of their own?`)) return;
    const { body } = await api(ADMIN + "policies", { method: "POST", body: JSON.stringify({ id: "policy_everyone_else", role: "*", scope_spaces: "any", min_sensors: 1, min_spaces: 1, tiers: "0:1", rate_max: 0, rate_window_min: 0, comment: "Roles without a rule of their own have no limits", acknowledge_weakening: true }) });
    if (!body.success) throw new Error(bSaid(body));
  }
  const { body } = await api(ADMIN + "env", { method: "PUT", body: JSON.stringify({ changes: { PROTECT_ENFORCE: on ? "on" : "off" } }) });
  if (!body.success) throw new Error(bSaid(body));
  showRecreateNotice(on ? "The rules are applied after a restart." : "The rules stop being applied after a restart.");
  loadAccess();
}
function accessPage(d) {
  const mode = { on: '<span class="dot ok"></span>These rules are applied to every answer.', shadow: '<span class="dot warn"></span>These rules are tried on every answer and written to the log. They do not stop an answer yet.' }[d.enforcement_mode]
    || '<span class="dot warn"></span>These rules are written down and are <b>not applied</b> yet.';
  const left = rolesWithout(d);
  const act = d.enforcement_mode === "on"
    ? `<button class="btn small ghost" data-b="rules-off">Stop applying them</button>`
    : rules(d).length ? `<button class="btn small primary" data-b="rules-on">Apply these rules</button>` : "";
  const warn = left.length && rules(d).length ? `<p class="${d.enforcement_mode === "on" ? "err" : "hint"}">No rule for ${left.map(roleName).map(esc).join(", ")}. When rules are applied, a role without one gets no readings. A rule for Everyone covers the roles that have none of their own.</p>` : "";
  const least = (p) => [p.min_sensors > 1 ? plural(p.min_sensors, "sensor") : "", p.min_spaces > 1 ? plural(p.min_spaces, "room") : ""].filter(Boolean).join(", ") || "no limit";
  const rows = d.policies.filter((p) => !p.inference_class).map((p) => `<tr><td><b>${esc(roleName(p.role))}</b><br><span class="hint mono">${esc(p.id)}</span></td><td>${esc(placeName(p.scope_spaces))}</td><td>${least(p)}</td>
    <td>${fineInWords(p.tiers)}</td><td>${p.rate_max ? `${p.rate_max} in ${plural(p.rate_window_min, "minute")}` : "no limit"}</td><td title="${esc(p.comment || "")}">${esc((p.comment || "").replace(/\s*\[authored in .*\]$/, ""))}</td>
    <td class="acts">${p.editable ? `<button class="btn tiny" data-b="rule-edit" data-id="${esc(p.id)}">Change</button> <button class="btn tiny danger" data-b="rule-drop" data-id="${esc(p.id)}">Remove</button>` : ""}</td></tr>`);
  const fixed = d.policies.filter((p) => p.inference_class).map((p) => `<li><b>${esc(inWords(p.inference_class.split(":")[0]))}</b>: refused for ${p.role === "*" ? "everyone" : esc(roleName(p.role))}. <span class="hint">${esc(p.comment || "")}</span></li>`).join("");
  return `<p class="lead">${mode} ${act}</p>${warn}${rows.length ? tableOf(["Role", "Where", "At least", "How fine", "Questions", "Why", ""], rows) : '<p class="hint">No rule yet: every role gets the same answers.</p>'}
    ${fixed ? `<h3 class="sub">Always so</h3><ul class="said">${fixed}</ul><p class="hint">These protect single people and cannot be changed here.</p>` : ""}`;
}
function ruleForm(p) {
  const v = p || { role: "occupant", scope_spaces: "any", min_sensors: 1, min_spaces: 1, tiers: "0:1", rate_max: 0, rate_window_min: 0 };
  const scopes = [...new Set(["any", ...bState.policies.policies.map((x) => x.scope_spaces)])];
  $("rule-fields").innerHTML = RULE_FIELDS.map(([name, label, kind, help]) => {
    const val = esc(v[name] ?? "");
    const pick = (list, words) => `<select data-rule="${name}">${list.map((x) => `<option value="${esc(x)}" ${x === v[name] ? "selected" : ""}>${esc(words(x))}</option>`).join("")}</select>`;
    const input = kind === "role" ? pick(bState.policies.roles, roleName) : kind === "scope" ? pick(scopes, placeName)
      : kind === "fine" ? pick([...new Set([...FINE, v[name] || "0:1"])], (t) => { const w = fineInWords(t).replaceAll("<br>", "; "); return t.includes(",") || w === "no limit" ? inWords(w) : inWords(w.replace("always: one", "one value")); })
      : `<input data-rule="${name}" type="${kind === "number" ? "number" : "text"}" ${kind === "number" ? 'min="0"' : ""} value="${val}" ${p && name === "id" ? "readonly" : ""} />`;
    return `<label class="${kind === "wide" ? "wide-field" : ""}">${label}${input}${help ? `<span class="hint">${esc(help)}</span>` : ""}</label>`;
  }).join("");
  $("rule-err").hidden = true;
  open("rule-modal");
}
async function saveRule(sure) {
  const fields = {};
  document.querySelectorAll("[data-rule]").forEach((i) => (fields[i.dataset.rule] = i.type === "number" ? Number(i.value || 0) : i.value.trim()));
  fields.min_sensors = Math.max(1, fields.min_sensors); fields.min_spaces = Math.max(1, fields.min_spaces);
  try {
    const { body } = await api(ADMIN + "policies", { method: "POST", body: JSON.stringify({ ...fields, acknowledge_weakening: !!sure }) });
    if (body.success) { closeModals(); toast("Rule saved", "ok"); return loadAccess(); }
    const weaker = (body.data || {}).weakened || [];
    if (weaker.length && !sure) {
      if (confirm(`This rule protects less than the one it replaces:\n\n${weaker.join("\n")}\n\nSave it all the same? Your name is written in the log.`)) return saveRule(true);
      return;
    }
    err("rule-err", bSaid(body));
  } catch (e) { err("rule-err", e.message); }
}

// ── Questions & reports ────────────────────────────────────────────────────────
function loadPeople() { loadUnanswered(); loadReports(); }
async function loadReports() {
  await fill("reports-body", async () => { bState.reports = await must(`reports?status=${enc($("rep-status").value)}&sent_by=${$("rep-by").value}`); return reportsPage(bState.reports); });
}
async function loadUnanswered() {
  await fill("unanswered-body", async () => {
    const d = await must(`unanswered?days=${$("un-days").value}`);
    const lead = `<p>${plural(d.asked, "question")} asked in ${plural(d.days, "day")}${d.with_outcome < d.asked ? `; what became of them was kept for ${Number(d.with_outcome).toLocaleString()}` : ""}. ${d.fell_short ? `<b>${plural(d.fell_short, "question")}</b> of these got no answer, or half of one.` : "Each of these got an answer."}</p>`;
    if (!d.questions.length) return lead;
    return lead + tableOf(["Question", "Asked", "Last", "Why", "What helps"], d.questions.map((q) => `<tr><td>${esc(q.question)}</td><td class="num">${q.times}</td><td class="nowrap">${esc(dayOf(q.last))}</td><td>${esc(q.says)}</td>
      <td>${esc(q.do)}<br><button class="link" data-goto="${esc(q.open)}">Open ${esc((TAB_META[q.open] || [q.open])[0])}</button></td></tr>`), "tall");
  });
}
const STATUS_WORDS = (s) => inWords(String(s).toLowerCase());
function reportsPage(d) {
  if (!d.reports.length) return '<p class="hint">No report with this status.</p>';
  const show = d.reports.slice(0, 100);
  return `${d.reports.length > 100 ? `<p class="hint">The newest 100 of ${d.reports.length} are shown.</p>` : ""}<div class="reports">${show.map((r) => `
    <details class="report" data-report="${esc(r.id)}"><summary><span class="dot ${/RESOLVED|CLOSED/.test(r.status) ? "ok" : /REJECTED/.test(r.status) ? "bad" : "warn"}"></span><b>${esc((r.title || r.description || r.id).replace("[RULE ALERT] ", ""))}</b>
      <span class="chip">${esc(inWords(r.category))}</span>${r.priority ? ` <span class="chip">${esc(STATUS_WORDS(r.priority))}</span>` : ""} <span class="hint">${esc(dayOf(r.created_at))}${r.location && !/^[0-9a-f-]{36}$/i.test(r.location) ? ` · ${esc(r.location)}` : ""}</span></summary>
      ${r.description && r.description !== r.title ? `<p>${esc(r.description)}</p>` : ""}
      <p class="hint">${esc(r.id)}, sent by ${esc(r.reporter_id || "someone who was not signed in")}</p>
      <div class="form-grid"><label>Status <select data-rep="status">${d.statuses.map((s) => `<option value="${esc(s)}" ${s === r.status ? "selected" : ""}>${esc(STATUS_WORDS(s))}</option>`).join("")}</select></label>
        <label>Who looks after it <input data-rep="assignee" value="${esc(r.assignee || "")}" /></label>
        <label class="wide-field">Note <input data-rep="admin_notes" value="${esc(r.admin_notes || "")}" /></label></div>
      <button class="btn small primary" data-b="rep-save" data-id="${esc(r.id)}">Save</button></details>`).join("")}</div>`;
}
async function saveReport(id) {
  const change = {};
  document.querySelectorAll(`[data-report="${CSS.escape(id)}"] [data-rep]`).forEach((i) => (change[i.dataset.rep] = i.value.trim()));
  try { await must(`reports/${enc(id)}`, { method: "PATCH", body: JSON.stringify(change) }); toast("Report saved. Whoever sent it can ask how it stands.", "ok"); loadReports(); }
  catch (e) { toast(e.message, "err"); }
}

// ── On the Overview: how far the building is, and what waits ───────────────────
async function overviewOfBuilding(grid) {
  if (!state.token) return;
  const add = (html) => grid.insertAdjacentHTML("beforeend", html);
  const quietly = async (make) => { try { add(await make()); } catch (_) { /* the page itself says what is wrong */ } };
  await Promise.all([
    quietly(async () => { const d = await must("onboarding/status?part=steps"); return ovTile("Setup", `${d.steps_done}/${d.steps_total}`, d.can_answer ? "it can answer questions" : "a needed step is missing", "▸", d.can_answer ? "ok" : "warn", "start"); }),
    quietly(async () => { const d = await must("reports?status=OPEN"); return ovTile("Open reports", d.reports.length >= 200 ? "200+" : d.reports.length, "sent in the chat", "✉", "", "people"); }),
  ]);
}

// ── Buttons ────────────────────────────────────────────────────────────────────
const attempt = (work) => async (el) => { el.disabled = true; try { await work(el); } catch (e) { toast(e.message, "err"); } finally { el.disabled = false; } };
let swapName = "";
const B_ACTIONS = {
  identity: () => { $("bldg-name").scrollIntoView({ block: "center" }); $("bldg-name").focus(); },
  "new-building": newBuilding,
  copy: (el) => { navigator.clipboard?.writeText(el.dataset.text); toast("Copied", "ok"); },
  "files-pick": () => { swapName = ""; $("files-input").click(); },
  "plans-read": attempt(() => loadPlans(true)),
  "files-zip": attempt(async () => { toast("Packing the folder…"); await fetchFile("files/zip", "building.zip"); }),
  "file-open": attempt((el) => openFile(el.dataset.name)),
  "file-start": attempt((el) => openFile(el.dataset.name, true)),
  "file-get": attempt((el) => fetchFile(`files/download?name=${enc(el.dataset.name)}`, el.dataset.name)),
  "file-swap": (el) => { swapName = el.dataset.name; $("files-input").click(); },
  "file-drop": attempt(async (el) => {
    const name = el.dataset.name;
    if (!confirm(`Remove ${name}? OntoSage stops using it. The file is kept among the earlier versions.`)) return;
    const d = await must(`files?name=${enc(name)}`, { method: "DELETE" });
    toast(`${name} removed`, "ok"); afterSave([d]); loadFiles(true);
  }),
  "file-undo": attempt(async (el) => {
    const d = await must("files/restore", { method: "POST", body: JSON.stringify({ name: el.dataset.name, version: el.dataset.version }) });
    toast(`${d.name} is back`, "ok"); afterSave([d]); loadFiles(true);
  }),
  "file-check": attempt(checkFile),
  "file-save": attempt(() => saveFile(() => api(ADMIN + "files/text", { method: "PUT", body: JSON.stringify({ name: $("file-name").textContent, text: $("file-text").value }) }))),
  "file-old": attempt(() => fetchFile(`files/download?name=${enc($("file-name").textContent)}&version=${enc($("file-version").value)}`, $("file-name").textContent)),
  "file-back": attempt(async () => {
    if (!confirm("Put this earlier version back? The present one is kept too.")) return;
    await saveFile(() => api(ADMIN + "files/restore", { method: "POST", body: JSON.stringify({ name: $("file-name").textContent, version: $("file-version").value }) }));
  }),
  "model-form": attempt(() => fetchFile("model-lists/form", "model.xlsx")),
  "model-check": attempt(() => sendModel(false)),
  "model-save": attempt(() => sendModel(true)),
  "reg-open": (el) => openRegister(el.dataset.kind),
  "reg-back": () => { bState.register = null; $("records-tools").hidden = false; loadRecords(); },
  "reg-form": attempt((el) => fetchFile(`registers/${enc(bState.register.kind)}/form?as_what=${el.dataset.as}`, `${bState.register.kind}.${el.dataset.as}`)),
  "reg-check": attempt(() => sendRegister(false)),
  "reg-save": attempt(() => sendRegister(true)),
  "reg-dates": attempt((el) => sendRegister(bState.regSave, el.dataset.as)),
  "reg-row": attempt(saveRow),
  "rd-send": attempt(sendReadings),
  "rd-dates": (el) => jobAgain({ dates: el.dataset.as }),
  "rd-names": () => jobAgain({ names: namesGiven() }),
  "rd-names-get": attempt(() => fetchFile(`readings/${enc(bState.job.id)}/names`, "names.csv")),
  "rd-names-send": () => $("rd-names-file").click(),
  "rd-load": () => jobAgain({ go: true, names: namesGiven() }),
  "op-save": attempt(() => openingDo("Hours saved", "opening", { method: "PUT", body: JSON.stringify({ hours: $("op-hours").value.trim() }) })),
  "shut-new": () => shutForm(null),
  "shut-hide": () => ($("shut-form").hidden = true),
  "shut-edit": (el) => shutForm(bState.opening.closures.find((c) => c.id === el.dataset.id)),
  "shut-save": attempt(() => openingDo("Closure saved", "opening/closures", { method: "POST", body: JSON.stringify(Object.fromEntries(["id", "title", "start", "end", "reason", "of"].map((k) => [k, $("sh-" + k).value.trim()]))) })),
  "shut-drop": attempt(async (el) => { if (confirm("Remove this closure?")) await openingDo("Closure removed", `opening/closures?id=${enc(el.dataset.id)}`, { method: "DELETE" }); }),
  "rules-on": attempt(() => applyRules(true)),
  "rules-off": attempt(() => applyRules(false)),
  "rule-new": () => bState.policies && ruleForm(null),
  "rule-edit": (el) => ruleForm(bState.policies.policies.find((p) => p.id === el.dataset.id)),
  "rule-save": attempt(() => saveRule(false)),
  "rule-drop": attempt(async (el) => { if (confirm("Remove this rule? Its role falls back to the rule for everyone.")) { await must(`policies/${enc(el.dataset.id)}`, { method: "DELETE" }); toast("Rule removed", "ok"); loadAccess(); } }),
  "rep-save": attempt((el) => saveReport(el.dataset.id)),
};
document.addEventListener("click", (e) => {
  const el = e.target.closest && e.target.closest("[data-b]");
  if (!el || el.disabled) return;
  if (!state.token && el.dataset.b !== "copy") return promptLogin();
  B_ACTIONS[el.dataset.b]?.(el);
});
$("files-input").addEventListener("change", (e) => { const sent = [...e.target.files]; e.target.value = ""; sendFiles(sent, swapName); });
$("files-filter").addEventListener("input", () => { if (bState.files) $("files-body").innerHTML = filesPage(); });
$("records-filter").addEventListener("input", () => { if (bState.registers) $("records-body").innerHTML = recordsPage(); });
$("un-days").addEventListener("change", loadUnanswered);
$("rep-status").addEventListener("change", loadReports);
$("rep-by").addEventListener("change", loadReports);
$("nb-form").addEventListener("submit", (e) => { e.preventDefault(); newBuilding(); });
document.addEventListener("change", async (e) => {
  if (e.target.id !== "rd-names-file" || !e.target.files.length) return;
  try {
    const body = await sendForm(`readings/${enc(bState.job.id)}/names`, { file: e.target.files[0] });
    if (!body.success) throw new Error(bSaid(body));
    followJob(body.data);
  } catch (x) { toast(x.message, "err"); }
});
// What the hours are read as, while they are typed
document.addEventListener("input", (e) => {
  if (e.target.id !== "op-hours") return;
  clearTimeout(loadOpening._t);
  loadOpening._t = setTimeout(async () => {
    const said = e.target.value.trim();
    if (!said) return;
    try {
      const week = (await must(`opening/understood?hours=${enc(said)}`)).week;
      $("op-week").innerHTML = week && week.length ? weekOf(week) : '<p><span class="dot bad"></span>This cannot be read. Write it as <code>Mon-Fri 08:00-18:00; Sat 09:00-13:00</code>.</p>';
    } catch (_) { /* the save says what is wrong */ }
  }, 350);
});
// Files dropped on the page
const drop = $("files-drop");
["dragover", "dragleave", "drop"].forEach((kind) => drop.addEventListener(kind, (e) => {
  e.preventDefault();
  drop.classList.toggle("over", kind === "dragover");
  if (kind === "drop") { if (!state.token) return promptLogin(); sendFiles([...e.dataTransfer.files]); }
}));

Object.assign(TAB_LOADERS, {
  start: loadStart, files: () => loadFiles(), model: loadModel, records: loadRecords,
  readings: loadReadings, opening: loadOpening, access: loadAccess, people: loadPeople,
});
openFromAddress(); // the page named in the address, such as #files, now that its loader is here
