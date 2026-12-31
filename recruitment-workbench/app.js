const $ = selector => document.querySelector(selector);
const content = $("#content");
const labels = {overview:"工作总览", tasks:"招聘任务", candidates:"已导入的报告", catalog:"教育目录"};
const statusText = {PASS:"符合", PARTIAL:"部分符合", FAIL:"不符合", UNKNOWN:"待核实", CAPTURE_FAILED:"采集失败"};
const fields = {school:"院校",education_level:"学历", education_mode:"学习形式", graduation_year:"毕业届别",
  graduate_status:"应届身份", major:"专业", major_group:"专业类", hr_experience_months:"人力经历（月）",
  age:"年龄", expected_salary:"期望薪资",
  hands_on_tools:"实操工具", product_category:"筛选类目", OR:"满足任一专业条件", AND:"全部满足"};
const state = {autoGreet:true, bossFilterOpen:false, page:"tasks", reports:[], report:0, catalog:null, status:"", query:"", discipline:"",
  catalogPage:0, catalogTab:"major", schoolQuery:"", schoolRegion:"", request:"", jdImporting:false, jdImportNote:"", jdImportError:false,
  productCategories:categoryDraft(), categoryFilterOpen:false,
  job:"", plan:null, message:""};

function escape(value) {
  return String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[ch]);
}
async function api(url, options) {
  let response;
  try {response=await fetch(url,options);}
  catch(error) {
    if(error.name==="AbortError")throw error;
    throw new Error("无法连接工作台，请检查本地服务后重试。");
  }
  const data = await response.json().catch(()=>({}));
  if (!response.ok) throw new Error(data.error || "读取失败");
  return data;
}
function activeReport() { return state.reports[state.report]?.data; }
function candidates() { return activeReport()?.rows || activeReport()?.anonymous_rows || []; }
function pill(status) {return '<span class="pill screening-status '+ escape(status) +'">'+escape(statusText[status] || status || "—")+'</span>';}
function title(name, description) {
  return '<div class="page-title"><h1>'+escape(name)+'</h1><p class="subtitle">'+escape(description)+'</p></div>';
}
function fieldStatus(row, field) {
  return row.hard_filters?.find(item => item.field === field)?.status || "—";
}
function table(rows) {
  if (!rows.length) return '<div class="empty">没有匹配的候选人记录。</div>';
  const headings = ["候选人","整体判断","毕业届别","专业范围","学习形式","学历"];
  return '<div class="table-wrap"><table><thead><tr>'+headings.map(x=>"<th>"+x+"</th>").join("")+
    '</tr></thead><tbody>'+rows.map(({id,eligibility, ...row})=>'<tr><td><button data-id="'+escape(id)+'">'+escape(id)+
    '</button></td><td>'+pill(eligibility)+'</td>'+
    ["graduation_year","OR","education_mode","education_level"].map(key=>"<td>"+pill(fieldStatus(row,key))+"</td>").join("")+
    "</tr>").join("")+'</tbody></table></div>';
}
function overview() {
  const data=activeReport();
  const counts=data?.counts || {};
  const stats=[["已检查",data?.checked ?? data?.checked_records ?? "—",""],["符合",counts.PASS ?? "—","pass"],
    [statusText.UNKNOWN,counts.UNKNOWN ?? "—","unknown"],["不符合",counts.FAIL ?? "—",""],["采集失败",counts.CAPTURE_FAILED ?? "—",""]];
  return '<section class="hero"><div><span class="eyebrow">岗位筛选</span><h1>'+escape(data?.job || "招聘工作台")+
    '</h1><p>'+escape(data ? "筛选记录 · "+(data.as_of || state.reports[state.report].stamp) : "导入一份筛选报告后查看候选人和证据。")+
    '</p></div><button class="button is-primary" data-go="tasks">新建解析</button></section><div class="stats">'+
    stats.map(([name,count,css])=>'<div class="stat '+css+'"><span>'+name+'</span><strong>'+escape(count)+'</strong></div>').join("")+
    '</div><section class="panel"><div class="panel-top"><div><h2>候选人复核</h2><p>查看硬条件判断与简历引文</p></div>'+
    '<button class="button" data-go="candidates">查看全部</button></div>'+table(candidates().slice(0,8))+'</section>';
}
function candidatePage() {
  const options = state.reports.map((r,i)=>'<option value="'+i+'"'+(i===state.report?' selected':'')+'>'+escape(r.stamp)+'</option>').join("");
  const rows=candidates().filter(r=>!state.status || r.eligibility===state.status);
  return title("候选人",activeReport()?.job || "筛选报告中的匿名候选人")+
    '<section class="panel"><div class="panel-top"><h2>筛选记录 · '+rows.length+
    '</h2><div class="controls"><select id="report" aria-label="筛选报告">'+options+
    '</select><select id="status" aria-label="筛选状态"><option value="">全部状态</option>'+
    Object.entries(statusText).map(([code,label])=>'<option value="'+code+'"'+(state.status===code?' selected':'')+'>'+label+'</option>').join("")+
    '</select></div></div>'+table(rows)+'</section>';
}
function formatSalaryYuan(amount) {
  const num=Number(amount);
  if(!Number.isFinite(num)) return String(amount ?? "");
  if(num%1000===0) return (num/1000)+"K";
  if(num%100===0) return (num/1000)+"K";
  return num+"元";
}
function condition(item) {
  if (item.conditions) {
    const groupLabels={OR:"满足任一项",AND:"全部满足",NOT:"排除"};
    return (groupLabels[item.operator] || item.operator)+"（"+item.conditions.map(condition).join("；")+"）";
  }
  const valueLabels={secondary:"中专",associate:"大专",bachelor:"本科",master:"硕士",
    doctorate:"博士",full_time:"全日制",part_time:"非全日制",fresh_graduate:"应届毕业生"};
  const operators={gt:"超过",lte:"不超过",gte:"至少",equals:"为",one_of:"为以下任一项",has_any:"至少一项",between:"为"};
  const extraFields={job_related_preference:"岗位偏好",job_related_requirement:"岗位要求",school:"院校",
    tools:"工具",skills:"技能",certificates:"证书",industry_experience:"行业经验",experience_months:"工作经验（月）"};
  const field=item.field.startsWith("experience_months:")?
    item.field.slice("experience_months:".length)+"经验（月）":fields[item.field] || extraFields[item.field] || item.field;
  if(item.operator==="verify") return "需核实"+field+"："+item.value;
  if(item.field==="age") {
    const ageVal=Array.isArray(item.value)?item.value.join("–"):item.value;
    return field+" "+(operators[item.operator] || item.operator)+" "+ageVal+" 岁";
  }
  if(item.field==="expected_salary") {
    const salaryVal=Array.isArray(item.value)?item.value.map(formatSalaryYuan).join("–"):formatSalaryYuan(item.value);
    return field+" "+(operators[item.operator] || item.operator)+" "+salaryVal;
  }
  const value=Array.isArray(item.value)?item.value.join(item.operator==="between"?"–":"、"):
    Object.hasOwn(valueLabels,item.value)?valueLabels[item.value]:item.value;
  return field+" "+(operators[item.operator] || item.operator)+" "+value;
}
function greetingPlanText(task) {
  const count=task.max_checks ?? 20;
  const target=task.target_success_count;
  const text="本轮最多检查 "+count+" 人，遇到符合条件且证据完整的候选人就自动打招呼";
  if(target>=count)return text+"，本轮不另设打招呼人数上限。";
  return text+(task.contact_limit_only?"，最多联系 "+target+" 人，之后继续筛选。":"，成功联系 "+target+" 人后停止筛选。");
}
function planResult() {
  const output=state.plan;
  if(output?.pending) return '<p class="loading-text" role="status">正在解析招聘要求…</p>';
  if(output?.error) return '<div class="notice danger" role="alert"><strong>解析失败</strong><p>'+escape(output.error)+'</p>'+
    (/模型解析未通过/.test(output.error)?'<button type="button" class="button" data-force-rule>改用规则解析继续</button>':"")+'</div>';
  if(!output?.task) return "";
  const t=output.task;
  const metadata=output.parsing_metadata;
  const fallbackLabels={timeout:"模型请求超时",service_error:"模型接口暂不可用",invalid_json:"模型返回的 JSON 无效",
    invalid_schema:"模型返回的结构不符合契约",invalid_source:"模型给出的原文位置无法核对",
    ungrounded_condition:"模型提出了原文无法支持的条件",incomplete_output:"模型遗漏了已识别的条件",
    empty_output:"模型未返回内容",missing_api_key:"未配置模型密钥",missing_model:"未配置解析模型",missing_endpoint:"未配置模型接口地址",
    invalid_timeout:"模型超时配置无效"};
  const modeLabels={rule:"本地规则",ai:"AI 解析（已核对原文）",rule_fallback:"本地规则（模型暂不可用）",human_override:"人工修订"};
  const mode=metadata?.mode==="ai" && metadata.model_strategy==="verified_choices"?
    "模型 API 逐项核对（已关联原文）":modeLabels[metadata?.mode];
  const blockerLabels={criteria_required:"请补充至少一条可识别的招聘条件",
    unsupported_conditions:"原文含有系统无法处理的条件",sensitive_criteria:"请检查涉及敏感信息的条件",
    target_success_count_required:"请明确需要联系的人数",
    target_success_count_exceeds_max_checks:"联系目标人数超过了计划检查人数，请把检查人数调大或降低目标人数",
    conflicting_action:"请确认是否需要联系候选人",
    conflicting_max_checks:"原文包含不同的检查上限",conflicting_target_success_count:"原文包含不同的招呼目标人数",
    conflicting_hr_experience_months:"原文中的人力资源经验上下限互相冲突",
    conflicting_age:"原文中的年龄上下限互相冲突",
    conflicting_expected_salary:"原文中的期望薪资上下限互相冲突",
    source_evidence_incomplete:"部分条件缺少可定位的原文依据，请补充招聘要求后重新解析。",
    preview_requires_matching_rules:"当前预览仍使用原有规则。解析结果与执行规则有差异，本次只能复核解析结果。"};
  const unsupported=t.unsupported_conditions || [];
  const pendingList=output.plan.blockers.flatMap(item=>{
    if(item==="unsupported_conditions" && unsupported.length) {
      return unsupported.map(text=>"请从招聘要求中移除不支持的条件「"+text+"」，再重新解析。");
    }
    return [item.startsWith("unresolved_condition:")?
      "请明确："+item.slice("unresolved_condition:".length):blockerLabels[item] || item];
  });
  const agentHints=output.plan.blockers.filter(item=>item.startsWith("unresolved_condition:"))
    .map(item=>item.slice("unresolved_condition:".length))
    .filter(text=>/agent|workbuddy/i.test(text) && /经验|经历|实操|项目/.test(text));
  const examples=agentHints.map(text=>'<div class="task-example"><p>「'+escape(text)+
    '」请说明是使用工具还是交付项目，以及是否为硬性要求。选择下面一种写法：</p>'+
    [['工具实操必需','必须有 AI Agent 实操经验'],['工具实操优先','有 AI Agent 实操经验优先'],
     ['项目交付必需','必须有 AI Agent 项目交付经历']].map(([label,replacement])=>
      '<p><button class="button" type="button" data-replace-request="'+escape(text)+'" data-replacement="'+
      escape(replacement)+'">'+label+'</button> '+escape(replacement)+'</p>').join("")+'</div>').join("");
  const renderList=items=>items.length?'<ul>'+items.map(x=>"<li>"+escape(x)+"</li>").join("")+"</ul>":'<p class="subtitle">无</p>';
  const modeLabel={ai:"模型解析",rule:"本地规则解析",human_override:"人工修订"}[mode] || mode;
  const modeNotice=mode?'<p class="subtitle">'+escape(modeLabel)+
    (metadata.fallback_reason?' · '+escape(fallbackLabels[metadata.fallback_reason] || "AI 解析未通过校验"):'')+'</p>':'';
  const snapshot=output.snapshot;
  const expired=snapshot && snapshot.expires_at*1000<=Date.now();
  const confirmed=snapshot?.status==="confirmed";
  const count=t.max_checks ?? 20;
  const evidence=[...new Set((metadata?.criteria_sources || []).flatMap(item=>item.sources.map(source=>source.source_text)))];
  const earlierEvidence=[...new Set((metadata?.previous_criteria_sources || []).flatMap(item=>item.sources.map(source=>source.source_text)))];
  const busy=output.changing?" disabled":"";
  const canRun=snapshot && !expired && !pendingList.length && !state.editPlan && !state.previewRun;
  const autoNote=state.autoGreet!==false && t.action==="greet" && typeof workspace!=="undefined" && workspace.mode!=="mock"?
    escape(greetingPlanText(t)):"";
  const actionBar=canRun?
    '<div class="plan-actions">'+
      '<label class="plan-count">计划检查人数 <input data-plan-count-input type="number" min="1" max="500" step="1" value="'+escape(count)+'"'+(output.changing||state.previewSubmitting?' disabled':'')+'></label>'+
      '<div class="plan-buttons">'+
        '<button type="button" class="button is-primary" data-run-plan="1"'+(output.changing||state.previewSubmitting?' disabled':'')+'>'+
          (state.previewSubmitting?"正在提交…":confirmed?"开始筛选":"确认并开始筛选")+'</button>'+
        '<button type="button" class="button" data-edit-plan="1"'+busy+'>修改条件</button>'+
      '</div>'+
      (autoNote?'<p class="plan-note">'+autoNote+'</p>':'')+
    '</div>':"";
  const editor=state.editPlan && snapshot && !expired && typeof conditionEditor==="function"?conditionEditor():'';
  const criteria=(items,category)=>items.length?'<ul class="requirement-list">'+items.map(item=>{
    const source=item.source;
    const leaves=node=>node.conditions?node.conditions.flatMap(leaves):[node];
    const matching=(metadata?.criteria_sources || []).filter(ref=>ref.category===category && leaves(item).some(leaf=>
      ref.field===leaf.field && ref.operator===leaf.operator && JSON.stringify(ref.value)===JSON.stringify(leaf.value)));
    const quotes=[...new Set(matching.flatMap(ref=>ref.sources.map(s=>s.source_text)))];
    if(!quotes.length && source && source!=="人工修订")quotes.push(source);
    // 智能矩阵模式下在确认条件页标注必须满足红线或权重分
    let metaBadge="";
    if(t.decision_mode==="matrix") {
      if(item.must_pass) metaBadge=' <span class="matrix-tag is-veto">必须满足 · 一票否决</span>';
      else if(item.weight) metaBadge=' <span class="matrix-tag is-weight">权重 '+escape(item.weight)+' 分</span>';
    }
    return '<li><strong>'+escape(condition(item))+'</strong>'+metaBadge+
      (quotes.length?'<details><summary>原文依据</summary>'+renderList(quotes)+'</details>':'')+'</li>';
  }).join("")+'</ul>':'<p class="subtitle">暂无</p>';
  return '<section class="condition-summary"><div class="section-heading"><div><h2>确认筛选条件</h2>'+modeNotice+
    (output.experience_version?'<p class="subtitle">经验认定影子验证 · v'+escape(output.experience_version)+'</p>':'')+
    '<p class="subtitle">'+t.hard_filters.length+' 项核心要求 · '+t.soft_preferences.length+' 项加分项 · 判定：'+
      escape(policyLabel({decision_mode:t.decision_mode,min_core_percent:t.min_core_percent,min_bonus_count:t.min_bonus_count,min_bonus_percent:t.min_bonus_percent}))+'</p>'+
    '</div><span class="pill '+(pendingList.length?"UNKNOWN":"PASS")+'">'+(pendingList.length?"需要补充信息":"解析完成")+'</span></div>'+
    (Object.keys(t.boss_page_filters || {}).length?'<div class="plan-filter-row"><span>BOSS 页面筛选</span>'+
      Object.entries(t.boss_page_filters).map(([key,value])=>'<b>'+escape(key+" "+value)+'</b>').join("")+'</div>':"")+
    '<div class="requirements-grid'+(t.hard_filters.length && t.soft_preferences.length?"":" is-single")+'">'+
    (t.hard_filters.length?'<div><h3>核心要求</h3>'+criteria(t.hard_filters,"hard")+'</div>':"")+
    (t.soft_preferences.length?'<div><h3>加分项</h3>'+criteria(t.soft_preferences,"preference")+'</div>':"")+
    '</div>'+
    ((t.reference_conditions || []).length?'<div class="notice"><strong>以下条件暂未自动识别，未参与判定</strong>'+
      renderList(t.reference_conditions)+'<p>建议改写成可核对的条件，例如「1 年以上电商行业经验」「做过 RAG 项目」。</p>'+
      '<button type="button" class="button" data-rewrite-refs>自动改写这些条件</button></div>':'')+
    (state.rewriteNote?'<p class="muted rewrite-note">'+escape(state.rewriteNote)+'</p>':'')+
    (pendingList.length?'<div class="notice"><strong>暂时无法进入运行预览</strong>'+renderList(pendingList)+
      (examples || '<p>请把需要补充的条件写具体，并标明是必须满足还是优先考虑。</p>')+
      '<button type="button" class="button" data-edit-request="1">返回修改招聘要求</button></div>':'')+
    (evidence.length?'<details><summary>查看全部原文依据</summary>'+renderList(evidence)+'</details>':'')+
    (earlierEvidence.length?'<details><summary>查看修订前的原文依据</summary>'+renderList(earlierEvidence)+'</details>':'')+
    (snapshot?.task_hash?'<details><summary>高级详情</summary><p class="digest">规则哈希 '+escape(snapshot.task_hash)+'</p></details>':'')+
    (output.actionError?'<p class="danger" role="alert">'+escape(blockerLabels[output.actionError] || output.actionError)+'</p>':'')+
    (expired?'<p class="danger">规则快照已过期，请重新解析。</p>':'')+
    (state.editPlan?editor:actionBar)+'</section>';
}
function isPolicyDirty() {
  if(typeof workspace==="undefined" || !state.job) return false;
  const select=document.querySelector("#policy-mode");
  if(!select) return false;
  const saved=(workspace.job_policies || {})[state.job] || {decision_mode:"strict_core",min_core_percent:100,min_bonus_count:0,min_bonus_percent:40};
  const savedMode=saved.decision_mode || "strict_core";
  if(select.value!==savedMode) return true;
  if(savedMode==="matrix") {
    const coreEl=document.querySelector("#matrix-min-core");
    const bonusEl=document.querySelector("#matrix-min-bonus");
    if(coreEl && Number(coreEl.value)!==(saved.min_core_percent ?? 70)) return true;
    if(bonusEl && Number(bonusEl.value)!==(saved.min_bonus_percent ?? 40)) return true;
  } else if(savedMode==="weighted") {
    const coreEl=document.querySelector("#min-core");
    const bonusEl=document.querySelector("#min-bonus");
    if(coreEl && Number(coreEl.value)!==(saved.min_core_percent ?? 60)) return true;
    if(bonusEl && Number(bonusEl.value)!==(saved.min_bonus_count ?? 1)) return true;
  }
  return false;
}
function refreshTaskSteps() {
  const steps=document.querySelector("#task-steps");
  if(steps)steps.innerHTML=taskSteps();
}
function planRunState() {
  const snapshot=state.plan?.snapshot;
  const expired=Boolean(snapshot && snapshot.expires_at*1000<=Date.now());
  const blockers=state.plan?.plan?.blockers || [];
  const hasBlockers=Boolean(state.plan?.task && blockers.length>0);
  const activeRun=state.previewRun && typeof workspace!=="undefined" &&
    workspace.runs.find(item=>item.id===state.previewRun);
  const isRunning=Boolean(activeRun && ["queued","running"].includes(activeRun.status));
  const canRun=Boolean(snapshot && !expired && !blockers.length && !state.editPlan && !isRunning && state.job && combinedRequest().trim());
  return {canRun,hasBlockers,expired,blockers};
}
function renderSideActions() {
  const {canRun,hasBlockers,expired,blockers}=planRunState();
  const pending=Boolean(state.plan?.pending);
  let note="";
  if(state.plan?.error) {
    note='<p class="task-side-alert is-danger" role="alert">'+escape(state.plan.error)+'</p>';
  } else if(hasBlockers) {
    const first=blockers[0] || "";
    const text=first==="unsupported_conditions"?"包含暂不支持的筛选条件，请修改后重新解析":
      first.startsWith("unresolved_condition:")?"请明确条件："+first.slice("unresolved_condition:".length):
      "部分条件需补充后方可开始筛选";
    note='<p class="task-side-alert" role="status">'+escape(text)+'</p>';
  } else if(expired) {
    note='<p class="task-side-alert" role="status">规则快照已过期，请重新解析</p>';
  }
  if(canRun) {
    const busy=Boolean(state.plan?.changing || state.previewSubmitting);
    return '<button type="button" class="button is-primary task-parse-btn" data-run-plan="1"'+(busy?' disabled':'')+'>'+
        (state.previewSubmitting?"正在提交…":"开始筛选")+'</button>'+note;
  }
  const label=!state.job?"请先选择招聘岗位":pending?"正在解析…":"解析招聘要求";
  return '<button class="button is-primary task-parse-btn" id="parse-button" type="submit"'+((!state.job || !combinedRequest() || pending || state.editPlan)?' disabled':'')+'>'+
    label+'</button>'+note;
}
function taskSteps() {
  const hasJob=Boolean(state.job);
  const policyDirty=isPolicyDirty();
  const hasCriteria=Boolean(combinedRequest().trim());
  const {canRun,hasBlockers,expired}=planRunState();
  const run=typeof workspace==="undefined"?null:workspace.runs.find(item=>item.id===state.previewRun);
  const showGreet=(typeof workspace==="undefined" || workspace.mode!=="mock") && state.autoGreet!==false;
  const greeted=Boolean(run && (
    workspace.runs.some(item=>item.action==="greet" && item.preview_id===run.id) ||
    (Array.isArray(run.result?.inline_greetings) && run.result.inline_greetings.length)
  ));
  const configSub=run?"已完成岗位与筛选条件配置":
    !hasJob?"请先在左侧选择招聘岗位":
    policyDirty?"判定规则已调整，待点击保存":
    !hasCriteria?"请选择筛选类目，或填写核心要求、加分项":
    state.plan?.pending?"正在解析筛选条件…":
    hasBlockers?"部分条件需补充，请修改后重新解析":
    expired?"条件快照已过期，请点击重新解析":
    canRun?"条件已就绪，点击上方「开始筛选」":"填完条件后点击「解析招聘要求」";
  const runSub=run && ["queued","running"].includes(run.status)?"正在 BOSS 页面核验候选人…":
    run && run.status==="completed"?"本轮候选人核验已完成":
    run && ["failed","interrupted"].includes(run.status)?"本轮已中断，可调整后重试":"确认条件后点击「开始筛选」";
  const stepItems=[
    {label:"配置任务",sub:configSub},
    {label:"执行筛选",sub:runSub},
    {label:"查看结果",sub:run && run.status==="completed"?"本轮已完成，可查看候选人名单":"筛选完成后查看匹配名单"},
  ];
  if(showGreet) {
    stepItems.push({
      label:"打招呼",
      sub:greeted?"已向符合条件的候选人发送招呼":"符合条件且证据完整时自动发送",
    });
  }
  const current=(showGreet && greeted)?4:
    (run && run.status==="completed")?3:
    run?2:1;
  return stepItems.map((step,i)=>{
    const idx=i+1;
    const cls=idx===current?"current":idx<current?"complete":"";
    return '<li class="'+cls+'"'+(idx===current?' aria-current="step"':'')+
      '><span class="step-dot">'+(idx<current?"✓":idx)+'</span>'+
      '<span class="step-info"><strong class="step-title">'+step.label+'</strong>'+
      '<small class="step-sub">'+escape(step.sub)+'</small></span></li>';
  }).join("");
}
const localCityKey="仅推荐期望城市为本城市的牛人";
function filterIcon(key){
  const paths={
    settings:"M3 6h3m4 0h11M3 12h11m4 0h3M3 18h5m4 0h9M6 6a2 2 0 1 0 4 0 2 2 0 1 0-4 0M14 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0M8 18a2 2 0 1 0 4 0 2 2 0 1 0-4 0",
    pin:"M20 10c0 5-8 12-8 12S4 15 4 10a8 8 0 1 1 16 0M15 10a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
    major:"M2 9l10-5 10 5-10 5zM6 11v6q6 4 12 0v-6M22 9v6",
    grid:"M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    reset:"M3 5v6h6M3 11a9 9 0 1 1 2 7",
    info:"M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0M12 11v5m0-9v.2"
  };
  return '<svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"><path d="'+paths[key]+'"/></svg>';
}
function bossChips(){
  return Object.entries(state.bossPageFilters).filter(([,v])=>v).map(([key,v])=>{
    const label=key==="年龄"?v+" 岁":key===localCityKey?"仅限同城":key==="专业"?v.replaceAll(",","、"):v==="是"?key:v;
    return '<button type="button" data-clear-filter="'+escape(key)+'" aria-label="移除'+escape(key)+'">'+escape(label)+'<span aria-hidden="true">×</span></button>';
  }).join("");
}
function bossFilterCount() {
  return Object.values(state.bossPageFilters || {}).filter(v=>String(v || "").trim()).length;
}
function updateBossFilterBadge() {
  const badge=document.querySelector("#boss-filter-badge");
  if(!badge)return;
  const count=bossFilterCount();
  badge.textContent=count?"已选 "+count+" 项":"未设置";
  badge.classList.toggle("is-active",count>0);
  const panel=badge.closest(".boss-page-filters");
  panel.querySelector(".filter-chips").innerHTML=bossChips();
  panel.querySelectorAll(".task-filter-grid [data-boss-page-filter]").forEach(el=>el.classList.toggle("has-filter",!!el.value));
}
function bossPageFilterEditor() {
  const options=Object.entries(workspace.boss_page_filter_options || {});
  if(!options.length)return "";
  const selectedMajors=(state.bossPageFilters["专业"] || "").split(",").filter(Boolean);
  const majorGroups=Object.entries(workspace.boss_major_groups || {});
  const count=bossFilterCount();
  const majorEditor=majorGroups.length?'<details class="boss-major-editor"><summary>'+filterIcon("major")+'专业<span id="boss-major-count">'+
    (selectedMajors.length?"已选 "+selectedMajors.length+" / 5":"不限")+'</span></summary>'+
    '<p>最多选 5 项。若选项还未出现在 BOSS 快捷列表，筛选时会更新当前岗位的专业快捷项。</p><p id="boss-major-selection" role="status">'+
    escape(selectedMajors.join("、"))+'</p>'+
    '<label class="boss-major-search">搜索专业 <input id="boss-major-search" type="search" autocomplete="off" placeholder="输入专业名称，如 计算机、心理"></label>'+
    majorGroups.map(([group,names])=>
      '<details><summary>'+escape(group)+'</summary><div class="boss-major-options">'+names.map(name=>
        '<label><input type="checkbox" data-boss-major value="'+escape(name)+'"'+
        (selectedMajors.includes(name)?' checked':'')+'>'+escape(name)+'</label>').join("")+'</div></details>').join("")+'</details>':"";
  const selected=state.bossPageFilters;
  const job=workspace.job_records?.find(item=>item.job_id===state.job);
  const city=job?.city || job?.job_name?.match(/_\s*([^\s_]+)/)?.[1];
  const field=key=>{
    const values=workspace.boss_page_filter_options[key];
    if(!values)return "";
    return '<label>'+escape(key)+(key==="年龄"?
      '<input data-boss-page-filter="年龄" type="text" maxlength="5" pattern="[0-9]{2}-[0-9]{2}" placeholder="不限，例如 25-35" value="'+escape(selected[key] || "")+'"':
      '<select data-boss-page-filter="'+escape(key)+'"')+' class="'+(selected[key]?"has-filter":"")+'">'+
      (key==="年龄"?"":'<option value="">不限</option>'+values.map(value=>'<option value="'+escape(value)+'"'+(selected[key]===value?' selected':'')+'>'+escape(value)+'</option>').join("")+'</select>')+'</label>';
  };
  const groups=[
    ["基本信息",["年龄","性别","学历要求","院校"]],
    ["求职偏好",["求职状态","经验要求","薪资待遇","跳槽频率"]],
    ["活跃与互动",["活跃度","近期没有看过","是否与同事交换简历","牛人关键词"]]
  ];
  return '<details class="boss-page-filters filter-sheet"'+(state.bossFilterOpen || count?' open':'')+'>'+
    '<summary class="task-filter-summary">'+filterIcon("settings")+'<span>BOSS 页面筛选</span>'+
    '<span id="boss-filter-badge" class="task-filter-badge'+(count?' is-active':'')+'">'+(count?'已选 '+count+' 项':'未设置')+'</span>'+
    '<button type="button" data-clear-filter="" class="filter-reset">'+filterIcon("reset")+'重置</button><i class="task-chevron" aria-hidden="true"></i></summary>'+
    '<div class="task-filter-body"><div class="filter-chips">'+bossChips()+'</div>'+
    (workspace.boss_page_filter_options[localCityKey]?'<label class="city-filter">'+filterIcon("pin")+
    '<span>'+localCityKey+'<small>'+(city?'当前岗位城市 · '+escape(city):'以 BOSS 当前岗位城市为准')+'</small></span>'+
    '<input type="checkbox" role="switch" data-boss-page-filter="'+localCityKey+'" value="是" '+(selected[localCityKey]?'checked':'')+'><i aria-hidden="true"></i></label>':"")+
    groups.map(([title,keys],index)=>'<div class="filter-heading">'+title+'</div><div class="task-filter-grid">'+keys.map(field).join("")+'</div>'+
      (index===0?'<label class="check boss-first-degree"'+(selected["院校"]==="公办本科"?"":" hidden")+'>'+
      '<input type="checkbox" data-boss-first-degree '+(selected["只看第一学历"]==="是"?"checked":"")+'><span>只看第一学历（全日制本科）</span></label>':"")).join("")+
    (majorEditor || '<div class="task-filter-grid">'+field("专业")+'</div>')+
    '<p class="task-filter-note">'+filterIcon("info")+'部分筛选项需要 BOSS 账号权限，开始筛选前会核验所选条件。</p></div></details>';
}
function categoryNames() {
  const catalog=typeof workspace!=="undefined"?workspace.category_catalog?.categories:null;
  const names=(catalog || []).map(item=>typeof item==="string"?item:item?.name).filter(Boolean);
  return names.length?names:["美妆个护","服饰鞋包","食品饮料","母婴","3C数码","家居百货","大健康"];
}
function categoryList(text) {
  return [...new Set(text.split(/[,，、]/).map(name=>name.trim()).filter(Boolean))];
}
function categoryDraft(saved) {
  const level=saved?.level==="soft"?"soft":"hard";
  return {categories:Array.isArray(saved?.categories)?categoryList(saved.categories.join("、")):[],
    level,must_pass:level==="hard" && saved?.must_pass===true,
    weight:Math.max(1,Math.min(10,Math.round(Number(saved?.weight) || 5))),
    customInput:typeof saved?.customInput==="string"?saved.customInput:""};
}
function categoryFilterEditor(mode) {
  const {categories,level,weight,must_pass,customInput}=state.productCategories;
  const names=categoryNames(), count=categories.length, matrix=mode==="matrix";
  const kind=level==="hard"?"core":"bonus";
  if(matrix)ensureMatrixRows();
  const custom=categories.filter(name=>!names.includes(name));
  return '<details class="category-filter-box filter-sheet"'+(state.categoryFilterOpen?' open':'')+'>'+
    '<summary class="task-filter-summary">'+filterIcon("grid")+'<span>筛选类目</span><span class="task-filter-right">'+
    '<span class="task-filter-badge'+(count?' is-active':'')+'">'+(count?'已选 '+count+' 项':'未设置')+
    '</span><i class="task-chevron" aria-hidden="true"></i></span></summary>'+
    '<div class="task-filter-body"><p class="task-filter-note">匹配任一所选类目的产品或品牌经历即可。</p>'+
    '<div class="category-chips">'+names.map(name=>
      '<button type="button" data-category-toggle="'+escape(name)+'" aria-pressed="'+categories.includes(name)+'">'+escape(name)+'</button>').join("")+
    custom.map(name=>'<button type="button" data-category-toggle="'+escape(name)+'" aria-label="移除 '+escape(name)+
      '" aria-pressed="true">'+escape(name)+' <span aria-hidden="true">×</span></button>').join("")+'</div>'+
    '<div class="category-custom"><input id="category-custom" aria-label="自定义类目" placeholder="自定义类目，回车添加" value="'+escape(customInput)+'">'+
      '<button type="button" class="button is-small" data-category-add>添加</button></div>'+
    '<div class="category-settings"><div class="category-level" role="group" aria-label="类目级别">'+
      [["hard","硬性要求"],["soft","优先加分"]].map(([key,label])=>'<button type="button" data-category-level="'+key+
        '" aria-pressed="'+(level===key)+'">'+label+'</button>').join("")+'</div>'+
    (matrix && level==="hard"?'<label class="matrix-toggle" title="必须满足"><input aria-label="必须满足" id="category-must" type="checkbox"'+(must_pass?' checked':'')+
      '><span class="matrix-switch" aria-hidden="true"></span><span>必须满足</span></label>':"")+
    (matrix?'<label class="matrix-weight-wrap">权重分<input class="matrix-weight" id="category-weight" type="number" min="1" max="10" step="1" required value="'+
      escape(weight)+'"'+(must_pass?' disabled':'')+'>'+(must_pass?'不计权重':count?
        '<span class="matrix-pct" data-category-pct="'+kind+'">'+Math.round(weight*100/matrixTotalWeight(kind))+'%</span>':"")+'</label>':"")+
    '</div></div></details>';
}
function refreshCategoryFilter() {
  const slot=$("#category-filter-slot");
  if(slot)slot.innerHTML=categoryFilterEditor(activePolicyMode());
}
function activePolicyMode() {
  const select=document.querySelector("#policy-mode");
  if(select)return select.value || "strict_core";
  if(typeof workspace!=="undefined" && state.job) {
    return (workspace.job_policies || {})[state.job]?.decision_mode || "strict_core";
  }
  return "strict_core";
}
function ensureMatrixRows() {
  if(!Array.isArray(state.matrixCore)) {
    const lines=String(state.coreLines || "").split("\n").map(item=>item.trim()).filter(Boolean);
    state.matrixCore=lines.length?lines.map((text,idx)=>({text,must_pass:idx===0,weight:idx===0?1:5,condition_id:crNewId()})):
      [{text:"",must_pass:false,weight:5,condition_id:crNewId()}];
  }
  if(!Array.isArray(state.matrixBonus)) {
    const lines=String(state.bonusLines || "").split("\n").map(item=>item.trim()).filter(Boolean);
    state.matrixBonus=lines.length?lines.map((text,idx)=>({text,weight:5,condition_id:crNewId()})):[{text:"",weight:5,condition_id:crNewId()}];
  }
  // 兼容旧缓存中可能残留的小于 1 的权重，统一归一化到 1~10
  state.matrixCore.forEach(row=>{row.condition_id ||= crNewId();row.weight=Math.max(1,Math.min(10,Math.round(Number(row.weight) || 1)));});
  state.matrixBonus.forEach(row=>{row.condition_id ||= crNewId();row.weight=Math.max(1,Math.min(10,Math.round(Number(row.weight) || 1)));});
}
function syncMatrixToLines() {
  state.coreLines=(state.matrixCore || []).map(item=>String(item.text || "").trim()).filter(Boolean).join("\n");
  state.bonusLines=(state.matrixBonus || []).map(item=>String(item.text || "").trim()).filter(Boolean).join("\n");
}
function matrixTotalWeight(kind) {
  const core=kind==="core";
  const {categories,level,weight,must_pass}=state.productCategories;
  const categoryWeight=categories.length && !must_pass && level===(core?"hard":"soft")?weight:0;
  return (core?state.matrixCore:state.matrixBonus).reduce((total,row)=>
    !String(row.text || "").trim() || (core && row.must_pass)?total:total+row.weight,categoryWeight);
}
function renderMatrixSection(kind) {
  ensureMatrixRows();
  const isCore=kind==="core";
  const rows=isCore?state.matrixCore:state.matrixBonus;
  const rowHtml=rows.map((row,index)=>condRowMatrix(kind,index,row)).join("");
  return '<div class="matrix-section" data-matrix-section="'+kind+'">'+
    '<div class="matrix-head"><div class="matrix-title"><span class="matrix-dot '+(isCore?'is-core':'is-bonus')+'"></span>'+
      '<strong>'+(isCore?'核心要求':'加分项（优先考虑）')+'</strong>'+
      (isCore?'<span class="matrix-sub">“必须满足”项为硬红线，不参与权重打分；单条分值范围 1-10</span>':'<span class="matrix-sub">单条分值范围 1-10</span>')+
    '</div></div>'+
    (isCore?'<div class="matrix-columns"><span>条件内容</span><span>必须满足</span><span>分值</span><span>组内占比</span><span>认定规则</span></div>':'')+
    '<div class="matrix-list">'+rowHtml+'</div>'+
    '<button type="button" class="matrix-add" data-matrix-add="'+kind+'">+ 添加'+(isCore?'核心要求':'加分项')+'</button>'+
  '</div>';
}
// 局部刷新指定矩阵分组的各行权重占比，避免重建输入框导致光标丢失
function refreshMatrixMetrics(kind) {
  // 定位当前分组对应的容器节点
  const section=document.querySelector('[data-matrix-section="'+kind+'"]');
  if(!section)return;
  // 读取当前分组的数据行并计算所有非红线项的总权重
  const isCore=kind==="core";
  const rows=isCore?state.matrixCore:state.matrixBonus;
  const totalWeight=matrixTotalWeight(kind);
  const categoryPct=document.querySelector('[data-category-pct="'+kind+'"]');
  if(categoryPct)categoryPct.textContent=Math.round(state.productCategories.weight*100/totalWeight)+"%";
  // 逐行更新每条条件的权重占比百分比
  rows.forEach((row,index)=>{
    const pctEl=section.querySelector('[data-matrix-kind="'+kind+'"][data-matrix-index="'+index+'"] .matrix-pct');
    if(!pctEl)return;
    const mustPass=isCore && Boolean(row.must_pass);
    const weightVal=Number(row.weight) || 0;
    const pct=totalWeight>0 && !mustPass && String(row.text || "").trim()?Math.round(weightVal*100/totalWeight):0;
    pctEl.textContent=pct+"%";
  });
}
/* 条件行：稳定 condition_id（不依赖下标/文本/排序）+ 高级编辑入口 + 规则摘要 */
function condRows(kind) {
  ensureMatrixRows();
  return kind==="core"?state.matrixCore:state.matrixBonus;
}
function condAdvButton(kind, idx, text, custom) {
  const menu='<details class="row-tools"><summary title="调整顺序或复制">⋮</summary><div>'+["上移","下移","复制"].map((title,i)=>'<button type="button" data-row-action="'+kind+':'+idx+':'+["up","down","copy"][i]+'">'+title+'</button>').join("")+'</div></details>';
  return menu+'<button type="button" class="cond-adv' + (custom ? " is-custom" : "") + '" data-cr-open="' + kind + ":" + idx + '" title="高级编辑：自定义这条条件的认定规则">' +
    '<svg width="16" height="16" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M1 5h9m5 0h4M1 15h4m5 0h9"/><circle cx="12.5" cy="5" r="2.5"/><circle cx="7.5" cy="15" r="2.5"/></svg><span class="cond-adv-tx">高级编辑</span></button>';
}
// 根据条件行定位（普通模式/矩阵模式）取出当前文本与稳定 id
function condTextAt(kind,i){return condRows(kind)[i]?.text || "";}
function condIdAt(kind,i){return condRows(kind)[i]?.condition_id || "";}
function condRowNormal(kind, idx, row) {
  const text = String(row.text || "");
  const id = row.condition_id;
  const rule = crRuleFor(id);
  const label = kind === "core" ? "核心要求" : "加分项";
  const ph = kind === "core" ? "例如：本科及以上、熟悉 LangGraph 框架" : "例如：做过 RAG 项目、有大厂 AI 团队背景";
  return '<div class="cond-row' + (rule ? " is-custom" : "") + '" data-cond-kind="' + kind + '" data-cond-index="' + idx + '" data-cond-id="' + escape(id) + '">' +
    '<span class="cond-idx">' + (idx + 1) + "</span>" +
    '<div class="cond-main">' +
      '<div class="cond-textwrap">' +
        '<input class="cond-text" type="text" data-cond-field="text" placeholder="' + escape(ph) + '" value="' + escape(text) + '" aria-label="' + label + '">' +
        (rule ? '<span class="cond-custom-flag">已自定义</span>' : "") +
      "</div>" +
      (rule ? '<div class="cond-summary">' + escape(crSummary(rule)) + "</div>" : "") +
    "</div>" +
    condAdvButton(kind, idx, text, Boolean(rule)) +
    '<button type="button" class="cond-del" data-cond-del="' + kind + ":" + idx + '" aria-label="删除">✕</button>' +
  "</div>";
}
function condRowsNormal(kind) {
  const rows=condRows(kind);
  return rows.map((r, i) => condRowNormal(kind, i, r)).join("") +
    '<button type="button" class="cond-add" data-cond-add="' + kind + '">＋ 添加' + (kind === "core" ? "核心要求" : "加分项") + "</button>";
}
function condRowMatrix(kind, idx, row) {
  const isCore = kind === "core";
  const text = String(row.text || "");
  const id = row.condition_id;
  if (row.condition_id !== id) row.condition_id = id;
  const mustPass = isCore && Boolean(row.must_pass);
  const total = matrixTotalWeight(kind);
  const w = Number(row.weight) || 0;
  const pct = total > 0 && !mustPass && text.trim() ? Math.round(w * 100 / total) : 0;
  const rule = crRuleFor(id);
  return '<div class="matrix-row' + (mustPass ? " is-veto" : "") + (rule ? " is-custom" : "") + '" data-matrix-kind="' + kind + '" data-matrix-index="' + idx + '" data-cond-id="' + escape(id) + '">' +
    '<span class="matrix-idx">' + (idx + 1) + "</span>" +
    '<div class="matrix-main">' +
      '<div class="matrix-textwrap">' +
        '<input class="matrix-text" type="text" data-matrix-field="text" placeholder="' +
          (isCore ? "例如：本科及以上、熟悉 LangGraph 框架" : "例如：做过 RAG 项目、有大厂 AI 团队背景") + '" value="' + escape(text) + '">' +
      "</div>" +
      (rule ? '<div class="cond-summary"><span class="cond-custom-flag">已自定义</span>' + escape(crSummary(rule)) + "</div>" : "") +
    "</div>" +
    (isCore ? '<label class="matrix-toggle" title="必须满足"><input aria-label="必须满足" type="checkbox" data-matrix-field="must_pass"' + (mustPass ? " checked" : "") + '>' +
      '<span class="matrix-switch" aria-hidden="true"></span></label>' : "") +
    (mustPass ? '<div class="matrix-locked">硬性必选 · 不计权重</div>' :
      '<div class="matrix-weight-wrap"><input class="matrix-weight" type="number" min="1" max="10" step="1" data-matrix-field="weight" value="' +
      escape(row.weight ?? 1) + '"><span>分</span><span class="matrix-pct">' + pct + "%</span></div>") +
    condAdvButton(kind, idx, text, Boolean(rule)) +
    '<button type="button" class="matrix-del" data-matrix-remove="' + kind + ":" + idx + '" aria-label="删除">✕</button>' +
  "</div>";
}
function requirementsEditor(mode) {
  ensureMatrixRows();
  if (mode === "matrix") {
    return renderMatrixSection("core") + renderMatrixSection("bonus");
  }
  return '<div class="cond-section" data-cond-section="core">' +
      '<div class="cond-head"><span class="cond-dot is-core"></span><strong>核心要求</strong><span class="cond-sub">必须满足</span></div>' +
      '<div class="cond-list" id="cond-list-core">' + condRowsNormal("core") + "</div>" +
    "</div>" +
    '<div class="cond-section" data-cond-section="bonus">' +
      '<div class="cond-head"><span class="cond-dot is-bonus"></span><strong>加分项</strong><span class="cond-sub">优先考虑</span></div>' +
      '<div class="cond-list" id="cond-list-bonus">' + condRowsNormal("bonus") + "</div>" +
    "</div>";
}
function policyLabel(policy) {
  const mode=policy?.decision_mode || "strict_core";
  if(mode==="matrix")return "智能矩阵权重（核心最低 "+(policy.min_core_percent ?? 70)+"%，加分补足 "+(policy.min_bonus_percent ?? 40)+"%）";
  if(mode==="strict_core")return "核心要求全部满足即符合（不以加分项弥补）";
  if(mode==="weighted")return "核心满足 "+(policy.min_core_percent ?? 60)+"%、加分项 "+(policy.min_bonus_count ?? 1)+" 项即可";
  return "所有条件都满足才判为符合";
}
// 只保留两种常用规则；历史岗位若存的是旧模式，仍把它显示出来，避免选项对不上
const decisionModeLabels={strict_core:"严格核心",strict_all:"严格全部",weighted:"加权",matrix:"矩阵"};
const decisionModeDesc={
  strict_core:"核心要求全部满足即通过，加分项仅用于排序",
  matrix:"自定义权重与达标阈值",
  weighted:"核心达标后用加分项补足",
  strict_all:"核心与加分项全部满足才通过",
};
function decisionModeOptions() {
  const visible=["strict_core","matrix"];

  return visible.map(value=>[value,decisionModeLabels[value]||value]);
}
function policyHint(mode) {
  if(mode==="matrix")return "核心全满足直接符合；核心达标但未全满时，加分项达标也可符合；勾选“必须满足”的项若不符则直接淘汰。";
  if(mode==="strict_core")return "所有核心要求必须全部满足才能通过；加分项仅作参考与排序，不能弥补未满足的核心要求。";
  if(mode==="weighted")return "核心要求可以差一点，用加分项补：达到下面的门槛就通过。";
  return "核心和加分项都要满足，最严格。";
}
function jobPolicyPanel() {
  if(typeof workspace==="undefined" || !state.job) {
    return '<div class="task-policy-block"><div class="task-policy-head"><span class="task-job-label">判定规则</span>'+
      '<span class="task-policy-empty-inline">请先在上方选择招聘岗位，即可配置判定规则</span></div></div>';
  }
  const policy=(workspace.job_policies || {})[state.job] || {decision_mode:"strict_core",min_core_percent:100,min_bonus_count:0,min_bonus_percent:40};
  const mode=policy.decision_mode || "strict_core";
  const core=policy.min_core_percent ?? (mode==="matrix"?70:100);
  const bonus=policy.min_bonus_count ?? 0;
  const bonusPct=policy.min_bonus_percent ?? 40;
  const options=decisionModeOptions();
  const legacy=!options.some(([value])=>value===mode);
  const legacyName=escape(decisionModeLabels[mode] || mode);
  const cards=options.map(([value,text])=>'<label class="policy-card'+(mode===value?' is-selected':'')+'">'+
    '<input type="radio" name="policy-mode-radio" value="'+value+'"'+(mode===value?' checked':'')+'>'+
    '<span class="policy-radio-dot" aria-hidden="true"></span>'+
    '<span class="policy-card-body"><span class="policy-card-title">'+escape(text)+
    (value==="strict_core"?'<em class="policy-rec-tag">推荐</em>':'')+
    '</span><span class="policy-card-desc">'+escape(decisionModeDesc[value] || policyHint(value))+
    '</span></span></label>').join("");
  return '<div class="task-policy-block" id="job-policy">'+
    '<div class="task-policy-head"><span class="task-job-label">判定规则</span>'+
      '<div class="policy-actions"><span id="policy-status" class="policy-status" role="status">'+(legacy?"沿用已保存规则："+legacyName:"当前规则已生效")+'</span>'+
      '<button type="button" class="button is-small policy-save-btn" data-save-policy>保存规则</button></div>'+
    '</div>'+
    '<select id="policy-mode" hidden aria-hidden="true">'+
      (legacy?'<option selected hidden value="'+escape(mode)+'">'+legacyName+'</option>':"")+
      options.map(([value,text])=>'<option value="'+value+'"'+(mode===value?' selected':'')+'>'+escape(text)+'</option>').join("")+
    '</select>'+
    '<div class="policy-cards is-horizontal" role="radiogroup" aria-label="判定规则">'+cards+'</div>'+
    '<div class="policy-weighted"'+(mode==="weighted"?"":" hidden")+' id="policy-weighted">'+
      '<label>核心至少满足 <input id="min-core" type="number" min="0" max="100" value="'+escape(core)+'"> %</label>'+
      '<label>加分项至少 <input id="min-bonus" type="number" min="0" max="20" value="'+escape(bonus)+'"> 项</label>'+
    '</div>'+
    '<div class="policy-matrix"'+(mode==="matrix"?"":" hidden")+' id="policy-matrix">'+
      '<div class="matrix-param"><label>核心最低达标率 <span class="matrix-unit"><input id="matrix-min-core" type="number" min="0" max="100" value="'+escape(mode==="matrix"?core:70)+'">%</span></label><small>低于此比例直接不合适</small></div>'+
      '<div class="matrix-param"><label>加分补足达标率 <span class="matrix-unit"><input id="matrix-min-bonus" type="number" min="0" max="100" value="'+escape(mode==="matrix"?bonusPct:40)+'">%</span></label><small>核心未全满时的加分门槛（加分项少于 3 条时仅作加分）</small></div>'+
    '</div>'+
  '</div>';
}
function aiParsingPlaceholder() {
  return '<div class="ai-parsing-box" role="status" aria-live="polite"><span class="ai-parsing-spinner" aria-hidden="true"></span><span>AI正在解析中...</span></div>';
}
function tasks() {
  syncCategoryJob();
  const jobs=typeof workspace==="undefined"?[]:workspace.job_records;
  const options=jobs.map(job=>{
    const duplicate=jobs.some(other=>other.job_id!==job.job_id && other.job_name===job.job_name);
    return '<option value="'+escape(job.job_id)+'"'+(job.job_id===state.job?' selected':'')+'>'+
      escape(job.job_name+(duplicate?' · '+job.source_identity:''))+'</option>';
  }).join("");
  const sync=typeof syncStatus==="function"?syncStatus():"";
  const filterHtml=bossPageFilterEditor();
  const mode=(workspace.job_policies || {})[state.job]?.decision_mode || "strict_core";
  const greetOn=state.autoGreet!==false;
  return '<div class="task-header enter">'+
      '<div class="task-header-copy"><h1>招聘任务</h1><p class="subtitle">选岗并确定判定规则，填写筛选条件与加分项，解析确认后开始筛选</p></div>'+
      '<div class="task-jd-import">'+
        '<div class="task-jd-import-row">'+
          '<button type="button" class="button task-jd-btn'+(state.jdImporting?' is-loading':'')+'" data-open-jd-import '+(state.jdImporting?'disabled':'')+'>'+
            '<svg class="icon" aria-hidden="true"><use href="#i-jd"></use></svg>'+
            '<span>'+(state.jdImporting?'正在解析 JD…':'导入岗位 JD')+'</span>'+
          '</button>'+
        '</div>'+
        (state.jdImportNote?'<p class="task-jd-status'+(state.jdImportError?' is-error':'')+'" role="status">'+escape(state.jdImportNote)+'</p>':'')+
      '</div>'+
    '</div>'+
    '<form class="task-console enter" id="plan">'+
      '<div class="task-main">'+
        '<section class="task-card task-job-card">'+
          '<div class="task-job-row">'+
            '<label class="task-job-label" for="job">招聘岗位</label>'+
            '<div class="task-job-controls">'+
              '<select id="job" required><option value="">请先选择岗位</option>'+options+'</select>'+
              '<button type="button" class="button task-sync-btn" data-sync-task>同步岗位</button>'+
            '</div>'+
          '</div>'+
          '<p class="task-sync-meta"><span id="task-sync" role="status">'+escape(sync)+'</span></p>'+
          (jobs.length?'':'<p class="notice">暂无岗位。请先点击「同步岗位」。</p>')+

        '</section>'+
        '<section class="task-card task-criteria-card">'+
          '<div class="task-card-head">'+
            '<div class="task-card-title-group">'+
              '<h2>招聘筛选设置</h2>'+
              (typeof renderJobReqSaveBadge==="function"?renderJobReqSaveBadge("tasks"):'<span class="req-saved-hint" data-req-saved="tasks" role="status" aria-live="polite"></span>')+
            '</div>'+
            '<div class="controls">'+
              (typeof workspace!=="undefined" && workspace.mode!=="mock"?
                '<button type="button" class="button is-small is-soft" data-resync-task-jd="1"'+(!state.job || state.jdImporting || (typeof jobReqSyncing!=="undefined" && jobReqSyncing.tasks)?' disabled':'')+'>'+
                (typeof jobReqSyncing!=="undefined" && jobReqSyncing.tasks?'AI正在解析中...':'重新同步 BOSS JD')+'</button>':"")+
              '<button type="button" class="button is-small task-example-btn" data-use-example'+(state.jdImporting || (typeof jobReqSyncing!=="undefined" && jobReqSyncing.tasks)?' disabled':'')+'>填入示例</button>'+
            '</div>'+
          '</div>'+
          '<div id="job-policy-slot">'+jobPolicyPanel()+'</div>'+
          '<div id="requirements-slot">'+(state.jdImporting || (typeof jobReqSyncing!=="undefined" && jobReqSyncing.tasks)?aiParsingPlaceholder():requirementsEditor(mode))+'</div>'+
          '<input type="hidden" id="request" value="'+escape(state.request)+'">'+
          '<div class="cond-foot" id="cond-foot">'+
            '<span class="cond-foot-count" data-cond-count>'+(typeof crFootCount==="function"?crFootCount():"")+'</span>'+
            '<span class="cond-foot-note" data-cond-note role="status"></span>'+
            '<span class="cond-foot-actions">'+
              '<button type="button" class="button" data-cond-cancel>取消</button>'+
              '<button type="button" class="button is-primary" data-cond-save'+(typeof state!=="undefined" && state.plan?.changing?' disabled':'')+'>保存筛选设置</button>'+
            '</span>'+
          '</div>'+
          filterHtml+'<div id="category-filter-slot">'+categoryFilterEditor(mode)+'</div>'+
          '<p class="task-helper">逐条填写自动区分必选与优先；每条条件点「高级编辑」可自定义认定规则，保存后下一轮筛选生效。</p>'+
        '</section>'+
      '</div>'+
      '<aside class="task-side-col">'+
        '<div class="task-side">'+
          '<h2 class="task-side-title">执行设置</h2>'+
          (typeof workspace!=="undefined" && workspace.mode!=="mock"
            ?'<div class="task-greet-setting"><label class="task-switch-row" for="auto-greet">'+
               '<span>筛选时自动打招呼</span>'+
               '<span class="task-switch"><input type="checkbox" id="auto-greet" '+(greetOn?'checked':'')+'>'+
               '<span class="task-switch-track" aria-hidden="true"></span></span></label>'+
               '<p id="auto-greet-note" class="task-side-note">'+(greetOn?'符合条件且证据完整时自动发送招呼':'关闭后仅筛选并查看结果，不进入打招呼步骤')+'</p></div>'+
               '<hr class="task-side-divider">':"")+
          '<label class="task-count-row" for="preview-count-input">'+
            '<span>计划检查人数</span>'+
            '<span class="task-count-input"><input id="preview-count-input" type="number" min="1" max="500" step="1" value="'+escape(state.plan?.task?.max_checks ?? 20)+'"><i>人</i></span>'+
          '</label>'+
          '<div id="task-side-actions" class="task-side-actions">'+renderSideActions()+'</div>'+
        '</div>'+
        '<section class="task-progress-card" aria-label="招聘任务进度">'+
          '<h2 class="task-progress-title">任务进度</h2>'+
          '<ol id="task-steps" class="task-steps">'+taskSteps()+'</ol>'+
        '</section>'+
      '</aside>'+
    '</form>'+
    '<div id="plan-result" hidden></div><div id="task-run">'+(typeof taskRunPanel==="function"?taskRunPanel():"")+'</div>';
}
function catalog() {
  const schools=state.catalogTab==="school", data=state.catalog?.schools;
  const tabs=[["major","专业目录"],["school","双一流院校目录"]].map(([key,label])=>
    '<button type="button" class="jd-tab'+(state.catalogTab===key?' is-active':'')+'" data-catalog-tab="'+key+
    '" aria-pressed="'+(state.catalogTab===key)+'">'+label+'</button>').join("");
  const top=title("教育目录","查询教育部公布的本科专业分类和双一流建设高校名单。")+
    '<section class="panel"><div class="jd-tabs" role="group" aria-label="目录类型">'+tabs+'</div>';
  if(schools) {
    if(!data)return top+'<p class="empty">院校目录尚未加载，请刷新重试。</p></section>';
    const regions=Object.keys(data.other_schools);
    return top+'<div class="panel-top"><div><h2>双一流建设高校</h2><p id="catalog-count" aria-live="polite"></p></div>'+
      '<div class="controls"><input type="search" id="school-query" aria-label="搜索学校" placeholder="输入校名、简称或曾用名" value="'+
      escape(state.schoolQuery)+'"><select id="school-region" aria-label="所在地区"><option value="">全部地区</option>'+
      regions.map(region=>'<option'+(region===state.schoolRegion?' selected':'')+'>'+escape(region)+'</option>').join("")+
      '</select></div></div><p class="muted" style="padding:10px 24px">默认列出入选高校。搜索也可查询普通高校，筛选时只匹配完整校名和已核实别名。 '+
      '<a target="_blank" rel="noopener noreferrer" href="'+escape(data.source)+'">查看教育部原名单</a></p>'+
      '<div id="catalog-results"></div></section>';
  }
  return top+'<div class="panel-top"><div><h2>教育部本科专业目录</h2><p id="catalog-count"></p></div>'+
    '<div class="controls"><input id="query" type="search" placeholder="搜索专业、专业类、代码" aria-label="搜索专业" value="'+escape(state.query)+
    '"><select id="discipline" aria-label="学科门类"><option value="">全部门类</option>'+
    Object.entries(state.catalog?.disciplines || {}).map(([code,label])=>'<option value="'+code+'"'+(code===state.discipline?' selected':'')+'>'+escape(label)+'</option>').join("")+
    '</select></div></div><div id="catalog-results"></div></section>';
}
function listSchools(data) {
  const normalize=value=>value.normalize("NFKC").replace(/\s+/g,"").toLowerCase();
  const term=normalize(state.schoolQuery);
  const names=new Map(Object.entries(data.universities));
  if(term)for(const [region,others] of Object.entries(data.other_schools)) {
    for(const name of others)names.set(name,region);
  }
  const aliases=new Map();
  for(const [alias,name] of Object.entries(data.aliases)) {
    if(!aliases.has(name))aliases.set(name,[]);
    aliases.get(name).push(alias);
  }
  const rows=[];
  for(const [name,region] of names) {
    if(state.schoolRegion && region!==state.schoolRegion)continue;
    const otherNames=aliases.get(name) || [];
    if(term && ![name,...otherNames].some(value=>normalize(value).includes(term)))continue;
    rows.push({name,region,otherNames,included:Object.hasOwn(data.universities,name)});
  }
  $("#catalog-count").textContent=data.version+" · 共 "+Object.keys(data.universities).length+" 所入选 · 当前匹配 "+rows.length+" 所";
  const size=22, pages=Math.max(1,Math.ceil(rows.length/size));
  const body=rows.slice(state.catalogPage*size,(state.catalogPage+1)*size).map(({name,region,otherNames,included})=>
    '<tr><td>'+escape(name)+'</td><td>'+escape(region)+'</td><td>'+escape(otherNames.join("、") || "—")+
    '</td><td>'+(included?'<span class="pill PASS">双一流</span>':'未入选')+'</td></tr>').join("");
  $("#catalog-results").innerHTML=body?'<div class="table-wrap"><table><thead><tr><th>学校名称</th><th>所在地区</th><th>简称 / 曾用名</th><th>名单核验</th></tr></thead><tbody>'+
    body+'</tbody></table></div>'+catalogPager(pages):
    '<div class="empty">未找到匹配院校，请核对校名或地区。未识别的校名将进入待核实。</div>';
}
function catalogPager(pages) {
  return '<div class="pager"><button class="button" data-turn="-1" '+(state.catalogPage===0?"disabled":"")+
    '>上一页</button><span>'+(state.catalogPage+1)+' / '+pages+'</span><button class="button" data-turn="1" '+
    (state.catalogPage+1>=pages?"disabled":"")+'>下一页</button></div>';
}
function listCatalog() {
  if(state.catalogTab==="school")return listSchools(state.catalog.schools);
  if(!state.catalog) {$("#catalog-results").innerHTML='<p class="empty">专业目录尚未加载。</p>';return;}
  const data=state.catalog, input=state.query.trim().toLowerCase();
  // 合并教育部标准专业与无官方代码的补充专业，统一参与门类筛选和检索
  const entries=[
    ...Object.entries(data.majors).map(([code,name])=>({
      code, name, disciplineCode:code.slice(0,2),
      discipline:data.disciplines[code.slice(0,2)], group:data.groups[code.slice(0,4)],
    })),
    ...(data.custom_majors || []).map(item=>({
      code:item.code, name:item.name, disciplineCode:item.discipline_code,
      discipline:data.disciplines[item.discipline_code], group:data.groups[item.group_code],
    })),
  ];
  const rows=entries.filter(({code,name,disciplineCode,discipline,group}) =>
    (!state.discipline || disciplineCode===state.discipline) &&
    [name,code,discipline,group,data.aliases[input]===name?input:""].some(item=>String(item || "").toLowerCase().includes(input))
  );
  $("#catalog-count").textContent="2026 版 · "+rows.length+" 项匹配";
  const size=22, pages=Math.max(1, Math.ceil(rows.length/size));
  const body=rows.slice(state.catalogPage*size,(state.catalogPage+1)*size).map(({code,name,discipline,group}) =>
    "<tr><td>"+escape(name)+"</td><td>"+escape(group || "—")+"</td><td>"+
    escape(discipline)+"</td><td>"+escape(code || "—")+"</td></tr>").join("");
  $("#catalog-results").innerHTML=body?'<div class="table-wrap"><table><thead><tr><th>标准专业名</th><th>专业类</th><th>学科门类</th><th>专业代码</th></tr></thead><tbody>'+
    body+'</tbody></table></div>'+catalogPager(pages):'<div class="empty">没有匹配的专业。</div>';
}
function details(id) {
  const row=candidates().find(item=>item.id===id);
  if(!row) return;
  $("#detail-title").textContent=row.id+" · "+(statusText[row.eligibility] || row.eligibility || "未分类");
  const show = (item,parent="")=>'<div class="evidence"><h3>'+escape((parent?parent+" / ":"")+(fields[item.field]||item.field))+
    pill(item.status)+'</h3><p>'+escape(item.reason || "").replace(/\n/g,"<br>")+'</p>'+
    (item.evidence || []).slice(0,4).map(x=>'<blockquote>'+escape((x.source || "").toUpperCase()+" "+x.quote)+'</blockquote>').join("")+'</div>';
  $("#detail-body").innerHTML=(row.hard_filters || []).map(x=>show(x)+(x.children || []).map(y=>show(y,fields[x.field])).join("")).join("")+
    (row.ai_project_or_tool_mentions || []).map(x=>'<div class="evidence"><h3>AI 项目或工具片段</h3><blockquote>'+escape(x.quote)+'</blockquote></div>').join("")+
    (row.reason?'<p class="subtitle">复核原因 · '+escape(row.reason)+'</p>':'')+
    (typeof dispositionControl==="function"?dispositionControl(id):"");
  $("#detail").showModal();
}
const brandLibrary={brands:null,categories:[],draft:{},editing:false,busy:false,error:"",message:""};
const brandSources={seed:"种子",llm:"AI 推断",web_search:"联网核验",manual:"人工维护"};
function brandCategoryCard() {
  const {brands,categories,draft,editing,busy,error,message}=brandLibrary;
  const names=categories.length?categories:categoryNames();
  const disabled=busy?" disabled":"";
  const custom=draft.category==="";
  const rows=(brands || []).map((item,index)=>'<tr><td>'+escape(item.brand)+'</td><td>'+escape(item.category)+
    '</td><td>'+escape(item.sub_category || "—")+'</td><td><span class="task-filter-badge">'+
    escape(brandSources[item.source] || item.source || "—")+'</span></td><td>'+escape(item.note || "—")+'</td>'+
    '<td><div class="controls"><button type="button" class="button is-small" data-brand-edit="'+index+'"'+disabled+'>编辑</button>'+
    '<button type="button" class="button is-small" data-brand-delete="'+index+'"'+disabled+'>删除</button></div></td></tr>').join("");
  return '<div class="task-card-head"><h2>品牌类目库</h2><button type="button" class="button is-small" data-brand-refresh'+disabled+'>刷新列表</button></div>'+
    '<form id="brand-category-form"><fieldset class="brand-fields"'+disabled+'>'+
      '<label>品牌名<input name="brand" required placeholder="例如 UNOVE" value="'+escape(draft.brand)+'"'+(editing?' readonly':'')+'></label>'+
      '<label>归属类目<select name="category">'+names.map(name=>'<option value="'+escape(name)+'"'+
        (draft.category===name?' selected':'')+'>'+escape(name)+'</option>').join("")+
        '<option value=""'+(custom?' selected':'')+'>自定义类目</option></select></label>'+
      '<label class="brand-custom"'+(custom?'':' hidden')+'>自定义类目<input name="custom" required'+(custom?'':' disabled')+
        ' value="'+escape(draft.custom)+'"></label>'+
      '<label>细分品类<input name="sub_category" placeholder="例如 护发" value="'+escape(draft.sub_category)+'"></label>'+
      '<label>备注<input name="note" placeholder="选填" value="'+escape(draft.note)+'"></label>'+
      '<div class="controls"><button class="button is-primary" type="submit">保存品牌</button>'+
        (editing?'<button type="button" class="button" data-brand-cancel>取消</button>':"")+'</div></fieldset></form>'+
    (error?'<p role="alert" class="danger">'+escape(error)+'</p>':
      '<p class="muted" role="status">'+escape(busy?"正在更新品牌类目库…":message || "保存后来源将标记为人工维护。")+'</p>')+
    (rows?'<div class="table-wrap"><table><thead><tr><th>品牌名</th><th>归属类目</th><th>细分品类</th><th>来源</th><th>备注</th><th>操作</th></tr></thead>'+
      '<tbody>'+rows+'</tbody></table></div>':brands?'<p class="empty">暂无品牌记录</p>':"");
}
function refreshBrandCard() {
  const card=$("#brand-category-card");
  if(card)card.innerHTML=brandCategoryCard();
}
async function updateBrandLibrary(payload,remove=false) {
  if(brandLibrary.busy)return;
  const url="/api/brand-categories";
  Object.assign(brandLibrary,{busy:true,error:"",message:""});
  refreshBrandCard();
  try {
    const response=payload?await post(remove?url+"/delete":url,payload):null;
    const result=Array.isArray(response?.brands)?response:await api(url);
    // 写接口也返回完整的最新列表，无需重复请求或重新渲染 FAQ 表单。
    if(!Array.isArray(result.brands))throw new Error("无法读取品牌列表，请刷新重试。");
    brandLibrary.brands=result.brands;
    if(result.categories)brandLibrary.categories=result.categories;
    if(payload) {
      brandLibrary.message="已"+(remove?"删除":"保存")+"品牌「"+payload.brand+"」";
      if(!remove || brandLibrary.draft.brand===payload.brand)Object.assign(brandLibrary,{draft:{},editing:false});
    }
  } catch(error) {
    brandLibrary.error=error.message;
  } finally {
    brandLibrary.busy=false;
    refreshBrandCard();
  }
}
content.addEventListener("input",event=>{
  if(event.target.form?.id==="brand-category-form")brandLibrary.draft[event.target.name]=event.target.value;
});
content.addEventListener("click",event=>{
  const button=event.target.closest(".boss-page-filters [data-clear-filter]");
  if(!button)return;
  event.preventDefault();
  const key=button.dataset.clearFilter;
  if(!key)state.bossPageFilters={};
  else delete state.bossPageFilters[key];
  if(key==="院校")delete state.bossPageFilters["只看第一学历"];
  state.bossFilterOpen=true;
  button.closest(".boss-page-filters").outerHTML=bossPageFilterEditor();
  scheduleTaskParse(true);
});
content.addEventListener("change",event=>{
  const form=event.target.form;
  if(form?.id!=="brand-category-form" || event.target.name!=="category")return;
  brandLibrary.draft.category=event.target.value;
  const input=form.elements.custom;
  input.disabled=input.parentElement.hidden=Boolean(event.target.value);
  if(!input.disabled)input.focus();
});
content.addEventListener("submit",event=>{
  if(event.target.id!=="brand-category-form")return;
  event.preventDefault();
  const data=Object.fromEntries(new FormData(event.target));
  updateBrandLibrary({brand:data.brand.trim(),category:(data.category || data.custom).trim(),
    sub_category:data.sub_category.trim(),note:data.note.trim()});
});
content.addEventListener("click",async event=>{
  const button=event.target.closest("#brand-category-card button[type=button]");
  if(!button || brandLibrary.busy)return;
  const data=button.dataset;
  if(Object.hasOwn(data,"brandRefresh"))return updateBrandLibrary();
  if(Object.hasOwn(data,"brandDelete")) {
    const {brand}=brandLibrary.brands[data.brandDelete];
    if(await confirmAction("确认删除品牌「"+brand+"」的类目记录？","删除","删除品牌"))updateBrandLibrary({brand},true);
    return;
  }
  const item=brandLibrary.brands?.[data.brandEdit];
  const names=brandLibrary.categories.length?brandLibrary.categories:categoryNames();
  const draft=item?{...item}:{};
  if(item && !names.includes(item.category)) {
    draft.custom=item.category;
    draft.category="";
  }
  Object.assign(brandLibrary,{draft,editing:Boolean(item),message:"",error:""});
  refreshBrandCard();
  $("#brand-category-form").elements[item?"category":"brand"].focus();
});
const corePages = {overview, candidates:candidatePage, tasks, catalog};
function navigate(page, updateUrl=true) {
  if(!Object.hasOwn(labels,page)) page="tasks";
  if(updateUrl && location.hash !== "#"+page) history.pushState(null,"","#"+page);
  if(page==="knowledge-faq" && state.page!==page)Object.assign(brandLibrary,{brands:null,error:""});
  state.page=page;
  state.message="";
  render();
  if(typeof workspace!=="undefined" && workspace.connection==="online" && workspace.mode!=="mock" && typeof syncJobRequirements==="function"){
    if(page==="chat"){
      const draft=workspace.newGreetingDraft||{};
      const selectedJob=workspace.published_jobs.includes(draft.job)?draft.job:"";
      if(selectedJob && !String(draft.criteria||"").trim() && !String(draft.preferences||"").trim() && !jobReqSyncing.chat){
        syncJobRequirements({target:"chat",jobName:selectedJob});
      }
    }else if(page==="tasks" && state.job){
      if(!combinedRequest() && !jobReqSyncing.tasks){
        syncJobRequirements({target:"tasks",jobId:state.job});
      }
    }
  }
}
function render() {
  const pageRenderer=corePages[state.page] || (typeof operationPages==="undefined"?null:operationPages[state.page]);
  let pageContent;
  try {
    if(!pageRenderer) throw new Error("页面模块未加载，请刷新工作台。");
    pageContent=pageRenderer();
    if(state.page==="knowledge-faq")pageContent+='<section class="task-card enter" id="brand-category-card">'+brandCategoryCard()+'</section>';
  } catch(error) {
    console.error("Workbench page:",state.page,error);
    pageContent=title(labels[state.page],"")+'<p class="danger" role="alert">'+escape(error.message)+'</p>';
  }
  $("#crumb").textContent=labels[state.page];
  document.querySelectorAll("[data-page]").forEach(button=>{
    const selected=button.dataset.page===state.page;
    button.classList.toggle("active",selected);
    if(selected) button.setAttribute("aria-current","page"); else button.removeAttribute("aria-current");
  });
  content.innerHTML=(state.message?'<p class="danger">'+escape(state.message)+'</p>':'')+
    pageContent;
  if(state.page==="catalog" && $("#catalog-results")) listCatalog();
  if(state.page==="knowledge-faq" && !brandLibrary.brands && !brandLibrary.error)updateBrandLibrary();
  if(state.page==="tasks" && state.plan)updatePlanResult();
  if(state.page==="tasks" && typeof crRefreshFoot==="function")crRefreshFoot();
}
document.addEventListener("click", event=>{
  const moreToggle=event.target.closest("[data-rail-more]");
  if(moreToggle) {
    const title=moreToggle.closest(".rail-more-title") || moreToggle;
    const items=document.getElementById(title.getAttribute("aria-controls") || "rail-more-items");
    const open=title.getAttribute("aria-expanded") === "true";
    title.setAttribute("aria-expanded", String(!open));
    if(items) items.hidden = open;
    return;
  }
  const button=event.target.closest("button");
  if(!button) return;
  const page=button.dataset.page || button.dataset.go;
  if(page) {
    // 选中侧栏里「更多工具」下的子项时，自动展开分组，避免当前页藏在折叠里
    const group=button.closest("#rail-more-items");
    if(group) {
      group.hidden=false;
      const title=document.querySelector("[data-rail-more]");
      if(title) title.setAttribute("aria-expanded","true");
    }
    navigate(page);
  }
  if(button.dataset.id) details(button.dataset.id);
  if(button.dataset.catalogTab) {
    state.catalogTab=button.dataset.catalogTab;
    state.catalogPage=0;
    render();
    document.querySelector('[data-catalog-tab="'+state.catalogTab+'"]')?.focus();
  }
  if(button.dataset.turn) {state.catalogPage+=Number(button.dataset.turn);listCatalog();}
  if(button.dataset.confirmPlan) changeSnapshot("confirm");
  if(button.dataset.editRequest) ($("#core-lines") || $("#request"))?.focus();
  if(button.dataset.replaceRequest) {
    const input=$("#request");
    const before=button.dataset.replaceRequest;
    const index=input?.value.indexOf(before) ?? -1;
    if(index>=0 && input.value.indexOf(before,index+before.length)===-1) {
      input.setRangeText(button.dataset.replacement,index,index+before.length,"select");
      state.request=input.value;
      scheduleTaskParse(true);
    }
    input?.focus();
  }
  if(button.dataset.editPlan && !state.plan?.changing && typeof beginConditionEdit==="function") {
    beginConditionEdit();
    updatePlanResult();
    $("#plan-result")?.scrollIntoView({block:"nearest"});
  }
  if(Object.hasOwn(button.dataset,"resyncTaskJd")) {
    if(state.job && typeof syncJobRequirements==="function")syncJobRequirements({target:"tasks",jobId:state.job,force:true});
    return;
  }
  if(Object.hasOwn(button.dataset,"useExample")) {
    if(Object.keys(crAllRules()).length && !confirm("填入示例会替换当前条件和自定义规则，继续吗？"))return;
    const exampleText=workspace.example_request || "本科及以上，计算机类专业，人力资源经验不超过一年";
    state.request="";
    state.conditionRules={};
    state.condNote="";
    state.pendingJd=null;
    state.coreLines=exampleText;
    state.bonusLines="";
    state.matrixCore=null;
    state.matrixBonus=null;
    if($("#request"))$("#request").value="";
    const mode=activePolicyMode();
    if(mode==="matrix") {
      ensureMatrixRows();
      const slot=document.querySelector("#requirements-slot");
      if(slot)slot.innerHTML=requirementsEditor("matrix");
      refreshMatrixMetrics("core");
      refreshMatrixMetrics("bonus");
    } else {
      document.querySelector("#requirements-slot").innerHTML=requirementsEditor(mode);
      if($("#core-lines"))$("#core-lines").value=state.coreLines;
      if($("#bonus-lines"))$("#bonus-lines").value="";
    }

    scheduleTaskParse(true);
    crRefreshFoot();
    (state.job?$(".cond-text,.matrix-text"):$("#job"))?.focus();
  }
  if(Object.hasOwn(button.dataset,"openJdImport")) {if(Object.keys(crAllRules()).length&&!confirm("导入 JD 会替换条件草稿，需重新确认认定规则。继续吗？"))return;openJdImportDialog(button.dataset.openJdImport || "tasks");return;}
  if(typeof handleEditorClick==="function")handleEditorClick(button.dataset);
});
$("#close-detail").addEventListener("click",()=>$("#detail").close());
function categoryChanged() {
  state.categoryFilterOpen=true;
  refreshCategoryFilter();
  refreshMatrixMetrics("core");
  refreshMatrixMetrics("bonus");
  scheduleTaskParse(true);
}
function addCustomCategory() {
  const draft=state.productCategories;
  const names=categoryList($("#category-custom").value);
  draft.customInput="";
  $("#category-custom").value="";
  const selected=[...new Set([...draft.categories,...names])];
  if(selected.length!==draft.categories.length) {
    draft.categories=selected;
    categoryChanged();
  } else persistTask();
  $("#category-custom").focus();
}
content.addEventListener("keydown",event=>{
  if(event.target.id==="category-custom" && event.key==="Enter" && !event.isComposing) {
    event.preventDefault();
    addCustomCategory();
  }
});
content.addEventListener("click",event=>{
  const button=event.target.closest(".category-filter-box button");
  if(!button)return;
  const draft=state.productCategories;
  const {categoryToggle:name,categoryLevel:level}=button.dataset;
  if(Object.hasOwn(button.dataset,"categoryAdd"))return addCustomCategory();
  if(name) {
    draft.categories=draft.categories.includes(name)?draft.categories.filter(item=>item!==name):[...draft.categories,name];
  } else if(level && level!==draft.level) {
    draft.level=level;
    draft.must_pass=false;
  } else return;
  categoryChanged();
  const buttons=document.querySelectorAll(".category-filter-box button");
  [...buttons].find(item=>name?item.dataset.categoryToggle===name:item.dataset.categoryLevel===level)?.focus({preventScroll:true});
});
content.addEventListener("change",event=>{
  if(event.target.id==="category-must") {
    state.productCategories.must_pass=event.target.checked;
    categoryChanged();
    $("#category-must").focus({preventScroll:true});
  }
  if(event.target.id==="category-weight") {
    if(!event.target.checkValidity())event.target.value=state.productCategories.weight;
    state.productCategories.weight=Number(event.target.value);
    refreshMatrixMetrics("core");
    refreshMatrixMetrics("bonus");
    scheduleTaskParse(true);
  }
  if(event.target.id==="report") {state.report=Number(event.target.value);render();}
  if(event.target.id==="status") {state.status=event.target.value;render();}
  if(event.target.id==="school-region"){state.schoolRegion=event.target.value;state.catalogPage=0;listCatalog();}
  if(event.target.id==="discipline") {state.discipline=event.target.value;state.catalogPage=0;listCatalog();}
});
content.addEventListener("input",event=>{
  if(event.target.id==="category-custom") {
    state.productCategories.customInput=event.target.value;
    persistTask();
  }
  if(event.target.id==="category-weight") {
    if(event.target.checkValidity()) {
      state.productCategories.weight=Number(event.target.value);
      refreshMatrixMetrics(state.productCategories.level==="hard"?"core":"bonus");
    }
    scheduleTaskParse(false);
  }
  if(event.target.id==="school-query"){state.schoolQuery=event.target.value;state.catalogPage=0;listCatalog();}
  if(event.target.id==="query"){state.query=event.target.value;state.catalogPage=0;listCatalog();}
  if(typeof syncEditor==="function")syncEditor(event);
  if(event.target.id==="request") {
    state.request=event.target.value;
    state.rewriteCount=0;
    state.rewriteNote="";
    scheduleTaskParse(!event.isComposing);
  }
});
content.addEventListener("compositionend",event=>{
  if(event.target.matches?.(".cond-text,.matrix-text"))scheduleTaskParse(true);
  if(event.target.id==="request") {
    state.request=event.target.value;
    scheduleTaskParse(true);
  }
});
content.addEventListener("change",event=>{
  if(typeof syncEditor==="function")syncEditor(event);
  if(event.target.hasAttribute("data-boss-major")) {
    const target=event.target;
    const values=[...document.querySelectorAll("[data-boss-major]:checked")].map(input=>input.value);
    if(values.length>5) {
      target.checked=false;
      $("#boss-major-selection").textContent="最多选择 5 项。已选："+values.filter(value=>value!==target.value).join("、");
      return;
    }
    if(values.length)state.bossPageFilters["专业"]=values.join(",");
    else delete state.bossPageFilters["专业"];
    $("#boss-major-count").textContent=values.length?"已选 "+values.length+" / 5":"不限";
    $("#boss-major-selection").textContent=values.join("、");
    updateBossFilterBadge();
    scheduleTaskParse(true);
  }
  const bossFilter=event.target.dataset.bossPageFilter;
  if(bossFilter) {
    const value=event.target.type==="checkbox" && !event.target.checked?"":event.target.value;
    if(value)state.bossPageFilters[bossFilter]=value;
    else delete state.bossPageFilters[bossFilter];
    if(bossFilter==="院校") {
      const row=document.querySelector(".boss-first-degree");
      const eligible=event.target.value==="公办本科";
      if(row)row.hidden=!eligible;
      const panel=document.querySelector(".boss-page-filters");
      if(panel)panel.open=true;
      state.bossFilterOpen=true;
      if(!eligible)delete state.bossPageFilters["只看第一学历"];
      const box=document.querySelector("[data-boss-first-degree]");
      if(box && !eligible)box.checked=false;
    }
    updateBossFilterBadge();
    scheduleTaskParse(event.target.reportValidity());
  }
  if(event.target.hasAttribute("data-boss-first-degree")) {
    if(event.target.checked)state.bossPageFilters["只看第一学历"]="是";
    else delete state.bossPageFilters["只看第一学历"];
    updateBossFilterBadge();
    scheduleTaskParse(true);
  }
  if(event.target.id==="job") {
    state.job=event.target.value;
    state.requirementVersion=null;
    syncCategoryJob();
    state.request="";
    state.coreLines="";
    state.bonusLines="";
    state.matrixCore=null;
    state.matrixBonus=null;
    state.conditionRules={};
    state.condNote="";
    state.pendingJd=null;
    state.jdImportNote="";
    state.jdImportError=false;
    if(typeof setJobReqSaveState==="function")setJobReqSaveState("tasks","");
    const slot=document.querySelector("#job-policy-slot");
    if(slot)slot.innerHTML=jobPolicyPanel();
    refreshCategoryFilter();
    const reqSlot=document.querySelector("#requirements-slot");
    if(reqSlot)reqSlot.innerHTML=requirementsEditor(activePolicyMode());
    crRefreshFoot();
    scheduleTaskParse(true);
    if(state.job && typeof syncJobRequirements==="function")syncJobRequirements({target:"tasks",jobId:state.job});
  }
});
let parseTimer;
const taskStorageKey="workbench-task-v1";
function loadTaskState() {
  try {return JSON.parse(sessionStorage.getItem(taskStorageKey)) || {};} catch {return {};}
}
const restoredTask=loadTaskState();
let parseVersion=Number.isSafeInteger(restoredTask.version) && restoredTask.version>=0?restoredTask.version:0;
const parseTab=/^[a-f0-9]{32}$/.test(restoredTask.tab || "")?restoredTask.tab:crypto.randomUUID().replaceAll("-","");
state.job=typeof restoredTask.job==="string"?restoredTask.job:"";
let categoryJob=state.job;
const categoryDrafts=new Map(Object.entries(restoredTask.categoryDrafts || {}));
state.productCategories=categoryDraft(restoredTask.productCategories || categoryDrafts.get(state.job));
state.categoryFilterOpen=Boolean(state.productCategories.categories.length || state.productCategories.customInput);
// 岗位管理页跳转和同步后清空岗位也会改变 state.job。
function syncCategoryJob() {
  if(categoryJob===state.job)return;
  if(categoryJob)categoryDrafts.set(categoryJob,state.productCategories);
  const record=typeof workspace!=="undefined"?workspace.job_records?.find(item=>item.job_id===state.job):null;
  const saved=categoryDrafts.get(state.job) || record?.product_categories || (record && workspace.job_requirements?.[record.job_name]?.product_categories);
  state.productCategories=categoryDraft(saved || (!categoryJob && state.productCategories));
  categoryDrafts.delete(state.job);
  state.categoryFilterOpen=Boolean(state.productCategories.categories.length || state.productCategories.customInput);
  categoryJob=state.job;
}
state.request=typeof restoredTask.request==="string"?restoredTask.request:"";
state.coreLines=typeof restoredTask.coreLines==="string"?restoredTask.coreLines:"";
state.bonusLines=typeof restoredTask.bonusLines==="string"?restoredTask.bonusLines:"";
// 兼容旧缓存：若历史隐藏域 request 有值而可见核心要求为空，自动迁入核心要求框做到所见即所得
if(state.request.trim() && !state.coreLines.trim()) {
  state.coreLines=state.request.trim();
  state.request="";
}
state.matrixCore=Array.isArray(restoredTask.matrixCore)?restoredTask.matrixCore:null;
state.matrixBonus=Array.isArray(restoredTask.matrixBonus)?restoredTask.matrixBonus:null;
// 条件级自定义认定规则：按稳定 condition_id 存草稿（随主表单保存才落盘）
state.conditionRules=restoredTask.conditionRules && typeof restoredTask.conditionRules==="object"?restoredTask.conditionRules:{};
state.previewRun=typeof restoredTask.run==="string"?restoredTask.run:"";
try{const savedAuto=sessionStorage.getItem("workbench-auto-greet");if(savedAuto!==null)state.autoGreet=savedAuto==="1";}catch{}
state.bossPageFilters=restoredTask.bossPageFilters && typeof restoredTask.bossPageFilters==="object"?restoredTask.bossPageFilters:{};
let parseController;
const planHeaders={"Content-Type":"application/json","X-Workbench":"local-ui"};
function categorySource({categories,level}=state.productCategories) {
  return categories.length?(level==="soft"?"偏好类目：":"筛选类目：")+categories.join("、"):"";
}
function combinedRequest(includeCategoryFallback=true) {
  const lines=(text,prefix)=>String(text || "").split("\n").map(item=>item.trim()).filter(Boolean)
    .map(item=>item.startsWith("偏好类目：")?item:prefix+item);
  return [state.request.trim(), ...lines(state.coreLines,""), ...lines(state.bonusLines,"优先考虑：")]
    .filter(Boolean).join("\n") || (includeCategoryFallback?categorySource():"");
}
function persistTask() {
  syncCategoryJob();
  try {sessionStorage.setItem(taskStorageKey,JSON.stringify({tab:parseTab,version:parseVersion,job:state.job,
    productCategories:state.productCategories,categoryDrafts:Object.fromEntries(categoryDrafts),
    request:state.request,coreLines:state.coreLines,bonusLines:state.bonusLines,matrixCore:state.matrixCore,matrixBonus:state.matrixBonus,
    conditionRules:crCommittedRules(),
    run:state.previewRun,snapshot:state.plan?.snapshot?.plan_id,bossPageFilters:state.bossPageFilters}));} catch {}
}
async function restoreSnapshot() {
  if(!/^[a-f0-9]{32}$/.test(restoredTask.snapshot || ""))return;
  const version=parseVersion;
  try {
    const saved=await api("/api/plans/"+restoredTask.snapshot);
    const text=combinedRequest(false);
    // 原文已有等价条件时后端不追加类目，否则快照中会多出一行勾选原文。
    if(version!==parseVersion || saved.job_id!==state.job ||
      ![combinedRequest(),[text,categorySource()].filter(Boolean).join("\n")].includes(saved.source_text))return;
    state.plan=saved;
  } catch(error) {
    if(version!==parseVersion)return;
    state.plan={error:error.message+" 可用原文重新解析。"};
    persistTask();
  }
  updatePlanResult();
}
function updatePlanResult(preserveStale=false) {
  const container=$("#plan-result");
  if(container) {
    // 常规双栏流程默认收起旧摘要面板，仅在条件编辑、解析报错或出现阻断项时显露
    const shouldShow=Boolean(state.editPlan || state.plan?.error || state.plan?.plan?.blockers?.length);
    container.hidden=!shouldShow;
    const existing=container.querySelector(".condition-summary");
    if((preserveStale || state.plan?.pending) && existing && state.job && combinedRequest().trim()) {
      existing.classList.add("is-stale");
    } else {
      container.innerHTML=planResult();
    }
  }
  if(typeof workspace!=="undefined") {
    const actionsEl=$("#task-side-actions");
    if(actionsEl) actionsEl.innerHTML=renderSideActions();
    if($("#task-steps"))$("#task-steps").innerHTML=taskSteps();
  }
}
function scheduleTaskParse(ready) {
  syncCategoryJob();
  clearTimeout(parseTimer);
  const invalidate=Boolean(state.plan);
  ++parseVersion;
  parseController?.abort();
  state.plan=null;
  state.previewRun="";
  state.editPlan=false;
  state.forceRule=false;
  if(invalidate) api("/api/plans/invalidate",{method:"POST",headers:planHeaders,
    body:JSON.stringify({tab:parseTab,generation:parseVersion})}).catch(()=>{});
  const willReparse=Boolean(ready && state.job && combinedRequest().trim());
  updatePlanResult(willReparse);
  if($("#task-run"))$("#task-run").innerHTML="";
  persistTask();
  if(willReparse) parseTimer=setTimeout(parseTask,650);
}
async function runRewrite(lines, auto) {
  const items=(lines || []).filter(Boolean);
  if(!items.length) return;
  if(auto && (state.rewriteCount || 0)>=1) return;
  state.rewriteCount=(state.rewriteCount || 0)+1;
  try {
    const data=await post("/api/rewrite",{lines:items});
    const applied=[];
    for(const item of data?.rewrites || []) {
      const original=item.original, rewritten=item.rewritten;
      if(!original || !rewritten || rewritten===original) continue;
      let hit=false;
      for(const key of ["coreLines","bonusLines","request"]) {
        if(typeof state[key]==="string" && state[key].includes(original)) {
          state[key]=state[key].replace(original,rewritten);
          hit=true;
        }
      }
      if(hit) applied.push(original+" → "+rewritten);
    }
    if(!applied.length) {
      state.rewriteNote="自动改写未生效：这些条件已经足够具体，或模型没能给出更好的写法。";
      updatePlanResult();
      return;
    }
    if($("#core-lines"))$("#core-lines").value=state.coreLines;
    if($("#bonus-lines"))$("#bonus-lines").value=state.bonusLines;
    if($("#request"))$("#request").value=state.request;
    state.rewriteNote="已自动改写 "+applied.length+" 条："+applied.join("；");
    persistTask();
    scheduleTaskParse(true);
  } catch(error) {
    state.rewriteNote="自动改写失败："+error.message;
    updatePlanResult();
  }
}
function maybeAutoRewrite(result) {
  const refs=(result?.task?.reference_conditions || []).filter(Boolean);
  if(refs.length) runRewrite(refs, true);
}
async function parseTask() {
  clearTimeout(parseTimer);
  const isMatrix=activePolicyMode()==="matrix";
  if(isMatrix)syncMatrixToLines();
  const job=state.job, request=combinedRequest(false);
  const activeRun=state.previewRun && typeof workspace!=="undefined" &&
    workspace.runs.find(run=>run.id===state.previewRun);
  if(!job || !combinedRequest() || state.plan?.pending || state.previewSubmitting ||
      ["queued","running"].includes(activeRun?.status)) return;
  if($("#plan") && !$("#plan").reportValidity())return;
  const version=++parseVersion;
  if(typeof AbortController==="function")parseController=new AbortController();
  state.editPlan=false;
  state.plan={pending:true};
  persistTask();
  updatePlanResult();
  let result;
  const bodyPayload={request,job_id:job,tab:parseTab,generation:version,boss_page_filters:state.bossPageFilters,auto_greet:state.autoGreet!==false,force_rule:state.forceRule===true,
    core_lines:String(state.coreLines||"").split("\n").map(item=>item.trim()).filter(Boolean),
    bonus_lines:String(state.bonusLines||"").split("\n").map(item=>item.trim()).filter(Boolean)};
  const {categories,level,must_pass,weight}=state.productCategories;
  if(categories.length)bodyPayload.product_categories={categories,level,must_pass:isMatrix && level==="hard" && must_pass,weight};
  if(isMatrix) {
    bodyPayload.core_weights=(state.matrixCore || []).filter(item=>String(item.text || "").trim());
    bodyPayload.bonus_weights=(state.matrixBonus || []).filter(item=>String(item.text || "").trim());
  }
  // 条件级自定义认定规则 + 稳定 condition_id 映射（与主表单保存同一份数据）
  bodyPayload.condition_rules=crCommittedRules();
  bodyPayload.condition_map=typeof crPayloadIds==="function"?crPayloadIds():{core:[],bonus:[]};
  try{result=await api("/api/plan",{method:"POST",headers:planHeaders,
    body:JSON.stringify(bodyPayload),signal:parseController?.signal});}
  catch(error){result={error:error.message};}
  if(version!==parseVersion || state.job!==job || combinedRequest(false)!==request)return;
  state.plan=result;
  const countInput=$("#preview-count-input");
  if(countInput && result.task?.max_checks!=null && document.activeElement!==countInput)
    countInput.value=String(result.task.max_checks);
  if(result.snapshot) state.previewRun="";
  maybeAutoRewrite(result);
  persistTask();
  updatePlanResult();
  if(typeof updateTaskStatus==="function")updateTaskStatus();
}
async function changeSnapshot(action, extras={}) {
  const original=state.plan;
  const snapshot=original?.snapshot;
  if(!snapshot || original.changing) return;
  original.changing=true;
  delete original.actionError;
  updatePlanResult();
  try {
    const updated=await api("/api/plans/"+snapshot.plan_id+"/"+action,{method:"POST",headers:planHeaders,
      body:JSON.stringify({task_hash:snapshot.task_hash,...extras})});
    if(state.plan!==original) return;
    state.plan=updated;
    state.editPlan=false;
    if(action==="revise")state.previewRun="";
    persistTask();
  } catch(error) {
    if(state.plan===original) original.actionError=action==="revise" && error.message==="人工修改包含不支持的条件" &&
      [...extras.hard_filters,...extras.soft_preferences].some(item=>item.field==="product_category")?
      "当前服务不支持直接修订筛选类目。仅修改独立类目时，请点击「应用类目并重新解析」。":error.message;
  } finally {
    original.changing=false;
  }
  updatePlanResult();
}
content.addEventListener("submit",event=>{
  if(event.target.id==="revise-plan"){
    event.preventDefault();
    try {
      changeSnapshot("revise",editedConditions(event.target));
    } catch(error) {
      state.plan.actionError=error instanceof SyntaxError?"高级条件格式有误，请检查后重试。":error.message;
      updatePlanResult();
    }
    return;
  }
  if(event.target.id!=="plan")return;
  event.preventDefault();
  parseTask();
});
// 统一导入弹窗的本地交互状态（当前 Tab、已选文件与回填目标页面）
const jdDialogState = {tab:"text", file:null, target:"tasks"};

