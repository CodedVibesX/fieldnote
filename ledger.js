function element(tag, className, ...content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...content);
  return node;
}

function table(id, name, headers) {
  const node = element("table", "", element("thead", "", element("tr", "",
    ...headers.map(label => element("th", "", label)))), element("tbody"));
  node.dataset.testid = id;
  node.setAttribute("aria-label", name);
  return node;
}

function invariant(state) {
  const sum = state.ledger.reduce((total, row) => total + row.writes, 0);
  const matches = sum === state.stats.writes;
  const line = element("p", matches ? "l-balance" : "l-balance l-warning",
    element("strong", "", (matches ? "Write counts match" : "Warning! Write counts do not match") +
      (state.ledger.length ? " at event " + state.ledger.at(-1).seq : " before any events")),
    element("span", "", "Session writes · Ledger " + sum + " / CRM " + state.stats.writes));
  line.dataset.testid = "ledger-invariant";
  line.setAttribute("role", matches ? "status" : "alert");
  return line;
}

const origins = {
  browser: "Workbench", webhook: "Email tool", recovery: "Recovery", reviewer: "Reviewer"
};

const eventNames = {
  request: "Demo request", reply: "Reply saved", meeting: "Meeting recorded",
  suppress: "Buyer opted out", review: "Held for a person", resolve: "Account chosen",
  decide: "Reviewer decision", duplicate: "Same action again", stale: "Older message ignored",
  ignored: "Late message ignored", crash: "Background job stopped", recovered: "Reply recovered",
  restart: "Background job restarted"
};

const dollars = amount => "$" + amount.toLocaleString("en-US");
const eventName = type => eventNames[type] || "Other event";
const detail = text => text.replace(/\bWorker\b/g, "Background job").replace(/\bworker\b/g, "background job");

function ledgerPanel(state) {
  const log = table("ledger-table", "Actions, newest first", ["No.", "What happened", "From", "CRM writes"]);
  const select = element("select", "", new Option("All requests", ""));
  for (const lead of state.leads) select.add(new Option(lead.id + " / " + lead.name, lead.id));

  const coverage = element("p", "l-coverage");
  coverage.setAttribute("aria-live", "polite");
  function filter() {
    coverage.textContent = select.value
      ? "Events for " + select.value + " include any other request where this buyer opted out. Totals cover all requests."
      : "All events, newest first. Select a request to see its history, including where the buyer opted out.";
    const rows = [];
    for (let i = state.ledger.length - 1; i >= 0; i--) {
      const row = state.ledger[i];
      if (select.value && row.request !== select.value) continue;
      rows.push(element("tr", "",
        element("td", "l-seq", String(row.seq)),
        element("td", "l-event", element("strong", "", eventName(row.type)),
          element("span", "l-id", row.request || "System"),
          element("p", "", detail(row.detail))),
        element("td", "l-via", origins[row.via] || "System"),
        element("td", row.writes ? "l-write" : "l-zero", "+" + row.writes)));
    }
    log.tBodies[0].replaceChildren(...rows);
    if (log.parentElement) log.parentElement.scrollTop = 0;
  }
  select.addEventListener("change", filter);
  filter();

  const last = state.ledger.at(-1);
  const panel = element("div", "l-panel",
    element("div", "l-head", element("h2", "", "Action ledger"),
      element("label", "", "Filter by request", select)),
    invariant(state));
  if (last) {
    panel.append(element("p", "l-last", element("strong", "", "Latest in session · " + eventName(last.type) + ". "),
      detail(last.type === "restart" && state.result?.message ? state.result.message : last.detail)));
  }
  const history = element("div", "l-history", log);
  history.tabIndex = 0;
  history.setAttribute("role", "region");
  history.setAttribute("aria-label", "Scroll through actions");
  panel.append(coverage, history);
  if (!last) panel.append(element("p", "l-empty", "Play a proof in the tour or submit a request to see its history."));
  return panel;
}

function reportView(report) {
  const {id, title, columns, rows, sql} = report;
  const names = {
    source: "Source", requests: "Requests", assigned: "Assigned", interested: "Interested",
    review: "In review", suppressed: "Opted out", meeting: "In meeting now",
    recorded_meetings: "Meetings recorded", projected: "Forecast",
    interested_replies: "Interested replies", request_to_meeting_pct: "Request to meeting %",
    type: "Event type", events: "Events", writes: "CRM writes"
  };
  const headings = columns.map(key => names[key] || "Other");
  const result = table("report-" + id, title, headings);
  for (const row of rows) {
    const cells = row.map((value, i) => {
      let display = value;
      if (columns[i] === "projected") display = dollars(value);
      if (columns[i] === "request_to_meeting_pct") display = value + "%";
      if (columns[i] === "type") display = eventName(value);
      const cell = element("td", "", display);
      cell.dataset.label = headings[i];
      return cell;
    });
    result.tBodies[0].append(element("tr", "", ...cells));
  }
  const pre = element("pre", "", sql);
  pre.id = "ledger-sql-" + id;
  pre.tabIndex = 0;
  pre.setAttribute("aria-label", title + " SQL");
  const toggle = element("button");
  toggle.type = "button";
  toggle.dataset.testid = "show-sql-" + id;
  toggle.setAttribute("aria-controls", pre.id);
  
  function show(visible) {
    pre.hidden = !visible;
    toggle.textContent = visible ? "Hide SQL" : "Show SQL";
    toggle.setAttribute("aria-expanded", String(visible));
    toggle.setAttribute("aria-label", toggle.textContent + " for " + title);
  }
  show(false);
  toggle.addEventListener("click", () => show(pre.hidden));
  const section = element("div", "l-report",
    element("div", "l-head", element("h2", "", title), toggle), result);
  if (!rows.length) section.append(element("p", "l-empty", "No data in this session yet."));
  if (id === "by_source") section.append(element("p", "l-foot",
    "Forecast includes only requests in meeting now. Buyers who opted out leave the forecast. Their recorded meetings stay in the history."));
  if (id === "conversion") section.append(
    element("p", "l-foot", "A meeting can follow a reviewer’s decision, so a row can show a meeting without an interested reply from the buyer."),
    element("p", "l-foot", "Conversion is meetings recorded divided by requests, rounded to a whole percent. It includes buyers who later opted out."));
  section.append(pre);
  return section;
}

export function renderLedger(root, state, ctx) {
  const worker = state.worker.up ? "The background job is running." : "The background job stopped. Restart it to finish saving replies.";
  const head = element("div", "l-intro",
    element("div", "", element("p", "l-kicker", "Session history  /  Fictional data"),
      element("h1", "", "Follow the ", element("em", "", "writes"))),
    element("p", "l-worker", element("strong", "", worker), "Waiting for confirmation · " + state.worker.pending));
  const reports = element("div", "l-reports",
    element("p", "l-kicker", "All requests  /  Fictional data"),
    ...state.reports.map(reportView),
    element("p", "l-foot", "A write is one logical change. Marking a buyer as opted out counts once across all their requests. Won " + dollars(state.stats.won) + "."));
  root.replaceChildren(head, element("div", "l-grid", ledgerPanel(state), reports));
}
