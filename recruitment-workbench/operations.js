const operationPages = {};
const workspace = {jobs:[], published_jobs:[], job_records:[], job_requirements:{}, runs:[], scheduler:false, mode:"live", browser:null, selectedRun:"",
  conversation:"", message:"", jd:"", edit:null, connection:"pending", runQuery:"",
  lastSyncedAt:0, runDetails:{}, runDetailLoading:{}};
let workspaceRefreshPromise=null;
function isWorkspaceStale(now=Date.now()) {
  if(workspace.connection==="offline" || !Number.isFinite(workspace.lastSyncedAt) || workspace.lastSyncedAt<=0)return false;
  return (typeof document!=="undefined" && document.hidden===true) || now-workspace.lastSyncedAt>6000;
}
async function loadRunDetail(runId) {
  if(!runId)return null;
  if(workspace.runDetails[runId])return workspace.runDetails[runId];
  if(workspace.runDetailLoading[runId])return workspace.runDetailLoading[runId];
  const pending=api("/api/runs/"+encodeURIComponent(runId)).then(detail=>{
    workspace.runDetails[runId]=detail;
    return detail;
  }).finally(()=>{
    delete workspace.runDetailLoading[runId];
  });
  workspace.runDetailLoading[runId]=pending;
  return pending;
}
const greetingDraftKey="workbench-new-greeting-draft";
try {
  const saved=JSON.parse(sessionStorage.getItem(greetingDraftKey)||"null");
  if(saved && typeof saved==="object" && !Array.isArray(saved))workspace.newGreetingDraft=saved;
} catch {}
function saveNewGreetingDraft(fields) {
  workspace.newGreetingDraft=fields;
  try {sessionStorage.setItem(greetingDraftKey,JSON.stringify(fields));} catch {}
}
// 沟通知识库回复表单草稿的本地会话缓存键
const knowledgeReplyDraftKey="workbench-knowledge-reply-draft";
try {
  const saved=JSON.parse(sessionStorage.getItem(knowledgeReplyDraftKey)||"null");
  if(saved && typeof saved==="object" && !Array.isArray(saved))workspace.knowledgeReplyDraft=saved;
} catch {}
// 保存沟通知识库回复草稿到内存与 sessionStorage，避免刷新丢失已选岗位与模式
function saveKnowledgeReplyDraft(fields) {
  workspace.knowledgeReplyDraft=fields;
  try {sessionStorage.setItem(knowledgeReplyDraftKey,JSON.stringify(fields));} catch {}
}
// 岗位核心要求与加分项同步的竞态序号、加载态、保存提示态与防抖回写队列
const failedJdSync=new Map();
const jobReqSyncSeq={tasks:0,chat:0};
const jobReqSyncing={tasks:"",chat:""};
const jobReqSaveState={tasks:"",chat:""};
const pendingJobReqSaves=new Map();
const jobReqSaveLabels={editing:"编辑中",saved:"已保存"};
// 生成筛选条件标题旁的状态胶囊 HTML，保证局部刷新与整页重绘一致
function renderJobReqSaveBadge(target) {
  const status=jobReqSaveState[target] || "";
  const cls=status?" is-"+status:"";
  const text=jobReqSaveLabels[status] || "";
  return '<span class="req-saved-hint'+cls+'" data-req-saved="'+target+'" role="status" aria-live="polite">'+text+'</span>';
}
// 局部切换筛选条件标题旁的状态胶囊，避免重绘表单导致失焦
function setJobReqSaveState(target, status) {
  if(!(target in jobReqSaveState))return;
  const next=status==="editing" || status==="saved"?status:"";
  jobReqSaveState[target]=next;
  const el=document.querySelector('[data-req-saved="'+target+'"]');
  if(!el)return;
  el.classList.toggle("is-editing",next==="editing");
  el.classList.toggle("is-saved",next==="saved");
  el.textContent=jobReqSaveLabels[next] || "";
}
// 根据招聘任务页的 job_id 反查统一 BOSS 岗位展示名
function requirementsKey(jobId){
  const name=resolveTaskJobName(jobId);
  return (workspace.job_records||[]).filter(r=>r.job_name===name).length>1 || workspace.job_requirements?.["job:"+jobId] ? "job:"+jobId : name;
}
function resolveTaskJobName(jobId) {
  if(!jobId)return "";
  const record=(workspace.job_records||[]).find(item=>item.job_id===jobId);
  return record?.job_name || "";
}
// 将结构化条目或纯文本规整为统一的核心要求/加分项列表
function normalizeRequirementRows(list, fallbackText, includeMustPass) {
  const clampWeight=value=>Math.max(1,Math.min(10,Math.round(Number(value)||5)));
  if(Array.isArray(list) && list.length){
    return list
      .map(item=>{
        const text=String(item?.text||"").trim();
        if(!text)return null;
        const row={text,weight:clampWeight(item?.weight)};
        if(includeMustPass)row.must_pass=item?.must_pass===true;
        // 条件级认定规则按稳定 condition_id 关联，保存时随条目一起写入
        if(typeof item?.condition_id==="string" && item.condition_id)row.condition_id=item.condition_id;
        return row;
      })
      .filter(Boolean);
  }
  return String(fallbackText||"")
    .split("\n")
    .map(line=>line.trim())
    .filter(Boolean)
    .map(text=>includeMustPass?{text,weight:5,must_pass:false}:{text,weight:5});
}
// 生成包含结构化权重与纯文本双形态的岗位要求快照
function buildRequirementSnapshot({coreRows=null,bonusRows=null,criteria="",preferences="",source="manual"}) {
  const core=normalizeRequirementRows(coreRows,criteria,true);
  const bonus=normalizeRequirementRows(bonusRows,preferences,false);
  return {
    core_requirements:core,
    bonus_items:bonus,
    criteria:core.map(row=>row.text).join("\n"),
    preferences:bonus.map(row=>row.text).join("\n"),
    source,
  };
}
// 当两页选中同一岗位时，将一侧更新立即镜像到另一侧内存状态
function mirrorJobRequirementsToOtherPage(originTarget, jobName, entry) {
  if(!jobName || !entry)return;
  const core=normalizeRequirementRows(entry.core_requirements,entry.criteria,true);
  const bonus=normalizeRequirementRows(entry.bonus_items,entry.preferences,false);
  const criteria=core.map(row=>row.text).join("\n");
  const preferences=bonus.map(row=>row.text).join("\n");
  if(originTarget!=="tasks" && resolveTaskJobName(state.job)===jobName){
    state.request="";
    state.coreLines=criteria;
    state.bonusLines=preferences;
    state.matrixCore=core.length?core.map(row=>({...row})):[{text:"",must_pass:false,weight:5}];
    state.matrixBonus=bonus.length?bonus.map(row=>({...row})):[{text:"",weight:5}];
    if(typeof persistTask==="function")persistTask();
  }
  if(originTarget!=="chat" && (workspace.newGreetingDraft?.job || "")===jobName){
    workspace.greetingMatrix={
      core:core.length?core.map(row=>({...row})):[{text:"",must_pass:false,weight:5}],
      bonus:bonus.map(row=>({...row})),
    };
    saveNewGreetingDraft({...(workspace.newGreetingDraft||{}),job:jobName,criteria,preferences});
  }
}
// 将同步结果回填到「招聘任务」页表单并触发任务解析
function applyJobRequirementsToTasks(jobId, entry, note, isError=false) {
  if(state.job!==jobId)return;
  const core=normalizeRequirementRows(entry?.core_requirements,entry?.criteria,true);
  const bonus=normalizeRequirementRows(entry?.bonus_items,entry?.preferences,false);
  state.request="";
  state.coreLines=core.map(row=>row.text).join("\n");
  state.bonusLines=bonus.map(row=>row.text).join("\n");
  state.matrixCore=core.length?core.map(row=>({...row})):[{text:"",must_pass:false,weight:5}];
  state.matrixBonus=bonus.length?bonus.map(row=>({...row})):[{text:"",weight:5}];
  state.conditionRules=structuredClone(entry?.condition_rules || {});
  state.pendingJd=entry?.draft?entry.raw_jd:null;
  state.requirementVersion=entry?.draft?(crEntries().version||0):(entry?.version||0);
  for(const row of [...state.matrixCore,...state.matrixBonus]){
    row.condition_id ||= crNewId();
    if(state.conditionRules[row.condition_id])row.recognizedText=row.text;
  }
  state.condNote=Object.keys(state.conditionRules).some(id=>![...core,...bonus].some(r=>r.condition_id===id))?"旧认定规则无法可靠关联，请逐条确认":"";
  state.jdImportNote=note || "";
  state.jdImportError=Boolean(isError);
  if(typeof persistTask==="function")persistTask();
  if(state.page==="tasks")render();
  if(typeof scheduleTaskParse==="function")scheduleTaskParse(Boolean(state.coreLines.trim() || state.bonusLines.trim()));
}
// 将同步结果回填到「新招呼自动回复」页表单
function applyJobRequirementsToGreeting(jobName, entry, note, isError=false) {
  if((workspace.newGreetingDraft?.job || "")!==jobName)return;
  const core=normalizeRequirementRows(entry?.core_requirements,entry?.criteria,true);
  const bonus=normalizeRequirementRows(entry?.bonus_items,entry?.preferences,false);
  const criteria=core.map(row=>row.text).join("\n");
  const preferences=bonus.map(row=>row.text).join("\n");
  workspace.greetingMatrix={
    core:core.length?core.map(row=>({...row})):[{text:"",must_pass:false,weight:5}],
    bonus:bonus.map(row=>({...row})),
  };
  const form=$("#new-greeting-form");
  const base=form?Object.fromEntries(new FormData(form)):(workspace.newGreetingDraft||{});
  saveNewGreetingDraft({...base,job:jobName,criteria,preferences});
  workspace.greetingJdImportNote=note || "";
  workspace.greetingJdImportError=Boolean(isError);
  if(state.page==="chat")render();
}
// 选岗或手动重拉时同步该岗位核心要求与加分项（优先命中缓存，否则抓取 BOSS JD 并 AI 拆解）
async function syncJobRequirements({target, jobId="", jobName="", force=false}) {
  setJobReqSaveState(target,"");
  const name=jobName || resolveTaskJobName(jobId);
  if(!name)return;
  const retryKey=JSON.stringify([target,jobId || name]);
  if(!force && jobReqSyncing[target]===name)return;
  const key=jobId?requirementsKey(jobId):name;
  if(force && (Object.keys(workspace.job_requirements?.[key]?.condition_rules||{}).length || Object.keys(state.conditionRules||{}).length)
      && !confirm("同步会替换当前草稿，原有认定规则需逐条重新确认。继续吗？"))return;
  const seq=++jobReqSyncSeq[target];
  jobReqSyncing[target]="";
  const cached=!force && workspace.job_requirements?.[key];
  const hasCached=Boolean(cached && (
    String(cached.criteria||"").trim() ||
    String(cached.preferences||"").trim() ||
    (cached.core_requirements||[]).length ||
    (cached.bonus_items||[]).length
  ));
  if(hasCached){
    const coreCount=normalizeRequirementRows(cached.core_requirements,cached.criteria,true).length;
    const bonusCount=normalizeRequirementRows(cached.bonus_items,cached.preferences,false).length;
    const note="已同步该岗位要求："+coreCount+" 条核心要求、"+bonusCount+" 条加分项";
    if(target==="tasks")applyJobRequirementsToTasks(jobId,cached,note,false);
    else applyJobRequirementsToGreeting(name,cached,note,false);
    if(key===name)mirrorJobRequirementsToOtherPage(target,name,cached);
    return;
  }
  if(workspace.demo===true)return;
  const lastFailure=failedJdSync.get(retryKey);
  if(!force && lastFailure && Date.now()-lastFailure.time<60000){
    if(target==="tasks"){state.jdImportNote=lastFailure.note;state.jdImportError=true;}
    else{workspace.greetingJdImportNote=lastFailure.note;workspace.greetingJdImportError=true;}
    render();
    return;
  }
  jobReqSyncing[target]=name;
  const loadingNote="正在从 BOSS 职位管理同步「"+name+"」JD 并 AI 拆解…";
  if(target==="tasks"){
    state.jdImportNote=loadingNote;
    state.jdImportError=false;
    if(state.page==="tasks")render();
  }else{
    workspace.greetingJdImportNote=loadingNote;
    workspace.greetingJdImportError=false;
    if(state.page==="chat")render();
  }
  try{
    const reqBody=jobId?{job_id:jobId,force,draft_only:target==="tasks"&&force}:{job:name,force};
    const data=await post("/api/job-requirements/sync",reqBody);
    if(seq!==jobReqSyncSeq[target])return;
    failedJdSync.delete(retryKey);
    const resolvedName=data.job || name;
    if(!data.draft)workspace.job_requirements={...(workspace.job_requirements||{}),[key]:data};
    const coreCount=(data.core_requirements||[]).length;
    const bonusCount=(data.bonus_items||[]).length;
    const note=(data.cached?"已同步该岗位要求：":"已从 BOSS 职位管理同步「"+resolvedName+"」JD：")+
      coreCount+" 条核心要求、"+bonusCount+" 条加分项";
    if(target==="tasks")applyJobRequirementsToTasks(jobId,data,data.draft?"JD 已更新为草稿，请重新确认认定规则后保存":note,false);
    else applyJobRequirementsToGreeting(resolvedName,data,note,false);
    if(!data.draft)mirrorJobRequirementsToOtherPage(target,resolvedName,data);
  }catch(error){
    if(seq!==jobReqSyncSeq[target])return;
    const errNote="同步岗位 JD 失败："+(error.message || "请重试");
    failedJdSync.set(retryKey,{time:Date.now(),note:errNote});
    if(target==="tasks"){
      state.jdImportNote=errNote;
      state.jdImportError=true;
      if(state.page==="tasks")render();
    }else{
      workspace.greetingJdImportNote=errNote;
      workspace.greetingJdImportError=true;
      if(state.page==="chat")render();
    }
  }finally{
    if(seq===jobReqSyncSeq[target]){
      jobReqSyncing[target]="";
      if((target==="tasks" && state.page==="tasks") || (target==="chat" && state.page==="chat"))render();
    }
  }
}
// 将任一页面的核心要求/加分项改动即时同步到本地缓存并防抖落盘到后端
function scheduleSaveJobRequirements({originTarget, jobId="", jobName="", criteria="", preferences="", coreRows=null, bonusRows=null, source="manual", immediate=false, conditionRules=null}) {
  const name=jobName || resolveTaskJobName(jobId);
  if(!name){ setJobReqSaveState(originTarget,""); return; }
  // demo（离线演示）不写后端，但内存缓存照常更新，保证条件规则在演示/刷新间能回显
  if(workspace.demo===true){
    const snap=buildRequirementSnapshot({coreRows,bonusRows,criteria,preferences,source});
    if(conditionRules && typeof conditionRules==="object")snap.condition_rules=conditionRules;
    workspace.job_requirements={...(workspace.job_requirements||{}),[name]:{...(workspace.job_requirements?.[name]||{}),...snap}};
    setJobReqSaveState(originTarget,"saved");
    return;
  }
  setJobReqSaveState(originTarget,"editing");
  const snapshot=buildRequirementSnapshot({coreRows,bonusRows,criteria,preferences,source});
  if(conditionRules && typeof conditionRules==="object")snapshot.condition_rules=conditionRules;
  workspace.job_requirements={...(workspace.job_requirements||{}),[name]:{...(workspace.job_requirements?.[name]||{}),...snapshot}};
  mirrorJobRequirementsToOtherPage(originTarget,name,snapshot);
  const existing=pendingJobReqSaves.get(name);
  if(existing?.timer)clearTimeout(existing.timer);
  const flush=async ()=>{
    const current=pendingJobReqSaves.get(name);
    if(!current)return;
    try{
      const saved=await post("/api/job-requirements",{job:name,...current.snapshot});
      if(pendingJobReqSaves.get(name)===current){
        pendingJobReqSaves.delete(name);
        workspace.job_requirements={...(workspace.job_requirements||{}),[name]:saved};
        setJobReqSaveState(originTarget,"saved");
      }
    }catch{
      if(pendingJobReqSaves.get(name)===current){
        pendingJobReqSaves.delete(name);
        setJobReqSaveState(originTarget,"");
      }
    }
  };
  const record={snapshot,timer:null};
  pendingJobReqSaves.set(name,record);
  if(immediate)flush();
  else record.timer=setTimeout(flush,400);
}
Object.assign(labels,{jobs:"岗位管理",runs:"运行记录",chat:"新招呼自动回复","knowledge-reply":"沟通知识库回复","knowledge-faq":"知识库维护",jd:"JD 助手",settings:"系统设置"});
const actions={"knowledge-reply-preview":"预览知识库回复","knowledge-reply-send":"发送知识库回复","new-greeting-preview":"预览未读新招呼","new-greeting-reply":"新招呼自动回复",preview:"实时筛选预览",sync:"同步 BOSS 岗位",inbox:"读取未读会话","inbox-all":"读取全部会话",conversation:"查看会话",
  draft:"生成回复草稿",send:"发送消息",greet:"向已选候选人打招呼","request-resume":"请求简历",
  attachments:"查看附件","online-resume":"查看在线简历","download-resume":"下载附件",
  diagnose:"检查页面与卡片",launch:"打开 BOSS 调试浏览器",jd:"分析 JD","model-test":"测试模型连接"};
