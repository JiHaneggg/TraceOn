import {savedTime,historySaveState,humanReviewLabel,DISPOSITION_LABELS} from './history-format.mjs';
import {decisionOptions} from './packet-format.mjs';
import {apiFetch} from './api.mjs';
import {classifyError} from './status.mjs';
const $=id=>document.getElementById(id);
function el(tag,cls,text){const node=document.createElement(tag);if(cls)node.className=cls;if(text!==undefined)node.textContent=text;return node;}
const request=(path,body)=>apiFetch(path,{body});

export async function readHistory(path, signal) {
  for (const delay of [0, 400, 1000]) {
    if (delay) await new Promise(resolve => setTimeout(resolve, delay));
    signal?.throwIfAborted();
    try {
      return await apiFetch(path, {signal});
    } catch (error) {
      if (error.status !== 429 || error.code !== 'history_busy' || delay === 1000) throw error;
    }
  }
}

export class HistoryPanel{
  constructor(current,onOpen){this.current=current;this.onOpen=onOpen;this.saving=false;this.loading=false;this.cursor=null;this.generation=0;
    $('history-save').addEventListener('click',()=>this.save());$('history-refresh').addEventListener('click',()=>this.reload());$('history-more').addEventListener('click',()=>this.reload(true));
    $('human-review-decision').addEventListener('change',()=>this.sync());
    $('human-review-note').addEventListener('input',()=>this.sync());
    this.sync();}
  sync(){
    const current=this.current(),status=historySaveState(current),packet=current.packet||{},hasReview=Boolean(current.reviewId);
    const key=current.canRecord&&!current.payload?.history&&(current.reviewId||packet.sha)?[current.reviewId,packet.sha].join(':'):null;
    const decision=$('human-review-decision'),note=$('human-review-note'),disposition=$('human-review-disposition');
    if(key!==this.decisionKey){this.decisionKey=key;decision.value='';note.value='';disposition.value='';}
    this.fillDecisions(key?decisionOptions(packet.view,hasReview):[],hasReview);
    $('human-review-form').hidden=!key;
    const hint=$('human-review-hint');hint.hidden=!(key&&!hasReview);
    hint.textContent=hint.hidden?'':'초안이 없는 조사 건은 수정 요청이나 반려를 선택할 수 있습니다. 검토한 거래의 판단은 거래 판단 항목에 기록합니다.';
    decision.disabled=this.saving||current.busy;
    note.disabled=decision.disabled||!decision.value;
    disposition.disabled=note.disabled;
    const include=Boolean(key&&decision.value);
    $('history-save').disabled=this.saving||!status.enabled||(include&&!note.value.trim());
    $('history-save').textContent=this.saving?'원본·근거 저장 중…':include?(hasReview?'사람 검토 결과와 초안 저장':'사람 검토 결과와 조사 묶음 저장'):status.label;
    const archived=current.payload?.history?.humanReview,display=$('human-review-archived');
    display.hidden=!archived;
    display.textContent=archived?[`사람 검토 · ${humanReviewLabel(archived.decision,current.payload.history.hasReview)}`,DISPOSITION_LABELS[archived.disposition],archived.note].filter(Boolean).join('\n'):'';
  }
  // 선택 가능한 결정만 보여 준다(초안 없는 조사 건은 승인 제외).
  fillDecisions(options,hasReview){
    const select=$('human-review-decision'),signature=options.map(row=>row.value).join(',')+(hasReview?':d':':p');
    if(select.dataset.signature===signature)return;
    const keep=select.value;select.dataset.signature=signature;select.replaceChildren(new Option('결정 없이 저장',''));
    for(const row of options)select.append(new Option(row.label,row.value));
    select.value=options.some(row=>row.value===keep)?keep:'';
  }
  message(text,error=false){$('history-message').textContent=text;$('history-message').classList.toggle('history-error',error);}
  async save(){
    const current=this.current();if($('history-save').disabled)return;
    const body={snapshotId:current.payload.reviewSnapshotId,reviewId:current.reviewId||null};
    if(current.packet?.sha)body.packetSha256=current.packet.sha;
    if(this.decisionKey&&$('human-review-decision').value){
      body.humanReview={decision:$('human-review-decision').value,note:$('human-review-note').value.trim()};
      const disposition=$('human-review-disposition').value;
      if(disposition)body.humanReview.disposition=disposition;
    }
    this.saving=true;this.sync();this.message(current.reviewId?'거래·초안을 재검사하고 인용 원문을 함께 보관합니다.':current.packet?.sha?'현재 그래프·룰 결과와 조사 묶음을 저장합니다. RAG 초안은 포함되지 않습니다.':'현재 그래프와 룰 결과를 저장합니다. RAG 초안은 포함되지 않습니다.');
    try{const result=await request('/api/history/save',body);
      await this.reload();this.message(`${result.created?'저장했습니다.':'같은 분석이 이미 저장되어 있습니다.'} ${result.history.hasReview?'초안·인용 원문 포함':result.history.agentPacketSha256?'그래프·룰 결과 저장':'그래프·룰 결과만 저장'}${result.history.agentPacketSha256?' · 조사 묶음 포함':''} · ${savedTime(result.history.savedAt)}`);
    }catch(error){this.message(classifyError(error).message,true);}finally{this.saving=false;this.sync();}
  }
  async reload(append=false){
    if(append&&(!this.cursor||this.loading))return;
    const generation=++this.generation;this.loading=true;$('history-refresh').disabled=true;$('history-more').disabled=true;
    try{const result=await readHistory('/api/history'+(append?'?cursor='+encodeURIComponent(this.cursor):''));if(generation!==this.generation)return;
      const list=$('history-list');if(!append)list.replaceChildren();$('history-count').textContent=`${result.total} / ${result.maxEntries}`;
      for(const row of result.items){const button=el('button','history-item');button.type='button';button.append(el('strong','',row.targetTxId),el('span','',`${savedTime(row.savedAt)} · ${row.transactions}거래 · 룰 ${row.ruleScore}점`),el('small','',`${row.hasReview?'초안·원문 포함':row.agentPacketSha256?'그래프·룰 저장':'그래프·룰만 저장'}${row.agentPacketSha256?' · 조사 묶음 포함':''} · 추가 조회 ${row.additionalReadPages}회`));
        if(row.humanReview)button.append(el('small','',`사람 검토 · ${humanReviewLabel(row.humanReview.decision,row.hasReview)}`));
        button.addEventListener('click',async()=>{button.disabled=true;try{await this.onOpen(row.historyId);this.message(`${row.targetTxId}의 저장 당시 결과를 열었습니다.`);}catch(error){this.message(classifyError(error).message,true);}finally{button.disabled=false;}});list.append(button);}
      if(!result.total)list.append(el('p','history-empty','아직 저장한 분석이 없습니다. 거래를 조회한 뒤 저장해 주세요.'));
      this.cursor=result.nextCursor;$('history-more').hidden=!this.cursor;
    }catch(error){if(generation===this.generation)this.message(classifyError(error).message,true);}
    finally{if(generation===this.generation){this.loading=false;$('history-refresh').disabled=false;$('history-more').disabled=false;}}
  }
}
