const operationPages = {};
const workspace = {jobs:[], published_jobs:[], job_records:[], runs:[], scheduler:false, mode:"live", browser:null, selectedRun:"",
  conversation:"", message:"", jd:"", edit:null, connection:"pending", runQuery:""};
const greetingDraftKey="workbench-new-greeting-draft";
try {
  const saved=JSON.parse(sessionStorage.getItem(greetingDraftKey)||"null");
  if(saved && typeof saved==="object" && !Array.isArray(saved))workspace.newGreetingDraft=saved;
} catch {}
function saveNewGreetingDraft(fields) {
  workspace.newGreetingDraft=fields;
  try {sessionStorage.setItem(greetingDraftKey,JSON.stringify(fields));} catch {}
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
  let data;
  const firstLoad=workspace.connection!=="online";
  try {data=await api("/api/workspace");workspace.connection="online";}
  catch(error){workspace.connection="offline";if(typeof updateWorkspaceStatus==="function")updateWorkspaceStatus();throw error;}
  const jobsChanged=JSON.stringify(workspace.job_records)!==JSON.stringify(data.job_records);
  const exampleChanged=workspace.example_request!==data.example_request;
  const filtersChanged=Boolean(workspace.boss_page_filter_options)!==Boolean(data.boss_page_filter_options);
  Object.assign(workspace,data);
  if (typeof reviewWorkspaceReady==="function") reviewWorkspaceReady();
  if (state.job && !workspace.job_records.some(job=>job.job_id===state.job)) {
    state.job="";
    scheduleTaskParse(false);
  }
  if (renderNow || (firstLoad && state.page==="chat") || (jobsChanged && state.page==="chat") || ((jobsChanged || exampleChanged || filtersChanged) && state.page==="tasks")) render();
  else if ($("#run-list") && typeof productRunList==="function") $("#run-list").innerHTML=productRunList();
  if(typeof updateWorkspaceStatus==="function")updateWorkspaceStatus();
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
    '<progress aria-label="新招呼运行进度" '+(total?'value="'+checked+'" max="'+total+'"':'')+'></progress></div>';
}
function newGreetingResults(rows, reasons, dryRun) {
  const findingStatus={PASS:"符合",PARTIAL:"部分符合",FAIL:"不符合",UNKNOWN:"证据不足"};
  const html=rows.map((row,index)=>{
    const decision=row.decision;
    const total=decision ? decision.core_total+decision.bonus_total : 0;
    const percent=decision?.match_percent ?? (total?Math.round(100*(decision.core_pass+decision.bonus_pass)/total):null);
    const conditions=decision?.conditions||[];
    const pending=conditions.length>0 && conditions.every(item=>item.status==="UNKNOWN");
    const score=pending?"待核实":percent===null?"未评估":percent+"%";
    const status=row.sent?(row.reply_kind==="mismatch"?"已发不匹配回复":"已发匹配回复"):dryRun?"待筛选":"未发送";
    const tone=row.sent?(row.reply_kind==="mismatch"?"notice":"pass"):(pending||row.reason==="criteria_low_confidence"?"notice":"neutral");
    const reason=row.sent?(row.reply_kind==="mismatch"?"按岗位规则判定不符合":"符合岗位规则，核心条件有简历证据"):
      reasons[row.reason]||"发送结果未确认";
    const blocking=conditions.filter(item=>item.kind==="core" && item.status!=="PASS");
    const mainCondition=!row.sent && blocking.length?
      '<small>'+escape(blocking[0].requirement)+(blocking.length>1?' 等 '+blocking.length+' 项':'')+'</small>':"";
    const detailId="greeting-evidence-"+index;
    const details=conditions.map(item=>'<article class="greeting-condition"><div class="greeting-condition-head"><strong>'+
      escape(item.requirement)+'</strong><span class="greeting-state" data-tone="'+
      (item.status==="PASS"?"pass":item.status==="FAIL"?"fail":"notice")+'">'+escape(findingStatus[item.status]||"待核实")+
      '</span></div><small>'+(item.kind==="core"?"核心要求":"加分项")+'</small>'+
      (item.reason?'<p>'+escape(item.reason)+'</p>':'')+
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
  let body=item.error?'<p class="danger">'+escape(item.error)+'</p>':item.result?
    '<details><summary>高级运行详情</summary>'+output(item.result)+'</details>':'<p>'+escape(phases[item.status])+'</p>';
  if (item.action==="preview" && item.result) body=button("在候选人页复核","review-run",item.id)+body;
  if (item.action.startsWith("knowledge-reply-") && item.result) {
    const {dryRun,snapshotCount,successCount,results}=item.result;
    const reasons={knowledge_not_matched:"知识库无法完整回答，待人工处理",
      question_context_unavailable:"未能确认上下文中的全部问题，待人工处理",
      no_pending_questions:"候选人暂无待回答问题",resume_attachment_pending:"简历附件待人工确认",
      conversation_changed:"会话内容已变化，待人工处理",
      conversation_not_ready:"会话身份未核实",latest_message_not_inbound:"最后一条业务消息来自招聘方",
      dry_run:"拟回复",send_failed:"发送未确认",fill_failed:"未填入消息"};
    body='<p>检查 '+snapshotCount+' 条'+(dryRun?(item.result.previewMode==="merged"?
      ' · 已打开会话、合并问题后预览':' · 基于会话列表摘要预览'):' · 已发送 '+successCount+' 条')+'</p>'+
      (results.length?'<div class="table-wrap"><table><thead><tr><th>候选人</th><th>汇总问题／消息摘要</th><th>回复正文</th>'+
        '<th>知识库来源</th><th>状态</th></tr></thead><tbody>'+results.map(row=>'<tr>'+
        [row.candidate||"候选人",row.question||"—",row.reply||"—",[row.folder,row.faq].filter(Boolean).join(" · ")||"—",
         row.sent?"已发送":reasons[row.reason]||"发送未确认"].map(value=>'<td>'+escape(value).replaceAll("\n","<br>")+'</td>').join("")+
        '</tr>').join("")+'</tbody></table></div>':"")+body;
  }
  if(item.action.startsWith("new-greeting-") && ["queued","running"].includes(item.status)){
    body='<div data-greeting-progress="'+escape(item.id)+'">'+greetingProgress(item)+'</div>';
  }
  if (item.action.startsWith("new-greeting-") && item.result) {
    const result=item.result;
    const reasons={dry_run:"待筛选",candidate_precheck_skipped:"候选人信息待复核",conversation_not_ready:"会话身份未核实",
      resume_already_requested_or_present:"已沟通过简历",online_resume_not_found:"没有在线简历入口",resume_not_captured:"未读到简历",resume_panel_not_reset:"上一份简历未关闭，无法确认当前简历",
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
  if (workspace.mode!=="mock" && item.action==="preview" && item.result?.shortlist?.length) {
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
operationPages.jobs=()=>{
  const jobs=workspace.jobs, job=workspace.edit||{name:"",request:"",enabled:false,interval:0};
  const rows=jobs.map(j=>'<tr><td>'+escape(j.name)+'</td><td>'+escape(j.enabled?"启用":"停用")+
    '</td><td>'+escape(j.interval?j.interval+" 分钟":"手动")+'</td><td>'+
    button("编辑","edit-job",j.id)+' '+button("筛选预览","preview-job",j.id,true)+'</td></tr>').join("");
  return title("岗位管理","同步推荐牛人的岗位，维护各岗位的筛选条件与运行计划。")+
    '<section class="panel"><div class="panel-top"><h2>岗位列表</h2><div class="controls">'+button(actions.sync,"op","sync")+
    button("新增岗位","edit-job","new",true)+'</div></div>'+
    (rows?'<div class="table-wrap"><table><thead><tr><th>岗位</th><th>本地状态</th><th>调度</th><th>操作</th></tr></thead><tbody>'+rows+
    '</tbody></table></div>':'<p class="empty">暂无岗位。可同步 BOSS 岗位或添加本地岗位。</p>')+'</section>'+
    '<section class="panel"><div class="panel-top"><h2>'+(job.id?"编辑岗位":"新增岗位")+'</h2></div><form class="form" id="job-form">'+
    '<input name="id" type="hidden" value="'+escape(job.id)+'"><label>岗位名称<input name="name" required value="'+escape(job.name)+
    '"></label><label>筛选要求<textarea name="request" rows="3">'+escape(job.request)+
    '</textarea></label><label>预览间隔（分钟，0 为手动）<input name="interval" type="number" min="0" max="1440" value="'+escape(job.interval)+
    '"></label><label class="check"><input name="enabled" type="checkbox" '+(job.enabled?"checked":"")+
    '>允许按计划生成预览</label><button class="button is-primary" type="submit">保存岗位</button></form></section>';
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
  strict_core:"核心全满即通过，加分项仅影响排序",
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
const greetingHints={strict_core:"核心要求全部满足就通过；加分项只影响排序，不卡通过。",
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
  const primaryLabel=!selectedJob?"请先选择 BOSS 岗位":isBusy?"正在执行…":"筛选并自动回复";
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
          '<h2>填写筛选条件与加分项</h2>'+
          '<div class="controls">'+
            '<button type="button" class="button is-small is-soft" data-use-greeting-requirements="1">复用该岗位要求</button>'+
            '<button type="button" class="button is-small task-example-btn" data-use-greeting-example="1">填入示例</button>'+
          '</div>'+
        '</div>'+
        (matrix?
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
          '<span class="task-count-input"><input id="greeting-count" name="count" type="number" min="1" max="10" step="1" required value="'+escape(draft.count??5)+'"><i>人</i></span>'+
        '</label>'+
        '<hr class="task-side-divider">'+
        '<div class="greeting-side-summary">'+
          '<span class="greeting-side-label">回复策略</span>'+
          '<p id="greeting-reply-summary" class="task-side-note">'+escape(greetingReplySummary(draft))+'</p>'+
        '</div>'+
        '<hr class="task-side-divider">'+
        '<div class="task-side-actions">'+
          '<button type="submit" class="button is-primary task-parse-btn" value="reply"'+(!selectedJob || isBusy?' disabled':'')+'>'+primaryLabel+'</button>'+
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
const faqEditor={job:"",category:"company",document:null,busy:false,message:"",query:""};
function faqQuestionMatches(question) {
  return question.normalize("NFKC").toLowerCase().includes(faqEditor.query.trim().normalize("NFKC").toLowerCase());
}
function faqSearchStatus(count) {
  return count?"匹配 "+count+" 条问答":"没有匹配的问题";
}
function filterFaqQuestions(form) {
  let count=0;
  for(const row of form.querySelectorAll("[data-faq-row]")){
    row.hidden=!faqQuestionMatches(row.querySelector("[name=question]").value);
    if(!row.hidden)count++;
  }
  form.querySelector("[data-faq-search-status]").textContent=faqEditor.query.trim()?faqSearchStatus(count):"";
}
operationPages["knowledge-faq"]=()=>{
  const doc=faqEditor.document;
  const jobs=workspace.published_jobs.map(name=>'<option value="'+escape(name)+'" '+
    (name===faqEditor.job?"selected":"")+'>'+escape(name)+'</option>').join("");
  const categories=Object.entries(faqCategories).filter(([key])=>faqEditor.job||key==="company")
    .map(([key,label])=>'<option value="'+key+'" '+(key===faqEditor.category?"selected":"")+'>'+label+'</option>').join("");
  const editor=doc?'<form class="form" id="knowledge-faq-editor">'+
    '<p>'+escape(doc.job||"通用公司问答")+' · '+escape(faqCategories[doc.category])+'</p>'+
    '<div class="controls">'+button("添加问答","add-faq","1")+
    '<button type="submit" class="button is-primary" '+(faqEditor.busy?'disabled':'')+'>保存问答</button></div>'+
    '<label>搜索问题<input type="search" id="knowledge-faq-search" placeholder="输入问题关键词" value="'+escape(faqEditor.query)+'"></label>'+
    '<p role="status" data-faq-search-status>'+(faqEditor.query.trim()?
      faqSearchStatus(doc.faq.filter(row=>faqQuestionMatches(row.question)).length):'')+'</p>'+
    (doc.faq.length?doc.faq.map((row,index)=>'<fieldset data-faq-row '+(faqQuestionMatches(row.question)?'':'hidden')+'><legend>问答 '+(index+1)+'</legend>'+
      '<label>问题<input name="question" required maxlength="300" value="'+escape(row.question)+'"></label>'+
      '<label>答案<textarea name="answer" rows="2" required maxlength="1500">'+escape(row.answer)+'</textarea></label>'+
      button("移除此条","remove-faq",String(index))+'</fieldset>').join(""):'<p>暂无问答，可以添加一条。</p>')+'</form>':"";
  return title("知识库维护","在网页中维护候选人常见问答。保存后，回复预览和自动回复会使用最新版本。")+
    actionPanel("选择维护范围",workspace.mode==="mock"?'<p>请在连接模式维护知识库。</p>':
      '<form class="form" id="knowledge-faq-scope"><label>适用范围<select name="job"><option value="">通用公司问答</option>'+
      jobs+'</select></label><label>问答类别<select name="category">'+categories+'</select></label>'+
      '<div class="controls"><button type="submit" class="button" '+(faqEditor.busy?'disabled':'')+'>加载问答</button>'+
      button("返回沟通知识库回复","go","knowledge-reply")+'</div>'+
      '<p role="status">'+escape(faqEditor.message)+'</p></form>')+
    (editor?actionPanel("编辑问答",editor):"");
};
function readFaqEditor(form) {
  const data=new FormData(form);
  const answers=data.getAll("answer");
  return data.getAll("question").map((question,index)=>({question,answer:answers[index]}));
}
operationPages["knowledge-reply"]=()=>{
  const draft=workspace.knowledgeReplyDraft||{};
  const jobs=workspace.published_jobs.map(name=>'<option value="'+escape(name)+'" '+
    (name===draft.job?"selected":"")+'>'+escape(name)+'</option>').join("");
  const selected=selectedRun();
  const run=selected?.action.startsWith("knowledge-reply-")?selected:
    workspace.runs.find(item=>item.action.startsWith("knowledge-reply-"));
  return title("沟通知识库回复","按岗位查找未读问题，使用已维护的知识库答复。")+
    actionPanel("批量回复",workspace.mode==="mock"?'<p>请在连接模式使用知识库回复。</p>':
      jobs?'<form class="form" id="knowledge-reply-form">'+
      '<p>工作台会自动打开 BOSS 沟通页，切到「沟通中」，再筛选下方岗位的未读会话。普通预览只看会话列表摘要；勾选深度预览会逐个打开会话，合并候选人待回答的问题后再检索知识库，只读不发送。</p>'+
      '<label>BOSS 岗位<select name="job" required><option value="">请选择</option>'+jobs+'</select></label>'+
      '<label>本批最多检查<input name="count" type="number" min="1" max="10" required value="'+escape(draft.count??5)+'"></label>'+
      '<div class="check"><input id="knowledge-deep" name="deep" type="checkbox" value="1"'+
      (draft.deep==="1"?" checked":"")+'><label for="knowledge-deep">深度预览</label></div>'+
      '<p class="muted">勾选后逐个打开会话、合并候选人问题再检索，只读不发送；较慢，且会把会话标记为已读。</p>'+
      '<div class="controls">'+button("打开 BOSS 沟通中","launch-page","knowledge-chat")+button("维护知识库","go","knowledge-faq")+
      '<button type="submit" class="button" value="preview">预览知识库回复</button>'+
      '<button type="submit" class="button is-primary" value="send">确认后批量回复</button></div></form>':
      '<p>请先同步 BOSS 岗位。</p>'+button("打开 BOSS 沟通中","launch-page","knowledge-chat")+button("同步岗位","op","sync"))+
    renderRun(run||null);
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
    if(data.run) {workspace.selectedRun=data.run;render();}
    if(data.reviewRun){
      const run=workspace.runs.find(item=>item.id===data.reviewRun), result=run?.result;
      if(run?.plan_id && typeof openReviewRun==="function") {
        navigate("review");
        await openReviewRun(run.id);
        return;
      }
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
    if((data.addFaq || data.removeFaq!==undefined) && faqEditor.document && !faqEditor.busy){
      const entries=readFaqEditor($("#knowledge-faq-editor"));
      if(data.addFaq && entries.length>=100)throw new Error("每个类别最多维护 100 条问答");
      if(data.addFaq){
        entries.unshift({question:"",answer:""});
        faqEditor.query="";
      }
      if(data.removeFaq!==undefined)entries.splice(Number(data.removeFaq),1);
      faqEditor.document.faq=entries;
      faqEditor.message="有未保存的修改";
      render();
      if(data.addFaq)$("#knowledge-faq-editor input[name=question]")?.focus();
    }
    if(data.launchPage)await queue("launch",{page:data.launchPage});
    if(data.op) await queue(data.op);
    if(data.browserConnect && !workspace.browserConnecting){
      workspace.browserConnecting=true;
      render();
      try {workspace.browser=await post("/api/browser/connect",{});}
      finally {workspace.browserConnecting=false;render();}
    }
    if(data.useGreetingRequirements || data.useGreetingExample){
      const form=$("#new-greeting-form");
      const name=form.elements.job.value;
      const isMatrix=greetingMode()==="matrix";
      let coreText="", bonusText="", reusedMatrix=null;
      if(data.useGreetingExample){
        coreText="本科及以上\n计算机类专业\n有 AI Agent 实操经验";
        bonusText="人工智能或计算机科学与技术专业";
      }else{
        if(!name)throw new Error("请先选择 BOSS 岗位");
        const taskJob=workspace.job_records.find(job=>job.job_id===state.job);
        const sameJob=taskJob?.job_name===name;
        const taskCore=sameJob?[state.request,state.coreLines].filter(value=>value?.trim()).join("\n"):"";
        const saved=workspace.jobs.find(job=>job.name===name)?.request;
        coreText=taskCore||saved||"";
        bonusText=taskCore?(state.bonusLines||""):"";
        if(isMatrix && sameJob && Array.isArray(state.matrixCore) && state.matrixCore.some(row=>String(row.text||"").trim())) {
          reusedMatrix={
            core:state.matrixCore.map(row=>({text:String(row.text||"").trim(),weight:Math.max(1,Math.min(10,Number(row.weight)||1)),must_pass:Boolean(row.must_pass)})).filter(row=>row.text),
            bonus:(state.matrixBonus||[]).map(row=>({text:String(row.text||"").trim(),weight:Math.max(1,Math.min(10,Number(row.weight)||1))})).filter(row=>row.text),
          };
          coreText=reusedMatrix.core.map(row=>row.text).join("\n");
          bonusText=reusedMatrix.bonus.map(row=>row.text).join("\n");
        }
        if(!coreText.trim())throw new Error("该岗位暂无可复用的要求。可使用示例或逐条填写。");
      }
      if(isMatrix){
        workspace.greetingMatrix=reusedMatrix || null;
        saveNewGreetingDraft({...Object.fromEntries(new FormData(form)),criteria:coreText,preferences:bonusText});
        render();
      }else{
        form.elements.criteria.value=coreText;
        form.elements.preferences.value=bonusText;
        saveNewGreetingDraft(Object.fromEntries(new FormData(form)));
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
    faqEditor.message="有未保存的修改";
    const status=$("#knowledge-faq-scope [role=status]");
    if(status)status.textContent=faqEditor.message;
  }
  if(event.target.form?.id==="knowledge-reply-form")workspace.knowledgeReplyDraft=Object.fromEntries(new FormData(event.target.form));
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
    saveNewGreetingDraft(greetingMode()==="matrix"?syncGreetingMatrixToDraft(fields):fields);
    refreshGreetingSide();
  }
  if(event.target.id==="chat-message")workspace.message=event.target.value;
});
content.addEventListener("change",event=>{
  if(event.target.form?.id==="knowledge-faq-scope"){
    const fields=Object.fromEntries(new FormData(event.target.form));
    faqEditor.job=fields.job;
    faqEditor.category=fields.job?fields.category:"company";
    render();
  }
  if(event.target.form?.id==="new-greeting-form" && event.target.name==="decision_mode"){
    const prevMode=greetingMode();
    const mode=event.target.value;
    let fields={...Object.fromEntries(new FormData(event.target.form)),decision_mode:mode};
    if(prevMode==="matrix" && mode!=="matrix") fields=syncGreetingMatrixToDraft(fields);
    if(mode==="matrix")workspace.greetingMatrix=null;
    saveNewGreetingDraft(fields);
    render();
    return;
  }
  if(event.target.dataset?.gmField==="must_pass" && event.target.form?.id==="new-greeting-form"){
    const store=greetingMatrixStore();
    const row=(store[event.target.dataset.gmKind]||[])[Number(event.target.dataset.gmIndex)];
    if(row){row.must_pass=event.target.checked;render();}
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
    }
    return;
  }
  if(event.target.form?.id==="new-greeting-form" && event.target.name==="job"){
    const job=workspace.jobs.find(item=>item.name===event.target.value);
    workspace.greetingMatrix=null;
    saveNewGreetingDraft({...Object.fromEntries(new FormData(event.target.form)),
      job:event.target.value,criteria:job?.request||"",preferences:""});
    render();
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
    if(form.id==="knowledge-faq-scope" || form.id==="knowledge-faq-editor"){
      if(faqEditor.busy)return;
      const save=form.id==="knowledge-faq-editor";
      const doc=faqEditor.document;
      if(!save && faqEditor.message==="有未保存的修改" &&
        !await confirmAction("加载会放弃当前未保存的修改，继续吗？","继续加载"))return;
      const scope=save?{job:doc.job,category:doc.category}:Object.fromEntries(new FormData(form));
      const request=save?{...scope,action:"save",revision:doc.revision,faq:readFaqEditor(form)}:{...scope,action:"read"};
      faqEditor.busy=true;
      try{
        const data=await post("/api/knowledge-faq",request);
        faqEditor.document={...scope,...data};
        if(!save)faqEditor.query="";
        faqEditor.message=save?"已保存，下次回复将使用新问答":"已加载 "+data.faq.length+" 条问答";
      }finally{faqEditor.busy=false;render();}
    }
    if(form.id==="knowledge-reply-form"){
      const data=new FormData(form),job=data.get("job"),count=data.get("count"),deep=data.get("deep")==="1";
      workspace.knowledgeReplyDraft={job,count,deep:deep?"1":""};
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
      const payload={job:fields.job,decision_mode:mode,message:fields.message,count:Number(fields.count)};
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
      const send=event.submitter?.value==="reply";
      const mismatch=(fields.mismatch_message||"").trim();
      if(send && !await confirmAction("确认筛选「"+fields.job+"」最多 "+fields.count+
        " 条未读新招呼？"+(mismatch?"符合和明确不符合的候选人将收到各自的回复。":"符合条件的候选人将收到回复。"),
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
refreshWorkspace().catch(()=>{});
setInterval(async ()=>{
  const wasRunning=running(), active=selectedRun()?.status;
  try {
    await refreshWorkspace();
    const progress=$("[data-greeting-progress]");
    if(progress){
      const run=workspace.runs.find(item=>item.id===progress.dataset.greetingProgress);
      if(run && ["queued","running"].includes(run.status)){progress.innerHTML=greetingProgress(run);refreshGreetingSide();}
      else if(run){render();return;}
    }
    const finished=active && ["queued","running"].includes(active) && !["queued","running"].includes(selectedRun()?.status);
    if((wasRunning&&!running()||finished)&&["runs","chat","knowledge-reply","jd","settings","jobs"].includes(state.page))render();
  } catch {}
},2500);
