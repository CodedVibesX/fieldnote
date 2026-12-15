"""Recovery, ordering and reporting checks for the fictional CRM."""
import random
import sqlite3
import unittest
from collections import defaultdict
from unittest.mock import patch

from engine import Engine, Error

REQUEST = dict(key="request1", study="payments", buyer="avery")
INTEREST = dict(id="Q001", kind="interested")
HOOK = dict(INTEREST, event="delivery_1", sent=0)
DECIDE = dict(id="Q001", decision="interested")
PICK = dict(id="Q001", account="capital.juniper.example")
EVENT_NAMES = {
    "request": "Demo request", "reply": "Reply saved", "meeting": "Meeting recorded",
    "suppress": "Buyer opted out", "review": "Held for a person", "resolve": "Account chosen",
    "decide": "Reviewer decision", "duplicate": "Same action again", "stale": "Older message ignored",
    "ignored": "Late message ignored", "crash": "Background job stopped",
    "recovered": "Reply recovered", "restart": "Background job restarted",
}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.engine = Engine()
        self.db = self.engine._db
        self.addCleanup(self.db.close)

    def checked(self, state):
        # Independent recount from the public decisions and audit trail.
        statuses = ("assigned", "interested", "review", "suppressed", "meeting")
        sources = defaultdict(lambda: [0] * 8)
        values = {s["id"]: s["value"] for s in state["fixtures"]["studies"]}
        ids = defaultdict(set)
        for lead in state["leads"]:
            for event in lead["events"]:
                self.assertIn(event["label"], EVENT_NAMES.values())
            if lead["meeting"]:
                self.assertNotRegex(lead["briefing"].lower(), r"\brecord\b.*\bmeeting\b")
            self.assertIn("last_reply", lead)
            if lead["last_reply"] is not None:
                last = lead["last_reply"]
                self.assertEqual(set(last), {"kind", "source_time"})
                self.assertIn(last["kind"], ("interested", "uncertain", "stop"))
                self.assertIs(type(last["source_time"]), int)
                self.assertGreaterEqual(last["source_time"], 0)
            ids[lead["source"]].add(lead["id"])
            counts = sources[lead["source"]]
            counts[0] += 1
            for i, status in enumerate(statuses, 1):
                counts[i] += lead["status"] == status
            counts[6] += lead["meeting"]
            forecast = values[lead["study"]] if lead["status"] == "meeting" else 0
            self.assertEqual(lead["projected"], forecast)
            counts[7] += forecast
        self.assertEqual(state["stats"]["meetings"], sum(c[6] for c in sources.values()))
        self.assertEqual(state["stats"]["projected"], sum(c[7] for c in sources.values()))
        interested, meetings = set(), set()
        types = defaultdict(lambda: [0, 0])
        for seq, row in enumerate(state["ledger"], 1):
            self.assertEqual(row["label"], EVENT_NAMES[row["type"]])
            if row["type"] in ("reply", "recovered"):
                interested.add(row["request"])
            if row["type"] == "meeting":
                meetings.add(row["request"])
            self.assertEqual(row["seq"], seq)
            self.assertIn(row["writes"], (0, 1))
            self.assertIn(row["via"], ("browser", "reviewer", "recovery", "webhook"))
            types[row["type"]][0] += 1
            types[row["type"]][1] += row["writes"]
        self.assertEqual(sum(v[1] for v in types.values()), state["stats"]["writes"])
        self.assertEqual(state["stats"]["won"], 0)
        self.assertEqual([r["id"] for r in state["reports"]], ["by_source", "conversion", "by_type"])
        by_source, conversion, _ = state["reports"]
        self.assertEqual(by_source["columns"], ["source", "requests", *statuses, "recorded_meetings", "projected"])
        self.assertEqual(conversion["columns"], ["source", "requests", "interested_replies",
                                                "recorded_meetings", "request_to_meeting_pct"])
        history = {}
        for source, requests in ids.items():
            total, booked = len(requests), len(requests & meetings)
            percent = (200 * booked + total) // (2 * total)
            history[source] = [total, len(requests & interested), booked, percent]
        for row in by_source["rows"]:
            self.assertEqual(sum(row[2:7]), row[1], row)
        for report, counts in zip(state["reports"], (sources, history, types)):
            expected = [[key, *values] for key, values in sorted(counts.items())]
            self.assertEqual(report["rows"], expected)
            cursor = self.db.execute(report["sql"])
            self.assertEqual(report["columns"], [col[0] for col in cursor.description])
            self.assertEqual(report["rows"], [list(row) for row in cursor])
        return state

    def act(self, action, **payload):
        return self.checked(self.engine.apply(action, payload))

    def reject(self, action, payload, code=409, message=None):
        before = self.checked(self.engine.state())
        with self.assertRaises(Error) as ex:
            self.engine.apply(action, payload)
        self.assertEqual(ex.exception.status, code)
        if message:
            self.assertEqual(str(ex.exception), message)
        self.assertEqual(self.checked(self.engine.state()), before)

    def crash_path(self, point):
        for buyer in ("avery", "rowan", "jules", "mira"):
            with self.subTest(buyer=buyer):
                request = dict(REQUEST, buyer=buyer, focus="price")
                self.act("reset")
                self.act("submit", **request)
                expected = self.act("reply", **INTEREST)["leads"][0]
                self.act("reset")
                first = self.act("submit", **request)
                down = self.act("crash", **INTEREST, point=point)
                wrote = int(point == "after_write")
                self.assertEqual(down["leads"], first["leads"])
                self.assertEqual(down["worker"], dict(up=False, pending=1))
                self.assertEqual(down["ledger"][-1]["type"], "crash")
                self.assertEqual(down["result"]["writes"], wrote)
                self.assertEqual(down["stats"]["writes"], 1 + wrote)
                self.assertEqual(self.db.execute(
                    "SELECT status FROM outbox WHERE kind='interested'").fetchone()[0],
                    "sent" if wrote else "pending")
                self.assertFalse(self.db.in_transaction)
                up = self.act("restart")
                self.assertEqual(up["worker"], dict(up=True, pending=0))
                self.assertEqual(up["clock"], 3)
                self.assertEqual(up["stats"]["recovered"], 1)
                self.assertEqual(up["result"]["writes"], 1 - wrote)
                self.assertEqual([(r["type"], r["writes"]) for r in up["ledger"][-2:]],
                                 [("recovered", 1 - wrote), ("restart", 0)])
                self.assertEqual(self.db.execute(
                    "SELECT COUNT(*) FROM crm_writes WHERE kind='interested'").fetchone()[0], 1)
                actual = up["leads"][0]
                for item in (expected, actual):
                    for event in item["events"]:
                        self.assertGreaterEqual(event.pop("ms"), 0)
                self.assertEqual(actual, expected)
                self.assertEqual(self.act("reply", **INTEREST)["result"]["writes"], 0)
                self.reject("crash", dict(INTEREST, point=point),
                            message="Already processed. Nothing to crash.")
                again = self.act("restart")
                self.assertEqual(again["result"]["message"], "The background job is running.")
                self.assertEqual(again["clock"], 4)
                self.assertEqual(again["stats"], up["stats"])

    def test_new_sessions_use_the_schema_and_fixtures_loaded_at_import(self):
        with patch("engine.Path.read_text", side_effect=AssertionError("session read from disk")):
            another = Engine()
            self.addCleanup(another._db.close)
            first = another.apply("submit", REQUEST)
            self.assertEqual(first["stats"]["writes"], 1)
            first["fixtures"]["buyers"].clear()
            self.assertTrue(another.state()["fixtures"]["buyers"])
            self.assertEqual(self.engine.state()["stats"]["writes"], 0)

    def test_later_webhook_matches_normal_path_at_both_crash_points(self):
        for sent, verdict in ((1, "stale"), (2, "review"), (3, "review")):
            for point in (None, "before_write", "after_write"):
                with self.subTest(sent=sent, point=point):
                    self.act("reset")
                    self.act("submit", **REQUEST)
                    if point:
                        self.act("crash", **INTEREST, point=point)
                        self.act("restart")
                    else:
                        self.act("reply", **INTEREST)
                    state = self.act("webhook", **dict(HOOK, kind="uncertain", sent=sent))
                    self.assertEqual(state["ledger"][-1]["type"], verdict)
                    lead = state["leads"][0]
                    for event in lead["events"]:
                        event.pop("ms")
                    if point is None:
                        expected = lead
                    else:
                        self.assertEqual(lead, expected)

    def test_recovery_explains_when_the_reply_was_saved(self):
        self.act("submit", **REQUEST)
        self.act("crash", **INTEREST, point="before_write")
        recovered = self.act("restart")
        expected = "The CRM did not have this reply yet. It was saved now, once."
        self.assertEqual(recovered["ledger"][-2]["detail"], expected)
        self.assertEqual(recovered["result"]["message"], expected)

    def test_missing_account_stays_in_review_without_a_verification_step(self):
        state = self.act("submit", **dict(REQUEST, buyer="jules"))
        for kind in (None, "interested", "uncertain"):
            if kind:
                state = self.act("reply", id="Q001", kind=kind)
            lead = state["leads"][0]
            self.assertEqual(lead["status"], "review")
            self.assertIsNone(lead["owner"])
            self.assertIn("No matching account exists", lead["briefing"])
            self.assertIn("stays in review", lead["briefing"])
            self.assertNotIn("verify", lead["briefing"].lower())
        self.reject("meeting", dict(id="Q001"))

    def test_plain_retry_and_opted_out_wording(self):
        self.act("submit", **REQUEST)
        self.act("submit", **dict(REQUEST, key="request2"))
        self.act("reply", **INTEREST)
        for kind in ("interested", "uncertain", "stop"):
            if kind != "interested":
                self.act("reply", id="Q001", kind=kind)
            retry = self.act("reply", **INTEREST)
            self.assertNotIn("Current status is", retry["result"]["message"])
        late = self.act("webhook", **HOOK)
        items = [*late["ledger"], *late["leads"], late["result"], retry["result"]]
        for lead in late["leads"]:
            items.extend(lead["events"])
            self.assertIn("opted out", lead["reason"])
        for item in items:
            for key in ("label", "detail", "reason", "briefing", "message"):
                self.assertNotRegex(item.get(key, "").lower(), r"\b(suppressed|blocked|opt out)\b")

    def test_crash_after_write(self):
        self.crash_path("after_write")

    def test_restart_checks_the_crm_before_attempting_another_write(self):
        self.act("submit", **REQUEST)
        self.act("crash", **INTEREST, point="after_write")
        self.db.execute("""
            CREATE TRIGGER reject_resend BEFORE INSERT ON crm_writes
            BEGIN SELECT RAISE(ABORT, 'unexpected second attempt'); END
        """)
        self.assertEqual(self.act("restart")["result"]["writes"], 0)
        self.assertEqual(self.act("webhook", **HOOK)["stats"]["writes"], 2)

    def test_crash_before_write(self):
        self.crash_path("before_write")

    def test_recovery_confirms_before_changing_the_decision(self):
        self.act("submit", **REQUEST)
        self.act("crash", **INTEREST, point="before_write")
        self.db.execute("""
            CREATE TRIGGER check_order BEFORE UPDATE OF status ON requests
            WHEN NEW.status = 'interested' AND NOT EXISTS (
                SELECT 1 FROM outbox JOIN crm_writes USING (write_key)
                WHERE outbox.request_id = NEW.id AND outbox.kind = 'interested'
                  AND outbox.status = 'confirmed'
            )
            BEGIN SELECT RAISE(ABORT, 'decision before confirmation'); END
        """)
        self.assertEqual(self.act("restart")["leads"][0]["status"], "interested")

    def test_recovery_can_retry_after_an_audit_failure(self):
        for point in ("before_write", "after_write"):
            self.act("reset")
            self.act("submit", **REQUEST)
            self.act("crash", **INTEREST, point=point)
            before = self.checked(self.engine.state())
            self.db.execute("""
                CREATE TRIGGER block_recovery BEFORE INSERT ON ledger
                WHEN NEW.type = 'recovered'
                BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END
            """)
            with self.assertRaisesRegex(sqlite3.IntegrityError, "audit unavailable"):
                self.engine.apply("restart", {})
            self.assertEqual(self.checked(self.engine.state()), before)
            self.db.execute("DROP TRIGGER block_recovery")
            self.assertEqual(self.act("restart")["stats"]["writes"], 2)
            self.assertEqual(self.act("restart")["stats"]["recovered"], 1)

    def test_down_blocks_every_other_action_and_reset_clears_pending_work(self):
        empty = self.checked(self.engine.state())
        self.act("submit", **REQUEST)
        crash = dict(INTEREST, point="after_write")
        self.act("crash", **crash)
        changes = self.db.total_changes
        for name, data in [("submit", REQUEST), ("reply", INTEREST), ("meeting", dict(id="Q001")),
                           ("webhook", HOOK), ("crash", crash), ("decide", DECIDE),
                           ("resolve", dict(id="Q001", account="alder.example"))]:
            self.reject(name, data, message="The background job stopped. Restart it to finish the reply.")
            self.assertEqual(self.db.total_changes, changes)
        self.assertEqual(self.act("reset"), empty)
        self.assertEqual(self.act("restart")["stats"]["writes"], 0)

    def ignored(self, payload, reason):
        before = self.checked(self.engine.state())
        state = self.act("webhook", **payload)
        self.assertEqual(state["leads"], before["leads"])
        self.assertEqual(state["clock"], before["clock"] + 1)
        self.assertEqual(state["stats"], dict(before["stats"], ignored=before["stats"]["ignored"] + 1))
        self.assertEqual(state["result"]["writes"], 0)
        row = state["ledger"][-1]
        self.assertEqual((row["type"], row["writes"], row["via"]), (reason, 0, "webhook"))
        return row

    def test_webhook_applies_once_then_duplicate_precedes_staleness(self):
        self.act("submit", **REQUEST)
        state = self.act("webhook", **HOOK)
        self.assertEqual(state["leads"][0]["status"], "interested")
        self.assertEqual(state["ledger"][-1]["via"], "webhook")
        self.assertEqual(state["result"]["writes"], 1)
        self.ignored(HOOK, "duplicate")
        self.reject("webhook", dict(HOOK, kind="uncertain"))
        self.assertTrue(self.act("reply", **INTEREST)["result"]["duplicate"])

    def test_browser_then_webhook_and_stale_reply(self):
        self.act("submit", **REQUEST)
        self.act("reply", **INTEREST)
        self.ignored(HOOK, "duplicate")
        old = dict(HOOK, event="delivery_2", kind="uncertain", sent=1)
        self.ignored(old, "stale")
        self.reject("webhook", dict(old, kind="stop"))
        self.ignored(old, "duplicate")
        tie = self.act("webhook", **dict(old, event="delivery_3", sent=2))
        self.assertEqual(tie["leads"][0]["status"], "review")

    def test_late_after_contact_opt_out(self):
        self.act("submit", **REQUEST)
        self.act("submit", **dict(REQUEST, key="request2"))
        self.act("webhook", **dict(HOOK, id="Q002", kind="stop", event="stop_002"))
        self.assertIn("opted out", self.ignored(HOOK, "ignored")["detail"])
        self.reject("webhook", dict(HOOK, sent=1))
        self.ignored(HOOK, "duplicate")
        self.reject("meeting", dict(id="Q001"))
        self.reject("crash", dict(INTEREST, point="before_write"))
        self.assertEqual(self.checked(self.engine.state())["stats"]["suppressed"], 2)

    def test_duplicate_then_opt_out_take_priority_over_stale_after_recovery(self):
        self.act("submit", **REQUEST)
        crash = self.act("crash", **INTEREST, point="after_write")
        self.act("restart")
        old = dict(HOOK, kind="uncertain", sent=crash["clock"] - 1)
        self.ignored(old, "stale")
        self.act("reply", id="Q001", kind="stop")
        self.ignored(old, "duplicate")
        self.ignored(dict(old, event="another_1"), "ignored")
        self.ignored(dict(HOOK, event="another_2"), "ignored")
        self.reject("meeting", dict(id="Q001"))

    def test_candidate_domains_and_owners_match_the_shared_mail_domain(self):
        fixtures = self.checked(self.engine.state())["fixtures"]
        for i, buyer in enumerate(fixtures["buyers"]):
            lead = self.act("submit", key=f"candidate_{i}", buyer=buyer["id"], study="cloud")["leads"][0]
            matches = [a for a in fixtures["accounts"] if a["domain"] == buyer["email"].split("@")[1]]
            expected = [dict(domain=a.get("account_domain", a["domain"]), company=a["company"], owner=a["owner"])
                        for a in matches]
            self.assertEqual(lead["candidates"], expected)
            self.assertEqual(len({c["domain"] for c in expected}), len(expected))
            self.assertIsNone(lead["resolved"])

    def test_resolve_each_candidate_once_then_conflict_and_suppression(self):
        for index in (0, 1):
            self.act("reset")
            candidates = self.act("submit", **dict(REQUEST, buyer="rowan"))["leads"][0]["candidates"]
            self.assertEqual(len(candidates), 2)
            chosen = candidates[index]
            pick = dict(id="Q001", account=chosen["domain"])
            self.reject("resolve", dict(pick, account="alder.example"), 400)
            self.act("reply", **INTEREST)
            resolved = self.act("resolve", **pick)
            self.assertEqual(resolved["result"]["writes"], 1)
            self.assertEqual(resolved["ledger"][-1]["via"], "reviewer")
            lead = resolved["leads"][0]
            self.assertEqual(lead["resolved"], dict(account=pick["account"], owner=chosen["owner"], tick=3))
            self.assertEqual((lead["status"], lead["owner"]), ("interested", chosen["owner"]))
            self.assertEqual(self.act("resolve", **pick)["result"]["writes"], 0)
            self.reject("resolve", dict(pick, account=candidates[1-index]["domain"]))
            self.act("meeting", id="Q001")
            self.act("reply", id="Q001", kind="stop")
            self.reject("resolve", pick)

    def test_resolve_requires_ambiguous_account_and_respects_later_hold(self):
        pick = dict(id="Q001", account="alder.example")
        self.act("submit", **REQUEST)
        self.reject("resolve", pick)
        self.act("reply", id="Q001", kind="uncertain")
        self.reject("resolve", pick)
        self.act("submit", **dict(REQUEST, key="request2", buyer="jules"))
        self.reject("resolve", dict(pick, id="Q002"))
        for mode in ("new", "held", "suppressed"):
            self.act("reset")
            account = self.act("submit", **dict(REQUEST, buyer="rowan"))["leads"][0]["candidates"][0]
            payload = dict(id="Q001", account=account["domain"])
            if mode == "suppressed":
                self.act("reply", id="Q001", kind="stop")
                self.reject("resolve", payload)
                continue
            if mode == "held":
                self.act("reply", **INTEREST)
                self.act("reply", id="Q001", kind="uncertain")
            expected = "review" if mode == "held" else "assigned"
            self.assertEqual(self.act("resolve", **payload)["leads"][0]["status"], expected)
            self.reject("meeting", dict(id="Q001"))

    def test_delayed_stop_blocks_meeting_in_both_arrival_orders(self):
        stop = dict(HOOK, kind="stop", sent=1)
        for first in ("interest", "stop"):
            with self.subTest(first=first):
                self.act("reset")
                self.act("submit", **REQUEST)
                if first == "interest":
                    self.act("reply", **INTEREST)
                state = self.act("webhook", **stop)
                self.assertEqual(state["ledger"][-1]["type"], "suppress")
                self.assertEqual(state["leads"][0]["status"], "suppressed")
                if first == "stop":
                    self.reject("reply", INTEREST)
                self.reject("meeting", dict(id="Q001"))
                self.ignored(stop, "duplicate")
                future = self.act("submit", **dict(REQUEST, key="request2"))
                self.assertEqual(future["stats"]["suppressed"], 2)
                self.reject("meeting", dict(id="Q002"))

    def test_newer_source_time_holds_uncertain_reply_or_suppresses_stop(self):
        for kind, expected in (("uncertain", "review"), ("stop", "suppressed")):
            with self.subTest(kind=kind):
                self.act("reset")
                self.act("submit", **REQUEST)
                self.act("submit", **dict(REQUEST, buyer="mira", key="request2"))
                self.act("webhook", **dict(HOOK, sent=1))
                state = self.act("webhook", **dict(HOOK, event="delivery_2", kind=kind, sent=2))
                self.assertEqual(state["leads"][1]["status"], expected)
                self.assertEqual(state["leads"][0]["status"], "assigned")
                self.reject("meeting", dict(id="Q001"))

    def test_delayed_stop_preserves_past_meeting_and_blocks_related_requests(self):
        self.act("submit", **REQUEST)
        self.act("reply", **INTEREST)
        self.act("meeting", id="Q001")
        self.act("submit", **dict(REQUEST, key="request2"))
        self.act("reply", id="Q002", kind="interested")
        self.act("webhook", **dict(HOOK, kind="stop", sent=0))
        state = self.act("webhook", **dict(HOOK, id="Q002", event="delivery_2", kind="stop"))
        self.assertEqual(state["stats"]["suppressed"], 2)
        self.assertEqual([lead["meeting"] for lead in state["leads"]], [False, True])
        self.reject("meeting", dict(id="Q002"))

    def test_older_source_time_stays_stale_even_when_above_processing_tick(self):
        self.act("submit", **REQUEST)
        self.act("webhook", **dict(HOOK, sent=100))
        self.ignored(dict(HOOK, event="delivery_2", kind="uncertain", sent=99), "stale")

    def test_uncertainty_survives_account_choice_before_or_after_interest(self):
        for first in ("resolve", "interest"):
            with self.subTest(first=first):
                self.act("reset")
                self.act("submit", **dict(REQUEST, buyer="rowan"))
                self.act("reply", id="Q001", kind="uncertain")
                if first == "interest":
                    self.act("reply", **INTEREST)
                lead = self.act("resolve", id="Q001", account="capital.juniper.example")["leads"][0]
                self.assertEqual(lead["owner"], "Elena Chen")
                self.assertEqual(lead["status"], "review")
                self.assertIn("person must read", lead["reason"])
                if first == "resolve":
                    lead = self.act("reply", **INTEREST)["leads"][0]
                    self.assertEqual(lead["status"], "review")
                    self.assertIn("person must read", lead["reason"])
                self.reject("meeting", dict(id="Q001"))

    def test_reused_delivery_conflicts_then_fresh_stop_blocks_meeting(self):
        self.act("submit", **REQUEST)
        self.act("submit", **dict(REQUEST, buyer="mira", key="request2"))
        original = dict(HOOK, id="Q002", sent=1)
        self.act("webhook", **original)
        self.act("reply", **INTEREST)
        stop = dict(HOOK, kind="stop", sent=4)
        self.reject("webhook", stop)
        for change in (dict(id="Q001"), dict(kind="uncertain"), dict(sent=2)):
            self.reject("webhook", original | change)
        self.ignored(original, "duplicate")
        state = self.act("webhook", **dict(stop, event="delivery_2"))
        self.assertEqual(state["leads"][1]["status"], "suppressed")
        self.reject("meeting", dict(id="Q001"))

    def replay(self, action, payload):
        before = self.checked(self.engine.state())
        after = self.act(action, **payload)
        self.assertTrue(after["result"]["duplicate"])
        self.assertEqual(after["result"]["writes"], 0)
        self.assertEqual(after["clock"], before["clock"] + 1)
        self.assertEqual(after["ledger"][:-1], before["ledger"])
        row = after["ledger"][-1]
        self.assertEqual((row["request"], row["type"], row["via"], row["writes"]),
                         ("Q001", "duplicate", "browser", 0))
        self.assertEqual(after["leads"], before["leads"])
        self.assertEqual(after["stats"], before["stats"])
        return after

    def test_recruiter_meeting_retry_then_opt_out_keeps_conversion_clears_forecast(self):
        self.act("submit", **dict(REQUEST, study="research"))
        self.act("reply", **INTEREST)
        self.act("meeting", id="Q001")
        before = self.replay("meeting", dict(id="Q001"))
        after = self.act("reply", id="Q001", kind="stop")
        for state in (before, after):
            self.assertEqual(state["reports"][1]["rows"], [["Research newsletter", 1, 1, 1, 100]])
            self.assertEqual(state["stats"]["meetings"], 1)
            self.assertEqual(sum(r["type"] == "meeting" for r in state["ledger"]), 1)
        self.assertEqual(before["stats"]["projected"], 12000)
        self.assertEqual(after["reports"][0]["rows"], [["Research newsletter", 1, 0, 0, 0, 1, 0, 1, 0]])
        self.assertEqual(after["stats"]["projected"], 0)
        self.assertTrue(after["leads"][0]["meeting"])
        self.assertEqual(after["leads"][0]["projected"], 0)

    def test_reply_retry_is_visible_and_sibling_gets_opt_out_reason(self):
        self.act("submit", **REQUEST)
        self.act("reply", **INTEREST)
        retry = self.replay("reply", INTEREST)
        self.assertEqual([r["writes"] for r in retry["ledger"]], [1, 1, 0])
        self.replay("submit", REQUEST)
        self.act("submit", **dict(REQUEST, key="request2"))
        state = self.act("reply", id="Q001", kind="stop")
        rows = [r for r in state["ledger"] if r["type"] == "suppress"]
        self.assertEqual([(r["request"], r["writes"]) for r in rows], [("Q001", 1), ("Q002", 0)])
        self.assertIn("Q001", rows[1]["detail"])
        self.assertEqual(rows[0]["tick"], rows[1]["tick"])
        self.reject("meeting", dict(id="Q002"))

    def test_conversion_rounds_and_counts_recovered_interest_only_after_confirmation(self):
        for i in range(1, 4):
            self.act("submit", **dict(REQUEST, key=f"request{i}"))
        down = self.act("crash", **INTEREST, point="after_write")
        self.assertEqual(down["reports"][1]["rows"][0][1:], [3, 0, 0, 0])
        self.act("restart")
        one = self.act("meeting", id="Q001")
        self.assertEqual(one["reports"][1]["rows"][0][1:], [3, 1, 1, 33])
        self.act("reply", id="Q002", kind="interested")
        two = self.act("meeting", id="Q002")
        self.assertEqual(two["reports"][1]["rows"][0][1:], [3, 2, 2, 67])
        after = self.act("reply", id="Q003", kind="stop")
        self.assertEqual(after["reports"][1], two["reports"][1])
        self.assertEqual(after["stats"]["projected"], 0)

    def test_interested_decision_allows_meeting_without_inventing_reply(self):
        self.act("submit", **REQUEST)
        self.reject("decide", DECIDE)
        held = self.act("reply", id="Q001", kind="uncertain")
        self.assertEqual(held["leads"][0]["hold"], {"kind": "intent"})
        state = self.act("decide", **DECIDE)
        self.assertEqual(state["stats"]["review"], 0)
        self.assertIsNone(state["leads"][0]["hold"])
        self.assertEqual(state["leads"][0]["decided"], dict(decision="interested", tick=3))
        self.assertEqual(state["leads"][0]["status"], "interested")
        self.replay("decide", DECIDE)
        self.reject("decide", dict(DECIDE, decision="not_now"))
        self.replay("reply", dict(id="Q001", kind="uncertain"))
        booked = self.act("meeting", id="Q001")
        self.assertEqual(booked["reports"][1]["rows"][0][1:], [1, 0, 1, 100])
        later = self.act("reply", **INTEREST)
        self.assertEqual(later["leads"][0]["status"], "meeting")
        self.assertEqual(later["reports"][1]["rows"][0][1:], [1, 1, 1, 100])
        self.act("reply", id="Q001", kind="stop")
        self.reject("decide", DECIDE)

    def test_not_now_keeps_meeting_blocked_even_after_interest(self):
        self.act("submit", **REQUEST)
        self.act("reply", id="Q001", kind="uncertain")
        later = dict(DECIDE, decision="not_now")
        state = self.act("decide", **later)
        lead = state["leads"][0]
        self.assertEqual(lead["status"], "assigned")
        self.assertIn("not ready", lead["reason"])
        self.assertIsNone(lead["hold"])
        self.reject("meeting", dict(id="Q001"))
        self.replay("decide", later)
        self.reject("decide", DECIDE)
        self.act("reply", **INTEREST)
        self.replay("reply", dict(id="Q001", kind="uncertain"))
        self.reject("meeting", dict(id="Q001"))

    def test_choose_account_then_decide_then_meet_once_each(self):
        initial = self.act("submit", **dict(REQUEST, buyer="rowan"))
        self.assertEqual(initial["leads"][0]["hold"], dict(kind="account"))
        self.assertIsNone(initial["leads"][0]["decided"])
        held = self.act("reply", id="Q001", kind="uncertain")
        self.assertEqual(held["leads"][0]["hold"], dict(kind="both"))
        self.reject("decide", DECIDE)
        resolved = self.act("resolve", **PICK)
        self.assertEqual(resolved["leads"][0]["hold"], dict(kind="intent"))
        self.replay("resolve", PICK)
        decided = self.act("decide", **DECIDE)
        self.replay("decide", DECIDE)
        booked = self.act("meeting", id="Q001")
        self.replay("meeting", dict(id="Q001"))
        for state, kind in ((resolved, "resolve"), (decided, "decide"), (booked, "meeting")):
            self.assertEqual(state["result"]["writes"], 1)
            self.assertEqual(state["ledger"][-1]["type"], kind)
        self.assertEqual(decided["ledger"][-1]["via"], "reviewer")
        self.assertEqual(booked["stats"]["writes"], 5)

    def test_interest_decision_restores_existing_meeting_and_forecast(self):
        self.act("submit", **REQUEST)
        self.act("reply", **INTEREST)
        booked = self.act("meeting", id="Q001")
        held = self.act("reply", id="Q001", kind="uncertain")
        self.assertEqual(held["stats"]["projected"], 0)
        restored = self.act("decide", **DECIDE)
        lead = restored["leads"][0]
        self.assertEqual(lead["status"], "meeting")
        self.assertIn("already recorded", lead["briefing"])
        self.assertEqual(lead["projected"], booked["stats"]["projected"])
        self.assertEqual(restored["stats"]["meetings"], 1)
        self.assertEqual(lead["last_reply"], held["leads"][0]["last_reply"])
        self.replay("meeting", dict(id="Q001"))

    def test_same_kind_moves_source_time_without_another_crm_write(self):
        for newer, middle in ((3, 2), (10, 5)):
            with self.subTest(newer=newer):
                self.act("reset")
                self.assertIsNone(self.act("submit", **REQUEST)["leads"][0]["last_reply"])
                first = self.act("webhook", **dict(HOOK, sent=1))
                self.act("submit", **dict(REQUEST, key="request2", buyer="mira"))
                second = dict(HOOK, event="delivery_2", sent=newer)
                refreshed = self.act("webhook", **second)
                self.assertEqual(refreshed["result"]["writes"], 0)
                lead = refreshed["leads"][1]
                self.assertEqual(lead["events"], first["leads"][0]["events"])
                self.assertEqual(lead["last_reply"], dict(kind="interested", source_time=newer))
                self.ignored(dict(HOOK, event="delivery_3", kind="uncertain", sent=middle), "stale")
                self.ignored(second, "duplicate")
                self.ignored(dict(HOOK, event="delivery_4", sent=1), "duplicate")
                self.assertEqual(self.engine.state()["leads"][1]["status"], "interested")

    def test_first_stop_is_shared_by_siblings_retries_and_later_requests(self):
        for origin, sibling in (("Q001", "Q002"), ("Q002", "Q001")):
            with self.subTest(origin=origin):
                self.act("reset")
                self.act("submit", **REQUEST)
                self.act("submit", **dict(REQUEST, key="request2"))
                first = self.act("reply", id=origin, kind="stop")
                for action, payload in (("reply", dict(id=sibling, kind="stop")),
                                        ("reply", dict(id=origin, kind="stop")),
                                        ("webhook", dict(HOOK, id=sibling, kind="stop", sent=10)),
                                        ("webhook", dict(HOOK, id=sibling, kind="stop", sent=10))):
                    again = self.act(action, **payload)
                    self.assertEqual(again["result"]["writes"], 0)
                    self.assertEqual(again["stats"]["writes"], first["stats"]["writes"])
                    self.assertEqual(again["leads"], first["leads"])
                    self.assertIn(origin, again["ledger"][-1]["detail"])
                    self.assertEqual(again["ledger"][-1]["writes"], 0)
                future = self.act("submit", **dict(REQUEST, key="request3"))
                self.assertIn(origin, future["leads"][0]["reason"])
                self.assertIn(origin, future["ledger"][-1]["detail"])
                self.assertIsNone(future["leads"][0]["last_reply"])
                self.assertEqual(self.act("reply", id="Q003", kind="stop")["result"]["writes"], 0)

    def test_new_action_validation(self):
        self.act("submit", **REQUEST)
        for value in (None, True, [], "uncertain", "yes"):
            self.reject("decide", dict(DECIDE, decision=value), 400)
        self.reject("decide", dict(DECIDE, extra=True), 400)
        self.reject("decide", dict(DECIDE, id="Q999"), 404)
        for sent in (True, False, -1, 1.0, "1", None, []):
            self.reject("webhook", dict(HOOK, sent=sent), 400)
        for event in ("abc", "a" * 65, "not.valid", "delivery\n", 1):
            self.reject("webhook", dict(HOOK, event=event), 400)
        for action, data in [("webhook", dict(HOOK, kind="bad")), ("webhook", dict(HOOK, extra=0)),
                             ("webhook", INTEREST), ("restart", dict(id="Q001")),
                             ("crash", dict(INTEREST, point="later")),
                             ("crash", dict(id="Q001", kind="stop", point="after_write")),
                             ("resolve", dict(id="Q001", account=[])), ("resolve", dict(id="Q001"))]:
            self.reject(action, data, 400)
        self.reject("webhook", dict(HOOK, id="Q999"), 404)

    def test_report_sql_is_exactly_what_state_executed(self):
        self.act("submit", **REQUEST)
        self.act("reply", **INTEREST)
        self.act("meeting", id="Q001")
        self.act("submit", **dict(REQUEST, key="request2", buyer="rowan"))
        statements = []
        self.db.set_trace_callback(statements.append)
        try:
            snapshot = self.engine.state()
        finally:
            self.db.set_trace_callback(None)
        for report in self.checked(snapshot)["reports"]:
            self.assertIn(report["sql"], statements)

    def check_history(self, state):
        leads = {item["id"]: item for item in state["leads"]}
        meetings, stopped = set(), set()
        for row in state["ledger"]:
            if row["type"] == "suppress":
                stopped.add(leads[row["request"]]["email"])
            if row["type"] == "meeting":
                request = row["request"]
                self.assertNotIn(request, meetings)
                self.assertNotIn(leads[request]["email"], stopped)
                meetings.add(request)
        self.assertEqual(meetings, {k for k, v in leads.items() if v["meeting"]})
        self.assertEqual(stopped, {v["email"] for v in leads.values() if v["status"] == "suppressed"})
        records = [tuple(r) for r in self.db.execute("SELECT request_id, kind FROM crm_writes")]
        self.assertEqual(len(records), len(set(records)))
        self.assertEqual(len(records), state["stats"]["writes"])
        self.assertEqual(state["worker"]["pending"], self.db.execute(
            "SELECT COUNT(*) FROM outbox WHERE status <> 'confirmed'").fetchone()[0])
        self.assertEqual(state["worker"]["up"], state["worker"]["pending"] == 0)
        confirmed = {tuple(r) for r in self.db.execute(
            "SELECT request_id, kind FROM outbox WHERE status='confirmed'")}
        applied = {tuple(r) for r in self.db.execute(
            "SELECT request_id, kind FROM events WHERE kind <> 'suppression'")}
        self.assertEqual(confirmed, applied)
        self.assertTrue(confirmed.issubset(records))
        self.assertEqual(len(records) - len(confirmed), self.db.execute(
            "SELECT COUNT(*) FROM outbox WHERE status='sent'").fetchone()[0])

    def test_seeded_walk(self):
        seed = 7142026
        rng = random.Random(seed)
        state = self.checked(self.engine.state())
        buyers = [b["id"] for b in state["fixtures"]["buyers"]]
        studies = [s["id"] for s in state["fixtures"]["studies"]]
        kinds = [r["kind"] for r in state["fixtures"]["replies"]]
        actions = ["submit", "reply", "webhook", "meeting", "resolve", "crash", "restart", "reset", "decide"]
        seen = set()
        stopped = {}
        replies = {}
        for step in range(1, 501):
            leads = state["leads"]
            action = rng.choices(actions, [22, 20, 17, 12, 8, 11, 3, 2, 9])[0]
            if not state["worker"]["up"] and rng.random() < .8:
                action = "restart"
            if not leads:
                action = "submit"
            data = {}
            if action == "submit":
                data = dict(key=f"walk_{step:04}", buyer=rng.choice(buyers), study=rng.choice(studies))
            elif action not in ("reset", "restart"):
                preferred = [item for item in leads if
                             (action == "meeting" and item["status"] == "interested") or
                             (action == "decide" and item["hold"] == {"kind": "intent"}) or
                             (action == "resolve" and len(item["candidates"]) > 1) or
                             (action == "crash" and item["status"] == "assigned")]
                lead = rng.choice(preferred or leads)
                data["id"] = lead["id"]
                if action in ("reply", "webhook"):
                    data["kind"] = rng.choice(kinds)
                if action == "webhook":
                    data.update(event=f"provider_{rng.randrange(15)}", sent=rng.randint(0, state["clock"]))
                if action == "crash":
                    data.update(kind="interested", point=rng.choice(["after_write", "before_write"]))
                if action == "resolve":
                    data["account"] = rng.choice(lead["candidates"])["domain"] if lead["candidates"] else "cove.example"
                if action == "decide":
                    data["decision"] = rng.choice(["interested", "not_now"])
            with self.subTest(seed=seed, step=step, action=action, payload=data):
                before = self.checked(self.engine.state())
                try:
                    state = self.act(action, **data)
                except Error as exc:
                    self.assertEqual(exc.status, 409)
                    state = self.checked(self.engine.state())
                    self.assertEqual(state, before)
                else:
                    seen.update([action, *data.values()])
                    if action == "reset":
                        stopped.clear()
                        replies.clear()
                    elif action in ("reply", "webhook") and data["kind"] == "stop":
                        if lead["email"] in stopped:
                            self.assertEqual(state["result"]["writes"], 0)
                            self.assertIn(stopped[lead["email"]], state["ledger"][-1]["detail"])
                            self.assertEqual(before["leads"], state["leads"])
                        else:
                            stopped[lead["email"]] = lead["id"]
                    if action in ("reply", "webhook"):
                        last = replies.get(data["id"])
                        if state["result"]["writes"]:
                            replies[data["id"]] = dict(kind=data["kind"], source_time=data.get("sent", state["clock"]))
                        elif (action == "webhook" and lead["email"] not in stopped
                              and last and last["kind"] == data["kind"]):
                            last["source_time"] = max(last["source_time"], data["sent"])
                    if action == "restart" and not before["worker"]["up"]:
                        replies[before["ledger"][-1]["request"]] = dict(kind="interested", source_time=before["clock"])
                prior = {item["id"]: item for item in before["leads"]}
                for item in state["leads"]:
                    self.assertEqual(item["last_reply"], replies.get(item["id"]))
                    previous = prior.get(item["id"], {})
                    last = previous.get("last_reply")
                    if last and item["last_reply"]["kind"] == last["kind"]:
                        self.assertGreaterEqual(item["last_reply"]["source_time"], last["source_time"])
                    if (action == "decide" and item["id"] == data["id"] and previous["meeting"]
                            and data["decision"] == "interested" and state["clock"] > before["clock"]):
                        self.assertEqual(item["status"], "meeting")
                    if item["email"] in stopped:
                        self.assertEqual(item["status"], "suppressed")
                        self.assertIn(stopped[item["email"]], item["reason"])
                        self.assertEqual(item["meeting"], prior.get(item["id"], {}).get("meeting", False))
                for row in state["ledger"][len(before["ledger"]):]:
                    if row["type"] == "meeting" and row["writes"]:
                        previous = prior[row["request"]]
                        self.assertEqual(previous["status"], "interested")
                        self.assertTrue(previous["owner"])
                        self.assertNotIn(previous["email"], stopped)
                self.check_history(state)
        self.assertFalse(set(actions + buyers + studies + kinds + ["after_write", "before_write"]) - seen)


if __name__ == "__main__":
    unittest.main()
