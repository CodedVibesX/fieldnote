const decisions = {
  assigned: "Assigned",
  review: "In review",
  interested: "Interested",
  suppressed: "Opted out",
  meeting: "In meeting now",
};
const labels = { interested: "Interested", uncertain: "Uncertain", stop: "Opt out" };
const origins = { browser: "Workbench", webhook: "Email tool", recovery: "Recovery", reviewer: "Reviewer" };
const eventNames = {
  request: "Demo request", reply: "Reply saved", meeting: "Meeting recorded",
  suppress: "Buyer opted out", review: "Held for a person", resolve: "Account chosen",
  decide: "Reviewer decision", duplicate: "Same action again", stale: "Older message ignored",
  ignored: "Late message ignored", crash: "Background job stopped", recovered: "Reply recovered",
  restart: "Background job restarted"
};

export function displayText(text) {
  return text.replace(/\bWorker\b/g, "Background job").replace(/\bworker\b/g, "background job");
}

function nextStep(lead) {
  if (lead.status === "review" && !lead.candidates.length) {
    return "This request stays in review because no account matches the buyer’s email.";
  }
  return lead.briefing;
}
const sessions = new WeakMap();
const dollars = value => "$" + value.toLocaleString("en-US");
const time = ms => ms < .001 ? "<0.001 ms" : `${ms.toFixed(3)} ms`;

function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children);
  return node;
}

function button(id, text, handler, cls = "btn secondary") {
  const control = el("button", cls, text);
  control.type = "button";
  if (id) control.dataset.testid = id;
  control.addEventListener("click", handler);
  return control;
}

function field(label, value) {
  return el("div", "", el("dt", "s-label", label), el("dd", "", String(value)));
}

const hasInterest = row => row.type === "reply" || row.type === "recovered";

function picker(state, lead, ctx, pending) {
  const select = el("select");
  const saved = new Set(state.ledger.filter(hasInterest).map(row => row.request));
  for (const item of state.leads) {
    const study = state.fixtures.studies.find(s => s.id === item.study);
    const status = decisions[item.status];
    const focus = item.evidence?.label || study.topic;
    const note = pending.has(item.key) && !saved.has(item.id) ? " · Retry pending" : "";
    const option = el("option", "", `${item.id} · ${status}${note} · ${item.name} · ${focus}`);
    option.value = item.id;
    option.selected = item.id === lead.id;
    select.append(option);
  }
  select.addEventListener("change", () => {
    const root = select.closest("#sales");
    ctx.select(select.value);
    root.querySelector("select")?.focus({ preventScroll: true });
  });
  return el("label", "s-picker", el("span", "s-label", "Requests · newest first"), select);
}

export function tailoredPlan(study, evidence) {
  if (!evidence) return study;
  const first = study.experts.find(person => person.role === evidence.expert);
  return {
    experts: [first, ...study.experts.filter(person => person !== first)],
    plan: [evidence.question, ...study.plan.slice(1)]
  };
}

function brief(study) {
  const experts = el("ul");
  for (const expert of study.experts) {
    experts.append(el("li", "", el("strong", "", expert.role), " · ", expert.detail));
  }
  const plan = el("ol", "", ...study.plan.map(prompt => el("li", "", prompt)));
  return el("details", "s-brief",
    el("summary", "", "Interview brief · experts and questions"),
    el("h3", "s-label", "Proposed experts"), experts,
    el("h3", "s-label", "Interview plan"), plan);
}


function journey(lead, rows) {
  const replied = rows.some(appliedReply);
  const stages = [
    ["Visitor", true, "M8 7a3 3 0 1 0 0-6 3 3 0 1 0 0 6M2 15a6 6 0 0 1 12 0"],
    ["Request", true, "M3 1h10v14H3zM6 5h4M6 8h4M6 11h2"],
    [lead.owner ? "Routed" : lead.status === "suppressed" ? "Opted out" : "In review", true, "M1 8h12m-5-5 5 5-5 5"],
    ["Reply", replied, "M1 2h14v10H7l-4 3v-3H1zM5 6h6M5 9h3"],
    ["Meeting", lead.meeting, "M2 3h12v12H2zM2 7h12M5 1v4m6-4v4"]
  ];
  const list = el("ol", "s-journey");
  list.setAttribute("aria-label", "Request progress");
  for (const [name, reached, d] of stages) {
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("viewBox", "0 0 16 16");
    icon.setAttribute("aria-hidden", "true");
    const path = document.createElementNS(icon.namespaceURI, "path");
    path.setAttribute("d", d);
    icon.append(path);
    list.append(el("li", reached ? "reached" : "", icon, name,
      el("span", "sr-only", reached ? " reached" : " pending")));
  }
  return list;
}