// 判断当前表单是否已填写筛选条件，用于决定导入前是否弹出覆盖确认
function hasExistingCriteria() {
  const hasCoreLines=Boolean(String(state.coreLines || "").trim());
  const hasBonusLines=Boolean(String(state.bonusLines || "").trim());
  const hasMatrixCore=Array.isArray(state.matrixCore) && state.matrixCore.some(item=>String(item.text || "").trim());
  const hasMatrixBonus=Array.isArray(state.matrixBonus) && state.matrixBonus.some(item=>String(item.text || "").trim());
  return hasCoreLines || hasBonusLines || hasMatrixCore || hasMatrixBonus;
}
// 将浏览器 File 对象读取为纯 Base64 字符串
function readFileAsBase64(file) {
  return new Promise((resolve,reject)=>{
    const reader=new FileReader();
    reader.onload=()=>{
      const result=String(reader.result || "");
      const commaIndex=result.indexOf(",");
      resolve(commaIndex>=0?result.slice(commaIndex+1):result);
    };
    reader.onerror=()=>reject(new Error("读取本地文件失败，请重试"));
    reader.readAsDataURL(file);
  });
}
// 切换导入弹窗内的粘贴文本 / 上传文件 Tab
function switchJdImportTab(tab) {
  jdDialogState.tab=tab==="file"?"file":"text";
  document.querySelectorAll("[data-jd-tab]").forEach(btn=>{
    const active=btn.dataset.jdTab===jdDialogState.tab;
    btn.classList.toggle("is-active",active);
    btn.setAttribute("aria-selected",active?"true":"false");
  });
  document.querySelectorAll("[data-jd-panel]").forEach(panel=>{
    panel.hidden=panel.dataset.jdPanel!==jdDialogState.tab;
  });
  setJdDialogStatus("",false);
}
// 更新导入弹窗内的状态与错误提示
function setJdDialogStatus(message, isError) {
  const statusEl=$("#jd-dialog-status");
  if(!statusEl)return;
  statusEl.textContent=message || "";
  statusEl.classList.toggle("is-error",Boolean(isError));
  statusEl.hidden=!message;
}
// 设置弹窗内待上传的文件并刷新展示文案
// 导入完成后的自定义回填回调；为空时按 jdDialogState.target 回填内置页面
let jdImportHandler=null;
// 设置弹窗内待上传的文件并刷新展示文案
function setJdSelectedFile(file) {
  jdDialogState.file=file || null;
  const label=$("#jd-file-label");
  if(label)label.textContent=file?"已选择："+file.name:"点击选择文件，或将 JD 文件拖拽到此处";
  setJdDialogStatus("",false);
}
// 同步弹窗内提交按钮的解析中禁用态
function setJdDialogBusy(busy) {
  const submitBtn=$("#jd-import-submit");
  const cancelBtn=$("#jd-import-cancel");
  const closeBtn=$("#close-jd-import");
  if(submitBtn){submitBtn.disabled=busy;submitBtn.textContent=busy?"正在 AI 解析…":"开始 AI 解析";}
  if(cancelBtn)cancelBtn.disabled=busy;
  if(closeBtn)closeBtn.disabled=busy;
}
// 打开统一岗位 JD 导入弹窗（支持招聘任务页与新招呼自动回复页复用）
function openJdImportDialog(target="tasks") {
  const dialog=$("#jd-import-dialog");
  if(!dialog || state.jdImporting)return;
  // 兼容两种调用方式：传目标页面（"tasks"/"chat"），或传回填回调函数
  if(typeof target==="function") {
    jdImportHandler=target;
    target=jdDialogState.target;
  } else {
    jdImportHandler=null;
    jdDialogState.target=target==="chat"?"chat":"tasks";
  }
  setJdDialogStatus("",false);
  setJdDialogBusy(false);
  switchJdImportTab(jdDialogState.tab);
  if(!dialog.open)dialog.showModal();
  if(jdDialogState.tab==="text")$("#jd-paste-text")?.focus();
}
// 提交导入弹窗中的粘贴文本或已选文件给后端解析并回填表单
async function submitJdImport() {
  if(state.jdImporting)return;
  const dialog=$("#jd-import-dialog");
  const isChatTarget=jdDialogState.target==="chat" && typeof applyGreetingJdImport==="function";
  let requestBody=null;
  let sourceLabel="";
  if(jdDialogState.tab==="text") {
    const pasted=String($("#jd-paste-text")?.value || "").trim();
    if(!pasted) {
      setJdDialogStatus("请先粘贴岗位 JD 文本",true);
      $("#jd-paste-text")?.focus();
      return;
    }
    requestBody={text:pasted};
    sourceLabel="粘贴的 JD 文本";
  } else {
    const file=jdDialogState.file;
    if(!file) {
      setJdDialogStatus("请先选择或拖入岗位 JD 文件",true);
      return;
    }
    if(file.size>7_000_000) {
      setJdDialogStatus("文件体积超过 7MB，请精简后重试",true);
      return;
    }
    sourceLabel=file.name;
    requestBody={filename:file.name,content_base64:await readFileAsBase64(file)};
  }
  const existing=isChatTarget && typeof hasGreetingExistingCriteria==="function"
    ?hasGreetingExistingCriteria()
    :hasExistingCriteria();
  if(existing && typeof confirmAction==="function") {
    dialog?.close();
    const ok=await confirmAction(isChatTarget
      ? "当前已填写核心要求，导入新 JD 将覆盖核心要求与加分项，是否继续？"
      : "当前已填写筛选条件，导入新 JD 将覆盖现有核心要求与加分项，是否继续？","继续覆盖");
    if(!ok) {
      if(dialog && !dialog.open)dialog.showModal();
      return;
    }
    if(dialog && !dialog.open)dialog.showModal();
  }
  state.jdImporting=true;
  if(isChatTarget) {
    workspace.greetingJdImportNote="";
    workspace.greetingJdImportError=false;
  } else {
    state.jdImportNote="";
    state.jdImportError=false;
    if(typeof setJobReqSaveState==="function")setJobReqSaveState("tasks","");
  }
  setJdDialogBusy(true);
  setJdDialogStatus("正在调用大模型拆解核心要求与加分项，请稍候…",false);
  try {
    const data=await api("/api/jd-import",{
      method:"POST",
      headers:{"Content-Type":"application/json","X-Workbench":"local-ui"},
      body:JSON.stringify(requestBody),
    });
    const coreList=Array.isArray(data.core_requirements)?data.core_requirements:[];
    const bonusList=Array.isArray(data.bonus_items)?data.bonus_items:[];
    if(isChatTarget) {
      // 回填到「新招呼自动回复」，不触碰招聘任务页条件
      applyGreetingJdImport(coreList,bonusList,sourceLabel);
    } else {
      state.matrixCore=coreList.length
        ?coreList.map(item=>({text:String(item.text || "").trim(),must_pass:item.must_pass===true,weight:Number(item.weight) || 1}))
        :[{text:"",must_pass:false,weight:5}];
      state.matrixBonus=bonusList.length
        ?bonusList.map(item=>({text:String(item.text || "").trim(),weight:Number(item.weight) || 1}))
        :[{text:"",weight:5}];
      state.request="";
      syncMatrixToLines();
      state.conditionRules={};
      const mustCount=coreList.filter(item=>item.must_pass===true).length;
      const mustNote=mustCount>0?"（含 "+mustCount+" 条硬性必选，可按需调整）":"（默认非必须满足，可按需勾选）";
      state.jdImportNote="已从「"+sourceLabel+"」解析出 "+coreList.length+" 条核心要求、"+bonusList.length+" 条加分项"+mustNote;
      state.jdImportError=false;
    }
    if($("#jd-paste-text"))$("#jd-paste-text").value="";
    setJdSelectedFile(null);
    dialog?.close();
    if(!isChatTarget)scheduleTaskParse(true);
  } catch(error) {
    setJdDialogStatus(error.message || "岗位 JD 解析失败",true);
  } finally {
    state.jdImporting=false;
    setJdDialogBusy(false);
    render();
  }
}
// 绑定导入岗位 JD 弹窗的关闭、Tab 切换、文件选择与拖拽事件
(function bindJdImportDialog() {
  const dialog=$("#jd-import-dialog");
  if(!dialog)return;
  $("#close-jd-import")?.addEventListener("click",()=>{if(!state.jdImporting)dialog.close();});
  $("#jd-import-cancel")?.addEventListener("click",()=>{if(!state.jdImporting)dialog.close();});
  $("#jd-import-submit")?.addEventListener("click",()=>submitJdImport());
  dialog.querySelectorAll("[data-jd-tab]").forEach(btn=>{
    btn.addEventListener("click",()=>{if(!state.jdImporting)switchJdImportTab(btn.dataset.jdTab);});
  });
  $("#jd-upload-file")?.addEventListener("change",event=>{
    const file=event.target.files?.[0];
    event.target.value="";
    if(file)setJdSelectedFile(file);
  });
  const dropzone=$("#jd-dropzone");
  if(dropzone) {
    dropzone.addEventListener("dragover",event=>{event.preventDefault();dropzone.classList.add("is-dragover");});
    dropzone.addEventListener("dragleave",()=>dropzone.classList.remove("is-dragover"));
    dropzone.addEventListener("drop",event=>{
      event.preventDefault();
      dropzone.classList.remove("is-dragover");
      const file=event.dataTransfer?.files?.[0];
      if(file)setJdSelectedFile(file);
    });
  }
})();
window.addEventListener("hashchange",()=>navigate(location.hash.slice(1),false));
document.addEventListener("DOMContentLoaded",()=>{
  navigate(location.hash.slice(1),false);
  restoreSnapshot();
},{once:true});
Promise.allSettled([api("/api/reports"),api("/api/catalog")]).then(([reports,catalogData])=>{
  if(reports.status==="fulfilled") state.reports.push(...reports.value);
  else state.message=reports.reason.message;
  if(catalogData.status==="fulfilled")state.catalog=catalogData.value;
  render();
});

