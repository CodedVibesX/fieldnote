"""Local request routing. The caller serializes access to each session."""

import json
import re
import sqlite3
from copy import deepcopy
from pathlib import Path
from time import perf_counter_ns
from weakref import finalize


ROOT = Path(__file__).resolve().parent
# Keep each running process on the same data and schema as its imported code.
SCHEMA = (ROOT / "schema.sql").read_text(encoding="utf8")
FIXTURES = json.loads((ROOT / "fixtures.json").read_text(encoding="utf8"))
FIELDS = {
    "submit": {"key", "study", "buyer"},
    "reply": {"id", "kind"},
    "meeting": {"id"},
    "webhook": {"id", "event", "kind", "sent"},
    "crash": {"id", "kind", "point"},
    "restart": set(),
    "resolve": {"id", "account"},
    "decide": {"id", "decision"},
    "reset": set(),
}


REPORTS = (
    ("by_source", "Requests by source", """SELECT source, COUNT(*) AS requests,
       COUNT(*) FILTER (WHERE status = 'assigned') AS assigned,
       COUNT(*) FILTER (WHERE status = 'interested') AS interested,
       COUNT(*) FILTER (WHERE status = 'review') AS review,
       COUNT(*) FILTER (WHERE status = 'suppressed') AS suppressed,
       COUNT(*) FILTER (WHERE status = 'meeting') AS meeting,
       SUM(p.meeting) AS recorded_meetings,
       SUM(projected) AS projected
FROM pipeline AS p
GROUP BY source
ORDER BY source"""),
    ("conversion", "Requests that led to meetings", """SELECT p.source, COUNT(*) AS requests,
       COUNT(i.request_id) AS interested_replies,
       SUM(p.meeting) AS recorded_meetings,
       CAST(ROUND(100.0 * SUM(p.meeting) / COUNT(*)) AS INTEGER) AS request_to_meeting_pct
FROM pipeline AS p
LEFT JOIN events AS i
  ON i.request_id = p.id AND i.kind = 'interested'
GROUP BY p.source
ORDER BY p.source"""),
    ("by_type", "Events and CRM writes", """SELECT type, COUNT(*) AS events, SUM(writes) AS writes
FROM ledger
GROUP BY type
ORDER BY type"""),
)


def _result(start, message, public_id=None, *, writes=0, added=0, duplicate=False):
    return dict(id=public_id, duplicate=duplicate, added=added, writes=writes,
                ms=(perf_counter_ns() - start) / 1_000_000, message=message)