function handoff(lead, study, rows) {
  const section = el("section", "s-handoff",
    el("p", "eyebrow", `${lead.id} / ${study.topic}`),
    el("h2", "", lead.name, el("span", "", lead.company)),
    el("p", "s-contact", lead.email));
  if (lead.status === "suppressed") {
    section.append(el("p", "s-next s-stop", el("strong", "", lead.briefing)));
  }
  section.append(
    el("dl", "s-route", field("Source", lead.source), field("CRM owner", lead.owner || "Unassigned"),
      field("Decision", decisions[lead.status])),
    el("p", "s-reason", lead.reason));
  if (lead.meeting && lead.status !== "meeting") {
    section.append(el("p", "", "The meeting remains recorded. No new booking."));
  }
  section.append(journey(lead, rows));
  return section;
}

function interviewBrief(lead, study) {
  const section = el("section", "s-study", el("h2", "s-title", study.title));
  if (lead.evidence) {
    const e = lead.evidence;
    const toggle = el("summary", "", "Why this expert? · " + e.label);
    toggle.dataset.testid = "evidence";
    section.append(el("details", "s-brief evidence", toggle,
      el("h3", "s-label", "Mock interview · fictional answer"),
      el("p", "", study.prompt),
      el("p", "", el("em", "", "“" + e.answer + "”")),
      el("h3", "s-label", "Suggested follow up"),
      el("p", "", e.question),
      el("h3", "s-label", "Proposed expert · " + e.expert),
      el("p", "", e.why)));
  }
  section.append(brief(tailoredPlan(study, lead.evidence)));
  return section;
}

function reviewerDecision(lead) {
  return lead.decided.decision === "interested" ? "Interest confirmed" : "Buyer not ready";
}

function history(lead, stats, fixtures, leads) {
  const events = el("ol", "s-trace");
  for (const event of lead.events) {
    events.append(el("li", "", el(lead.status === "suppressed" ? "span" : "strong", "", event.label), el("span", "s-time", time(event.ms)),
      el("p", "", event.detail)));
  }
  const trace = el("aside", "s-history",
    el("h2", "s-title", "Request history"));
  if (lead.status === "suppressed" && lead.decided) {
    trace.append(el("p", "s-note", "Earlier reviewer decision · ", reviewerDecision(lead)));
  }
  trace.append(
    el("p", "s-note", lead.id, " · Local processing time"), events,
    el("p", "s-value", "Forecast for ", lead.id, el("strong", "", dollars(lead.projected))),
    el("h2", "s-title", "Session totals"),
    el("dl", "s-totals", field("Requests", stats.leads), field("CRM writes", stats.writes),
      field("In review", stats.review), field("Opted out", stats.suppressed),
      field("In meeting now", leads.filter(l => l.status === "meeting").length), field("Meetings recorded", stats.meetings)),
    el("dl", "s-money", field("Forecast", dollars(stats.projected)), field("Won", dollars(stats.won))),
    el("p", "s-note", "Only requests in the meeting stage count toward the forecast. A buyer who has opted out leaves the forecast. Their meeting stays in the history."));
  const example = fixtures.buyers.find(buyer =>
    fixtures.accounts.filter(account => account.domain === buyer.email.split("@")[1]).length > 1);
  if (example && lead.buyer !== example.id) {
    trace.append(el("p", "s-tip", el("strong", "", "Try an ambiguous match. "),
      "Start a new request as ", example.name, " to see how sales handles multiple accounts."));
  }
  return trace;
}


