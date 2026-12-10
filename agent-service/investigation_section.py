"""The draft's "조사 결과" section: checklist and typology hypothesis with their evidence IDs.

The models already made the judgements (checklist statuses, typology choice); this module
only writes them down. Sentences are fixed text chosen by code, values are copied from
facts, and lines that state a fact, a judgement or the hypothesis carry the fact and
document IDs they rest on (notices, open questions and steps whose facts nobody cited have
none), so no model text enters the draft and no LLM call is spent. The rag-service draft is
left untouched; the section sits next to it.

verify_section trusts nothing from the run: facts are recomputed by evidence_replay, the
document quotes are looked up again in the pinned corpus, and the lines are composed again
and compared.
"""
from __future__ import annotations

import _paths  # noqa: F401
from corpus import canonical, digest
from evidence_lookup import EvidenceError
from evidence_replay import ReplayError, replay
from investigator import CHECKLIST, cited_facts, contradiction, fact_scope, focus_accounts

SECTION_VERSION = "1.0"
MAX_QUOTE = 200
HEADINGS = (("trigger", "알림 사유"), ("path", "조사 경로"), ("facts", "확인한 사실"),
            ("interpretation", "해석"), ("hypothesis", "유형 가설"), ("review", "사람이 확인할 것"),
            ("notice", "안내"))
ITEM_LABELS = {"onward_flow": "자금 이동", "source_pattern": "자금 출처", "circularity": "순환",
               "counterparty_role": "상대 계좌 역할", "amount_pattern": "금액 형태", "repeat_cash": "현금 거래 반복"}
NOT_APPLICABLE = "이 알림과 관련이 없는 항목으로 판단했습니다."
INTERPRETATIONS = {
    "onward_flow": {
        "suspicious": "받은 돈의 대부분이 짧은 시간 안에 다른 계좌로 이어졌습니다. 경유 계좌일 가능성을 확인해야 합니다.",
        "benign": "받은 돈의 대부분이 곧바로 다른 계좌로 이어진 흐름은 조회 범위에서 확인되지 않았습니다."},
    "source_pattern": {
        "suspicious": "여러 계좌에서 짧은 기간에 돈이 모이거나, 받은 돈이 여러 계좌로 나뉘어 나갔습니다.",
        "benign": "여러 출처에서 돈이 모이거나 여러 계좌로 나뉘는 흐름은 조회 범위에서 두드러지지 않았습니다."},
    "circularity": {
        "suspicious": "돈이 원래 계좌로 되돌아오는 시간 순서 경로가 있습니다. 같은 원금의 이동인지는 확인되지 않았습니다.",
        "benign": "조회 범위 안에서 원래 계좌로 되돌아오는 경로는 확인되지 않았습니다."},
    "counterparty_role": {
        "suspicious": "주요 상대 계좌도 받은 돈을 빠르게 넘기는 흐름을 보였습니다.",
        "benign": "주요 상대 계좌에서 받은 돈을 빠르게 넘기는 흐름은 조회 범위에서 확인되지 않았습니다."},
    "amount_pattern": {
        "suspicious": "여러 상대에 걸쳐 비슷한 금액이 반복되거나 보고 기준 바로 아래 금액이 있습니다.",
        "benign": "여러 상대에 걸친 반복 금액이나 보고 기준 바로 아래 금액은 조회 범위에서 두드러지지 않았습니다."},
    "repeat_cash": {
        "suspicious": "알림 계좌에서 현금 거래가 짧은 기간에 반복됐습니다. 현금의 출처와 거래 목적은 자료에 없어 확인해야 합니다.",
        "benign": "알림 계좌에서 현금 거래가 반복되는 흐름은 조회 범위에서 확인되지 않았습니다."},
}
TYPOLOGY_LABELS = {"cycle": "순환", "fan_in": "집금", "fan_out": "분산", "repeat_cash": "반복 현금 입금",
                   "other": "그 밖의 유형"}
TOOL_LABELS = {"trace_funds": "자금 추적", "find_cycles": "순환 경로 탐색", "account_profile": "계좌 프로필 조회",
               "expand_account": "계좌 거래 추가 조회"}
REFUSALS = {"repeated_call": "같은 조회의 반복이라 실행하지 않음", "hop_limit": "조회 단계 상한으로 실행하지 않음",
            "edge_limit": "거래 수 상한으로 실행하지 않음", "unknown_account": "조회 범위에 없는 계좌라 실행하지 않음"}
