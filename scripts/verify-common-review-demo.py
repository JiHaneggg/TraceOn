"""Pin and check the two shared synthetic demo cases in one local Spring and Neo4j runtime."""
import argparse
import csv
from io import StringIO
import json
from pathlib import Path
import runpy
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / path) for path in ("data-pipeline", "rag-service")]
from corpus import canonical, digest
from evidence_lookup import EvidenceRepository
from graph_contract import EDGE_FIELDS, MemoryGraph, public_edge, read_transactions
from graph_diagnostics import fingerprint, uncapped_reference
from retrieval import Index


TEAM = runpy.run_path(str(ROOT / "scripts/verify-team-integration.py"))
REPEAT = runpy.run_path(str(ROOT / "scripts/verify-repeat-cash-review.py"))
LOCK = json.loads((ROOT / "docs/common-review-demo-lock.json").read_text(encoding="utf-8"))
require = TEAM["require"]


def check_file(path, checksum):
    content = path.read_bytes()
    require(digest(content) == checksum, f"Unexpected revision of {path.name}")
    return content


def check_targets(targets):
    require(digest(canonical(targets)) == LOCK["targetsSha256"], "Unexpected shared demo case list")


def check_corpus(root):
    expected = LOCK["rag"]
    index = Index(root / "index.json")
    require(index.corpus_hash == expected["activeCorpusSha256"], "Unexpected active RAG corpus")
    require((len(index.documents), len(index.chunks)) ==
            (expected["activeDocuments"], expected["activeChunks"]), "RAG corpus counts differ")
    repo = EvidenceRepository(index)
    counts = {}
    for version in (index.corpus_hash, expected["previousCorpusSha256"]):
        pinned = repo.index_for(version)
        require(pinned.corpus_hash == version, "Wrong archived corpus resolved")
        for row in pinned.chunks:
            result = repo.citation(row["chunkId"], version)
            require(result["corpusSha256"] == version
                    and result["sourceVerification"]["status"] == "snapshot_checked",
                    "RAG source does not match the pinned snapshot")
        counts[version] = len(pinned.chunks)
    return counts


def prepare(cycle_dir, corpus_dir, output):
    cycle, repeat = LOCK["cycle"], LOCK["repeatCash"]
    csv_path = cycle_dir / "transactions.csv"
    check_file(csv_path, cycle["transactionsCsvSha256"])
    targets = json.loads(check_file(cycle_dir / "manifest.json", cycle["manifestSha256"]))["targets"]
    scores = check_file(cycle_dir / "demo-scores.json", cycle["demoScoresSha256"])
    original = list(map(public_edge, read_transactions(csv_path)))
    require(len(original) == cycle["transactions"] and fingerprint(original) == cycle["publicFieldsSha256"],
            "Original cycle dataset changed")

    fixture = REPEAT["fixture_rows"]()
    require(len(fixture) == repeat["transactions"] and digest(canonical(fixture)) == repeat["fixtureSha256"],
            "Repeat cash fixture changed")
    synthetic = [{"txId": row["txId"], "timestamp": row["time"],
                  "fromAccountKey": row["sender"], "toAccountKey": row["recipient"],
                  "amountPaid": row["amount"], "amountReceived": row["amount"],
                  "paymentCurrency": "US Dollar", "receivingCurrency": "US Dollar",
                  "paymentFormat": row["format"]} for row in fixture]
    endpoints = ("fromAccountKey", "toAccountKey")
    require({row[key] for row in original for key in endpoints}.isdisjoint(
        row[key] for row in synthetic for key in endpoints), "The fixture connects to an original account")
    rows = original + synthetic
    tx_ids = {row["txId"] for row in rows}
    targets += [repeat["targetTxId"], *REPEAT["NEGATIVES"].values()]
    check_targets(targets)
    require(len(tx_ids) == len(rows) == LOCK["datasetTransactions"] and set(targets) <= tx_ids,
            "The shared dataset has duplicate or missing transactions")
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=EDGE_FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    combined = stream.getvalue().encode("utf-8")
    require(digest(combined) == LOCK["datasetSha256"], "Unrecognized combined dataset")
    versions = check_corpus(corpus_dir)

    output.mkdir(parents=True, exist_ok=False)
    (output / "transactions.csv").write_bytes(combined)
    (output / "demo-scores.json").write_bytes(scores)
    REPEAT["write_json"](output / "manifest.json", {"targets": targets})
    return {"datasetSha256": LOCK["datasetSha256"], "transactions": len(rows),
            "targets": len(targets), "sourceSnapshotsByCorpus": versions}


