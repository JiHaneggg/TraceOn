"""Backend snapshot in, content-addressed review packet out (fake backend, scripted model, no network)."""
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from support import HAS_LANGGRAPH, load_alert, repeat_deposit_alert

import _paths  # noqa: F401
from agent_workflow_demo import fixture_tools
from closure_record import HASH_KEY, read_closure
from corpus import canonical, digest
from packet_files import MAX_PACKET_BYTES, PacketFileError, packet_bytes, read_packet, write_packet
from run_packet import SnapshotError, SnapshotRisk, fetch_snapshot, investigate, main, snapshot_alert


def sealed(**fields):
    packet = {"schemaVersion": "1.0", **fields}
    return {**packet, "packetSha256": digest(canonical(packet))}


class PacketFileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "agent-packets"

    def assert_fails(self, code, action):
        with self.assertRaises(PacketFileError) as caught:
            action()
        self.assertEqual(str(caught.exception), code)

    def test_the_name_is_the_hash_of_the_bytes_even_where_json_writers_disagree(self):
        # Values another JSON writer prints differently (9.36E-4, \\u001F), plus ordinary text.
        for value in (0.000936, 5e-05, 1e16, 0.4869, "제어\x01\x1f문자", "한글 🙂  ", "\"따옴표\\ /", "줄\n바꿈"):
            with self.subTest(value=value):
                path = write_packet(sealed(value=value), self.directory)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), path.stem)
                self.assertEqual(read_packet(path)["value"], value)

    def test_the_file_carries_everything_but_the_hash(self):
        packet = sealed(identity={"targetTxId": "TX-1"})
        path = write_packet(packet, self.directory)
        self.assertNotIn(b"packetSha256", path.read_bytes())
        self.assertFalse(path.read_bytes().endswith(b"\n"))
        self.assertEqual(read_packet(path), packet)

    def test_writing_twice_keeps_one_file_and_leaves_no_temporary(self):
        packet = sealed(a=1)
        self.assertEqual(write_packet(packet, self.directory), write_packet(packet, self.directory))
        self.assertEqual([path.name for path in self.directory.iterdir()], [packet["packetSha256"] + ".json"])

    def test_a_failed_write_leaves_nothing_behind(self):
        with patch("packet_files.os.replace", side_effect=OSError("disk")), self.assertRaises(OSError):
            write_packet(sealed(a=1), self.directory)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_a_different_file_under_the_same_name_is_not_overwritten(self):
        packet = sealed(a=1)
        path = write_packet(packet, self.directory)
        path.write_bytes(b"{}")
        self.assert_fails("stored_packet_differs", lambda: write_packet(packet, self.directory))
        self.assertEqual(path.read_bytes(), b"{}")

    def test_packets_that_cannot_be_checked_are_refused(self):
        self.assert_fails("packet_hash_mismatch", lambda: packet_bytes({**sealed(a=1), "a": 2}))
        self.assert_fails("packet_not_strict_json", lambda: packet_bytes(sealed(a=float("nan"))))
        self.assert_fails("packet_not_strict_json", lambda: packet_bytes(sealed(a=float("inf"))))
        self.assert_fails("packet_not_utf8", lambda: packet_bytes({"a": "\ud800", "packetSha256": "0" * 64}))
        self.assert_fails("packet_too_large", lambda: packet_bytes(sealed(a="x" * MAX_PACKET_BYTES)))

    def test_reading_checks_name_size_and_bytes(self):
        path = write_packet(sealed(a=1), self.directory)
        for name in (path.stem.upper() + ".json", path.stem + ".JSON", "x.json", path.stem, path.name + ".tmp"):
            with self.subTest(name):
                self.assert_fails("invalid_packet_name", lambda: read_packet(self.directory / name))
        path.write_bytes(path.read_bytes().replace(b"1", b"2", 1))
        self.assert_fails("packet_hash_mismatch", lambda: read_packet(path))
        path.write_bytes(b"x" * (MAX_PACKET_BYTES + 1))
        self.assert_fails("packet_too_large", lambda: read_packet(path))