content.addEventListener("input",event=>{
  if(event.target.id!=="boss-major-search")return;
  const keyword=event.target.value.trim().toLowerCase();
  document.querySelectorAll(".boss-major-options label").forEach(label=>{
    label.hidden=Boolean(keyword) && !(label.textContent || "").toLowerCase().includes(keyword);
  });
  document.querySelectorAll(".boss-major-editor details").forEach(group=>{
    if(group.classList.contains("boss-major-editor"))return;
    const visible=[...group.querySelectorAll(".boss-major-options label")].some(label=>!label.hidden);
    group.hidden=!visible;
    if(keyword && visible)group.open=true;
  });
});

content.addEventListener("toggle",event=>{
  if(event.target.classList?.contains("boss-page-filters")) state.bossFilterOpen=event.target.open;
  if(event.target.classList?.contains("category-filter-box"))state.categoryFilterOpen=event.target.open;
},true);

content.addEventListener("click",async event=>{
  const button=event.target.closest("[data-save-policy]");
  if(!button)return;
  if(!state.job){state.message="请先选择岗位";render();return;}
  const mode=document.querySelector("#policy-mode")?.value || "strict_all";
  const body={job_id:state.job, decision_mode:mode,
    min_core_percent:mode==="matrix"
      ?(Number(document.querySelector("#matrix-min-core")?.value ?? 70) || 0)
      :(Number(document.querySelector("#min-core")?.value ?? 100) || 0),
    min_bonus_count:Number(document.querySelector("#min-bonus")?.value ?? 0) || 0,
    min_bonus_percent:Number(document.querySelector("#matrix-min-bonus")?.value ?? 40) || 0};
  button.disabled=true;
  try {
    await post("/api/job-policy",body);
    await refreshWorkspace(true);
    const status=document.querySelector("#policy-status");
    if(status)status.textContent="已保存，正在按新规则重新解析";
    scheduleTaskParse(true);
  } catch(error) {
    state.message=error.message;
    render();
  } finally {
    button.disabled=false;
  }
});

