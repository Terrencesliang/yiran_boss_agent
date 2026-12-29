
/* Versioned, job-scoped shadow settings. Drafts stay local until explicit save. */
const xpApi=data=>post("/api/experience",data);
const xpDrafts=new Map();
const xpSlotJobId=slot=>slot?.dataset?.xpJob || slot?.dataset?.job || "";
const xpSlots=()=>[...document.querySelectorAll("#experience-slot[data-job], #xp-manage-slot[data-xp-job]")];
const xpButton=(action,text)=>'<button type="button" class="button is-small" data-xp="'+action+'">'+text+'</button>';
const xpInput=(key,title,value)=>'<label class="xp-field"><span>'+title+'</span><input data-key="'+key+'" value="'+escape(Array.isArray(value)?value.join("，"):value || "")+'"></label>';
const xpStrictness=[["strict","严格"],["standard","标准（推荐）"],["loose","宽松"]];
const xpStrictHint={strict:"只接受直接证据，不给同义说法放宽。",standard:"认可同义说法，如“天猫店长”。",loose:"额外接受相近业务与部分职责。"};
const xpDefaults=[
  {key:"platform",name:"平台",concepts:["天猫"],aliases:["天猫店铺","天猫店","天猫平台"]},
  {key:"role",name:"角色",concepts:["店铺运营"],aliases:["运营","店长","电商运营"]},
  {key:"duty",name:"职责",concepts:["店铺运营"],aliases:["推广投放","直通车","数据复盘"]},
  {key:"object",name:"对象",concepts:["店铺"],aliases:["网店","旗舰店"]},
];
const xpDimByKey=key=>xpDefaults.find(d=>d.key===key);
const xpDimKey=(d,index)=>{const hit=xpDefaults.find(x=>x.name===(d?.name||""));return hit?hit.key:"custom"+index;};
const xpDraft=slot=>xpDrafts.get(xpSlotJobId(slot));
const xpActive=slot=>Math.min(Number(slot.dataset.xpActive||0)||0,Math.max(0,(xpDraft(slot)?.policies?.length||1)-1));
const xpPolicy=slot=>xpDraft(slot)?.policies[xpActive(slot)];
const xpDurationText=policy=>{
  for(const d of policy?.dimensions || []){
    for(const name of ["职责","要求","经验"]){
      if((d.name||"").includes(name)){const m=String(d.concepts?.[0]||"").match(/\d+\s*(?:个月|年)/);if(m)return m[0];}
    }
  }
  return "";
};
const xpSampleRows=(policy,offset=0)=>{
  const dims=policy?.dimensions || [];
  const req=dims.filter(d=>d.requirement==="required").map(d=>d.name).filter(Boolean);
  const banned=dims.filter(d=>d.requirement==="off").map(d=>d.name).filter(Boolean);
  const rel=policy?.related_concepts || [];
  const all=[];
  if(rel[0])all.push({t:rel[0],s:"属于相近业务",bad:true});
  if(banned[0])all.push({t:"仅"+banned[0]+"方向",s:"属于不认定范围",bad:true});
  if(req.length)all.push({t:(policy?.target_experience||"相关经验"),s:"未明确"+req.slice(0,2).join("、"),bad:"待核实"});
  all.push({t:policy?.target_experience || "相关经验",s:"负责该岗位的日常工作",bad:false});
  const start=offset%all.length;
  const rows=all.slice(start).concat(all.slice(0,start));
  // 保证「计入」行始终存在
  if(!rows.some(r=>!r.bad) && all.some(r=>!r.bad))rows[rows.length-1]={t:policy?.target_experience||"相关经验",s:"负责该岗位的日常工作",bad:false};
  return rows.slice(0,3);
};
const xpRowHtml=row=>{
  const tag=row.bad==="待核实"?'<span class="xp-tag is-warn">? 待核实</span>':row.bad?'<span class="xp-tag is-off">− 不计入</span>':'<span class="xp-tag is-on">✓ 计入</span>';
  return '<div class="xp-sample-row"><div class="xp-sample-t">'+escape(row.t||"示例")+'</div><div class="xp-sample-s">'+escape(row.s||"")+'</div>'+tag+'</div>';
};
const xpSampleDialog=job_id=>{
  const policy=xpDraftFor(job_id)?.policies?.[0];
  let dialog=$("#xp-sample-dialog");
  if(!dialog){dialog=document.createElement("dialog");dialog.id="xp-sample-dialog";dialog.className="xp-dialog";document.body.appendChild(dialog);}
  dialog.innerHTML=(policy&&policy.target_experience
    ? '<h3>'+escape(policy.target_experience)+' · 样例</h3>'+
      '<p class="xp-help">以下样例根据当前标准实时生成，用来快速核对认定边界。</p>'+
      '<div class="xp-sample-list">'+xpSampleRows(policy).map(xpRowHtml).join("")+'</div>'
    : '<h3>还没有经验标准</h3><p class="xp-help">请先在左侧填写「目标经验」与「认定描述」。</p>')+
    '<div class="xp-dialog-foot"><button type="button" class="button is-primary" data-xp-close>关闭</button></div>';
  dialog.showModal();
};
const xpDraftFor=job_id=>xpDrafts.get(job_id);
function xpEdit(slot,draft,message=""){
  const open=slot.querySelector("details")?.open;
  const expanded=slot.querySelector("[data-advanced][open]")?.closest("[data-policy]")?.dataset.policy;
  const active=xpActive(slot);
  const i=Math.min(active,draft.policies.length?draft.policies.length-1:0);
  const policy=draft.policies[i] || {target_experience:"",description:"",strictness:"standard",dimensions:[],related_concepts:[],exclusions:[]};
  slot.innerHTML='<details class="xp-panel" '+(open?'open':'')+'>'+
    '<summary class="xp-sheet-head">'+
      '<span class="xp-head-main"><span class="xp-icon" aria-hidden="true">⚙</span>'+
        '<span class="xp-title">相关经验认定标准</span>'+
        '<span class="xp-badge '+(draft.enabled?'is-on':'is-off')+'">'+(draft.enabled?'已启用':'未启用')+'</span>'+
        (draft.version?'<span class="xp-ver">v'+escape(String(draft.version))+'</span>':"")+'</span>'+
      '<span class="xp-head-tools">'+xpButton("history","历史版本")+xpButton("more","更多")+'</span>'+
    '</summary>'+
    '<div class="xp-body">'+
      '<div class="xp-enable-row"><label class="xp-switch"><input type="checkbox" data-key="enabled" '+(draft.enabled?'checked':'')+'><span>启用自定义经验认定</span></label><span class="xp-enable-hint">启用后，正式筛选按此标准逐段判定并累加相关年限</span></div>'+
      '<div class="xp-more" data-xp-more hidden><button type="button" class="xp-more-item" data-xp="default">恢复默认</button><button type="button" class="xp-more-item" data-xp="more">版本记录</button><button type="button" class="xp-more-item is-danger" data-xp="remove">移除当前经验</button></div>'+
      '<div class="xp-tabs" role="tablist">'+
        draft.policies.map((p,j)=>'<button type="button" role="tab" class="xp-tab '+(j===i?'is-active':'')+'" data-xp-tab="'+j+'">'+escape(p.target_experience||"（未命名经验）")+'</button>').join("")+
        '<button type="button" class="xp-tab xp-tab-add" data-xp="add">＋ 添加经验</button>'+
      '</div>'+
      (draft.policies.length?
      '<div class="xp-cols">'+
        '<div class="xp-col-left"><section class="xp-card" data-policy="'+i+'">'+
            '<div class="xp-card-top">'+
              xpButton("generate","从招聘要求同步")+
              '<label class="xp-field xp-target"><span class="xp-label">目标经验</span><input data-key="target_experience" placeholder="如：天猫运营" value="'+escape(String(policy.target_experience||""))+'"></label>'+
              '<span class="xp-duration-pill" data-xp-duration>'+escape(xpDurationText(policy))+'</span>'+
            '</div>'+
            '<div class="xp-field xp-desc-field"><span class="xp-label">哪段经历算？</span>'+
              '<textarea rows="3" data-key="description" data-xp-description placeholder="描述哪些岗位或职责算这类经验，哪些不算">'+escape(policy.description||"")+'</textarea>'+
            '</div>'+
            '<div class="xp-field"><span class="xp-label">认定方式</span>'+
              '<div class="xp-strict">'+xpStrictness.map(([v,t])=>'<label class="xp-radio"><input type="radio" name="xp-strict-'+i+'" data-key="strictness" value="'+v+'" '+(policy.strictness===v?'checked':'')+'><span>'+t+'</span></label>').join("")+'</div>'+
              '<p class="xp-hint" data-xp-strict-hint>'+escape(xpStrictHint[policy.strictness]||xpStrictHint.standard)+'</p>'+
            '</div>'+
            '<div class="xp-adv">'+
              '<details class="xp-advanced" data-advanced '+(expanded==i?'open':'')+'><summary>高级设置 <span class="xp-adv-sub">维度 / 排除条件</span></summary>'+
                (policy.dimensions.length?policy.dimensions.map((d,di)=>{
                  const key=xpDimKey(d,di),def=xpDimByKey(key)||xpDefaults[0];
                  return '<div class="xp-dim-row" data-dim="'+di+'">'+
                    '<select data-key="key" class="xp-dim-key">'+xpDefaults.map(o=>'<option value="'+o.key+'" '+(key===o.key?'selected':'')+'>'+o.name+'</option>').join("")+'<option value="custom" '+(key.startsWith("custom")?'selected':'')+'>自定义…</option></select>'+
                    '<div class="xp-dim-seg" role="radiogroup" aria-label="'+escape(def.name)+'">'+[["required","必须满足"],["supporting","辅助判断"],["off","不限制"]].map(([v,t])=>'<button type="button" class="xp-seg '+(d.requirement===v?'is-active':'')+'" data-dim-req="'+v+'">'+t+'</button>').join("")+'</div>'+
                    '<button type="button" class="xp-icon-btn" data-xp="removeDim" title="删除该维度">✕</button></div>'+
                    '<div class="xp-dim-sub"><span>等价表达</span><input data-key="aliases" value="'+escape(Array.isArray(d.aliases)?d.aliases.join("、"):d.aliases || "")+'" placeholder="如 '+escape((def.aliases||[]).slice(0,2).join("、"))+'"></div>';
                }).join(""):'<p class="xp-hint">暂无维度，可点击下方「添加维度」配置必须满足 / 辅助判断的语义条件。</p>')+
                '<div class="xp-adv-actions">'+xpButton("addDim","＋ 添加维度")+'</div>'+
                '<div class="xp-field-row">'+xpInput("related_concepts","宽松模式允许的相近业务",policy.related_concepts)+xpInput("exclusions","排除条件",policy.exclusions)+'</div>'+
              '</details>'+
            '</div>'+
          '</section></div>'+
        '<aside class="xp-col-right" data-policy="'+i+'">'+
          '<div class="xp-preview-head"><span class="xp-preview-title"><span class="xp-eye" aria-hidden="true">◎</span> 认定效果预览</span>'+
            '<span class="xp-preview-tools">'+xpButton("resample","换一组示例")+'</span></div>'+
          '<div class="xp-sample-list" data-xp-samples>'+xpSampleRows(policy,Number(slot.dataset.xpSampleOffset||0)).map(xpRowHtml).join("")+'</div>'+
          xpButton("try","试一段简历")+
        '</aside>'+
      '</div>'
      : '<div class="xp-empty">还没有经验标准。点击「从招聘要求同步」或「添加经验」开始配置。</div>')+
      '<div class="xp-sheet-foot">'+
        '<span class="xp-foot-note"><span class="xp-info" aria-hidden="true">ⓘ</span> 仅累计计入的月份，保存后需重新筛选。</span>'+
        '<span class="xp-foot-actions"><span class="xp-status" role="status">'+escape(message)+'</span>'+
          (draft.policies.length?xpButton("cancel","取消"):"")+xpButton("save","保存岗位标准")+'</span>'+
      '</div>'+
    '</div></details>';
}
async function xpMount(){
  // 支持两处挂载点：招聘任务页(#experience-slot，data-job=job_id) 与岗位管理编辑页(#xp-manage-slot，data-xp-job=job_id)
  for(const slot of xpSlots()){
    if(slot.dataset.loaded)continue;
    const job_id=xpSlotJobId(slot);
    slot.dataset.loaded="1";
    if(!job_id){
      slot.innerHTML='<p class="xp-empty">该岗位尚未同步到 BOSS 职位管理，或存在同名岗位，无法配置经验认定标准。请先在「招聘任务」页同步岗位后再来配置。</p>';
      continue;
    }
    try{
      if(!xpDrafts.has(job_id))xpDrafts.set(job_id,await xpApi({job_id}));
      xpEdit(slot,xpDrafts.get(job_id));
    }catch(e){slot.textContent=e.message;}
  }
}
new MutationObserver(xpMount).observe(document.body,{childList:true,subtree:true});
xpMount();
const xpRefresh=slot=>{
  const s=slot.querySelector('[role="status"]');
  if(s)s.textContent="有未保存的修改";
};
const xpLive=slot=>{
  const policy=xpPolicy(slot);
  if(!policy)return;
  slot.querySelectorAll("[data-xp-duration]").forEach(el=>el.textContent=xpDurationText(policy));
  slot.querySelectorAll("[data-xp-samples]").forEach(el=>el.innerHTML=xpSampleRows(policy,Number(slot.dataset.xpSampleOffset||0)).map(xpRowHtml).join(""));
  const hint=slot.querySelector("[data-xp-strict-hint]");
  if(hint)hint.textContent=xpStrictHint[policy.strictness]||xpStrictHint.standard;
  const ta=slot.querySelector("[data-xp-description]");
  if(ta&&ta.scrollHeight>ta.clientHeight+4){ta.style.height="auto";ta.style.height=ta.scrollHeight+"px";}
};
document.addEventListener("input",event=>{
  const slot=event.target.closest("#experience-slot, #xp-manage-slot");
  if(!slot)return;
  const field=event.target,key=field.dataset.key;
  if(!key)return;
  const draft=xpDraft(slot);
  if(!draft)return;
  const p=xpPolicy(slot);
  const dimEl=field.closest("[data-dim]");
  const obj=dimEl?p.dimensions[Number(dimEl.dataset.dim)]:p || draft;
  if(key==="key"&&dimEl){
    const di=Number(dimEl.dataset.dim),def=xpDimByKey(field.value);
    const cur=p.dimensions[di];
    p.dimensions[di]={name:def?def.name:(cur.name||"自定义维度"),
      concepts:def?def.concepts.slice():(cur.concepts?.length?cur.concepts:[""]),
      aliases:def?def.aliases.slice():(cur.aliases||[]),requirement:cur.requirement};
  }else{
    obj[key]=key==="enabled"?field.checked:
      Array.isArray(obj[key])?field.value.split(/[,，、\n]/).map(x=>x.trim()).filter(Boolean):field.value;
  }
  xpRefresh(slot);xpLive(slot);
  if(key==="enabled" && field.checked && !draft.policies.length && combinedRequest().trim() && workspace.mode!=="mock")
    slot.querySelector('[data-xp="generate"]').click();
});
document.addEventListener("change",event=>{
  const slot=event.target.closest("#experience-slot, #xp-manage-slot");
  if(!slot)return;
  const field=event.target;
  if(field.dataset.key==="strictness"){
    const p=xpPolicy(slot);
    if(!p)return;
    p.strictness=field.value;
    xpRefresh(slot);xpLive(slot);
  }
});
document.addEventListener("click",async event=>{
  const slot0=event.target.closest("#experience-slot, #xp-manage-slot");
  if(!slot0)return;
  const draft=xpDraft(slot0);
  if(!draft)return;
  const tab=event.target.closest("[data-xp-tab]");
  if(tab){
    const open=slot0.querySelector("details")?.open;
    slot0.dataset.xpActive=tab.dataset.xpTab;
    xpEdit(slot0,draft);
    const d=slot0.querySelector("details");
    if(d&&open)d.open=true;
    return;
  }
  const seg=event.target.closest("[data-dim-req]");
  if(seg){
    const dimEl=seg.closest("[data-dim]"),di=Number(dimEl.dataset.dim);
    const p=xpPolicy(slot0);
    if(!p)return;
    const open=slot0.querySelector("details")?.open;
    p.dimensions[di].requirement=seg.dataset.dimReq;
    xpEdit(slot0,draft);
    const d=slot0.querySelector("details");
    if(d&&open)d.open=true;
    const adv=slot0.querySelector("[data-advanced]");
    if(adv)adv.open=true;
    return;
  }
  if(event.target.closest("[data-xp-close]")){const dlg=$("#xp-sample-dialog");if(dlg)dlg.close();return;}
  const button=event.target.closest("[data-xp]");
  const inMore=button&&button.closest("[data-xp-more]");
  const m=slot0.querySelector("[data-xp-more]");
  if(m && !m.hidden && !inMore && !(button&&button.dataset.xp==="more"))m.hidden=true;
  if(!button){
    if(event.target.closest(".xp-head-tools")&&m){m.hidden=!m.hidden;return;}
    return;
  }
  const slot=button.closest("#experience-slot, #xp-manage-slot");
  const action=button.dataset.xp;
  const i=xpActive(slot);
  const p=draft.policies[i];
  let message="草稿，保存后生效";
  try{
    if(action==="add"){
      const name=prompt("新经验名称，如：天猫店铺运营") || "";
      if(!name.trim())return;
      draft.policies.push({target_experience:name.trim(),description:"",strictness:"standard",dimensions:[],related_concepts:[],exclusions:[]});
      slot.dataset.xpActive=draft.policies.length-1;
    }
    if(action==="remove"&&confirm("移除这条经验标准？")){draft.policies.splice(i,1);slot.dataset.xpActive=0;}
    if(action==="addDim"){
      const known=new Set(p.dimensions.map(d=>d.name));
      const def=xpDefaults.find(d=>!known.has(d.name));
      const custom=!def;
      p.dimensions.push({name:custom?"自定义维度":def.name,concepts:custom?[""]:def.concepts.slice(),
        aliases:custom?[]:def.aliases.slice(),requirement:"supporting"});
      xpEdit(slot,draft,message);
      const d=slot.querySelector("details");if(d)d.open=true;
      const adv=slot.querySelector("[data-advanced]");if(adv)adv.open=true;
      return;
    }
    if(action==="removeDim"){
      p.dimensions.splice(Number(button.closest("[data-dim]").dataset.dim),1);
      xpEdit(slot,draft,message);
      const d=slot.querySelector("details");if(d)d.open=true;
      const adv=slot.querySelector("[data-advanced]");if(adv)adv.open=true;
      return;
    }
    if(action==="default"){if(!confirm("恢复默认会清空当前已配置的经验标准（未保存前不影响线上），确定继续？"))return;Object.assign(draft,{enabled:false,policies:[]});}
    if(action==="more"){const r=await xpApi({action:"history",job_id:xpSlotJobId(slot)});
      const list=(r.history||[]).map(h=>"v"+h.version+(h.enabled?" 已启用":"")+" · "+(h.policies||[]).map(x=>x.target_experience).join("、")).join("\n");
      alert(list?"历史版本：\n"+list:"暂无历史版本");return;}
    if(action==="cancel"){delete slot.dataset.loaded;xpDrafts.delete(xpSlotJobId(slot));slot.querySelector("details")?.remove();xpMount();return;}
    if(action==="try"){xpSampleDialog(xpSlotJobId(slot));return;}
    if(action==="resample"){slot.dataset.xpSampleOffset=String((Number(slot.dataset.xpSampleOffset||0)+1)%3);xpLive(slot);return;}
    if(action==="history"){
      const {history}=await xpApi({action,job_id:xpSlotJobId(slot)});
      const v=prompt("输入需要恢复的版本号 "+history.map(h=>h.version).join("、"));
      const old=history.find(h=>h.version===Number(v));
      if(!old)return;
      Object.assign(draft,old,{version:draft.version});
    }
    if(action==="generate"){
      const text=combinedRequest(),original=JSON.stringify(draft);
      if(!text.trim())throw Error("请先填写招聘要求");
      if(draft.policies.length && !confirm("用新建议替换当前草稿？"))return;
      button.disabled=true;
      slot.querySelector('[role="status"]').textContent="正在提取经验要求…";
      const result=await xpApi({action,job_id:xpSlotJobId(slot),text});
      if(!slot.isConnected || text!==combinedRequest() || original!==JSON.stringify(draft))throw Error("输入已变化，请重新生成");
      draft.policies=result.policies;
      slot.dataset.xpActive=0;
      message=draft.policies.length?"请核对建议后保存":"未提取到年限要求";
    }
    if(action==="save"){
      const sent=JSON.stringify(draft);
      const saved=await xpApi({action,job_id:xpSlotJobId(slot),...draft});
      const changed=sent!==JSON.stringify(draft);
      draft.version=saved.version;
      if(state.job===xpSlotJobId(slot))scheduleTaskParse(false);
      message=changed?"提交后又有修改，请再次保存":"已保存，请重新解析招聘要求";
    }
    const keepOpen=slot.querySelector("details")?.open;
    xpEdit(slot,draft,message);
    const d=slot.querySelector("details");if(d&&keepOpen)d.open=true;
  }catch(e){button.disabled=false;const st=slot.querySelector('[role="status"]');if(st)st.textContent=e.message;}
});
const xpNames={RULE:"确定性规则",ALIAS:"等价语义归一化",AI_SEMANTIC:"AI 语义认定",HUMAN:"人工确认",
  MATCH:"相关",NO_MATCH:"不相关",UNKNOWN:"待核实",CONFLICT:"冲突",PASS:"符合",FAIL:"不符合"};