class Error(ValueError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def _briefing(lead, topic):
    owner = lead["owner"]
    match lead["status"]:
        case "suppressed":
            return "This buyer opted out. Do not contact them about any study."
        case "review" if not owner and not lead["candidates"]:
            return f"No matching account exists for {lead['company']}. This request stays in review."
        case "review" if not owner:
            return f"Verify the account for {lead['company']} before assigning the {topic} request."
        case "review":
            return f"Ask {owner} to review the reply before any further action on {topic}."
        case "assigned" if lead["decided"] and lead["decided"]["decision"] == "not_now":
            return "The buyer is not ready. Do not schedule a meeting."
        case "assigned":
            return f"Have {owner} review the {topic} brief and wait for a reply."
        case "interested":
            return f"Record a simulated meeting with {owner} to discuss {topic}."
        case "meeting":
            return f"The meeting is already recorded. Prepare the {topic} interview plan for {owner}."


class Engine:
    def __init__(self):
        self._fixtures = deepcopy(FIXTURES)
        self._buyers = {b["id"]: b for b in self._fixtures["buyers"]}
        self._topics = {s["id"]: s["topic"] for s in self._fixtures["studies"]}
        self._choices = {(s["id"], c["id"]): c for s in self._fixtures["studies"] for c in s["choices"]}
        self._replies = {r["kind"]: r["text"] for r in self._fixtures["replies"]}
        self._db = sqlite3.connect(":memory:", check_same_thread=False)
        finalize(self, self._db.close)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        with self._db:
            self._db.executemany(
                "INSERT INTO accounts VALUES (:domain, :account_domain, :company, :owner)",
                ({"account_domain": a["domain"], **a} for a in self._fixtures["accounts"]),
            )
            self._db.executemany("INSERT INTO studies VALUES (:id, :value)", self._fixtures["studies"])

    def _reports(self):
        reports = []
        for name, title, sql in REPORTS:
            cursor = self._db.execute(sql)
            reports.append(dict(id=name, title=title, sql=sql,
                                columns=[c[0] for c in cursor.description],
                                rows=[list(row) for row in cursor]))
        return reports

    def _pending(self):
        return self._db.execute("SELECT * FROM outbox WHERE status <> 'confirmed' ORDER BY rowid").fetchall()

    def _candidates(self, email):
        # Multiple companies can receive mail at one shared domain.
        rows = self._db.execute("""
            SELECT account_domain AS domain, company, owner
            FROM accounts WHERE domain = ? ORDER BY rowid
        """, (email.rsplit("@", 1)[1],))
        return [dict(row) for row in rows]

    def state(self):
        history = {}
        for event in self._db.execute("SELECT request_id, label, detail, ms FROM events ORDER BY seq"):
            item = dict(event)
            history.setdefault(item.pop("request_id"), []).append(item)

        resolutions = {r["request_id"]: r for r in self._db.execute("SELECT * FROM resolutions")}
        decisions = {r["request_id"]: dict(decision=r["decision"], tick=r["tick"])
                     for r in self._db.execute("SELECT * FROM decisions")}
        leads = []
        for row in self._db.execute("SELECT * FROM pipeline ORDER BY id DESC"):
            buyer = self._buyers[row["buyer"]]
            lead = dict(row)
            lead.update(id=f"Q{row['id']:03d}", meeting=bool(row["meeting"]),
                        name=buyer["name"], company=buyer["company"], source=buyer["source"],
                        events=history[row["id"]])
            lead["candidates"] = self._candidates(row["email"])
            lead["last_reply"] = self._latest_reply(row)
            choice = resolutions.get(row["id"])
            lead["resolved"] = (dict(account=choice["account"], owner=row["owner"], tick=choice["tick"])
                                if choice else None)
            lead["decided"] = decisions.get(row["id"])
            lead["hold"] = None
            if row["status"] == "review":
                if row["owner"]:
                    lead["hold"] = dict(kind="intent")
                else:
                    lead["hold"] = dict(kind="both" if self._intent_held(row) else "account")
            lead["briefing"] = _briefing(lead, self._topics[row["study"]])
            evidence = self._choices.get((row["study"], row["focus"]))
            lead["evidence"] = deepcopy(evidence)
            if evidence and lead["status"] not in ("suppressed", "review"):
                lead["briefing"] += f" Start with the {evidence['expert']} for the {evidence['label'].lower()} question."
            leads.append(lead)
        stats = dict(self._db.execute("SELECT * FROM metrics").fetchone())
        ledger = [dict(r) for r in self._db.execute("SELECT * FROM ledger ORDER BY seq")]
        pending = len(self._pending())
        return dict(fixtures=deepcopy(self._fixtures), leads=leads, stats=stats, result=None,
                    ledger=ledger, reports=self._reports(), worker=dict(up=not pending, pending=pending),
                    clock=ledger[-1]["tick"] if ledger else 0)

    def _validate(self, action, data):
        if type(action) is not str or action not in FIELDS:
            raise Error(400, "Unknown action.")
        required = FIELDS[action]
        if action == "submit" and type(data) is dict and "focus" in data:
            required = required | {"focus"}
        if (type(data) is not dict or data.keys() != required
                or any(type(v) is not str for k, v in data.items() if k != "sent")):
            raise Error(400, "Invalid action fields.")
        if action == "submit":
            if not re.fullmatch("[A-Za-z0-9_]{8,64}", data["key"]):
                raise Error(400, "Invalid request key.")
            if data["buyer"] not in self._buyers or data["study"] not in self._topics:
                raise Error(400, "Choose a listed buyer and study.")
            if "focus" in data and (data["study"], data["focus"]) not in self._choices:
                raise Error(400, "Choose an answer from this study.")
        if "id" in data and not re.fullmatch("Q(?:[0-9]{3}|[1-9][0-9]{3,})", data["id"]):
            raise Error(400, "Invalid request ID.")
        if action == "webhook":
            if not re.fullmatch("[A-Za-z0-9_]{8,64}", data["event"]):
                raise Error(400, "Invalid delivery ID.")
            if type(data["sent"]) is not int or data["sent"] < 0:
                raise Error(400, "Invalid reply time.")
        if action == "crash" and (data["kind"] != "interested"
                                  or data["point"] not in ("before_write", "after_write")):
            raise Error(400, "Choose when to interrupt an interested reply.")
        if action == "resolve" and not re.fullmatch("[a-z0-9]+(?:[.][a-z0-9]+)+", data["account"]):
            raise Error(400, "Invalid account domain.")
        if action == "decide" and data["decision"] not in ("interested", "not_now"):
            raise Error(400, "Choose interested or not now.")
        if action in ("reply", "webhook") and data["kind"] not in self._replies:
            raise Error(400, "Choose a listed reply.")

    def apply(self, action, payload):
        start = perf_counter_ns()
        with self._db:
            self._db.execute("BEGIN IMMEDIATE")
            pending = self._pending()
            if pending and action not in ("restart", "reset"):
                raise Error(409, "The background job stopped. Restart it to finish the reply.")
            self._validate(action, payload)
            if action == "reset":
                self._db.execute("DELETE FROM requests")
                self._db.execute("DELETE FROM crm_writes")
                self._db.execute("DELETE FROM deliveries")
                self._db.execute("DELETE FROM ledger")
                return self.state()

            # Only an action that appends to the ledger advances the clock.
            # All rows in a single recovery pass share one tick.
            tick = self._db.execute("SELECT COALESCE(MAX(tick), 0) + 1 FROM ledger").fetchone()[0]
            if action == "restart":
                result = self._restart(start, tick, pending)
            elif action == "submit":
                result = self._submit(start, tick, **payload)
            elif action == "webhook":
                result = self._webhook(start, tick, payload)
            else:
                lead = self._lead(payload["id"][1:])
                if action == "crash":
                    result = self._crash(start, tick, lead, payload["point"])
                elif action == "resolve":
                    result = self._resolve(start, tick, lead, payload["account"])
                elif action == "decide":
                    result = self._decide(start, tick, lead, payload["decision"])
                else:
                    result = self._advance(start, tick, lead, payload.get("kind", action))
            if result["duplicate"] and action != "webhook":
                if action == "reply" and payload["kind"] == "stop":
                    detail = lead["reason"]
                else:
                    detail = "The same action was tried again. Nothing was written twice."
                self._log(tick, result["id"], "duplicate", "Same action again", detail, 0, "browser")
            return dict(self.state(), result=result)

    def _lead(self, request_id):
        lead = self._db.execute("SELECT * FROM pipeline WHERE id = ?", (request_id,)).fetchone()
        if not lead:
            raise Error(404, "Request not found.")
        return lead

    def _submit(self, start, tick, key, study, buyer, focus=None):
        existing = self._db.execute("SELECT * FROM requests WHERE key = ?", (key,)).fetchone()
        if existing:
            if (study, buyer, focus) != (existing["study"], existing["buyer"], existing["focus"]):
                raise Error(409, "This key already belongs to a different request.")
            return self._replay(start, existing, "submit")

        person = self._buyers[buyer]
        email = person["email"]
        owner, status, reason = self._route(email)
        request = self._db.execute("""
            INSERT INTO requests (key, study, buyer, source, email, owner, status, reason, focus)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (key, study, buyer, person["source"], email, owner, status, reason, focus))
        detail = f"From {person['source']} for {self._topics[study]}. {reason}"
        if focus:
            detail += f" Mock interview choice: {self._choices[study, focus]['label']}."
        return self._record(start, tick, request.lastrowid, "submit", "Demo request", detail,
                            "request", reason, "browser")

    def _route(self, email):
        stop = self._db.execute("""
            SELECT e.request_id FROM requests AS r JOIN events AS e ON e.request_id = r.id
            WHERE r.email = ? AND e.kind = 'stop' ORDER BY e.seq LIMIT 1
        """, (email,)).fetchone()
        if stop:
            return None, "suppressed", f"This buyer opted out on Q{stop['request_id']:03d}. Do not contact them."

        domain = email.rsplit("@", 1)[1]
        matches = self._candidates(email)
        if len(matches) == 1:
            owner = matches[0]["owner"]
            return owner, "assigned", f"One account matches {domain}. Assigned to {owner}."
        if matches:
            return None, "review", f"{len(matches)} accounts match {domain}. Review required."
        return None, "review", f"No account matches {domain}. Review required."

    def _latest_reply(self, lead):
        row = self._db.execute("""
            SELECT kind, source_time FROM events WHERE request_id = ?
            AND kind IN ('interested', 'uncertain', 'stop') ORDER BY seq DESC LIMIT 1
        """, (lead["id"],)).fetchone()
        if row:
            return dict(kind=row["kind"], source_time=int(row["source_time"]))
        return None

    def _intent_held(self, lead):
        # Only an applied uncertain reply opens this hold. Account choice cannot clear it.
        return self._db.execute("""
            SELECT 1 FROM events AS e
            LEFT JOIN decisions AS d ON d.request_id = e.request_id
            WHERE e.request_id = ? AND e.kind = 'uncertain' AND d.request_id IS NULL
        """, (lead["id"],)).fetchone() is not None

    def _webhook(self, start, tick, payload):
        public_id, kind = payload["id"], payload["kind"]
        identity = (public_id, kind, str(payload["sent"]))
        previous = self._db.execute("SELECT request, kind, sent FROM deliveries WHERE event = ?",
                                    (payload["event"],)).fetchone()
        if previous and tuple(previous) != identity:
            raise Error(409, "This delivery ID already belongs to a different reply.")
        lead = self._lead(public_id[1:])
        if not previous:
            self._db.execute("INSERT INTO deliveries VALUES (?, ?, ?, ?)", (payload["event"], *identity))
        if kind == "stop" and lead["status"] == "suppressed":
            category, label = "duplicate", "Same action again"
            message = lead["reason"]
        elif previous:
            category, label = "duplicate", "Same action again"
            message = "This delivery was already checked. Nothing changed."
        elif lead["status"] == "suppressed" and kind != "stop":
            category, label = "ignored", "Late message ignored"
            message = "This buyer opted out. Do not contact them."
        else:
            latest = self._latest_reply(lead)
            if latest and kind == latest["kind"] and payload["sent"] > latest["source_time"]:
                # Preserve the one logical reply. Deliveries retain their original times.
                self._db.execute("UPDATE events SET source_time = ? WHERE request_id = ? AND kind = ?",
                                 (str(payload["sent"]), lead["id"], kind))
                category, label = "duplicate", "Same action again"
                message = "The buyer gave the same answer later. Only the reply time changed."
            elif (kind != "stop" and latest and kind != latest["kind"]
                    and payload["sent"] < latest["source_time"]):
                category, label = "stale", "Older message ignored"
                message = "A newer reply already decided the next step."
            else:
                result = self._advance(start, tick, lead, kind, "webhook", payload["sent"])
                if not result["duplicate"]:
                    return result
                category, label = "duplicate", "Same action again"
                message = "The CRM already had this reply. Nothing was written again."
        self._log(tick, public_id, category, label, message, 0, "webhook")
        return _result(start, message, public_id, duplicate=category == "duplicate")

    def _resolve(self, start, tick, lead, account):
        if lead["status"] == "suppressed":
            raise Error(409, "This buyer has opted out.")
        existing = self._db.execute("SELECT account FROM resolutions WHERE request_id = ?",
                                    (lead["id"],)).fetchone()
        if existing:
            if existing["account"] != account:
                raise Error(409, "A reviewer already chose a different account.")
            return self._replay(start, lead, "resolve")
        choices = self._candidates(lead["email"])
        if lead["status"] != "review" or lead["owner"] or len(choices) < 2:
            raise Error(409, "There is no account choice to make.")
        chosen = next((c for c in choices if c["domain"] == account), None)
        if not chosen:
            raise Error(400, "Choose one of the matching accounts.")
        latest = self._latest_reply(lead)
        status = "interested" if latest and latest["kind"] == "interested" else "assigned"
        reason = f"Reviewer chose {chosen['company']}. Assigned to {chosen['owner']}."
        if self._intent_held(lead):
            status = "review"
            reason += " A person must read the reply before a meeting."
        result = self._record(start, tick, lead["id"], "resolve", "Account chosen", reason,
                              "resolve", reason, "reviewer")
        self._db.execute("INSERT INTO resolutions VALUES (?, ?, ?)", (lead["id"], account, tick))
        self._db.execute("UPDATE requests SET owner = ?, status = ?, reason = ? WHERE id = ?",
                         (chosen["owner"], status, reason, lead["id"]))
        return result

    def _decision(self, lead):
        row = self._db.execute("SELECT decision FROM decisions WHERE request_id = ?",
                               (lead["id"],)).fetchone()
        return row["decision"] if row else None

    def _decide(self, start, tick, lead, decision):
        if lead["status"] == "suppressed":
            raise Error(409, "This buyer has opted out.")
        if not lead["owner"]:
            raise Error(409, "Choose the account first so the reply has an owner.")
        previous = self._decision(lead)
        if previous:
            if previous != decision:
                raise Error(409, "A reviewer already made a different decision.")
            return self._replay(start, lead, "decide")
        if not self._intent_held(lead):
            raise Error(409, "There is no unclear reply to review.")
        if decision == "interested":
            status = "meeting" if lead["meeting"] else "interested"
            reason = "The reviewer read the reply and confirmed the buyer is interested."
            if lead["meeting"]:
                reason += " The meeting is already recorded."
        else:
            status = "assigned"
            reason = "The reviewer read the reply. The buyer is not ready."
        result = self._record(start, tick, lead["id"], "decide", "Reviewer decision", reason,
                              "decide", reason, "reviewer")
        self._db.execute("INSERT INTO decisions VALUES (?, ?, ?)", (lead["id"], decision, tick))
        self._db.execute("UPDATE requests SET status = ?, reason = ? WHERE id = ?",
                         (status, reason, lead["id"]))
        return result

    def _crash(self, start, tick, lead, point):
        if self._replay(start, lead, "interested"):
            raise Error(409, "Already processed. Nothing to crash.")
        if lead["status"] == "suppressed":
            raise Error(409, "This buyer has opted out.")
        key = self._queue(lead["id"], "interested", tick)
        writes = 0
        if point == "after_write":
            writes = self._send(key)
            message = "The CRM saved the reply. The background job stopped before confirming it."
        else:
            message = "The background job stopped before the CRM could save the reply."
        public_id = f"Q{lead['id']:03d}"
        self._log(tick, public_id, "crash", "Background job stopped", message, writes, "browser")
        return _result(start, message, public_id, writes=writes)

    def _restart(self, start, tick, pending):
        if not pending:
            return _result(start, "The background job is running.")
        writes = 0
        for item in pending:
            lead = self._lead(item["request_id"])
            result = self._advance(start, tick, lead, item["kind"], "recovery",
                                   source_time=item["accepted_tick"])
            writes += result["writes"]
        self._log(tick, None, "restart", "Background job restarted", "All replies are confirmed.", 0, "recovery")
        return _result(start, result["message"], result["id"], writes=writes)

    def _advance(self, start, tick, lead, kind, via="browser", source_time=None):
        public_id = f"Q{lead['id']:03d}"
        # Resolve a committed action before checking whether a new one is allowed.
        replay = self._replay(start, lead, kind)
        if replay:
            return replay
        if lead["status"] == "suppressed":
            if kind == "stop":
                return _result(start, lead["reason"], public_id, duplicate=True)
            raise Error(409, "This buyer has opted out.")

        if kind == "stop":
            reason = f"The buyer opted out on {public_id}. This applies to every request for this email."
            result = self._record(start, tick, lead["id"], kind, "Buyer opted out",
                                  self._reply_detail(kind, reason), "suppress", reason, via, source_time)
            self._db.execute("""
                UPDATE requests SET status = 'suppressed', reason = ? WHERE email = ?
            """, (reason, lead["email"]))
            self._db.execute("""
                INSERT INTO events (request_id, kind, label, detail, ms, tick, source_time)
                SELECT id, 'suppression', 'Buyer opted out', reason, ?, ?, ?
                FROM requests WHERE email = ? AND id <> ?
            """, (result["ms"], tick, str(tick if source_time is None else source_time),
                  lead["email"], lead["id"]))
            siblings = self._db.execute("SELECT id FROM requests WHERE email = ? AND id <> ? ORDER BY id",
                                        (lead["email"], lead["id"]))
            for sibling in siblings:
                self._log(tick, f"Q{sibling['id']:03d}", "suppress", "Buyer opted out",
                          f"The buyer opted out on {public_id}. This applies to this request too.", 0, via)
            return result

        if kind == "meeting":
            if lead["status"] != "interested" or not lead["owner"]:
                raise Error(409, "A meeting requires interest and a confirmed owner.")
            status, label = "meeting", "Meeting recorded"
            reason = detail = f"Simulated meeting with {lead['owner']}. Value is projected only."
        else:
            if kind == "uncertain":
                status, label = "review", "Held for a person"
                reason = ("The meeting remains recorded." if lead["status"] == "meeting"
                          else "The buyer's intent is unclear.")
                reason += " A person must read the reply."
                if not lead["owner"]:
                    reason += " " + self._route(lead["email"])[2]
            elif lead["status"] == "meeting":
                status, label = "meeting", "Reply saved"
                reason = "Interest recorded. The existing meeting stays on record."
            elif self._decision(lead) == "not_now":
                status, label = "assigned", "Reply saved"
                reason = "Interest recorded. The reviewer marked the buyer as not ready."
            elif lead["status"] == "review":
                status, label = "review", "Reply saved"
                reason = "Interest recorded."
                if self._intent_held(lead):
                    reason += " A person must read the earlier reply before a meeting."
                if not lead["owner"]:
                    reason += " " + self._route(lead["email"])[2]
            else:
                status, label = "interested", "Reply saved"
                reason = f"Buyer requested a demo. Interest routed to {lead['owner']}."
            detail = self._reply_detail(kind, reason)
        category = {"uncertain": "review", "interested": "reply", "meeting": "meeting"}[kind]
        result = self._record(start, tick, lead["id"], kind, label, detail, category, reason, via,
                              source_time)
        self._db.execute("UPDATE requests SET status = ?, reason = ? WHERE id = ?",
                         (status, reason, lead["id"]))
        return result

    def _reply_detail(self, kind, reason):
        return f"“{self._replies[kind]}” {reason}"

    def _log(self, tick, public_id, category, label, detail, writes, via):
        self._db.execute("""
            INSERT INTO ledger (tick, request, type, label, detail, writes, via)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (tick, public_id, category, label, detail, writes, via))

    def _queue(self, request_id, kind, tick):
        key = f"Q{request_id:03d}:{kind}"
        self._db.execute("""
            INSERT INTO outbox (write_key, request_id, kind, accepted_tick, status)
            VALUES (?, ?, ?, ?, 'pending')
        """, (key, request_id, kind, tick))
        return key

    def _send(self, key):
        self._db.execute("UPDATE outbox SET status = 'sent' WHERE write_key = ?", (key,))
        return self._db.execute("""
            INSERT INTO crm_writes (write_key, request_id, kind)
            SELECT write_key, request_id, kind FROM outbox WHERE write_key = ?
            ON CONFLICT(write_key) DO NOTHING
        """, (key,)).rowcount

    def _confirm(self, request_id, kind, tick, recovering):
        if recovering:
            key = self._db.execute("""
                SELECT write_key FROM outbox WHERE request_id = ? AND kind = ?
            """, (request_id, kind)).fetchone()[0]
            found = self._db.execute("SELECT 1 FROM crm_writes WHERE write_key = ?", (key,)).fetchone()
            writes = 0 if found else self._send(key)
        else:
            key = self._queue(request_id, kind, tick)
            writes = self._send(key)
        self._db.execute("UPDATE outbox SET status = 'confirmed' WHERE write_key = ?", (key,))
        return writes

    def _record(self, start, tick, request_id, kind, label, detail, category, summary, via,
                source_time=None):
        writes = self._confirm(request_id, kind, tick, via == "recovery")
        public_id = f"Q{request_id:03d}"
        message = detail
        if via == "recovery":
            category = "recovered"
            summary = ("The CRM did not have this reply yet. It was saved now, once." if writes else
                       "The CRM already had this reply. Nothing was written again.")
            message = summary
        self._log(tick, public_id, category, "Reply recovered" if via == "recovery" else label,
                  summary, writes, via)
        result = _result(start, message, public_id, added=int(kind == "submit"), writes=writes)
        self._db.execute("""
            INSERT INTO events (request_id, kind, label, detail, ms, tick, source_time)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (request_id, kind, label, detail, result["ms"], tick,
              str(tick if source_time is None else source_time)))
        return result

    def _replay(self, start, lead, kind):
        event = self._db.execute("""
            SELECT detail FROM events WHERE request_id = ? AND kind = ?
        """, (lead["id"], kind)).fetchone()
        if event:
            current = {
                "assigned": "The request has an owner.",
                "interested": "The buyer is interested.",
                "review": "The request is in review.",
                "suppressed": "The buyer opted out.",
                "meeting": "A meeting is on record.",
            }[lead["status"]]
            message = f"Already saved. Nothing new was written. {current}\nEarlier note\n{event['detail']}"
            return _result(start, message, f"Q{lead['id']:03d}", duplicate=True)
