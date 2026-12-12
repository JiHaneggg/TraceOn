import test from 'node:test';
import assert from 'node:assert/strict';
import {createServer} from 'node:http';
import {ApiError,apiFetch,readDuringStartup} from '../static/api.mjs';
import {classifyError,judgeStage,pipelineStages,reviewBadge} from '../static/status.mjs';
import {frontendServer} from '../server.mjs';

const err=(code,status=0,message='')=>new ApiError(message,{code,status});
const CHECKS=['context','amounts','times','counts','citations','coverage','sourceSnapshots','renderedContent','reportDigest'];
// verificationState()의 모든 신원·검사 조건을 만족하는 최소 응답
const okResult=extra=>({context:{contextId:'c',graphSha256:'g',corpusSha256:'k'},report:{contextId:'c',reportId:'r',graphSha256:'g',corpusSha256:'k',humanReviewRequired:true,answerDisposition:{status:'answered'}},
  verification:{valid:true,contextId:'c',reportId:'r',checks:Object.fromEntries(CHECKS.map(k=>[k,{valid:true}])),errors:[],humanReviewRequired:true,readyForSubmission:false,semanticEntailmentVerified:false},...extra});
const heldResult=()=>{const r=okResult();r.report.answerDisposition={status:'abstained'};return r;};
const badResult=()=>{const r=okResult();r.verification.checks.amounts={valid:false};return r;};

test('Spring and Python-viewer error codes map to the same user actions',()=>{
  for(const code of ['snapshot_expired','review_expired','graph_superseded','expansion_expired','source_changed','dataset_changed'])assert.equal(classifyError(err(code,409)).action,'requery',code);
  assert.equal(classifyError(err('review_busy',429)).kind,'busy');
  assert.equal(classifyError(err('graph_busy',429)).action,'retry');
  assert.equal(classifyError(err('upstream_unavailable',503)).kind,'unavailable');
  assert.equal(classifyError(err('upstream_unavailable',503)).connected,false);
  assert.equal(classifyError(err('history_integrity_failed',409)).action,'none');
  assert.equal(classifyError(err('invalid_body',400)).action,'none');
  assert.equal(classifyError(err('whatever',500)).kind,'unavailable');
});

test('lost replies are flagged so the old snapshot is not trusted',()=>{
  for(const code of ['timeout','network','bad_response']){const info=classifyError(err(code));assert.equal(info.unknownOutcome,true,code);assert.equal(info.action,'retry');}
  assert.equal(classifyError(err('review_busy',429)).unknownOutcome,false);
});

test('contract-check Error (no code) is an integrity failure with its own message',()=>{
  const info=classifyError(new Error('선택한 거래와 응답이 일치하지 않습니다.'));
  assert.equal(info.kind,'integrity');assert.equal(info.message,'선택한 거래와 응답이 일치하지 않습니다.');
});

test('server message wins over the default text',()=>{assert.equal(classifyError(err('snapshot_expired',409,'서버 문구')).message,'서버 문구');});

test('review badge separates passed, held and failed',()=>{
  assert.equal(reviewBadge(okResult()).tone,'checked');
  assert.equal(reviewBadge(heldResult()).tone,'held');
  assert.equal(reviewBadge(badResult()).tone,'unchecked');
  assert.match(reviewBadge(okResult(),{archive:true}).label,/현재 자료 미조회/);
  assert.match(reviewBadge(okResult(),{fixture:true}).label,/예시/);
  assert.match(reviewBadge(okResult()).label,/사람 검토 대기/);
});

test('judge stage follows the team judge-format fields',()=>{
  assert.equal(judgeStage(okResult()).state,'na');                       // judgeState 없음 = 미연동
  const ready=okResult({judgeState:'finished'});
  assert.equal(judgeStage(ready).note,'실행 전');
  assert.equal(judgeStage(ready,{pendingJudge:true}).state,'running');
  const withJudge=j=>okResult({judgeState:'finished',judge:j});
  assert.deepEqual(judgeStage(withJudge({decisionStatus:'passed',verificationScore:100})),{state:'done',note:'통과 · 100점'});
  assert.equal(judgeStage(withJudge({decisionStatus:'held',verificationScore:50})).state,'held');
  assert.equal(judgeStage(withJudge({decisionStatus:'rejected',verificationScore:0})).state,'rejected');
  assert.equal(judgeStage(withJudge({decisionStatus:'not_judged',verificationScore:null})).state,'failed');
  assert.equal(judgeStage(withJudge({decisionStatus:'???'})).state,'failed');
});