LOOP_NOTES = {
    "no_suspicion_requires_review": "조사에서 의심 신호를 찾지 못했습니다. 정상으로 확정할 고객·거래 목적·업종 정보가 없어 사람 검토로 남겼습니다.",
    "checklist_mixed": "의심 항목과 정상 항목이 섞여 있어 조사 결과만으로 정리하지 못했습니다.",
    "checklist_incomplete": "확인하지 못한 항목이 남은 채 조사가 끝났습니다.",
    "closure_not_confirmed": "정상으로 설명되는 항목이 많지만 조사가 혐의 없음으로 결론 내리지 않았습니다.",
    "closure_without_investigation": "추가 조회 없이 혐의 없음으로 판단해 사람 검토로 남겼습니다.",
    "repeated_tool_call": "같은 조회가 반복되어 조사를 멈췄습니다.",
    "unconfirmed_not_decreasing": "조회를 이어 가도 확인하지 못한 항목이 줄지 않아 조사를 멈췄습니다.",
    "llm_budget_exhausted": "모델 호출 예산이 끝나 조사를 멈췄습니다.",
    "deadline_exceeded": "시간 한도가 끝나 조사를 멈췄습니다.",
}
NO_CUSTOMER_DATA = "고객 정보, 거래 목적, 업종은 자료에 없어 확인하지 못했습니다."
TRUNCATED = "조회한 그래프가 상한에서 잘려 빠진 거래가 있을 수 있습니다."
UNFINISHED = "조사가 결론을 내기 전에 끝났습니다. 항목 상태는 마지막 단계 기준입니다."
NOTICE = "조사 결과는 검토를 돕는 자료이며 범죄나 보고 의무를 확정하지 않습니다."
# Wording no line of ours may contain, whoever composed or edited it. Document quotes are exempt.
FORBIDDEN = ("자금세탁이다", "자금세탁입니다", "자금세탁으로 확인", "범죄입니다", "범죄로 확인", "불법", "위법",
             "위반했", "위반입니다", "혐의가 확정", "보고 대상입니다", "보고해야 합니다", "신고해야 합니다")
FACT_LABELS = {
    "flow.inCount": "입금 건수", "flow.outCount": "출금 건수",
    "flow.inCounterparties": "입금 상대 계좌 수", "flow.outCounterparties": "출금 상대 계좌 수",
    "flow.inTotal": "입금 합계", "flow.outTotal": "출금 합계", "flow.inOutRatio": "입금 대비 출금 비율",
    "flow.topInCounterpartyShare": "최다 입금 상대의 비중", "flow.topOutCounterpartyShare": "최다 출금 상대의 비중",
    "timing.maxTxInBurstWindow": "짧은 구간의 최다 거래 수", "timing.activeSpanSeconds": "활동 기간(초)",
    "amounts.largestSimilarAmountGroup": "비슷한 금액의 최대 묶음 건수",
    "amounts.similarAmountCounterparties": "비슷한 금액의 상대 계좌 수",
    "amounts.justBelowThresholdCount": "보고 기준 바로 아래 금액 건수",
    "cash.inCount": "현금으로 받은 건수", "cash.outCount": "현금으로 보낸 건수",
    "cash.inTotal": "현금으로 받은 합계", "cash.outTotal": "현금으로 보낸 합계",
    "cash.largestSameCounterpartyGroup": "한 상대와의 최다 현금 거래 건수",
    "cash.sameCounterpartySpanSeconds": "그 현금 거래의 첫 건부터 마지막 건까지(초)",
    "forwarding.fastestForwardSeconds": "입금 후 가장 빠른 출금까지(초)",
    "forwarding.passThroughRatio": "짧은 구간의 입금 대비 출금 비율",
    "forwarding.passThroughDelaySeconds": "입금 후 첫 출금까지(초)",
    "forwarding.passThroughFound": "입금과 비슷한 금액이 곧 나간 통과 구간 여부",
    "flow.outsideCounterparties": "알림 계좌 밖 상대 계좌 수",
    "alertLink.sentToAlert": "알림 계좌로 보낸 거래 수", "alertLink.receivedFromAlert": "알림 계좌에서 받은 거래 수",
    "hop1Transactions": "1단계 거래 수", "hop1Counterparties": "1단계 상대 계좌 수", "hop1Total": "1단계 금액 합계",
    "hop2Transactions": "2단계 거래 수", "hop2Counterparties": "2단계 상대 계좌 수",
    "continuedShare": "다음 단계로 이어진 거래 비율", "inflowInWindow": "조회 구간 입금 합계",
    "forwardedShare": "조회 구간 입금 대비 송금 비율",
    "cycleCount": "이 계좌를 지나는 순환 경로 수","shortestCycleHops": "가장 짧은 순환의 단계 수",
    "shortestCycleSeconds": "가장 짧은 순환의 경과 시간(초)", "cycleSearchTruncated": "순환 탐색 상한 도달",
    "hints": "모양 힌트", "addedTransactions": "추가로 읽은 거래 수", "newCounterparties": "새로 나온 계좌 수",
    "ruleId": "탐지 룰", "score": "룰 점수", "counterpartyCount": "상대 계좌 수", "transactionCount": "근거 거래 수",
    "totalsByCurrency": "통화별 합계", "hops": "경로 단계 수", "firstTimestamp": "첫 거래 시각",
    "lastTimestamp": "마지막 거래 시각", "timestamp": "거래 시각", "fromAccountKey": "보내는 계좌",
    "toAccountKey": "받는 계좌", "amountPaid": "송금액", "paymentCurrency": "송금 통화",
    "amountReceived": "수취 금액", "receivingCurrency": "수취 통화", "paymentFormat": "거래 방식",
}
SUBJECTS = {"profile.sender": "보내는 계좌", "profile.receiver": "받는 계좌", "profile.account": "대상 계좌",
            "alert.target": "대상 거래", "alert.rule": "룰",
            "alert.signal.repeatCashDeposit": "보조 신호(반복 현금 입금)"}


