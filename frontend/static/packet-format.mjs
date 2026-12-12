// 에이전트 조사 묶음(packet)을 화면에 보여 주기 위한 순수 함수 모음.
// 백엔드 GET /api/review/packet, GET /api/history/open 의 `packet`/`agentPacket` 형식(docs/agent-packet-integration.md)을 따른다.
// 이 값은 검토를 돕는 자료이며 사람 검토를 대신하지 않는다.

export const SECTION_HEADINGS = [
  ['trigger', '알림 사유'], ['path', '조사 경로'], ['facts', '확인한 사실'], ['interpretation', '해석'],
  ['hypothesis', '유형 가설 (참고용, 확정 아님)'], ['review', '사람이 확인할 것'], ['notice', '안내'],
];
export const INVESTIGATION_JUDGE_LABELS = {
  passed: '조사 근거 확인 통과', held: '근거 부족으로 보류', rejected: '원본과 모순되어 반려',
};
export const OUTCOME_LABELS = {completed: '조사 완료', held: '보류', rejected: '반려'};
export const LINK_ERROR_TEXT = {
  packet_corpus_mismatch: '조사 묶음과 초안이 서로 다른 문서 버전을 사용했습니다.',
  packet_snapshot_mismatch: '조사 묶음이 지금 보는 그래프·룰 결과와 다른 조회에서 만들어졌습니다.',
  packet_integrity_failed: '조사 묶음의 파일 이름·내용을 확인하지 못했습니다.',
};
export const DECISIONS = ['approved', 'revision_requested', 'rejected'];

const SHA = /^[0-9a-f]{64}$/;
const fail = () => { throw new Error('조사 묶음 형식이 올바르지 않습니다.'); };

// 서버가 준 묶음 view를 화면에 쓰기 전에 확인한다. 형식이 다르면 표시하지 않는다.
export function assertPacketView(view) {
  if (!view || typeof view !== 'object') fail();
  if (!SHA.test(view.packetSha256 || '')) fail();
  const allowed = view.allowedDecisions;
  if (!Array.isArray(allowed) || !allowed.length || new Set(allowed).size !== allowed.length
      || !allowed.every(value => DECISIONS.includes(value))) fail();
  if (view.humanReviewRequired !== true || view.readyForSubmission !== false) fail();
  if (view.modelNotesVerified !== false) fail();
  const link = view.link;
  if (!link || typeof link !== 'object' || (link.error === undefined && link.snapshotMatched !== true)) fail();
  const judge = view.investigationJudge;
  if (judge != null && !Object.hasOwn(INVESTIGATION_JUDGE_LABELS, judge.status)) fail();
  const section = view.investigationSection;
  if (section != null && (!Array.isArray(section.lines)
      || !section.lines.every(line => typeof line?.section === 'string' && typeof line.text === 'string'
        && Array.isArray(line.factIds ?? []) && Array.isArray(line.chunkIds ?? [])))) fail();
  return view;
}

export function assertPacketResponse(result, snapshotId) {
  if (result?.schemaVersion !== '1.0' || result.snapshotId !== snapshotId || !Number.isInteger(result.candidates)) fail();
  if (result.packet != null) assertPacketView(result.packet);
  return result;
}

// 이 백엔드에 조사 묶음 조회 기능이 없는 경우(Spring 기본 404/405). 앱의 오류 코드는 snake_case라서 구분된다.
// 이때는 오류가 아니라 '이 환경은 조사 묶음을 제공하지 않음'이므로 카드를 숨긴다.
export function endpointMissing(error) {
  if (![404, 405].includes(error?.status)) return false;
  const code = String(error?.code || '');
  return code === 'http_404' || code === 'http_405' || !/^[a-z][a-z0-9_]*$/.test(code);
}

// 저장에 연결할 수 있는 묶음인가. 연결 검사에서 오류가 난 묶음은 보여 주기만 한다.
export function packetUsable(view) {
  return Boolean(view) && !view.link?.error && view.link?.snapshotMatched === true;
}

export function allowedForSave(view, hasReview) {
  if (!view) return hasReview ? [...DECISIONS] : [];
  if (!packetUsable(view)) return hasReview ? DECISIONS.filter(decision => decision !== 'approved') : [];
  return view.allowedDecisions.filter(decision => hasReview || decision !== 'approved');
}

export function decisionLabel(decision, hasReview) {
  if (hasReview) return {approved: '초안 승인', revision_requested: '수정 요청', rejected: '초안 반려'}[decision] || decision;
  return {approved: '승인', revision_requested: '수정 요청', rejected: '반려(조사 결과 기준)'}[decision] || decision;
}

export function decisionOptions(view, hasReview) {
  return allowedForSave(view, hasReview).map(value => ({value, label: decisionLabel(value, hasReview)}));
}

