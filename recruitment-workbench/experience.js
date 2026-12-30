
/* Versioned, job-scoped shadow settings. Drafts stay local until explicit save. */
const xpApi=data=>post("/api/experience",data);
const xpDrafts=new Map();
const xpSlotJobId=slot=>slot?.dataset?.xpJob || slot?.dataset?.job || "";
const xpSlots=()=>[...document.querySelectorAll("#experience-slot[data-job], #xp-manage-slot[data-xp-job]")];
const xpBtn=(action,text)=>'<button type="button" class="button is-small" data-xp="'+action+'">'+text+'</button>';
const xpHdBtn=(action,text)=>'<button type="button" class="xp-tool-btn" data-xp="'+action+'">'+text+'</button>';
const xpMore=(action,text,danger)=>'<button type="button" class="xp-more-item'+(danger?' is-danger':'')+'" data-xp="'+action+'">'+text+'</button>';
const xpBlock=(title,no,body)=>'<div class="xp-block">'+
  '<div class="xp-block-head"><span class="xp-block-no">'+no+'</span><span class="xp-block-title">'+title+'</span><span class="xp-block-line"></span></div>'+body+'</div>';
const xpTemplate=()=>({target_experience:"",description:"",strictness:"standard",dimensions:[],related_concepts:[],exclusions:[]});
const xpQuick=(slot,name)=>{
  const draft=xpDraft(slot);
  if(!draft)return false;
  const hit=draft.policies.findIndex(x=>x.target_experience===name);
  if(hit>=0){slot.dataset.xpActive=hit;return true;}
  draft.policies.push({...xpTemplate(),target_experience:name,
    dimensions:[{name:"平台",concepts:["天猫"],aliases:["天猫店铺","天猫店"],requirement:"required"}]});
  slot.dataset.xpActive=draft.policies.length-1;
  return true;
};
const xpConfirm=async(slot,message,label="确定")=>{
  if(typeof confirmAction==="function")return Promise.resolve(confirmAction(message,label,"请确认操作"));
  return Promise.resolve(window.confirm(message));
};
async function xpHistory(slot){
  const job_id=xpSlotJobId(slot);
  const {history}=await xpApi({action:"history",job_id});
  const list=history||[];
  const dlg=$("#xp-history-dialog");
  if(!dlg){dlg=document.createElement("dialog");dlg.id="xp-history-dialog";dlg.className="xp-dialog";document.body.appendChild(dlg);}
  dlg.innerHTML='<h3>历史版本</h3>'+
    (list.length?'<div class="xp-history-list">'+list.map(h=>'<button type="button" class="xp-history-row" data-xp-restore="'+h.version+'"><span class="xp-history-v">v'+h.version+(h.enabled?' · 已启用':'')+'</span><span class="xp-history-name">'+escape((h.policies||[]).map(x=>x.target_experience).join("、")||"（空）")+'</span></button>').join("")+'</div>'
      :'<p class="xp-help">暂无历史版本。保存后会在这里保留每次记录。</p>')+
    '<div class="xp-dialog-foot"><button type="button" class="button is-primary" data-xp-close>关闭</button></div>';
  dlg._slot=slot;dlg._list=list;
  dlg.showModal();
}
async function xpRestore(version){
  const dlg=$("#xp-history-dialog");if(!dlg)return;
  const slot=dlg._slot,draft=xpDraft(slot),old=(dlg._list||[]).find(h=>h.version===Number(version));
  if(!draft||!old)return;
  if(draft.policies.length && !await xpConfirm(slot,"恢复 v"+old.version+" 会替换当前草稿，确定继续？","恢复"))return;
  Object.assign(draft,old,{version:draft.version});
  slot.dataset.xpActive=0;
  dlg.close();
  const open=slot.querySelector("details")?.open;
  xpEdit(slot,draft,"已恢复 v"+old.version+" 到当前草稿，请保存");
  const d=slot.querySelector("details");if(d&&open!==false)d.open=true;
}
const xpPlaceholder={target_experience:"",description:"",strictness:"standard",dimensions:[],related_concepts:[],exclusions:[]};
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
const xpTagHtml=row=>row.bad==="待核实"?'<span class="xp-tag is-warn">? 待核实</span>':row.bad?'<span class="xp-tag is-off">− 不计入</span>':'<span class="xp-tag is-on">✓ 计入</span>';
const xpRowHtml=row=>{
  const tag=xpTagHtml(row);
  return '<div class="xp-sample-row"><div class="xp-sample-t">'+escape(row.t||"示例")+'</div><div class="xp-sample-s">'+escape(row.s||"")+'</div>'+tag+'</div>';
};
/* 等价表达前后对比：同一个岗位，填等价表达前 / 填之后，命中情况怎么变 */
const xpCompareRows=(policy,def)=>{
  const con=(def?.concepts&&def.concepts[0])||def?.name||"";
  const al=(def?.aliases||[]).filter(Boolean)[0]||"";
  const t=policy?.target_experience||con;
  return [
    {k:"con",label:t+"（写「"+con+"」）",before:"on",after:"on"},
    {k:"alias",label:"写了「"+(al||con)+"」的简历",before:al?"off":"none",after:al?"on":"none"},
    {k:"miss",label:"没提「"+con+"」的简历",before:"off",after:"off"},
  ];
};
const xpCmpTag=v=>v==="on"?'<span class="xp-tag is-on">✓ 命中</span>':v==="off"?'<span class="xp-tag is-off">✕ 不命中</span>':'<span class="xp-tag is-off">— 无</span>';
const xpCompareHtml=(policy,def)=>{
  const con=(def?.concepts&&def.concepts[0])||def?.name||"";
  const al=(def?.aliases||[]).filter(Boolean)[0]||"";
  const rows=xpCompareRows(policy,def);
  return '<div class="xp-cmp">'+
    '<div class="xp-cmp-side is-before"><div class="xp-cmp-head">现在（只有概念「'+escape(con)+'」）</div>'+
      rows.map(r=>'<div class="xp-cmp-row"><span class="xp-cmp-t">'+escape(r.label)+'</span>'+xpCmpTag(r.before)+'</div>').join("")+
    '</div>'+
    '<div class="xp-cmp-side is-after"><div class="xp-cmp-head">加上等价表达「'+escape(al||"（未填）")+'」后</div>'+
      rows.map(r=>'<div class="xp-cmp-row"><span class="xp-cmp-t">'+escape(r.label)+'</span>'+xpCmpTag(r.after)+'</div>').join("")+
    '</div>'+
  '</div>';
};
const xpSampleDialog=job_id=>{
  const policy=xpDraftFor(job_id)?.policies?.[0];
  let dialog=$("#xp-sample-dialog");
  if(!dialog){dialog=document.createElement("dialog");dialog.id="xp-sample-dialog";dialog.className="xp-dialog";document.body.appendChild(dialog);}
  dialog.innerHTML=(policy&&policy.target_experience
    ? '<h3>'+escape(policy.target_experience)+' · 样例</h3>'+
      '<p class="xp-help">以下样例根据当前标准实时生成，用来快速核对认定边界。</p>'+
      '<div class="xp-sample-list">'+xpSampleRows(policy).map(xpRowHtml).join("")+'</div>'
    : '<h3>还没有经验标准</h3><p class="xp-help">请先添加一条经验再试。</p>')+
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
      '<span class="xp-head-tools">'+xpHdBtn("history","历史版本")+xpHdBtn("more","更多")+'</span>'+
    '</summary>'+
    '<div class="xp-body">'+
      '<div class="xp-enable-row"><label class="xp-switch"><input type="checkbox" data-key="enabled" '+(draft.enabled?'checked':'')+'><span>启用自定义经验认定</span></label><span class="xp-enable-hint">启用后，正式筛选按此标准逐段判定并累加相关年限</span></div>'+
      '<div class="xp-more" data-xp-more hidden>'+xpMore("default","恢复默认")+xpMore("remove","移除当前经验",true)+'</div>'+
      (draft.policies.length
        ? '<div class="xp-tabs" role="tablist">'+
            draft.policies.map((p,j)=>'<button type="button" role="tab" class="xp-tab '+(j===i?'is-active':'')+'" data-xp-tab="'+j+'">'+escape(p.target_experience||"（未命名经验）")+'</button>').join("")+
            '<button type="button" class="xp-tab xp-tab-add" data-xp="add">＋ 添加经验</button>'+
          '</div>'
        : '')+
      (draft.policies.length?
      '<div class="xp-cols">'+
        '<div class="xp-col-left"><section class="xp-card" data-policy="'+i+'">'+
            xpBlock("目标经验","01",
              '<div class="xp-name-row">'+
                '<input class="xp-name-input" data-key="target_experience" placeholder="如：天猫运营" value="'+escape(String(policy.target_experience||""))+'">'+
                '<span class="xp-duration-pill" data-xp-duration>'+escape(xpDurationText(policy))+'</span>'+
                '<button type="button" class="xp-ghost-btn" data-xp="generate" title="从招聘要求自动提取">从招聘要求同步</button>'+
              '</div>')+
            xpBlock("哪段经历算？","02",
              '<textarea rows="3" data-key="description" data-xp-description placeholder="描述哪些岗位或职责算这类经验，哪些不算">'+escape(policy.description||"")+'</textarea>')+
            xpBlock("认定方式","03",
              '<div class="xp-strict">'+xpStrictness.map(([v,t])=>'<label class="xp-radio"><input type="radio" name="xp-strict-'+i+'" data-key="strictness" value="'+v+'" '+(policy.strictness===v?'checked':'')+'><span>'+t+'</span></label>').join("")+'</div>'+
              '<p class="xp-hint" data-xp-strict-hint>'+escape(xpStrictHint[policy.strictness]||xpStrictHint.standard)+'</p>')+
            '<div class="xp-adv">'+
              '<details class="xp-advanced" data-advanced '+(expanded==i?'open':'')+'><summary>高级设置 <span class="xp-adv-sub">维度 / 排除条件</span></summary>'+
                (policy.dimensions.length?'<div class="xp-dim-list">'+policy.dimensions.map((d,di)=>{
                  const key=xpDimKey(d,di),def=xpDimByKey(key)||xpDefaults[0];
                  const con=(d.concepts&&d.concepts[0])||def.concepts?.[0]||"";
                  const aliases=Array.isArray(d.aliases)?d.aliases:[];
                  return '<div class="xp-dim-row" data-dim="'+di+'">'+
                    '<select data-key="key" class="xp-dim-key" title="维度：按什么方面判断">'+xpDefaults.map(o=>'<option value="'+o.key+'" '+(key===o.key?'selected':'')+'>'+o.name+'</option>').join("")+'<option value="custom" '+(key.startsWith("custom")?'selected':'')+'>自定义…</option></select>'+
                    '<div class="xp-dim-seg" role="radiogroup" aria-label="'+escape(def.name)+'">'+[["required","必须满足"],["supporting","辅助判断"],["off","不限制"]].map(([v,t])=>'<button type="button" class="xp-seg '+(d.requirement===v?'is-active':'')+'" data-dim-req="'+v+'" title="'+({"required":"简历里要明确写到，缺了就不算","supporting":"只用来加分，不影响是否算数","off":"这一项忽略，不作为条件"}[v])+'">'+t+'</button>').join("")+'</div>'+
                    '<button type="button" class="xp-icon-btn" data-xp="removeDim" title="删除该维度">✕</button>'+
                    '<div class="xp-dim-sub"><span>等价表达</span><input data-key="aliases" value="'+escape(aliases.join("、"))+'" placeholder="如 '+escape((def.aliases||[]).slice(0,2).join("、"))+'" title="同一个意思的其他说法，用顿号或逗号分隔"></div>'+
                    '<div class="xp-cmp-wrap" data-xp-cmp="'+di+'">'+
                      '<details class="xp-cmp-fold"><summary>等价表达效果对比 <em>改等价表达后预览会实时更新</em></summary>'+
                        '<div class="xp-cmp-preview" data-xp-cmp-body>'+xpCompareHtml(policy,{...def,concepts:[con],aliases:aliases.length?aliases:[(def.aliases||[])[0]||""]})+'</div>'+
                      '</details>'+
                    '</div>'+
                    '</div>';
                }).join("")+'</div>':'<p class="xp-hint">暂无维度，可点击下方「添加维度」配置必须满足 / 辅助判断的语义条件。</p>')+
                '<div class="xp-adv-actions">'+xpBtn("addDim","＋ 添加维度")+'</div>'+
                '<div class="xp-field-row">'+xpInput("related_concepts","宽松模式允许的相近业务",policy.related_concepts)+xpInput("exclusions","排除条件",policy.exclusions)+'</div>'+
              '</details>'+
            '</div>'+
          '</section></div>'+
        '<aside class="xp-col-right" data-policy="'+i+'">'+
          '<div class="xp-preview-head"><span class="xp-preview-title"><span class="xp-eye" aria-hidden="true">◎</span> 认定效果预览</span>'+
            '<span class="xp-preview-tools">'+xpBtn("resample","换一组示例")+'</span></div>'+
          '<div class="xp-sample-list" data-xp-samples>'+xpSampleRows(policy,Number(slot.dataset.xpSampleOffset||0)).map(xpRowHtml).join("")+'</div>'+
          '<button type="button" class="xp-outline-btn" data-xp="try">▷ 试一段简历</button>'+
        '</aside>'+
      '</div>'
      : '<div class="xp-empty"><h4 class="xp-empty-title">还没有经验标准</h4>'+
          '<p class="xp-empty-text">选一个常见经验快速开始；也可以填好招聘要求后点「从招聘要求同步」，让 AI 根据岗位要求自动提取。</p>'+
          '<div class="xp-quick">'+
            ["天猫店铺运营","电商运营","客服","美工设计","内容运营"].map(n=>'<button type="button" class="xp-quick-btn" data-xp="quick" data-xp-name="'+escape(n)+'">'+escape(n)+'</button>').join("")+
          '</div>'+
          '<div class="xp-quick-actions">'+xpHdBtn("add","＋ 自定义经验")+xpHdBtn("generate","从招聘要求同步")+'</div>'+
        '</div>')+
      '<div class="xp-sheet-foot" data-xp-foot>'+
        '<span class="xp-foot-note"><span class="xp-info" aria-hidden="true">ⓘ</span> 仅累计计入的月份，保存后需重新筛选。</span>'+
        '<span class="xp-foot-actions"><span class="xp-status" role="status">'+escape(message)+'</span>'+
          (draft.policies.length?xpBtn("cancel","取消"):"")+xpBtn("save","保存岗位标准")+'</span>'+
      '</div>'+
    '</div></details>';
  if(!draft.policies.length){
    const empty=slot.querySelector(".xp-empty"),foot=slot.querySelector("[data-xp-foot]");
    if(empty&&foot){empty.appendChild(foot);foot.classList.add("is-inline");}
  }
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
  // 每个维度的「等价表达前后对比」随输入实时刷新
  slot.querySelectorAll("[data-xp-cmp]").forEach(box=>{
    const di=Number(box.dataset.xpCmp),d=policy.dimensions[di];
    if(!d)return;
    const key=xpDimKey(d,di),def=xpDimByKey(key)||xpDefaults[0];
    const aliases=Array.isArray(d.aliases)?d.aliases:[];
    const body=box.querySelector("[data-xp-cmp-body]");
    if(body)body.innerHTML=xpCompareHtml(policy,{...def,concepts:[(d.concepts&&d.concepts[0])||def.concepts?.[0]||""],aliases:aliases.length?aliases:[(def.aliases||[])[0]||""]});
  });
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
  const restore=event.target.closest("[data-xp-restore]");
  if(restore){await xpRestore(restore.dataset.xpRestore);return;}
  if(event.target.closest("[data-xp-close]")){const dlg=$("#xp-history-dialog");if(dlg)dlg.close();const d2=$("#xp-sample-dialog");if(d2)d2.close();return;}
  const tab=event.target.closest("[data-xp-tab]");
  if(tab){
    if(!draft.policies[Number(tab.dataset.xpTab)])return;
    const open=slot0.querySelector("details")?.open;
    slot0.dataset.xpActive=tab.dataset.xpTab;
    xpEdit(slot0,draft);
    const d=slot0.querySelector("details");if(d&&open)d.open=true;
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
    const d=slot0.querySelector("details");if(d&&open)d.open=true;
    const adv=slot0.querySelector("[data-advanced]");if(adv)adv.open=true;
    return;
  }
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
  const reopen=()=>{const keep=slot.querySelector("details")?.open;xpEdit(slot,draft,message);const d=slot.querySelector("details");if(d&&keep!==false)d.open=true;};
  try{
    if(action==="quick"){
      const name=button.dataset.xpName||"新经验";
      xpQuick(slot,name);
      message="已添加「"+name+"」，请补充描述后保存";
      reopen();
      const input=slot.querySelector('[data-key="target_experience"]');if(input){input.focus();input.select();}
      return;
    }
    if(action==="add"){
      draft.policies.push(xpTemplate());
      slot.dataset.xpActive=draft.policies.length-1;
      message="已添加空白经验，请填写名称和描述";
      reopen();
      const input=slot.querySelector('[data-key="target_experience"]');if(input){input.focus();input.select();}
      return;
    }
    if(action==="remove"){
      if(!p)return;
      if(!await xpConfirm(slot,"移除这条经验标准？保存后生效。","移除"))return;
      draft.policies.splice(i,1);slot.dataset.xpActive=0;
      message="已移除，保存后生效";
      reopen();
      return;
    }
    if(action==="addDim"){
      if(!p)return;
      const known=new Set(p.dimensions.map(d=>d.name));
      const def=xpDefaults.find(d=>!known.has(d.name));
      const custom=!def;
      p.dimensions.push({name:custom?"自定义维度":def.name,concepts:custom?[""]:def.concepts.slice(),
        aliases:custom?[]:def.aliases.slice(),requirement:"supporting"});
      reopen();
      const adv=slot.querySelector("[data-advanced]");if(adv)adv.open=true;
      return;
    }
    if(action==="removeDim"){
      if(!p)return;
      p.dimensions.splice(Number(button.closest("[data-dim]").dataset.dim),1);
      reopen();
      const adv=slot.querySelector("[data-advanced]");if(adv)adv.open=true;
      return;
    }
    if(action==="default"){
      if(!await xpConfirm(slot,"恢复默认会清空当前已配置的经验标准（未保存前不影响线上），确定继续？","恢复默认"))return;
      Object.assign(draft,{enabled:false,policies:[]});
    }
    if(action==="more"){
      reopen();
      return;
    }
    if(action==="cancel"){
      const keep=slot.querySelector("details")?.open;
      delete slot.dataset.loaded;xpDrafts.delete(xpSlotJobId(slot));
      slot.querySelector("details")?.remove();
      xpMount();
      const d=slot.querySelector("details");if(d&&keep!==false)d.open=true;
      return;
    }
    if(action==="try"){xpSampleDialog(xpSlotJobId(slot));return;}
    if(action==="resample"){slot.dataset.xpSampleOffset=String((Number(slot.dataset.xpSampleOffset||0)+1)%3);xpLive(slot);return;}
    if(action==="history"){await xpHistory(slot);return;}
    if(action==="generate"){
      const text=combinedRequest(),original=JSON.stringify(draft);
      if(!text.trim())throw Error("请先在「招聘任务」页填写招聘要求");
      if(draft.policies.length && !await xpConfirm(slot,"用新建议替换当前草稿？","替换草稿"))return;
      button.disabled=true;
      slot.querySelector('[role="status"]').textContent="正在提取经验要求…";
      const result=await xpApi({action,job_id:xpSlotJobId(slot),text});
      if(!slot.isConnected || text!==combinedRequest() || original!==JSON.stringify(draft))throw Error("输入已变化，请重新生成");
      draft.policies=result.policies;
      slot.dataset.xpActive=0;
      message=draft.policies.length?"请核对建议后保存":"未提取到年限要求";
    }
    if(action==="save"){
      if(!draft.policies.length){
        message="还没有经验标准，先添加一条再保存";
        reopen();
        return;
      }
      const sent=JSON.stringify(draft);
      const saved=await xpApi({action,job_id:xpSlotJobId(slot),...draft});
      const changed=sent!==JSON.stringify(draft);
      draft.version=saved.version;
      if(state.job===xpSlotJobId(slot))scheduleTaskParse(false);
      message=changed?"提交后又有修改，请再次保存":"已保存，请重新解析招聘要求";
    }
    reopen();
  }catch(e){button.disabled=false;const st=slot.querySelector('[role="status"]');if(st)st.textContent=e.message||"操作失败";}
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
