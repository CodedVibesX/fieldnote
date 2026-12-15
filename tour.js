const proofs = [
  {
    id: "retry", title: "No double entries", hint: "Lose the confirmation. Retry the same reply.",
    action: "the retry", metric: "Extra writes on retry",
    expected: "one saved reply.", found: "the retry added nothing.",
    why: "The rep sees one reply, not two."
  },
  {
    id: "crash", title: "Survives a crash", hint: "Simulated crash after saving. Restart the background job.",
    action: "the restart", metric: "CRM write for the reply",
    expected: "one saved reply.", found: "the reply was recovered once.",
    why: "The simulated crash left the saved reply intact."
  },
  {
    id: "optout", title: "Respects a no", hint: "The buyer opted out. Deliver a late message showing interest.",
    action: "the late message", metric: "Late replies ignored",
    expected: "the buyer stays opted out.", found: "still opted out, no meeting recorded.",
    why: "The sales team can honor the buyer’s last decision."
  }
];

const tours = new WeakMap();
const stages = [
  ["Visitor", "M8 20H4v-2a8 6 0 0 1 16 0v2H8 M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0"],
  ["Request", "M5 3h14v18H5z M9 8h6M9 12h6M9 16h3"],
  ["Routed", "M3 12h5l5-6h8m-4-4 4 4-4 4M8 12l5 6h8m-4-4 4 4-4 4"],
  ["Reply", "M3 4h18v13H9l-6 4z M8 9h8M8 13h5"],
  ["Meeting", "M3 5h18v16H3z M7 3v4m10-4v4M3 10h18M8 15l3 3 5-5"]
];

function el(tag, cls, ...content) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...content);
  return node;
}

function button(label, cls, click, test) {
  const node = el("button", cls, label);
  node.type = "button";
  if (test) node.dataset.testid = test;
  node.addEventListener("click", click);
  return node;
}

function svg(tag, attributes) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

function journey(active) {
  const list = el("ol", "t-journey");
  for (const [name, path] of stages) {
    const icon = svg("svg", {viewBox: "0 0 24 24", "aria-hidden": true});
    icon.append(svg("path", {d: path}));
    const item = el("li", "", icon, name);
    if (active === name) item.setAttribute("aria-current", "step");
    list.append(item);
  }
  return list;
}

let evidence;
async function addEvidence(section) {
  try {
    evidence ??= fetch("./evidence.json").then(response => response.json());
    const topics = await evidence;
    const first = topics[0];
    const source = new URL(first.source);
    if (source.protocol !== "https:" || !topics.every(t => t.source === first.source && t.read === first.read)) return;
    const link = el("a", "", "Read the job posting ↗");
    link.href = source.href;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const table = el("table", "", el("thead", "", el("tr", "",
      el("th", "", "What the posting asks for"), el("th", "", "Where to see it here"))),
      el("tbody", "", ...topics.map(t => el("tr", "", el("td", "", t.topic), el("td", "", t.where)))));
    section.replaceChildren(el("div", "", el("h2", "", "Real and ", el("em", "", "fictional")),
      el("p", "", "These topics come from the job posting, read on " + first.read.slice(0, 10) + ". Every person, company, reply and amount in this demo is invented. The CRM here is a local stand in."), link), table);
    section.hidden = false;
  } catch {
    evidence = null;
    section.hidden = true;
  }
}

function blocked(state, buyer) {
  if (!state.worker.up) return "The background job stopped. Restart it or reset the demo to play.";
  const contact = state.leads.find(l => l.buyer === buyer && l.status === "suppressed");
  return contact ? contact.name + " already opted out. Reset the demo to play this proof again." : "";
}

async function readSession() {
  const response = await fetch("./api/state", {cache: "no-store"});
  if (!response.ok) throw new Error("Could not check the saved reply.");
  return response.json();
}

async function lostReply(ctx, payload, saved) {
  try {
    await ctx.act({...payload, lost: true});
  } catch (error) {
    if (error.status !== 503) throw error;
    const state = ctx.refresh ? await ctx.refresh() : await readSession();
    const row = state.ledger.at(-1);
    if (state.generation !== saved.generation || row?.request !== payload.id || row.type !== "reply") {
      throw new Error("The saved reply could not be verified. Reload the page to check the ledger.");
    }
    return state;
  }
  throw new Error("The reply was confirmed. The lost confirmation could not be tested.");
}

