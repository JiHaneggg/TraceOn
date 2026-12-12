import test from 'node:test';
import assert from 'node:assert/strict';
import {assertArchive} from '../static/history-format.mjs';
import {allowedForSave,assertPacketResponse,assertPacketView,decisionLabel,decisionOptions,expandedTransactions,investigationJudgeText,judgeFailed,draftJudgeHeld,holdReasonLabel,modelNotes,outcomeText,packetNotices,packetSections,packetUsable,sectionCheck} from '../static/packet-format.mjs';

const SHA='a'.repeat(64);
// 백엔드 AgentPackets.view() 형식(docs/agent-packet-integration.md)을 따른 최소 묶음
const view=extra=>({packetSha256:SHA,createdAt:'2026-12-01T00:00:00+00:00',identity:{targetTxId:'TX-910000004',corpusSha256:'b'.repeat(64)},
  outcome:{status:'held',route:'human_review',reasonCodes:['no_suspicion_requires_review']},hold:{category:'review_required',label:'사람 검토 대기'},gate:null,
  investigation:{checklist:[],unverifiedModelNotes:[{step:1,rationale:'모델이 쓴 문장',responseId:'r1'}]},modelNotesVerified:false,
  investigationSection:{lines:[
    {lineId:'trigger.f1',section:'trigger',kind:'fact',text:'룰 탐지',factIds:['alert.f1.ruleId'],chunkIds:[]},
    {lineId:'interpretation.circularity',section:'interpretation',kind:'interpretation',text:'[순환] 경로 없음',factIds:['cycle.count'],chunkIds:[],itemId:'circularity',status:'benign'},
    {lineId:'hypothesis.cycle',section:'hypothesis',kind:'hypothesis',text:'검토 유형 가설: 순환',factIds:[],chunkIds:['c1']},
    {lineId:'x.y',section:'surprise',kind:'fact',text:'모르는 구분',factIds:[],chunkIds:[]}],
    expandedTransactions:[{txId:'TX-000000009',fromAccountKey:'1:a',toAccountKey:'1:b',amountPaid:'10',paymentCurrency:'US Dollar',timestamp:'2022/09/01 00:00'}]},
  sectionVerification:{valid:true},typology:{choice:'cycle'},judgeRan:true,investigationJudge:{status:'passed',verificationScore:100,reasonCode:'judge_supported'},
  priority:{},allowedDecisions:['revision_requested','rejected'],cost:{},link:{snapshotMatched:true,corpusChecked:false,reportMatches:null,decisionBasis:'packet_allowed_decisions'},
  humanReviewRequired:true,readyForSubmission:false,...extra});

test('packet view contract: accepts the backend shape, refuses broken or unsafe ones',()=>{
  assert.equal(assertPacketView(view()).packetSha256,SHA);
  for(const bad of [null,{},view({packetSha256:'zz'}),view({allowedDecisions:[]}),view({allowedDecisions:['approved','approved']}),view({allowedDecisions:['delete']}),
    view({readyForSubmission:true}),view({humanReviewRequired:false}),view({modelNotesVerified:true}),view({link:null}),view({link:{snapshotMatched:false}}),
    view({investigationJudge:{status:'unknown'}}),view({investigationSection:{lines:'x'}})])
    assert.throws(()=>assertPacketView(bad),/조사 묶음 형식/);
  assert.equal(assertPacketView(view({link:{snapshotMatched:true,error:'packet_corpus_mismatch',message:'x'}})).link.error,'packet_corpus_mismatch');
});

test('packet response must belong to the snapshot that was asked about',()=>{
  const ok={schemaVersion:'1.0',snapshotId:'S',candidates:2,packet:view()};
  assert.equal(assertPacketResponse(ok,'S'),ok);
  assert.equal(assertPacketResponse({...ok,packet:null,candidates:0},'S').packet,null);
  assert.throws(()=>assertPacketResponse(ok,'other'),/조사 묶음 형식/);
  assert.throws(()=>assertPacketResponse({...ok,schemaVersion:'2.0'},'S'),/조사 묶음 형식/);
});

test('linked approval needs both a verified Spring draft and packet permission',()=>{
  const v=view();
  assert.deepEqual(allowedForSave(v,false),['revision_requested','rejected']);
  assert.deepEqual(allowedForSave(v,true),['revision_requested','rejected']);
  const canApprove=view({allowedDecisions:['approved','revision_requested','rejected']});
  assert.deepEqual(allowedForSave(canApprove,false),['revision_requested','rejected']);
  assert.deepEqual(allowedForSave(canApprove,true),['approved','revision_requested','rejected']);
  assert.deepEqual(allowedForSave(null,true),['approved','revision_requested','rejected']);
  assert.deepEqual(allowedForSave(view({link:{snapshotMatched:true,error:'packet_corpus_mismatch'}}),false),[]);
  assert.deepEqual(allowedForSave(view({link:{snapshotMatched:true,error:'packet_corpus_mismatch'}}),true),['revision_requested','rejected'],'a snapshot with an unlinked packet cannot be approved without that packet');
  assert.deepEqual(allowedForSave(view({allowedDecisions:['rejected']}),true),['rejected'],'every decision must be inside the packet list, even with a draft');
  assert.deepEqual(decisionOptions(v,false).map(row=>row.value),['revision_requested','rejected']);
  assert.equal(decisionLabel('rejected',false),'반려(조사 결과 기준)');
  assert.equal(decisionLabel('rejected',true),'초안 반려');
  assert.equal(packetUsable(v),true);
  assert.equal(packetUsable(view({link:{snapshotMatched:true,error:'x'}})),false);
  assert.equal(packetUsable(null),false);
});

