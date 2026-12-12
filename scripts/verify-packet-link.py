"""Verify the agent packet link on a running Spring backend (docs/agent-packet-integration.md).

    # 1) after agent-service/run_packet.py wrote packets for the expanded snapshots
    python -B scripts/verify-packet-link.py verify --base-url http://127.0.0.1:18087 --output artifacts/packet-link/verify.json
    # 2) restart the backend, then
    python -B scripts/verify-packet-link.py restore --base-url http://127.0.0.1:18087 --previous artifacts/packet-link/verify.json --output artifacts/packet-link/restore.json

verify, per case: rebuild the expanded snapshot, find its packet (GET /api/review/packet), prepare the Spring
draft and check the corpus/report link, exercise blocked approvals, then save with and without a draft.
With --sample-zip, this verifies each packet independently against an empty packet directory.
restore: reopen every saved history and compare the packet ID, decision and link without live services.
"""
import argparse
from hashlib import sha256
import ipaddress
import json
from pathlib import Path, PurePosixPath
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener
from zipfile import ZipFile

CASES = {
    "cycle": {"txId": "TX-000619283", "expandAccount": "70:1004286A8", "transactions": [69, 72]},
    "repeatCash": {"txId": "TX-910000004", "expandAccount": "910:DEMO0A", "transactions": [53, 56]},
}