export function packetNotices(view, {hasReview = false, candidates = 1} = {}) {
  const notices = [];
  const link = view.link || {};
  if (link.error) notices.push({tone: 'warn', text: `${LINK_ERROR_TEXT[link.error] || link.message || '조사 묶음을 현재 분석에 연결하지 못했습니다.'} 이 묶음은 화면에만 표시하고 저장에는 연결하지 않습니다.`});
  if (link.reportMatches === false) notices.push({tone: 'warn', text: '에이전트가 조사한 초안과 지금 보는 초안이 다릅니다. 같은 조사 결과인지 사람이 확인해야 합니다.'});
  if (!link.error && !hasReview) {
    notices.push({tone: 'info', text: '검증된 초안이 없는 조사 건이라 승인은 저장할 수 없고 수정 요청·반려만 저장합니다.'});
  }
  if (!link.error && hasReview && !view.allowedDecisions.includes('approved')) {
    notices.push({tone: 'info', text: '이 조사 묶음에서 승인이 허용되지 않아 수정 요청 또는 반려를 선택할 수 있습니다.'});
  }
  if (candidates > 1) notices.push({tone: 'info', text: `같은 조회에서 만든 묶음 ${candidates}개 중 가장 최근 것을 표시합니다.`});
  return notices;
}

// 보류 이유 코드별 문구. 묶음 파일의 hold.label은 대부분 '근거 부족'이라 실제 이유가 안 읽혀서 코드로 나눈다.
export const HOLD_REASON_LABELS = {
  checklist_mixed: '의심·정상 항목 혼재',
  checklist_incomplete: '확인하지 못한 항목 있음',
};

// 조사 Judge는 통과했는데 초안(보고서) Judge가 보류한 경우.
export function draftJudgeHeld(view) {
  return view.investigationJudge?.status === 'passed'
    && view.hold?.node === 'report_judge'
    && view.hold?.reasonCode === 'judge_insufficient_evidence';
}

export function holdReasonLabel(view) {
  const hold = view.hold;
  if (!hold) return null;
  if (draftJudgeHeld(view)) return '초안 Judge 근거 부족';
  if (hold.node === 'report_judge' && hold.reasonCode === 'judge_insufficient_evidence' && view.investigationJudge?.status === 'held') return '조사 Judge 근거 부족';
  return HOLD_REASON_LABELS[hold.reasonCode] || hold.label;
}

export function outcomeText(view) {
  const parts = [OUTCOME_LABELS[view.outcome?.status] || '조사 결과'];
  const reason = holdReasonLabel(view);
  if (reason && reason !== '사람 검토 대기') parts.push(reason);
  parts.push('사람 검토 대기');
  return parts.join(' · ');
}

// 조사 Judge를 돌렸지만 모델 오류로 판정이 나오지 않은 경우. '미실행'과 다르다.
export function judgeFailed(view) {
  return !view.investigationJudge && view.hold?.category === 'model_failure' && view.hold?.node === 'report_judge';
}

// 조사 Judge는 보고서 Judge와 별개다. 판정하지 않은 건은 null.
export function investigationJudgeText(view) {
  const judge = view.investigationJudge;
  if (judgeFailed(view)) {
    return {title: '조사 Judge 실패', score: null, failed: true, note: 'Judge를 실행했지만 모델 오류로 판정이 나오지 않았습니다. 근거가 부족하다는 뜻이 아니므로 사람이 직접 확인해야 합니다.'};
  }
  if (!judge) return {title: '조사 Judge 미실행', score: null, note: view.judgeRan ? '이 묶음에는 조사 항목 판정이 없습니다.' : '이 조사에서는 Judge를 실행하지 않았습니다.'};
  const result = {
    title: `조사 Judge · ${INVESTIGATION_JUDGE_LABELS[judge.status]}`,
    score: Number.isFinite(judge.verificationScore) ? judge.verificationScore : null,
    note: '보고서 Judge와 따로 판정한 결과이며 두 결과가 다를 수 있습니다.',
  };
  if (draftJudgeHeld(view)) result.draftNote = '초안(보고서) Judge는 근거 부족으로 보류했습니다. 조사가 통과해도 초안 Judge 보류 때문에 승인은 막혀 있고 수정 요청·반려만 선택할 수 있습니다.';
  return result;
}

// 조사 절의 줄을 제목별로 묶는다. 알 수 없는 구분은 '기타'로 보여 준다.
export function packetSections(view) {
  const lines = view.investigationSection?.lines || [];
  const known = new Set(SECTION_HEADINGS.map(([key]) => key));
  const groups = [];
  for (const [key, heading] of SECTION_HEADINGS) {
    const rows = lines.filter(line => line.section === key);
    if (rows.length) groups.push({key, heading, rows});
  }
  const rest = lines.filter(line => !known.has(line.section));
  if (rest.length) groups.push({key: 'other', heading: '기타', rows: rest});
  return groups;
}

export function modelNotes(view) {
  const rows = view.investigation?.unverifiedModelNotes;
  return Array.isArray(rows) ? rows.filter(row => typeof row?.rationale === 'string' && row.rationale) : [];
}

export function expandedTransactions(view) {
  const rows = view.investigationSection?.expandedTransactions;
  return Array.isArray(rows) ? rows : [];
}

export function sectionCheck(view) {
  const check = view.sectionVerification;
  if (!check || typeof check.valid !== 'boolean') return null;
  return check.valid ? {tone: 'checked', label: '조사 절 자동 검사 일치'} : {tone: 'unchecked', label: '조사 절 자동 검사 확인 필요'};
}