content.addEventListener("input",event=>{
  const matrixRow=event.target.closest?.("[data-matrix-kind]");
  if(matrixRow) {
    ensureMatrixRows();
    const kind=matrixRow.dataset.matrixKind, index=Number(matrixRow.dataset.matrixIndex);
    const list=kind==="core"?state.matrixCore:state.matrixBonus;
    const field=event.target.dataset.matrixField;
    if(list[index] && field==="text") {
      list[index].text=event.target.value;
      crRefreshFoot();
      syncMatrixToLines();
      // 文本从空变非空或清空时同步刷新总分与占比
      refreshMatrixMetrics(kind);
      persistTask();

      scheduleTaskParse(!event.isComposing);
    } else if(list[index] && field==="weight") {
      // 校验单条分值范围必须为 1~10 的整数，非法时即时提示“请输入 1-10”
      const rawText=event.target.value.trim();
      if(rawText==="") {
        event.target.setCustomValidity("请输入 1-10");
        event.target.reportValidity();
      } else {
        const parsed=Number(rawText);
        if(!Number.isInteger(parsed) || parsed<1 || parsed>10) {
          event.target.setCustomValidity("请输入 1-10");
          event.target.reportValidity();
        } else {
          event.target.setCustomValidity("");
          list[index].weight=parsed;
          refreshMatrixMetrics(kind);
          persistTask();

          scheduleTaskParse(false);
        }
      }
    }
    return;
  }
  // 普通模式：逐行条件输入
  const condRow=event.target.closest?.("[data-cond-kind]");
  if(condRow) {
    const kind=condRow.dataset.condKind, index=Number(condRow.dataset.condIndex);
    if(event.target.dataset.condField!=="text")return;
    condRows(kind)[index].text=event.target.value;
    syncMatrixToLines();
    persistTask();
    crRefreshFoot();
    scheduleTaskParse(!event.isComposing);
    return;
  }
});

