"""Closure records: what a gate closure rested on, kept apart from review packets."""
import hashlib
import tempfile
import unittest

from support import HAS_LANGGRAPH

import _paths  # noqa: F401
from closure_record import DEFAULT_DIR, HASH_KEY, build_closure, read_closure, write_closure
from corpus import canonical, digest
from packet_files import DEFAULT_DIR as PACKET_DIR, PacketFileError, write_packet


class LowRisk:
    def score(self, alert, context=None):
        return {"status": "computed", "score": 0.1, "method": "test"}


@unittest.skipUnless(HAS_LANGGRAPH, "langgraph not installed: pip install -r agent-service/requirements.txt")
class ClosureRecordTests(unittest.TestCase):
    def setUp(self):
        from investigation_graph import run_investigation
        from llm_client import LLMClient
        from synthetic_graphs import SCENARIOS
        self.state = run_investigation(SCENARIOS["normal_merchant"](), risk_source=LowRisk(),
                                       llm_client=LLMClient(env={}))
        self.record = build_closure(self.state, run_id="RUN-1", created_at="2026-12-04T00:00:00+00:00")

    def test_record_keeps_what_the_closure_rested_on(self):
        record, state = self.record, self.state
        self.assertEqual((record["kind"], record["outcome"]),
                         ("gate_closure", {"status": "closed", "route": "close", "reasonCodes": ["low_risk_without_facts"]}))
        self.assertEqual(record["identity"], state["identity"])
        self.assertEqual((record["alert"]["targetTxId"], record["alert"]["flagged"], record["alert"]["ruleIds"]),
                         (state["alertContext"]["targetTxId"], True, state["alertContext"]["ruleIds"]))
        self.assertEqual((record["gate"]["riskScore"], record["gate"]["riskCut"], record["gate"]["signalHints"]),
                         (0.1, 0.4869, []))
        self.assertEqual(record["riskScore"]["method"], "test")
        basis = state["gate"]["closureBasisFactIds"]
        evidence = {row["factId"]: row for row in state["evidence"]}
        self.assertTrue(basis)
        self.assertEqual(record["checkedFacts"], [evidence[fact_id] for fact_id in basis])
        self.assertEqual((record["cost"]["llmCalls"], record["humanReviewRequired"], record["readyForSubmission"]),
                         (0, False, False))
        self.assertNotIn("allowedDecisions", record)   # nothing to decide: it is not a review packet
        self.assertEqual(record[HASH_KEY], digest(canonical({k: v for k, v in record.items() if k != HASH_KEY})))

    def test_only_gate_closures_have_a_record(self):
        for status, route in (("held", "human_review"), ("rejected", None), ("completed", "typology"),
                              ("closed", "investigate"), ("running", "close")):
            with self.subTest(status=status, route=route), self.assertRaisesRegex(ValueError, "not_a_gate_closure"):
                build_closure({**self.state, "status": status, "route": route})

    def test_every_checked_fact_comes_from_the_evidence(self):
        missing = self.state["gate"]["closureBasisFactIds"][0]
        state = {**self.state, "evidence": [row for row in self.state["evidence"] if row["factId"] != missing]}
        with self.assertRaisesRegex(ValueError, "closure_fact_missing"):
            build_closure(state)

    def test_records_are_files_named_by_their_bytes_beside_the_packet_folder(self):
        self.assertEqual(DEFAULT_DIR, PACKET_DIR.parent / "agent-closures")
        with tempfile.TemporaryDirectory() as folder:
            path = write_closure(self.record, folder)
            body = path.read_bytes()
            self.assertEqual(path.name, hashlib.sha256(body).hexdigest() + ".json")
            self.assertNotIn(HASH_KEY.encode(), body)
            self.assertEqual(write_closure(self.record, folder), path)
            self.assertEqual(read_closure(path), self.record)
            packet = {"schemaVersion": "1.0", "humanReviewRequired": True}
            packet["packetSha256"] = digest(canonical(packet))
            with self.assertRaisesRegex(PacketFileError, "not_a_closure_record"):
                read_closure(write_packet(packet, folder))


if __name__ == "__main__":
    unittest.main()