def review_identity(call, expanded, review):
    graph = expanded["graph"]
    context, report = review["context"], review["report"]
    sha = TEAM["graph_hash"](graph)
    target = graph["targetTxId"]
    require(target == context["targetTxId"] == review["source"]["targetTxId"]
            and f"- 대상 거래: {target}" in report["markdown"].splitlines(),
            "Graph, context and draft reference different transactions")
    require(sha == context["graphSha256"] == report["graphSha256"]
            and context["contextId"] == report["contextId"], "Draft graph or context changed")
    require(context["corpusSha256"] == report["corpusSha256"] == LOCK["rag"]["activeCorpusSha256"],
            "Draft references a different corpus")
    rows = {row["txId"]: row for row in graph["edges"]}
    facts, citations = TEAM["live_evidence"](call, review, rows, target=target)
    require(all(row["corpusSha256"] == context["corpusSha256"] for row in citations.values()),
            "Citation references a different corpus")
    proof = {"targetTxId": target, "graphSha256": sha, "corpusSha256": context["corpusSha256"],
             "reportId": report["reportId"], "factIds": list(facts), "citations": {
                 chunk: row["sourceVerification"]["sourceSha256"] for chunk, row in citations.items()}}
    return proof, facts, citations, rows


def verify(dataset_dir, base_url):
    csv_path = dataset_dir / "transactions.csv"
    check_file(csv_path, LOCK["datasetSha256"])
    check_file(dataset_dir / "demo-scores.json", LOCK["cycle"]["demoScoresSha256"])
    source = MemoryGraph(read_transactions(csv_path))
    targets = json.loads((dataset_dir / "manifest.json").read_bytes())["targets"]
    check_targets(targets)
    target = LOCK["cycle"]["targetTxId"]
    expected = source.subgraph(target, hops=LOCK["lookup"]["hops"], window_days=LOCK["lookup"]["windowDays"])
    expected_expanded = uncapped_reference(expected, source.transactions)
    call = TEAM["client"](base_url)
    api = REPEAT["DemoApi"](base_url)
    cycle_run, archive = TEAM["run"](call, "archive", expected, expected_expanded)
    saved, cycle_expanded, cycle_review, *_ = archive
    cycle_proof, _, _, _ = review_identity(call, cycle_expanded, cycle_review)
    cycle_proof.update(cycle_run, historyId=saved["historyId"])

    repeat_initial = REPEAT["verify_graph"](api, targets)
    repeat_expanded = REPEAT["expand"](api, repeat_initial)
    repeat_report = REPEAT["verify_review"](api, "no-model", repeat_expanded)
    repeat_snapshot_id = repeat_expanded["reviewSnapshotId"]
    repeat_review = api.call("review/prepare", body={"snapshotId": repeat_snapshot_id, "findingIndex": None})
    repeat_proof, facts, citations, rows = review_identity(call, repeat_expanded, repeat_review)
    require(all(row == source.transactions[tx_id] for tx_id, row in rows.items()),
            "Repeat cash graph differs from the fixture transaction values")
    require(repeat_proof["reportId"] == repeat_report["reportId"], "Repeat cash draft changed after saving")
    for history_id in repeat_report["historyIds"].values():
        saved = call("/api/history/open", params={"historyId": history_id})["history"]
        TEAM["check_archive"](call, (saved, repeat_expanded, repeat_review, facts, citations, rows),
                              target=LOCK["repeatCash"]["targetTxId"])
    repeat_proof.update(repeat_report, initialTransactions=len(repeat_initial["graph"]["edges"]),
                        expandedTransactions=len(rows))
    for branch, proof, payload in (("cycle", cycle_proof, cycle_expanded),
                                   ("repeatCash", repeat_proof, repeat_expanded)):
        require([proof["initialTransactions"], proof["expandedTransactions"]] == LOCK[branch]["graphTransactions"],
                f"{branch} graph expansion counts differ")
        require(payload["accountExpansion"]["datasetSha256"] == LOCK["datasetSha256"],
                "Neo4j is using another dataset version")
    return {"passed": True, "datasetSha256": LOCK["datasetSha256"], "caseCount": len(targets),
            "cycle": cycle_proof, "repeatCash": repeat_proof}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="phase", required=True)
    build = commands.add_parser("prepare")
    build.add_argument("--cycle-dir", type=Path, required=True)
    build.add_argument("--corpus-dir", type=Path, default=ROOT / "data/rag")
    build.add_argument("--output-dir", type=Path, required=True)
    check = commands.add_parser("verify")
    check.add_argument("--dataset-dir", type=Path, required=True)
    check.add_argument("--base-url", required=True)
    check.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.phase == "prepare":
        result = prepare(args.cycle_dir, args.corpus_dir, args.output_dir)
    else:
        if args.output.exists():
            parser.error("Choose a new output file to preserve the previous result")
        result = verify(args.dataset_dir, args.base_url)
        REPEAT["write_json"](args.output, result)
    print(canonical(result))


if __name__ == "__main__":
    main()
