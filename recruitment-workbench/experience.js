
/* Versioned, job-scoped shadow settings. Drafts stay local until explicit save. */
const xpApi=data=>post("/api/experience",data);
const xpDrafts=new Map();
const xpSlotJobId=slot=>slot?.dataset?.xpJob || slot?.dataset?.job || "";
const xpButton=(action,text)=>'<button type="button" class="button is-small" data-xp="'+action+'">'+text+'</button>';
const xpInput=(key,title,value)=>'<label class="xp-field"><span>'+title+'</span><input data-key="'+key+'" value="'+escape(Array.isArray(value)?value.join("，"):value || "")+'"></label>';
const xpSelect=(key,value,options)=>'<select data-key="'+key+'">'+reviewOptions(options,value)+'</select>';
const xpDim=(d,i)=>'<div class="xp-dim" data-dim="'+i+'">'+
  '<label class="xp-field"><span>维度</span><input data-key="name" placeholder="如 平台 / 职责" value="'+escape(d.name||"")+'"></label>'+
  xpSelect("requirement",d.requirement,[["required","必须满足"],["supporting","辅助判断"],["off","不限制"]])+
  xpInput("concepts","概念",d.concepts)+xpInput("aliases","等价表达",d.aliases)+xpButton("removeDim","删除")+'</div>';
