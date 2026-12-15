"""Acceptance for the optional buyer interview and stale session protection."""
import unittest
from test_server import SUBMIT, REPLY
# Reuse the HTTP helpers without inheriting the original test methods.
import test_server


class InterviewTests(unittest.TestCase):
    setUp = test_server.ServerTests.setUp
    request = test_server.ServerTests.request
    start_session = test_server.ServerTests.start_session
    post = test_server.ServerTests.post
    state = test_server.ServerTests.state

    def test_two_questions_same_buyer(self):
        price = dict(SUBMIT, focus="price")
        a = self.post(price)
        self.assertEqual(self.post(price)["result"]["writes"], 0)
        self.post(dict(price, focus="reliability"), 409)
        b = self.post(dict(price, key="separate_2", focus="reliability"))
        self.assertEqual(b["stats"]["leads"], 2)
        left, right = b["leads"][1], b["leads"][0]
        self.assertEqual(left, a["leads"][0])
        self.assertIn("Finance director", left["briefing"])
        self.assertIn("Checkout engineer", right["briefing"])
        for field in ("question", "why", "expert"):
            self.assertNotEqual(left["evidence"][field], right["evidence"][field])
        self.assertIn("Price", left["events"][0]["detail"])
        self.assertEqual(self.post(price)["stats"]["writes"], 2)
        self.post(dict(REPLY, lost=True), 503)
        retry = self.post(REPLY)
        self.assertEqual(retry["result"]["writes"], 0)
        self.assertEqual(retry["leads"][1]["evidence"], left["evidence"])

    def test_no_fabricated_answer(self):
        self.post(dict(SUBMIT, study="cloud", focus="price"), 400)
        self.post(dict(SUBMIT, focus="anything"), 400)
        self.post(dict(SUBMIT, focus=None), 400)
        self.assertIsNone(self.post(SUBMIT)["leads"][0]["evidence"])
        self.assertEqual(self.state()["stats"]["leads"], 1)

    def test_reset_does_not_retarget_a_stale_tab(self):
        before = self.post(SUBMIT).get("generation","old")
        self.post(dict(action="reset"))
        self.post(dict(SUBMIT, key="other_987", buyer="mira"))
        self.post(dict(REPLY, kind="stop"), 409, **{"X-Demo-Generation":before})
        self.assertEqual(self.state()["leads"][0]["status"], "assigned")