function ledgerPanel(state, lead, rows, ctx, verdict, pending) {
  const total = state.ledger.reduce((sum, row) => sum + row.writes, 0);
  const matches = total === state.stats.writes;
  const panel = el("section", "ink-panel s-ledger",
    el("p", "eyebrow signal", "Action ledger"),
    el("div", "s-invariant" + (matches ? "" : " mismatch"),
      el("h2", "", matches ? "Write counts match" : "Write counts disagree"),
      el("p", "", `At event ${state.ledger.at(-1).seq} · Ledger ${total} / CRM ${state.stats.writes}`)));
  panel.append(el("p", "s-definition", "A write is one logical change. Recording that a buyer opted out counts once, even across several requests."));
  if (pending) panel.append(el("p", "s-verdict", "Confirmation lost. Counts checked again after the reply."));
  else if (verdict) panel.append(el("p", "s-verdict", verdict));
  const filter = el("select");
  filter.append(new Option(lead.id + " · Latest five events", "recent"), new Option("All requests", "all"));
  for (const item of state.leads) {
    filter.append(new Option(item.id + " · " + item.name + " · Full history", item.id));
  }
  const events = el("ol", "s-events");
  events.setAttribute("aria-label", "Ledger events, newest first");
  function showEvents() {
    const selected = filter.value === "recent" ? rows.slice(-5) :
      state.ledger.filter(row => filter.value === "all" || row.request === filter.value);
    events.replaceChildren(...selected.reverse().map(row => el("li", "",
      el("span", "", String(row.seq).padStart(2, "0")),
      el("div", "", el("strong", "", row.request || "System", " · ", eventNames[row.type] || displayText(row.label)),
        el("p", "", displayText(row.detail))),
      el("span", "s-via", origins[row.via] || "System"),
      el("b", "", "+" + row.writes))));
    events.scrollTop = 0;
    events.tabIndex = selected.length > 3 ? 0 : -1;
  }
  showEvents();
  filter.addEventListener("change", showEvents);
  panel.append(el("label", "s-filter", "Filter by request", filter),
    el("div", "s-columns eyebrow", el("span", "", "Newest first"), "CRM writes"),
    events, button(null, "Open full ledger →", () => ctx.go("ledger"), "btn"));
  return panel;
}

function outcome(payload, next) {
  const { result, stats } = next;
  const lead = next.leads.find(l => l.id === result.id);
  const before = stats.writes - result.writes;
  const counts = `CRM writes ${before}, then ${stats.writes}.`;
  const message = result.duplicate && payload.action !== "webhook"
    ? "Already recorded. " + nextStep(lead) : displayText(result.message);
  const label = payload.action === "webhook" ? "Webhook" :
    payload.action === "reply" ? labels[payload.kind] : null;
  return { message: (label ? label + " · " : "") + message, counts, ms: result.ms };
}

function receipt(log) {
  const box = el("div", "s-feedback" + (log.error ? " s-warning" : ""));
  box.tabIndex = -1;
  for (const step of log.steps) {
    if (/^(reply-|decide-|resolve-|meeting$)/.test(log.id)) {
      const status = log.id === "meeting" ? "Meeting on record" :
        log.id.startsWith("reply-") ? "Reply checked" :
        log.id.startsWith("resolve-") ? "Account confirmed" : "Review saved";
      box.append(el("p", "", status + ". ", el("strong", "", step.counts)));
      continue;
    }
    box.append(el("p", "", step.message),
      el("p", "", el("strong", "", step.counts), el("span", "s-time", "Local · " + time(step.ms))));
  }
  if (log.error) box.append(el("p", "", log.error));
  return box;
}

function simulation(lead, replies, run) {
  const section = el("section", "s-sim", el("h2", "s-label", "Simulate a reply"));
  const notReady = lead.decided?.decision === "not_now";
  if (notReady) {
    section.append(el("p", "s-note", "A new interested reply is recorded, but the reviewer’s decision still stands."));
  }
  const controls = el("div", "s-replies");
  for (const { kind, text } of replies) {
    const id = "reply-" + kind;
    const control = button(id, labels[kind],
      () => run(id, [{action: "reply", id: lead.id, kind, lost: false}]),
      kind === "interested" && lead.status === "assigned" && !notReady ? "btn" : "btn secondary");
    const description = text + (kind === "stop" ? " Applies to all requests for this email." : "");
    control.title = description;
    const quote = el("span", "sr-only", description);
    quote.id = "s-quote-" + kind;
    control.setAttribute("aria-describedby", quote.id);
    controls.append(control, quote);
  }
  section.append(controls);
  return section;
}

function choices(lead, run, replies) {
  const section = el("section", "s-choices");
  const hold = lead.hold?.kind;
  if (hold === "account" || hold === "both") {
    if (lead.candidates.length) {
      const grid = el("div", "s-grid");
      for (const { company, owner, domain } of lead.candidates) {
        const id = "resolve-" + domain;
        grid.append(button(id, company + " · " + owner, () =>
          run(id, [{ action: "resolve", id: lead.id, account: domain }])));
      }
      section.append(el("h2", "s-label", hold === "both"
        ? "Choose the account first, then review the reply" : "Choose the matching account"), grid);
    }
  } else if (hold === "intent" && lead.owner) {
    const grid = el("div", "s-grid");
    for (const decision of ["interested", "not_now"]) {
      const id = "decide-" + decision;
      grid.append(button(id, decision === "interested" ? "Confirm interest" : "Buyer is not ready",
        () => run(id, [{action: "decide", id: lead.id, decision}])));
    }
    section.append(el("h2", "s-label", "Reviewer decision"),
      el("p", "", "“", replies.find(r => r.kind === "uncertain").text, "”"), grid);
  }
  return section;
}