function xpEvidence(r){
  const ranges=r.evidence.map(e=>[e.start-r.offset,e.end-r.offset]).sort((a,b)=>a[0]-b[0]);
  let end=0,html="";
  for(const [a,b] of ranges){
    if(a<end)continue;
    html+=escape(r.text.slice(end,a))+"<mark>"+escape(r.text.slice(a,b))+"</mark>";
    end=b;
  }
  return (html+escape(r.text.slice(end))).replaceAll("\n","<br>");
}
function experiencePanel(row){
  const x=row.experience_shadow;
  if(!x)return "";
  const op={gte:"≥",lte:"≤",gt:">",equals:"=",between:"区间 "};
  return '<section class="candidate-card"><h3>相关经验 · 按经验认定标准判定 v'+escape(x.version || "")+'</h3>'+
    '<p class="muted">按 HR 填写的经验认定标准逐段判定并累加相关年限，结果即正式判定。</p>'+
    (x.results.length?"":escape(x.error || "未绑定到同名经验年限条件，请核对目标名称"))+
    x.results.map((v,i)=>'<details data-result="'+i+'"><summary>'+escape(v.target)+' '+op[v.rule.operator]+
      escape(String(v.rule.value))+' 个月 · 已确认 '+v.confirmed_months+' 个月 · 待核实新增上限 '+
      (v.possible_months===null?"未知":Number((v.possible_months-v.confirmed_months).toFixed(3))+" 个月")+' · '+xpNames[v.status]+'</summary>'+
      '<p>判定结果 '+escape(xpNames[v.status])+'</p>'+
      (v.calculation==="anniversary"?"<p>按日去重，依据自然月周年折算</p>":"")+
      (v.declaration?'<p>'+v.declaration.map(e=>'<mark>'+escape(e.quote)+'</mark>').join(" · ")+'</p>':"")+
      (v.incomplete || (!v.declaration && !v.segments.length)?'<p>工作时间或采集信息不完整</p>':'')+
      v.segments.map((r,j)=>'<article data-segment="'+j+'"><h4>'+escape(r.title || "职位待核实")+" · "+escape(r.date)+
      ' · 计入 '+r.counted+' 个月</h4><p>'+xpNames[r.decision]+" · "+xpNames[r.recognition_source]+" · "+escape(r.reason)+
      (r.partial?" · "+escape(r.partial):"")+'</p>'+
      (r.machine?'<p>原判 '+xpNames[r.machine.decision]+" · "+escape(r.machine.reason)+'</p>':'')+
      '<details><summary>查看原始工作经历 · '+escape(r.source)+'</summary><p>'+xpEvidence(r)+'</p></details>'+
      Object.entries({MATCH:"本次相关",NO_MATCH:"本次不相关",time:"修改有效时间",RESET:"恢复机器判断",include:"添加到岗位标准",exclude:"添加到排除标准"})
        .map(([key,name])=>'<button type="button" class="button is-small" data-correct="'+key+'">'+name+'</button>').join("")+
      '</article>').join("")+'</details>').join("")+
      (x.events?.length?'<details><summary>人工修改记录</summary>'+x.events.map(e=>'<p>v'+e.version+' · 第'+(e.segment+1)+'段 '+escape(e.reason)+'</p>').join("")+'</details>':'')+'</section>';
}
document.addEventListener("click",async event=>{
  const button=event.target.closest("[data-correct]");
  if(!button)return;
  const row=reviewState.detail.candidate, x=row.experience_shadow,mode=button.dataset.correct;
  const data={run:reviewState.run,cid:row.candidate_id,result:Number(button.closest("[data-result]").dataset.result),
    segment:Number(button.closest("[data-segment]").dataset.segment),version:x.events.length};
  try{
    if(["include","exclude"].includes(mode)){
      const {current,job_id,concept,samples,target}=await xpApi({...data,action:"suggest",mode});
      const policy=current.policies.find(p=>p.target_experience===target);
      if(!policy)throw Error("当前标准已变更，请核对岗位");
      if(!confirm((mode==="exclude"?"新增排除项":"新增辅助判断项")+"「"+concept+"」\n可能影响的历史样本（含该表达或原文职责短语） "+
          samples.length+" 份\n"+samples.slice(0,12).join("\n")+"\n确认另存新版本？"))return;
      if(mode==="exclude")policy.exclusions.push(concept);
      else policy.dimensions.push({name:"复核建议 "+concept,requirement:"supporting",concepts:[concept],aliases:[]});
      await xpApi({...current,job_id,action:"save"});
      xpDrafts.delete(job_id);
      if(state.job===job_id){
        scheduleTaskParse(false);
        for(const sl of xpSlots()){delete sl.dataset.loaded;} xpMount();
      }
      alert("已保存新版本，历史判定不变");
      return;
    }
    const partial=mode==="time"?prompt("输入任期内有效区间，如 2023.01-2023.06"):"";
    if(mode==="time" && !partial)return;
    const reason=prompt("请填写本次复核依据");
    if(!reason)return;
    await xpApi({...data,action:"correct",decision:mode==="time"?"MATCH":mode,partial,reason});
    if(reviewState.run===data.run && reviewState.detail?.candidate===row)await showReviewCandidate(data.cid);
  }catch(e){alert(e.message);}
});
