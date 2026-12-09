// Turns server/network failures and review results into the states the screen shows.
// Pure functions only (no DOM) so every state can be unit-tested.
import {verificationState} from './review-format.mjs';

// Codes come from BOTH backends: Spring (snapshot_expired, *_busy, upstream_unavailable ...)
// and the older Python viewer (review_expired, graph_superseded, expansion_expired ...).
const EXPIRED = new Set(['snapshot_expired', 'review_expired', 'graph_superseded', 'expansion_expired', 'source_changed', 'dataset_changed', 'dataset_unmanaged', 'evidence_version_conflict']);
const UNAVAILABLE = new Set(['upstream_unavailable', 'backend_unavailable', 'source_unavailable', 'history_storage_unavailable', 'demo_manifest_unavailable', 'history_capture_timeout']);
const INTEGRITY = new Set(['evidence_identity_mismatch', 'rule_identity_mismatch', 'history_integrity_failed', 'history_review_mismatch', 'review_not_verified']);

// action: 'retry' = same request again, 'requery' = the old snapshot is gone, query the transaction again, 'none' = retrying cannot help.
// unknownOutcome: the request may have reached the server (lost reply), so the old snapshot must not be trusted.
// connected: the backend answered, so the connection indicator should stay green.
export function classifyError(error) {
  const code = error?.code || '';
  const status = error?.status || 0;
  const server = error?.serverMessage || '';
  const make = (kind, title, message, action, extra = {}) => ({kind, title, message, action, unknownOutcome: false, connected: true, ...extra});
  if (code === 'timeout') return make('timeout', '응답이 너무 늦어 중단했습니다', '백엔드나 자료 서비스가 바쁠 수 있습니다. 잠시 후 다시 시도해 주세요.', 'retry', {unknownOutcome: true, connected: false});
  if (code === 'network') return make('network', '서버에 연결하지 못했습니다', '프론트 실행 서버와 백엔드가 켜져 있는지 확인한 뒤 다시 시도해 주세요.', 'retry', {unknownOutcome: true, connected: false});
  if (code === 'bad_response') return make('format', '서버 응답을 읽지 못했습니다', `응답 형식이 올바르지 않습니다${status ? ` (HTTP ${status})` : ''}. 잠시 후 다시 시도해 주세요.`, 'retry', {unknownOutcome: true, connected: false});
  if (EXPIRED.has(code)) return make('expired', '조회 결과가 더 이상 유효하지 않습니다', server || '조회가 만료되었거나 자료가 바뀌었습니다. 거래를 다시 조회해 주세요.', 'requery');
  if (status === 429 || /_busy$/.test(code)) return make('busy', '다른 조회가 진행 중입니다', server || '잠시 후 다시 시도해 주세요.', 'retry');
  if (INTEGRITY.has(code)) return make('integrity', '근거 연결 검증에 실패했습니다', server || '거래·초안·원문의 연결을 확인하지 못했습니다.', code.startsWith('history_') ? 'none' : 'retry');
  if (UNAVAILABLE.has(code) || status >= 500) return make('unavailable', '자료 서비스를 사용할 수 없습니다', server || '조회 서비스를 확인하지 못했습니다. 잠시 후 다시 시도해 주세요.', 'retry', {connected: false});
  if (status >= 400) return make('request', '요청을 처리하지 못했습니다', server || '요청을 확인해 주세요.', 'none');
  // Plain Error without code/status: our own contract checks (표·그래프·룰 근거 불일치 등).
  return make('integrity', '응답 내용을 확인하지 못했습니다', error?.message || '응답의 거래·근거 연결이 일치하지 않습니다. 다시 조회해 주세요.', 'retry');
}

// Header chip of the review card.
export function reviewBadge(result, {fixture = false, archive = false} = {}) {
  const state = verificationState(result);
  const tone = state.abstained ? 'held' : state.valid ? 'checked' : 'unchecked';
  let text;
  if (archive) text = state.abstained ? '저장 당시 답변 보류 · 현재 자료 미조회' : state.valid ? '저장 당시 자동 검사 통과 · 현재 자료 미조회' : '저장 당시 자동 검사 미통과 · 현재 자료 미조회';
  else if (fixture) text = state.abstained ? '예시 초안 · 답변 보류' : state.valid ? '예시 초안 · 기록된 자동 검사 통과' : '예시 초안 · 검사 확인 필요';
  else text = state.abstained ? '답변 보류 · 근거 부족' : state.valid ? '자동 검사 통과 · 사람 검토 대기' : '자동 검사 미통과';
  return {tone, label: text};
}

