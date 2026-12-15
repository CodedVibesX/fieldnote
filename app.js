import { renderSales, tailoredPlan, displayText } from "./sales.js";

const byId = id => document.getElementById(id);
const control = name => document.querySelector(`[data-testid="${name}"]`);
const nav = document.querySelectorAll(".masthead nav button");
const studies = byId("studies");
const identity = byId("identity");
const feedback = byId("feedback");
const resetButton = control("reset");
const confirmation = byId("confirm-reset");
const submit = control("submit");
const restart = control("restart");
const newKey = () => crypto.randomUUID().replaceAll("-", "_");

let state;
let view;
let selectedId = null;
let studyId;
let interviewChoice = null;
let pendingRequest = null;
let busy = false;
let deferredNavigation = false;
let externalReset = false;
const nativeServer = location.hostname === "127.0.0.1" && location.pathname === "/";
const resetNotice = !nativeServer ? "The browser engine restarted. The previous session was lost. You now have an empty demo." : "Another tab reset the demo. This view now shows the current session.";

const [tourModule, ledgerModule] = await Promise.allSettled([
  import("./tour.js"), import("./ledger.js")
]);
const renderers = {
  sales: renderSales,
  tour: tourModule.value?.renderTour,
  ledger: ledgerModule.value?.renderLedger
};

// A tour proof can pause between posts while the reader sees each step.
// Keep navigation and reset locked through those pauses too.
const tour = byId("tour");
function proofRunning() {
  return !tour.hidden && !!tour.querySelector('[data-testid="tour-open-workbench"]:disabled');
}
new MutationObserver(() => {
  const playing = proofRunning();
  document.querySelector(".masthead").inert = playing;
  byId("worker").inert = playing;
  if (!playing) flushPending();
}).observe(tour, {childList: true, subtree: true});

async function exchange(payload) {
  let response, data;
  try {
    response = nativeServer ? payload
      ? await fetch("./api/action", {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Demo-Generation": state.generation },
          body: JSON.stringify(payload)
        })
      : await fetch("./api/state", { cache: "no-store" })
      : await (await import("./browser.js")).execute(payload, state?.generation);
    data = await response.json();
  } catch {
    if (!nativeServer) throw new Error("The browser engine could not load. Check the connection and try again. Restarting clears this demo.");
    throw new Error("No confirmation from the local server. Check the connection and try again.");
  }
  if (response.status !== 200) {
    const error = new Error(displayText(data.error || "The server could not confirm this action."));
    error.status = response.status;
    throw error;
  }
  const changed = state && state.generation !== data.generation;
  state = data;
  if (changed) {
    externalReset = !payload;
    // Display ids can be reused after another tab resets the demo.
    byId("sales").replaceChildren();
    byId("ledger").replaceChildren();
    selectedId = null;
    initResearch();
  }
  if (!state.leads.some(lead => lead.id === selectedId)) selectedId = state.leads[0]?.id ?? null;
  return state;
}

function unavailable(error) {
  // A previous snapshot must not pass for a current decision while offline.
  for (const item of nav) byId(item.getAttribute("aria-controls")).hidden = true;
  byId("worker").hidden = true;
  byId("reload").hidden = false;
  feedback.textContent = "Could not check the current session. " + error.message;
}

let focusPending = false;
async function request(payload) {
  if (busy) throw new Error("Wait for the current action to finish.");
  busy = true;
  const focus = document.activeElement;
  const controls = document.querySelectorAll("button:enabled, select:enabled, input:enabled");
  controls.forEach(item => { item.disabled = true; });
  try {
    return await exchange(payload);
  } catch (error) {
    if (payload) {
      // A failed acknowledgement can still mean the reply was committed.
      try {
        error.current = await exchange();
        if (externalReset) {
          error.sessionChanged = true;
          error.message = resetNotice;
        }
        draw();
      } catch (readError) {
        unavailable(readError);
      }
    } else unavailable(error);
    throw error;
  } finally {
    busy = false;
    controls.forEach(item => { item.disabled = false; });
    if (state) submit.disabled = !state.worker.up;
    if (document.activeElement === document.body && focus?.isConnected) focus.focus({preventScroll: true});
    if (focusPending || deferredNavigation) setTimeout(flushPending, 0);
  }
}

async function refresh() {
  const fresh = await request();
  draw();
  return fresh;
}

function flushPending() {
  if (busy || proofRunning()) return;
  if (deferredNavigation) {
    focusPending = false;
    fromHash();
  } else if (focusPending) {
    focusPending = false;
    refresh().catch(() => {}); // request already showed the retry control
  }
}

window.addEventListener("focus", () => {
  if (!view || !byId("reload").hidden) return;
  focusPending = true;
  flushPending();
});