def fact_label(fact_id):
    """Korean reading of a fact ID; the ID itself always travels with the line."""
    subject, rest = next(((label, fact_id[len(prefix) + 1:]) for prefix, label in SUBJECTS.items()
                          if fact_id.startswith(prefix + ".")), (None, None))
    if subject is None:
        head, name, rest = fact_id.split(".", 2)
        subject = f"탐지 {name}" if head == "alert" else f"조회 {name}"
    key, detail = rest, ""
    while key not in FACT_LABELS and "." in key:   # trailing currency names etc. stay visible
        key, _, tail = key.rpartition(".")
        detail = f"{tail}.{detail}" if detail else tail
    return f"{subject} · {FACT_LABELS.get(key, key)}" + (f" ({detail})" if detail else "")


def fact_text(row):
    count = f"{len(row['evidenceTxIds'])}건" + (" 이상" if row.get("evidenceTruncated") else "")
    return f"{fact_label(row['factId'])}: {row['value']} (근거 거래 {count})"


def final_checklist(state):
    decisions = (state.get("investigation") or {}).get("decisions", [])
    return decisions[-1]["checklist"] if decisions else []


def _quote(text):
    return text[:MAX_QUOTE].strip()


def compose(state, facts):
    """Every line of the section, from the run's judgements and the given facts."""
    context, gate = state["alertContext"], state.get("gate", {})
    investigation = state.get("investigation") or {"decisions": [], "toolCalls": []}
    checklist, typology, lines = final_checklist(state), state.get("typology"), []

    def add(section, name, kind, text, fact_ids=(), chunk_ids=(), **extra):
        lines.append({"lineId": f"{section}.{name}", "section": section, "kind": kind, "text": text,
                      "factIds": list(fact_ids), "chunkIds": list(chunk_ids), **extra})

    for finding in context["findings"]:
        add("trigger", finding["findingId"], "fact", f"{finding['ruleId']} 룰 탐지 ({finding['findingId']})",
            [f"alert.{finding['findingId']}.ruleId"])
    for signal in context.get("reviewSignals", []):
        add("trigger", signal["signalId"], "fact",
            f"보조 검토 신호: 직전 {signal['windowDays']}일 같은 방향의 현금 입금 {signal['transactionCount']}건(대상 포함). "
            "룰 탐지와 별개로 사람 검토에 올린 후보입니다.",
            [f"alert.signal.{signal['signalId']}.transactionCount"])

    cited = [row["factId"] for row in cited_facts(list(facts.values()), checklist, limit=None)]
    hypothesis_facts = typology["factIds"] if typology else []
    shown = list(dict.fromkeys(cited + hypothesis_facts))
    if investigation["decisions"]:
        for call in investigation["toolCalls"]:
            detail = ", ".join(str(value) for value in call["arguments"].values())
            outcome = (REFUSALS.get(call["refused"], "실행하지 않음") if call["refused"]
                       else f"사실 {len(call['factIds'])}개 확인")
            add("path", call["callId"], "fact",
                f"{call['callId']} {TOOL_LABELS[call['tool']]} ({detail}): {outcome}",
                [fact for fact in call["factIds"] if fact in shown])
        if not investigation["toolCalls"]:
            add("path", "none", "fact", "추가 조회 없이 알림 계좌의 프로필만 확인했습니다.")
    else:
        add("path", "skipped", "fact", f"조사 단계를 거치지 않았습니다 (게이트 판단: {gate.get('reasonCode')}).")
    for fact_id in shown:
        add("facts", fact_id, "fact", fact_text(facts[fact_id]), [fact_id])
    for row in sorted(checklist, key=lambda row: list(CHECKLIST).index(row["itemId"])):
        item, status = row["itemId"], row["status"]
        label = f"[{ITEM_LABELS[item]}] "
        if status == "unconfirmed":
            add("review", item, "check", label + "조사에서 확인하지 못했습니다.", row["factIds"], itemId=item, status=status)
        else:
            text = NOT_APPLICABLE if status == "not_applicable" else INTERPRETATIONS[item][status]
            add("interpretation", item, "interpretation", label + text, row["factIds"], itemId=item, status=status)
    if typology:
        sources = {row["chunkId"]: row for row in state["context"]["citations"]}
        add("hypothesis", typology["choice"], "hypothesis",
            f"검토 유형 가설: {TYPOLOGY_LABELS[typology['choice']]}({typology['choice']}). "
            "사실과 문서를 바탕으로 한 가설이며 사람이 확인해야 합니다.",
            typology["factIds"], typology["chunkIds"], choice=typology["choice"])
        for chunk in typology["chunkIds"]:
            add("hypothesis", chunk, "quote",
                f"{sources[chunk]['section']}: “{' '.join(_quote(sources[chunk]['text']).split())}”", (), [chunk])
    loop = (gate.get("loop") or {}).get("reasonCode")
    if loop in LOOP_NOTES:
        add("review", "loop", "check", LOOP_NOTES[loop])
    elif investigation["decisions"] and investigation["decisions"][-1]["action"]["type"] != "conclude":
        add("review", "unfinished", "check", UNFINISHED)
    if context["scope"].get("subgraphTruncated"):
        add("review", "truncated", "check", TRUNCATED)
    add("review", "customer", "check", NO_CUSTOMER_DATA)
    add("notice", "notice", "notice", NOTICE)
    order = [key for key, _ in HEADINGS]
    return sorted(lines, key=lambda line: order.index(line["section"]))


