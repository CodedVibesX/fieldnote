import json
import sqlite3
import unittest
from pathlib import Path

from engine import Engine, Error


FIXTURES = json.loads(Path(__file__).with_name("fixtures.json").read_text(encoding="utf8"))
REQUEST = dict(key="request1", study="payments", buyer="avery")


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.engine = Engine()
        self.addCleanup(self.engine._db.close)

    def submit(self, **changes):
        return self.engine.apply("submit", REQUEST | changes)

    def reply(self, kind, lead="Q001"):
        return self.engine.apply("reply", dict(id=lead, kind=kind))

    def meeting(self):
        return self.engine.apply("meeting", dict(id="Q001"))

    def rejected(self, status, action, payload):
        before = self.engine.state()
        with self.assertRaises(Error) as error:
            self.engine.apply(action, payload)
        self.assertEqual(error.exception.status, status)
        self.assertEqual(self.engine.state(), before)

    def replay(self, call, original):
        before = self.engine.state()
        state = call()
        result = state.pop("result")
        self.assertEqual(state["clock"], before["clock"] + 1)
        self.assertEqual(state["ledger"][:-1], before["ledger"])
        retry = state["ledger"][-1]
        self.assertEqual((retry["request"], retry["type"], retry["writes"], retry["via"]),
                         (result["id"], "duplicate", 0, "browser"))
        self.assertEqual(state["reports"][:2], before["reports"][:2])
        self.assertEqual(dict(state, result=None, reports=before["reports"],
                              ledger=before["ledger"], clock=before["clock"]), before)
        self.assertEqual(result["id"], original["result"]["id"])
        self.assertIs(result["duplicate"], True)
        self.assertEqual((result["added"], result["writes"]), (0, 0))
        self.assertIn(original["result"]["message"], result["message"])
        self.assertGreaterEqual(result["ms"], 0)

    def test_request_identity_and_shape(self):
        first = self.submit()
        self.assertEqual(first, json.loads(json.dumps(first, allow_nan=False)))
        self.assertEqual(set(first), {"fixtures", "leads", "stats", "result",
                                      "ledger", "reports", "worker", "clock"})
        self.assertEqual(first["fixtures"], FIXTURES)
        self.assertEqual(first["stats"], dict(leads=1, review=0, suppressed=0,
                         meetings=0, projected=0, won=0, writes=1, recovered=0, ignored=0))
        result = first["result"]
        self.assertEqual(set(result), {"id", "duplicate", "added", "writes", "ms", "message"})
        self.assertEqual((result["id"], result["added"], result["writes"]), ("Q001", 1, 1))
        self.assertIs(result["duplicate"], False)
        lead = first["leads"][0]
        self.assertEqual(set(lead), set("id key study buyer name email company source owner "
                         "status reason briefing meeting projected events focus evidence candidates resolved "
                         "hold decided last_reply".split()))
        self.assertIs(lead["meeting"], False)
        self.assertEqual(lead["projected"], 0)
        self.replay(self.submit, first)
        for field, value in [("study", "cloud"), ("buyer", "mira")]:
            self.rejected(409, "submit", REQUEST | {field: value})
        second = self.submit(key="X" * 64)
        self.assertEqual([r["id"] for r in second["leads"]], ["Q002", "Q001"])
        self.assertEqual(second["stats"]["writes"], 2)

    def test_domain_evidence_and_review(self):
        for i, buyer in enumerate(FIXTURES["buyers"], 1):
            lead = self.submit(key=f"request{i}", buyer=buyer["id"])["leads"][0]
            domain = buyer["email"].split("@")[1]
            matches = [a for a in FIXTURES["accounts"] if a["domain"] == domain]
            unique = len(matches) == 1
            self.assertEqual(lead["owner"], matches[0]["owner"] if unique else None)
            self.assertEqual(lead["status"], "assigned" if unique else "review")
            self.assertIn(domain, lead["reason"])
            self.assertIn(buyer["source"], lead["events"][0]["detail"])
            self.assertIn(lead["reason"], lead["events"][0]["detail"])
            for field in ("name", "company", "source", "email"):
                self.assertEqual(lead[field], buyer[field])
            after = self.reply("interested", lead["id"])["leads"][0]
            self.assertEqual(after["status"], "interested" if unique else "review")
            self.assertEqual(after["owner"], lead["owner"])
            if not unique:
                self.rejected(409, "meeting", {"id": lead["id"]})
        self.assertEqual(self.engine.state()["stats"]["review"], 2)

    def test_uncertainty_requires_review(self):
        self.submit()
        self.rejected(409, "meeting", {"id": "Q001"})
        uncertain = self.reply("uncertain")
        self.assertEqual(uncertain["leads"][0]["status"], "review")
        self.assertEqual(self.reply("interested")["leads"][0]["status"], "review")
        self.rejected(409, "meeting", {"id": "Q001"})
        self.replay(lambda: self.reply("uncertain"), uncertain)

    def test_lost_confirmation_then_later_review(self):
        self.submit()
        interested = self.reply("interested")
        self.replay(lambda: self.reply("interested"), interested)
        self.reply("uncertain")
        self.replay(lambda: self.reply("interested"), interested)
        self.rejected(409, "meeting", {"id": "Q001"})

    def test_meeting_survives_a_new_reply_that_needs_review(self):
        self.submit()
        self.reply("interested")
        original = self.meeting()
        later = self.reply("uncertain")
        current = later["leads"][0]
        self.assertEqual(current["status"], "review")
        self.assertIn("meeting remains", current["reason"])
        self.assertTrue(current["meeting"])
        self.assertEqual(later["stats"]["meetings"], 1)
        self.assertGreater(original["stats"]["projected"], 0)
        self.assertEqual(later["stats"]["projected"], 0)
        self.replay(self.meeting, original)

    def test_later_interest_does_not_erase_review_context(self):
        self.submit()
        self.reply("uncertain")
        lead = self.reply("interested")["leads"][0]
        self.assertIn("earlier reply", lead["reason"])
        self.assertEqual(lead["status"], "review")
        self.rejected(409, "meeting", {"id": lead["id"]})

    def test_opt_out_history_and_delayed_replays(self):
        first = self.submit()
        interested = self.reply("interested")
        meeting = self.meeting()
        self.replay(self.meeting, meeting)
        self.submit(key="request2", study="cloud")
        self.submit(key="request3", buyer="mira")
        stop = self.reply("stop", "Q002")
        self.assertEqual(stop["result"]["writes"], 1)
        after = self.submit(key="request4")
        value = next(s["value"] for s in FIXTURES["studies"] if s["id"] == "payments")
        self.assertEqual(meeting["stats"]["projected"], value)
        self.assertEqual(after["stats"], dict(leads=4, review=0, suppressed=3,
                         meetings=1, projected=0, won=0, writes=7, recovered=0, ignored=0))
        future, other, current, past = after["leads"]
        self.assertIsNone(future["owner"])
        self.assertEqual(other["status"], "assigned")
        for lead in (future, current, past):
            self.assertEqual(lead["status"], "suppressed")
        self.assertIs(past["meeting"], True)
        self.assertEqual(past["projected"], 0)
        self.assertIn("Q002", past["events"][-1]["detail"])
        self.assertEqual(len(past["events"]), 4)
        for event in past["events"]:
            self.assertEqual(set(event), {"label", "detail", "ms"})
            self.assertGreaterEqual(event["ms"], 0)
        for reply in FIXTURES["replies"]:
            if reply["kind"] == "interested":
                self.assertIn(reply["text"], past["events"][1]["detail"])
        self.replay(self.submit, first)
        self.replay(lambda: self.reply("interested"), interested)
        self.replay(self.meeting, meeting)
        self.replay(lambda: self.reply("stop", "Q002"), stop)
        self.rejected(409, "reply", dict(id="Q004", kind="interested"))
        self.rejected(409, "meeting", dict(id="Q002"))

    def test_validation(self):
        for key in (True, 1, {}, [], None, "short", "12345678\n", "a" * 65, "wrong.key"):
            self.rejected(400, "submit", REQUEST | dict(key=key))
        for action, payload in [
            ("submit", REQUEST | dict(study="Payments")), ("submit", REQUEST | dict(buyer="")),
            ("submit", REQUEST | dict(owner="x")), ("submit", {}), ("win", {}),
            ("meeting", dict(id="q001")), ("meeting", dict(id="Q01")), ([], {}),
            ("reset", []), ("reset", dict(id=None)), ("reply", dict(id=True, kind="stop")),
            ("reply", dict(id="Q001", kind=[])), ("reply", dict(id="Q001", kind="yes")),
            ("reply", dict(id="Q001", kind="stop", lost=False)),
        ]:
            self.rejected(400, action, payload)
        self.rejected(404, "meeting", dict(id="Q999"))
        self.rejected(404, "reply", dict(id="Q999", kind="stop"))

    def test_failed_audit_rolls_back_suppression(self):
        self.submit()
        self.submit(key="request2")
        before = self.engine.state()
        self.engine._db.execute("""
            CREATE TRIGGER fail_event BEFORE INSERT ON events
            BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END
        """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "audit unavailable"):
            self.reply("stop")
        self.assertEqual(self.engine.state(), before)
        self.engine._db.execute("DROP TRIGGER fail_event")
        self.assertEqual(self.reply("stop")["stats"]["suppressed"], 2)

    def test_detached_snapshots_and_session_reset(self):
        other = Engine()
        self.addCleanup(other._db.close)
        empty = other.state()
        state = self.submit()
        state["fixtures"]["buyers"].clear()
        state["leads"][0]["events"].clear()
        self.assertEqual(self.engine.state()["fixtures"], FIXTURES)
        self.assertTrue(self.engine.state()["leads"][0]["events"])
        self.reply("stop")
        self.assertEqual(other.state(), empty)
        self.assertIsNone(empty["result"])
        self.assertEqual(self.engine.apply("reset", {}), empty)
        self.assertEqual(self.submit()["result"]["id"], "Q001")


if __name__ == "__main__":
    unittest.main()
