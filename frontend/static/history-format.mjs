import {assertPacketView,decisionLabel,DECISIONS} from './packet-format.mjs';
export function savedTime(value){return new Date(value).toLocaleString('ko-KR',{hour12:false,timeZone:'Asia/Seoul'});}
export const HUMAN_REVIEW_LABELS={approved:'초안 승인',revision_requested:'수정 요청',rejected:'초안 반려'};
export const humanReviewLabel=(decision,hasReview=true)=>decisionLabel(decision,hasReview);
export const DISPOSITION_LABELS={suspicious:'의심 징후 있음',not_suspicious:'의심 징후 확인되지 않음',undetermined:'판단 보류'};
export function assertArchive(result){
  const h=result?.history,p=result?.payload;
  if(!h?.historyId||h.integrity?.valid!==true||h.integrity.currentSourcesChecked!==false||h.readyForSubmission!==false||!p?.graph||p.graph.targetTxId!==h.targetTxId||p.graph.edges.length!==h.transactions||p.graph.nodes.length!==h.accounts||p.reviewSnapshotId)throw new Error('저장 당시 분석과 이력 정보가 일치하지 않습니다.');
  if(Boolean(result.review)!==h.hasReview)throw new Error('저장된 초안 유무가 이력 정보와 다릅니다.');
  // 초안 없는 조사 건(조사 묶음만 있는 저장본)도 사람 검토 결정을 가질 수 있다.
  const packet=result.agentPacket??null;
  if(Boolean(packet)!==Boolean(h.agentPacketSha256))throw new Error('저장된 조사 묶음이 이력 정보와 다릅니다.');
  if(packet){assertPacketView(packet);if(packet.packetSha256!==h.agentPacketSha256)throw new Error('저장된 조사 묶음이 이력 정보와 일치하지 않습니다.');}
  if(h.humanReview&&((!h.hasReview&&!packet)||!DECISIONS.includes(h.humanReview.decision)||
    (!h.hasReview&&!packet.allowedDecisions.includes(h.humanReview.decision))||
    (Object.hasOwn(h.humanReview,'disposition')&&!Object.hasOwn(DISPOSITION_LABELS,h.humanReview.disposition))||
    typeof h.humanReview.note!=='string'||!h.humanReview.note.trim()||h.humanReview.note.length>500))
    throw new Error('저장된 사람 검토 결과가 올바르지 않습니다.');
  if(result.review&&(result.review.context.graphSha256!==h.graphSha256||result.review.report.reportId!==h.reportId||result.review.context.corpusSha256!==h.corpusSha256))throw new Error('저장된 초안의 거래·문서 버전이 일치하지 않습니다.');
  return result;
}
export function archiveNotice(h){return `저장 당시 결과 · ${savedTime(h.savedAt)} · 현재 DB·규정은 재조회하지 않았습니다. 사람 검토가 필요합니다.`;}
export function historySaveState(current){
  return {enabled:!!current?.payload?.reviewSnapshotId&&!current.payload.history&&!current.busy,
    label:current?.payload?.history?'저장본 읽기 전용':current?.reviewId?'그래프·초안 함께 저장':current?.packet?.usable?'그래프·룰·조사 묶음 저장':'그래프·룰 저장'};
}