def render(lines):
    parts = ["## 조사 결과"]
    for key, heading in HEADINGS:
        rows = [line for line in lines if line["section"] == key]
        if rows:
            parts += ["", f"### {heading}", ""]
            for line in rows:
                refs = " ".join(f"`{ref}`" for ref in [*line["factIds"], *line["chunkIds"]])
                parts.append(f"- {line['text']}" + (f" {refs}" if refs else ""))
    return "\n".join(parts) + "\n"


def _cited(lines):
    return list(dict.fromkeys(fact for line in lines for fact in line["factIds"]))


def seal(section):
    return {**section, "sectionSha256": digest(canonical({key: value for key, value in section.items()
                                                          if key != "sectionSha256"}))}


def build_section(state):
    """Compose the section from the run's own record; verify_section checks it independently."""
    facts = {row["factId"]: row for row in state["evidence"]}
    lines = compose(state, facts)
    cited = _cited(lines)
    wanted = {tx for fact in cited for tx in facts[fact]["evidenceTxIds"]}
    added = (state.get("investigation") or {}).get("addedEdges", [])
    sources = {row["chunkId"]: row for row in (state.get("context") or {}).get("citations", [])}
    chunks = list(dict.fromkeys(chunk for line in lines for chunk in line["chunkIds"]))
    return seal({
        "schemaVersion": SECTION_VERSION,
        "identity": {**state["identity"],
                     "contextId": (state.get("context") or {}).get("contextId"),
                     "corpusSha256": (state.get("context") or {}).get("corpusSha256")},
        "lines": lines,
        # Every cited ID resolves here: the value, the node that computed it and its transactions.
        "evidence": [facts[fact] for fact in cited],
        "citations": [{"chunkId": chunk, "section": sources[chunk]["section"], "quote": _quote(sources[chunk]["text"])}
                      for chunk in chunks],
        # Not part of the alert's graph, so a reader cannot find them there.
        "expandedTransactions": [edge for edge in added if edge["txId"] in wanted],
        "markdown": render(lines),
    })