test('pipeline reflects idle → running → done/held/rejected and never auto-approves',()=>{
  const by=stages=>Object.fromEntries(stages.map(s=>[s.key,s.state]));
  assert.deepEqual(by(pipelineStages()),{graph:'idle',evidence:'idle',check:'idle',judge:'na',human:'idle'});
  assert.equal(by(pipelineStages({graph:true,pending:true})).check,'running');
  const done=by(pipelineStages({graph:true,result:okResult()}));
  assert.equal(done.check,'done');assert.equal(done.human,'waiting');
  assert.equal(by(pipelineStages({graph:true,result:heldResult()})).check,'held');
  const rejected=by(pipelineStages({graph:true,result:badResult()}));
  assert.equal(rejected.check,'rejected');assert.equal(rejected.human,'idle');
  assert.equal(by(pipelineStages({graph:true,failed:true})).evidence,'failed');
  assert.equal(by(pipelineStages({graph:true,result:okResult({judgeState:'finished',judge:{decisionStatus:'passed',verificationScore:100}})})).judge,'done');
  assert.equal(by(pipelineStages({graph:true,result:okResult({judgeState:'finished'}),judgeFailed:true})).judge,'failed');
  assert.equal(by(pipelineStages({graph:true,result:okResult(),humanReview:{decision:'approved'}})).human,'done');
  assert.equal(by(pipelineStages({graph:true,result:okResult(),humanReview:{decision:'rejected'}})).human,'rejected');
  assert.ok(!Object.values(done).includes('approved'));
});

async function withServer(handler,run){
  const server=createServer(handler);await new Promise(r=>server.listen(0,'127.0.0.1',r));
  try{await run(`http://127.0.0.1:${server.address().port}`);}finally{server.closeAllConnections?.();await new Promise(r=>server.close(r));}
}

test('apiFetch: success, JSON error, non-JSON, unreachable, timeout, caller abort',async()=>{
  await withServer((req,res)=>{
    if(req.url==='/ok'){res.writeHead(200,{'Content-Type':'application/json'});return res.end('{"a":1}');}
    if(req.url==='/expired'){res.writeHead(409,{'Content-Type':'application/json'});return res.end('{"error":"snapshot_expired","message":"만료"}');}
    if(req.url==='/html'){res.writeHead(502);return res.end('<html>');}
    if(req.url==='/hang')return;
  },async base=>{
    assert.deepEqual(await apiFetch(base+'/ok'),{a:1});
    await assert.rejects(apiFetch(base+'/expired'),e=>e.code==='snapshot_expired'&&e.status===409&&e.serverMessage==='만료');
    await assert.rejects(apiFetch(base+'/html'),e=>e.code==='bad_response'&&e.status===502);
    await assert.rejects(apiFetch(base+'/hang',{timeoutMs:100}),e=>e.code==='timeout');
    const controller=new AbortController();setTimeout(()=>controller.abort(),50);
    await assert.rejects(apiFetch(base+'/hang',{signal:controller.signal}),e=>e.name==='AbortError');
  });
  await assert.rejects(apiFetch('http://127.0.0.1:1/x'),e=>e.code==='network');
});

test('server --simulate rejects unknown modes',async()=>{await assert.rejects(frontendServer({api:'http://127.0.0.1:9',simulate:'nope'}),/simulate/);});

test('startup retries a transient 503 and keeps permanent errors visible',async()=>{
  let attempts=0;
  await withServer((req,res)=>{
    const status=req.url==='/missing'?404:(++attempts===1?503:200);
    res.writeHead(status,{'Content-Type':'application/json'});res.end(JSON.stringify({status}));
  },async base=>{
    assert.deepEqual(await readDuringStartup(base+'/cases'),{status:200});
    assert.equal(attempts,2);
    await assert.rejects(readDuringStartup(base+'/missing'),error=>error.status===404);
  });
});