test('notices warn about link errors and draft mismatch, and explain the missing approval',()=>{
  const texts=(v,o)=>packetNotices(v,o).map(row=>row.text).join('|');
  assert.match(texts(view({link:{snapshotMatched:true,error:'packet_corpus_mismatch'}})),/다른 문서 버전.*저장에는 연결하지 않습니다/);
  assert.match(texts(view({link:{snapshotMatched:true,reportMatches:false}}),{hasReview:true}),/초안이 다릅니다/);
  assert.match(texts(view(),{hasReview:false}),/승인은 저장할 수 없고/);
  assert.match(texts(view(),{hasReview:true}),/승인이 허용되지 않아/);
  assert.match(texts(view(),{candidates:3}),/3개 중 가장 최근/);
  assert.match(texts(view({allowedDecisions:['approved','revision_requested','rejected']}),{hasReview:false}),/승인은 저장할 수 없고/);
});

test('investigation judge is shown apart from the report judge and null means not run',()=>{
  assert.deepEqual(investigationJudgeText(view()),{title:'조사 Judge · 조사 근거 확인 통과',score:100,note:'보고서 Judge와 따로 판정한 결과이며 두 결과가 다를 수 있습니다.'});
  assert.equal(investigationJudgeText(view({investigationJudge:null,judgeRan:false})).title,'조사 Judge 미실행');
  assert.equal(investigationJudgeText(view({investigationJudge:null,judgeRan:false,
    hold:{node:'report_judge',category:'model_failure'}})).title,'조사 Judge 실패');
  assert.match(investigationJudgeText(view({investigationJudge:null,judgeRan:true})).note,/조사 항목 판정이 없습니다/);
  assert.equal(investigationJudgeText(view({investigationJudge:{status:'held',verificationScore:50}})).title,'조사 Judge · 근거 부족으로 보류');
  assert.equal(investigationJudgeText(view({investigationJudge:{status:'rejected',verificationScore:0}})).score,0);
});

test('a failed investigation Judge is not shown as "not run"',()=>{
  const failed=view({investigationJudge:null,judgeRan:false,outcome:{status:'held',route:'human_review',reasonCodes:['llm_output_rejected:x']},
    hold:{category:'model_failure',label:'모델 실패',node:'report_judge',reasonCode:'llm_output_rejected:x'}});
  assert.equal(judgeFailed(failed),true);
  const text=investigationJudgeText(failed);
  assert.equal(text.title,'조사 Judge 실패');assert.equal(text.failed,true);assert.match(text.note,/모델 오류/);
  assert.equal(outcomeText(failed),'보류 · 모델 실패 · 사람 검토 대기');
  const other=view({investigationJudge:null,judgeRan:false,hold:{category:'model_failure',label:'모델 실패',node:'evidence_check'}});
  assert.equal(investigationJudgeText(other).title,'조사 Judge 미실행');
  assert.equal(judgeFailed(view()),false);
});

test('section lines are grouped by heading in order, unknown groups are kept, empty is fine',()=>{
  const groups=packetSections(view());
  assert.deepEqual(groups.map(group=>group.key),['trigger','interpretation','hypothesis','other']);
  assert.equal(groups[0].heading,'알림 사유');
  assert.deepEqual(packetSections(view({investigationSection:null})),[]);
  assert.equal(sectionCheck(view()).label,'조사 절 자동 검사 일치');
  assert.equal(sectionCheck(view({sectionVerification:{valid:false}})).tone,'unchecked');
  assert.equal(sectionCheck(view({sectionVerification:null})),null);
});

test('model notes and expanded transactions are labelled data, never trusted ones',()=>{
  assert.equal(modelNotes(view()).length,1);
  assert.deepEqual(modelNotes(view({investigation:null})),[]);
  assert.equal(expandedTransactions(view())[0].txId,'TX-000000009');
  assert.deepEqual(expandedTransactions(view({investigationSection:null})),[]);
  assert.equal(outcomeText(view()),'보류 · 사람 검토 대기');
  assert.equal(outcomeText(view({outcome:{status:'held'},hold:{label:'근거 부족'}})),'보류 · 근거 부족 · 사람 검토 대기');
  assert.equal(outcomeText(view({outcome:{status:'completed'},hold:null})),'조사 완료 · 사람 검토 대기');
});