function verify(run, saved, prior, final) {
  const lead = final.leads.find(l => l.id === run.lead.id);
  const added = final.stats.writes - prior.stats.writes;
  const replies = final.stats.writes - saved.stats.writes;
  const ignored = final.stats.ignored - prior.stats.ignored;
  const last = final.ledger.at(-1);
  const normal = lead?.status === "interested" && replies === 1;
  const checks = {
    retry: normal && final.result.duplicate,
    crash: normal && !prior.worker.up && final.worker.up && !final.worker.pending &&
      final.stats.recovered === prior.stats.recovered + 1,
    optout: lead?.status === "suppressed" && !lead.meeting && ignored === 1 &&
      last?.type === "ignored" && last.request === lead.id
  };
  const id = run.proof.id;
  run.metric = {retry: "+" + added, crash: replies, optout: ignored}[id];
  const sequence = {
    retry: ["request", "reply", "duplicate"],
    crash: ["request", "crash", "recovered"],
    optout: ["request", "suppress", "ignored"]
  }[id];
  if (run.steps.length !== sequence.length ||
      run.steps.some((row, i) => row.type !== sequence[i] || row.writes !== Number(i < 2)) ||
      !checks[id] || added !== 0 || final.generation !== saved.generation) {
    throw new Error("The result did not match the expected outcome. Check the ledger before trying again.");
  }
  run.clock = final.clock;
  run.before = prior.stats.writes;
  run.after = final.stats.writes;
  run.complete = true;
}

async function play(root, proof, state, ctx) {
  if (tours.get(root)?.busy) return;
  const buyer = proof.id === "optout" ? "mira" : "avery";
  const run = {
    generation: state.generation, proof, busy: true, stage: "Request",
    steps: [], error: blocked(state, buyer)
  };
  tours.set(root, run);
  const draw = () => renderTour(root, state, ctx);
  const step = next => {
    if (next.generation !== run.generation || tours.get(root) !== run) {
      throw new Error("The session changed. Start the proof again.");
    }
    state = next;
    run.steps = next.ledger.filter(row => row.request === run.lead.id);
    draw();
  };
  draw();
  if (matchMedia("(max-width: 900px)").matches) root.querySelector(".t-panel").scrollIntoView({block: "start"});
  try {
    if (run.error) return;
    const saved = await ctx.act({
      action: "submit", key: ctx.newKey(), buyer, study: proof.id === "crash" ? "cloud" : "payments"
    });
    const id = saved.result.id;
    run.lead = saved.leads.find(l => l.id === id);
    run.stage = "Routed";
    step(saved);
    if (saved.result.duplicate || run.lead?.status !== "assigned") {
      throw new Error(blocked(saved, buyer) || "The new request could not be routed.");
    }
    // Give the reader time to see the routing decision before the reply arrives.
    await new Promise(resolve => setTimeout(resolve, 450));
    if (tours.get(root) !== run) return;
    if (run.latest.clock !== saved.clock) throw new Error("The session changed during this proof. Try again.");
    run.stage = "Reply";
    draw();
    const reply = {action: "reply", id, kind: "interested", lost: false};
    let prior, final;
    if (proof.id === "retry") {
      prior = await lostReply(ctx, reply, saved);
      step(prior);
      final = await ctx.act(reply);
      step(final);
    } else if (proof.id === "crash") {
      prior = await ctx.act({action: "crash", id, kind: "interested", point: "after_write"});
      step(prior);
      final = await ctx.act({action: "restart"});
      step(final);
    } else {
      prior = await ctx.act({...reply, kind: "stop"});
      step(prior);
      final = await ctx.act({action: "webhook", id, kind: "interested", sent: 0, event: ctx.newKey().replaceAll("-", "_")});
      step(final);
    }
    verify(run, saved, prior, final);
  } catch (error) {
    state = run.latest;
    run.error = error instanceof TypeError || error instanceof SyntaxError
      ? "Could not check the result. Reload the page to see what was saved." : error.message;
  } finally {
    run.busy = false;
    delete run.latest;
    if (tours.get(root) === run) {
      draw();
      if (!root.hidden && document.activeElement === document.body) {
        root.querySelector(".t-panel").focus({preventScroll: true});
      }
    }
  }
}

function plain(text) {
  return text.replace(/Worker/g, "Background job").replace(/worker/gi, "background job").replace(/webhook/gi, "late message");
}

function caption(row, lead) {
  switch (row.type) {
    case "request": return lead.owner ? "The demo request went to " + lead.owner + "." : "The buyer requested a demo.";
    case "reply": return "The reply was saved, but the confirmation never came back.";
    case "duplicate": return "Retry: the CRM already had the reply. Nothing new was written.";
    case "crash": return "The CRM saved the reply just before the simulated crash.";
    case "recovered": return "After restart, the background job found the saved reply.";
    case "suppress": return "The buyer opted out for every request using this email.";
    case "ignored": return "The late message was ignored because the buyer opted out.";
    default: return plain(row.label);
  }
}

