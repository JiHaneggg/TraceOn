import {savedTime,historySaveState,HUMAN_REVIEW_LABELS} from './history-format.mjs';
const $=id=>document.getElementById(id);
function el(tag,cls,text){const node=document.createElement(tag);if(cls)node.className=cls;if(text!==undefined)node.textContent=text;return node;}
async function request(path,body){const response=await fetch(path,{cache:'no-store',...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});const data=await response.json();if(!response.ok)throw new Error(data.message||'저장 이력을 확인하지 못했습니다.');return data;}

export class HistoryPanel{
  constructor(current,onOpen){this.current=current;this.onOpen=onOpen;this.saving=false;this.loading=false;this.cursor=null;this.generation=0;
    $('history-save').addEventListener('click',()=>this.save());$('history-refresh').addEventListener('click',()=>this.reload());$('history-more').addEventListener('click',()=>this.reload(true));
    $('human-review-decision').addEventListener('change',()=>this.sync());
    $('human-review-note').addEventListener('input',()=>this.sync());
    this.sync();}
  sync(){
    const current=this.current(),status=historySaveState(current);
    const key=current.canRecord&&!current.payload?.history?current.reviewId:null;
    const decision=$('human-review-decision'),note=$('human-review-note');
    if(key!==this.decisionKey){this.decisionKey=key;decision.value='';note.value='';}
    $('human-review-form').hidden=!key;
    decision.disabled=this.saving||current.busy;
    note.disabled=decision.disabled||!decision.value;
    const include=Boolean(key&&decision.value);
    $('history-save').disabled=this.saving||!status.enabled||(include&&!note.value.trim());
    $('history-save').textContent=this.saving?'원본·근거 저장 중…':include?'사람 검토 결과와 초안 저장':status.label;
    const archived=current.payload?.history?.humanReview,display=$('human-review-archived');
    display.hidden=!archived;
    display.textContent=archived?`사람 검토 · ${HUMAN_REVIEW_LABELS[archived.decision]}\n${archived.note}`:'';
  }
  message(text,error=false){$('history-message').textContent=text;$('history-message').classList.toggle('history-error',error);}
  async save(){
    const current=this.current();if($('history-save').disabled)return;
    const body={snapshotId:current.payload.reviewSnapshotId,reviewId:current.reviewId||null};
    if(this.decisionKey&&$('human-review-decision').value)
      body.humanReview={decision:$('human-review-decision').value,note:$('human-review-note').value.trim()};
    this.saving=true;this.sync();this.message(current.reviewId?'거래·초안을 재검사하고 인용 원문을 함께 보관합니다.':'현재 그래프와 룰 결과를 저장합니다. RAG 초안은 포함되지 않습니다.');
    try{const result=await request('/api/history/save',body);
      await this.reload();this.message(`${result.created?'저장했습니다.':'같은 분석이 이미 저장되어 있습니다.'} ${result.history.hasReview?'초안·인용 원문 포함':'그래프·룰 결과만 저장'} · ${savedTime(result.history.savedAt)}`);
    }catch(error){this.message(error.message,true);}finally{this.saving=false;this.sync();}
  }
  async reload(append=false){
    if(append&&(!this.cursor||this.loading))return;
    const generation=++this.generation;this.loading=true;$('history-refresh').disabled=true;$('history-more').disabled=true;
    try{const result=await request('/api/history'+(append?'?cursor='+encodeURIComponent(this.cursor):''));if(generation!==this.generation)return;
      const list=$('history-list');if(!append)list.replaceChildren();$('history-count').textContent=`${result.total} / ${result.maxEntries}`;
      for(const row of result.items){const button=el('button','history-item');button.type='button';button.append(el('strong','',row.targetTxId),el('span','',`${savedTime(row.savedAt)} · ${row.transactions}거래 · 룰 ${row.ruleScore}점`),el('small','',`${row.hasReview?'초안·원문 포함':'그래프·룰만 저장'} · 추가 조회 ${row.additionalReadPages}회`));
        if(row.humanReview)button.append(el('small','',`사람 검토 · ${HUMAN_REVIEW_LABELS[row.humanReview.decision]}`));
        button.addEventListener('click',async()=>{button.disabled=true;try{await this.onOpen(row.historyId);this.message(`${row.targetTxId}의 저장 당시 결과를 열었습니다.`);}catch(error){this.message(error.message,true);}finally{button.disabled=false;}});list.append(button);}
      if(!result.total)list.append(el('p','history-empty','아직 저장한 분석이 없습니다. 거래를 조회한 뒤 저장해 주세요.'));
      this.cursor=result.nextCursor;$('history-more').hidden=!this.cursor;
    }catch(error){if(generation===this.generation)this.message(error.message,true);}
    finally{if(generation===this.generation){this.loading=false;$('history-refresh').disabled=false;$('history-more').disabled=false;}}
  }
}
