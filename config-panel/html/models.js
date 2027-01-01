// OntoSage Admin Console, the AI & Models page: which language model answers, which one stands in
// for it, and the ones that are set up to change to. Loaded after app.js and building.js, whose
// helpers it uses. Every button carries data-m="<action>"; the actions are in M_ACTIONS below.
// A key goes to the server and never comes back: the page is only told that there is one.

const mState = { held: null, form: null, tried: {} };
const serviceOf = (id) => (mState.held.services || []).find((s) => s.id === id) || {};
const savedOf = (n) => (mState.held.saved || []).find((m) => m.number === Number(n));
const sameModel = (a, url, model) => a.model === model && String(a.url).replace(/\/v1$/, "") === String(url).replace(/\/v1$/, "");

function modelsPage(d) {
  mState.held = d;
  const waits = !sameModel(d.chosen, d.runs.url, d.runs.model);
  if (waits) showRecreateNotice(`${d.chosen.name} is chosen. Until the service is restarted, ${d.runs.model} answers.`);
  const list = [...d.saved, ...(d.chosen.number ? [] : [d.chosen])];
  return `
    <p class="lead"><span class="dot ${waits ? "warn" : "ok"}"></span><b>${esc(d.runs.model)}</b> answers now.
      ${waits ? `After a restart it is <b>${esc(d.chosen.model)}</b>.` : ""}
      ${d.runs.stand_in ? `If it cannot be reached, <b>${esc(d.runs.stand_in)}</b> answers in its place.` : "There is no other model to answer if it cannot be reached."}</p>
    <div class="section-head"><h2>Your models</h2><button class="btn primary small" data-m="add">+ Add a model</button></div>
    <div id="mod-form"></div>
    <div class="db-list">${list.map((m) => modelCard(m, d)).join("")}</div>
    ${searchCard()}`;
}
function modelCard(m, d) {
  const s = serviceOf(m.service), chosen = m.number === d.chosen.number, n = m.number;
  const standsIn = n && n === d.stand_in;
  const key = m.key_set ? "kept" : s.key === "no" ? "not needed" : "none";
  const row = (k, v) => `<div class="kv"><span>${k}</span><span>${esc(v)}</span></div>`;
  return `<div class="db-card" data-model="${n}">
    <h4>${esc(m.name)} ${chosen ? '<span class="chip ok-chip">chosen</span>' : ""}${standsIn ? '<span class="chip">stands in</span>' : ""}</h4>
    ${row("Model", m.model)}${row("Where", s.name || m.service)}${row("Address", m.url)}${row("Key", key)}${row("Questions at once", m.at_once)}
    ${s.leaves ? '<p class="hint">Questions, and what is looked up for them, go to this company.</p>' : ""}
    <div class="db-actions">
      ${chosen ? "" : `<button class="btn small primary" data-m="use" data-n="${n}">Use this one</button>`}
      <button class="btn small" data-m="check" data-n="${n}">Try it</button>
      ${n ? `<button class="btn small ghost" data-m="edit" data-n="${n}">Change</button>` : `<button class="btn small ghost" data-m="keep">Keep it</button>`}
      ${n && !chosen ? `<button class="btn small ghost" data-m="standin" data-n="${standsIn ? 0 : n}">${standsIn ? "No longer stand in" : "Let it stand in"}</button>
      <button class="btn small danger" data-m="remove" data-n="${n}">Remove</button>` : ""}
    </div>
    <div class="mod-tried">${mState.tried[n] || ""}</div>
  </div>`;
}
function triedPage(r) {
  const steps = r.steps.map((s) => `<li><span class="dot ${s.ok ? "ok" : "bad"}"></span><b>${esc(s.name)}</b> · ${s.seconds} s<br><span class="hint">${esc(s.said)}</span></li>`).join("");
  const left = (r.left_out || []).length ? `<p class="hint">It does not take ${esc(r.left_out.join(", "))}. OntoSage leaves that out for it.</p>` : "";
  const end = r.ok ? '<span class="dot ok"></span>It can answer for OntoSage.' : '<span class="dot bad"></span>OntoSage cannot use it like this.';
  return `<ul class="said mod-steps">${steps}</ul>${left}<p>${end}</p>`;
}