function panelFor(run, state, ctx) {
  const panel = el("div", "t-panel");
  panel.tabIndex = -1;
  panel.setAttribute("role", "region");
  const {lead, proof, complete, error} = run;
  const past = complete && run.clock !== state.clock;
  panel.setAttribute("aria-label", past ? "Earlier proof" : "Live proof");
  panel.append(el("div", "t-bar t-small",
    el("span", "t-dot", lead ? lead.id + "  /  " + lead.name : "Live ledger"),
    el("span", "", past ? "Earlier run" : error ? "Stopped" : complete ? "Complete ✓" : run.busy ? "Running" : "This session")));
  if (!proof) {
    panel.append(el("div", "t-metric", el("span", "", state.stats.writes),
      el("div", "", el("h2", "", "CRM writes so far"), el("p", "", "A write is one logical change to a sales record."))),
      el("div", "t-preview", el("h2", "", "What happens on a retry?"),
        el("p", "", "A buyer asks for a demo. The sales system saves the reply, but the confirmation gets lost."),
        el("p", "", "Press Play on “No double entries” to see whether the same reply gets saved twice.")));
  } else {
    if (past) {
      panel.append(el("h2", "t-title", "Earlier proof"),
        el("p", "t-past", "The session changed after this proof. These events happened during the earlier run."));
    } else if (complete) {
      const value = el("span", "", String(run.metric));
      const heading = el("h2", "", proof.metric);
      panel.append(proof.id === "optout" ? el("div", "t-metric", heading, value)
        : el("div", "t-metric", value, heading));
    } else {
      panel.append(el("h2", "t-title", proof.title));
    }
    for (const row of run.steps) {
      panel.append(el("div", "t-step", el("span", "", caption(row, lead)),
        el("span", "t-delta", "+" + row.writes)));
    }
    if (complete) {
      const ownWrites = run.steps.reduce((sum, row) => sum + row.writes, 0);
      const scope = past ? " in that run" :
        run.before === ownWrites && proof.id === "retry" ? ", the request and the reply" : " in this session";
      panel.append(el("p", "t-count", "CRM writes before " + proof.action + ": ",
        el("strong", "", String(run.before)), scope + ". After: ", el("strong", "", String(run.after)), "."));
    }
    if (error) {
      const warning = el("p", "t-error", plain(error));
      warning.setAttribute("role", "alert");
      panel.append(warning, button("Reset demo", "t-reset", () => ctx.reset()));
    } else if (complete && !past) {
      panel.append(el("p", "t-verdict", "Expected: " + proof.expected + " Found: " + proof.found),
        el("p", "t-why", proof.why));
    }
  }
  const ledger = button(lead ? "See these events in the ledger →" : "Open ledger →", "t-ledger", () => ctx.go("ledger"));
  ledger.disabled = !!run.busy;
  const newest = state.leads[0];
  const open = button(newest ? "Open workbench" : "Create a demo request", "t-open", () => {
    // The shell checks again after refreshing in case another tab added a request.
    if (!newest) return ctx.go("research", true);
    ctx.select(newest.id);
    ctx.go("sales", true);
  }, "tour-open-workbench");
  open.disabled = !!run.busy;
  panel.append(el("div", "t-door", ledger, open));
  return panel;
}

export function renderTour(root, state, ctx) {
  let run = tours.get(root);
  if (run && (run.generation !== state.generation || (!run.busy && run.lead &&
      !state.leads.some(l => l.id === run.lead.id && l.key === run.lead.key)))) {
    tours.delete(root);
    run = null;
  }
  run ??= {};
  if (run.busy) run.latest = state;
  const list = el("ol", "t-list");
  for (const proof of proofs) {
    const playButton = button("Play", "t-play", () => play(root, proof, state, ctx), "proof-" + proof.id);
    playButton.setAttribute("aria-label", "Play " + proof.title);
    playButton.disabled = !!run.busy;
    const copy = el("div", "", el("h2", "", proof.title), el("p", "", proof.hint));
    if (proof === proofs[0]) copy.prepend(el("span", "t-small", "Start here"));
    list.append(el("li", proof === run.proof ? "t-active" : "", copy, playButton));
  }
  const heading = el("h1", "", "One reply.", el("br"), "One ", el("em", "", "record."));
  const story = el("div", "t-story",
    el("div", "t-dot t-small", "Work sample for a GTM Engineer role / Fictional data"), heading,
    el("p", "t-copy", "Even when something fails, the sales system must save each buyer reply once, route it to the right rep and respect a no."),
    el("p", "t-copy", "Larry directed AI coding agents to build this. His rule: blind reviewers must try to break it before anyone sees it. They broke the first build with a late opt out. That case is now a permanent test."),
    journey(run.stage), list);
  const evidenceSection = root.querySelector(".t-evidence") || el("div", "t-evidence");
  if (!evidenceSection.childElementCount) {
    evidenceSection.hidden = true;
    addEvidence(evidenceSection);
  }
  const live = root.querySelector(".t-live") || el("div", "t-live");
  live.setAttribute("aria-live", "polite");
  live.replaceChildren(panelFor(run, state, ctx));
  const scope = el("div", "t-scope", el("h2", "", "What this shows, and what it does not"),
    el("p", "", "These are three failure cases in a local simulation with invented data. Here a reply is one event per request and kind. Marking a buyer as opted out counts once across all their requests."),
    el("p", "", "This does not show a real CRM, real messages, a restart of the whole server, or whether a person picked the right account."));
  root.replaceChildren(el("div", "t-split", story, live), scope, evidenceSection);
}