const phases={queued:"等待执行",running:"正在执行",completed:"已完成",failed:"执行失败",interrupted:"执行中断"};
const dispositions={review:"待复核",shortlisted:"本地入围",closed:"本地关闭"};
const running = () => workspace.runs.some(run=>["queued","running"].includes(run.status));
const latest = action => workspace.runs.find(run=>run.action===action && run.status==="completed")?.result;
const inboxRun = () => workspace.runs.find(run=>["inbox","inbox-all"].includes(run.action) && run.status==="completed");
const conversations = () => inboxRun()?.result?.conversations || [];
const button = (title, key, value="", primary=false) => '<button type="button" class="button '+(primary?"is-primary":"")+
  '" data-'+key+'="'+escape(value)+'">'+escape(title)+'</button>';
async function post(url, data) {
  return api(url,{method:"POST",headers:{"Content-Type":"application/json","X-Workbench":"local-ui"},body:JSON.stringify(data)});
}
async function refreshWorkspace(renderNow=false) {
  // 对定时轮询与切回前台的并发请求去重，避免重复拉取与竞态覆写
  if(workspaceRefreshPromise) {
    await workspaceRefreshPromise;
    if(renderNow && !workspace.session_required)render();
    return;
  }
  const task=(async ()=>{
    let data;
    const firstLoad=workspace.connection!=="online";
    try {data=await api("/api/workspace");workspace.connection="online";}
    catch(error){workspace.connection="offline";if(typeof updateWorkspaceStatus==="function")updateWorkspaceStatus();throw error;}
    workspace.lastSyncedAt=Date.now();
    // 会话 Cookie 过期时后端仅返回精简字段，先提示刷新并阻断后续 diff，避免每轮轮询误触发整页重绘
    const sessionBanner=$("#session-expired-banner");
    if(data.session_required){
      workspace.session_required=true;
      if(sessionBanner)sessionBanner.hidden=false;
      if(typeof updateWorkspaceStatus==="function")updateWorkspaceStatus();
      return;
    }
    workspace.session_required=false;
    if(sessionBanner)sessionBanner.hidden=true;
    const jobsChanged=JSON.stringify(workspace.job_records)!==JSON.stringify(data.job_records);
    const publishedChanged=JSON.stringify(workspace.published_jobs)!==JSON.stringify(data.published_jobs);
    const exampleChanged=workspace.example_request!==data.example_request;
    const filtersChanged=Boolean(workspace.boss_page_filter_options)!==Boolean(data.boss_page_filter_options);
    Object.assign(workspace,data);
    if(pendingJobReqSaves.size){
      workspace.job_requirements={...(workspace.job_requirements||{})};
      for(const [name,pending] of pendingJobReqSaves.entries()){
        workspace.job_requirements[name]={...(workspace.job_requirements[name]||{}),...pending.snapshot};
      }
    }
    if (typeof reviewWorkspaceReady==="function") reviewWorkspaceReady();
    if (state.job && !workspace.job_records.some(job=>job.job_id===state.job)) {
      state.job="";
      scheduleTaskParse(false);
    }
    if (renderNow || (firstLoad && (state.page==="chat" || state.page==="knowledge-reply" || state.page==="knowledge-faq")) ||
        ((jobsChanged || publishedChanged) && (state.page==="chat" || state.page==="knowledge-reply" || state.page==="knowledge-faq")) ||
        ((jobsChanged || exampleChanged || filtersChanged) && state.page==="tasks")) render();
    else if ($("#run-list") && typeof productRunList==="function") $("#run-list").innerHTML=productRunList();
    if(typeof updateWorkspaceStatus==="function")updateWorkspaceStatus();
    if(firstLoad && workspace.mode!=="mock"){
      if(state.page==="chat"){
        const draft=workspace.newGreetingDraft||{};
        const selectedJob=workspace.published_jobs.includes(draft.job)?draft.job:"";
        if(selectedJob && !String(draft.criteria||"").trim() && !String(draft.preferences||"").trim() && !jobReqSyncing.chat){
          syncJobRequirements({target:"chat",jobName:selectedJob});
        }
      }else if(state.page==="tasks" && state.job){
        if(!String(state.coreLines||"").trim() && !String(state.bonusLines||"").trim() && !jobReqSyncing.tasks){
          syncJobRequirements({target:"tasks",jobId:state.job});
        }
      }
    }
  })();
  workspaceRefreshPromise=task;
  try {await task;}
  finally {if(workspaceRefreshPromise===task)workspaceRefreshPromise=null;}
}
function actionPanel(name,body) {
  return '<section class="panel"><div class="panel-top"><h2>'+name+'</h2></div><div class="form">'+body+'</div></section>';
}
function output(value) {
  return '<pre class="response">'+escape(JSON.stringify(value,null,2))+'</pre>';
}
function selectedRun() {return workspace.runs.find(run=>run.id===workspace.selectedRun);}
function currentGreetingRun() {
  const selected=selectedRun();
  return selected?.action.startsWith("new-greeting-")?selected:
    workspace.runs.find(item=>item.action.startsWith("new-greeting-"));
}
function greetingProgress(run) {
  const updates={starting:"正在启动",parsing_greeting_requirements:"正在解析岗位要求",
    opening_greeting_chat:"正在打开 BOSS 沟通页",loading_new_greetings:"正在读取未读名单",
    checking_new_greetings:"正在核对会话",reading_new_greeting_resume:"正在读取简历",
    evaluating_new_greeting:"正在按岗位规则评估",sending_new_greeting_reply:"正在发送回复"};
  const progress=run.progress||{};
  const total=Number.isInteger(progress.total) && progress.total>0?progress.total:null;
  const checked=total?Math.max(0,Math.min(progress.checked||0,total)):0;
  const label=run.status==="queued"?"等待执行":updates[progress.phase]||"正在执行";
  return '<div class="greeting-progress"><div><strong>'+escape(label)+'</strong>'+
    (total?'<span>已处理 '+checked+' / '+total+' 人</span>':'')+'</div>'+
    '<progress aria-label="新招呼运行进度" '+(total?'value="'+checked+'" max="'+total+'"':'')+'></progress>'+
    (isWorkspaceStale()?'<p class="subtitle">页面在后台，进度可能滞后</p>':"")+'</div>';
}
function newGreetingResults(rows, reasons, dryRun) {
  const html=rows.map((row,index)=>{
    const decision=row.decision;
    const total=decision ? decision.core_total+decision.bonus_total : 0;
    const percent=decision?.match_percent ?? (total?Math.round(100*(decision.core_pass+decision.bonus_pass)/total):null);
    const conditions=decision?.conditions||[];
    const pending=conditions.length>0 && conditions.every(item=>item.status==="UNKNOWN");
    const score=pending?"待核实":percent===null?"未评估":percent+"%";
    // 明确判定未满足要求且未发送回复时直接标为不匹配，与待核实/其他未发送状态区分
    const notMet=!row.sent && !dryRun && row.reason==="criteria_not_met";
    const status=row.sent?(row.reply_kind==="mismatch"?"已发不匹配回复":"已发匹配回复"):dryRun?"待筛选":notMet?"不匹配":"未发送";
    const tone=row.sent?(row.reply_kind==="mismatch"?"notice":"pass"):notMet?"fail":(pending||row.reason==="criteria_low_confidence"?"notice":"neutral");
    const reason=row.sent?(row.reply_kind==="mismatch"?"按岗位规则判定不符合":"符合岗位规则，核心条件有简历证据"):
      reasons[row.reason]||"发送结果未确认";
    const blocking=conditions.filter(item=>item.kind==="core" && item.status!=="PASS");
    const mainCondition=!row.sent && blocking.length?
      '<small>'+escape(blocking[0].requirement)+(blocking.length>1?' 等 '+blocking.length+' 项':'')+'</small>':"";
    const detailId="greeting-evidence-"+index;
    const details=conditions.map(item=>'<article class="greeting-condition"><div class="greeting-condition-head"><strong>'+
      escape(item.requirement)+'</strong><span class="greeting-state" data-tone="'+
      (item.status==="PASS"?"pass":item.status==="FAIL"?"fail":"notice")+'">'+escape(statusText[item.status]||statusText.UNKNOWN)+
      '</span></div><small>'+(item.kind==="core"?"核心要求":"加分项")+'</small>'+
      (item.reason?'<p>'+escape(item.reason).replace(/\n/g,"<br>")+'</p>':'')+
      (item.evidence||[]).map(quote=>'<blockquote>'+escape(quote)+'</blockquote>').join("")+'</article>').join("");
    const scoreBar=!pending && Number.isFinite(percent)?
      '<meter min="0" max="100" value="'+Math.max(0,Math.min(100,percent))+'" aria-label="匹配度"></meter>':"";
    return '<tr class="greeting-result-row"><th scope="row">'+escape(row.candidate||"候选人")+'</th>'+
      '<td><div class="greeting-score"><strong>'+escape(score)+'</strong>'+scoreBar+'</div></td>'+
      '<td>'+(decision?'<span class="greeting-core">核心 '+decision.core_pass+'/'+decision.core_total+'</span>'+
        '<small>加分 '+decision.bonus_pass+'/'+decision.bonus_total+'</small>':'—')+'</td>'+
      '<td><span class="greeting-state" data-tone="'+tone+'">'+escape(status)+'</span></td>'+
      '<td>'+escape(reason)+mainCondition+'</td><td>'+
      (details?'<button type="button" class="button greeting-detail-toggle" data-greeting-details aria-expanded="false" aria-controls="'+
        detailId+'">查看依据</button>':'')+'</td></tr>'+
      (details?'<tr class="greeting-evidence-row" id="'+detailId+'" hidden><td colspan="6">'+
        '<div class="greeting-evidence-grid">'+details+'</div></td></tr>':'');
  }).join("");
  return html?'<div class="table-wrap"><table class="greeting-results"><thead><tr><th scope="col">候选人</th>'+
    '<th scope="col">匹配度</th><th scope="col">通过条件</th><th scope="col">发送状态</th>'+
    '<th scope="col">判断原因</th><th scope="col">判定依据</th></tr></thead><tbody>'+html+'</tbody></table></div>':
    '<p>本批没有可展示的候选人。</p>';
}
function renderRun(item=selectedRun(), inline=false) {
  if (!item) return "";
  const cached=workspace.runDetails?.[item.id];
  const fullItem=cached || item;
  const truncated=Boolean(item.result_truncated && !cached);
  const loadingDetail=Boolean(workspace.runDetailLoading?.[item.id]);
  let body=fullItem.error?'<p class="danger">'+escape(fullItem.error)+'</p>':truncated?
    '<div class="controls">'+(loadingDetail?'<p class="subtitle">正在加载完整运行详情…</p>':
      button("加载完整运行详情","load-run-detail",fullItem.id))+'</div>':fullItem.result?
    '<details><summary>高级运行详情</summary>'+output(fullItem.result)+'</details>':'<p>'+escape(phases[fullItem.status])+'</p>';
  item=fullItem;
  const completedPreview=item.action==="preview" && item.status==="completed" && item.result;
  if (completedPreview) body=button("在候选人页复核","review-run",item.id)+body;
  if (item.action.startsWith("knowledge-reply-") && ["queued","running"].includes(item.status)) {
    body='<div data-knowledge-progress="'+escape(item.id)+'">'+knowledgeReplyProgress(item)+'</div>';
  }
  if (item.action.startsWith("knowledge-reply-") && item.result) {
    const {dryRun,snapshotCount,successCount,results}=item.result;
    const reasons={knowledge_not_matched:"知识库无法完整回答，待人工处理",
      question_context_unavailable:"未能确认上下文中的全部问题，待人工处理",
      no_pending_questions:"候选人暂无待回答问题",resume_attachment_pending:"简历附件待人工确认",
      conversation_changed:"会话内容已变化，待人工处理",
      conversation_not_ready:"会话身份未核实",latest_message_not_inbound:"最后一条业务消息来自招聘方",
      dry_run:"拟回复",send_failed:"发送未确认",fill_failed:"未填入消息"};
    const rows=Array.isArray(results)?results:[];
    const matchedCount=rows.filter(row=>row.reason==="dry_run").length;
    const metrics=[["本批会话",snapshotCount??rows.length]];
    if(dryRun)metrics.push(["拟回复命中",matchedCount],["待人工处理",Math.max(0,(snapshotCount??rows.length)-matchedCount)]);
    else metrics.push(["已发送",successCount??0],["未发送 / 待人工",Math.max(0,(snapshotCount??rows.length)-(successCount??0))]);
    const modeNote=dryRun
      ?(item.result.previewMode==="merged"
        ?"深度预览 · 已逐个打开会话并合并上下文问题后检索，只读不发送"
        :"普通预览 · 基于未读会话列表摘要检索，不改变未读状态")
      :"批量回复 · 仅发送知识库明确完整命中的答复，其余留待人工处理";
    body='<dl class="greeting-metrics">'+metrics.map(([label,value])=>'<div><dt>'+label+'</dt><dd>'+escape(String(value))+
      '</dd></div>').join("")+'</dl><p class="muted">'+escape(modeNote)+'</p>'+
      knowledgeReplyResults(rows,reasons)+body;
  }
  if(item.action.startsWith("new-greeting-") && ["queued","running"].includes(item.status)){
    body='<div data-greeting-progress="'+escape(item.id)+'">'+greetingProgress(item)+'</div>';
  }
  if (item.action.startsWith("new-greeting-") && item.result) {
    const result=item.result;
    const reasons={dry_run:"待筛选",candidate_precheck_skipped:"候选人信息待复核",conversation_not_ready:"会话身份未核实",
      resume_already_requested_or_present:"会话中已有简历请求或附件",online_resume_not_found:"没有在线简历入口",resume_not_captured:"未读到简历",resume_panel_not_reset:"上一份简历未关闭，无法确认当前简历",
      llm_error_no_auto_send:"模型未给出有效结果",criteria_low_confidence:"匹配证据不足",criteria_not_met:"未满足要求",
      reply_not_prepared:"未能核实会话或填写回复",already_replied:"已发送相同回复",send_failed:"发送未确认"};
    const ruleLabels={strict_all:"全部条件满足",strict_core:"核心要求全部满足",weighted:"核心达标＋加分项补足",matrix:"智能矩阵权重"};
    const metrics=[["本批会话",result.snapshotCount]];
    if(!result.dryRun)metrics.push(["已发送",result.successCount],["未发送",Math.max(0,result.snapshotCount-result.successCount)]);
    body='<dl class="greeting-metrics">'+metrics.map(([label,value])=>'<div><dt>'+label+'</dt><dd>'+escape(String(value))+
      '</dd></div>').join("")+'</dl><p class="muted">'+(result.dryRun?'名单预览，尚未筛选':
      '判定规则 · '+escape(ruleLabels[result.decision_mode]||"岗位判定规则"))+
      '</p>'+newGreetingResults(result.results, reasons, result.dryRun)+body;
  }
  if (item.action==="draft" && item.result?.body) body=button("填入消息编辑框","use-draft",item.id)+body;
  if (workspace.mode!=="mock" && completedPreview && item.result.shortlist?.length) {
    body='<form id="greet-form" data-preview="'+escape(item.id)+'"><fieldset><legend>复核后选择本次联系对象</legend>'+
      item.result.shortlist.map((id,index)=>'<label class="check"><input type="checkbox" name="candidate" value="'+escape(id)+'">候选人 '+
      (index+1)+' · '+escape(id)+'</label>').join("")+
      '<button type="submit" class="button is-primary">确认并打招呼</button></fieldset></form>'+body;
  }
  if(inline==="body") return body;
  if(inline){
    const date=new Date(item.created);
    const formatted=Number.isNaN(date.getTime())?"":date.toLocaleString("zh-CN",{hour12:false});
    return '<p class="muted">'+escape([item.job,actions[item.action],formatted].filter(Boolean).join(" · "))+'</p>'+body;
  }
  return actionPanel(escape(actions[item.action])+" · "+escape(item.id),body);
}
const bossJobStateLabels={
  open:"开放中",pending:"待开放",reviewing:"审核中",
  rejected:"审核未通过",closed:"已关闭",expired:"已失效",
  delete:"已删除",unknown:"未知状态",
};
const bossJobStateRank={open:0,reviewing:1,pending:2,rejected:3,closed:4,expired:5,unknown:6,delete:7};
function bossJobStatePill(jobState) {
  const code=jobState || "open";
  const label=bossJobStateLabels[code] || code;
  const tone=code==="open"?"PASS":code==="rejected"?"FAIL":code==="reviewing"?"CONFLICT":"";
  return '<span class="pill'+(tone?" "+tone:"")+'">'+escape(label)+'</span>';
}
operationPages.jobs=()=>{
  const jobs=workspace.jobs
    .filter(j=>(j.state || "open")==="open")
    .slice()
    .sort((a,b)=>(bossJobStateRank[a.state || "open"] ?? 9)-(bossJobStateRank[b.state || "open"] ?? 9));
  const job=workspace.edit||{name:"",request:"",enabled:false,interval:0};
  const sync=typeof syncStatus==="function"?syncStatus():"";
  const rows=jobs.map(j=>{
    const isOpen=(j.state || "open")==="open";
    const previewBtn=isOpen?button("筛选预览","preview-job",j.id,true):
      '<button type="button" class="button" disabled title="仅开放中的岗位支持筛选预览">筛选预览</button>';
    return '<tr><td>'+escape(j.name)+'</td><td>'+bossJobStatePill(j.state)+'</td><td>'+
      escape(j.enabled?"启用":"停用")+'</td><td>'+escape(j.interval?j.interval+" 分钟":"手动")+
      '</td><td>'+button("编辑","edit-job",j.id)+' '+previewBtn+'</td></tr>';
  }).join("");
  return title("岗位管理","同步 BOSS 职位管理中的全部岗位及状态，仅开放中岗位进入可筛选业务列表。")+
    '<section class="panel"><div class="panel-top"><h2>岗位列表</h2><div class="controls">'+button(actions.sync,"op","sync")+
    button("新增岗位","edit-job","new",true)+'</div></div>'+
    (sync?'<p class="muted">'+escape(sync)+'</p>':'')+
    (rows?'<div class="table-wrap"><table><thead><tr><th>岗位</th><th>BOSS 状态</th><th>定时预览</th><th>调度</th><th>操作</th></tr></thead><tbody>'+rows+
    '</tbody></table></div>':'<p class="empty">暂无岗位。可同步 BOSS 岗位或添加本地岗位。</p>')+'</section>'+
    '<section class="panel"><div class="panel-top"><h2>'+(job.id?"编辑岗位":"新增岗位")+'</h2></div><form class="form" id="job-form">'+
    '<input name="id" type="hidden" value="'+escape(job.id)+'"><label>岗位名称<input name="name" required value="'+escape(job.name)+
    '"></label><label>筛选要求<textarea name="request" rows="3">'+escape(job.request)+
    '</textarea></label><label>预览间隔（分钟，0 为手动）<input name="interval" type="number" min="0" max="1440" value="'+escape(job.interval)+
    '"></label><label class="check"><input name="enabled" type="checkbox" '+(job.enabled?"checked":"")+
    '>允许按计划生成预览</label>'+
    // 独立「相关经验认定标准」大面板已迁到每条条件的高级编辑弹窗；此处保留折叠入口兼容旧配置与岗位级标准
    '<details class="legacy-xp"><summary>岗位级经验认定标准 <span class="legacy-xp-hint">（旧配置，已迁到每条条件的「高级编辑」）</span></summary>'+
    '<div id="xp-manage-slot" data-xp-job="'+escape((()=>{const m=(workspace.job_records||[]).filter(r=>r.job_name===job.name);return m.length===1?m[0].job_id:""})())+'" data-xp-jobname="'+escape(job.name||"")+'"></div></details>'+
    '<button class="button is-primary" type="submit">保存岗位</button></form></section>';
};
function dispositionControl(id) {
  const key=(state.reports[state.report]?.stamp || "当前报告")+":"+id;
  const value=workspace.dispositions?.[key] || "review";
  return '<label class="review-status">本地复核状态<select id="disposition" data-record="'+escape(key)+'">'+
    Object.entries(dispositions).map(([status,label])=>'<option value="'+status+'" '+(value===status?"selected":"")+
    '>'+label+'</option>').join("")+'</select></label>';
}
$("#detail").addEventListener("change",async event=>{
  if(event.target.id!=="disposition")return;
  try {
    await post("/api/disposition",{id:event.target.dataset.record,status:event.target.value});
    await refreshWorkspace();
  } catch(error){state.message=error.message;$("#detail").close();render();}
});
// 新招呼自动回复可选的判定规则列表（与招聘任务页保持一致）
const greetingModes=[["strict_core","核心要求全部满足"],["matrix","智能矩阵权重"]];
const greetingModeLabels={strict_core:"核心要求全部满足",strict_all:"所有条件都满足（最严）",
  weighted:"核心差一点，加分项补足",matrix:"智能矩阵权重"};