// ── The form ───────────────────────────────────────────────────────────────────
function openModelForm(m) {
  mState.form = m;
  const options = mState.held.services.map((s) => `<option value="${s.id}" ${s.id === m.service ? "selected" : ""}>${esc(s.name)}</option>`).join("");
  $("mod-form").innerHTML = `<div class="ai-card">
    <h3>${m.number ? "Change a model" : "Add a model"}</h3>
    <div class="ai-fields">
      <label>Where is the model? <select id="mod-service">${options}</select></label>
      <p class="hint" id="mod-says"></p>
      <label>Address <input id="mod-url" value="${esc(m.url || "")}" spellcheck="false" /></label>
      <label id="mod-key-label">Key <input id="mod-key" type="password" autocomplete="new-password" placeholder="${m.key_set ? "leave empty to keep the one you have" : "paste the key"}" /></label>
      <label>Model
        <span class="model-row"><input id="mod-model" list="mod-names" value="${esc(m.model || "")}" spellcheck="false" />
        <button class="btn ghost small" type="button" data-m="names">List its models</button></span></label>
      <datalist id="mod-names"></datalist>
      <label>Name on this page <input id="mod-name" value="${esc(m.name || "")}" placeholder="as you like" /></label>
      <label>Questions at once <input id="mod-once" type="number" min="1" max="64" value="${esc(m.at_once || 2)}" /></label>
      <p class="hint">As many as the model's server works on together. The others wait their turn, and are told so.</p>
    </div>
    <div class="ai-actions"><button class="btn small" data-m="tryform">Try it</button>
      <button class="btn small primary" data-m="save">Save</button>
      <button class="btn small ghost" data-m="cancel">Cancel</button>
      <span class="restart-status" id="mod-status"></span></div>
    <div class="mod-tried" id="mod-form-tried"></div></div>`;
  $("mod-service").addEventListener("change", () => serviceChosen(true));
  serviceChosen(false);
  $("mod-form").scrollIntoView({ block: "nearest" });
}
/** What the chosen service needs, in the form. A new choice puts its address in. */
function serviceChosen(anew) {
  const s = serviceOf($("mod-service").value), url = $("mod-url");
  if (anew) { url.value = s.address || ""; $("mod-names").innerHTML = ""; }
  url.placeholder = s.example || s.address || "";
  $("mod-key-label").hidden = s.key === "no";
  const from = s.key_from ? ` <a href="${esc(s.key_from)}" target="_blank" rel="noopener">Make a key ↗</a>` : "";
  const goes = s.leaves ? "<br><b>Questions, and what is looked up to answer them, are sent to this company.</b> Check that your building's rules allow it." : "";
  const tried = s.tried ? "" : "<br>OntoSage has not been measured with it. Press <b>Try it</b> before you use it.";
  $("mod-says").innerHTML = esc(s.says || "") + from + goes + tried;
}
const formModel = () => ({
  number: mState.form.number || 0, name: $("mod-name").value.trim(), service: $("mod-service").value, url: $("mod-url").value.trim(),
  model: $("mod-model").value.trim(), api_key: $("mod-key").value.trim(), at_once: Number($("mod-once").value) || 2,
});
const asSent = (m) => ({ number: m.number, name: m.name, service: m.service, url: m.url, model: m.model, api_key: "", at_once: m.at_once });
const send = (path, method, what) => must(`models${path}`, { method, body: what === undefined ? undefined : JSON.stringify(what) });
const modStatus = (level, text) => { if ($("mod-status")) $("mod-status").innerHTML = text ? `<span class="dot ${level}"></span>${esc(text)}` : ""; };

async function tryModel(m, box) {
  box.innerHTML = '<p class="hint"><span class="dot warn"></span>Trying it with a question. A model that is not loaded yet can take a minute.</p>';
  let said;
  try { said = triedPage(await send("/check", "POST", m)); }
  catch (e) { said = `<p class="err">${esc(e.message)}</p>`; }
  if (document.contains(box)) box.innerHTML = said;
  return said;
}