class SnapshotTests(unittest.TestCase):
    def test_only_the_graph_and_rule_result_are_taken_unchanged(self):
        alert = repeat_deposit_alert()
        payload = {**deepcopy(alert), "summary": {}, "source": {"queriedAt": "now"}, "hybridScore": None}
        self.assertEqual(snapshot_alert(payload), alert)

    def test_incomplete_or_mixed_snapshots_are_refused(self):
        alert = repeat_deposit_alert()
        other = {**alert, "ruleResult": {**alert["ruleResult"], "txId": "TX-000000001"}}
        for payload, code in (({}, "snapshot_without_graph_or_rules"), ({"graph": alert["graph"]}, "snapshot_without_graph_or_rules"),
                              (other, "snapshot_target_mismatch"), ({"graph": {}, "ruleResult": {}}, "snapshot_target_mismatch")):
            with self.subTest(code), self.assertRaisesRegex(SnapshotError, code):
                snapshot_alert(payload)

    def test_demo_score_counts_only_for_exactly_this_graph(self):
        alert = load_alert("cycle")
        graph = alert["graph"]
        row = {"targetTxId": graph["targetTxId"], "asOf": graph["asOf"], "graphSha256": digest(canonical(graph)),
               "score": 0.80049, "modelSha256": "a", "ruleFreezeSha256": "b"}
        result = SnapshotRisk(row).score(alert)
        self.assertEqual((result["status"], result["score"], result["modelSha256"]), ("computed", 0.8005, "a"))
        self.assertEqual(SnapshotRisk(None).score(alert)["reason"], "no_demo_score")
        expanded = deepcopy(alert)
        expanded["graph"]["edges"] = expanded["graph"]["edges"][:-1]
        self.assertEqual(SnapshotRisk(row).score(expanded)["reason"], "demo_score_mismatch")
        for field, value in (("targetTxId", "TX-1"), ("asOf", "2020-01-01T00:00:00"), ("graphSha256", "0" * 64),
                             ("score", 1.1), ("score", -0.1), ("score", True), ("score", "0.8"), ("score", float("nan"))):
            with self.subTest(field=field, value=value):
                self.assertEqual(SnapshotRisk({**row, field: value}).score(alert)["reason"], "demo_score_mismatch")


class Backend(BaseHTTPRequestHandler):
    """Spring's two graph endpoints: an expansion returns a new snapshot with a new graph."""

    def reply(self, status, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        if status == 302:
            self.send_header("Location", "http://127.0.0.1:9/elsewhere")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.seen.append(("GET", self.path, None))
        self.reply(*self.server.graph)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(("POST", self.path, body))
        self.reply(*self.server.expanded)

    def log_message(self, *args):
        pass


class BackendCase(unittest.TestCase):
    def setUp(self):
        first, second = repeat_deposit_alert(), repeat_deposit_alert(forwarded=True)
        expansion = {"accountExpansion": {"candidates": [{"accountKey": "910:DEMO0B", "canExpand": True},
                                                         {"accountKey": "910:DEMO0A", "canExpand": False}]}}
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Backend)
        self.server.seen = []
        self.server.graph = (200, {**first, **expansion, "reviewSnapshotId": "S1"})
        self.server.expanded = (200, {**second, "accountExpansion": {"candidates": []}, "reviewSnapshotId": "S2"})
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.first, self.second = first, second