// Judge (의미 검토): 팀 구현(judge-format.mjs)과 같은 필드를 읽는다. result.judgeState가 있어야 Judge 연동 응답이고,
// result.judge가 아직 없으면 "실행 전"(별도 버튼으로 실행), decisionStatus는 passed/held/rejected/not_judged.
// 현재 분석은 실시간 상태 필드 `judgeState`가 있어야 Judge를 연동한 것으로 본다.
// 저장본 응답에는 `judgeState`가 없고 저장 당시 결과가 `review.judge`에 남으므로, 저장본은 그 값을 기준으로 표시한다.
export function judgeStage(result, {pendingJudge = false, archive = false} = {}) {
  if (!result) return {state: 'na', note: '미연동'};
  if (!archive && !result.judgeState) return {state: 'na', note: '미연동'};
  if (pendingJudge && !archive) return {state: 'running', note: '판정 중'};
  const judge = result.judge;
  if (!judge) return archive ? {state: 'idle', note: '저장 당시 판정 없음'} : {state: 'idle', note: '실행 전'};
  const score = Number.isFinite(judge.verificationScore) ? ` · ${judge.verificationScore}점` : '';
  switch (judge.decisionStatus) {
    case 'passed': return {state: 'done', note: `통과${score}`};
    case 'held': return {state: 'held', note: `근거 부족 보류${score}`};
    case 'rejected': return {state: 'rejected', note: `반려${score}`};
    case 'not_judged': return {state: 'failed', note: '모델 판정 미완료'};
    default: return {state: 'failed', note: '판정 형식 확인 필요'};
  }
}

// 사람 검토(저장 시 기록): approved / revision_requested / rejected
const HUMAN = {approved: {state: 'done', note: '초안 승인'}, revision_requested: {state: 'held', note: '수정 요청'}, rejected: {state: 'rejected', note: '초안 반려'}};

const HUMAN_NO_DRAFT = {approved: '승인', revision_requested: '수정 요청', rejected: '반려(조사 결과 기준)'};

export const STATE_TEXT = {idle: '대기', running: '진행 중', done: '완료', held: '보류', rejected: '미통과', failed: '실패', na: '연동 전', waiting: '대기'};
export const STATE_MARK = {idle: '○', running: '', done: '✓', held: '!', rejected: '✕', failed: '!', na: '–', waiting: '◷'};

// Five-step chain shown above the draft: graph → evidence/draft → automatic check → Judge → human review.
// Evidence preparation and the automatic check are one server request, so while it runs both show "진행 중".
// counts: {facts, citations, checksPassed, checksTotal, graphEdges} — 화면이 응답에서 센 값. 없으면 설명 줄을 생략한다.
export function pipelineStages({graph = false, archive = false, pending = false, pendingJudge = false, judgeFailed = false, failed = false, result = null, counts = {}, humanReview = null, hasPacket = false, judgeConnected = false} = {}) {
  let evidence = 'idle', check = 'idle', human = 'idle';
  let judge = judgeStage(result, {pendingJudge, archive});
  if (pending) { evidence = 'running'; check = 'running'; }
  else if (failed) { if (result) { evidence = 'done'; check = 'failed'; } else evidence = 'failed'; }
  else if (result) {
    const state = verificationState(result);
    evidence = 'done';
    check = state.abstained ? 'held' : state.valid ? 'done' : 'rejected';
    human = check === 'rejected' ? 'idle' : 'waiting';
  }
  // Judge가 연결된 환경(실제 API)에서는 초안을 준비하기 전의 Judge를 '미연동'이 아니라 '초안 준비 후'로 보여 준다.
  if (!result) {
    if (judgeConnected && !archive) judge = {state: 'idle', note: pending ? '대기' : '초안 준비 후'};
    else judge = {state: 'na', note: archive && judgeConnected ? '초안 없음' : pending ? '대기' : '미연동'};
  }
  else if (judgeFailed && !result.judge) judge = {state: 'failed', note: '판정 실패 · 다시 실행'};
  // 초안 없이 조사 묶음만 저장한 결정도 사람 검토 단계에 보여 준다(문구는 '초안' 없이).
  const decided = Boolean(result) || hasPacket;
  const reviewed = humanReview && Object.hasOwn(HUMAN, humanReview.decision)
    ? (result ? HUMAN[humanReview.decision] : {...HUMAN[humanReview.decision], note: HUMAN_NO_DRAFT[humanReview.decision]}) : null;
  if (reviewed && decided) human = reviewed.state;
  const n = value => Number.isFinite(value) ? value : null;
  const detail = {
    graph: graph && n(counts.graphEdges) !== null ? `거래 ${counts.graphEdges}건 확인` : '',
    evidence: evidence === 'done' && n(counts.facts) !== null ? `사실 ${counts.facts}건 · 인용 ${n(counts.citations) ?? 0}개` : '',
    check: check !== 'idle' && check !== 'running' && n(counts.checksTotal) ? `${counts.checksPassed}/${counts.checksTotal}개 검사 일치` : '',
    judge: '',
    human: reviewed && decided ? reviewed.note : human === 'waiting' ? '제출용 최종본 아님' : ''
  };
  const row = (key, label, state) => ({key, label, state, text: STATE_TEXT[state], detail: detail[key]});
  return [
    row('graph', archive ? '저장 당시 그래프' : '그래프 조회', graph ? 'done' : 'idle'),
    row('evidence', '근거·초안 준비', evidence),
    row('check', '자동 검사', check),
    {key: 'judge', label: '의미 검토(Judge)', state: judge.state, text: judge.note, detail: ''},
    row('human', '사람 검토', human)
  ];
}