// Recovery can apply a saved reply without writing it again. A sibling's
// opt out can block this request without a reply on this request.
function appliedReply(row) {
  return hasInterest(row) || row.type === "review" || (row.type === "suppress" && row.writes === 1);
}

function scenarios(lead, rows, ctx, run, log, pending) {
  const id = lead.id;
  const panel = el("section", "s-tests", el("h2", "s-title", "Try to break it"),
    el("p", "s-note", "The worker is the background job that saves replies into the CRM. A webhook is an automatic message from the email tool."));
  const grid = el("div", "s-grid s-all-tests");
  const latest = lead.last_reply;
  const staleReason = !latest ? "Apply a reply first." :
    Number(latest.source_time) === 0 ? "No earlier time." : "";
  const saved = rows.some(hasInterest);
  const optedOut = lead.status === "suppressed" ? "Buyer opted out." : "";
  const crashReason = optedOut || (saved ? "Reply already saved." : "");

  function scenario(name, label, expected, makeSteps, reason = "") {
    const disabledReason = ctx.up ? reason : "Restart the job first.";
    const active = name === log?.id || (name === "lost-reply" && log?.id === "retry-reply");
    const item = button(name, el("span", "", label), () => run(name, makeSteps()), "btn secondary s-action");
    const hint = el("span", "s-hint", disabledReason || expected);
    hint.id = "hint-" + name;
    item.disabled = Boolean(disabledReason);
    item.setAttribute("aria-label", label);
    item.setAttribute("aria-describedby", hint.id);
    item.append(hint);
    if (active && !item.disabled) item.classList.add("chosen");
    grid.append(item);
    if (active && (log.error || log.steps.length)) grid.append(receipt(log));
  }

  const webhook = (sent, kind = "interested") => ({ action: "webhook", id, event: ctx.newKey(), kind, sent });
  scenario("retry-request", "Retry same request", "No extra request.", () => [
    { action: "submit", key: lead.key, study: lead.study, buyer: lead.buyer,
      ...(lead.focus ? {focus: lead.focus} : {}) }
  ]);
  if (pending) {
    scenario("retry-reply", "Retry same reply", "No extra write.", () => [pending.payload]);
  } else {
    scenario("lost-reply", "Lose the confirmation", saved ? "Reply stays saved." : "Reply saved once.", () => [
      { action: "reply", id, kind: "interested", lost: true }
    ], optedOut);
  }
  for (const point of ["before", "after"]) {
    scenario("crash-" + point, "Crash " + point + " write",
      point === "before" ? "Restart saves once." : "Restart adds nothing.", () => [
        { action: "crash", id, kind: "interested", point: point + "_write" }
      ], crashReason);
  }
  if (pending) grid.append(el("p", "s-note", pending.message));
  scenario("webhook-duplicate", "Send one webhook twice", "No second write.", () => {
    const event = webhook(ctx.clock);
    return [event, event];
  });
  scenario("webhook-stale", "Older webhook", "Newer reply stands.", () => [
    webhook(0, latest.kind === "interested" ? "uncertain" : "interested")
  ], staleReason || optedOut);
  scenario("webhook-late", optedOut ? "Send a late webhook" : "Opt out, then send a late webhook",
    "Buyer stays opted out.", () => optedOut
      ? [webhook(0)] : [{ action: "reply", id, kind: "stop", lost: false }, webhook(0)]);
  panel.append(grid);
  panel.append(el("p", "s-note", "Once a buyer has opted out, that choice applies to every request for this email. Nothing is sent."));
  return panel;
}