class FetchTests(BackendCase):
    def fails(self, code, *args, **kwargs):
        with self.assertRaisesRegex(SnapshotError, code):
            fetch_snapshot(*args, **kwargs)

    def test_initial_graph_uses_the_shared_demo_range(self):
        self.assertEqual(snapshot_alert(fetch_snapshot(self.url, "TX-910000004")), self.first)
        self.assertEqual(self.server.seen, [("GET", "/api/graph?txId=TX-910000004&hops=2&windowDays=7", None)])

    def test_expansion_returns_the_graph_the_person_will_decide_on(self):
        payload = fetch_snapshot(self.url, "TX-910000004", ["910:DEMO0B"])
        self.assertEqual(snapshot_alert(payload), self.second)
        self.assertNotEqual(digest(canonical(payload["graph"])), digest(canonical(self.first["graph"])))
        self.assertEqual(self.server.seen[1], ("POST", "/api/graph/expand", {"snapshotId": "S1", "accountKey": "910:DEMO0B"}))

    def test_an_answer_for_another_transaction_is_refused(self):
        self.fails("snapshot_target_mismatch", self.url, "TX-000619283")
        other = {**self.second, "graph": {**self.second["graph"], "targetTxId": "TX-OTHER"},
                 "ruleResult": {**self.second["ruleResult"], "txId": "TX-OTHER"}}
        self.server.expanded = (200, {**other, "accountExpansion": {"candidates": []}, "reviewSnapshotId": "S2"})
        self.fails("snapshot_target_mismatch", self.url, "TX-910000004", ["910:DEMO0B"])

    def test_unexpandable_account_is_refused_before_the_request(self):
        for account in ("910:DEMO0A", "910:OTHER"):
            self.fails("account_not_expandable: choose one of 910:DEMO0B", self.url, "TX-910000004", [account])
        self.assertFalse(any(method == "POST" for method, _, _ in self.server.seen))

    def test_only_a_plain_loopback_address_is_contacted(self):
        for url in ("https://127.0.0.1:1", "http://example.com", "http://127.0.0.1.example.com", "http://u:p@127.0.0.1:1",
                    "http://127.0.0.1:1/api", "http://127.0.0.1:1?x=1", "file:///etc/passwd", ""):
            with self.subTest(url):
                self.fails("loopback_http_address_required", url, "TX-1")
        self.assertEqual(self.server.seen, [])

    def test_backend_failures_are_short_codes(self):
        for reply, code in (((503, {"message": "secret detail"}), "backend_status_503"), ((302, {}), "backend_status_302"),
                            ((200, b"<html>"), "snapshot_not_json"), ((200, b"[]"), "snapshot_not_an_object")):
            with self.subTest(code):
                self.server.graph = reply
                self.fails(code + "$", self.url, "TX-910000004")
        with patch("run_packet.MAX_SNAPSHOT_BYTES", 10):
            self.server.graph = (200, {"graph": "x" * 100})
            self.fails("snapshot_too_large", self.url, "TX-910000004")