const greetingModeDesc={
  strict_core:"核心要求全部满足即通过，加分项仅用于排序",
  matrix:"自定义权重与达标阈值",
  weighted:"核心达标后用加分项补足",
  strict_all:"核心与加分项全部满足才通过",
};
// 历史草稿/岗位若存的是已下线的模式，仍然显示出来，避免选项对不上
function greetingModeOptions(mode) {
  const options=greetingModes.slice();
  if(!options.some(([value])=>value===mode))options.push([mode,greetingModeLabels[mode]||mode]);
  return options;
}
const greetingHints={strict_core:"所有核心要求必须全部满足才能通过；加分项仅作参考与排序，不能弥补未满足的核心要求。",
  strict_all:"核心和加分项都要满足，最严格。",
  weighted:"核心要求可以差一点，用加分项补足：达到门槛就通过。",
  matrix:"核心全满足直接符合；核心达标但未全满时，加分项达标也可符合；勾选“必须满足”的项若不符则直接淘汰。"};
function greetingJobPolicy(name) {
  const record=(workspace.job_records||[]).find(item=>item.job_name===name);
  return (record && (workspace.job_policies||{})[record.job_id]) || {};
}
function greetingMode() {
  const draft=workspace.newGreetingDraft||{};
  return draft.decision_mode || greetingJobPolicy(draft.job).decision_mode || "strict_core";
}
function greetingMatrixStore() {
  if(workspace.greetingMatrix) return workspace.greetingMatrix;
  const draft=workspace.newGreetingDraft||{};
  const core=(draft.criteria||"").split("\n").map(line=>line.trim()).filter(Boolean);
  const bonus=(draft.preferences||"").split("\n").map(line=>line.trim()).filter(Boolean);
  const share=count=>count>0?Math.max(1,Math.min(10,Math.round(10/count))):5;
  return workspace.greetingMatrix={
    core:(core.length?core:[""]).map(text=>({text,weight:share(core.length),must_pass:false})),
    bonus:bonus.map(text=>({text,weight:5}))
  };
}
// 切离智能矩阵模式时把当前矩阵条目回写到草稿文本，避免用户输入丢失
function syncGreetingMatrixToDraft(fields) {
  if(!workspace.greetingMatrix) return fields;
  const core=(workspace.greetingMatrix.core||[]).map(row=>String(row.text||"").trim()).filter(Boolean).join("\n");
  const bonus=(workspace.greetingMatrix.bonus||[]).map(row=>String(row.text||"").trim()).filter(Boolean).join("\n");
  return {...fields,criteria:core,preferences:bonus};
}
// 判断新招呼表单当前是否已填写至少一条核心要求
function greetingHasCriteria() {
  const draft=workspace.newGreetingDraft||{};
  if(greetingMode()==="matrix") {
    const store=greetingMatrixStore();
    return (store.core||[]).some(row=>String(row.text||"").trim());
  }
  return Boolean(String(draft.criteria||"").trim());
}
// 判断新招呼表单是否已有核心要求或加分项，用于 JD 导入前决定是否提示覆盖确认
function hasGreetingExistingCriteria() {
  const draft=workspace.newGreetingDraft||{};
  const hasText=Boolean(String(draft.criteria||"").trim() || String(draft.preferences||"").trim());
  const hasMatrix=Boolean(workspace.greetingMatrix && (
    (workspace.greetingMatrix.core||[]).some(row=>String(row.text||"").trim()) ||
    (workspace.greetingMatrix.bonus||[]).some(row=>String(row.text||"").trim())
  ));
  return hasText || hasMatrix;
}
// 将 /api/jd-import 返回的核心要求与加分项回填到新招呼自动回复表单（同时兼容普通与矩阵模式）
function applyGreetingJdImport(coreList, bonusList, sourceLabel) {
  const clampWeight=value=>Math.max(1,Math.min(10,Math.round(Number(value)||1)));
  const coreRows=coreList.map(item=>({text:String(item.text||"").trim(),must_pass:item.must_pass===true,weight:clampWeight(item.weight)})).filter(row=>row.text);
  const bonusRows=bonusList.map(item=>({text:String(item.text||"").trim(),weight:clampWeight(item.weight)})).filter(row=>row.text);
  workspace.greetingMatrix={
    core:coreRows.length?coreRows:[{text:"",must_pass:false,weight:5}],
    bonus:bonusRows
  };
  const form=$("#new-greeting-form");
  const baseFields=form?Object.fromEntries(new FormData(form)):(workspace.newGreetingDraft||{});
  const criteria=coreRows.map(row=>row.text).join("\n");
  const preferences=bonusRows.map(row=>row.text).join("\n");
  saveNewGreetingDraft({...baseFields,criteria,preferences});
  if(baseFields.job){
    scheduleSaveJobRequirements({originTarget:"chat",jobName:baseFields.job,criteria,preferences,coreRows,bonusRows,source:"jd_import",immediate:true});
  }
  const mustCount=coreRows.filter(row=>row.must_pass===true).length;
  const mustNote=mustCount>0?"（含 "+mustCount+" 条硬性必选，可按需调整）":"（默认非必须满足，可按需勾选）";
  workspace.greetingJdImportNote="已从「"+sourceLabel+"」解析出 "+coreRows.length+" 条核心要求、"+bonusRows.length+" 条加分项"+mustNote;
  workspace.greetingJdImportError=false;
}
// 生成右侧执行设置卡片内的自动回复策略摘要文案
function greetingReplySummary(draft) {
  const hasMismatch=Boolean(String(draft?.mismatch_message||"").trim());
  return hasMismatch
    ?"符合条件自动发送匹配话术，明确不符合时发送不匹配话术"
    :"仅向符合条件者发送匹配话术，不匹配者不发送消息";
}
// 生成右侧「执行进度」卡片的三步状态列表
function greetingSteps() {
  const draft=workspace.newGreetingDraft||{};
  const hasJob=Boolean(String(draft.job||"").trim());
  const hasCriteria=greetingHasCriteria();
  const hasMessage=Boolean(String(draft.message??"您好，方便发一份简历吗？我这边先看一下。").trim());
  const run=currentGreetingRun();
  const isRunning=Boolean(run && ["queued","running"].includes(run.status));
  const isCompleted=Boolean(run && run.status==="completed");
  const isFailed=Boolean(run && ["failed","interrupted"].includes(run.status));
  const phaseNames={starting:"正在启动",parsing_greeting_requirements:"正在解析岗位要求",
    opening_greeting_chat:"正在打开 BOSS 沟通页",loading_new_greetings:"正在读取未读名单",
    checking_new_greetings:"正在核对会话",reading_new_greeting_resume:"正在读取简历",
    evaluating_new_greeting:"正在按岗位规则评估",sending_new_greeting_reply:"正在发送回复"};
  const progress=run?.progress||{};
  const progressText=isRunning?(run.status==="queued"?"任务已提交，等待执行":
    (phaseNames[progress.phase]||"正在执行")+
    (Number.isInteger(progress.total)&&progress.total>0?" · 已处理 "+Math.max(0,Math.min(progress.checked||0,progress.total))+"/"+progress.total+" 人":"")):"";
  const configSub=isRunning || isCompleted?"已完成岗位、规则与回复话术配置":
    !hasJob?"请先在左侧选择 BOSS 岗位":
    !hasCriteria?"请填写核心要求或点击「填入示例」":
    !hasMessage?"请填写匹配时自动回复话术":
    "条件已就绪，点击上方预览或开始自动回复";
  const runSub=isRunning?progressText:
    isCompleted?(run.result?.dryRun?"已完成未读名单预览，可继续执行筛选回复":
      "本批核验 "+(run.result?.snapshotCount??0)+" 位，已发送 "+(run.result?.successCount??0)+" 位"):
    isFailed?"本轮未能完成，可检查下方状态后重试":
    "预览未读名单或执行筛选并自动回复";
  const resultSub=isCompleted?"已生成逐人匹配度与发送依据，可在下方展开查看":
    "执行完成后查看匹配度与发送依据";
  const stepItems=[
    {label:"配置条件",sub:configSub},
    {label:"筛选与回复",sub:runSub},
    {label:"查看依据",sub:resultSub},
  ];
  const current=isCompleted?3:(isRunning || isFailed)?2:1;
  return stepItems.map((step,i)=>{
    const idx=i+1;
    const cls=idx===current?"current":idx<current?"complete":"";
    return '<li class="'+cls+'"'+(idx===current?' aria-current="step"':'')+
      '><span class="step-dot">'+(idx<current?"✓":idx)+'</span>'+
      '<span class="step-info"><strong class="step-title">'+step.label+'</strong>'+
      '<small class="step-sub">'+escape(step.sub)+'</small></span></li>';
  }).join("");
}
// 局部刷新右侧执行进度与回复策略摘要，避免重建表单导致输入失焦
function refreshGreetingSide() {
  const stepsEl=$("#greeting-steps");
  if(stepsEl)stepsEl.innerHTML=greetingSteps();
  const summaryEl=$("#greeting-reply-summary");
  if(summaryEl)summaryEl.textContent=greetingReplySummary(workspace.newGreetingDraft||{});
}
function greetingMatrixSection(kind) {
  const isCore=kind==="core";
  const rows=greetingMatrixStore()[kind]||[];
  const weighted=rows.filter(row=>!(isCore && row.must_pass));
  const total=weighted.reduce((sum,row)=>sum+Math.max(1,Number(row.weight)||1),0);
  const rowHtml=rows.map((row,index)=>{
    const mustPass=isCore && Boolean(row.must_pass);
    const weight=Math.max(1,Number(row.weight)||1);
    const pct=total>0 && !mustPass?Math.round(weight*100/total):0;
    return '<div class="matrix-row'+(mustPass?' is-veto':'')+'" data-gm-row="'+kind+':'+index+'">'+
      '<span class="matrix-idx">'+(index+1)+'</span>'+
      '<input class="matrix-text" type="text" data-gm-field="text" data-gm-kind="'+kind+'" data-gm-index="'+index+'" placeholder="'+
        (isCore?'例如：本科及以上、熟悉 LangGraph 框架':'例如：做过 RAG 项目、有大厂 AI 团队背景')+'" value="'+escape(row.text||"")+'">'+
      (isCore?'<label class="matrix-toggle"><input type="checkbox" data-gm-field="must_pass" data-gm-kind="'+kind+'" data-gm-index="'+index+'"'+
        (mustPass?' checked':'')+'><span class="matrix-switch" aria-hidden="true"></span><span>必须满足</span></label>':'')+
      (mustPass?'<div class="matrix-locked">硬性必选 · 不计权重</div>':
        '<div class="matrix-weight-wrap"><input class="matrix-weight" type="number" min="1" max="10" step="1" data-gm-field="weight" data-gm-kind="'+kind+'" data-gm-index="'+index+'" value="'+
        escape(row.weight??1)+'"><span>分</span><span class="matrix-pct">'+pct+'%</span></div>')+
      '<button type="button" class="matrix-del" data-gm-remove="'+kind+':'+index+'" aria-label="删除">×</button></div>';
  }).join("");
  return '<div class="matrix-section" data-gm-section="'+kind+'">'+
    '<div class="matrix-head"><div class="matrix-title"><span class="matrix-dot '+(isCore?'is-core':'is-bonus')+'"></span>'+
      '<strong>'+(isCore?'核心要求':'加分项（优先考虑）')+'</strong>'+
      (isCore?'<span class="matrix-sub">“必须满足”项为硬红线，不参与权重打分；单条分值范围 1-10</span>':'<span class="matrix-sub">单条分值范围 1-10</span>')+
    '</div></div>'+
    '<div class="matrix-list">'+rowHtml+'</div>'+
    '<button type="button" class="matrix-add" data-gm-add="'+kind+'">+ 添加'+(isCore?'核心要求':'加分项')+'</button></div>';
}
function refreshGreetingMatrix(kind) {
  const section=document.querySelector('[data-gm-section="'+kind+'"]');
  if(!section)return;
  const isCore=kind==="core";
  const rows=greetingMatrixStore()[kind]||[];
  const weighted=rows.filter(row=>!(isCore && row.must_pass));
  const total=weighted.reduce((sum,row)=>sum+Math.max(1,Number(row.weight)||1),0);
  rows.forEach((row,index)=>{
    const pctEl=section.querySelector('[data-gm-row="'+kind+':'+index+'"] .matrix-pct');
    if(pctEl)pctEl.textContent=(total>0 && !(isCore && row.must_pass)?Math.round(Math.max(1,Number(row.weight)||1)*100/total):0)+"%";
  });
}
function newGreetingPanel() {
  if(workspace.mode==="mock") {
    return '<section class="task-card"><p class="muted">当前为离线演示模式，请在连接模式下使用「新招呼自动回复」。</p></section>';
  }
  const draft=workspace.newGreetingDraft||{};
  const selectedJob=workspace.published_jobs.includes(draft.job)?draft.job:"";
  const jobs=workspace.published_jobs.map(name=>'<option value="'+escape(name)+'" '+
    (name===selectedJob?"selected":"")+'>'+escape(name)+'</option>').join("");
  const mode=greetingMode();
  const matrix=mode==="matrix";
  const policy=greetingJobPolicy(selectedJob);
  const corePct=draft.min_core_percent ?? policy.min_core_percent ?? 70;
  const bonusPct=draft.min_bonus_percent ?? policy.min_bonus_percent ?? 40;
  const sync=typeof syncStatus==="function"?syncStatus():"";
  const activeRun=currentGreetingRun();
  const isBusy=Boolean(activeRun && ["queued","running"].includes(activeRun.status));
  const syncBusy=workspace.runs.some(run=>run.action==="sync" && ["queued","running"].includes(run.status));
  const modeCards=greetingModeOptions(mode).map(([value,text])=>'<label class="policy-card'+(mode===value?' is-selected':'')+'">'+
    '<input type="radio" name="decision_mode" value="'+value+'"'+(mode===value?' checked':'')+'>'+
    '<span class="policy-radio-dot" aria-hidden="true"></span>'+
    '<span class="policy-card-body"><span class="policy-card-title">'+escape(text)+
    (value==="strict_core"?'<em class="policy-rec-tag">推荐</em>':'')+
    '</span><span class="policy-card-desc">'+escape(greetingModeDesc[value] || greetingHints[value] || "")+
    '</span></span></label>').join("");
  const primaryLabel=!selectedJob?"请先选择 BOSS 岗位":isBusy?"正在执行…":"按指定人数筛选并回复";
  return '<form class="task-console enter" id="new-greeting-form">'+
    '<div class="task-main">'+
      '<section class="task-card task-job-card">'+
        '<div class="task-job-row greeting-job-row">'+
          '<label class="task-job-label" for="greeting-job">BOSS 岗位</label>'+
          '<div class="task-job-controls">'+
            '<select id="greeting-job" name="job" required><option value="">请先选择岗位</option>'+jobs+'</select>'+
            '<button type="button" class="button task-sync-btn" data-op="sync"'+(syncBusy?' disabled':'')+'>同步岗位</button>'+
          '</div>'+
        '</div>'+
        (sync?'<p class="task-sync-meta greeting-sync-meta"><span id="greeting-sync" role="status">'+escape(sync)+'</span></p>':'')+
        (workspace.published_jobs.length?'':'<p class="notice">暂无岗位。请先点击「同步岗位」。</p>')+
        '<hr class="task-card-divider">'+
        '<div class="task-policy-block">'+
          '<div class="task-policy-head"><span class="task-job-label">判定规则</span>'+
            '<span class="greeting-policy-priority">优先级：本页选择 &gt; 岗位默认规则</span>'+
          '</div>'+
          '<div class="policy-cards is-horizontal" role="radiogroup" aria-label="判定规则">'+modeCards+'</div>'+
          (matrix?
            '<div class="policy-matrix greeting-policy-matrix">'+
              '<div class="matrix-param"><label>核心最低达标率 <span class="matrix-unit"><input name="min_core_percent" type="number" min="0" max="100" value="'+escape(corePct)+'">%</span></label><small>低于此比例直接不合适，不再看加分项</small></div>'+
              '<div class="matrix-param"><label>加分补足达标率 <span class="matrix-unit"><input name="min_bonus_percent" type="number" min="0" max="100" value="'+escape(bonusPct)+'">%</span></label><small>核心未全满时的加分门槛（加分项少于 3 条时仅作加分）</small></div>'+
            '</div>':
            '<p class="task-helper greeting-policy-hint" id="greeting-policy-hint">'+escape(greetingHints[mode]||"")+'</p>')+
        '</div>'+
      '</section>'+
      '<section class="task-card task-criteria-card">'+
        '<div class="task-card-head">'+
          '<div class="task-card-title-group">'+
            '<h2>填写筛选条件与加分项</h2>'+
            renderJobReqSaveBadge("chat")+
          '</div>'+
          '<div class="controls">'+
            '<button type="button" class="button is-small is-soft" data-use-greeting-requirements="1"'+(!selectedJob || state.jdImporting || jobReqSyncing.chat?' disabled':'')+'>'+(jobReqSyncing.chat?'AI正在解析中...':'重新同步 BOSS JD')+'</button>'+
            '<button type="button" class="button is-small task-example-btn" data-use-greeting-example="1"'+(state.jdImporting || jobReqSyncing.chat?' disabled':'')+'>填入示例</button>'+
          '</div>'+
        '</div>'+
        (state.jdImporting || jobReqSyncing.chat?aiParsingPlaceholder():matrix?
          '<div id="greeting-matrix-requirements">'+greetingMatrixSection("core")+greetingMatrixSection("bonus")+'</div>':
          '<div class="req-group"><label class="req-field" for="greeting-criteria">'+
            '<span class="req-label"><span>1. 核心要求</span><span class="req-badge is-core">必须满足</span></span>'+
            '<textarea id="greeting-criteria" name="criteria" rows="4" maxlength="5000" required '+
            'placeholder="每行一条，例如：&#10;本科及以上&#10;计算机类专业">'+escape(draft.criteria||"")+'</textarea></label></div>'+
          '<div class="req-group"><label class="req-field" for="greeting-preferences">'+
            '<span class="req-label"><span>2. 加分项</span><span class="req-badge is-bonus">优先考虑</span></span>'+
            '<textarea id="greeting-preferences" name="preferences" rows="3" maxlength="5000" '+
            'placeholder="每行一条，例如：&#10;人工智能或计算机科学与技术专业&#10;有 AI Agent 实操经验">'+escape(draft.preferences||"")+'</textarea></label></div>')+
        '<p class="task-helper">逐条填写自动区分必选与优先；执行时将核验候选人在线简历并展示判断依据。</p>'+
      '</section>'+
      '<section class="task-card greeting-reply-card">'+
        '<div class="task-card-head">'+
          '<h2>自动回复话术</h2>'+
          '<span class="greeting-card-tip">符合必发，不匹配留空不发</span>'+
        '</div>'+
        '<div class="form-grid-2 greeting-reply-grid">'+
          '<label class="req-field" for="greeting-message">'+
            '<span class="req-label"><span>匹配时回复</span><span class="req-badge is-core">必发</span></span>'+
            '<textarea id="greeting-message" name="message" rows="3" maxlength="2000" required>'+
            escape(draft.message??"您好，方便发一份简历吗？我这边先看一下。")+'</textarea></label>'+
          '<label class="req-field" for="greeting-mismatch-message">'+
            '<span class="req-label"><span>不匹配时回复</span><span class="req-badge is-bonus">可选 · 留空不发</span></span>'+
            '<textarea id="greeting-mismatch-message" name="mismatch_message" rows="3" maxlength="2000" '+
            'placeholder="留空时不向不匹配的候选人发送消息">'+escape(draft.mismatch_message||"")+'</textarea></label>'+
        '</div>'+
      '</section>'+
    '</div>'+
    '<aside class="task-side-col">'+
      '<div class="task-side">'+
        '<h2 class="task-side-title">执行设置</h2>'+
        '<label class="task-count-row" for="greeting-count">'+
          '<span>本批最多检查</span>'+
          '<span class="task-count-input"><input id="greeting-count" name="count" type="number" min="1" max="15" step="1" required value="'+escape(draft.count??5)+'"><i>人</i></span>'+
        '</label>'+
        '<hr class="task-side-divider">'+
        '<div class="greeting-side-summary">'+
          '<span class="greeting-side-label">回复策略</span>'+
          '<p id="greeting-reply-summary" class="task-side-note">'+escape(greetingReplySummary(draft))+'</p>'+
        '</div>'+
        '<hr class="task-side-divider">'+
        '<div class="task-side-actions">'+
          '<button type="submit" class="button is-primary task-parse-btn" value="reply"'+(!selectedJob || isBusy?' disabled':'')+'>'+primaryLabel+'</button>'+
          '<button type="submit" class="button task-reparse-btn" value="reply-all"'+(!selectedJob || isBusy?' disabled':'')+'>一键全部回复新招呼（不限人数）</button>'+
          '<button type="submit" class="button task-reparse-btn" value="preview"'+(!selectedJob || isBusy?' disabled':'')+'>预览未读名单</button>'+
        '</div>'+
      '</div>'+
      '<section class="task-progress-card" aria-label="新招呼执行进度">'+
        '<h2 class="task-progress-title">执行进度</h2>'+
        '<ol id="greeting-steps" class="task-steps">'+greetingSteps()+'</ol>'+
      '</section>'+
    '</aside>'+
  '</form>';
}
// 渲染底部全宽的「筛选与自动回复结果」卡片（统一采用招聘任务页左色条状态卡风格）
function newGreetingResultCard(run) {
  if(!run) {
    return '<section class="task-card greeting-result-empty">'+
      '<div class="task-card-head"><h2>筛选与自动回复结果</h2><span class="task-filter-badge">待执行</span></div>'+
      '<p class="muted">执行「预览未读名单」或「筛选并自动回复」后，本区会展示本批统计指标、候选人匹配度与逐条简历依据。</p>'+
    '</section>';
  }
  const isRunning=["queued","running"].includes(run.status);
  const isCompleted=run.status==="completed";
  const isFailed=run.status==="failed";
  const toneClass=isCompleted?"is-pass":isFailed?"is-fail":isRunning?"is-running":"is-warn";
  const pillType=isCompleted?"PASS":isFailed?"FAIL":"UNKNOWN";
  const date=new Date(run.created);
  const formatted=Number.isNaN(date.getTime())?"":date.toLocaleString("zh-CN",{hour12:false});
  const meta=[run.job,actions[run.action],formatted].filter(Boolean).join(" · ");
  return '<section class="task-run-card '+toneClass+' greeting-run-card" role="status">'+
    '<div class="task-run-head">'+
      '<div class="task-run-meta"><span class="task-run-dot" aria-hidden="true"></span><div><h2>筛选与自动回复结果</h2><p>'+
        escape(meta || "最近一次执行")+'</p></div></div>'+
      '<div class="task-run-right"><span class="pill '+pillType+'">'+escape(phases[run.status] || run.status)+'</span></div>'+
    '</div>'+
    '<div class="task-run-body">'+renderRun(run,"body")+'</div>'+
  '</section>';
}
operationPages.chat=()=>{
  const run=currentGreetingRun();
  return '<div class="task-header enter">'+
      '<div class="task-header-copy"><h1>新招呼自动回复</h1>'+
        '<p class="subtitle">选定岗位与判定规则，填写筛选条件与自动回复话术，按未读新招呼自动核验并发送</p></div>'+
      (workspace.mode!=="mock"?
        '<div class="task-jd-import"><div class="task-jd-import-row">'+
          '<button type="button" class="button task-jd-btn'+(state.jdImporting?' is-loading':'')+'" data-open-jd-import="chat"'+(state.jdImporting?' disabled':'')+'>'+
            '<svg class="icon" aria-hidden="true"><use href="#i-jd"></use></svg>'+
            '<span>'+(state.jdImporting?'正在解析 JD…':'导入岗位 JD')+'</span>'+
          '</button>'+
          '<button type="button" class="button task-jd-btn" data-launch-page="chat">'+
            '<svg class="icon" aria-hidden="true"><use href="#i-chat"></use></svg>'+
            '<span>打开 BOSS 沟通页</span>'+
          '</button>'+
        '</div>'+
        (workspace.greetingJdImportNote?'<p class="task-jd-status'+(workspace.greetingJdImportError?' is-error':'')+'" role="status">'+escape(workspace.greetingJdImportNote)+'</p>':'')+
        '</div>':'')+
    '</div>'+
    newGreetingPanel()+
    newGreetingResultCard(run);
};