function draw() {
  if (externalReset) {
    closeReset();
    feedback.textContent = resetNotice;
    externalReset = false;
  }
  byId("worker").hidden = state.worker.up;
  if (!state.worker.up) {
    const crash = state.ledger.at(-1);
    const writes = state.stats.writes;
    const detail = displayText(crash.detail);
    byId("worker-note").textContent = `${crash.request} · ${detail} CRM writes ${writes - crash.writes}, then ${writes}. Waiting for confirmation · ${state.worker.pending}`;
  }
  submit.disabled = !state.worker.up;
  if (view === "research") return;
  const root = byId(view);
  const ctx = { act, go, select, newKey, reset, selectedId, refresh };
  if (view === "sales") {
    renderSales(root, state, { ...ctx, newRequest });
    return;
  }
  try {
    renderers[view](root, state, ctx);
  } catch {
    const message = document.createElement("p");
    message.className = "unavailable";
    message.textContent = "This view could not load. Reload the page or continue in Research and Sales.";
    root.replaceChildren(message);
  }
}

function select(id) {
  selectedId = id;
  if (view === "sales") draw();
}

async function act(payload) {
  if (!busy) feedback.textContent = "";
  const next = await request(payload);
  if (payload.action === "submit") selectedId = next.result.id;
  draw();
  return next;
}

function navigate(next) {
  const firstVisit = !view;
  byId("reload").hidden = true;
  closeReset();
  feedback.textContent = "";
  view = next;
  for (const item of nav) {
    const id = item.getAttribute("aria-controls");
    byId(id).hidden = id !== view;
    if (id === view) {
      item.setAttribute("aria-current", "page");
      document.title = item.textContent + " | Fieldnote";
    } else item.removeAttribute("aria-current");
  }
  draw();
  const root = byId(view);
  const heading = root.querySelector("h1") || root;
  heading.tabIndex = -1;
  if (!firstVisit) heading.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

async function fromHash(initial = false) {
  if (!state) return;
  deferredNavigation = busy || proofRunning();
  if (deferredNavigation) return;
  if (!initial) {
    try { await request(); } catch { return; }
  }
  const id = location.hash.slice(1);
  const known = Array.from(nav).some(item => item.getAttribute("aria-controls") === id);
  navigate(known ? id : state.leads.length ? "sales" : "tour");
}

async function go(next, workbench = false) {
  try { await request(); } catch { return; }
  if (workbench) {
    selectedId = state.leads[0]?.id ?? null;
    next = selectedId ? "sales" : "research";
  }
  if (location.hash !== "#" + next) history.pushState(null, "", "#" + next);
  navigate(next);
}

for (const item of nav) item.addEventListener("click", () => go(item.getAttribute("aria-controls")));
window.addEventListener("hashchange", () => fromHash());

function newRequest() {
  clearRequest();
  clearInterview();
  const blocked = new Set(state.leads.filter(l => l.status === "suppressed").map(l => l.buyer));
  if (blocked.has(identity.value)) {
    const other = state.fixtures.buyers.find(person => !blocked.has(person.id));
    if (other) identity.value = other.id;
  }
  go("research");
}

restart.addEventListener("click", async () => {
  try {
    const next = await act({ action: "restart" });
    feedback.textContent = `Background job running. ${displayText(next.result.message)} CRM writes ${next.stats.writes - next.result.writes}, then ${next.stats.writes}.`;
    feedback.focus();
  } catch (error) {
    byId("worker-note").textContent = error.message;
    if (byId("worker").hidden) feedback.textContent = error.message;
    else restart.focus();
  }
});

const number = index => String(index + 1).padStart(2, "0");

function interview(study) {
  interviewChoice = null;
  byId("prompt").textContent = study.prompt;
  const answers = byId("answers");
  const exchange = byId("exchange");
  exchange.replaceChildren();
  answers.replaceChildren(...study.choices.map(option => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn secondary";
    button.dataset.testid = "focus-" + option.id;
    button.textContent = option.label;
    button.setAttribute("aria-pressed", "false");
    button.addEventListener("click", () => {
      interviewChoice = option.id === interviewChoice ? null : option.id;
      for (const item of answers.children) {
        item.setAttribute("aria-pressed", String(item === button && !!interviewChoice));
      }
      exchange.replaceChildren();
      showPlan(study, interviewChoice ? option : null);
      feedback.textContent = "";
      if (!interviewChoice) return;
      for (const [who, line] of [
        ["Simulated answer", "“" + option.answer + "”"],
        ["Follow up", option.question],
        ["Ask the " + option.expert, option.why],
      ]) {
        const row = document.createElement("p");
        const label = document.createElement("strong");
        label.textContent = who;
        row.append(label, line);
        exchange.append(row);
      }
    });
    return button;
  }));
}

function selectStudy(study, index) {
  studyId = study.id;
  interview(study);
  feedback.textContent = "";
  for (const button of studies.children) {
    button.setAttribute("aria-pressed", String(button.dataset.testid === "study-" + studyId));
  }
  byId("study-name").textContent = study.topic;
  showPlan(study, null);
}

function clearInterview() {
  const study = state.fixtures.studies.find(item => item.id === studyId);
  interview(study);
  showPlan(study, null);
}

