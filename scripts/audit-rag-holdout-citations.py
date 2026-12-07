"""Verify frozen search citations and template reports against saved source snapshots."""
import argparse
import json
from pathlib import Path
import sys


def fixture_graph():
    tx = {"txId": "EVAL-RAG-1", "timestamp": "2023-01-02T10:00:00", "fromAccountKey": "SYNTH-A",
          "toAccountKey": "SYNTH-B", "amountPaid": "1023.45", "amountReceived": "1023.45",
          "paymentCurrency": "KRW", "receivingCurrency": "KRW", "paymentFormat": "ACH"}
    return {"schemaVersion": "1.0", "targetTxId": tx["txId"], "asOf": tx["timestamp"],
            "windowStart": "2023-01-01T10:00:00",
            "nodes": [{"accountKey": tx[field]} for field in ("fromAccountKey", "toAccountKey")],
            "edges": [tx], "meta": {"truncated": False, "sourceGraphComplete": False}}


def run(args):
    run_dir = args.manifest.resolve().parent
    sys.path.insert(0, str(run_dir / "implementation" / "rag-service"))
    from evaluate_frozen import canonical, digest, verify_bundle, write_once
    from agent_tools import AgentTools
    from evidence_lookup import EvidenceError
    from retrieval import Index

    manifest = verify_bundle(args.manifest)
    result = json.loads((run_dir / "results.json").read_bytes())
    checksum = result.pop("resultSha256")
    if (checksum != digest(canonical(result)) or result["manifestSha256"] != manifest["manifestSha256"]
            or result["questionsSha256"] != manifest["questionsSha256"]):
        raise ValueError("Search results do not match the frozen run")

    index = Index(run_dir / "corpus.json")
    tools = AgentTools(index, raw_root=args.raw_root)
    graph = fixture_graph()
    checked = {}

    def source_slice(chunk_id):
        if chunk_id not in checked:
            try:
                resolved = tools.call("get_citation", {"chunkId": chunk_id, "corpusSha256": index.corpus_hash})
                section = resolved["section"]
                verified = resolved["sourceVerification"]["status"] == "snapshot_checked"
                highlight = section.get("highlight")
                excerpt = section["text"][highlight["start"]:highlight["end"]] if verified and highlight else ""
                okay = bool(excerpt) and excerpt == resolved["citation"]["text"]
                checked[chunk_id] = (excerpt if okay else None, "snapshot_checked" if okay else "unverified")
            except EvidenceError as exc:
                checked[chunk_id] = (None, exc.code)
        return checked[chunk_id]

    cases, all_search_ids, report_references = [], [], []
    for case in result["cases"]:
        search_ids = sorted({key for item in case["retrieved"] for key in
                             (item["chunkId"], *item["supportingChunkIds"])})
        all_search_ids.extend(search_ids)
        search_checks = {key: source_slice(key)[1] for key in search_ids}
        row = {"id": case["id"], "searchCitationChecks": search_checks}
        query = case["request"]["query"]
        # The report API accepts a query but has no search-scope filter parameters.
        if set(case["request"]) == {"query"}:
            payload = tools.call("prepare_review_report", {"graph": graph, "query": query, "mode": "template"})
            report = payload["report"]
            citations = []
            for ref in report["draft"]["citations"]:
                excerpt, status = source_slice(ref["chunkId"])
                valid = bool(ref["quote"]) and bool(excerpt and ref["quote"] in excerpt)
                citations.append({"chunkId": ref["chunkId"], "snapshotStatus": status, "exactQuote": valid})
                report_references.append(valid)
            row["report"] = {"id": report["reportId"], "valid": payload["verification"]["valid"],
                             "disposition": report["answerDisposition"]["status"], "citations": citations,
                             "errors": payload["verification"]["errors"]}
        cases.append(row)
    reports = [row["report"] for row in cases if "report" in row]
    unsupported = {row["id"] for row in result["cases"] if row["expected"] == "abstain"}
    unsupported_reports = [row["report"] for row in cases if "report" in row and row["id"] in unsupported]
    summary = {"searchReferences": len(all_search_ids), "uniqueSearchChunks": len(set(all_search_ids)),
               "searchReferencesMatched": sum(source_slice(key)[1] == "snapshot_checked" for key in all_search_ids),
               "templateReports": len(reports), "validTemplateReports": sum(row["valid"] for row in reports),
               "reportReferences": len(report_references), "reportQuotesMatched": sum(report_references),
               "unsupportedReports": len(unsupported_reports),
               "unsupportedReportsAbstained": sum(row["disposition"] == "abstained" for row in unsupported_reports),
               "modelCalls": 0}
    write_once(args.output, {"searchResultSha256": checksum, "corpusSha256": index.corpus_hash,
               "reportFixture": graph, "summary": summary, "cases": cases})
    print(json.dumps(summary))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("manifest", "raw-root", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    run(parser.parse_args())