const faqCategories={company:"公司介绍",job:"岗位与工作时间",compensation:"薪资福利",department:"部门与团队"};
const faqEditor={job:"",category:"company",document:null,busy:false,dirty:false,error:false,message:"",query:"",autoTried:false};
// 匹配单条问答的问题或答案关键词
function faqRowMatches(question, answer="") {
  const q=faqEditor.query.trim().normalize("NFKC").toLowerCase();
  if(!q)return true;
  return String(question||"").normalize("NFKC").toLowerCase().includes(q) ||
    String(answer||"").normalize("NFKC").toLowerCase().includes(q);
}
function faqSearchStatus(count, total) {
  if(!faqEditor.query.trim())return "";
  return count?"找到 "+count+" / "+total+" 条":"没有匹配的问答";
}
// 实时过滤问答卡片列表并更新匹配状态与空搜索提示
function filterFaqQuestions(form) {
  if(!form)return;
  const rows=form.querySelectorAll("[data-faq-row]");
  let count=0;
  for(const row of rows){
    const q=row.querySelector("[name=question]")?.value||"";
    const a=row.querySelector("[name=answer]")?.value||"";
    row.hidden=!faqRowMatches(q,a);
    if(!row.hidden)count++;
  }
  const statusEl=form.querySelector("[data-faq-search-status]");
  if(statusEl)statusEl.textContent=faqSearchStatus(count,rows.length);
  const emptyEl=form.querySelector("[data-faq-search-empty]");
  if(emptyEl)emptyEl.hidden=!(faqEditor.query.trim() && rows.length>0 && count===0);
}
// 局部更新吸顶工具栏的保存状态徽章与保存按钮样式，避免打断输入焦点
function updateFaqStatusUI() {
  const statusEl=$("#faq-save-status");
  if(statusEl){
    statusEl.textContent=faqEditor.message || (faqEditor.dirty?"有未保存的修改":"已同步最新");
    statusEl.className="faq-status-badge"+(faqEditor.error?" is-error":faqEditor.dirty?" is-dirty":" is-clean");
  }
  const saveBtn=$("#faq-save-btn");
  if(saveBtn)saveBtn.classList.toggle("is-dirty",Boolean(faqEditor.dirty));
}
// 加载指定适用范围与分类的问答数据（切换前若存在未保存改动则弹窗确认）
async function loadFaqScope(job, category, {askIfDirty=true}={}) {
  if(faqEditor.busy || workspace.mode==="mock")return false;
  const nextJob=job && workspace.published_jobs.includes(job)?job:"";
  const nextCategory=nextJob && faqCategories[category]?category:"company";
  if(askIfDirty && faqEditor.dirty){
    const ok=await confirmAction("当前有未保存的修改，切换范围会放弃这些修改，继续吗？","放弃并切换");
    if(!ok){
      render();
      return false;
    }
  }
  faqEditor.job=nextJob;
  faqEditor.category=nextCategory;
  faqEditor.busy=true;
  faqEditor.error=false;
  faqEditor.autoTried=true;
  faqEditor.message="正在加载问答…";
  render();
  try{
    const data=await post("/api/knowledge-faq",{job:nextJob,category:nextCategory,action:"read"});
    faqEditor.document={job:nextJob,category:nextCategory,...data};
    faqEditor.query="";
    faqEditor.dirty=false;
    faqEditor.error=false;
    faqEditor.message="已加载 "+data.faq.length+" 条问答";
    return true;
  }catch(error){
    faqEditor.error=true;
    faqEditor.message=error.message || "加载问答失败";
    return false;
  }finally{
    faqEditor.busy=false;
    render();
  }
}
operationPages["knowledge-faq"]=()=>{
  const doc=faqEditor.document;
  const syncBusy=workspace.runs.some(run=>run.action==="sync" && ["queued","running"].includes(run.status));
  const selectedJob=workspace.published_jobs.includes(faqEditor.job)?faqEditor.job:"";
  if(faqEditor.job && !selectedJob && workspace.connection==="online"){
    faqEditor.job="";
    faqEditor.category="company";
  }
  if(workspace.mode!=="mock" && workspace.connection==="online" && !doc && !faqEditor.busy && !faqEditor.autoTried){
    setTimeout(()=>loadFaqScope(selectedJob,faqEditor.category,{askIfDirty:false}),0);
  }
  const header='<div class="task-header enter">'+
    '<div class="task-header-copy"><h1>知识库维护</h1>'+
      '<p class="subtitle">维护通用公司与各岗位常见问答，保存后立即同步到知识库预览与自动回复</p></div>'+
    (workspace.mode!=="mock"?
      '<div class="task-jd-import"><div class="task-jd-import-row">'+
        '<button type="button" class="button task-jd-btn" data-go="knowledge-reply">'+
          '<svg class="icon" aria-hidden="true"><use href="#i-chat"></use></svg>'+
          '<span>返回沟通知识库回复</span>'+
        '</button>'+
        '<button type="button" class="button task-jd-btn" data-op="sync"'+(syncBusy?' disabled':'')+'>'+
          '<span>'+(syncBusy?'正在同步岗位…':'同步岗位')+'</span>'+
        '</button>'+
      '</div></div>':'')+
  '</div>';
  if(workspace.mode==="mock"){
    return header+'<section class="task-card"><p class="muted">当前为离线演示模式，请在连接模式下维护知识库。</p></section>';
  }
  const jobs=workspace.published_jobs.map(name=>'<option value="'+escape(name)+'" '+
    (name===selectedJob?"selected":"")+'>'+escape(name)+'</option>').join("");
  const activeCat=selectedJob?faqEditor.category:"company";
  const categoryTabs=Object.entries(faqCategories).map(([key,label])=>{
    const disabled=!selectedJob && key!=="company";
    const active=key===activeCat;
    return '<button type="button" class="faq-cat-tab'+(active?' is-active':'')+'" data-faq-category="'+key+'"'+
      (disabled || faqEditor.busy?' disabled':'')+
      ' title="'+(disabled?'请先选择具体岗位后再维护该分类':'切换到「'+label+'」')+'">'+escape(label)+'</button>';
  }).join("");
  const scopeCard='<section class="task-card faq-scope-card enter" id="knowledge-faq-scope">'+
    '<div class="faq-scope-row">'+
      '<label class="task-job-label" for="faq-scope-job">适用范围</label>'+
      '<div class="faq-scope-controls">'+
        '<select id="faq-scope-job" name="job"'+(faqEditor.busy?' disabled':'')+'>'+
          '<option value="">通用公司问答（全岗位兜底）</option>'+jobs+
        '</select>'+
        '<span class="faq-scope-tip">'+(selectedJob?'优先匹配该岗位问答，未命中时兜底通用公司问答':'所有岗位共用，适合维护公司介绍、地址、规模等通用问题')+'</span>'+
      '</div>'+
    '</div>'+
    '<div class="faq-scope-row faq-cat-row">'+
      '<span class="task-job-label">问答类别</span>'+
      '<div class="faq-cat-tabs" role="tablist" aria-label="问答类别">'+categoryTabs+'</div>'+
    '</div>'+
  '</section>';
  let editorHtml="";
  if(doc){
    const matchedCount=doc.faq.filter(row=>faqRowMatches(row.question,row.answer)).length;
    const statusText=faqEditor.message || (faqEditor.dirty?"有未保存的修改":"已同步最新");
    const statusClass="faq-status-badge"+(faqEditor.error?" is-error":faqEditor.dirty?" is-dirty":" is-clean");
    const rowsHtml=doc.faq.length?doc.faq.map((row,index)=>{
      const hidden=!faqRowMatches(row.question,row.answer);
      return '<article class="faq-item" data-faq-row'+(hidden?' hidden':'')+'>'+
        '<div class="faq-item-head">'+
          '<span class="faq-idx">'+(index+1)+'</span>'+
          '<label class="faq-q-wrap" aria-label="问题 '+(index+1)+'">'+
            '<span class="faq-badge is-q" aria-hidden="true">Q</span>'+
            '<input name="question" type="text" required maxlength="300" placeholder="输入候选人常问的问题（最多 300 字）" value="'+escape(row.question)+'">'+
          '</label>'+
          '<button type="button" class="faq-remove-btn" data-remove-faq="'+index+'" title="移除此条问答" aria-label="移除问答 '+(index+1)+'">×</button>'+
        '</div>'+
        '<label class="faq-a-wrap" aria-label="答案 '+(index+1)+'">'+
          '<span class="faq-badge is-a" aria-hidden="true">A</span>'+
          '<textarea name="answer" rows="2" required maxlength="1500" placeholder="输入标准答复内容（最多 1500 字）">'+escape(row.answer)+'</textarea>'+
        '</label>'+
      '</article>';
    }).join(""):
    '<div class="faq-empty-box">'+
      '<p>当前分类下暂无问答</p>'+
      '<button type="button" class="button is-primary" data-add-faq="1">+ 添加第一条问答</button>'+
    '</div>';
    editorHtml='<form class="faq-editor-form enter" id="knowledge-faq-editor">'+
      '<div class="faq-toolbar">'+
        '<div class="faq-toolbar-meta">'+
          '<strong>'+escape(doc.job || "通用公司问答")+' · '+escape(faqCategories[doc.category])+'</strong>'+
          '<span class="faq-count-chip">'+doc.faq.length+' / 100 条</span>'+
          '<span id="faq-save-status" class="'+statusClass+'" role="status">'+escape(statusText)+'</span>'+
        '</div>'+
        '<div class="faq-toolbar-right">'+
          '<div class="faq-search-box">'+
            '<input type="search" id="knowledge-faq-search" placeholder="搜索问题或答案关键词…" value="'+escape(faqEditor.query)+'">'+
            '<span class="faq-search-count" role="status" data-faq-search-status>'+escape(faqSearchStatus(matchedCount,doc.faq.length))+'</span>'+
          '</div>'+
          '<button type="button" class="button faq-add-btn" data-add-faq="1"'+(faqEditor.busy || doc.faq.length>=100?' disabled':'')+'>+ 添加问答</button>'+
          '<button type="submit" id="faq-save-btn" class="button is-primary faq-save-btn'+(faqEditor.dirty?' is-dirty':'')+'"'+(faqEditor.busy?' disabled':'')+'>'+(faqEditor.busy?'保存中…':'保存问答')+'</button>'+
        '</div>'+
      '</div>'+
      '<div class="faq-list">'+rowsHtml+'</div>'+
      '<p class="faq-search-empty muted" data-faq-search-empty'+(faqEditor.query.trim() && doc.faq.length>0 && matchedCount===0?'':' hidden')+'>没有找到包含当前关键词的问答，可清空搜索词或点击「+ 添加问答」。</p>'+
    '</form>';
  }else{
    editorHtml='<section class="task-card faq-loading-card"><p class="'+(faqEditor.error?'danger':'muted')+'" role="status">'+
      escape(faqEditor.message || (faqEditor.busy?"正在加载问答…":"正在准备知识库…"))+'</p>'+
      (faqEditor.error?'<div class="controls"><button type="button" class="button" data-faq-category="'+escape(activeCat)+'">重新加载</button></div>':'')+
    '</section>';
  }
  return header+scopeCard+editorHtml;
};
function readFaqEditor(form) {
  const data=new FormData(form);
  const answers=data.getAll("answer");
  return data.getAll("question").map((question,index)=>({question,answer:answers[index]}));
}
// 获取当前选中的或最近一条沟通知识库回复运行记录
function currentKnowledgeReplyRun() {
  const selected=selectedRun();
  return selected?.action.startsWith("knowledge-reply-")?selected:
    workspace.runs.find(item=>item.action.startsWith("knowledge-reply-"));
}
// 渲染沟通知识库回复运行中的进度条
function knowledgeReplyProgress(run) {
  const updates={
    starting:"正在启动，准备打开 BOSS 沟通中",
    checking_knowledge_reply:"正在核对未读会话并检索知识库",
    sending_knowledge_reply:"正在发送命中的知识库回复"
  };
  const progress=run.progress||{};
  const total=Number.isInteger(progress.total) && progress.total>0?progress.total:null;
  const checked=Number.isInteger(progress.checked) && progress.checked>=0?progress.checked:0;
  const label=run.status==="queued"?"等待执行":updates[progress.phase]||"正在执行";
  const countText=total?("已处理 "+Math.min(checked,total)+" / "+total+" 条"):(checked>0?("已核对 "+checked+" 条"):"");
  return '<div class="greeting-progress"><div><strong>'+escape(label)+'</strong>'+
    (countText?'<span>'+escape(countText)+'</span>':'')+'</div>'+
    '<progress aria-label="知识库回复运行进度" '+(total?'value="'+Math.min(checked,total)+'" max="'+total+'"':'')+'></progress>'+
    (isWorkspaceStale()?'<p class="subtitle">页面在后台，进度可能滞后</p>':"")+'</div>';
}
// 渲染沟通知识库回复的结果明细表（带状态药丸标签与来源层级）
function knowledgeReplyResults(rows, reasons) {
  if(!rows.length)return '<p class="muted">本批未发现需要处理的未读会话。</p>';
  const html=rows.map(row=>{
    const isSent=Boolean(row.sent);
    const isDryMatch=!isSent && row.reason==="dry_run";
    const isError=!isSent && ["send_failed","fill_failed"].includes(row.reason);
    const statusText=isSent?"已发送":reasons[row.reason]||"发送未确认";
    const tone=isSent || isDryMatch?"pass":isError?"fail":"notice";
    const questionHtml=row.question?'<div class="kb-cell-text">'+escape(row.question).replaceAll("\n","<br>")+'</div>':'<span class="muted">—</span>';
    const replyHtml=row.reply?'<div class="kb-cell-text">'+escape(row.reply).replaceAll("\n","<br>")+'</div>':'<span class="muted">—</span>';
    const sourceHtml=(row.folder || row.faq)
      ?'<div class="kb-source">'+(row.folder?'<span class="kb-source-tag">'+escape(row.folder)+'</span>':'')+
        (row.faq?'<span class="kb-source-faq">'+escape(row.faq)+'</span>':'')+'</div>'
      :'<span class="muted">—</span>';
    return '<tr class="kb-result-row"><th scope="row">'+escape(row.candidate||"候选人")+'</th>'+
      '<td>'+questionHtml+'</td>'+
      '<td>'+replyHtml+'</td>'+
      '<td>'+sourceHtml+'</td>'+
      '<td><span class="greeting-state" data-tone="'+tone+'">'+escape(statusText)+'</span></td></tr>';
  }).join("");
  return '<div class="table-wrap"><table class="kb-results"><thead><tr>'+
    '<th scope="col">候选人</th><th scope="col">汇总问题／消息摘要</th><th scope="col">回复正文</th>'+
    '<th scope="col">知识库来源</th><th scope="col">状态</th></tr></thead><tbody>'+html+'</tbody></table></div>';
}
// 按岗位缓存知识库各分类问答条数，保存知识库时自动失效
const knowledgeCoverageCache={companyCount:null,companyLoading:false,jobs:{}};
// 按需拉取通用公司问答或指定岗位各分类的问答条数，避免增加轮询负担
async function loadKnowledgeCoverage(job) {
  if(workspace.mode==="mock" || workspace.connection==="offline")return;
  const needCompany=knowledgeCoverageCache.companyCount===null && !knowledgeCoverageCache.companyLoading;
  const validJob=Boolean(job && workspace.published_jobs.includes(job));
  const entry=validJob?knowledgeCoverageCache.jobs[job]:null;
  const needJob=validJob && !entry;
  if(!needCompany && !needJob)return;
  if(needCompany)knowledgeCoverageCache.companyLoading=true;
  if(needJob)knowledgeCoverageCache.jobs[job]={loading:true,error:"",counts:{},total:0};
  const tasks=[];
  if(needCompany){
    tasks.push(post("/api/knowledge-faq",{job:"",category:"company",action:"read"})
      .then(data=>{knowledgeCoverageCache.companyCount=Array.isArray(data.faq)?data.faq.length:0;})
      .catch(()=>{knowledgeCoverageCache.companyCount=null;})
      .finally(()=>{knowledgeCoverageCache.companyLoading=false;}));
  }
  if(needJob){
    const cats=Object.keys(faqCategories);
    tasks.push(Promise.all(cats.map(category=>
      post("/api/knowledge-faq",{job,category,action:"read"})
        .then(data=>[category,Array.isArray(data.faq)?data.faq.length:0])
    )).then(pairs=>{
      const counts=Object.fromEntries(pairs);
      const total=pairs.reduce((sum,[,n])=>sum+n,0);
      knowledgeCoverageCache.jobs[job]={loading:false,error:"",counts,total};
    }).catch(error=>{
      knowledgeCoverageCache.jobs[job]={loading:false,error:error.message||"知识库统计读取失败",counts:{},total:0};
    }));
  }
  await Promise.all(tasks);
  refreshKnowledgeCoverage();
}
// 生成「知识库覆盖情况」卡片主体内容
function knowledgeCoverageBody(selectedJob) {
  const companyCount=knowledgeCoverageCache.companyCount;
  const companyBadge=companyCount===null
    ?(knowledgeCoverageCache.companyLoading?"读取中…":"点击查看")
    :(companyCount+" 条");
  if(!selectedJob){
    return '<div class="kb-coverage-empty">'+
      '<p class="muted">请先在上方选择 BOSS 岗位，系统会自动检查该岗位的 4 类专属问答与通用公司问答覆盖情况。</p>'+
      '<button type="button" class="kb-cat-tile is-global" data-open-knowledge-faq="global:company">'+
        '<span class="kb-cat-name">通用公司问答（全岗位兜底）</span>'+
        '<span class="kb-cat-count'+(companyCount===0?' is-empty':'')+'">'+escape(companyBadge)+'</span>'+
      '</button></div>';
  }
  const entry=knowledgeCoverageCache.jobs[selectedJob];
  if(!entry || entry.loading){
    return '<p class="muted">正在检查「'+escape(selectedJob)+'」的知识库覆盖情况…</p>';
  }
  if(entry.error){
    return '<p class="notice">'+escape(entry.error)+'</p>';
  }
  const tiles=Object.entries(faqCategories).map(([key,label])=>{
    const count=entry.counts[key]??0;
    return '<button type="button" class="kb-cat-tile'+(count===0?' is-empty':'')+'" data-open-knowledge-faq="job:'+key+'">'+
      '<span class="kb-cat-name">'+escape(label)+'</span>'+
      '<span class="kb-cat-count'+(count===0?' is-empty':'')+'">'+count+' 条</span>'+
    '</button>';
  }).join("");
  const summaryNote=entry.total>0
    ?'该岗位已配置 '+entry.total+' 条专属问答'+(companyCount!==null?'，另可兜底 '+companyCount+' 条通用公司问答':'')+'；点击任意分类可直接维护。'
    :'该岗位尚未维护专属问答'+(companyCount>0?'（当前仅依赖 '+companyCount+' 条通用公司问答兜底）':'')+'，建议点击下方分类提前补充。';
  return '<div class="kb-cat-grid">'+tiles+'</div>'+
    '<div class="kb-coverage-foot">'+
      '<p class="kb-coverage-note'+(entry.total===0?' is-warn':'')+'">'+escape(summaryNote)+'</p>'+
      '<button type="button" class="kb-global-link" data-open-knowledge-faq="global:company">通用公司问答（'+escape(companyBadge)+'）→</button>'+
    '</div>';
}
// 局部刷新知识库覆盖卡片，避免重建表单打断输入焦点
function refreshKnowledgeCoverage() {
  const el=$("#knowledge-coverage");
  if(!el)return;
  const draft=workspace.knowledgeReplyDraft||{};
  const selectedJob=workspace.published_jobs.includes(draft.job)?draft.job:"";
  el.innerHTML=knowledgeCoverageBody(selectedJob);
}
// 跳转到「知识库维护」页并自动带入目标岗位与分类
async function openKnowledgeFaqTarget(targetSpec) {
  if(faqEditor.dirty){
    navigate("knowledge-faq");
    return;
  }
  const draft=workspace.knowledgeReplyDraft||{};
  const selectedJob=workspace.published_jobs.includes(draft.job)?draft.job:"";
  let job=selectedJob;
  let category=selectedJob?"job":"company";
  if(targetSpec==="global:company"){
    job="";
    category="company";
  }else if(targetSpec && targetSpec.startsWith("job:")){
    category=targetSpec.slice(4);
    if(!job)category="company";
  }
  faqEditor.job=job;
  faqEditor.category=job?category:"company";
  faqEditor.document=null;
  faqEditor.query="";
  faqEditor.dirty=false;
  faqEditor.error=false;
  faqEditor.autoTried=true;
  navigate("knowledge-faq");
  await loadFaqScope(faqEditor.job,faqEditor.category,{askIfDirty:false});
}
// 生成右侧执行设置卡片内的回复策略摘要文案
function knowledgeReplyStrategySummary(draft) {
  return draft?.deep==="1"
    ?"深度预览将逐个打开会话并由 AI 合并待回答问题后再检索（会标为已读）；批量回复发送前会二次确认。"
    :"普通预览仅读取未读列表摘要，不改动未读状态；批量回复仅发送知识库明确完整命中的内容。";
}
// 生成右侧「执行进度」卡片的三步状态列表
function knowledgeReplySteps() {
  const draft=workspace.knowledgeReplyDraft||{};
  const hasJob=Boolean(draft.job && workspace.published_jobs.includes(draft.job));
  const isDeep=draft.deep==="1";
  const run=currentKnowledgeReplyRun();
  const isRunning=Boolean(run && ["queued","running"].includes(run.status));
  const isCompleted=Boolean(run && run.status==="completed");
  const isFailed=Boolean(run && ["failed","interrupted"].includes(run.status));
  const phaseNames={
    starting:"正在启动并打开 BOSS 沟通中",
    checking_knowledge_reply:"正在核对未读会话并检索知识库",
    sending_knowledge_reply:"正在发送命中的知识库回复"
  };
  const progress=run?.progress||{};
  const progressText=isRunning?(run.status==="queued"?"任务已提交，等待执行":
    (phaseNames[progress.phase]||"正在执行")+
    (Number.isInteger(progress.checked) && progress.checked>0?" · 已核对 "+progress.checked+" 条":"")):"";
  const configSub=isRunning || isCompleted?"已选定岗位与检索模式":
    !hasJob?"请先在左侧选择 BOSS 岗位":
    (isDeep?"已选深度预览模式":"已选普通预览模式")+"，可点击上方开始执行";
  const resultRows=Array.isArray(run?.result?.results)?run.result.results:[];
  const matchedCount=resultRows.filter(row=>row.reason==="dry_run").length;
  const runSub=isRunning?progressText:
    isCompleted?(run.result?.dryRun
      ?"已完成预览：检查 "+(run.result?.snapshotCount??resultRows.length)+" 条，拟命中 "+matchedCount+" 条"
      :"已完成回复：检查 "+(run.result?.snapshotCount??resultRows.length)+" 条，已发送 "+(run.result?.successCount??0)+" 条"):
    isFailed?"本轮未能完成，可查看下方错误后重试":
    "预览待答复内容或确认后批量发送";
  const resultSub=isCompleted?"已生成逐条回复正文、知识库来源与待人工处理清单":
    "执行完成后查看命中明细与待人工清单";
  const stepItems=[
    {label:"选择岗位与模式",sub:configSub},
    {label:"检索与回复",sub:runSub},
    {label:"核对结果",sub:resultSub}
  ];
  const current=isCompleted?3:(isRunning || isFailed)?2:1;
  return stepItems.map((step,i)=>{
    const idx=i+1;
    const cls=idx===current?"current":idx<current?"complete":"";
    return '<li class="'+cls+'"'+(idx===current?' aria-current="step"':'')+
      '><span class="step-dot">'+(idx<current?"✓":idx)+'</span>'+
      '<span class="step-info"><strong class="step-title">'+step.label+'</strong>'+
      '<small class="step-sub">'+escape(step.sub)+'</small></span></li>';
  }).join("");
}
// 局部刷新右侧执行进度与策略摘要，避免重建表单导致输入失焦
function refreshKnowledgeReplySide() {
  const stepsEl=$("#knowledge-reply-steps");
  if(stepsEl)stepsEl.innerHTML=knowledgeReplySteps();
  const summaryEl=$("#knowledge-reply-summary");
  if(summaryEl)summaryEl.textContent=knowledgeReplyStrategySummary(workspace.knowledgeReplyDraft||{});
}
// 渲染「沟通知识库回复」双栏指挥台主体表单
function knowledgeReplyPanel() {
  if(workspace.mode==="mock"){
    return '<section class="task-card"><p class="muted">当前为离线演示模式，请在连接模式下使用「沟通知识库回复」。</p></section>';
  }
  const draft=workspace.knowledgeReplyDraft||{};
  const selectedJob=workspace.published_jobs.includes(draft.job)?draft.job:"";
  const isDeep=draft.deep==="1";
  const jobs=workspace.published_jobs.map(name=>'<option value="'+escape(name)+'" '+
    (name===selectedJob?"selected":"")+'>'+escape(name)+'</option>').join("");
  const sync=typeof syncStatus==="function"?syncStatus():"";
  const activeRun=currentKnowledgeReplyRun();
  const isBusy=Boolean(activeRun && ["queued","running"].includes(activeRun.status));
  const syncBusy=workspace.runs.some(run=>run.action==="sync" && ["queued","running"].includes(run.status));
  const previewModes=[
    ["0","普通预览","仅读取未读会话列表摘要，速度快，不改动会话未读状态",true],
    ["1","深度预览","逐个打开会话并由 AI 合并待回答问题再检索，只读不发送",false]
  ];
  const modeCards=previewModes.map(([value,label,desc,rec])=>{
    const checked=(value==="1")===isDeep;
    return '<label class="policy-card'+(checked?' is-selected':'')+'">'+
      '<input type="radio" name="deep" value="'+value+'"'+(checked?' checked':'')+'>'+
      '<span class="policy-radio-dot" aria-hidden="true"></span>'+
      '<span class="policy-card-body"><span class="policy-card-title">'+escape(label)+
      (rec?'<em class="policy-rec-tag">推荐</em>':'')+
      '</span><span class="policy-card-desc">'+escape(desc)+'</span></span></label>';
  }).join("");
  const primaryLabel=!selectedJob?"请先选择 BOSS 岗位":isBusy?"正在执行…":"确认后批量回复";
  const previewLabel=isDeep?"深度预览知识库回复":"预览知识库回复";
  return '<form class="task-console enter" id="knowledge-reply-form">'+
    '<div class="task-main">'+
      '<section class="task-card task-job-card">'+
        '<div class="task-job-row greeting-job-row">'+
          '<label class="task-job-label" for="knowledge-job">BOSS 岗位</label>'+
          '<div class="task-job-controls">'+
            '<select id="knowledge-job" name="job" required><option value="">请先选择岗位</option>'+jobs+'</select>'+
            '<button type="button" class="button task-sync-btn" data-op="sync"'+(syncBusy?' disabled':'')+'>同步岗位</button>'+
          '</div>'+
        '</div>'+
        (sync?'<p class="task-sync-meta greeting-sync-meta"><span id="knowledge-sync" role="status">'+escape(sync)+'</span></p>':'')+
        (workspace.published_jobs.length?'':'<p class="notice">暂无已同步岗位。请先点击「同步岗位」。</p>')+
        '<hr class="task-card-divider">'+
        '<div class="task-policy-block">'+
          '<div class="task-policy-head"><span class="task-job-label">预览检索模式</span>'+
            '<span class="greeting-policy-priority">仅影响预览；批量回复默认逐会话合并问题后核验</span>'+
          '</div>'+
          '<div class="policy-cards is-horizontal" role="radiogroup" aria-label="预览检索模式">'+modeCards+'</div>'+
          (isDeep
            ?'<p class="task-side-alert kb-deep-warn">注意：深度预览会逐个打开会话并把会话标记为「已读」，耗时较长，且需已配置 AI 模型连接。</p>'
            :'<p class="task-helper greeting-policy-hint">工作台会自动切到 BOSS「沟通中 → 所选岗位 → 未读」；普通预览只读列表摘要，安全无副作用。</p>')+
        '</div>'+
      '</section>'+
      '<section class="task-card kb-coverage-card">'+
        '<div class="task-card-head">'+
          '<h2>知识库覆盖与回复边界</h2>'+
          '<div class="controls">'+
            '<button type="button" class="button is-small is-soft" data-open-knowledge-faq="">'+(selectedJob?'维护该岗位知识库':'前往维护知识库')+'</button>'+
          '</div>'+
        '</div>'+
        '<div id="knowledge-coverage">'+knowledgeCoverageBody(selectedJob)+'</div>'+
        '<ul class="kb-rules-list">'+
          '<li><span>优先命中该岗位专属问答，未命中时兜底通用公司问答</span></li>'+
          '<li><span>仅当候选人待回答问题可被知识库完整答复时才自动发送</span></li>'+
          '<li><span>遇到简历附件、问题不明确或会话变化时自动跳过，留待人工处理</span></li>'+
        '</ul>'+
      '</section>'+
    '</div>'+
    '<aside class="task-side-col">'+
      '<div class="task-side">'+
        '<h2 class="task-side-title">执行设置</h2>'+
        '<label class="task-count-row" for="knowledge-count">'+
          '<span>本批最多检查</span>'+
          '<span class="task-count-input"><input id="knowledge-count" name="count" type="number" min="1" max="10" step="1" required value="'+escape(draft.count??5)+'"><i>条</i></span>'+
        '</label>'+
        '<hr class="task-side-divider">'+
        '<div class="greeting-side-summary">'+
          '<span class="greeting-side-label">执行策略</span>'+
          '<p id="knowledge-reply-summary" class="task-side-note">'+escape(knowledgeReplyStrategySummary(draft))+'</p>'+
        '</div>'+
        '<hr class="task-side-divider">'+
        '<div class="task-side-actions">'+
          '<button type="submit" class="button is-primary task-parse-btn" value="send"'+(!selectedJob || isBusy?' disabled':'')+'>'+primaryLabel+'</button>'+
          '<button type="submit" class="button task-reparse-btn" value="preview"'+(!selectedJob || isBusy?' disabled':'')+'>'+previewLabel+'</button>'+
        '</div>'+
      '</div>'+
      '<section class="task-progress-card" aria-label="知识库回复执行进度">'+
        '<h2 class="task-progress-title">执行进度</h2>'+
        '<ol id="knowledge-reply-steps" class="task-steps">'+knowledgeReplySteps()+'</ol>'+
      '</section>'+
    '</aside>'+
  '</form>';
}
// 渲染底部全宽的「知识库回复结果」卡片（统一采用左色条状态卡风格）
function knowledgeReplyResultCard(run) {
  if(!run){
    return '<section class="task-card greeting-result-empty">'+
      '<div class="task-card-head"><h2>知识库回复结果</h2><span class="task-filter-badge">待执行</span></div>'+
      '<p class="muted">点击「预览知识库回复」或「确认后批量回复」后，本区会展示本批命中统计、逐条回复正文、知识库来源与待人工处理项。</p>'+
    '</section>';
  }
  const isRunning=["queued","running"].includes(run.status);
  const isCompleted=run.status==="completed";
  const isFailed=run.status==="failed";
  const toneClass=isCompleted?"is-pass":isFailed?"is-fail":isRunning?"is-running":"is-warn";
  const pillType=isCompleted?"PASS":isFailed?"FAIL":"UNKNOWN";
  const date=new Date(run.created);
  const formatted=Number.isNaN(date.getTime())?"":date.toLocaleString("zh-CN",{hour12:false});
  const meta=[run.job,actions[run.action],formatted].filter(Boolean).join(" · ");
  return '<section class="task-run-card '+toneClass+' greeting-run-card" role="status">'+
    '<div class="task-run-head">'+
      '<div class="task-run-meta"><span class="task-run-dot" aria-hidden="true"></span><div><h2>知识库回复结果</h2><p>'+
        escape(meta || "最近一次执行")+'</p></div></div>'+
      '<div class="task-run-right"><span class="pill '+pillType+'">'+escape(phases[run.status] || run.status)+'</span></div>'+
    '</div>'+
    '<div class="task-run-body">'+renderRun(run,"body")+'</div>'+
  '</section>';
}
operationPages["knowledge-reply"]=()=>{
  const draft=workspace.knowledgeReplyDraft||{};
  const selectedJob=workspace.published_jobs.includes(draft.job)?draft.job:"";
  const run=currentKnowledgeReplyRun();
  if(workspace.mode!=="mock")loadKnowledgeCoverage(selectedJob);
  return '<div class="task-header enter">'+
      '<div class="task-header-copy"><h1>沟通知识库回复</h1>'+
        '<p class="subtitle">选定岗位与检索模式，读取「沟通中」未读问题，使用已维护的知识库预览或批量答复</p></div>'+
      (workspace.mode!=="mock"?
        '<div class="task-jd-import"><div class="task-jd-import-row">'+
          '<button type="button" class="button task-jd-btn" data-open-knowledge-faq="">'+
            '<svg class="icon" aria-hidden="true"><use href="#i-report"></use></svg>'+
            '<span>维护知识库</span>'+
          '</button>'+
          '<button type="button" class="button task-jd-btn" data-launch-page="knowledge-chat">'+
            '<svg class="icon" aria-hidden="true"><use href="#i-chat"></use></svg>'+
            '<span>打开 BOSS 沟通中</span>'+
          '</button>'+
        '</div></div>':'')+
    '</div>'+
    knowledgeReplyPanel()+
    knowledgeReplyResultCard(run);
};
operationPages.jd=()=>title("JD 助手","从岗位描述提炼要求和需要澄清的问题。")+
  actionPanel("岗位描述",'<form id="jd-form"><label>岗位描述<textarea id="jd-input" rows="5" required>'+escape(workspace.jd)+
  '</textarea></label><button class="button is-primary" type="submit">分析岗位描述</button></form>')+renderRun();