@unittest.skipUnless(HAS_LANGGRAPH, "langgraph not installed")
class RunTests(BackendCase):
    def setUp(self):
        super().setUp()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.tools, _ = fixture_tools(self.root / "rag")
        self.corpus, self.out = self.root / "rag" / "index.json", self.root / "agent-packets"
        self.closures = self.root / "agent-closures"   # the default: next to the packet folder

    def run_main(self, *argv, client=None):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = main([*argv, "--corpus", str(self.corpus), "--output-dir", str(self.out)], client)
            except SystemExit as error:
                code = error.code
        return code, (json.loads(stdout.getvalue()) if stdout.getvalue() else None), stderr.getvalue()

    def snapshot(self, payload):
        path = self.root / "snapshot.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def cycle_model(self):
        from test_evidence_handoff import Model, cycle_hypothesis, find_cycles, suspicious
        return Model([find_cycles, suspicious], cycle_hypothesis)

    def cycle_payload(self, **extra):
        # The backend never sends a question, so neither the agent's nor the backend's draft has one.
        alert = load_alert("cycle")
        return {"graph": alert["graph"], "ruleResult": alert["ruleResult"], **extra}

    def score(self, payload, value):
        graph = payload["graph"]
        return {"targetTxId": graph["targetTxId"], "asOf": graph["asOf"], "graphSha256": digest(canonical(graph)),
                "score": value, "modelSha256": "m", "ruleFreezeSha256": "r"}

    def test_full_run_stores_a_packet_that_matches_the_snapshot_and_the_backends_draft(self):
        payload = self.cycle_payload()
        code, out, _ = self.run_main("--snapshot", self.snapshot(payload), client=self.cycle_model())
        self.assertEqual(code, 0)
        packet = read_packet(Path(out["file"]))
        self.assertEqual(packet["packetSha256"], out["packetSha256"])
        self.assertEqual({key: packet["identity"][key] for key in ("targetTxId", "graphSha256", "ruleResultSha256")},
                         {"targetTxId": payload["graph"]["targetTxId"], "graphSha256": digest(canonical(payload["graph"])),
                          "ruleResultSha256": digest(canonical(payload["ruleResult"]))})
        prepared = self.tools.call("prepare_review_report", {**payload, "mode": "template"})["report"]
        self.assertEqual((out["reportId"], packet["report"]), (prepared["reportId"], prepared))
        self.assertEqual(packet["identity"]["corpusSha256"], prepared["corpusSha256"])
        self.assertEqual(out["judge"], {"draft": "passed", "investigation": "passed"})
        self.assertEqual(out["bytes"], Path(out["file"]).stat().st_size)
        self.assertEqual((out["closureFile"], self.closures.exists()), (None, False))

    def test_expanded_backend_snapshot_gives_the_expanded_graphs_packet(self):
        hashes = set()
        for expand, alert in (((), self.first), (("--expand-account", "910:DEMO0B"), self.second)):
            code, out, _ = self.run_main("--base-url", self.url, "--tx-id", "TX-910000004", *expand)
            self.assertEqual(code, 0)
            hashes.add(read_packet(Path(out["file"]))["identity"]["graphSha256"])
            self.assertIn(digest(canonical(alert["graph"])), hashes)
        self.assertEqual(len(hashes), 2)

    def test_offline_mode_calls_no_model_even_when_a_key_is_configured(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": "key-for-test", "OPENAI_MODEL": "m"}), \
                patch("llm_client.urlopen", side_effect=AssertionError("network")):
            code, out, _ = self.run_main("--snapshot", self.snapshot(self.cycle_payload()))
        self.assertEqual((code, out["status"], out["llmCalls"], out["reasonCodes"]), (0, "held", 0, ["llm_not_configured"]))
        self.assertEqual(out["allowedDecisions"], ["revision_requested", "rejected"])

    def test_openai_mode_without_a_key_stops_before_any_work(self):
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            code, out, err = self.run_main("--snapshot", "missing.json", "--mode", "openai")
        self.assertEqual((code, out), (2, None))
        self.assertIn("OPENAI_API_KEY", err)

    def test_demo_score_can_skip_the_investigation_and_none_ignores_it(self):
        payload = self.cycle_payload()
        payload["hybridScore"] = self.score(payload, 0.9)
        from test_evidence_handoff import Model, cycle_hypothesis
        code, out, _ = self.run_main("--snapshot", self.snapshot(payload), client=Model([], cycle_hypothesis))
        self.assertEqual((code, out["gate"], out["riskScore"], out["investigated"]), (0, "high_risk_with_facts", 0.9, False))
        code, out, _ = self.run_main("--snapshot", self.snapshot(payload), "--score", "none", client=self.cycle_model())
        self.assertEqual((code, out["gate"], out["riskScore"], out["investigated"]),
                         (0, "risk_unavailable_with_facts", None, True))

    def unflagged(self, **options):
        payload = repeat_deposit_alert(**options)
        payload["graph"]["meta"].pop("repeatCashDeposit")
        return payload

    def test_runs_that_end_before_human_review_write_no_packet(self):
        forged = repeat_deposit_alert()
        forged["graph"]["edges"][1]["paymentFormat"] = "Cash"
        code, out, _ = self.run_main("--snapshot", self.snapshot(forged))
        self.assertEqual((code, out["file"], out["closureFile"], out["reasonCodes"]),
                         (3, None, None, ["review_signal_mismatch"]))
        self.assertFalse(self.closures.exists())   # rejected input never reached the gate

        payload = self.unflagged()
        code, out, _ = self.run_main("--snapshot", self.snapshot(payload))
        self.assertEqual((code, out["file"], out["packetSha256"], out["reasonCodes"]), (3, None, None, ["rule_not_flagged"]))
        self.assertFalse(self.out.exists())
        path = Path(out["closureFile"])
        self.assertEqual([file.name for file in self.closures.iterdir()], [path.name])
        record = read_closure(path)
        self.assertEqual(record[HASH_KEY], out["closureRecordSha256"])
        self.assertEqual({key: record["identity"][key] for key in ("targetTxId", "graphSha256", "ruleResultSha256")},
                         {"targetTxId": payload["graph"]["targetTxId"], "graphSha256": digest(canonical(payload["graph"])),
                          "ruleResultSha256": digest(canonical(payload["ruleResult"]))})
        self.assertEqual((record["alert"]["flagged"], record["outcome"]["reasonCodes"], record["cost"]["llmCalls"]),
                         (False, ["rule_not_flagged"], 0))
        self.assertEqual([row["factId"] for row in record["checkedFacts"]], record["gate"]["closureBasisFactIds"])

    def test_closure_of_another_snapshot_is_not_stored(self):
        from investigation_graph import run_investigation
        other = self.unflagged(forwarded=True)

        def swapped(alert, **options):
            return run_investigation(other, **options)

        with patch("investigation_graph.run_investigation", swapped):
            code, out, err = self.run_main("--snapshot", self.snapshot(self.unflagged()))
        self.assertEqual((code, out, err.strip()), (2, None, "closure_identity_mismatch"))
        self.assertFalse(self.closures.exists())

    def test_closures_never_go_to_the_packet_folder(self):
        code, out, err = self.run_main("--snapshot", self.snapshot(self.unflagged()), "--closure-dir", str(self.out))
        self.assertEqual((code, out), (2, None))
        self.assertIn("--closure-dir must differ from --output-dir", err)
        code, out, _ = self.run_main("--snapshot", self.snapshot(self.unflagged()), "--closure-dir", str(self.root / "audit"))
        self.assertEqual((code, Path(out["closureFile"]).parent), (3, self.root / "audit"))
        self.assertFalse(self.out.exists() or self.closures.exists())

    def test_closure_with_the_credential_is_not_stored(self):
        payload = self.unflagged()
        key = payload["graph"]["targetTxId"]   # any text that certainly ends up in the record
        with patch.dict("os.environ", {"OPENAI_API_KEY": key, "OPENAI_MODEL": "m"}), \
                patch("llm_client.urlopen", side_effect=OSError("offline")) as network:
            code, out, err = self.run_main("--snapshot", self.snapshot(payload), "--mode", "openai")
        self.assertEqual((code, out, err.strip()), (2, None, "closure_contains_the_credential"))
        self.assertFalse(network.called)   # the gate closes without a model call
        self.assertFalse(self.closures.exists())

    def test_packet_of_another_snapshot_is_not_stored(self):
        from investigation_graph import run_investigation

        def swapped(alert, **options):
            return run_investigation(self.second, **options)

        with patch("investigation_graph.run_investigation", swapped):
            code, out, err = self.run_main("--snapshot", self.snapshot(self.first))
        self.assertEqual((code, out, err.strip()), (2, None, "packet_identity_mismatch"))
        self.assertFalse(self.out.exists())

    def test_packet_with_the_credential_is_not_stored(self):
        payload = self.cycle_payload()
        key = payload["graph"]["targetTxId"]   # any text that certainly ends up in the packet
        with patch.dict("os.environ", {"OPENAI_API_KEY": key, "OPENAI_MODEL": "m"}), \
                patch("llm_client.urlopen", side_effect=OSError("offline")) as network, \
                patch.dict("llm_client.SETTINGS", {"maxTransientRetries": 0}):
            code, out, err = self.run_main("--snapshot", self.snapshot(payload), "--mode", "openai")
        self.assertEqual((code, out, err.strip()), (2, None, "packet_contains_the_credential"))
        self.assertTrue(network.called)   # the mode really selects the live client
        self.assertFalse(self.out.exists())

    def test_packet_that_cannot_be_stored_is_reported_without_a_summary(self):
        with patch("packet_files.MAX_PACKET_BYTES", 100):
            code, out, err = self.run_main("--snapshot", self.snapshot(self.cycle_payload()))
        self.assertEqual((code, out, err.strip()), (2, None, "packet_too_large"))

    def test_index_of_another_rag_version_is_reported_before_the_backend_is_asked(self):
        index = json.loads(self.corpus.read_text(encoding="utf-8"))
        index["evidenceFitPolicy"] = {"policyId": "traceon-evidence-fit-v99"}
        self.corpus.write_text(json.dumps(index), encoding="utf-8")
        code, out, err = self.run_main("--base-url", self.url, "--tx-id", "TX-910000004")
        self.assertEqual((code, out, self.server.seen), (2, None, []))
        self.assertIn("corpus_unreadable", err)

    def test_argument_combinations_are_checked(self):
        for argv in (("--base-url", self.url), ("--snapshot", "x.json", "--tx-id", "TX-1"),
                     ("--snapshot", "x.json", "--expand-account", "A"), ()):
            self.assertEqual(self.run_main(*argv)[0], 2)

    def test_investigate_returns_the_state_for_callers(self):
        from llm_client import LLMClient
        state = investigate(self.first, client=LLMClient(env={}), tools=self.tools)
        self.assertEqual(state["gate"]["reasonCode"], "auxiliary_review_signal")
        self.assertIn("reviewPacket", state)


if __name__ == "__main__":
    unittest.main()
