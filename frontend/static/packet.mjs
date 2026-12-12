import {apiFetch} from './api.mjs';
import {classifyError} from './status.mjs';
import {RequestEpoch} from './review-format.mjs';
import {isFixture} from './runtime.mjs';
import {savedTime} from './history-format.mjs';
import {amountText,timeText} from './format.mjs';
import {agentDraftJudgeText,assertPacketResponse,assertPacketView,endpointMissing,expandedTransactions,investigationJudgeText,modelNotes,outcomeText,packetNotices,packetSections,packetUsable,sectionCheck} from './packet-format.mjs';

const $=id=>document.getElementById(id);
function el(tag,cls,text){const node=document.createElement(tag);if(cls)node.className=cls;if(text!==undefined)node.textContent=String(text);return node;}

// 에이전트 조사 묶음 표시. 검토 초안(RAG)과 따로 보여 주며, 보고서 Judge와 조사 Judge를 섞지 않는다.
export class PacketPanel{
  constructor(onChange=()=>{}){
    this.onChange=onChange;this.epoch=new RequestEpoch();this.key=null;this.view=null;this.candidates=0;this.error='';this.loading=false;this.archive=false;this.hasReview=false;this.hasSnapshot=false;this.unsupported=false;
    this.render();
  }
  // 저장 요청에 쓸 정보. 연결 검사를 통과한 묶음만 sha를 돌려준다.
  info(){return {view:this.view,sha:packetUsable(this.view)?this.view.packetSha256:null,usable:packetUsable(this.view),hasReview:this.hasReview,loading:this.loading,error:this.error};}
  clear(){this.epoch.reset();this.controller?.abort();this.key=null;this.view=null;this.candidates=0;this.error='';this.loading=false;this.archive=false;this.hasReview=false;this.hasSnapshot=false;this.render();}
  setArchived(view,hasReview){
    this.clear();this.archive=true;this.hasSnapshot=true;this.hasReview=hasReview;this.key='archive';
    try{this.view=view?assertPacketView(view):null;}catch(error){this.view=null;this.error=error.message;}
    if(this.unsupported&&!this.view&&!this.error)this.hasSnapshot=false;   // 조사 묶음 기능이 없는 백엔드의 저장본은 카드를 숨긴다
    this.render();this.onChange();
  }
  // 현재 조회(스냅샷)와 초안(reviewId)이 바뀔 때만 다시 묻는다.
  async sync(payload,reviewId,archive=false){
    if(archive||this.unsupported)return;
    const snapshotId=payload?.reviewSnapshotId;
    if(isFixture()||!snapshotId||payload.history){if(this.key!==null||this.archive)this.clear();else this.render();return;}
    const key=`${snapshotId}:${reviewId||''}`;if(key===this.key)return;
    const sameSnapshot=this.key?.startsWith(snapshotId+':');
    if(!sameSnapshot){this.view=null;this.candidates=0;this.error='';}
    this.key=key;this.archive=false;this.hasSnapshot=true;this.hasReview=Boolean(reviewId);this.loading=true;
    const token=this.epoch.reset();this.controller?.abort();this.controller=new AbortController();this.render();this.onChange();
    try{
      const query=new URLSearchParams({snapshotId,...(reviewId?{reviewId}:{})});
      const result=assertPacketResponse(await apiFetch('/api/review/packet?'+query,{signal:this.controller.signal}),snapshotId);
      if(!this.epoch.current(token))return;
      this.view=result.packet;this.candidates=result.candidates;this.error='';
    }catch(error){
      if(!this.epoch.current(token)||error.name==='AbortError')return;
      // 이 백엔드에 조사 묶음 조회 기능이 없으면(404/405) 오류로 보이지 않게 카드를 숨기고 다시 묻지 않는다.
      if(endpointMissing(error)){this.unsupported=true;this.view=null;this.candidates=0;this.error='';this.key=null;this.hasSnapshot=false;return;}
      this.view=null;this.candidates=0;this.error=error.code?classifyError(error).message:error.message;
    }finally{
      if(this.epoch.current(token)){this.loading=false;this.render();this.onChange();}
    }
  }
  render(){
    const card=$('packet-card'),body=$('packet-body'),state=$('packet-state');
    card.hidden=!this.hasSnapshot;if(!this.hasSnapshot){body.replaceChildren();return;}
    body.replaceChildren();
    const view=this.view;
    state.className='review-state';
    if(this.loading&&!view){state.textContent='조사 묶음 확인 중';body.append(el('p','review-empty','이 조회에 연결된 조사 묶음을 찾고 있습니다…'));return;}
    if(this.error){state.textContent='조사 묶음 확인 필요';state.className='review-state unchecked';body.append(el('p','review-warning',this.error));return;}
    if(!view){state.textContent='조사 묶음 없음';body.append(el('p','review-empty',this.archive?'이 저장본에는 조사 묶음이 없습니다.':'이 조회에 연결된 조사 묶음이 없습니다. 에이전트 조사가 아직 없거나 다른 조회(계좌 추가 조회 전후)로 만들어졌을 수 있습니다.'));return;}
    state.textContent=outcomeText(view);state.className='review-state '+(packetUsable(view)&&view.outcome?.status==='completed'?'checked':'unchecked');
    body.append(el('p','review-important','에이전트 조사 결과 · 검토를 돕는 자료이며 범죄 여부나 보고 의무를 확정하지 않습니다. 사람 검토가 필요하고 제출용 최종 STR이 아닙니다.'));
    for(const notice of packetNotices(view,{hasReview:this.hasReview,candidates:this.candidates}))body.append(el('p',notice.tone==='warn'?'review-warning':'packet-note',notice.text));
    this.renderJudge(view,body);this.renderSections(view,body);this.renderNotes(view,body);this.renderExpanded(view,body);
    const identity=el('details','review-raw');identity.append(el('summary','','조사 묶음 식별값'),el('pre','',[`묶음 ${view.packetSha256}`,`생성 ${view.createdAt?savedTime(view.createdAt):'미표시'}`,view.identity?.corpusSha256?`문서 버전 ${view.identity.corpusSha256}`:null,view.identity?.targetTxId?`대상 거래 ${view.identity.targetTxId}`:null].filter(Boolean).join('\n')));
    body.append(identity);
  }
  renderJudge(view,body){
    const judge=investigationJudgeText(view),box=el('section','review-missing packet-judge'+(judge.failed?' packet-judge-failed':''));
    box.append(el('h4','',judge.title));
    if(judge.score!=null)box.append(el('p','',`조사 항목 검증 점수 ${judge.score}점`));
    box.append(el('p','review-source-notice',judge.note));
    const check=sectionCheck(view);if(check)box.append(el('span','review-state '+check.tone,check.label));
    body.append(box);
    const draft=agentDraftJudgeText(view);
    if(draft){
      const draftBox=el('section','review-missing packet-judge');
      draftBox.append(el('h4','',draft.title));
      if(draft.score!=null)draftBox.append(el('p','',`초안 검증 점수 ${draft.score}점`));
      draftBox.append(el('p','review-source-notice','에이전트가 조사 당시 초안을 평가한 결과입니다.'));
      body.append(draftBox);
    }
  }
  renderSections(view,body){
    for(const group of packetSections(view)){
      const folded=group.key==='path'||group.key==='facts',box=el(folded?'details':'section','packet-group');
      if(folded){box.append(el('summary','',`${group.heading} · ${group.rows.length}줄`));}else box.append(el('h4','',group.heading));
      const list=el('ul','packet-lines');
      for(const line of group.rows){
        const item=el('li',line.kind==='quote'?'packet-quote':'');item.append(el('span','',line.text));
        const ids=[...(line.factIds||[]),...(line.chunkIds||[])];
        if(ids.length){const tags=el('span','packet-ids');for(const id of ids)tags.append(el('code','',id));item.append(tags);}
        list.append(item);
      }
      box.append(list);body.append(box);
    }
    if(!packetSections(view).length)body.append(el('p','review-source-notice','이 묶음에는 조사 결과 절이 없습니다. 게이트에서 닫혔거나 조사를 거치지 않은 건일 수 있습니다.'));
  }
  renderNotes(view,body){
    const notes=modelNotes(view);if(!notes.length)return;
    const box=el('details','review-raw');box.append(el('summary','',`검증하지 않은 모델 메모 · ${notes.length}개`));
    box.append(el('p','review-source-notice','모델이 쓴 문장 그대로이며 초안·조사 절·Judge 입력에 들어가지 않았습니다. 참고용으로만 읽어 주세요.'));
    const list=el('ul','packet-lines');for(const note of notes)list.append(el('li','',`${note.step!=null?`${note.step}단계 · `:''}${note.rationale}`));box.append(list);body.append(box);
  }
  renderExpanded(view,body){
    const rows=expandedTransactions(view);if(!rows.length)return;
    const box=el('details','review-raw');box.append(el('summary','',`조사에서 인용한 추가 조회 거래 · ${rows.length}건`));
    box.append(el('p','review-source-notice','조사 중 계좌를 더 조회해 얻은 거래입니다. 원본 DB와 대조하지 않았고 이 그래프에는 없을 수 있습니다.'));
    for(const edge of rows){const item=el('article','review-source');item.append(el('strong','',edge.txId),el('p','',edge.timestamp?timeText(edge.timestamp):''),el('p','review-route',`${edge.fromAccountKey} → ${edge.toAccountKey}`),el('p','review-resolved-amount',amountText(edge.amountPaid,edge.paymentCurrency)));box.append(item);}
    body.append(box);
  }
}