def _check_interpretations(state, lines, facts):
    rows = {row["itemId"]: row for row in final_checklist(state)}
    written = [line for line in lines if "itemId" in line]
    if sorted(line["itemId"] for line in written) != sorted(rows):
        return False
    calls = (state.get("investigation") or {}).get("toolCalls")
    scope = fact_scope(calls, focus_accounts(state)) if calls else None   # no tool calls, no tool facts
    for line in written:
        row = rows[line["itemId"]]
        if (line["status"], line["factIds"]) != (row["status"], row["factIds"]):
            return False
        if row["status"] != "unconfirmed" and not row["factIds"]:
            return False
        # Same rule as the investigator's validator, on the recomputed values.
        if contradiction(row["itemId"], row["status"], row["factIds"], facts, scope):
            return False
    return True


def _check_citations(state, section, call_tool):
    """Quotes must be in the pinned corpus. Returns (valid, every snapshot checked)."""
    chunks = {row["chunkId"] for row in section["citations"]}
    if {chunk for line in section["lines"] for chunk in line["chunkIds"]} != chunks:
        return False, False
    if not chunks:
        return True, True
    known = {row["chunkId"]: row for row in state["context"]["citations"]}
    checked = call_tool is not None
    for row in section["citations"]:
        source = known[row["chunkId"]]
        if not row["quote"] or row["quote"] not in source["text"] or row["section"] != source["section"]:
            return False, False
        if call_tool is not None:
            resolved = call_tool("get_citation", {"chunkId": row["chunkId"],
                                                  "corpusSha256": state["context"]["corpusSha256"]})
            if resolved["citation"]["text"] != source["text"]:
                return False, False
            checked = checked and resolved["sourceVerification"]["status"] == "snapshot_checked"
    return True, checked


def verify_section(state, section, call_tool=None):
    """Recompute the section's evidence and wording; {"valid", "checks", "errors", ...}."""
    checks, snapshots = {}, False
    try:
        replayed = replay(state["alert"], state.get("investigation"), max_hops=state["budget"]["maxHops"])
    except ReplayError as error:
        return {"valid": False, "checks": {"replay": False}, "errors": [str(error)], "sourceSnapshotsChecked": False}
    facts, transactions = replayed["facts"], replayed["transactions"]
    checks["replay"] = True
    try:
        rows = {row["factId"]: row for row in section["evidence"]}
        checks["facts"] = (set(_cited(section["lines"])) == set(rows) and len(rows) == len(section["evidence"])
                           and all(facts.get(key) == row for key, row in rows.items()))
        used = {tx for row in rows.values() for tx in row["evidenceTxIds"]}
        checks["transactions"] = (used <= set(transactions) and section["expandedTransactions"] == [
            transactions[tx] for tx in transactions if tx in used and tx in replayed["expandedTxIds"]])
        checks["identity"] = all(section["identity"].get(key) == value for key, value in state["identity"].items())
        checks["interpretations"] = checks["facts"] and _check_interpretations(state, section["lines"], facts)
        checks["wording"] = not any(word in line["text"] for line in section["lines"] if line["kind"] != "quote"
                                    for word in FORBIDDEN)
        checks["lines"] = checks["facts"] and section["lines"] == compose(state, facts)
        checks["rendering"] = section["markdown"] == render(section["lines"]) and seal(section) == section
        checks["citations"], snapshots = _check_citations(state, section, call_tool)
    except (EvidenceError, ValueError, KeyError, TypeError, AttributeError, IndexError):
        checks["structure"] = False
    errors = [name + "_mismatch" for name, valid in checks.items() if not valid]
    return {"valid": not errors, "checks": checks, "errors": errors, "factsRecomputed": len(facts),
            "sourceSnapshotsChecked": snapshots, "sectionSha256": section.get("sectionSha256")}