content.addEventListener("change",event=>{
  const matrixRow=event.target.closest?.("[data-matrix-kind]");
  if(matrixRow && event.target.dataset.matrixField==="must_pass") {
    ensureMatrixRows();
    const index=Number(matrixRow.dataset.matrixIndex);
    if(state.matrixCore[index]) {
      const scroller=document.querySelector(".main");
      const prevTop=scroller?scroller.scrollTop:0;
      state.matrixCore[index].must_pass=Boolean(event.target.checked);
      const slot=document.querySelector("#requirements-slot");
      if(slot)slot.innerHTML=requirementsEditor("matrix");
      refreshMatrixMetrics("core");
      if(scroller)scroller.scrollTop=prevTop;
      persistTask();

      scheduleTaskParse(true);
    }
    return;
  }
  if(matrixRow && event.target.dataset.matrixField==="weight") {
    // 失焦时校验分值必须为 1~10 整数，非法则提示“请输入 1-10”并回退为原合法分值
    ensureMatrixRows();
    const kind=matrixRow.dataset.matrixKind, index=Number(matrixRow.dataset.matrixIndex);
    const list=kind==="core"?state.matrixCore:state.matrixBonus;
    if(list[index]) {
      const rawText=event.target.value.trim();
      const parsed=Number(rawText);
      if(rawText==="" || !Number.isInteger(parsed) || parsed<1 || parsed>10) {
        event.target.setCustomValidity("请输入 1-10");
        event.target.reportValidity();
        const fallback=Math.max(1,Math.min(10,Math.round(Number(list[index].weight) || 1)));
        event.target.value=String(fallback);
        list[index].weight=fallback;
        setTimeout(()=>event.target.setCustomValidity(""),0);
      } else {
        list[index].weight=parsed;
        event.target.value=String(parsed);
        event.target.setCustomValidity("");
      }
      refreshMatrixMetrics(kind);
      persistTask();

      scheduleTaskParse(false);
    }
    return;
  }
  if(event.target.name==="policy-mode-radio") {
    const select=document.querySelector("#policy-mode");
    if(select) {
      select.value=event.target.value;
      select.dispatchEvent(new Event("change",{bubbles:true}));
    }
    return;
  }
  if(event.target.id==="auto-greet") {
    state.autoGreet=Boolean(event.target.checked);
    try { sessionStorage.setItem("workbench-auto-greet",state.autoGreet?"1":"0"); } catch {}
    const note=document.querySelector("#auto-greet-note");
    if(note)note.textContent=state.autoGreet?"符合条件且证据完整时自动发送招呼":"关闭后仅筛选并查看结果，不进入打招呼步骤";
    const steps=document.querySelector("#task-steps");
    if(steps)steps.innerHTML=taskSteps();
    scheduleTaskParse(false);
    return;
  }
  if(["matrix-min-core","matrix-min-bonus","min-core","min-bonus"].includes(event.target.id)) {
    const dirty=isPolicyDirty();
    const saveBtn=document.querySelector("[data-save-policy]");
    const status=document.querySelector("#policy-status");
    if(saveBtn)saveBtn.classList.toggle("is-dirty",dirty);
    if(status){
      status.textContent=dirty?"规则已调整，请点击保存生效":"当前规则已生效";
      status.classList.toggle("is-pending",dirty);
    }
    refreshTaskSteps();
    return;
  }
  if(event.target.id!=="policy-mode")return;
  const mode=event.target.value;
  refreshCategoryFilter();
  document.querySelectorAll(".policy-card").forEach(card=>{
    const radio=card.querySelector('input[name="policy-mode-radio"]');
    const active=radio?.value===mode;
    card.classList.toggle("is-selected",active);
    if(radio && radio.checked!==active)radio.checked=active;
  });
  const dirty=isPolicyDirty();
  const saveBtn=document.querySelector("[data-save-policy]");
  const status=document.querySelector("#policy-status");
  if(saveBtn)saveBtn.classList.toggle("is-dirty",dirty);
  if(status){
    status.textContent=dirty?"规则已切换，请点击保存生效":"当前规则已生效";
    status.classList.toggle("is-pending",dirty);
  }
  refreshTaskSteps();
  const hint=document.querySelector("#policy-hint");
  if(hint)hint.textContent=policyHint(mode);
  const row=document.querySelector("#policy-weighted");
  if(row)row.hidden=mode!=="weighted";
  const matrixPanel=document.querySelector("#policy-matrix");
  if(matrixPanel)matrixPanel.hidden=mode!=="matrix";
  if(mode==="weighted") {
    const core=document.querySelector("#min-core"), bonus=document.querySelector("#min-bonus");
    if(core && Number(core.value)===100)core.value="60";
    if(bonus && Number(bonus.value)===0)bonus.value="1";
  }
  const slot=document.querySelector("#requirements-slot");
  if(slot) {
    if(mode==="matrix")ensureMatrixRows();
    else syncMatrixToLines();
    slot.innerHTML=requirementsEditor(mode);
  }
});

