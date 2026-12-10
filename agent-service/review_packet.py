"""What a person receives when an investigation reaches human review.

Built for runs that get there: judged or verified drafts, rejected drafts, holds at any node
and "no suspicion found". Runs that end earlier have none: rejected input leaves nothing, and a
gate closure leaves a closure record instead (closure_record.py).
The backend stores the decision itself (approved, revision_requested, rejected). packet_files
writes the packet for the backend to read; packetSha256 is the hash of those bytes.
"""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

import _paths  # noqa: F401
from corpus import canonical, digest
from investigation_section import final_checklist

PACKET_VERSION = "1.0"


def allowed_decisions(state):
    """Without a verified draft there is nothing to approve, and a Judge that held or failed has not
    cleared the draft either (a run without a Judge is cleared by verification alone)."""
    verified = (state.get("status") != "rejected" and state.get("verification", {}).get("valid") is True
                and state.get("sectionVerification", {}).get("valid") is True)
    judged = ((state.get("judge") or {}).get("status", "passed") == "passed"
              and (state.get("hold") or {}).get("node") != "report_judge")
    return ["approved", "revision_requested", "rejected"] if verified and judged else ["revision_requested", "rejected"]


def _investigation(state):
    record = state.get("investigation")
    if not record or not record["decisions"]:
        return None
    last = record["decisions"][-1]
    return {"checklist": last["checklist"], "modelConclusion": last["conclusion"],
            "toolCalls": record["toolCalls"], "citedFactIds": [row["factId"] for row in state.get("investigationFacts", [])],
            # Model wording: shown as notes, never part of the draft, the section or the Judge input.
            "unverifiedModelNotes": [{"step": row["step"], "rationale": row["rationale"], "responseId": row["responseId"]}
                                     for row in record["decisions"]]}


def _priority(state):
    """Inputs for ordering the queue; the order itself is the team's choice and no score is invented here."""
    checklist = final_checklist(state)
    return {"riskScore": (state.get("profile") or {}).get("riskScore", {}).get("score"),
            "checklistSuspiciousCount": sum(row["status"] == "suspicious" for row in checklist) if checklist else None,
            "judgeStatus": (state.get("judge") or {}).get("status"),
            "reviewSignals": [row["signalId"] for row in (state.get("alertContext") or {}).get("reviewSignals", [])]}


def _run(budget, created_at):
    """How long the run took up to this packet, and every LLM node call with its attempts."""
    started = budget["deadlineAt"] - budget["maxSeconds"]
    seconds = datetime.fromisoformat(created_at).timestamp() - started
    return {"startedAt": datetime.fromtimestamp(started, timezone.utc).isoformat(),
            "durationSeconds": round(seconds, 3), "llmCalls": budget.get("llmLog", [])}


def build_packet(state, *, run_id=None, created_at=None):
    context, gate = state.get("alertContext") or {}, state.get("gate") or {}
    usage = {key: state["budget"][key] for key in ("llmCalls", "inputTokens", "outputTokens", "costUsd")}
    created_at = created_at or datetime.now(timezone.utc).isoformat()
    packet = {
        "schemaVersion": PACKET_VERSION, "runId": run_id or f"RUN-{uuid4().hex}",
        "createdAt": created_at,
        "identity": {**state.get("identity", {}),
                     **{key: (state.get("context") or {}).get(key) for key in ("contextId", "corpusSha256")}},
        "alert": {key: context.get(key) for key in ("targetTxId", "target", "flagged", "ruleIds", "reviewSignals", "scope")},
        "outcome": {"status": state["status"], "route": state.get("route"), "reasonCodes": state.get("reasonCodes", [])},
        "hold": state.get("hold"),
        "gate": gate or None,
        "investigation": _investigation(state),
        "investigationSection": state.get("investigationSection"),
        "sectionVerification": state.get("sectionVerification"),
        "typology": state.get("typology"),
        "report": state.get("report"), "verification": state.get("verification"), "judge": state.get("judge"),
        "priority": _priority(state), "cost": usage, "run": _run(state["budget"], created_at),
        "humanReviewRequired": True, "readyForSubmission": False,
        "allowedDecisions": allowed_decisions(state),
    }
    return {**packet, "packetSha256": digest(canonical(packet))}
