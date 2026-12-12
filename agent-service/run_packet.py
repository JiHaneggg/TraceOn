"""Investigate one backend snapshot and store its review packet for the backend to read.

The graph and the rule result are the backend's own, unchanged, so the packet's graphSha256
and ruleResultSha256 equal the snapshot's. An account expansion makes a new graph: investigate
the snapshot the person will decide on, or the hashes will not match.

    # from the running backend (loopback only); no model call
    python agent-service/run_packet.py --base-url http://127.0.0.1:18087 --tx-id TX-000619283 \\
        --expand-account <accountKey> --corpus data/rag/index.json
    # from a saved /api/graph or /api/graph/expand response, with the model
    python agent-service/run_packet.py --snapshot graph.json --corpus data/rag/index.json \\
        --mode openai --env-file .env

A run the gate closes has no packet; its closure record goes to agent-closures next to the
packet folder (closure_record.py), so the backend never lists it for review.

Only --mode openai calls the model (paid). The key comes from the environment or --env-file
and is never written. Run this with the rag-service version that the backend uses: an older
one cannot read a newer index, and a different one writes a different draft.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

import _paths  # noqa: F401
from closure_record import HASH_KEY, build_closure, write_closure
from corpus import canonical, digest
from packet_files import DEFAULT_DIR, PacketFileError, packet_bytes, write_packet

DEFAULT_MODEL = "gpt-6-luna"
MAX_SNAPSHOT_BYTES = 4_000_000
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class SnapshotError(ValueError):
    """The backend response cannot be investigated; the message is a short public code."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _loads(data):
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise SnapshotError("snapshot_too_large")
    try:
        payload = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        raise SnapshotError("snapshot_not_json") from None
    if not isinstance(payload, dict):
        raise SnapshotError("snapshot_not_an_object")
    return payload


