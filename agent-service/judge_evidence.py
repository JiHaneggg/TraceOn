"""Checklist and typology hypothesis as Judge items, on top of the rag-service Judge input.

rag-service keeps its input builder, prompt, schema and verdict rules; this module only adds
items, the recomputed facts and transactions behind them, and the hypothesis's document
passages. One model call still covers the draft and the section. Checklist items that are
not applicable or unconfirmed are not judged.
"""
from __future__ import annotations

from agent_judge import review_item, summarize_judgments
from evidence_lookup import EvidenceError
from investigation_section import fact_label

FACT_TRANSACTIONS = 12   # transactions shown per fact, out of those the fact recorded
PREFIXES = ("investigation:", "typology:")
NOTE = ("investigation은 조사 에이전트의 체크리스트와 유형 가설이다. inv., profile., alert.로 시작하는 사실의 값과 근거 거래는 "
        "같은 그래프와 도구 호출 기록으로 코드가 다시 계산해 일치를 확인했다. 사실마다 거래는 최대 12건만 싣고, 사실에 기록된 "
        "거래 수를 evidenceTxCount에 적었다. evidenceTxCountIsMinimum이 true인 사실은 기록 상한에 걸려 실제 거래가 그보다 많다. "
        "거래 수의 차이를 값의 모순으로 보지 않는다. investigation:과 typology: 항목은 그 항목의 factIds와 chunkIds를 근거로 검토하고, "
        "insufficient가 아닌 판정에는 그 항목 자신의 factIds를, typology: 항목은 자신의 chunkIds도 인용한다. "
        "조회 범위에서 확인되지 않았다는 문장은 조회 범위 안의 사실로만 검토하고 범위 밖의 부재를 요구하지 않는다.")
# What own_evidence_downgrades enforces, said to the model on the item itself: the shared claim_support
# question allows facts, paths or passages, so without this a model may support a hypothesis with
# some other document, and the code then counts that item as insufficient.
OWN_FACTS = (" supported나 contradicted로 판정하면 이 항목의 factIds 중 하나 이상을 인용한다. "
             "이 항목의 사실로 판단할 수 없으면 다른 사실로 대신하지 말고 insufficient로 답한다.")
OWN_DOCUMENTS = (" supported나 contradicted로 판정하면 이 항목의 factIds 중 하나 이상과 이 항목의 chunkIds 중 하나 이상을 "
                 "함께 인용한다. 이 항목의 문서가 가설을 뒷받침하지 않으면 다른 문서로 대신하지 말고 insufficient로 답한다.")


SOURCE_NOTE = ("sources에서 sameSectionAs가 있는 항목은 그 chunkId 항목과 같은 원문 절이라 originalSection을 다시 싣지 않았다. "
               "그 항목의 originalSection을 원문으로 읽고, highlight는 그 절 안에서 이 chunk의 위치다.")


def share_sections(payload):
    """Each original section once. Chunks of one section carry the whole section (rag-service
    evidence_lookup), so a draft and a hypothesis that cite several of them repeated it: on the saved
    runs 46% of the section text sent to the Judge was a repeat. A later source of the same section
    keeps its own ID, document fields and highlight, and points at the first one for the text."""
    first, sources = {}, []
    for row in payload["sources"]:
        text = row.get("originalSection")
        if text is not None and text in first:
            row = {**{key: value for key, value in row.items() if key != "originalSection"},
                   "sameSectionAs": first[text]}
        elif text is not None:
            first[text] = row["chunkId"]
        sources.append(row)
    if all("sameSectionAs" not in row for row in sources):
        return payload
    return {**payload, "sources": sources, "sourceNote": SOURCE_NOTE}


def is_section_item(item_id):
    return item_id.startswith(PREFIXES)


def _section_item(item_id, text, rule):
    item = review_item(item_id, "claim_support", text)
    return {**item, "question": item["question"] + rule}


def section_items(section):
    """Judgements the models made: suspicious or benign checklist items and the hypothesis."""
    items = []
    for line in section["lines"]:
        if line["kind"] == "interpretation" and line["status"] in {"suspicious", "benign"}:
            items.append({**_section_item("investigation:" + line["itemId"], line["text"], OWN_FACTS),
                          "factIds": line["factIds"]})
        elif line["kind"] == "hypothesis":
            items.append({**_section_item("typology:" + line["choice"], line["text"], OWN_DOCUMENTS),
                          "factIds": line["factIds"], "chunkIds": line["chunkIds"]})
    return items


