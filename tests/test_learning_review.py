import json
import unittest

from learning.evidence import check_comparison, validated_proposal
from learning.review import measured_experience, review_episode


class LearningEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.view = {"session": "baseline", "revision": "1", "goal": "Open the hatch",
                     "facts": {"open": False}, "actions": [{"id": "lever"}, {"id": "bell"}]}
        self.test = {"question": "Does the lever affect the hatch?", "observation_event": 1,
                     "fact": "open", "control_action": None, "candidate_action": "lever",
                     "prediction": {"control": False, "candidate": True}}
        self.control = {"initial_state_sha256": "start", "command": None, "receipt": None,
                        "before": self.view, "after": self.view}
        self.receipt = {"id": "intent-1", "session": "candidate", "status": "completed"}
        self.candidate = {"initial_state_sha256": "start", "before": {**self.view, "session": "candidate"},
                          "command": {"id": "intent-1", "action": "lever", "session": "candidate",
                                      "revision": "1"}, "receipt": self.receipt,
                          "after": {**self.view, "session": "candidate", "facts": {"open": True},
                                    "last_result": self.receipt}}

    def test_different_action_cannot_claim_a_real_receipt(self):
        evidence = {"observations": [{"event": 1, "view": self.view}],
                    "commands": [{"observation_event": 1, "receipt": {**self.receipt, "action": "bell"}}]}
        proposal = {"finding": {"action": "lever", "completed_receipts": ["intent-1"]},
                    "decision": "compare", "experiment": self.test}
        with self.assertRaisesRegex(ValueError, "does not confirm completion"):
            validated_proposal(evidence, proposal, [1])

    def test_submitted_or_unmatched_actions_do_not_verify_effect(self):
        for transport_receipt in ({**self.receipt, "status": "accepted"},
                                  {**self.receipt, "id": "different-intent"}):
            with self.subTest(receipt=transport_receipt):
                result = check_comparison(self.test, self.view, self.control,
                                          {**self.candidate, "receipt": transport_receipt})
                self.assertEqual((result["status"], result["reason"]), ("unknown", "candidate_action_unconfirmed"))

    def test_completed_action_is_measured_at_the_same_start(self):
        result = check_comparison(self.test, self.view, self.control, self.candidate)
        self.assertEqual((result["status"], result["measured"]), ("supported", {"control": False, "candidate": True}))
        mismatch = check_comparison(self.test, self.view, self.control, {**self.candidate, "initial_state_sha256": "other"})
        self.assertEqual((mismatch["status"], mismatch["reason"]), ("unknown", "initial_state_mismatch"))

    def test_measured_case_is_only_served_after_the_learner_requests_it(self):
        evidence = {"observations": [{"event": 1, "view": self.view}], "commands": []}
        prior = measured_experience({"experiment": self.test, "status": "refuted",
                                     "measured": {"control": True, "candidate": False}})
        proposal = {"finding": {"action": "lever", "completed_receipts": []},
                    "decision": "compare", "experiment": self.test}
        artifacts = {}

        def propose(_, packet, messages):
            self.assertNotIn("measured", json.dumps(packet))
            if not messages:
                return json.dumps({"lookup": "prior"})
            self.assertEqual(artifacts["lookup.json"], {"id": "prior", "case": prior})
            return json.dumps(proposal)

        arms = {"control": self.control, "candidate": self.candidate}
        result = review_episode(evidence, [1], propose, lambda _, label, action: arms[label],
                                artifacts.__setitem__, {"prior": prior})
        self.assertEqual(result["recalled_experience"], "prior")
        self.assertEqual(result["measured"], {"control": False, "candidate": True})