identity.addEventListener("change", () => {
  if (!interviewChoice) return;
  clearInterview();
  feedback.textContent = "Buyer changed. The mock answer was cleared.";
  byId("exchange").textContent = "New buyer selected. Choose a new answer above or continue without one.";
});

function showPlan(study, evidence) {
  const tailored = tailoredPlan(study, evidence);
  byId("experts").replaceChildren(...tailored.experts.map(expert => {
    const item = document.createElement("li");
    const role = document.createElement("strong");
    role.textContent = expert.role;
    item.append(role, expert.detail);
    return item;
  }));
  byId("plan").replaceChildren(...tailored.plan.map(prompt => {
    const item = document.createElement("li");
    item.textContent = prompt;
    return item;
  }));
}

function initResearch() {
  const { buyers, studies: questions } = state.fixtures;
  identity.replaceChildren(...buyers.map(person =>
    new Option(`${person.name} · ${person.company}`, person.id)
  ));
  identity.value = "avery";
  studies.replaceChildren(...questions.map((study, index) => {
    const button = document.createElement("button");
    const label = document.createElement("span");
    label.className = "index";
    label.setAttribute("aria-hidden", "true");
    label.textContent = number(index);
    button.dataset.testid = "study-" + study.id;
    button.append(label, study.title);
    button.addEventListener("click", () => selectStudy(study, index));
    return button;
  }));
  const index = questions.findIndex(study => study.id === "payments");
  selectStudy(questions[index], index);
  clearRequest();
}

// Keep the exact request available across view changes after a lost response.
function clearRequest() {
  pendingRequest = null;
  identity.disabled = false;
  for (const button of studies.children) button.disabled = false;
  for (const option of byId("answers").children) option.disabled = false;
  byId("request-error").hidden = true;
  byId("submit-label").textContent = "Request demo";
}

byId("request").addEventListener("submit", async event => {
  event.preventDefault();
  if (busy) return;
  closeReset();
  feedback.textContent = "";
  pendingRequest ??= {
    action: "submit",
    key: newKey(),
    study: studyId,
    buyer: identity.value,
    ...(interviewChoice ? { focus: interviewChoice } : {})
  };
  identity.disabled = true;
  for (const button of studies.children) button.disabled = true;
  for (const option of byId("answers").children) option.disabled = true;
  byId("request-error").hidden = true;
  byId("submit-label").textContent = "Requesting…";
  try {
    await request(pendingRequest);
  } catch (error) {
    if (error.sessionChanged) return;
    byId("request-error").hidden = false;
    byId("request-message").textContent = "Request unconfirmed. " + error.message;
    byId("submit-label").textContent = "Retry request";
    submit.focus();
    return;
  }
  selectedId = state.result.id;
  clearRequest();
  clearInterview();
  // Paint the confirmed POST immediately. Keep controls locked while the view
  // change checks for newer work from another tab.
  history.pushState(null, "", "#sales");
  navigate("sales");
  try { await refresh(); } catch { /* unavailable() shows the retry control */ }
});

byId("discard").addEventListener("click", () => {
  clearRequest();
  clearInterview();
  identity.focus();
});

let resetResolver;
let returnTo;

function closeReset(done = false) {
  confirmation.hidden = true;
  resetButton.setAttribute("aria-expanded", "false");
  resetResolver?.(done);
  resetResolver = null;
}

function reset() {
  if (busy || resetResolver) return Promise.resolve(false);
  returnTo = document.activeElement;
  confirmation.hidden = false;
  resetButton.setAttribute("aria-expanded", "true");
  byId("keep").focus();
  return new Promise(resolve => { resetResolver = resolve; });
}

resetButton.addEventListener("click", () => confirmation.hidden ? reset() : closeReset());
byId("keep").addEventListener("click", () => {
  closeReset();
  (returnTo?.isConnected ? returnTo : resetButton).focus();
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !confirmation.hidden) byId("keep").click();
});

control("reset-yes").addEventListener("click", async () => {
  feedback.textContent = "Resetting demo…";
  try {
    await request({ action: "reset" });
  } catch (error) {
    closeReset();
    feedback.textContent = error.sessionChanged ? resetNotice : "Reset unconfirmed. " + error.message;
    resetButton.focus();
    return;
  }
  closeReset(true);
  selectedId = null;
  byId("sales").replaceChildren();
  initResearch();
  await go(view === "tour" ? "tour" : "research");
  feedback.textContent = "Demo reset. All requests and meetings cleared.";
});

async function load() {
  byId("reload").hidden = true;
  feedback.textContent = "Loading Fieldnote…";
  try {
    await request();
  } catch (error) {
    feedback.textContent = "Could not load the demo. " + error.message;
    byId("reload").hidden = false;
    return;
  }
  selectedId = state.leads[0]?.id ?? null;
  initResearch();
  for (const item of [...nav, resetButton]) item.disabled = false;
  fromHash(true);
}

byId("reload").addEventListener("click", load);
load();