function xpEdit(slot,draft,message=""){
  const open=slot.querySelector("details")?.open;
  const expanded=slot.querySelector("[data-advanced][open]")?.closest("[data-policy]").dataset.policy;
  const on=draft.enabled;
  slot.innerHTML='<details class="xp-panel task-policy-block" '+(open?'open':'')+'>'+
    '<summary class="xp-panel-head"><span class="xp-title">相关经验认定标准</span>'+
      '<span class="xp-badge '+(on?'is-on':'is-off')+'">'+(on?'已启用':'未启用')+'</span>'+
      '<span class="xp-ver">v'+escape(String(draft.version))+'</span></summary>'+
    '<p class="xp-help">由 HR 填写「哪些经历算作该经验」。启用后，正式筛选会按此标准逐段判定相关年限并累加——满足标准的经历计入，不满足的不计入。离线演示只运行本地规则，在线模式会把脱敏任职段发给已配置的模型。每项内容用逗号分隔。</p>'+
    '<div class="xp-toolbar">'+
      '<label class="xp-switch"><input type="checkbox" data-key="enabled" '+(on?'checked':'')+'><span>启用自定义经验认定</span></label>'+
      '<div class="xp-actions">'+xpButton("generate","✦ AI 自动生成")+xpButton("add","＋ 添加经验")+xpButton("default","恢复默认")+xpButton("history","历史版本")+'</div>'+
    '</div>'+
    (draft.policies.length ? draft.policies.map((p,i)=>'<section class="xp-card" data-policy="'+i+'">'+
        '<div class="xp-card-head">'+
          '<label class="xp-field is-grow"><span>目标经验</span><input data-key="target_experience" placeholder="如：天猫运营" value="'+escape(Array.isArray(p.target_experience)?p.target_experience.join("，"):p.target_experience || "")+'"></label>'+
          '<label class="xp-field"><span>严格程度</span>'+xpSelect("strictness",p.strictness,[["strict","严格"],["standard","标准"],["loose","宽松"]])+'</label>'+
          xpButton("remove","移除")+
        '</div>'+
        '<label class="xp-field is-block"><span>认定描述</span><textarea rows="2" data-key="description" placeholder="说明哪些岗位或职责算这类经验，哪些不算">'+escape(p.description)+'</textarea></label>'+
        '<details class="xp-advanced" data-advanced '+(expanded==i?'open':'')+'><summary>高级语义配置（维度 / 排除项）</summary>'+
          (p.dimensions.length?p.dimensions.map(xpDim).join(""):'<p class="xp-hint">暂无维度，可点击下方「添加维度」配置必须满足 / 辅助判断的语义条件。</p>')+
          '<div class="xp-adv-actions">'+xpButton("addDim","＋ 添加维度")+'</div>'+
          '<div class="xp-field-row">'+xpInput("related_concepts","宽松模式允许的相近业务",p.related_concepts)+xpInput("exclusions","排除条件",p.exclusions)+'</div>'+
        '</details></section>').join("")
      : '<div class="xp-empty">还没有认经验标准。点击「AI 自动生成」或「添加经验」开始配置。</div>')+
    '<div class="xp-footer">'+xpButton("save","保存岗位标准")+' <span class="xp-status" role="status">'+escape(message)+'</span></div></details>';
}
async function xpMount(){
  // 支持两处挂载点：招聘任务页(#experience-slot，data-job=job_id) 与岗位管理编辑页(#xp-manage-slot，data-xp-job=job_id)
  const slots=[...document.querySelectorAll("#experience-slot[data-job], #xp-manage-slot[data-xp-job]")];
  for(const slot of slots){
    if(slot.dataset.loaded)continue;
    const job_id=slot.dataset.xpJob || slot.dataset.job;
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
document.addEventListener("input",event=>{
  const slot=event.target.closest("#experience-slot, #xp-manage-slot");
  if(!slot)return;
  const field=event.target,key=field.dataset.key;
  if(!key)return;
  const draft=xpDrafts.get(xpSlotJobId(slot));
  const p=draft.policies[field.closest("[data-policy]")?.dataset.policy];
  const obj=field.closest("[data-dim]")?p.dimensions[field.closest("[data-dim]").dataset.dim]:p || draft;
  obj[key]=key==="enabled"?field.checked:Array.isArray(obj[key])?field.value.split(/[,，、\n]/).map(x=>x.trim()).filter(Boolean):field.value;
  slot.querySelector('[role="status"]').textContent="有未保存的修改";
  if(key==="enabled" && field.checked && !draft.policies.length && combinedRequest().trim() && workspace.mode!=="mock")
    slot.querySelector('[data-xp="generate"]').click();
});
document.addEventListener("click",async event=>{
  const button=event.target.closest("[data-xp]");
  if(!button)return;
  const slot=button.closest("#experience-slot, #xp-manage-slot"),action=button.dataset.xp;
  const job_id=xpSlotJobId(slot),draft=xpDrafts.get(job_id);
  const i=button.closest("[data-policy]")?.dataset.policy,p=draft.policies[i];
  let message="草稿，保存后生效";
  try{
    if(action==="add")draft.policies.push({target_experience:"",description:"",strictness:"standard",dimensions:[],related_concepts:[],exclusions:[]});
    if(action==="remove")draft.policies.splice(i,1);
    if(action==="addDim")p.dimensions.push({name:"",concepts:[],aliases:[],requirement:"required"});
    if(action==="removeDim")p.dimensions.splice(button.closest("[data-dim]").dataset.dim,1);
    if(action==="default")Object.assign(draft,{enabled:false,policies:[]});
    if(action==="history"){
      const {history}=await xpApi({action,job_id});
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
      const result=await xpApi({action,job_id,text});
      if(!slot.isConnected || text!==combinedRequest() || original!==JSON.stringify(draft))throw Error("输入已变化，请重新生成");
      draft.policies=result.policies;
      message=draft.policies.length?"请核对建议后保存":"未提取到年限要求";
    }
    if(action==="save"){
      const sent=JSON.stringify(draft);
      const saved=await xpApi({action,job_id,...draft});
      const changed=sent!==JSON.stringify(draft);
      draft.version=saved.version;
      if(state.job===job_id)scheduleTaskParse(false);
      message=changed?"提交后又有修改，请再次保存":"已保存，请重新解析招聘要求";
    }
    xpEdit(slot,draft,message);
  }catch(e){button.disabled=false;slot.querySelector('[role="status"]').textContent=e.message;}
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
        for(const sl of document.querySelectorAll("#experience-slot, #xp-manage-slot")){delete sl.dataset.loaded;} xpMount();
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