content.addEventListener("click",event=>{
  // 每条条件右侧「高级编辑」：打开弹窗配置该条件的认定规则
  const advBtn=event.target.closest("[data-cr-open]");
  if(advBtn) {
    const [kind,rawIdx]=advBtn.dataset.crOpen.split(":");
    const idx=Number(rawIdx);
    const text=condTextAt(kind,idx);
    const id=condIdAt(kind,idx);
    if(!id){window.alert("请先填写条件内容，再配置认定规则。");return;}
    if(!String(text||"").trim()){window.alert("请先填写条件内容，再配置认定规则。");return;}
    crOpenModal(id,text,kind);
    return;
  }
  const btn=event.target.closest("[data-cond-add],[data-matrix-add],[data-cond-del],[data-matrix-remove],[data-row-action]");
  if(btn){
    const [kind,index,action]= (btn.dataset.rowAction || btn.dataset.condDel || btn.dataset.matrixRemove || btn.dataset.condAdd || btn.dataset.matrixAdd).split(":");
    const rows=condRows(kind), i=Number(index);
    if(index===undefined) return insertConditions(kind,rows.length,[""]);
    if(action==="copy"){
      const copy={...rows[i],condition_id:crNewId()};
      const rule=crRuleFor(rows[i].condition_id);
      if(rule)crRuleSet(copy.condition_id,structuredClone(rule));
      rows.splice(i+1,0,copy);
    }else if(action){
      const j=i+(action==="up"?-1:1);
      if(!rows[j])return;
      [rows[i],rows[j]]=[rows[j],rows[i]];
    }else{
      crRuleSet(rows[i].condition_id,null);
      rows.splice(i,1);
      if(!rows.length)return insertConditions(kind,0,[""]);
    }
    refreshConditions();
    return;
  }
  if(event.target.closest("[data-rewrite-refs]")) {
    state.rewriteCount=0;
    state.rewriteNote="";
    runRewrite(state.plan?.task?.reference_conditions || [], false);
    return;
  }
  if(!event.target.closest("[data-force-rule]"))return;
  state.forceRule=true;
  parseTask();
});