// 저장본 열기: 초안 없이 조사 묶음만 저장된 결정도 열려야 한다(이전에는 hasReview=false 이면 거부했다).
function archive(extra={}){
  const history={historyId:'H',savedAt:'2026-12-01T00:00:00Z',integrity:{valid:true,currentSourcesChecked:false},readyForSubmission:false,targetTxId:'TX-000000001',transactions:1,accounts:2,hasReview:false,
    humanReview:{decision:'rejected',note:'정상 거래로 판단'},agentPacketSha256:SHA};
  return {history,payload:{graph:{targetTxId:'TX-000000001',edges:[{}],nodes:[{},{}]}},review:null,agentPacket:view(),...extra};
}
test('archive with only an investigation packet and a decision opens',()=>{
  const result=archive();assert.equal(assertArchive(result),result);
  result.history.humanReview.disposition='not_suspicious';
  assert.equal(assertArchive(result),result);
  result.history.humanReview.disposition='unknown';
  assert.throws(()=>assertArchive(result),/사람 검토/);
});
test('archive refuses packet/decision mismatches',()=>{
  const cases=[r=>r.agentPacket=null,r=>r.history.agentPacketSha256=undefined,r=>r.history.agentPacketSha256='c'.repeat(64),
    r=>r.history.humanReview.decision='approved',r=>r.history.humanReview.decision='delete',r=>r.history.humanReview.note=' ',
    r=>{r.history.agentPacketSha256=undefined;r.agentPacket=null;}];
  for(const mutate of cases){const result=archive();mutate(result);assert.throws(()=>assertArchive(result),/저장/);}
});
test('archive without packet and without draft still cannot carry a decision (old behaviour)',()=>{
  const result=archive({agentPacket:null});result.history.agentPacketSha256=undefined;assert.throws(()=>assertArchive(result),/사람 검토/);
});

import {endpointMissing} from '../static/packet-format.mjs';
test('a backend without the packet API (Spring default 404/405) is "not offered", app errors are not',()=>{
  assert.equal(endpointMissing({status:404,code:'Not Found'}),true);      // Spring 기본 오류 본문
  assert.equal(endpointMissing({status:404,code:'http_404'}),true);       // 본문 없는 404
  assert.equal(endpointMissing({status:405,code:'Method Not Allowed'}),true);
  assert.equal(endpointMissing({status:404,code:'review_not_found'}),false);   // 앱이 준 오류는 그대로 보여 준다
  assert.equal(endpointMissing({status:409,code:'Conflict'}),false);
  assert.equal(endpointMissing({status:503,code:'packet_storage_unavailable'}),false);
  assert.equal(endpointMissing({status:0,code:'network'}),false);
  assert.equal(endpointMissing(null),false);
});

test('hold status line names the real reason instead of a generic "근거 부족"',()=>{
  const hold=extra=>view({hold:{category:'evidence_insufficient',label:'근거 부족',...extra},investigationJudge:null,judgeRan:false});
  assert.equal(outcomeText(hold({node:'evidence_check',reasonCode:'checklist_mixed'})),'보류 · 의심·정상 항목 혼재 · 사람 검토 대기');
  assert.equal(outcomeText(hold({node:'evidence_check',reasonCode:'checklist_incomplete'})),'보류 · 확인하지 못한 항목 있음 · 사람 검토 대기');
  assert.equal(outcomeText(hold({node:'x',reasonCode:'something_new'})),'보류 · 근거 부족 · 사람 검토 대기','unknown codes keep the packet label');
  assert.equal(holdReasonLabel(view({hold:null})),null);
});

test('only the draft Judge held: the investigation Judge passed but approval is blocked, and the screen says so',()=>{
  const draftHeld=view({hold:{category:'evidence_insufficient',label:'근거 부족',node:'report_judge',reasonCode:'judge_insufficient_evidence'}});
  assert.equal(draftJudgeHeld(draftHeld),true);
  assert.equal(outcomeText(draftHeld),'보류 · 초안 Judge 근거 부족 · 사람 검토 대기');
  const text=investigationJudgeText(draftHeld);
  assert.equal(text.title,'조사 Judge · 조사 근거 확인 통과');
  assert.equal(text.score,100);
  assert.match(text.draftNote,/초안\(보고서\) Judge는 근거 부족으로 보류/);
  const investigationHeld=view({investigationJudge:{status:'held',verificationScore:50},hold:{category:'evidence_insufficient',label:'근거 부족',node:'report_judge',reasonCode:'judge_insufficient_evidence'}});
  assert.equal(draftJudgeHeld(investigationHeld),false);
  assert.equal(outcomeText(investigationHeld),'보류 · 조사 Judge 근거 부족 · 사람 검토 대기');
  assert.equal(investigationJudgeText(investigationHeld).draftNote,undefined);
  assert.equal(investigationJudgeText(view()).draftNote,undefined,'a passing investigation without a hold has no draft note');
});