async function queue(action,payload={}) {
  const run=await post("/api/runs",{action,...payload});
  workspace.selectedRun=run.id;
  await refreshWorkspace(true);
  return run;
}
document.addEventListener("click",async event=>{
  const data=event.target.closest("button")?.dataset;
  if(!data) return;
  try {
    if(Object.hasOwn(data,"gmAdd")){
      const kind=data.gmAdd,store=greetingMatrixStore();
      (store[kind]||(store[kind]=[])).push({text:"",weight:5,must_pass:false});
      render();
      return;
    }
    if(Object.hasOwn(data,"gmRemove")){
      const [kind,index]=data.gmRemove.split(":"),store=greetingMatrixStore();
      const rows=store[kind]||[];
      rows.splice(Number(index),1);
      if(!rows.length)rows.push({text:"",weight:5,must_pass:false});
      const form=$("#new-greeting-form");
      if(form){
        const synced=syncGreetingMatrixToDraft(Object.fromEntries(new FormData(form)));
        saveNewGreetingDraft(synced);
        if(synced.job){
          scheduleSaveJobRequirements({originTarget:"chat",jobName:synced.job,criteria:synced.criteria,preferences:synced.preferences,coreRows:store.core,bonusRows:store.bonus,source:"manual"});
        }
      }
      render();
      return;
    }
    if(Object.hasOwn(data,"repeatPreview")){
      const run=workspace.runs.find(item=>item.id===state.previewRun);
      if(!["completed","failed","interrupted"].includes(run?.status) || state.plan?.pending)return;
      await parseTask();
      if(state.page==="tasks")$("#plan-result")?.scrollIntoView({block:"nearest"});
    }
    if(Object.hasOwn(data,"greetingDetails")){
      const trigger=event.target.closest("button");
      const table=trigger.closest("table");
      const open=trigger.getAttribute("aria-expanded")==="true";
      for(const control of table.querySelectorAll("[data-greeting-details]")){
        const show=control===trigger && !open;
        document.getElementById(control.getAttribute("aria-controls")).hidden=!show;
        control.setAttribute("aria-expanded",String(show));
        control.textContent=show?"收起依据":"查看依据";
      }
      return;
    }
    if(data.run) {
      workspace.selectedRun=data.run;
      render();
      const targetRun=workspace.runs.find(item=>item.id===data.run);
      if(targetRun?.result_truncated && !workspace.runDetails[data.run]){
        loadRunDetail(data.run).then(()=>{if(workspace.selectedRun===data.run)render();})
          .catch(error=>{state.message=error.message;render();});
      }
      return;
    }
    if(data.loadRunDetail){
      await loadRunDetail(data.loadRunDetail);
      render();
      return;
    }
    if(data.reviewRun){
      const run=workspace.runs.find(item=>item.id===data.reviewRun);
      if(run?.plan_id && typeof openReviewRun==="function") {
        navigate("review");
        await openReviewRun(run.id);
        return;
      }
      const detail=run?.result_truncated && !workspace.runDetails[run.id]?await loadRunDetail(run.id):(workspace.runDetails[run?.id] || run);
      const result=detail?.result;
      const rows=["ranked_candidates","rejected_candidates","review_candidates","capture_failed_candidates"]
        .flatMap(key=>result?.[key]||[]).map((row,index)=>({...row,id:"R"+String(index+1).padStart(2,"0"),
          eligibility:row.eligibility_status||row.hard_filter_status||"CAPTURE_FAILED"}));
      if(!result)throw new Error("运行没有可读取的结果");
      const stats=result.summary;
      state.reports.unshift({stamp:run.created+" · "+run.id,data:{job:result.job,as_of:run.created.slice(0,10),
        rows,checked:stats.checked,counts:{PASS:stats.qualified,FAIL:stats.unqualified,
          UNKNOWN:stats.needs_review,CAPTURE_FAILED:stats.capture_failed}}});
      state.report=0;state.status="";state.page="candidates";render();
    }
    if(data.useDraft){
      workspace.message=workspace.runs.find(item=>item.id===data.useDraft)?.result?.body||"";
      render();
    }
    if(data.editJob) {workspace.edit=workspace.jobs.find(j=>j.id===data.editJob)||null;render();}
    if(data.previewJob) {
      const job=workspace.jobs.find(j=>j.id===data.previewJob);
      if((job?.state || "open")!=="open") throw new Error("仅开放中的岗位支持筛选预览");
      if(!job?.request) throw new Error("请先为岗位保存筛选要求");
      const matches=workspace.job_records.filter(record=>record.job_name===job.name);
      if(matches.length!==1) throw new Error("请在任务解析页选择可核验身份的岗位");
      state.job=matches[0].job_id;
      state.request=job.request;
      navigate("tasks");
      scheduleTaskParse(true);
    }
    if(data.runPlan){
      await startPlan();
    }
    if(data.faqCategory && !faqEditor.busy){
      const nextCat=data.faqCategory;
      if(faqEditor.document && faqEditor.document.job===faqEditor.job && faqEditor.document.category===nextCat && !faqEditor.error)return;
      await loadFaqScope(faqEditor.job,nextCat);
      return;
    }
    if((data.addFaq || data.removeFaq!==undefined) && faqEditor.document && !faqEditor.busy){
      const entries=readFaqEditor($("#knowledge-faq-editor"));
      if(data.addFaq && entries.length>=100)throw new Error("每个类别最多维护 100 条问答");
      if(data.addFaq){
        entries.unshift({question:"",answer:""});
        faqEditor.query="";
      }
      if(data.removeFaq!==undefined)entries.splice(Number(data.removeFaq),1);
      faqEditor.document.faq=entries;
      faqEditor.dirty=true;
      faqEditor.error=false;
      faqEditor.message="有未保存的修改";
      render();
      if(data.addFaq)$("#knowledge-faq-editor input[name=question]")?.focus();
    }
    if(Object.hasOwn(data,"openKnowledgeFaq")){
      await openKnowledgeFaqTarget(data.openKnowledgeFaq);
      return;
    }
    if(data.launchPage)await queue("launch",{page:data.launchPage});
    if(data.op) await queue(data.op);
    if((data.browserConnect || data.browserSmsLogin) && !workspace.browserConnecting){
      const loginMode=data.browserSmsLogin?"sms":"";
      workspace.browserConnecting=loginMode || true;
      render();
      try {workspace.browser=await post("/api/browser/connect",loginMode?{login_mode:loginMode}:{});}
      finally {workspace.browserConnecting=false;render();}
    }
    if(data.useGreetingRequirements){
      const form=$("#new-greeting-form");
      const name=form?.elements?.job?.value || "";
      if(!name)throw new Error("请先选择 BOSS 岗位");
      await syncJobRequirements({target:"chat",jobName:name,force:true});
      return;
    }
    if(data.useGreetingExample){
      const form=$("#new-greeting-form");
      const name=form.elements.job.value;
      const isMatrix=greetingMode()==="matrix";
      const coreText="本科及以上\n计算机类专业\n有 AI Agent 实操经验";
      const bonusText="人工智能或计算机科学与技术专业";
      if(isMatrix){
        workspace.greetingMatrix=null;
        saveNewGreetingDraft({...Object.fromEntries(new FormData(form)),criteria:coreText,preferences:bonusText});
        if(name)scheduleSaveJobRequirements({originTarget:"chat",jobName:name,criteria:coreText,preferences:bonusText,source:"manual",immediate:true});
        render();
      }else{
        form.elements.criteria.value=coreText;
        form.elements.preferences.value=bonusText;
        saveNewGreetingDraft(Object.fromEntries(new FormData(form)));
        if(name)scheduleSaveJobRequirements({originTarget:"chat",jobName:name,criteria:coreText,preferences:bonusText,source:"manual",immediate:true});
        refreshGreetingSide();
        form.elements.criteria.focus();
      }
    }
    if(data.browserCheck){workspace.browser=await api("/api/browser");render();}
    if(data.refresh)await refreshWorkspace(true);
    if(data.schedule){await post("/api/scheduler",{enabled:data.schedule==="on"});await refreshWorkspace(true);}
    if(data.chatOp){
      const action=data.chatOp, target=workspace.conversation;
      if(!target)throw new Error("请先选择会话");
      const write=["send","request-resume"].includes(action);
      const name=conversations().find(row=>row.dataId===target)?.candidateName||target;
      if(write&&!await confirmAction("确认对 "+name+" 执行「"+actions[action]+"」？"+(action==="send"?"\n\n"+workspace.message:""),"确认操作"))return;
      await queue(action,{candidate:target,inbox_run:inboxRun()?.id,message:workspace.message,confirmed:write});
    }
  }catch(error){state.message=error.message;render();}
});
content.addEventListener("input",event=>{
  if(event.target.id==="jd-input")workspace.jd=event.target.value;
  if(event.target.id==="knowledge-faq-search"){
    faqEditor.query=event.target.value;
    filterFaqQuestions(event.target.form);
    return;
  }
  if(event.target.form?.id==="knowledge-faq-editor" && faqEditor.document){
    faqEditor.document.faq=readFaqEditor(event.target.form);
    faqEditor.dirty=true;
    faqEditor.error=false;
    faqEditor.message="有未保存的修改";
    updateFaqStatusUI();
  }
  if(event.target.form?.id==="knowledge-reply-form"){
    saveKnowledgeReplyDraft(Object.fromEntries(new FormData(event.target.form)));
    refreshKnowledgeReplySide();
  }
  if(event.target.dataset?.gmField && event.target.form?.id==="new-greeting-form"){
    const field=event.target.dataset.gmField;
    if(field==="text" || field==="weight"){
      const store=greetingMatrixStore();
      const row=(store[event.target.dataset.gmKind]||[])[Number(event.target.dataset.gmIndex)];
      if(row){
        if(field==="text")row.text=event.target.value;
        else {
          const rawText=event.target.value.trim();
          const parsed=Number(rawText);
          if(rawText==="" || !Number.isInteger(parsed) || parsed<1 || parsed>10) {
            event.target.setCustomValidity("请输入 1-10");
            event.target.reportValidity();
          } else {
            event.target.setCustomValidity("");
            row.weight=parsed;
            refreshGreetingMatrix(event.target.dataset.gmKind);
          }
        }
      }
    }
  }
  if(event.target.form?.id==="new-greeting-form"){
    const fields=Object.fromEntries(new FormData(event.target.form));
    const isMatrix=greetingMode()==="matrix";
    const nextDraft=isMatrix?syncGreetingMatrixToDraft(fields):fields;
    saveNewGreetingDraft(nextDraft);
    const reqChanged=Boolean(event.target.dataset?.gmField) || ["criteria","preferences"].includes(event.target.name);
    if(reqChanged && nextDraft.job){
      const store=isMatrix?greetingMatrixStore():null;
      scheduleSaveJobRequirements({
        originTarget:"chat",
        jobName:nextDraft.job,
        criteria:nextDraft.criteria,
        preferences:nextDraft.preferences,
        coreRows:store?.core || null,
        bonusRows:store?.bonus || null,
        source:"manual",
      });
    }
    refreshGreetingSide();
  }
  if(event.target.id==="chat-message")workspace.message=event.target.value;
});
content.addEventListener("change",event=>{
  if(event.target.id==="faq-scope-job"){
    const nextJob=event.target.value;
    const nextCat=nextJob?faqEditor.category:"company";
    loadFaqScope(nextJob,nextCat);
    return;
  }
  if(event.target.form?.id==="knowledge-reply-form" && ["job","deep"].includes(event.target.name)){
    saveKnowledgeReplyDraft(Object.fromEntries(new FormData(event.target.form)));
    render();
    return;
  }
  if(event.target.form?.id==="new-greeting-form" && event.target.name==="decision_mode"){
    const prevMode=greetingMode();
    const mode=event.target.value;
    let fields={...Object.fromEntries(new FormData(event.target.form)),decision_mode:mode};
    if(prevMode==="matrix" && mode!=="matrix") fields=syncGreetingMatrixToDraft(fields);
    if(mode==="matrix"){
      const cached=workspace.job_requirements?.[fields.job];
      if(cached && cached.criteria===String(fields.criteria||"") && cached.preferences===String(fields.preferences||"")){
        const core=normalizeRequirementRows(cached.core_requirements,cached.criteria,true);
        const bonus=normalizeRequirementRows(cached.bonus_items,cached.preferences,false);
        workspace.greetingMatrix={core:core.length?core:[{text:"",must_pass:false,weight:5}],bonus};
      }else{
        workspace.greetingMatrix=null;
      }
    }
    saveNewGreetingDraft(fields);
    render();
    return;
  }
  if(event.target.dataset?.gmField==="must_pass" && event.target.form?.id==="new-greeting-form"){
    const store=greetingMatrixStore();
    const row=(store[event.target.dataset.gmKind]||[])[Number(event.target.dataset.gmIndex)];
    if(row){
      row.must_pass=event.target.checked;
      const synced=syncGreetingMatrixToDraft(Object.fromEntries(new FormData(event.target.form)));
      saveNewGreetingDraft(synced);
      if(synced.job){
        scheduleSaveJobRequirements({originTarget:"chat",jobName:synced.job,criteria:synced.criteria,preferences:synced.preferences,coreRows:store.core,bonusRows:store.bonus,source:"manual"});
      }
      render();
    }
    return;
  }
  if(event.target.dataset?.gmField==="weight" && event.target.form?.id==="new-greeting-form"){
    const store=greetingMatrixStore();
    const row=(store[event.target.dataset.gmKind]||[])[Number(event.target.dataset.gmIndex)];
    if(row){
      const rawText=event.target.value.trim();
      const parsed=Number(rawText);
      if(rawText==="" || !Number.isInteger(parsed) || parsed<1 || parsed>10) {
        event.target.setCustomValidity("请输入 1-10");
        event.target.reportValidity();
        const fallback=Math.max(1,Math.min(10,Math.round(Number(row.weight)||1)));
        event.target.value=String(fallback);
        row.weight=fallback;
        setTimeout(()=>event.target.setCustomValidity(""),0);
      } else {
        row.weight=parsed;
        event.target.value=String(parsed);
        event.target.setCustomValidity("");
      }
      refreshGreetingMatrix(event.target.dataset.gmKind);
      const synced=syncGreetingMatrixToDraft(Object.fromEntries(new FormData(event.target.form)));
      saveNewGreetingDraft(synced);
      if(synced.job){
        scheduleSaveJobRequirements({originTarget:"chat",jobName:synced.job,criteria:synced.criteria,preferences:synced.preferences,coreRows:store.core,bonusRows:store.bonus,source:"manual"});
      }
    }
    return;
  }
  if(event.target.form?.id==="new-greeting-form" && event.target.name==="job"){
    const nextJob=event.target.value;
    workspace.greetingMatrix=null;
    workspace.greetingJdImportNote="";
    workspace.greetingJdImportError=false;
    setJobReqSaveState("chat","");
    saveNewGreetingDraft({...Object.fromEntries(new FormData(event.target.form)),
      job:nextJob,criteria:"",preferences:""});
    render();
    if(nextJob)syncJobRequirements({target:"chat",jobName:nextJob});
  }
  if(event.target.id==="conversation-target"){workspace.conversation=event.target.value;render();}
});
content.addEventListener("keydown",event=>{
  if(event.target.id==="knowledge-faq-search" && event.key==="Enter")event.preventDefault();
});
content.addEventListener("invalid",event=>{
  const row=event.target.closest("[data-faq-row][hidden]");
  if(!row)return;
  const form=event.target.form;
  faqEditor.query="";
  form.querySelector("#knowledge-faq-search").value="";
  filterFaqQuestions(form);
},true);
content.addEventListener("submit",async event=>{
  const form=event.target;
  if(!["job-form","jd-form","greet-form","new-greeting-form","knowledge-reply-form","knowledge-faq-scope","knowledge-faq-editor"].includes(form.id))return;
  event.preventDefault();
  try {
    if(form.id==="knowledge-faq-editor"){
      if(faqEditor.busy || !faqEditor.document)return;
      const doc=faqEditor.document;
      const scope={job:doc.job,category:doc.category};
      const request={...scope,action:"save",revision:doc.revision,faq:readFaqEditor(form)};
      faqEditor.busy=true;
      faqEditor.error=false;
      faqEditor.message="正在保存…";
      render();
      try{
        const data=await post("/api/knowledge-faq",request);
        faqEditor.document={...scope,...data};
        faqEditor.dirty=false;
        faqEditor.error=false;
        if(scope.job)delete knowledgeCoverageCache.jobs[scope.job];
        else knowledgeCoverageCache.companyCount=null;
        faqEditor.message="已保存，下次回复将使用新问答";
      }catch(error){
        faqEditor.error=true;
        faqEditor.message=error.message || "保存失败";
      }finally{faqEditor.busy=false;render();}
    }
    if(form.id==="knowledge-reply-form"){
      const data=new FormData(form),job=data.get("job"),count=data.get("count"),deep=data.get("deep")==="1";
      saveKnowledgeReplyDraft({job,count,deep:deep?"1":"0"});
      const send=event.submitter?.value==="send";
      if(send && !await confirmAction("确认处理「"+job+"」最多 "+count+
        " 条未读会话，并发送明确命中的知识库回复？","确认执行并回复"))return;
      await queue(send?"knowledge-reply-send":"knowledge-reply-preview",
        send?{job,count:Number(count),confirmed:true}:{job,count:Number(count),deep});
    }
    if(form.id==="new-greeting-form"){
      const fields=Object.fromEntries(new FormData(form));
      const mode=fields.decision_mode||"strict_core";
      let criteria=(fields.criteria||"").trim();
      let preferences=(fields.preferences||"").trim();
      const replyAll=event.submitter?.value==="reply-all";
      // 一键全部回复：count=0 表示不限人数，后端不再按 15 条截断
      const count=replyAll?0:Number(fields.count);
      const payload={job:fields.job,decision_mode:mode,message:fields.message,count};
      if(mode==="matrix"){
        const store=greetingMatrixStore();
        const core=(store.core||[]).map(row=>({...row,text:String(row.text||"").trim()})).filter(row=>row.text);
        const bonus=(store.bonus||[]).map(row=>({...row,text:String(row.text||"").trim()})).filter(row=>row.text);
        if(!core.length)throw new Error("智能矩阵至少需要一条核心要求");
        criteria=core.map(row=>row.text).join("\n");
        preferences=bonus.map(row=>row.text).join("\n");
        payload.core_weights=core.map(row=>({text:row.text,weight:Math.max(1,Number(row.weight)||1),must_pass:Boolean(row.must_pass)}));
        payload.bonus_weights=bonus.map(row=>({text:row.text,weight:Math.max(1,Number(row.weight)||1)}));
        payload.min_core_percent=Number(fields.min_core_percent??70);
        payload.min_bonus_percent=Number(fields.min_bonus_percent??40);
      }
      payload.criteria=criteria;
      payload.preferences=preferences;
      saveNewGreetingDraft({...fields,criteria,preferences});
      const send=replyAll || event.submitter?.value==="reply";
      const mismatch=(fields.mismatch_message||"").trim();
      if(send && !await confirmAction((replyAll?"确认筛选并回复「"+fields.job+"」当前全部未读新招呼？":"确认筛选「"+fields.job+"」最多 "+count+
        " 条未读新招呼？")+(mismatch?"符合和明确不符合的候选人将收到各自的回复。":"符合条件的候选人将收到回复。"),
        "确认执行并回复"))return;
      await queue(send?"new-greeting-reply":"new-greeting-preview",{...payload,mismatch_message:mismatch,confirmed:send});
    }
    if(form.id==="job-form"){
      const data=new FormData(form);
      await post("/api/jobs",{name:data.get("name"),request:data.get("request"),id:data.get("id"),
        interval:Number(data.get("interval")),enabled:data.has("enabled")});
      workspace.edit=null;await refreshWorkspace(true);
    }
    if(form.id==="jd-form")await queue("jd",{request:workspace.jd});
    if(form.id==="greet-form"){
      const candidates=new FormData(form).getAll("candidate");
      if(!candidates.length)throw new Error("请选择候选人");
      if(await confirmAction("确认向这 "+candidates.length+" 位已选候选人打招呼？","确认发送"))await queue("greet",{
        candidates,preview:form.dataset.preview,confirmed:true});
    }
  }catch(error){state.message=error.message;render();}
});
$("#session-reload-btn")?.addEventListener("click",()=>location.reload());
refreshWorkspace().catch(()=>{});
async function pollWorkspace() {
  const wasRunning=running(), active=selectedRun()?.status;
  try {
    await refreshWorkspace();
    if(workspace.session_required)return;
    const progress=$("[data-greeting-progress]");
    if(progress){
      const run=workspace.runs.find(item=>item.id===progress.dataset.greetingProgress);
      if(run && ["queued","running"].includes(run.status)){progress.innerHTML=greetingProgress(run);refreshGreetingSide();}
      else if(run){render();return;}
    }
    const kbProgress=$("[data-knowledge-progress]");
    if(kbProgress){
      const run=workspace.runs.find(item=>item.id===kbProgress.dataset.knowledgeProgress);
      if(run && ["queued","running"].includes(run.status)){kbProgress.innerHTML=knowledgeReplyProgress(run);refreshKnowledgeReplySide();}
      else if(run){render();return;}
    }
    const finished=active && ["queued","running"].includes(active) && !["queued","running"].includes(selectedRun()?.status);
    if((wasRunning&&!running()||finished)&&(["runs","chat","knowledge-reply","jd","settings","jobs"].includes(state.page) || (state.page==="knowledge-faq" && !faqEditor.dirty)))render();
  } catch {}
}
setInterval(()=>{pollWorkspace();},2500);
if(typeof document!=="undefined" && typeof document.addEventListener==="function"){
  document.addEventListener("visibilitychange",()=>{
    if(!document.hidden){
      pollWorkspace();
    }else if(typeof state!=="undefined" && state.page==="tasks" && typeof updateTaskStatus==="function"){
      updateTaskStatus();
    }
  });
}
if(typeof window!=="undefined" && typeof window.addEventListener==="function"){
  window.addEventListener("focus",()=>{
    if(!workspace.lastSyncedAt || Date.now()-workspace.lastSyncedAt>=1000)pollWorkspace();
  });
}