class Api:
    def __init__(self, base):
        parts = urlsplit(base)
        if parts.scheme != "http" or not parts.hostname or not ipaddress.ip_address(parts.hostname).is_loopback:
            raise SystemExit("Use a loopback http:// address")
        self.base, self.opener = base.rstrip("/"), build_opener(ProxyHandler({}))

    def call(self, path, query=None, body=None, status=200):
        url = self.base + "/api/" + path + ("?" + urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        request = Request(url, data, {"Content-Type": "application/json"} if data else {})
        try:
            with self.opener.open(request, timeout=60) as response:
                code, result = response.status, json.load(response)
        except HTTPError as error:
            with error:
                code, result = error.code, json.load(error)
        if code != status:
            raise AssertionError(f"{path}: expected {status}, got {code}: {result}")
        return result


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def expanded_snapshot(api, case):
    initial = api.call("graph", {"txId": case["txId"], "hops": 2, "windowDays": 7})
    require(len(initial["graph"]["edges"]) == case["transactions"][0], f"initial edges {len(initial['graph']['edges'])}")
    expanded = api.call("graph/expand", body={"snapshotId": initial["reviewSnapshotId"], "accountKey": case["expandAccount"]})
    require(len(expanded["graph"]["edges"]) == case["transactions"][1], f"expanded edges {len(expanded['graph']['edges'])}")
    return expanded


def verify_case(api, name, case, expected_packet=None):
    snapshot = expanded_snapshot(api, case)
    sid = snapshot["reviewSnapshotId"]
    found = api.call("review/packet", {"snapshotId": sid})
    packet = found["packet"]
    require(packet is not None, f"{name}: no packet for the expanded snapshot (run agent-service/run_packet.py first)")
    if expected_packet is not None:
        require(packet["packetSha256"] == expected_packet, f"{name}: wrong sample selected")
    require(packet["link"].get("snapshotMatched") is True and "error" not in packet["link"], f"{name}: link {packet['link']}")
    require(packet["modelNotesVerified"] is False and "report" not in packet, f"{name}: view leaks unverified/draft fields")

    findings = snapshot["ruleResult"]["findings"]
    review = api.call("review/prepare", body={"snapshotId": sid, "findingIndex": 0 if findings else None})
    rid = review["reviewId"]
    with_draft = api.call("review/packet", {"snapshotId": sid, "reviewId": rid})["packet"]
    # A packet held before its draft (e.g. offline, no model) has no corpus; Spring then cannot and must not compare.
    has_corpus = packet["identity"].get("corpusSha256") is not None
    require(with_draft["link"].get("corpusChecked") is has_corpus, f"{name}: corpus check {with_draft['link']}")

    allowed = packet["allowedDecisions"]
    no_draft_decision = "rejected" if "rejected" in allowed else next(d for d in allowed if d != "approved")
    # Approval without a Spring-verified draft is always refused, whatever the packet allows.
    refused = api.call("history/save", body={"snapshotId": sid, "reviewId": None, "packetSha256": packet["packetSha256"],
                                              "humanReview": {"decision": "approved", "note": "초안 없이 승인 시도"}}, status=409)
    require(refused["error"] == "approval_requires_verified_draft", f"{name}: {refused}")

    approval_blocked = None
    missing = api.call("history/save", body={"snapshotId": sid, "reviewId": rid,
                       "humanReview": {"decision": "approved", "note": "조사 묶음을 생략한 승인 시도"}}, status=409)
    require(missing["error"] == "packet_required_for_approval", f"{name}: {missing}")
    if "approved" not in allowed:
        refused = api.call("history/save", body={"snapshotId": sid, "reviewId": rid,
                           "packetSha256": packet["packetSha256"],
                           "humanReview": {"decision": "approved", "note": "허용 목록 밖 승인 시도"}}, status=409)
        require(refused["error"] == "decision_not_allowed", f"{name}: {refused}")
        approval_blocked = refused["error"]
    saved = {}
    draft_decision = "approved" if "approved" in allowed else ("revision_requested" if "revision_requested" in allowed else no_draft_decision)
    for label, review_id, decision in (("withDraft", rid, draft_decision), ("withoutDraft", None, no_draft_decision)):
        human_review = {"decision": decision, "note": f"묶음 연결 검증 ({label})", "disposition": "undetermined"}
        body = {"snapshotId": sid, "reviewId": review_id, "packetSha256": packet["packetSha256"],
                "humanReview": human_review}
        result = api.call("history/save", body=body)
        history = result["history"]
        require(history["agentPacketSha256"] == packet["packetSha256"], f"{name}/{label}: packet not in metadata")
        opened = api.call("history/open", {"historyId": history["historyId"]})
        require(opened["agentPacket"]["packetSha256"] == packet["packetSha256"], f"{name}/{label}: packet not reopened")
        require(opened["history"]["humanReview"] == human_review, f"{name}/{label}: human review differs")
        saved[label] = {"historyId": history["historyId"], "decision": decision,
                        "link": opened["agentPacket"]["link"], "hasReview": opened["review"] is not None,
                        "disposition": human_review["disposition"]}
    require(saved["withDraft"]["link"]["decisionBasis"] == "spring_verified_draft", f"{name}: basis")
    require(saved["withoutDraft"]["link"]["decisionBasis"] == "packet_allowed_decisions", f"{name}: basis")
    return {"txId": case["txId"], "graphSha256": found["graphSha256"], "packetSha256": packet["packetSha256"],
            "packetCandidates": found["candidates"], "outcome": packet["outcome"], "hold": (packet.get("hold") or {}).get("category"),
            "judgeRan": packet["judgeRan"],
            "investigationJudge": packet["investigationJudge"], "allowedDecisions": allowed,
            "packetCorpusSha256": packet["identity"].get("corpusSha256"), "corpusChecked": with_draft["link"].get("corpusChecked"),
            "reportMatches": with_draft["link"].get("reportMatches"),
            "refusedApprovalWithoutDraft": "approval_requires_verified_draft",
            "refusedApprovalWithoutPacket": missing["error"],
            "refusedApprovalWithDraft": approval_blocked, "saved": saved}


def verify_samples(api, archive_path, packet_dir):
    require(packet_dir.is_dir() and not any(packet_dir.iterdir()), "Use an empty local packet directory")
    cases_by_id = {case["txId"]: case for case in CASES.values()}
    results = {}
    with ZipFile(archive_path) as archive:
        for item in archive.infolist():
            name = PurePosixPath(item.filename)
            if name.suffix != ".json":
                continue
            require(0 < item.file_size <= 1_000_000, f"{name.name}: invalid packet size")
            raw = archive.read(item)
            digest = sha256(raw).hexdigest()
            require(name.stem == digest and digest not in results, f"{name.name}: invalid or duplicate packet ID")
            target = json.loads(raw)["identity"]["targetTxId"]
            destination = packet_dir / name.name
            with destination.open("xb") as stream:
                stream.write(raw)
            try:
                results[digest] = verify_case(api, digest[:8], cases_by_id[target], digest)
                print(f"Verified {digest[:8]}", flush=True)
            finally:
                destination.unlink()
    require(bool(results), "Sample ZIP does not contain packets")
    return results


def restore(api, previous):
    result = {}
    for name, case in previous["cases"].items():
        for label, row in case["saved"].items():
            opened = api.call("history/open", {"historyId": row["historyId"]})
            checked = api.call("history/verify", {"historyId": row["historyId"]})
            require(checked["history"]["integrity"]["valid"] is True, f"{name}/{label}: integrity")
            require(opened["agentPacket"]["packetSha256"] == case["packetSha256"], f"{name}/{label}: packet id")
            require(opened["agentPacket"]["link"] == row["link"], f"{name}/{label}: link")
            require(opened["history"]["humanReview"]["decision"] == row["decision"], f"{name}/{label}: decision")
            require(opened["history"]["humanReview"].get("disposition") == row.get("disposition"), f"{name}/{label}: disposition")
            result[f"{name}/{label}"] = True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("verify", "restore"))
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--sample-zip", type=Path)
    parser.add_argument("--packet-dir", type=Path)
    args = parser.parse_args()
    api = Api(args.base_url)
    if args.mode == "verify":
        if bool(args.sample_zip) != bool(args.packet_dir):
            parser.error("--sample-zip and --packet-dir must be used together")
        cases = (verify_samples(api, args.sample_zip, args.packet_dir) if args.sample_zip
                 else {name: verify_case(api, name, case) for name, case in CASES.items()})
        out = {"passed": True, "cases": cases}
    else:
        if not args.previous:
            parser.error("restore needs --previous")
        out = {"passed": True, "restored": restore(api, json.loads(args.previous.read_text(encoding="utf-8")))}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