export function renderSales(root, state, ctx) {
  const { leads, fixtures, stats, result } = state;
  const lead = leads.find(item => item.id === ctx.selectedId) || leads[0];
  const start = button("new-request", "New request", ctx.newRequest, "btn");
  const title = el("div", "", el("p", "eyebrow signal", "Sales / Fictional data"),
    el("h1", "", "Sales ", el("em", "", "workbench")));
  if (!lead) {
    sessions.delete(root);
    root.replaceChildren(el("div", "s-empty", title,
      el("p", "", "No requests yet. Start a research brief to see who receives it and why."), start));
    return;
  }

  // Request keys survive navigation. Display ids can repeat after a reset.
  const session = sessions.get(root) || { pending: new Map() };
  sessions.set(root, session);
  // A retry can still demonstrate a replay after the refresh confirmed the
  // write. Retire that offer when the decision changes in another tab.
  for (const [key, offer] of session.pending) {
    const current = leads.find(item => item.key === key);
    if (!current || current.status === "suppressed" || current.status !== offer.status) session.pending.delete(key);
  }
  const pending = session.pending.get(lead.key);
  const study = fixtures.studies.find(item => item.id === lead.study);
  const rows = state.ledger.filter(row => row.request === lead.id);
  const sameRequest = root.dataset.request === lead.key;
  const briefOpen = sameRequest && root.querySelector(".s-brief:not(.evidence)[open]");
  const evidenceOpen = sameRequest && root.querySelector(".evidence[open]");
  root.dataset.request = lead.key;

  const log = session.last?.key === lead.key && session.last.clock === state.clock ? session.last : null;
  const header = el("div", "bench-head", title, picker(state, lead, ctx, session.pending), start);
  const record = el("article", "s-record", handoff(lead, study, rows));
  const blocked = lead.status === "suppressed";
  if (lead.decided && !blocked) {
    record.append(el("p", "s-decision", "Reviewer decision · ", reviewerDecision(lead)));
  }
  if (state.worker.up) {
    if (blocked) {
      record.append(el("div", "s-end", el("p", "", "This request ends here. Start again with a different buyer."),
        button(null, "Choose another buyer", ctx.newRequest)));
    } else {
      record.append(el("p", "s-next", el("strong", "", "Next step. "), nextStep(lead)));
      if (lead.status === "interested" && lead.owner && !lead.meeting) {
        record.append(button("meeting", "Record simulated meeting",
          () => run("meeting", [{ action: "meeting", id: lead.id }]), "btn"));
      }
      if (log?.id === "meeting" && !lead.meeting) record.append(receipt(log));
      record.append(choices(lead, run, fixtures.replies));
      if (log && /^(resolve|decide)-/.test(log.id)) record.append(receipt(log));
      record.append(simulation(lead, fixtures.replies, run));
      if (log?.id.startsWith("reply-")) record.append(receipt(log));
    }
  }
  record.append(scenarios(lead, rows, { ...ctx, clock: state.clock, up: state.worker.up }, run, log, pending));
  if (lead.meeting && state.worker.up && !blocked) {
    record.append(button("meeting", "Replay saved meeting · No new booking", () => run("meeting", [{ action: "meeting", id: lead.id }])));
    if (log?.id === "meeting") record.append(receipt(log));
  }
  // The action may have become unavailable since this tab was last active.
  if (log && (log.error || log.steps.length) && !record.querySelector(".s-feedback")) {
    record.querySelector(".s-handoff").after(receipt(log));
  }
  record.append(interviewBrief(lead, study));
  const latest = log?.steps.at(-1);
  const verdict = latest ? latest.message + " " + latest.counts :
    result?.id === lead.id && !result.duplicate
      ? (result.added ? "Request saved." : displayText(result.message)) + " " + outcome({}, state).counts
      : null;
  const side = el("div", "s-side", ledgerPanel(state, lead, rows, ctx, verdict, pending),
    history(lead, stats, fixtures, leads));
  root.replaceChildren(header, el("div", "split", record, side));
  if (briefOpen) root.querySelector(".s-brief:not(.evidence)").open = true;
  if (evidenceOpen && lead.evidence) root.querySelector(".evidence").open = true;

  async function run(id, steps) {
    if (session.active) return;
    session.active = true;
    let current = state;
    let valid = true;
    const entry = { key: lead.key, id, steps: [] };
    const announce = document.getElementById("announce");
    announce.textContent = "";
    try {
      for (const payload of steps) {
        current = await ctx.act(payload);
        entry.steps.push(outcome(payload, current));
      }
      session.pending.delete(lead.key);
    } catch (error) {
      if (!error.current || error.current.generation !== state.generation) {
        valid = false;
        document.getElementById("feedback").textContent = error.message;
        return;
      }
      current = error.current;
      if (steps[0].lost && error.status === 503) {
        session.pending.set(lead.key, {
          status: current.leads.find(item => item.key === lead.key)?.status,
          message: error.message, payload: { ...steps[0], lost: false }
        });
      } else {
        entry.error = error.message;
      }
    } finally {
      session.active = false;
      session.last = { ...entry, clock: current.clock };
      if (valid && !root.hidden && root.dataset.request === lead.key) {
        renderSales(root, current, ctx);
        const retry = root.querySelector('[data-testid="retry-reply"]');
        const message = root.querySelector(".s-feedback");
        announce.textContent = message?.innerText || session.pending.get(lead.key)?.message || "";
        const target = entry.error ? message : !current.worker.up ? document.querySelector('[data-testid="restart"]') : retry || message;
        target?.focus({ preventScroll: true });
        target?.scrollIntoView({ block: "nearest" });
      }
    }
  }
}
