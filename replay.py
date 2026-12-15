"""Run the fictional buyer journey in a fresh loopback session."""
import argparse
import http.cookiejar
import json
import threading
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from server import make_server


DISPLAY = {
    "suppressed": "Opted out", "assigned": "Assigned", "interested": "Interested",
    "review": "In review", "intent": "Unclear reply", "meeting": "In meeting now",
    "duplicate": "Same action again", "ignored": "Late message ignored", "stale": "Older message ignored",
}


def require(ok, reason):
    if not ok:
        raise AssertionError(reason)


def run(origin):
    rows = []

    def check(scenario, expected, observed):
        require(expected == observed, f"{scenario}: expected {expected}, observed {observed}")
        def display(values):
            return ", ".join(str(DISPLAY.get(v, v)) for v in values)
        rows.append((scenario, display(expected), display(observed), "yes"))

    def client():
        return build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))

    browser = client()

    def load(opener=browser):
        with opener.open(origin + "/api/state", timeout=5) as response:
            return json.load(response)

    def action(action, status=200, **payload):
        body = json.dumps(dict(action=action, **payload)).encode()
        request = Request(origin + "/api/action", body, {
            "Content-Type": "application/json", "Origin": origin, "X-Demo-Generation": generation,
        })
        try:
            response = browser.open(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            data = json.load(response)
            require(response.status == status, f"{action} expected {status}, got {response.status}: {data}")
            return data

    def lead(state, key):
        matches = [x for x in state["leads"] if x["key"] == key]
        require(len(matches) == 1, "One lead required per submission key")
        return matches[0]

    start = load()
    generation = start["generation"]
    require(start["stats"]["leads"] == 0, "Expected empty session")
    first = dict(key="study_001", study="payments", buyer="avery")
    saved = action("submit", **first)
    a = lead(saved, first["key"])
    require(a["source"] == "Research newsletter" and a["owner"] == "Noah Ellis", "Wrong owner or source")
    require(a["status"] == "assigned" and saved["stats"]["leads"] == 1, "First request not assigned")
    again = action("submit", **first)
    require(again["result"]["added"] == again["result"]["writes"] == 0, "Request replay wrote data")
    require(again["stats"] == saved["stats"], "Request replay changed counts")
    action("submit", 409, **dict(first, study="cloud"))
    second = action("submit", **dict(first, key="study_002"))
    b = lead(second, "study_002")
    require(b["id"] != a["id"] and second["stats"]["leads"] == 2, "False merge on the same buyer")
    check("Writes on first, retry, new request", (1, 0, 1),
          tuple(s["result"]["writes"] for s in (saved, again, second)))

    reply = dict(id=a["id"], kind="interested")
    action("reply", 503, **reply, lost=True)
    committed = load()
    require(committed["stats"]["writes"] == second["stats"]["writes"] + 1, "Missing first commit")
    require(lead(committed, first["key"])["status"] == "interested", "Interest missing")
    retried = action("reply", **reply, lost=False)
    require(retried["result"]["duplicate"] and retried["result"]["writes"] == 0, "Reply written twice")
    require(committed["leads"] == retried["leads"] and committed["stats"] == retried["stats"], "Retry mutated CRM")
    check("Writes on lost confirmation, retry", (1, 0),
          (committed["stats"]["writes"] - second["stats"]["writes"], retried["result"]["writes"]))
    print("Fictional local run. Measured reply %.4f ms, retry %.4f ms." % (
        lead(committed, first["key"])["events"][-1]["ms"], retried["result"]["ms"]))

    booked = action("meeting", id=a["id"])
    twice = action("meeting", id=a["id"])
    require(booked["stats"] == twice["stats"] and twice["stats"]["meetings"] == 1, "Meeting counted twice")
    require(booked["stats"]["projected"] == 18000 and booked["stats"]["won"] == 0, "Incorrect attribution")
    require(lead(booked, first["key"])["meeting"] and not lead(booked, "study_002")["meeting"], "Wrong request credited")
    print("Research newsletter > Avery Patel > Noah Ellis > Interested. Forecast only. No real revenue.")
    check("Meetings recorded, forecast, won", (1, 18000, 0),
          tuple(twice["stats"][k] for k in ("meetings", "projected", "won")))
    uncertain = action("reply", id=b["id"], kind="uncertain", lost=False)
    require(lead(uncertain, "study_002")["status"] == "review", "Uncertainty must go to review")
    action("meeting", 409, id=b["id"])
    action("reply", id=b["id"], kind="stop", lost=False)
    later = action("submit", **dict(first, key="study_003"))
    require(all(x["status"] == "suppressed" for x in later["leads"]), "Opt out did not persist by address")
    require(later["stats"]["meetings"] == 1, "Suppression erased meeting history")
    action("meeting", 409, id=lead(later,"study_003")["id"])
    check("Requests marked opted out, meetings recorded", (3, 1),
          (later["stats"]["suppressed"], later["stats"]["meetings"]))

    for buyer in ("rowan", "jules"):
        key = "account_" + buyer
        case = action("submit", key=key, study="research", buyer=buyer)
        x = lead(case, key)
        require(x["status"] == "review" and not x["owner"], "Invalid automatic owner")
        next_case = action("reply", id=x["id"], kind="interested", lost=False)
        require(lead(next_case, key)["status"] == "review", "Interest bypassed account review")
        action("meeting", 409, id=x["id"])
    other = action("submit", key="account_mira", study="cloud", buyer="mira")
    require(lead(other, "account_mira")["owner"] == "Sam Rivera", "Opt out leaked to another address")
    require(load(client())["stats"]["leads"] == 0, "New session saw another session")
    cleared = action("reset")
    require(cleared["stats"] == start["stats"] and not load()["leads"], "Reset failed")
    check("Account holds, reset", (2, 0), (other["stats"]["review"], cleared["stats"]["leads"]))
    generation = cleared["generation"]

    def crash_and_restart(point, expected):
        name = "Writes at crash " + point.replace("_", " ") + ", restart"
        key = "crash_" + point
        before = action("submit", **dict(first, key=key))
        rid = lead(before, key)["id"]
        down = action("crash", id=rid, kind="interested", point=point)
        require(down["worker"] == {"up": False, "pending": 1}, name + ": missing work")
        require(lead(down, key)["status"] == "assigned", name + ": reply visible too soon")
        require(down["ledger"][-1]["type"] == "crash", name + ": missing crash")
        action("meeting", 409, id=rid)
        up = action("restart")
        require(up["worker"] == {"up": True, "pending": 0}, name + ": recovery incomplete")
        require(up["stats"]["recovered"] == before["stats"]["recovered"] + 1, name + ": recovery count")
        recovered, restart = up["ledger"][-2:]
        require((recovered["type"], restart["type"]) == ("recovered", "restart"), name + ": ledger")
        require(recovered["writes"] == expected[1] and restart["writes"] == 0, name + ": ledger writes")
        for field in ("status", "owner", "meeting", "projected"):
            require(lead(up, key)[field] == lead(committed, first["key"])[field], name + ": " + field)
        check(name, expected, (down["stats"]["writes"] - before["stats"]["writes"],
                               up["stats"]["writes"] - down["stats"]["writes"]))

    crash_and_restart("after_write", (1, 0))
    crash_and_restart("before_write", (0, 1))

    def ignored(name, before, delivery, reason):
        after = action("webhook", **delivery)
        require(after["leads"] == before["leads"], name + ": lead changed")
        require(after["stats"]["ignored"] == before["stats"]["ignored"] + 1, name + ": ignored count")
        require(after["result"]["writes"] == after["ledger"][-1]["writes"] == 0, name + ": write")
        check(name + ", writes", (reason, 0), (after["ledger"][-1]["type"],
                                              after["stats"]["writes"] - before["stats"]["writes"]))
        return after

    new = action("submit", **dict(first, key="webhook_01"))
    rid = lead(new, "webhook_01")["id"]
    delivery = dict(id=rid, kind="interested", event="interest_01", sent=new["clock"])
    applied = action("webhook", **delivery)
    require(applied["stats"]["writes"] == new["stats"]["writes"] + 1, "Webhook was not saved")
    require(lead(applied, "webhook_01")["status"] == "interested", "Interest missing")
    duplicate = ignored("Duplicate webhook", applied, delivery, "duplicate")
    ignored("Stale webhook", duplicate, dict(delivery, event="old_reply", kind="uncertain", sent=0), "stale")
    stopped = action("reply", id=rid, kind="stop", lost=False)
    late = ignored("Late message after buyer opted out", stopped,
                   dict(delivery, event="late_reply", sent=stopped["clock"]), "ignored")
    require(lead(late, "webhook_01")["status"] == "suppressed", "Late delivery lifted opt out")
    action("meeting", 409, id=rid)
    require(load()["stats"]["meetings"] == 0, "Meeting after opt out")

    held = action("submit", key="resolve_01", study="research", buyer="rowan")
    row = lead(held, "resolve_01")
    require(row["status"] == "review" and len(row["candidates"]) > 1, "Expected an unclear match")
    chosen = row["candidates"][0]
    selection = dict(id=row["id"], account=chosen["domain"])
    resolved = action("resolve", **selection)
    owner = lead(resolved, "resolve_01")
    require(owner["owner"] == chosen["owner"] and owner["status"] == "assigned", "Wrong assignment")
    require(owner["resolved"]["account"] == selection["account"], "Wrong account")
    require(resolved["ledger"][-1]["via"] == "reviewer", "Missing reviewer")
    repeat = action("resolve", **selection)
    check("Writes to resolve unclear match, retry", (1, 0),
          (resolved["stats"]["writes"] - held["stats"]["writes"],
           repeat["stats"]["writes"] - resolved["stats"]["writes"]))
    require(sum(r["writes"] for r in repeat["ledger"]) == repeat["stats"]["writes"], "Ledger mismatch")

    def fresh(buyer="avery"):
        nonlocal generation
        generation = action("reset")["generation"]
        return action("submit", **dict(first, buyer=buyer))["leads"][0]["id"]

    def refused(name, **payload):
        before = load()
        action(name, 409, **payload)
        require(load() == before, f"Refused {name} changed state")

    rid = fresh()
    interest = dict(id=rid, event="source_01", kind="interested", sent=1)
    action("webhook", **interest)
    refused("webhook", **dict(interest, kind="stop"))
    check("Reused delivery, state unchanged", ("interested", 2),
          (load()["leads"][0]["status"], load()["stats"]["writes"]))
    stopped = action("webhook", id=rid, event="delayed_stop", kind="stop", sent=0)
    refused("meeting", id=rid)
    check("Delayed stop, meeting refused", ("suppressed", 0),
          (stopped["leads"][0]["status"], stopped["stats"]["meetings"]))

    rid = fresh()
    # The second delivery is newer at source but older than the first processing tick.
    action("webhook", id=rid, event="first_time", kind="interested", sent=0)
    held = action("webhook", id=rid, event="next_time", kind="uncertain", sent=1)
    refused("meeting", id=rid)
    check("Newer unclear reply by source time", ("review", "intent"),
          (held["leads"][0]["status"], held["leads"][0]["hold"]["kind"]))
    declined = action("decide", id=rid, decision="not_now")
    refused("meeting", id=rid)
    check("Not now, meeting refused", ("assigned", 0),
          (declined["leads"][0]["status"], declined["stats"]["meetings"]))

    rid = fresh("rowan")
    both = action("reply", id=rid, kind="uncertain", lost=False)["leads"][0]
    require(both["hold"] == {"kind": "both"}, "Missing combined hold")
    refused("decide", id=rid, decision="interested")
    choice = both["candidates"][0]
    picked = action("resolve", id=rid, account=choice["domain"])["leads"][0]
    require(picked["owner"] == choice["owner"], "Account owner missing")
    refused("meeting", id=rid)
    check("Account chosen, intent held", ("review", "intent"), (picked["status"], picked["hold"]["kind"]))
    decided = action("decide", id=rid, decision="interested")["leads"][0]
    require(decided["hold"] is None, "Reviewer did not clear the intent hold")
    booked = action("meeting", id=rid)
    check("Reviewer interested, meeting allowed", ("interested", 1),
          (decided["status"], booked["stats"]["meetings"]))

    rid = fresh()
    action("reply", id=rid, kind="interested", lost=False)
    replayed = action("reply", id=rid, kind="interested", lost=False)
    events = replayed["ledger"]
    require(events[-1]["type"] == "duplicate" and events[-1]["via"] == "browser", "Missing browser retry")
    check("Request, reply, retry in ledger", (1, 1, 0), tuple(row["writes"] for row in events))
    booked = action("meeting", id=rid)
    require(booked["stats"]["projected"] == 18000, "Missing forecast before opt out")
    stopped = action("reply", id=rid, kind="stop", lost=False)
    source, conversion, types = stopped["reports"]
    require([r["id"] for r in stopped["reports"]] == ["by_source", "conversion", "by_type"], "Report order")
    def only_row(report):
        row, = report["rows"]
        return dict(zip(report["columns"], row, strict=True))

    now, history = only_row(source), only_row(conversion)
    require(stopped["stats"]["meetings"] == history["recorded_meetings"] == 1, "Lost meeting history")
    require(stopped["stats"]["projected"] == stopped["leads"][0]["projected"] == 0, "Opt out in forecast")
    check("Buyer opted out: recorded, current, forecast, %", (1, 0, 0, 100),
          (now["recorded_meetings"], now["meeting"], now["projected"], history["request_to_meeting_pct"]))

    # R13. Review changes the stage without creating another meeting.
    rid = fresh()
    action("reply", id=rid, kind="interested", lost=False)
    booked = action("meeting", id=rid)
    held = action("reply", id=rid, kind="uncertain", lost=False)
    require(held["leads"][0]["status"] == "review" and held["stats"]["projected"] == 0,
            "Unclear reply did not pause the forecast")
    restored = action("decide", id=rid, decision="interested")
    reviewed = restored["leads"][0]
    require(reviewed["meeting"] and reviewed["hold"] is None, "Meeting history or review changed")
    require("meeting is already recorded" in reviewed["briefing"].lower(), "Missing recorded meeting reminder")
    require(sum(r["type"] == "meeting" for r in restored["ledger"]) == 1, "Second meeting in ledger")
    require(reviewed["projected"] == booked["stats"]["projected"] == 18000, "Meeting forecast not restored")
    check("Reviewer restores stage, meetings, forecast", ("meeting", 1, 18000),
          (reviewed["status"], restored["stats"]["meetings"], restored["stats"]["projected"]))

    # R14 and R16. A distinct delivery can move the source time without a CRM write.
    rid = fresh()
    require(load()["leads"][0]["last_reply"] is None, "New request already has a reply")
    early = action("webhook", id=rid, event="interest_at_1", kind="interested", sent=1)
    require(early["leads"][0]["last_reply"] == {"kind": "interested", "source_time": 1},
            "First reply time missing")
    newer = action("webhook", id=rid, event="interest_at_3", kind="interested", sent=3)
    require(newer["leads"][0]["last_reply"] == {"kind": "interested", "source_time": 3},
            "Same reply did not advance its source time")
    require(newer["result"]["writes"] == newer["ledger"][-1]["writes"] == 0, "Same reply written twice")
    older = action("webhook", id=rid, event="unclear_at_2", kind="uncertain", sent=2)
    require(older["leads"] == newer["leads"] and older["ledger"][-1]["writes"] == 0,
            "Older message changed the decision")
    check("Latest reply time, extra writes, message at 2", (3, 0, "stale"),
          (older["leads"][0]["last_reply"]["source_time"], older["stats"]["writes"] - early["stats"]["writes"],
           older["ledger"][-1]["type"]))

    # R15. Stop first on the second request so the first request ID cannot be guessed.
    sibling = fresh()
    original = action("submit", **dict(first, key="stop_origin"))["leads"][0]["id"]
    stopped = action("reply", id=original, kind="stop", lost=False)
    repeated = action("reply", id=sibling, kind="stop", lost=False)
    row = repeated["ledger"][-1]
    require(repeated["ledger"][:-1] == stopped["ledger"] and row["request"] == sibling
            and original in row["detail"], "Repeated stop lost the original request")
    require(repeated["leads"] == stopped["leads"] and repeated["stats"] == stopped["stats"],
            "Repeated stop changed the buyer or totals")
    later = action("submit", **dict(first, key="after_stop"))
    require(later["leads"][0]["status"] == "suppressed" and original in later["leads"][0]["reason"]
            and original in later["ledger"][-1]["detail"], "Later request lost the original stop")
    check("Buyer already opted out, extra writes in API and ledger", (0, 0),
          (repeated["result"]["writes"], row["writes"]))
    require(action("reset")["stats"] == start["stats"], "Final reset failed")

    rows.insert(0, ("Scenario", "Expected", "Observed", "Pass"))
    widths = [max(map(len, column)) for column in zip(*rows)]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, help="Use an existing local server instead of starting one.")
    port = parser.parse_args().port
    if port is not None:
        return run(f"http://127.0.0.1:{port}")
    with make_server(port=0) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            run(f"http://127.0.0.1:{server.server_port}")
        finally:
            server.shutdown()
            worker.join()


if __name__ == "__main__":
    main()
