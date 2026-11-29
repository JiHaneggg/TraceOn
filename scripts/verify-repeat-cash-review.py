"""Prepare and verify the isolated synthetic repeat-deposit review demo."""
import argparse
import hashlib
import ipaddress
import json
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

POSITIVE = "TX-910000004"
FACT = "signal.repeatCashDeposit.transactionCount"
FORMAT = "Cash Deposit"
TARGET_TIME = "2023-04-08T12:00:00"
WINDOW_START = "2023-04-01T12:00:00"
EVIDENCE = ["TX-910000001", "TX-910000002", "TX-910000003", POSITIVE]
NEGATIVES = {
    "twoPrior": "TX-910010004",
    "reverseDirection": "TX-910020004",
    "sameTimestamp": "TX-910030004",
    "outsideWindow": "TX-910040004",
    "otherPaymentFormat": "TX-910050004",
}


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_json(path, value):
    with path.open("x", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write("\n")


def fixture_rows():
    rows = []

    def transaction(case, number, stamp, *, reverse=False, payment=FORMAT):
        sender, recipient = f"910:DEMO{case}A", f"910:DEMO{case}B"
        if reverse:
            sender, recipient = recipient, sender
        rows.append({"txId": f"TX-{910000000 + case * 10000 + number:09}", "time": stamp,
                     "sender": sender, "recipient": recipient, "format": payment, "amount": f"{number + 100}.25"})

    for case in range(1 + len(NEGATIVES)):
        transaction(case, 2, "2023-04-06T09:00:00")
        transaction(case, 3, "2023-04-07T10:00:00")
        transaction(case, 4, TARGET_TIME)
    transaction(0, 1, WINDOW_START)
    for i in range(52):
        stamp = datetime.fromisoformat("2023-04-08T10:00:00") + timedelta(minutes=i)
        transaction(0, 200 + i, stamp.isoformat(timespec="seconds"), payment="ACH")
    transaction(2, 1, "2023-04-05T08:00:00", reverse=True)
    transaction(3, 1, TARGET_TIME)
    transaction(4, 1, "2023-04-01T11:59:59")
    transaction(5, 1, "2023-04-05T08:00:00", payment="Cash")
    return rows


def prepare(folder):
    folder.mkdir(parents=True, exist_ok=False)
    cases = [POSITIVE, *NEGATIVES.values()]
    rows = fixture_rows()
    source_hash = hashlib.sha256(canonical(rows).encode()).hexdigest()
    accounts = sorted({row[key] for row in rows for key in ("sender", "recipient")})
    entries = "[" + ",".join("{" + ",".join(f"{key}:{json.dumps(value)}" for key, value in row.items()) + "}" for row in rows) + "]"
    statements = [
        "CREATE CONSTRAINT account_key IF NOT EXISTS FOR (a:Account) REQUIRE a.accountKey IS UNIQUE;",
        "CREATE CONSTRAINT transfer_id IF NOT EXISTS FOR ()-[t:TRANSFER]-() REQUIRE t.txId IS UNIQUE;",
        f"UNWIND {json.dumps(accounts)} AS account MERGE (:Account {{accountKey:account}});",
        f"UNWIND {entries} AS row\n"
        "MATCH (s:Account {accountKey:row.sender}),(d:Account {accountKey:row.recipient})\n"
        "MERGE (s)-[t:TRANSFER {txId:row.txId}]->(d)\n"
        "SET t.timestamp=localdatetime(row.time),t.paymentFormat=row.format,\n"
        "t.amountPaidExact=row.amount,t.amountReceivedExact=row.amount,\n"
        "t.paymentCurrency='US Dollar',t.receivingCurrency='US Dollar';",
        f"MERGE (m:TraceOnDataset {{name:'repeat-cash-demo',sha256:'{source_hash}'}});",
    ]
    (folder / "seed.cypher").write_text("\n\n".join(statements) + "\n", encoding="utf-8")
    write_json(folder / "manifest.json", {"targets": cases})
    write_json(folder / "expected.json", {"sourceSha256": source_hash, "targets": cases,
                                         "evidenceTxIds": EVIDENCE, "boundaryCases": NEGATIVES})
    print(f"Prepared {len(rows)} synthetic transactions in {len(cases)} cases.")


class DemoApi:
    def __init__(self, base):
        parts = urlsplit(base)
        if (parts.scheme != "http" or not parts.hostname or not ipaddress.ip_address(parts.hostname).is_loopback
                or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
            raise ValueError("Provide a loopback HTTP address for the isolated demo")
        self.base = base.rstrip("/")

    def call(self, path, *, query=None, body=None, status=200):
        suffix = "?" + urlencode(query) if query else ""
        request = Request(self.base + "/api/" + path + suffix,
                          json.dumps(body).encode() if body is not None else None,
                          {"Content-Type": "application/json"} if body is not None else {})
        try:
            with urlopen(request, timeout=80) as response:
                result = json.load(response)
                assert response.status == status, (path, response.status, status)
                return result
        except HTTPError as error:
            result = json.load(error)
            if error.code != status:
                raise AssertionError((path, error.code, result)) from error
            return result

    def graph(self, tx_id, days=7):
        return self.call("graph", query={"txId": tx_id, "windowDays": days, "hops": 2})


def verify_archives(api, result):
    readable = {}
    for decision, history_id in result["historyIds"].items():
        query = {"historyId": history_id}
        opened = api.call("history/open", query=query)
        checked = api.call("history/verify", query=query)
        record, review, graph = opened["history"], opened["review"], opened["payload"]["graph"]
        assert checked["history"] == record and record["integrity"]["valid"] is True
        assert record["humanReview"] == result["decisions"][decision]
        assert record["reportId"] == result["reportId"] and graph["targetTxId"] == POSITIVE
        assert graph["meta"]["repeatCashDeposit"]["evidenceTxIds"] == EVIDENCE
        assert review["judge"]["decisionStatus"] == result["judgeStatus"]
        assert "reviewSnapshotId" not in opened["payload"]
        fact = api.call("history/fact", query={**query, "factId": FACT})
        assert fact["fact"]["value"] == 4 and [edge["txId"] for edge in fact["transactions"]] == EVIDENCE
        citation = api.call("history/citation", query={**query, "chunkId": result["citationId"]})
        assert citation["sourceVerification"]["status"] == "snapshot_checked"
        readable[decision] = True
    return readable


def verify_graph(api, targets):
    health = api.call("health")
    assert health["database"] == "connected"
    cases = api.call("cases")
    assert [row["txId"] for row in cases["items"]] == targets
    graph_payload = api.graph(POSITIVE)
    graph = graph_payload["graph"]
    assert graph["meta"]["truncated"] is True and graph["windowStart"] == WINDOW_START
    signal = graph["meta"]["repeatCashDeposit"]
    assert signal["transactionCount"] == 4 and signal["windowDays"] == 7
    assert signal["evidenceTxIds"] == EVIDENCE and graph_payload["highlightTxIds"] == EVIDENCE
    assert not graph_payload["ruleResult"]["flagged"]
    by_id = {edge["txId"]: edge for edge in graph["edges"]}
    assert all(by_id[key]["paymentFormat"] == FORMAT for key in EVIDENCE)
    assert by_id[EVIDENCE[0]]["timestamp"] == WINDOW_START
    for key in NEGATIVES.values():
        assert "repeatCashDeposit" not in api.graph(key)["graph"]["meta"], key
    for days in (1, 3):
        assert "repeatCashDeposit" not in api.graph(POSITIVE, days)["graph"]["meta"]
    return graph_payload


def verify_review(api, judge_mode, graph_payload):
    signal = graph_payload["graph"]["meta"]["repeatCashDeposit"]
    snapshot = graph_payload["reviewSnapshotId"]
    draft = api.call("review/prepare", body={"snapshotId": snapshot, "findingIndex": None})
    review_id = draft["reviewId"]
    assert draft["focus"]["evidenceTxIds"] == EVIDENCE and draft["context"]["repeatCashDeposit"] == signal
    assert draft["verification"]["valid"] and draft["verification"]["checks"]["sourceSnapshots"]["valid"]
    assert any(row["observationId"] == "repeat_cash_deposit" for row in draft["report"]["observations"])
    fact = api.call("review/fact", body={"reviewId": review_id, "factId": FACT})
    assert fact["fact"]["value"] == 4 and fact["fact"]["evidenceTxIds"] == EVIDENCE
    assert [row["txId"] for row in fact["transactions"]] == EVIDENCE
    chunk = draft["report"]["citations"][0]["chunkId"]
    citation = api.call("review/citation", query={"reviewId": review_id, "chunkId": chunk})
    assert citation["sourceVerification"]["status"] == "snapshot_checked"

    judged = api.call("review/judge", body={"reviewId": review_id})
    judge = judged["judge"]
    assert judged["judgeState"] == "finished"
    if judge_mode == "no-model":
        assert judge["decisionStatus"] == "not_judged" and judge["modelCallAttempts"] == 0
    else:
        assert judge["decisionStatus"] in {"passed", "held", "rejected"} and judge["modelCallAttempts"] > 0
    assert judge["humanReviewRequired"] is True and judge["readyForSubmission"] is False

    save = {"snapshotId": snapshot, "reviewId": review_id}
    api.call("history/save", body={**save, "reviewId": None,
                                  "humanReview": {"decision": "approved", "note": "시연 검토"}}, status=400)
    api.call("history/save", body={**save, "humanReview": {"decision": "approved", "note": " "}}, status=400)
    decisions = {"approved": {"decision": "approved", "note": "거래와 인용을 확인했습니다."},
                 "revision_requested": {"decision": "revision_requested", "note": "거래 목적 확인 항목을 보완해 주세요."},
                 "rejected": {"decision": "rejected", "note": "추가 근거 확인 후 다시 검토합니다."}}
    history = {}
    for decision, value in decisions.items():
        body = {**save, "humanReview": value}
        saved = api.call("history/save", body=body)
        assert saved["history"]["humanReview"] == value
        history[decision] = saved["history"]["historyId"]
        again = api.call("history/save", body=body)
        assert not again["created"] and again["history"]["historyId"] == history[decision]

    result = {"targetTxId": POSITIVE, "signalEvidenceTxIds": EVIDENCE, "thresholdCount": 4,
              "graphTruncated": True, "boundaryCasesChecked": list(NEGATIVES),
              "oneAndThreeDayScopesChecked": True, "draftVerified": True, "reportId": draft["report"]["reportId"],
              "citationId": chunk, "citationSnapshotChecked": True, "judgeMode": judge_mode,
              "judgeStatus": judge["decisionStatus"], "judgeAttempts": judge["modelCallAttempts"],
              "decisions": decisions, "historyIds": history}
    result["restored"] = verify_archives(api, result)
    return result


def verify(api, judge_mode):
    return verify_review(api, judge_mode, verify_graph(api, [POSITIVE, *NEGATIVES.values()]))


def expand(api, before):
    snapshot = before["reviewSnapshotId"]
    old_review = api.call("review/prepare", body={"snapshotId": snapshot, "findingIndex": None})
    account = before["target"]["fromAccountKey"]
    assert any(row["accountKey"] == account and row["canExpand"] for row in before["accountExpansion"]["candidates"])
    after = api.call("graph/expand", body={"snapshotId": snapshot, "accountKey": account})
    old, new = before["graph"], after["graph"]
    assert all(old[key] == new[key] for key in ("targetTxId", "asOf", "windowStart"))
    assert old["meta"]["repeatCashDeposit"] == new["meta"]["repeatCashDeposit"]
    opened = {edge["txId"]: edge for edge in new["edges"]}
    assert len(old["edges"]) < len(opened) and all(opened[edge["txId"]] == edge for edge in old["edges"])
    assert api.call("review/verify", body={"reviewId": old_review["reviewId"]}, status=409)["error"] == "snapshot_expired"
    new_review = api.call("review/prepare", body={"snapshotId": after["reviewSnapshotId"], "findingIndex": None})
    assert new_review["verification"]["valid"] and new_review["focus"]["evidenceTxIds"] == EVIDENCE
    assert new_review["report"]["contextId"] != old_review["report"]["contextId"]
    return after


def verify_expansion(api):
    before = api.graph(POSITIVE)
    after = expand(api, before)
    return {"targetTxId": POSITIVE, "initialTransactions": len(before["graph"]["edges"]),
            "expandedTransactions": len(after["graph"]["edges"]),
            "evidenceTxIds": EVIDENCE, "oldReviewInvalidated": True, "newReviewVerified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="phase", required=True)
    seed = subcommands.add_parser("prepare")
    seed.add_argument("--output-dir", required=True, type=Path)
    for phase in ("verify", "restore", "expand"):
        command = subcommands.add_parser(phase)
        command.add_argument("--base-url", required=True)
        command.add_argument("--output", required=True, type=Path)
        if phase == "verify":
            command.add_argument("--judge-mode", choices=("no-model", "live"), default="no-model")
        elif phase == "restore":
            command.add_argument("--previous", required=True, type=Path)
    args = parser.parse_args()
    if args.phase == "prepare":
        return prepare(args.output_dir)
    if args.output.exists():
        parser.error("Use a new output file to preserve the previous result")
    api = DemoApi(args.base_url)
    if args.phase == "verify":
        result = verify(api, args.judge_mode)
    elif args.phase == "restore":
        previous = json.loads(args.previous.read_bytes())
        result = {"targetTxId": previous["targetTxId"], "restored": verify_archives(api, previous)}
    else:
        result = verify_expansion(api)
    write_json(args.output, result)
    print(canonical(result))


if __name__ == "__main__":
    main()