function refreshConditions(){
  syncMatrixToLines();
  document.querySelector("#requirements-slot").innerHTML=requirementsEditor(activePolicyMode());
  crRefreshFoot();
  persistTask();
  scheduleTaskParse(true);
}
function insertConditions(kind,i,lines){
  const rows=condRows(kind);
  rows.splice(i,0,...lines.map(text=>({text,condition_id:crNewId(),must_pass:false,weight:1})));
  refreshConditions();
  document.querySelectorAll('[data-cond-kind="'+kind+'"] .cond-text,[data-matrix-kind="'+kind+'"] .matrix-text')[i+lines.length-1]?.focus();
}
for(const evt of ["keydown","paste"])content.addEventListener(evt,e=>{
  if(!e.target.matches?.(".cond-text,.matrix-text") || e.isComposing)return;
  const data=e.target.closest("[data-cond-id]").dataset;
  const kind=data.condKind||data.matrixKind, i=Number(data.condIndex??data.matrixIndex);
  if(evt==="keydown"){
    if(e.key!=="Enter")return;
    e.preventDefault();
    return insertConditions(kind,i+1,[""]);
  }
  const lines=e.clipboardData.getData("text/plain").split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
  if(lines.length<2)return;
  e.preventDefault();
  const input=e.target;
  condRows(kind)[i].text=input.value.slice(0,input.selectionStart)+lines.shift()+input.value.slice(input.selectionEnd);
  insertConditions(kind,i+1,lines);
});