def fetch_snapshot(base_url, tx_id, expand=(), *, hops=2, window_days=7):
    """The backend's graph response, after the given account expansions in order."""
    parts = urlsplit(base_url)
    if (parts.scheme != "http" or parts.hostname not in LOOPBACK or parts.username or parts.password
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise SnapshotError("loopback_http_address_required")
    opener = build_opener(ProxyHandler({}), _NoRedirect())

    def call(path, body=None):
        request = Request(base_url.rstrip("/") + path, None if body is None else json.dumps(body).encode(),
                          {"Content-Type": "application/json"} if body is not None else {})
        try:
            with opener.open(request, timeout=30) as response:
                return _loads(response.read(MAX_SNAPSHOT_BYTES + 1))
        except HTTPError as error:
            with error:
                raise SnapshotError(f"backend_status_{error.code}") from None
        except (URLError, OSError):
            raise SnapshotError("backend_unavailable") from None

    def asked_for(payload):
        """The backend must answer for the transaction that was asked about, after every expansion too."""
        graph, rules = payload.get("graph"), payload.get("ruleResult")
        if (not isinstance(graph, dict) or not isinstance(rules, dict)
                or not graph.get("targetTxId") == rules.get("txId") == tx_id):
            raise SnapshotError("snapshot_target_mismatch")
        return payload

    payload = asked_for(call("/api/graph?" + urlencode({"txId": tx_id, "hops": hops, "windowDays": window_days})))
    for account in expand:
        candidates = {row["accountKey"] for row in payload.get("accountExpansion", {}).get("candidates", [])
                      if row.get("canExpand")}
        if account not in candidates:
            raise SnapshotError("account_not_expandable: choose one of " + ", ".join(sorted(candidates) or ["none"]))
        payload = asked_for(call("/api/graph/expand", {"snapshotId": payload["reviewSnapshotId"], "accountKey": account}))
    return payload


def snapshot_alert(payload):
    """Only the graph and its rule result, exactly as the backend holds them."""
    graph, rule_result = payload.get("graph"), payload.get("ruleResult")
    if not isinstance(graph, dict) or not isinstance(rule_result, dict):
        raise SnapshotError("snapshot_without_graph_or_rules")
    if not graph.get("targetTxId") or graph["targetTxId"] != rule_result.get("txId"):
        raise SnapshotError("snapshot_target_mismatch")
    return {"graph": graph, "ruleResult": rule_result}


class SnapshotRisk:
    """The backend's frozen demo score (hybridScore), only for exactly this target, time and graph."""

    def __init__(self, hybrid):
        self.hybrid = hybrid

    def score(self, alert, context=None):
        row, graph = self.hybrid, alert["graph"]
        if not isinstance(row, dict):
            return {"status": "unavailable", "reason": "no_demo_score"}
        value = row.get("score")
        if (row.get("targetTxId") != graph["targetTxId"] or row.get("asOf") != graph["asOf"]
                or row.get("graphSha256") != digest(canonical(graph))
                or isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or not 0 <= value <= 1):
            return {"status": "unavailable", "reason": "demo_score_mismatch"}
        return {"status": "computed", "score": round(value, 4), "method": "backend_demo_score",
                "modelSha256": row.get("modelSha256"), "ruleFreezeSha256": row.get("ruleFreezeSha256")}


def investigate(payload, *, client, tools, use_score=True):
    """Final state of one investigation: with state["reviewPacket"] when it reached human review,
    with state["closureRecord"] when the gate closed it, with neither when the input was rejected."""
    from investigation_graph import run_investigation
    alert = snapshot_alert(payload)
    state = run_investigation(alert, risk_source=SnapshotRisk(payload.get("hybridScore") if use_score else None),
                              llm_client=client, call_tool=tools.call, judge_enabled=True)
    if state.get("status") == "closed":
        state = {**state, "closureRecord": build_closure(state)}
    expected = (alert["graph"]["targetTxId"], digest(canonical(alert["graph"])), digest(canonical(alert["ruleResult"])))
    for name, label in (("reviewPacket", "packet"), ("closureRecord", "closure")):
        identity = state[name]["identity"] if name in state else None
        if identity is not None and (identity["targetTxId"], identity["graphSha256"],
                                     identity["ruleResultSha256"]) != expected:
            raise SnapshotError(f"{label}_identity_mismatch")
    return state


def summary(state, path, seconds, closure_path=None):
    packet, judge, closure = state.get("reviewPacket"), state.get("judge") or {}, state.get("closureRecord")
    return {"packetSha256": packet["packetSha256"] if packet else None, "file": str(path) if path else None,
            "bytes": path.stat().st_size if path else None,
            "closureRecordSha256": closure[HASH_KEY] if closure and closure_path else None,
            "closureFile": str(closure_path) if closure_path else None,
            "targetTxId": state["alert"]["graph"].get("targetTxId"),
            "status": state["status"], "reasonCodes": state["reasonCodes"],
            "gate": (state.get("gate") or {}).get("reasonCode"),
            "riskScore": (state.get("gate") or {}).get("riskScore"),
            "investigated": bool((state.get("investigation") or {}).get("decisions")),
            "typology": (state.get("typology") or {}).get("choice"),
            "sectionValid": (state.get("sectionVerification") or {}).get("valid"),
            "reportId": (state.get("report") or {}).get("reportId"),
            "judge": {name: part["status"] for name, part in judge.get("parts", {}).items()} or None,
            "allowedDecisions": packet["allowedDecisions"] if packet else None,
            "llmCalls": state["budget"]["llmCalls"], "costUsd": state["budget"]["costUsd"], "seconds": round(seconds, 1)}


def main(argv=None, client=None):
    from agent_tools import AgentTools
    from llm_client import LLMClient, configuration, read_env_file
    from retrieval import Index
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path, help="saved /api/graph or /api/graph/expand response")
    source.add_argument("--base-url", help="running backend, loopback HTTP only")
    parser.add_argument("--tx-id")
    parser.add_argument("--expand-account", action="append", default=[], help="expand this account first; repeatable")
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--mode", choices=("offline", "openai"), default="offline")
    parser.add_argument("--score", choices=("snapshot", "none"), default="snapshot",
                        help="none ignores the demo score, so a high score cannot skip the investigation")
    parser.add_argument("--env-file")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--closure-dir", type=Path,
                        help="where gate closures are recorded; default: agent-closures next to --output-dir")
    args = parser.parse_args(argv)
    if bool(args.base_url) != bool(args.tx_id) or args.snapshot and args.expand_account:
        parser.error("Use --base-url with --tx-id (and --expand-account), or --snapshot alone")
    closure_dir = args.closure_dir or args.output_dir.parent / "agent-closures"
    if closure_dir.resolve() == args.output_dir.resolve():
        parser.error("--closure-dir must differ from --output-dir: the backend lists every packet file for review")
    key = ""
    if client is None:
        key, model = configuration({**os.environ, **(read_env_file(args.env_file) if args.env_file else {})}
                                   if args.mode == "openai" else {})
        if args.mode == "openai" and not key:
            parser.error("--mode openai needs OPENAI_API_KEY in the environment or --env-file")
        client = LLMClient(key, model or DEFAULT_MODEL, env={}) if key else LLMClient(env={})
    try:
        tools = AgentTools(Index(args.corpus))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"corpus_unreadable: {error} (use the rag-service version that published this index)\n")
    started, path, closure_path = time.perf_counter(), None, None
    try:
        payload = (_loads(args.snapshot.read_bytes()) if args.snapshot
                   else fetch_snapshot(args.base_url, args.tx_id, args.expand_account))
        state = investigate(payload, client=client, tools=tools, use_score=args.score == "snapshot")
        if "reviewPacket" in state:
            if key and key.encode() in packet_bytes(state["reviewPacket"]):
                raise PacketFileError("packet_contains_the_credential")
            path = write_packet(state["reviewPacket"], args.output_dir)
        if "closureRecord" in state:
            if key and key.encode() in packet_bytes(state["closureRecord"], HASH_KEY):
                raise PacketFileError("closure_contains_the_credential")
            closure_path = write_closure(state["closureRecord"], closure_dir)
    except (SnapshotError, PacketFileError, OSError) as error:
        parser.exit(2, f"{error}\n")
    print(json.dumps(summary(state, path, time.perf_counter() - started, closure_path), ensure_ascii=False, indent=2))
    return 0 if path else 3   # 3: no packet; rejected input, or closed by the gate (see closureFile)


if __name__ == "__main__":
    raise SystemExit(main())