def extend_judge_input(payload, section, citations, edges):
    """Raises when an ID would be ambiguous or a hypothesis passage has no checked original."""
    items = section_items(section)
    if not items:
        return payload
    edges = {edge["txId"]: edge for edge in [*edges, *section["expandedTransactions"]]}
    wanted = {fact for item in items for fact in item["factIds"]}
    rows = [row for row in section["evidence"] if row["factId"] in wanted]
    if wanted & {row["factId"] for row in payload["facts"]}:
        raise ValueError("Investigation fact IDs must not collide with report fact IDs")
    shown = list(dict.fromkeys(tx for row in rows for tx in row["evidenceTxIds"][:FACT_TRANSACTIONS]))
    present = {tx["txId"] for tx in payload["transactions"]}
    sources = {row["chunkId"]: row for row in payload["sources"]}
    for resolved in citations:
        citation = resolved["citation"]
        if resolved["sourceVerification"]["status"] != "snapshot_checked":
            raise EvidenceError(409, "source_snapshot_unverified", "Original citation snapshots are required before Judge")
        sources.setdefault(citation["chunkId"], {
            **{key: citation[key] for key in ("chunkId", "documentId", "title", "jurisdiction", "sourceKind",
                                              "sourceSha256")},
            "originalSection": resolved["section"]["text"], "highlight": resolved["section"]["highlight"]})
    return {**payload,
            "items": payload["items"] + items,
            "facts": payload["facts"] + [
                {"factId": row["factId"], "meaning": fact_label(row["factId"]), "value": row["value"],
                 "evidenceTxIds": row["evidenceTxIds"][:FACT_TRANSACTIONS],
                 "evidenceTxCount": len(row["evidenceTxIds"]),
                 **({"evidenceTxCountIsMinimum": True} if row.get("evidenceTruncated") else {})} for row in rows],
            "transactions": payload["transactions"] + [edges[tx] for tx in shown if tx not in present],
            "sources": list(sources.values()),
            "investigation": {"note": NOTE, "section": section["markdown"], "sectionSha256": section["sectionSha256"]}}


# Fixed sentences for the one retry after a rejected Judge answer (rag-service agent_judge.decide codes).
RETRY_HINTS = {
    "incomplete_judgment_coverage": "입력의 모든 itemId를 한 번씩, 빠짐없이 판정한다.",
    "unknown_or_duplicate_item_id": "입력에 있는 itemId만 한 번씩 쓴다.",
    "unknown_evidence_id": "factIds와 chunkIds에는 입력의 facts와 sources에 있는 ID만 쓴다.",
    "duplicate_evidence_id": "같은 ID를 한 항목에 두 번 인용하지 않는다.",
    "missing_evidence_reference": "insufficient가 아닌 판정에는 근거 ID를 하나 이상 인용한다. 인용할 근거가 없으면 insufficient로 답한다.",
    "missing_document_reference": "문서 근거 항목을 insufficient가 아니라고 판정하면 chunkId를 인용한다. 없으면 insufficient로 답한다.",
    "invalid_reason": "reason은 비어 있지 않은 1,500자 이하의 문장이다.",
}


def own_evidence_downgrades(payload, answer):
    """A verdict on a section item must rest on that item's own evidence, not on some other ID.

    One that does not is not thrown away with the whole answer (the draft's verdicts are still good):
    that item alone counts as insufficient, and the model's verdict and the failed check are kept
    beside it. Run after agent_judge.decide accepted the answer. Returns (answer to decide on,
    {itemId: {"modelVerdict", "codeCheck"}}).
    """
    own = {item["itemId"]: item for item in payload["items"] if is_section_item(item["itemId"])}
    rows, downgraded = [], {}
    for row in answer["items"]:
        item, code = own.get(row["itemId"]), None
        if item is not None and row["verdict"] != "insufficient":
            if not set(row["factIds"]) & set(item["factIds"]):
                code = "section_fact_not_cited"
            elif item.get("chunkIds") and not set(row["chunkIds"]) & set(item["chunkIds"]):
                code = "hypothesis_document_not_cited"
        if code:
            downgraded[row["itemId"]] = {"modelVerdict": row["verdict"], "codeCheck": code}
            row = {**row, "verdict": "insufficient"}
        rows.append(row)
    return {**answer, "items": rows}, downgraded


def part_verdicts(items):
    """Status of the draft's own items and of the investigation section, kept apart."""
    parts = {"draft": [row for row in items if not is_section_item(row["itemId"])],
             "investigation": [row for row in items if is_section_item(row["itemId"])]}
    return {name: {key: value for key, value in summarize_judgments(rows).items() if key != "items"}
            for name, rows in parts.items() if rows}


def with_transactions(items, payload, section):
    """Transaction IDs behind each judged item: all that the facts recorded, not only the shown sample."""
    facts = {row["factId"]: row["evidenceTxIds"] for row in payload["facts"]}
    facts.update({row["factId"]: row["evidenceTxIds"] for row in section["evidence"]})
    return [{**item, "evidenceTxIds": sorted({tx for fact in item["factIds"] for tx in facts[fact]})}
            for item in items]