test('pipeline detail lines appear only with real counts',()=>{
  const none=pipelineStages({graph:true,result:okResult()});
  assert.ok(none.filter(s=>s.key!=='human').every(s=>!s.detail));
  const counts={graphEdges:69,facts:12,citations:3,checksPassed:9,checksTotal:9};
  const rows=Object.fromEntries(pipelineStages({graph:true,result:okResult(),counts}).map(s=>[s.key,s.detail]));
  assert.equal(rows.graph,'거래 69건 확인');assert.equal(rows.evidence,'사실 12건 · 인용 3개');assert.equal(rows.check,'9/9개 검사 일치');assert.equal(rows.human,'제출용 최종본 아님');
  const running=Object.fromEntries(pipelineStages({graph:true,pending:true,counts}).map(s=>[s.key,s.detail]));
  assert.equal(running.evidence,'');assert.equal(running.check,'');
});

test('human review stage shows a decision saved with an investigation packet but no draft',()=>{
  const row=input=>pipelineStages(input).find(stage=>stage.key==='human');
  const base={graph:true,archive:true,humanReview:{decision:'rejected',note:'정상'}};
  assert.equal(row(base).state,'idle');                                   // 초안도 묶음도 없으면 그대로
  const withPacket=row({...base,hasPacket:true});
  assert.equal(withPacket.state,'rejected');assert.equal(withPacket.detail,'반려(조사 결과 기준)');
  assert.equal(row({...base,hasPacket:true,humanReview:{decision:'revision_requested',note:'x'}}).state,'held');
  assert.equal(row({graph:true,archive:true,result:okResult(),humanReview:{decision:'rejected',note:'x'}}).detail,'초안 반려'); // 초안이 있으면 기존 문구
});

test('saved analysis has no judgeState: Judge stage follows the saved review.judge (real Compose finding)',()=>{
  const saved=judge=>({...okResult(),...(judge?{judge}:{})});                  // 저장 응답: judgeState 없음
  assert.equal(judgeStage(saved({decisionStatus:'not_judged'})).state,'na');   // 현재 분석 기준이면 여전히 '미연동'
  assert.deepEqual(judgeStage(saved({decisionStatus:'not_judged'}),{archive:true}),{state:'failed',note:'모델 판정 미완료'});
  assert.deepEqual(judgeStage(saved({decisionStatus:'passed',verificationScore:100}),{archive:true}),{state:'done',note:'통과 · 100점'});
  assert.equal(judgeStage(saved({decisionStatus:'held'}),{archive:true}).state,'held');
  assert.equal(judgeStage(saved({decisionStatus:'rejected'}),{archive:true}).state,'rejected');
  assert.equal(judgeStage(saved(null),{archive:true}).note,'저장 당시 판정 없음');
  assert.equal(judgeStage(saved({decisionStatus:'passed'}),{archive:true,pendingJudge:true}).state,'done');   // 저장본은 판정 중이 될 수 없다
  assert.equal(judgeStage(null,{archive:true}).note,'미연동');                  // 초안 없는 저장본
  const stages=pipelineStages({graph:true,archive:true,result:saved({decisionStatus:'not_judged'})});
  assert.equal(stages.find(stage=>stage.key==='judge').text,'모델 판정 미완료');
});

test('Judge stage before a draft exists: connected stack says "초안 준비 후", not "미연동"',()=>{
  const judgeRow=input=>pipelineStages(input).find(stage=>stage.key==='judge');
  assert.deepEqual([judgeRow({graph:true}).state,judgeRow({graph:true}).text],['na','미연동']);                       // 예시 모드(백엔드 없음)
  assert.deepEqual([judgeRow({graph:true,judgeConnected:true}).state,judgeRow({graph:true,judgeConnected:true}).text],['idle','초안 준비 후']);
  assert.equal(judgeRow({graph:true,judgeConnected:true,pending:true}).text,'대기');
  assert.equal(judgeRow({graph:true,archive:true,judgeConnected:true}).text,'초안 없음');                          // 초안 없는 저장본
  assert.equal(judgeRow({graph:true,archive:true}).text,'미연동');
});
