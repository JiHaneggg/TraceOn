"""Record of an alert the gate closed: kept for audit and sampling, never queued for review.

The gate closes an alert without a model call when the rule did not flag it, or when the
rule+ML risk is below the cut and no laundering signal fact was found. Nobody looks at it,
so the record keeps what the closure rested on: the snapshot hashes, the rule result, the
gate's score and cut, and the signal facts it checked with their values and transaction IDs
(human_review design 2026-11-28, decision D).

Records are stored apart from review packets, in data/agent-closures/: the backend reads every
file in data/agent-packets/ as something a person reviews. The file format is the packets'
(packet_files): canonical JSON without its hash, named by the SHA-256 of those bytes.
Rejected input leaves no record; it never reached the gate.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import _paths
from corpus import canonical, digest
from packet_files import PacketFileError, read_packet, write_packet

RECORD_VERSION = "1.0"
KIND = "gate_closure"
HASH_KEY = "recordSha256"
DEFAULT_DIR = _paths.ROOT / "data" / "agent-closures"
ALERT_FIELDS = ("targetTxId", "target", "flagged", "ruleScore", "threshold", "ruleConfigId", "ruleIds",
                "findings", "reviewSignals", "scope", "graphSize")


def build_closure(state, *, run_id=None, created_at=None):
    """The closure record of a run the gate closed; any other run has none."""
    if state.get("status") != "closed" or state.get("route") != "close":
        raise ValueError("not_a_gate_closure")
    context, gate = state["alertContext"], state["gate"]
    facts = {row["factId"]: row for row in state["evidence"]}
    basis = gate.get("closureBasisFactIds", [])
    if any(fact_id not in facts for fact_id in basis):
        raise ValueError("closure_fact_missing")
    record = {
        "schemaVersion": RECORD_VERSION, "kind": KIND, "runId": run_id or f"RUN-{uuid4().hex}",
        "createdAt": created_at or datetime.now(timezone.utc).isoformat(),
        "identity": dict(state["identity"]),
        "alert": {key: context.get(key) for key in ALERT_FIELDS},
        "outcome": {"status": "closed", "route": "close", "reasonCodes": list(state.get("reasonCodes", []))},
        "gate": gate,
        "riskScore": (state.get("profile") or {}).get("riskScore"),
        # The signal facts the gate looked at and found nothing in, with their values.
        "checkedFacts": [facts[fact_id] for fact_id in basis],
        "cost": {key: state["budget"][key] for key in ("llmCalls", "inputTokens", "outputTokens", "costUsd")},
        "humanReviewRequired": False, "readyForSubmission": False,
    }
    return {**record, HASH_KEY: digest(canonical(record))}


def write_closure(record, directory=DEFAULT_DIR):
    return write_packet(record, directory, key=HASH_KEY)


def read_closure(path):
    record = read_packet(path, key=HASH_KEY)
    if record.get("kind") != KIND:
        raise PacketFileError("not_a_closure_record")
    return record