// ── The model that searches documents by meaning ───────────────────────────────
function searchCard() {
  const c = mState.search;
  if (!c) return "";
  const named = { local: `On this computer: ${esc(embModelShort(c.embedding_model_local))} (${c.embedding_dimension_local} numbers for each text)`, openai: `OpenAI: ${esc(c.embedding_model_openai || "")} (${c.embedding_dimension_openai} numbers for each text)` };
  const now = (c.saved || {}).embedding_provider || c.embedding_provider;
  const radios = (c.embedding_providers || []).map((p) => `<label class="radio"><input type="radio" name="ai-emb" value="${p}" ${p === now ? "checked" : ""}/> ${named[p] || p}</label>`).join("");
  return `<div class="ai-card mod-search"><h3>Search by meaning</h3>
    <p class="hint">A smaller model that finds the document or room a question is about. It is not the model that answers.</p>
    <div class="ai-radios">${radios}</div>
    <p class="warn-inline">⚠ Changing it makes the search index useless: every document has to be indexed again afterwards.</p>
    <div class="ai-actions"><button class="btn small" data-m="search">Save</button></div></div>`;
}

const loadModels = () => fill("ai-body", async () => {
  mState.search = await must("ai-config");
  return modelsPage(await must("models"));
});
const M_ACTIONS = {
  add: () => openModelForm({ service: "own_server", at_once: 2 }),
  edit: (t) => openModelForm(savedOf(t.dataset.n)),
  keep: () => openModelForm(mState.held.chosen),
  cancel: () => { $("mod-form").innerHTML = ""; },
  names: async () => {
    modStatus("warn", "Asking…");
    const names = (await send("/names", "POST", formModel())).models;
    $("mod-names").innerHTML = names.map((n) => `<option>${esc(n)}</option>`).join("");
    if (!$("mod-model").value && names.length === 1) $("mod-model").value = names[0];
    modStatus("ok", names.length ? `${names.length} found: click into Model and choose` : "it names none; type the model's name");
  },
  tryform: () => tryModel(formModel(), $("mod-form-tried")),
  check: async (t) => {
    const n = Number(t.dataset.n), m = n ? savedOf(n) : mState.held.chosen;
    mState.tried[n] = await tryModel(asSent(m), t.closest(".db-card").querySelector(".mod-tried"));
  },
  save: async () => {
    const r = await send("", "PUT", formModel());
    toast(r.restart_required ? "Saved. Restart the service to apply it." : "Saved", "ok");
    await loadModels();
    if (r.restart_required) showRecreateNotice("The model in use was changed. Restart the service to apply it.");
  },
  use: async (t) => { await send("/use", "POST", { number: Number(t.dataset.n) }); toast(`${savedOf(t.dataset.n).name} is chosen`, "ok"); await loadModels(); },
  standin: async (t) => {
    await send("/stand-in", "POST", { number: Number(t.dataset.n) });
    await loadModels();
    showRecreateNotice("Saved. Restart the service to apply it.");
  },
  remove: async (t) => {
    const m = savedOf(t.dataset.n);
    if (!confirm(`Remove ${m.name}? Its key is deleted here too.`)) return;
    await send(`/${m.number}`, "DELETE");
    toast(`${m.name} is removed`, "ok");
    await loadModels();
  },
  search: async () => {
    const to = document.querySelector('input[name="ai-emb"]:checked').value;
    const r = await must("env", { method: "PUT", body: JSON.stringify({ changes: { EMBEDDING_PROVIDER: to } }) });
    toast("Saved", "ok");
    showRecreateNotice("Saved. It has to be applied, and then every document indexed again.", r.needs_new_containers);
  },
};
$("ai-body").addEventListener("click", async (e) => {
  const t = e.target.closest("[data-m]");
  if (!t || t.disabled) return;
  t.disabled = true;
  try { await M_ACTIONS[t.dataset.m](t); }
  catch (err) { if ($("mod-status")) modStatus("bad", err.message); toast(err.message, "err"); }
  finally { t.disabled = false; }
});
$("ai-refresh").addEventListener("click", loadModels);
TAB_LOADERS.ai = loadModels;
if (currentTab === "ai") loadModels();
