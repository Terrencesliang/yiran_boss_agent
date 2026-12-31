const reviewState={run:"",data:null,error:"",filters:{},request:0,detailRequest:0,detail:null,study:null,caseKey:"",sample:null,studyRequest:0};
const reviewLabels={PENDING:"待复核",IN_REVIEW:"复核中",CONFIRMED_MATCH:"人工确认符合",
  CONFIRMED_NON_MATCH:"人工确认不符合",NEED_MORE_EVIDENCE:"需要补充证据",UNRESOLVED_CONFLICT:"证据冲突尚未解决"};
Object.assign(labels,{review:"候选人",differences:"规则差异"});
Object.assign(statusText,{CONFLICT:"证据冲突"});
const reviewReasons={
  MAJOR_NOT_PROVIDED:"未取得专业证据",MAJOR_UNMAPPED:"专业无法可靠映射",MAJOR_SCOPE_UNCLEAR:"专业范围待确认",
  MAJOR_OUT_OF_SCOPE:"专业不在要求范围内",MAJOR_SOURCE_CONFLICT:"同一教育记录的专业证据冲突",
  OFFICIAL_MAJOR_FAILED:"正式专业条件未通过",OFFICIAL_HR_FAILED:"正式 HR 条件未通过",
  HR_EXPERIENCE_UNKNOWN_UPPER_BOUND:"HR 时长上界未知",HR_EXPERIENCE_MISSING_EVIDENCE:"缺少 HR 经历证据",
  HR_EXPERIENCE_BELOW_MIN:"HR 经历不足",HR_EXPERIENCE_EXCEEDS_MAX:"HR 经历超过上限",
  HR_EXPERIENCE_DATE_CONFLICT:"HR 任职日期冲突",HR_RELEVANCE_UNCERTAIN:"HR 职责或区间无法确认",
  OCR_UNRELIABLE:"OCR 可靠性不足",CAPTURE_INCOMPLETE:"采集不完整",CAPTURE_IDENTITY_MISMATCH:"详情身份核验失败",
  EVIDENCE_REFERENCE_INVALID:"引文无法核验",EVIDENCE_CONFLICT:"原文证据冲突",
  PREFERENCE_UNVERIFIED:"优先条件未提供证据",PREFERENCE_FAILED:"优先条件不符合",
};
const eligibleReviewRuns=()=>workspace.runs.filter(run=>run.action==="preview" && run.status==="completed" && run.plan_id);
const reviewOptions=(items,selected)=>items.map(([key,name])=>'<option value="'+escape(key)+'"'+
  (selected===key?' selected':'')+'>'+escape(name)+'</option>').join("");
const reviewFlatten=items=>items.flatMap(item=>[item,...reviewFlatten(item.children || [])]);
const reviewRunUrl=()=>"/api/runs/"+encodeURIComponent(reviewState.run);
const reviewDisplay=value=>value==null?"未知":Array.isArray(value)?value.join("、"):String(value);
const reviewLabelFor=code=>reviewReasons[code] || code;
const candidateLabel=row=>{
  const number=row.candidate_number ?? (reviewState.data?.rows.findIndex(item=>item.candidate_id===row.candidate_id) ?? -1)+1;
  return row.candidate_name || (number?"候选人 "+String(number).padStart(2,"0"):"候选人");
};
const educationLabels={education_level:"学历",education_mode:"学习形式",school:"学校",major:"专业",major_group:"专业类别"};
function displayedSchool(values) {
  const schools=[...new Set(values.map(value=>value.trim().replace(/^教育经历\s*[:：]?\s*/,"")).filter(Boolean))];
  const activity=/^(?:在校期间|积极完成学校内布置的作业学习|社团经历|校内活动|校园活动)/;
  const names=schools.filter(name=>!activity.test(name));
  const corroborated=names.filter(name=>!names.some(other=>other!==name && other.includes(name)) &&
    schools.some(text=>activity.test(text) && text.endsWith(name)));
  if(corroborated.length===1) {
    const name=corroborated[0];
    const nearVariant=other=>name.startsWith(other) ||
      (name.length===other.length && [...name].filter((char,index)=>char!==other[index]).length<=2);
    if(names.every(nearVariant))return name;
  }
  return names.length>1?"学校名称不一致（"+names.length+" 个提取值）":names[0];
}
function educationSummary(row) {
  if(!row.education_summary && row.official_status!=="CAPTURE_FAILED")
    return '<span class="muted">'+(row.educationSummaryFailed?"暂时无法读取教育信息":"正在读取教育信息…")+'</span>';
  const summary=row.education_summary || {};
  const value=(field,ambiguous)=>(summary[field]?.length>1?ambiguous:summary[field]?.[0]) || "";
  const major=value("major","专业未确认") || value("major_group","专业类别未确认");
  const headline=[value("education_level","学历未确认"),value("education_mode","学习形式未确认"),major].filter(Boolean).join(" · ");
  const school=displayedSchool(summary.school || []);
  if(!headline && !school)return '<span class="muted">未提取到学历或专业</span>';
  return '<div class="review-education-summary">'+[headline,school].filter(Boolean).map(text=>
    '<div title="'+escape(text)+'">'+escape(text)+'</div>').join("")+'</div>';
}
async function loadMissingEducation(data,url,request) {
  const missing=data.rows.filter(row=>!row.education_summary && row.official_status!=="CAPTURE_FAILED");
  for(let start=0;start<missing.length && request===reviewState.request;start+=6) {
    await Promise.all(missing.slice(start,start+6).map(async row=>{
      try {
        const result=await api(url+"/"+encodeURIComponent(row.candidate_id));
        const facts=result.candidate.candidate_evidence?.facts || [];
        row.education_summary=result.candidate.education_summary || Object.fromEntries(Object.keys(educationLabels).map(field=>[field,
          [...new Set(facts.filter(fact=>fact.field===field && fact.raw_value!=null).map(fact=>String(fact.raw_value)))]
        ]));
      } catch {
        row.educationSummaryFailed=true;
      }
      if(request!==reviewState.request)return;
      const cell=document.querySelector('[data-review-education="'+CSS.escape(row.candidate_id)+'"]');
      if(cell)cell.innerHTML=educationSummary(row);
    }));
  }
}
function reviewWorkspaceReady() {
  if(!["review","differences"].includes(state.page) || reviewState.run) return;
  const eligible=eligibleReviewRuns();
  let previous;
  try{previous=sessionStorage.getItem("workbench-review-run");}catch{}
  const run=eligible.find(item=>item.id===previous) || eligible[0];
  if(run) openReviewRun(run.id);
}
async function openReviewRun(id) {
  const request=++reviewState.request;
  reviewState.run=id;
  try{sessionStorage.setItem("workbench-review-run",id);}catch{}
  reviewState.data=null;
  reviewState.error="";
  render();
  if(!id)return;
  const url=reviewRunUrl()+"/candidates";
  try {
    const data=await api(url);
    if(request===reviewState.request) {
      reviewState.data=data;
      if(!data.shadow_engine) {
        delete reviewState.filters.shadow;
        delete reviewState.filters.different;
      }
    }
  } catch(error) {
    if(request===reviewState.request) reviewState.error=error.message;
  }
  if(request===reviewState.request && ["review","differences"].includes(state.page)) render();
  if(request===reviewState.request && reviewState.data)
    await loadMissingEducation(reviewState.data,url,request);
}
function selectedReviewRows() {
  const {filters,data}=reviewState;
  const filtered=(data?.rows || []).filter(row=>{
    const codes=row.reason_codes || [];
    const issue={
      major_missing: codes.includes("MAJOR_NOT_PROVIDED"),
      major_mismatch: codes.includes("MAJOR_OUT_OF_SCOPE") || codes.includes("OFFICIAL_MAJOR_FAILED"),
      hr_low: codes.includes("HR_EXPERIENCE_BELOW_MIN"),
      hr_failed: codes.includes("OFFICIAL_HR_FAILED"),
      hr_unknown: codes.includes("HR_EXPERIENCE_UNKNOWN_UPPER_BOUND"),
      conflict: row.shadow?.status==="CONFLICT" || codes.includes("EVIDENCE_CONFLICT"),
      capture_failed: row.official_status==="CAPTURE_FAILED",
    };
    const query=(filters.query || "").trim().toLowerCase();
    return (!query || [candidateLabel(row),row.candidate_id].some(value=>value.toLowerCase().includes(query))) &&
      (!filters.official || row.official_status===filters.official) &&
      (!filters.shadow || (row.shadow?.status || "unavailable")===filters.shadow) &&
      (!filters.different || (filters.different==="yes" ? row.different : row.shadow && !row.different)) &&
      (!filters.issue || issue[filters.issue]) &&
      (!filters.review || (filters.review==="pending" ? !["CONFIRMED_MATCH","CONFIRMED_NON_MATCH"].includes(row.review_status)
        : ["CONFIRMED_MATCH","CONFIRMED_NON_MATCH"].includes(row.review_status)));
  });
  if(filters.sort==="id")return filtered.sort((a,b)=>candidateLabel(a).localeCompare(candidateLabel(b),"zh-CN",{numeric:true}));
  if(!filters.sort)return filtered.sort((a,b)=>(b.match_percent ?? -1)-(a.match_percent ?? -1) ||
    candidateLabel(a).localeCompare(candidateLabel(b),"zh-CN",{numeric:true}));
  if(filters.sort==="score")return filtered.sort((a,b)=>(b.official_score ?? -Infinity)-(a.official_score ?? -Infinity));
  return filtered;
}
const conditionNames={education_mode:"是否全日制",hr_experience_months:"人力资源工作时长",
  major_group:"专业",OR:"任选一项的条件",AND:"组合条件"};
const captureDetailHints={
  card_out_of_viewport:"卡片未滚入可视区，未完成简历采集",
  card_occluded:"卡片被页面浮层遮挡，未完成简历采集",
  card_click_point_overlaps_action:"卡片点击区与操作按钮重叠，未完成简历采集",
  not_found:"列表卡片已变化或未找到，未完成简历采集",
  candidate_card_changed:"滚动后卡片身份变化，未完成简历采集",
  detail_open_timeout:"点击卡片后简历弹窗超时未打开",
  detail_identity_unverified:"简历弹窗身份核验未通过",
  detail_identity_mismatch_or_unverified:"简历弹窗身份核验未通过",
  detail_loading:"简历详情加载超时",
  detail_not_ready:"简历详情加载超时",
  detail_not_ready_or_identity_unverified:"简历详情未就绪或身份核验未通过",
  detail_missing:"未读取到简历详情内容",
  detail_changed_during_ocr:"简历识别期间弹窗已切换或关闭",
  repeated_detail_content_identity_unverified:"简历内容与上一位重复，为防串人已跳过",
  resume_evidence_missing:"简历内容为空或未识别出有效文本",
  card_open_failed_or_identity_mismatch:"卡片打开失败或身份不一致",
  binding_failed:"简历弹窗防串人绑定失败",
};
const genericShortReasonPattern=/^(?:(?:招聘条件|任选一项(?:的条件)?|组合条件|岗位(?:相关)?要求|条件|该项)?(?:不符合(?:要求)?|不满足(?:要求)?|未满足(?:要求)?|不匹配|不通过)|(?:未提供|缺少)(?:招聘条件|任选一项(?:的条件)?|组合条件|相关)?(?:的)?证据|证据不足|待核实|待人工核实|待人工确认)$/;
const topicFallbackNames={
  education_level:"学历",education_mode:"全日制",major:"专业",major_group:"专业",school:"院校",
  graduation_year:"毕业届别",education_start_year:"入学年份",graduate_status:"应届身份",
  hr_experience_months:"人力资源年限",hands_on_tools:"实操工具",product_category:"类目经验",
  age:"年龄",expected_salary:"期望薪资",
  industry_experience:"行业经验",tools:"工具",skills:"技能",certificates:"证书",
  project_experience:"项目经历",project_outcomes:"项目成果",custom_ability:"岗位能力",
  job_related_requirement:"岗位条件",job_related_preference:"加分项",resume_keywords:"关键词",
};
function rawExpectedText(item) {
  const value=item?.expected;
  if(value==null) return "";
  return (Array.isArray(value)?value:[value]).map(cleanValue).filter(Boolean).join("、");
}
function validShortReason(item) {
  if(!item || typeof item.short_reason!=="string") return "";
  const cleaned=item.short_reason.replace(/\s+/g," ").trim().replace(/[，,。.;；:：!！]+$/,"");
  if(!cleaned || cleaned.length>20 || genericShortReasonPattern.test(cleaned)) return "";
  const expected=rawExpectedText(item).replace(/\s+/g,"");
  if(expected.length>=10 && cleaned.replace(/\s+/g,"").includes(expected)) return "";
  return cleaned;
}
function cleanTopicFragment(text) {
  let value=String(text || "").replace(/\s+/g," ").trim().replace(/^[·•\-*\d.、:：()（）\s]+/,"");
  const categoryAfterEtc=value.match(/等([A-Za-z0-9\u4e00-\u9fff]{2,6})(?:提效|操作|使用|应用|优先)?$/);
  if(categoryAfterEtc) return categoryAfterEtc[1];
  const leading=/^(?:需|需要|要求|必须|优先|至少|拥有|具备|具有|持有|有|熟悉|熟练使用|熟练掌握|熟练运用|熟练操作|熟练|精通|掌握|了解|懂|会用|会|能够操作|能够完成|能够|能操作|能完成|能独立|能|独立负责|负责|从事过|从事|针对|对|一定|良好|较强|丰富|相关|实际|实战|超过|不少于|满|[0-9一二两三四五六七八九十]+(?:[-–—~～至到][0-9一二两三四五六七八九十]+)?年(?:以上)?|的|等)+/;
  const trailing=/(?:相关工作经验|相关工作经历|相关实习经验|相关实习经历|相关项目经验|相关项目经历|工作经验|工作经历|实习经验|实习经历|项目经验|项目经历|实操经验|操作经验|使用经验|相关经验|相关经历|实践经验|实战经验|应用经验|有理解|有兴趣|理解|兴趣|经验|经历|背景|能力|技能|素质|意识|要求|优先|提效|相关)+$/;
  value=value.replace(leading,"").replace(trailing,"").trim();
  return value.replace(/[，,。.;；:：()（）]+$/,"").trim();
}
// 将自由文本或工具要求提炼为精简核心主题，避免照抄整句要求点
function condenseRequirementTopic(rawText, baseField) {
  const raw=String(rawText || "").replace(/\s+/g," ").trim();
  const fallback=topicFallbackNames[baseField] || "岗位条件";
  if(!raw) return fallback;
  if(/计算机.*双一流|双一流.*计算机/.test(raw)) return "专业与院校";
  if(/全日制/.test(raw) && /本科|大专|硕士|博士|学历/.test(raw)) return "全日制学历";
  if(/自动化|RPA|工作流|workflow|影刀|n8n|dify|coze|扣子/i.test(raw))
    return /AI|人工智能|智能体|Agent/i.test(raw)?"AI自动化":"自动化";
  if(/AI工具|AIGC/i.test(raw)) return "AI工具";
  if(/ERP|金蝶|吉客云|旺店通|聚水潭|SAP/i.test(raw)) return "ERP系统";
  if(/Excel|PPT|SQL|BI|Python|Tableau/i.test(raw) && /数据|分析|报表/.test(raw)) return "数据分析工具";
  if(/数据分析|数据监控|报表分析/.test(raw)) return "数据分析";
  if(/订单|对账|开票|回款/.test(raw)) return "订单对账";
  if(/直通车|万相台|淘宝客|千川|钻展|推广工具/.test(raw)) return "推广工具";
  if(/GMV|利润目标|投放预算|ROI/i.test(raw)) return "GMV与投放目标";
  if(/分销/.test(raw)) {
    if(/美妆|个护|护肤/.test(raw)) return "美妆分销";
    if(/规则/.test(raw)) return "平台分销规则";
    if(/渠道拓展|分销商/.test(raw)) return "渠道拓展";
    return "电商分销";
  }
  const parts=raw.length>8?raw.split(/[或、，,/与及]+/).map(cleanTopicFragment).filter(Boolean):[cleanTopicFragment(raw)];
  const unique=[...new Set(parts)].filter(part=>part.length>=2);
  const compactRaw=raw.replace(/\s+/g,"");
  let topic="";
  if(unique.length>=2 && (unique[0]+"/"+unique[1]).length<=9) {
    topic=unique[0]+"/"+unique[1];
  } else if(unique.length) {
    topic=unique[0];
  }
  if(!topic || topic.length>9 || (compactRaw.length>=10 && topic.replace(/\s+/g,"")===compactRaw)) {
    const shortened=topic.replace(/（[^）]*）|\([^)]*\)/g,"").trim();
    if(shortened.length>=2 && shortened.length<=8 && shortened!==compactRaw) return shortened;
    return fallback;
  }
  return topic;
}
function shortTopicForItem(item) {
  const rawField=String(item?.field || "");
  const [base,...parts]=rawField.split(":");
  if(base==="experience_months") {
    const rawDetail=(parts.at(-1) || "").replace(/(?:相关)?(?:工作|运营|岗位)?(?:经验|经历)$/,"").trim();
    const detail=rawDetail.length>8?rawDetail.slice(0,8):rawDetail;
    return (detail || "工作")+"年限";
  }
  if(base==="product_category") {
    const labels=(Array.isArray(item.expected)?item.expected:[item.expected]).map(cleanValue).filter(Boolean);
    const joined=labels.slice(0,2).join("/");
    return labels.length && labels.length<=2 && joined.length<=6?joined+"类目":"类目经验";
  }
  if(["hands_on_tools","job_related_requirement","job_related_preference","resume_keywords","industry_experience",
      "tools","skills","certificates","project_experience","project_outcomes","custom_ability"].includes(base))
    return condenseRequirementTopic(rawExpectedText(item),base);
  return topicFallbackNames[base] || fields[base] || "岗位条件";
}
// 对高频自由文本约束返回自然短语，避免机械拼接导致双重否定或语义生硬
function formatSpecialFreeTextReason(raw, status, detail) {
  if(!raw) return "";
  if(/^非实习生$/.test(raw)) {
    if(status==="FAIL") return "目前为实习生";
    return status==="PARTIAL"?"实习生身份部分符合":"是否实习生待核实";
  }
  const cohort=raw.match(/(\d{4}(?:[-–—~～]\d{4})?届)/);
  if(cohort) {
    if(status==="FAIL") return "非"+cohort[1];
    return status==="PARTIAL"?cohort[1]+"部分符合":cohort[1]+"待核实";
  }
  if(/计算机.*双一流|双一流.*计算机/.test(raw)) {
    if(status==="FAIL") return "非计算机类且非双一流";
    return status==="PARTIAL"?"专业或院校部分符合":"专业与院校待核实";
  }
  if(/全日制/.test(raw) && /本科|大专|硕士|博士/.test(raw)) {
    const degree=raw.match(/本科|大专|硕士|博士/)[0];
    if(status==="FAIL") return /非全日制|自考|函授|成人|网络教育|开放大学/.test(detail)?"非全日制学历":"未达全日制"+degree;
    return status==="PARTIAL"?"全日制"+degree+"部分符合":"未注明全日制"+degree;
  }
  if(/^接受无经验$/.test(raw) && status==="UNKNOWN") return "经验要求待核实";
  return "";
}
function formatLeafReason(item, row) {
  const aiShort=validShortReason(item);
  if(aiShort) return aiShort;
  const rawField=String(item.field || "");
  const [base]=rawField.split(":");
  const status=item.status;
  const detail=String(item.reason || "");
  if(base==="education_level") {
    const level=expectedLabels[cleanValue(item.expected)] || "";
    if(status==="FAIL") return level?"未达"+level+"学历":"学历不符";
    return status==="PARTIAL"?"学历部分符合":"学历待核实";
  }
  if(base==="education_mode") {
    if(status==="FAIL") return "非全日制学历";
    return status==="PARTIAL"?"全日制部分符合":"未注明是否全日制";
  }
  if(base==="major" || base==="major_group") {
    if(status==="FAIL") {
      const exp=rawExpectedText(item);
      if(exp && exp.length<=5 && !/[、，,/]/.test(exp)) return "非"+exp+"专业";
      return "专业不符";
    }
    if(status==="PARTIAL") return "专业部分符合";
    return row.reason_codes?.includes("MAJOR_NOT_PROVIDED")?"未取得专业证据":"专业待核实";
  }
  if(base==="school") {
    if(status==="FAIL") return String(item.expected || "").includes("双一流")?"非双一流院校":"院校不符";
    return status==="PARTIAL"?"院校部分符合":"院校待核实";
  }
  if(base==="hr_experience_months") {
    if(status==="FAIL") return /不足|低于|少于/.test(detail)?"人力资源年限不足":/超过|高于|上限/.test(detail)?"人力资源年限超限":"人力资源年限不符";
    if(status==="PARTIAL") return "人力资源年限部分符合";
    return row.hr_review_hint || "人力资源年限待核实";
  }
  const topic=shortTopicForItem(item);
  if(base==="experience_months") {
    if(status==="FAIL") return /不足|低于|少于/.test(detail)?topic+"不足":/超过|高于|上限/.test(detail)?topic+"超限":topic+"不符";
    return status==="PARTIAL"?topic+"部分符合":topic+"待核实";
  }
  if(base==="product_category") {
    const cleanCat=topic.replace(/经验$/,"");
    if(status==="FAIL") return "缺少"+cleanCat+"经验";
    if(status==="PARTIAL") return topic+"部分符合";
    return /未提及|未写明|未体现|未找到|无.*提及|缺少/.test(detail)?"未提及"+topic:topic+"待核实";
  }
  const special=formatSpecialFreeTextReason(rawExpectedText(item),status,detail);
  if(special) return special;
  const cleanTopic=topic.replace(/要求$/,"") || "岗位条件";
  if(status==="FAIL") {
    if(/不足|低于|少于/.test(detail) && /年限|个月|年/.test(detail))
      return cleanTopic.replace(/经验|经历$/,"")+"年限不足";
    if(cleanTopic==="岗位条件" || cleanTopic==="加分项") return cleanTopic+"不符";
    if(/仅体现|仅涉及|仅具备|不符合|不符|无关|并非/.test(detail) && !/无.*经验/.test(detail))
      return cleanTopic+"不符";
    return /经验|经历|背景|能力|技能$/.test(cleanTopic)?"缺少"+cleanTopic:"缺少"+cleanTopic+"经验";
  }
  if(status==="PARTIAL") return cleanTopic+"部分满足";
  if(/模型引用的文字未能|未能在对应的简历原文中定位|未取得有效|冲突/.test(detail)) return cleanTopic+"待核实";
  if(/未提及|未写明|未体现|未找到|无.*提及|缺少/.test(detail)) return "未提及"+cleanTopic;
  return cleanTopic+"待核实";
}
function formatOrReasons(item, row) {
  const aiShort=validShortReason(item);
  if(aiShort) return [aiShort];
  const children=item.children || [];
  if(children.length && children.every(child=>["major","major_group"].includes(child.field))) {
    if(item.status==="FAIL") return ["专业不符"];
    if(item.status==="PARTIAL") return ["专业部分符合"];
    return [row.reason_codes?.includes("MAJOR_NOT_PROVIDED")?"未取得专业证据":"专业待核实"];
  }
  const nonPass=children.filter(child=>child.status!=="PASS");
  const majorMissing=item.status==="UNKNOWN" && row.reason_codes?.includes("MAJOR_NOT_PROVIDED") &&
    nonPass.some(child=>["major","major_group"].includes(child.field) && child.status==="UNKNOWN");
  if(majorMissing) {
    const failedSchool=nonPass.find(child=>child.field==="school" && child.status==="FAIL");
    return failedSchool?["未取得专业证据",formatLeafReason(failedSchool,row)]:["未取得专业证据"];
  }
  if(item.status==="FAIL") {
    const majorChild=nonPass.find(child=>["major","major_group"].includes(child.field));
    const schoolChild=nonPass.find(child=>child.field==="school");
    if(majorChild && schoolChild && String(schoolChild.expected || "").includes("双一流")) {
      const majorExp=rawExpectedText(majorChild);
      if(majorExp && majorExp.length<=5 && !/[、，,/]/.test(majorExp))
        return ["非"+majorExp+"且非双一流"];
    }
  }
  const topics=[...new Set((nonPass.length?nonPass:children).map(child=>
    child.field==="OR" || child.field==="AND" ? "" : shortTopicForItem(child)
  ).filter(Boolean))];
  if(item.status==="FAIL") {
    if(topics.length===1) return [topics[0]+"不符"];
    if(topics.length>=2 && (topics[0]+"和"+topics[1]).length<=10) return [topics[0]+"和"+topics[1]+"均不符"];
    return [(topics[0] || "核心条件")+"等均不符"];
  }
  const label=topics.length===1?topics[0]:
    topics.length>=2 && (topics[0]+"和"+topics[1]).length<=10?topics[0]+"和"+topics[1]:
    topics.length?topics[0]+"等":"核心条件";
  if(item.status==="PARTIAL") return [label+"部分满足"];
  return [label+"待核实"];
}
function screeningReasons(row) {
  if(row.official_status==="CAPTURE_FAILED") {
    if(row.capture_reason==="candidate_id_required") return ["未能确认候选人身份，未完成简历采集"];
    const detailHint=captureDetailHints[row.capture_detail_reason] || captureDetailHints[row.capture_reason];
    if(detailHint) return [detailHint];
    return ["未能完成简历采集"];
  }
  const reasons=[];
  if(row.official_status==="UNKNOWN" && row.review_reason==="capture_incomplete")
    reasons.push("简历采集不完整");
  if(row.official_status==="UNKNOWN" && row.review_reason==="hard_condition_citation_unverified")
    reasons.push("筛选依据缺少可核对的简历原文");
  const buckets={FAIL:[],PARTIAL:[],UNKNOWN:[]};
  function collectConditions(items) {
    for(const item of items) {
      if(item.status==="PASS") continue;
      if(item.field==="AND" && item.children?.length) {
        collectConditions(item.children);
        continue;
      }
      const bucket=buckets[item.status];
      if(!bucket) continue;
      if(item.field==="OR" && item.children?.length) bucket.push(...formatOrReasons(item,row));
      else bucket.push(formatLeafReason(item,row));
    }
  }
  collectConditions(row.official_criteria || []);
  if(row.official_status==="FAIL") {
    reasons.push(...buckets.FAIL,...(row.must_pass_failed || !buckets.FAIL.length?buckets.PARTIAL:[]));
  } else if(row.official_status==="PARTIAL") {
    reasons.push(...buckets.FAIL,...buckets.PARTIAL);
  } else if(row.official_status==="UNKNOWN") {
    reasons.push(...buckets.FAIL,...buckets.PARTIAL,...buckets.UNKNOWN);
  }
  if(row.strict_all_conditions && row.hard_filter_status==="PASS" && row.official_status!=="PASS")
    reasons.push("硬性要求已满足，历史口径将未命中的优先条件计为未通过");
  if(!reasons.length && row.official_status==="UNKNOWN") reasons.push("报告未记录具体原因，请查看简历依据");
  return [...new Set(reasons)];
}
// 统计展平后的核心条件总数、通过数与明确不满足（FAIL）数
function screeningCriterionStats(row) {
  let total=0, passed=0, failed=0;
  function walk(items) {
    for(const item of items) {
      if(item.field==="AND" && item.children?.length) {
        walk(item.children);
        continue;
      }
      total+=1;
      if(item.status==="PASS") passed+=1;
      else if(item.status==="FAIL") failed+=1;
    }
  }
  walk(row?.official_criteria || []);
  return {total,passed,failed};
}
// 全部条件不满足或存在 >= 2 条明确不满足时，列表和顶部摘要统一收口为「不匹配」
function shouldCollapseMismatch(row) {
  if(!row || row.official_status==="PASS" || row.official_status==="CAPTURE_FAILED") return false;
  const stats=screeningCriterionStats(row);
  if(stats.failed>=2) return true;
  if(row.official_status==="FAIL") {
    if(Number.isFinite(row.total_conditions) && row.total_conditions>0 && row.matched_conditions===0) return true;
    if(stats.total>0 && stats.passed===0) return true;
  }
  return false;
}
function summaryScreeningReasons(row) {
  if(shouldCollapseMismatch(row)) return ["不匹配"];
  return screeningReasons(row);
}
// 将多条原因逐行渲染，避免用分号挤成单行影响阅读
function renderReasonLines(reasons, {fallback="—", maxItems=0}={}) {
  if(!reasons.length) return '<span class="review-reason-empty">'+escape(fallback)+'</span>';
  const visible=maxItems>0 && reasons.length>maxItems?reasons.slice(0,maxItems):reasons;
  const multi=reasons.length>1;
  const more=maxItems>0 && reasons.length>maxItems?
    '<div class="review-reason-more">另有 '+(reasons.length-maxItems)+' 项</div>':"";
  return '<div class="review-reason-list'+(multi?' is-multi':'')+'">'+
    visible.map(text=>'<div class="review-reason-item">'+escape(text)+'</div>').join("")+more+'</div>';
}
function pendingSummary(rows) {
  const counts=new Map();
  for(const row of rows) {
    if(row.official_status!=="UNKNOWN") continue;
    for(const reason of screeningReasons(row)) counts.set(reason,(counts.get(reason) || 0)+1);
  }
  if(!counts.size) return "";
  const common=[...counts].sort((a,b)=>b[1]-a[1]).slice(0,3);
  return '<details class="review-why"><summary>待核实的常见原因（同一人可能有多项）</summary>'+
    '<p class="muted">'+common.map(([reason,count])=>escape(reason)+"（"+count+" 人）").join(" · ")+'</p></details>';
}
function reviewTable(rows, differences) {
  const columns=differences?["候选人","正式资格","影子资格","差异","原因","人工复核"]:
    ["候选人","学历 / 专业","匹配度","结论","主要原因","人工复核"];
  if(!rows.length) return '<p class="empty">'+(differences?"此运行没有待验证的引擎差异。":"没有符合筛选条件的记录。")+'</p>';
  return '<div class="table-wrap"><table class="review-table"><thead><tr>'+columns.map(name=>'<th>'+name+'</th>').join("")+
    '</tr></thead><tbody>'+rows.map(row=>{
      const shadow=row.shadow?.status;
      const cells=['<button data-review-candidate="'+escape(row.candidate_id)+'" title="'+escape(row.candidate_id)+'">'+escape(candidateLabel(row))+'</button>'];
      if(!differences) cells.push(educationSummary(row));
      if(!differences) cells.push(matchCell(row));
      cells.push(pill(row.official_status));
      if(differences) cells.push(shadow?pill(shadow):"未运行",
        row.different?(row.compatibility_different?"待验证 · 资格差异":"待验证 · 状态语义"):(shadow?"一致":"—"));
      const reasons=differences?(row.reason_codes || []).filter(code=>Object.hasOwn(reviewReasons,code)).map(reviewLabelFor):
        summaryScreeningReasons(row);
      const reasonsTitle=reasons.join("\n");
      cells.push(renderReasonLines(reasons,{fallback:row.official_status==="PASS"?"全部条件符合":"—",maxItems:3}),
        '<span class="review-state">'+escape(reviewLabels[row.review_status])+'</span>');
      return '<tr data-row-candidate="'+escape(row.candidate_id)+'">'+cells.map((value,index)=>'<td'+
        (!differences && index===1?' data-review-education="'+escape(row.candidate_id)+'"':'')+
        (index===4?' class="review-reasons"'+(reasonsTitle?' title="'+escape(reasonsTitle)+'"':''):'')+'>'+value+'</td>').join("")+'</tr>';
    }).join("")+'</tbody></table></div>';
}
function matchPercent(row,compact) {
  if(!Number.isFinite(row.match_percent))return compact?"—":"";
  const percent=Math.round(row.match_percent);
  const detail=Number.isFinite(row.matched_conditions)&&Number.isFinite(row.total_conditions)?
    '<span class="match-detail">'+row.matched_conditions+" / "+row.total_conditions+'</span>':"";
  return '<span class="match-percent'+(percent>=100?" is-full":"")+'">'+
    (compact?"":"匹配度 ")+percent+'%'+detail+'</span>';
}
function matchCell(row) {
  if(!Number.isFinite(row.match_percent))return '<span class="muted">—</span>';
  const percent=Math.round(row.match_percent);
  return '<div class="match-cell"><span class="match-percent'+(percent>=100?" is-full":"")+'">'+percent+'%</span>'+
    (Number.isFinite(row.matched_conditions)?'<small class="match-detail">'+row.matched_conditions+' / '+row.total_conditions+'</small>':'')+
    '<progress class="mini-progress" max="100" value="'+percent+'" aria-label="匹配度 '+percent+'%"></progress></div>';
}
function reviewPage(differences=false) {
  const data=reviewState.data;
  const runs=eligibleReviewRuns();
  const picker='<label class="run-picker"><span>筛选批次</span><select id="review-run">'+reviewOptions(
    [["","选择运行"],...runs.map(run=>[run.id,run.job+" · "+run.id])],reviewState.run)+'</select></label>';
  const study=differences && workspace.review_study_enabled?'<button class="button" data-study-open>打开合成盲标</button>':'';
  const header='<div class="page-head"><div><h1>'+escape(differences?"规则差异":"候选人")+'</h1><p class="muted">'+
    escape(differences?"逐项核对新旧规则差异。影子结果为辅助分析。":"查看本次筛选结果、原文依据和人工复核记录。")+'</p></div>'+
    '<div class="page-actions">'+picker+study+
    (!differences && data?.shadow_engine?'<button class="button" data-go="differences">查看规则差异</button>':'')+'</div></div>';
  if(!data) return header+'<section class="panel"><p class="empty">'+
    escape(reviewState.error || (reviewState.run?"正在读取运行报告…":"请选择已完成的确认快照运行。"))+'</p></section>'+studyPanel();
  const stats=[["符合",data.summary.PASS,"pass"],["不符合",data.summary.FAIL,"fail"],
    [statusText.UNKNOWN,data.summary.UNKNOWN,"unknown"],["采集失败",data.summary.CAPTURE_FAILED,""],
    ["已复核",(data.reviewed_count ?? 0)+" / "+(data.checked ?? 0),""]];
  if(differences) stats.unshift(["新旧差异",data.different_count,""]);
  const statusOptions=["PASS","PARTIAL","FAIL","UNKNOWN","CAPTURE_FAILED"].map(key=>[key,statusText[key]]);
  if(data.summary.PARTIAL)stats.splice(1,0,["部分符合",data.summary.PARTIAL,""]);
  const filter=(field,label,options)=>'<label>'+label+' <select data-review-filter="'+field+'">'+
    reviewOptions([["","全部"],...options],reviewState.filters[field])+'</select></label>';
  const filters=differences?"":'<div class="review-filters">'+
    '<label>搜索候选人 <input id="review-search" type="search" placeholder="输入姓名或候选人编号" value="'+escape(reviewState.filters.query || "")+'"></label>'+
    filter("official","结论",statusOptions)+
    filter("review","复核状态",[["pending","尚未完成"],["completed","已完成"]])+
    '</div><details class="review-advanced"><summary>更多筛选</summary><div class="review-filters">'+
    filter("sort","排序",[["id","按姓名或编号"],["score","偏好评分从高到低"]])+
    filter("issue","证据问题",[["major_missing","专业缺失"],["major_mismatch","专业不匹配"],["hr_low","人力资源经历不足"],
      ["hr_failed","人力资源经历不符合"],["hr_unknown","人力资源工作时长不明"],["conflict","证据冲突"],["capture_failed","采集失败"]])+
    (data.shadow_engine?filter("shadow","影子资格",[...statusOptions,["CONFLICT","证据冲突"],["unavailable","未运行"]])+
      filter("different","引擎差异",[["yes","有差异"],["no","一致"]]):"")+'</div></details>';
  const metadata=entries=>'<dl class="review-meta">'+entries.map(([key,value])=>'<div><dt>'+key+'</dt><dd>'+escape(value)+'</dd></div>').join("")+'</dl>';
  return header+'<section class="panel"><div class="panel-top"><h2>本次筛选</h2></div>'+
    metadata([["招聘岗位",data.job],["筛选时间",productDate(data.screened_at)],
    ["检查人数",data.checked],["人工复核",(data.reviewed_count ?? 0)+" / "+(data.checked ?? 0)]])+
    (data.strict_all_conditions?'<p class="review-legacy-note">这是历史批次，按当时的 100% 匹配口径记录。新批次以硬性要求判定，优先条件用于排序。</p>':'')+
    '<details class="review-advanced"><summary>高级详情</summary>'+metadata([["正式引擎",data.official_engine],
      ["辅助分析版本",data.shadow_engine || "未运行"],["确认记录",data.snapshot.plan_id],["任务哈希",data.snapshot.task_hash]])+
    '</details></section><div class="stats">'+stats.map(([key,value,tone])=>'<div class="stat '+tone+'"><span>'+key+
      '</span><strong>'+escape(value ?? 0)+'</strong></div>').join("")+'</div><section class="panel">'+
    (differences?"":pendingSummary(data.rows))+filters+
    '<div id="review-table-results">'+reviewTable(differences?data.rows.filter(row=>row.different):selectedReviewRows(),differences)+
    '</div></section>'+studyPanel();
}

function refLinks(ids, evidence) {
  return (ids || []).map(id=>evidence[id]?'<button type="button" class="button citation" data-review-ref="'+escape(id)+'" data-source="'+escape(evidence[id].source_type)+'">'+
    (evidence[id].source_type==="OCR"?"查看图片识别原文":"查看页面原文")+'</button>':'<span>暂未取得可核验的原文证据</span>').join(" ");
}
function evidenceCards(evidence,batch) {
  const items=Object.entries(evidence);
  return items.length?'<div class="review-citations">'+items.map(([id,ref])=>
    '<article class="evidence" id="review-ref-'+escape(id)+'" tabindex="-1"><h3>'+escape(ref.source_type)+
    '</h3><small>'+escape([ref.source_id,batch,ref.quality,Number.isInteger(ref.start)?'偏移 '+ref.start+'–'+ref.end:null].filter(Boolean).join(" · "))+
    '</small>'+(ref.quote?'<blockquote>'+escape(ref.quote)+'</blockquote>':'<p>证据不可用</p>')+'</article>').join("")+'</div>':
    '<p class="subtitle">暂未取得可核验的原文证据</p>';
}
function reviewCriteria(items,evidence) {
  return items.map(item=>{
    const caption=escape(fields[item.field] || item.field);
    const links=refLinks(item.evidence_ids,evidence);
    const details='<p>预期 '+escape(reviewDisplay(item.expected))+'</p>'+
      (item.requirement?'<blockquote>'+escape(item.requirement)+'</blockquote>':'')+
      '<p>'+escape(item.reason || "").replace(/\n/g,"<br>")+'</p>'+
      ((item.observed!=null || item.reason_codes?.length)?'<details><summary>高级判定详情</summary><small>'+
      escape([...(item.reason_codes || []),item.rule_version].filter(Boolean).join(" · "))+'</small>'+
      (item.observed!=null?'<pre class="response">'+escape(JSON.stringify(item.observed,null,2))+'</pre>':'')+'</details>':'')+
      (links?'<p>'+links+'</p>':'<p class="subtitle">暂未取得可核验的原文证据</p>');
    if(item.children?.length) return '<details class="evidence"><summary>'+caption+' '+pill(item.status)+'</summary>'+
      details+reviewCriteria(item.children,evidence)+'</details>';
    return '<div class="evidence"><h3>'+caption+' '+pill(item.status)+'</h3>'+details+'</div>';
  }).join("") || '<p class="subtitle">没有可用的逐项判定。</p>';
}
const educationFields={...educationLabels,degree:"学位",education_start_year:"入学年份",graduation_year:"毕业年份"};
const educationStatus={confirmed:"已确认",pending:"待确认",missing:"未提取",conflict:"证据冲突"};
const educationReasons={capture_incomplete:"采集不完整",parse_failed:"模型解析失败",not_found:"未发现原文依据"};
function educationReviewForm(row,record,refs,events) {
  return '<form class="form" data-education-review="'+escape(record.record_id)+'">'+
    '<label>字段<select name="field">'+reviewOptions(Object.entries(educationFields))+'</select></label>'+
    '<label>操作<select name="action">'+reviewOptions([["confirm","确认已有值"],["correct","修正"],["revoke","撤销人工复核"]])+'</select></label>'+
    '<label>核对后的值<input name="value" maxlength="60"></label>'+
    '<label>原文依据<select name="evidence" multiple>'+reviewOptions(refs.map(id=>[id,row.evidence[id].quote.slice(0,110)]))+'</select></label>'+
    '<label>理由<textarea name="reason" required maxlength="1500"></textarea></label>'+
    '<div class="form-actions"><button type="submit" class="button is-primary">保存字段复核</button><p role="status"></p></div></form>'+
    (events.length?'<ul>'+events.map(event=>'<li>'+escape(educationFields[event.field]+" · "+
      ({confirm:"确认",correct:"修正",revoke:"撤销"}[event.action])+" · "+(event.value || "")+" "+event.reason+
      " · "+productDate(event.reviewed_at))+'</li>').join("")+'</ul>':"");
}
function educationRecordCards(row,history) {
  const data=row.candidate_evidence;
  const facts=new Map((data.facts || []).map(fact=>[fact.fact_id,fact]));
  const groups=new Map();
  for(const record of data.education_records || []) {
    const entries=record.fact_ids.map(id=>facts.get(id)).filter(Boolean);
    const refs=[...new Set(entries.flatMap(fact=>fact.evidence_ids))].filter(id=>row.evidence[id]);
    const events=history.filter(event=>event.record_id===record.record_id && event.evidence_revision===row.evidence_revision);
    const values={};
    for(const [key,label] of Object.entries(educationFields)) {
      const field=record.fields?.[key];
      const alternatives=entries.filter(fact=>fact.field===key);
      const latest=events.findLast(event=>event.field===key);
      const human=latest && latest.action!=="revoke"?latest:null;
      const status=human?"confirmed":field?.status || (alternatives.length?"pending":"missing");
      const value=human?.value || field?.value || [...new Set(alternatives.map(fact=>fact.raw_value))].join(" / ");
      if(!value)continue;
      const ids=(human?human.evidence_ids:alternatives.flatMap(fact=>fact.evidence_ids)) || [];
      values[key]={label,value,status,human,source:ids.find(id=>row.evidence[id]),
        meta:[...new Set(alternatives.map(fact=>[fact.normalized_value!==fact.raw_value?fact.normalized_value:null,
          !human && fact.school_catalog?fact.school_catalog.version+" · "+
            (fact.school_catalog.included===null?"校名待核实":fact.school_catalog.included?"双一流":"未入选双一流"):null,
          fact.major?.mapping_method?"目录匹配":null].filter(Boolean).join(" · ")).filter(Boolean))],
        reason:field?.reason && educationReasons[field.reason]};
    }
    const key=[values.school?.value,values.education_level?.value,values.major?.value,values.education_start_year?.value,values.graduation_year?.value]
      .filter(Boolean).join("|") || record.record_id;
    if(!groups.has(key))groups.set(key,[]);
    groups.get(key).push({record,values,events,refs});
  }
  return [...groups.values()].map(group=>{
    const merged={};
    for(const [key,label] of Object.entries(educationFields)) {
      const items=group.map(item=>item.values[key]).filter(Boolean);
      if(!items.length)continue;
      const distinct=[...new Set(items.map(item=>item.value))];
      merged[key]={label,value:distinct.join(" / "),conflict:distinct.length>1 || items.some(item=>item.status==="conflict"),
        source:items.map(item=>item.source).find(Boolean),
        meta:[...new Set(items.flatMap(item=>item.meta))],
        reason:items.map(item=>item.reason).find(Boolean),
        human:items.some(item=>item.human)};
    }
    // 新报告直接展示后端逐段复核结果。仅旧报告沿用本地学制提示。
    const checks=group.map(item=>item.record.full_time_check).filter(Boolean);
    if(!merged.education_mode && checks.length && checks.every(item=>item.status===checks[0].status)
      && !["education_level","education_start_year","graduation_year"].some(key=>merged[key]?.human || merged[key]?.conflict)
      && ["PASS","FAIL"].includes(checks[0].status)) {
      const check=checks[0];
      merged.education_mode={label:educationFields.education_mode,value:check.status==="PASS"?"全日制":"非全日制",
        conflict:false,inferred:check.inferred,source:null,meta:[check.reason],human:false};
    }
    if(!checks.length && !merged.education_mode && merged.education_level && !merged.education_level.conflict
      && merged.education_start_year && !merged.education_start_year.conflict
      && merged.graduation_year && !merged.graduation_year.conflict) {
      const startYear=Number(merged.education_start_year.value);
      const endYear=Number(merged.graduation_year.value);
      const span=Number.isFinite(startYear) && Number.isFinite(endYear) ? endYear-startYear : -1;
      const level=merged.education_level.value;
      if((level==="大专" && span>=3) || (level==="本科" && span>=4)) {
        merged.education_mode={
          label:educationFields.education_mode || "学习形式",
          value:"全日制",
          conflict:false,
          inferred:true,
          source:null,
          meta:["按学制跨度 "+span+" 年推断"],
          reason:null,
          human:false,
        };
      }
    }
    const rows=Object.entries(merged).map(([key,item])=>
      '<div class="edu-row"><span class="edu-label">'+escape(item.label)+'</span>'+
      '<span class="edu-value">'+escape(item.value)+'</span>'+
      '<span class="edu-side">'+
        (item.conflict?'<span class="edu-tag is-warn">原文不一致</span>':
         item.human?'<span class="edu-tag is-human">人工确认</span>':
         item.inferred?'<span class="edu-tag">按学制推断</span>':'')+
        (item.source?'<button type="button" class="edu-source" data-review-ref="'+escape(item.source)+'">原文</button>':'')+
      '</span>'+
      (item.meta.length || item.reason?'<span class="edu-note">'+escape([...item.meta,item.reason].filter(Boolean).join(" · "))+'</span>':'')+
      '</div>').join("");
    const missing=Object.entries(educationFields).filter(([key])=>!merged[key]).map(([,label])=>label);
    const school=group[0].values.school?.value || (group.find(item=>item.values.school) || {}).values?.school?.value
      || group[0].record.school || "教育经历";
    const forms=group.map((item,index)=>'<details class="edu-review"><summary>复核教育字段'+
      (group.length>1?' · 记录 '+(index+1)+(item.values.school?.value?"（"+escape(item.values.school.value)+"）":""):"")+
      '</summary>'+educationReviewForm(row,item.record,item.refs,item.events)+'</details>').join("");
    return '<article class="edu-record"><h4>'+escape(school)+'</h4>'+
      '<div class="edu-list">'+rows+'</div>'+
      (missing.length?'<details class="edu-missing"><summary>'+missing.length+' 项未提取</summary><p>'+escape(missing.join("、"))+'</p></details>':'')+
      (group.length>1?'<details class="edu-sources"><summary>这段经历有 '+group.length+' 条原文记录</summary><p class="muted">同一段教育经历出现多个来源，字段不一致处在上面标为「原文不一致」，可逐条复核。</p>'+forms+'</details>':forms)+
      '</article>';
  }).join("");
}
function educationPanel(data,evidence,row,history) {
  if(data.education_pipeline) {
    const cards=educationRecordCards(row,history);
    const status=data.education_pipeline.status;
    return '<h3>教育经历</h3>'+
      (cards && !(data.facts || []).some(fact=>["major","major_group"].includes(fact.field))?
        '<p class="muted">未取得专业证据</p>':"")+
      (cards || '<p class="muted">'+escape(status==="capture_incomplete"?"简历采集不完整，未识别到教育经历。":
        status==="parse_failed"?"模型解析失败，未识别到教育经历。":"未识别到教育经历。")+'</p>');
  }
  const facts=data.facts || [];
  const majors=facts.filter(fact=>fact.major);
  if(!facts.length) return '<h3>学历与专业</h3><p class="muted">'+
    (row.official_status==="CAPTURE_FAILED"?"简历采集失败，未取得教育信息。":"本次未提取到教育信息。")+'</p>';
  const labels={...educationLabels,graduation_year:"毕业年份",graduate_status:"应届身份"};
  const summary=Object.entries(labels).map(([field,label])=>{
    const items=facts.filter(fact=>fact.field===field);
    const rawValues=[...new Set(items.map(fact=>fact.raw_value))];
    const values=field==="school"?displayedSchool(rawValues):rawValues.join("、");
    return values?'<div><dt>'+label+'</dt><dd>'+escape(values)+
      (items.some(fact=>fact.extraction_status==="CONFLICT")?' '+pill("CONFLICT"):'')+'</dd></div>':"";
  }).join("");
  return '<h3>学历与专业</h3><dl class="candidate-facts">'+summary+'</dl>'+
    (!majors.length?'<p class="muted">未取得专业证据</p>':'')+
    '<details><summary>查看教育经历的原文依据</summary>'+
    facts.map(fact=>{
      const major=fact.major, scopes=(major?.business_scopes || []).map(scope=>scope.name+" "+scope.version+" "+scope.rationale);
      return '<div class="evidence"><strong>'+escape(fields[fact.field] || (fact.field==="school"?"学校":fact.field))+
        '</strong><p>'+escape(fact.raw_value)+'</p>'+
        (major?'<details><summary>专业识别依据</summary><p>'+escape([major.normalized_major || "未确认标准专业名称",
          major.major_code,major.major_category,...scopes].filter(Boolean).join(" · "))+'</p></details>':'')+
        (fact.extraction_status==="CONFLICT"?pill("CONFLICT"):'')+refLinks(fact.evidence_ids,evidence)+'</div>';
    }).join("")+'</details>'+
    (data.education_records?.length?'<details><summary>按教育经历逐项复核</summary>'+educationRecordCards(row,history)+'</details>':"");
}
function resumeFragments(row) {
  const structured=[...(row.candidate_evidence.facts || []),...(row.candidate_evidence.projects || [])];
  const usages=[
    ["工作经历",row.candidate_evidence.experiences || []],
    ["结构化提取",structured],
    ["筛选规则",reviewFlatten(row.official_criteria.concat(row.preference_criteria || [],row.shadow?.criteria || []))],
  ].map(([label,items])=>[label,new Set(items.flatMap(item=>item.evidence_ids || []))]);
  const byLocation=new Map();
  for(const [id,ref] of Object.entries(row.evidence)) {
    const key=JSON.stringify([ref.source_type,ref.start,ref.end,ref.quote]);
    if(!byLocation.has(key)) byLocation.set(key,{...ref,ids:[]});
    byLocation.get(key).ids.push(id);
  }
  return [...byLocation.values()].sort((a,b)=>a.start-b.start).map((ref,index)=>({
    ...ref,number:index+1,uses:usages.filter(([,ids])=>ref.ids.some(id=>ids.has(id))).map(([label])=>label),
  }));
}
const sourceLabel=source=>source==="OCR"?"OCR 文本":source==="DOM"?"页面文本":source;
const offsets=ref=>"偏移 "+ref.start+"–"+ref.end;
function switches(group,options) {
  return '<div class="proof-switch" role="group" aria-label="'+group+'">'+options.map(([key,label],i)=>
    '<button type="button" data-proof-mode="'+key+'" aria-pressed="'+(i===0)+'">'+label+'</button>').join("")+'</div>';
}
function experienceItem(group) {
  const {row,parts}=group;
  const period=[row.start_date,row.end_date].filter(Boolean).join(" – ");
  const duties=(row.responsibilities || []).filter(text=>!parts.some(ref=>ref.quote?.includes(text)));
  const quotes=parts.map(ref=>{
    const id=ref.ids.find(key=>row.evidence_ids?.includes(key)) || ref.ids[0];
    return '<div class="work-quote"><p>'+escape(ref.quote || "原文暂不可用")+'</p>'+
      '<button type="button" class="emp-source" data-review-ref="'+escape(id)+'" data-source="'+
      escape(ref.source_type)+'" title="定位到简历原文">'+escape(sourceLabel(ref.source_type))+' · 定位原文 ↗</button></div>';
  }).join("");
  return '<article class="proof-employment"><header><div class="emp-head"><strong>'+
    escape(row.company || (group.pending?"待补充的工作经历":"公司未提取"))+'</strong>'+
    (row.position?'<span>'+escape(row.position)+'</span>':"")+'</div>'+
    (period?'<span class="emp-period">'+escape(period)+'</span>':"")+'</header>'+
    (duties.length?'<ul class="proof-duties">'+duties.map(text=>'<li>'+escape(text)+'</li>').join("")+'</ul>':"")+
    (quotes || (duties.length?"":'<p class="proof-text">暂无可展示的工作原文。</p>'))+'</article>';
}
function readerIcon(name) {
  const paths={
    work:"M3 7h18v14H3z M8 7V4h8v3 M3 12q9 4 18 0 M12 13v3",
    file:"M5 2h9l5 5v15H5z M14 2v6h5 M9 12h6 M9 16h5",
    eye:"M2 12Q12 -3 22 12Q12 27 2 12Z M15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0",
    download:"M12 3v12m-5-5 5 5 5-5 M3 15v5h18v-5",
    search:"M17 10a7 7 0 1 1-14 0a7 7 0 1 1 14 0 M15 15l6 6",
    copy:"M4 8h12v13H4z M8 5V3h12v14h-2",
    info:"M22 12a10 10 0 1 1-20 0a10 10 0 1 1 20 0 M12 11v5 M12 7v.5",
    help:"M22 12a10 10 0 1 1-20 0a10 10 0 1 1 20 0 M9 9a3 3 0 1 1 5 2l-2 2v1 M12 17v.2"
  };
  return '<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="'+paths[name]+'"/></svg>';
}
// 按运行时的条件快照统计，仅用于详情展示，不改变筛选结论。
function workScopes(task) {
  const scopes=new Set();
  function visit(rule) {
    if(!rule || /^(NOT|not_in|exclude|neq)$/i.test(rule.operator))return;
    if(rule.conditions)return rule.conditions.forEach(visit);
    const field=rule.field || "";
    if(field==="hr_experience_months")return scopes.add("人力资源");
    if(field.startsWith("experience_months:")) {
      const scope=field.slice("experience_months:".length).replace(/相关$/,"");
      return scopes.add(/^(HR|人事)$/i.test(scope)?"人力资源":scope);
    }
    if(!["job_related_requirement","job_related_preference","industry_experience","product_category"].includes(field))return;
    const text=String(typeof rule.value==="string" || Array.isArray(rule.value)?rule.value:rule.source || "").replace(/\s+/g,"").split(/不考虑|不予考虑|排除|不包括|不计入|不要|行业差距/)[0];
    if(/无需|不限经验|经验不限|无经验|不要求|不限行业|行业不限|不限专业/.test(text))return;
    if(field==="industry_experience" || field==="product_category") {
      text.split(/[,，、/]|或者?/).filter(Boolean).forEach(v=>scopes.add(v.replace(/(?:行业)?经验$/,"")));
      return;
    }
    if(!/经验|经历|从事|做过|负责过|背景|年限/.test(text))return;
    const roles=text.match(/(?:TOB|B2B|大客户|KA|渠道|企业|电商)?销售(?:助理|支持)?|(?:天猫|淘宝|京东|电商|抖音|店铺|直播|新媒体)?运营|人力资源|人事|HR\b|招聘|客服|财务|会计|设计|采购|行政|市场推广|快消品?/gi);
    if(roles)roles.forEach(v=>scopes.add(/^(人事|HR)$/i.test(v)?"人力资源":v));
    else {
      const term=text.match(/^(?:具备|拥有|有过?|从事过?)?(?:\d+年(?:以上)?)?([^，。]{2,16}?)(?:相关)?(?:工作)?(?:经验|经历)/)?.[1];
      if(term && !/^(工作|相关|岗位|行业|实际|实习|同类|类似|不限|专业)$/.test(term))scopes.add(term);
    }
  }
  [...(task.hard_filters || []),...(task.soft_preferences || [])].forEach(visit);
  return [...scopes].filter(Boolean);
}

function workDuration(task,rows,evidence={}) {
  const scopes=workScopes(task);
  const label=!scopes.length?"累计工作时长":
    (scopes.every(s=>s.includes("销售"))?"销售":scopes.every(s=>s.includes("运营"))?"运营":
      scopes.length===1?scopes[0]:"岗位")+"相关工作时长";
  const normalize=v=>String(v).replace(/\s+/g,"").toUpperCase().replace(/B2B|对公|企业客户/g,"TOB").replace(/KA销售/g,"大客户销售");
  function matches(row,scope) {
    if(scope==="人力资源")return row.hr_relevance==="CONFIRMED";
    // 部分 OCR 记录只保留了带职位的原文，限定在该段引用内，去掉公司名。
    const quotes=(row.evidence_ids || []).map(id=>evidence[id]?.quote || "")
      .map(v=>v.replace(row.company || "","").replace(/^.*?(?:有限公司|集团|事务所)/gm,""));
    const terms=[row.position,...(row.responsibilities || []),...quotes].filter(Boolean)
      .flatMap(v=>normalize(v).split(/[，。；\n]/)).filter(v=>!/(?:未参与|没有|不含|未涉及|无相关|协助招聘|招聘岗位|未负责|不负责|并非|仅了解|未从事|期望|求职意向)/.test(v));
    const target=normalize(scope);
    if(!target)return false;
    return terms.some(v=>v.includes(target) ||
      (target==="TOB销售" && /TOB/.test(v) && /销售|签约|客户开发/.test(v)) ||
      (target==="电商运营" && /(?:天猫|淘宝|京东|拼多多)运营/.test(v)));
  }
  const windows=[];
  let incomplete=false;
  for(const row of rows) {
    if(scopes.length && !scopes.some(s=>matches(row,s)))continue;
    const dates=row.date_windows;
    if(row.conflicts?.length || !dates?.guaranteed || dates.status!=="BOUNDED") {
      incomplete=true;
      continue;
    }
    const [start,end]=dates.guaranteed.map(v=>Date.parse(v));
    if(!(start<end)){incomplete=true;continue;}
    if(dates.possible?.join()!==dates.guaranteed.join())incomplete=true;
    windows.push([start,end]);
  }
  let last=-Infinity,days=0;
  for(const [start,end] of windows.sort((a,b)=>a[0]-b[0])) {
    days+=Math.max(0,end-Math.max(start,last))/86400000;
    last=Math.max(last,end);
  }
  const scopeNote=scopes.length?"按「"+scopes.join("、")+"」匹配职位和职责。":"未限定相关经验，统计全部任职记录。";
  const note=scopeNote+(days?"重叠日期只计一次。"+(incomplete?"仅计入可确认的天数。":""):
    "缺少可核算的任职记录，总时长无法确认。");
  return {label,value:days?(incomplete?"至少 ":"")+days+" 天":"无法确认",note};
}

function timelinePanel(data,evidence,fragments,task,hasWorkText) {
  const duration=workDuration(task,data.experiences || [],evidence);
  const rows=[...(data.experiences || [])].sort((a,b)=>String(b.start_date || "").localeCompare(String(a.start_date || "")));
  const ids=new Set(rows.flatMap(row=>row.evidence_ids));
  const parts=fragments.filter(ref=>ref.ids.some(id=>ids.has(id)));
  const groups=[];
  const pendingRows=[];
  for(const row of rows) {
    if(!row.company && !row.position && !row.start_date && !row.end_date) pendingRows.push(row);
    else groups.push({row,parts:parts.filter(ref=>ref.ids.some(id=>row.evidence_ids.includes(id)))});
  }
  if(pendingRows.length) {
    const pendingIds=new Set(pendingRows.flatMap(row=>row.evidence_ids));
    groups.push({row:{},pending:true,parts:parts.filter(ref=>ref.ids.some(id=>pendingIds.has(id)))});
  }
  return '<div class="proof-panel-head"><h3>'+readerIcon('work')+'工作经历</h3><details class="proof-rule"><summary>'+readerIcon('help')+'提取规则说明</summary>'+
    '<p>从页面和 OCR 文字提取公司、岗位、任职日期和职责。缺少任职信息的原文归在待补充组，每段仍保留出处。</p></details></div>'+
    '<div class="proof-duration"><div><span>'+escape(duration.label)+'</span><strong>'+
    escape(duration.value)+'</strong></div><p>'+escape(duration.note)+'</p></div>'+
    (rows.length?
    '<div class="proof-panel-head"><h4>工作经历 <small>（'+parts.length+' 段证据）</small></h4>'+
    switches("工作经历查看方式",[["merged","按任职归组 "+groups.length],["work-evidence","按证据查看 "+parts.length]])+'</div>'+
    '<div data-proof-pane="merged">'+groups.map(experienceItem).join("")+'</div>'+
    '<div data-proof-pane="work-evidence" hidden>'+parts.map(ref=>'<article class="proof-fragment"><p>'+escape(ref.quote)+'</p><small>'+
      escape(sourceLabel(ref.source_type)+" · "+offsets(ref))+'</small>'+refLinks([ref.ids[0]],evidence)+'</article>').join("")+'</div>':
      '<div class="reader-alert">'+readerIcon("info")+'<span>'+(hasWorkText?'暂未提取到结构化工作经历，可在简历原文中核对。':'未取得工作经历正文。')+'</span>'+
      (hasWorkText?'<button type="button" data-reader="jump">定位工作经历 ↓</button>':'')+'</div>');
}
const expectedLabels={full_time:"全日制",part_time:"非全日制",secondary:"中专",bachelor:"本科",associate:"大专",master:"硕士",doctorate:"博士"};
const extraFieldNames={job_related_requirement:"岗位相关要求",job_related_preference:"加分项",school:"院校",
  age:"年龄",expected_salary:"期望薪资",
  resume_keywords:"关键词",industry_experience:"行业经验",experience_months:"相关经验",product_category:"筛选类目"};
// 复核页可能单独加载，自带薪资格式化回退避免强依赖 app.js
function reviewFormatSalary(amount) {
  if(typeof formatSalaryYuan==="function") return formatSalaryYuan(amount);
  const num=Number(amount);
  if(!Number.isFinite(num)) return String(amount ?? "");
  if(num%1000===0) return (num/1000)+"K";
  if(num%100===0) return (num/1000)+"K";
  return num+"元";
}
function cleanValue(value) {
  return String(value ?? "").replace(/^[:：]\s*/,"").replace(/\s+/g," ").trim();
}
function candidateRequirement(item,rule) {
  if(item.children?.length) {
    const joiner=item.field==="OR"?" 或 ":"，且 ";
    return item.children.map((child,index)=>{
      const text=candidateRequirement(child,rule?.conditions?.[index]);
      return child.field==="OR" && item.field==="AND"?"（"+text+"）":text;
    }).join(joiner);
  }
  const rawField=String(item.field || "");
  const [base,...parts]=rawField.split(":");
  const detail=base==="experience_months"?parts.at(-1):parts[0];
  const baseName=extraFieldNames[base] || fields[base] || conditionNames[base] || base;
  const name=detail?baseName+"（"+detail+"）":baseName;
  const value=item.expected ?? rule?.value;
  const labels=Array.isArray(value)?value:[value];
  if(base==="product_category")return name+"："+labels.map(cleanValue).join(" 或 ");
  if(base==="age") {
    const op=rule?.operator || (Array.isArray(value)?"between":"equals");
    const prefix={gt:"超过 ",gte:"至少 ",lte:"最多 ",equals:""}[op] || "";
    const text=Array.isArray(value)?value.join(" 至 "):value;
    return name+"："+prefix+text+" 岁";
  }
  if(base==="expected_salary") {
    const op=rule?.operator || (Array.isArray(value)?"between":"equals");
    const prefix={gt:"超过 ",gte:"至少 ",lte:"最多 ",equals:""}[op] || "";
    const text=Array.isArray(value)?value.map(reviewFormatSalary).join(" 至 "):reviewFormatSalary(value);
    return name+"："+prefix+text;
  }
  const expected=labels.map(value=>expectedLabels[cleanValue(value)] || reviewDisplay(cleanValue(value)));
  if(base==="experience_months" || item.duration) {
    const op=item.duration?.operator || rule?.operator;
    const prefix={gt:"超过 ",gte:"至少 ",lte:"最多 ",equals:"恰好 "}[op] || "";
    if(op==="between" && value?.[0]===0)return name+"：最多 "+expected[1]+" 个月";
    return name+"："+prefix+expected.join(op==="between"?" 至 ":"、")+" 个月";
  }
  if(["job_related_requirement","job_related_preference","resume_keywords"].includes(base))
    return name+"："+expected.join("、");
  if(rule?.operator==="between" && item.field==="hr_experience_months" && value?.[0]===0)
    return "人力资源工作时长不超过 "+value[1]+" 个月";
  const operator={gt:"超过 ",gte:"至少 ",lte:"最多 "}[rule?.operator] || "";
  const separator=rule?.operator==="between"?" 至 ":["one_of","has_any"].includes(rule?.operator)?" 或 ":"、";
  return name+" "+operator+expected.join(separator);
}
function candidateChecks(items,rules=[]) {
  const conditions=items.map((item,index)=>({item,rule:rules[index]}));
  return conditions.length?'<ul class="candidate-checks">'+conditions.map(({item,rule})=>
    '<li><span>'+escape(candidateRequirement(item,rule))+'</span>'+pill(item.status)+'</li>').join("")+'</ul>':"";
}
function resumeFragment(ref,withTarget) {
  return '<article class="proof-fragment"'+(withTarget?' id="review-ref-'+escape(ref.ids[0])+'" tabindex="-1"':'')+
    '><span class="proof-number">'+ref.number+'</span><div><p>'+escape(ref.quote)+'</p><small>'+
    escape(sourceLabel(ref.source_type)+" · "+offsets(ref))+'</small></div>'+
    (ref.uses.length?'<span class="proof-chip">用于 '+escape(ref.uses.join("、"))+'</span>':'')+'</article>';
}
const resumeSections=/^(工作经验|项目经历|项目经验|实习经历|教育经历|教育背景|专业技能|技能特长|自我评价|个人优势|求职意向|期望职位|基本信息|最近关注|工作经历)/;
function formatResumeHtml(text) {
  const lines=String(text || "").split("\n").map(line=>line.trim()).filter(Boolean);
  const html=[];
  let bullets=[],work=false;
  const bulletHtml=item=>{
    const match=item.match(/^([^：:\n]{2,18}[：:])(.+)$/);
    return '<li>'+(match?'<strong>'+escape(match[1])+'</strong>'+escape(match[2]):escape(item))+'</li>';
  };
  const flush=()=>{
    if(bullets.length) {
      html.push('<ul>'+bullets.map(bulletHtml).join("")+'</ul>');
      bullets=[];
    }
  };
  for(const line of lines) {
    const section=line.match(resumeSections);
    if(section) {
      flush();
      const rest=line.slice(section[1].length).replace(/^[:：\s]+/,"");
      if(work) html.push('</div>');
      work=/^(工作经历|工作经验|实习经历)$/.test(section[1]);
      html.push('<h4'+(work?' data-work-heading':'')+'>'+escape(section[1])+'</h4>');
      if(work) html.push('<div class="reader-work">');
      if(rest)html.push('<p>'+escape(rest)+'</p>');
      continue;
    }
    const bullet=line.replace(/^[·•\-*]\s*/,"").replace(/^\d+[.、)]\s*/,"").replace(/^（\d+）/,"");
    if(bullet!==line) { bullets.push(bullet); continue; }
    if(line.length>60 && /[；;]/.test(line)) {
      flush();
      const parts=line.split(/[；;]/).map(item=>item.trim()).filter(Boolean);
      html.push('<ul>'+parts.map(bulletHtml).join("")+'</ul>');
      continue;
    }
    flush();
    const job=work && line.match(/^(.+?(?:公司|集团|事务所|中心|工作室))\s*[|｜]?\s*(.*?)\s*((?:19|20)\d{2}[.年/-]\d{1,2}月?\s*(?:-|–|—|至)\s*(?:至今|现在|(?:19|20)\d{2}[.年/-]\d{1,2}月?))$/);
    if(job) html.push('<div class="reader-job"><strong>'+escape(job[1])+'</strong><span>'+escape(job[3])+'</span></div>'+(job[2]?'<p class="reader-role">'+escape(job[2])+'</p>':''));
    else if(work && /^(核心业绩|工作内容|工作职责|主要业绩)[:：]?$/.test(line)) html.push('<strong class="reader-sub">'+escape(line)+'</strong>');
    else html.push('<p>'+escape(line)+'</p>');
  }
  flush();
  if(work) html.push("</div>");
  return html.join("");
}
function cleanResumeText(text) {
  return String(text || "").split("\n").map(line=>line.trim())
    .filter(line=>line && !/^(收藏|转发|举报|不合适|打招呼|更多|关闭|返回|分享|复制|下载|查看|收起|展开|在线简历|附件简历|沟通|交换微信|求简历)$/.test(line))
    .join("\n");
}
function ocrLooksBad(text) {
  const value=String(text || "");
  const cjk=(value.match(/[\u4e00-\u9fff]/g) || []).length;
  return value.length>40 && cjk/Math.max(1,value.length)<0.2;
}
function stripOcrNoise(text) {
  // BOSS 页尾的「牛人分析器 / VIP专享 / 查看全部N项分析 / 免责声明」不是简历内容，展示时截掉
  const lines=String(text || "").split("\n");
  const cut=lines.findIndex(line=>/^(?:牛人分析器|为妥善保护牛人|未经BOSS直聘及牛人本人书面授权)/.test(line.trim()));
  return (cut>=0?lines.slice(0,cut):lines).join("\n").replace(/\n{3,}/g,"\n\n").trim();
}
function resumePanel(row,fragments) {
  const sources=Object.entries(row.resume_sources || {}).filter(([,text])=>text.trim());
  const groups=[...new Set(["OCR","DOM",...fragments.map(ref=>ref.source_type)])];
  return '<div class="proof-panel-head"><h3>'+readerIcon("file")+'简历内容</h3><div class="proof-actions">'+
    (sources.length || fragments.length?'<button class="button" type="button" data-resume-open>'+readerIcon("eye")+'查看原文</button>':'')+
    (sources.length?'<button class="button" type="button" data-resume-download>'+readerIcon("download")+'下载简历文本</button>':'')+'</div></div>'+
    (sources.length?
      (row.candidate_evidence.capture_status==="partial"?'<p class="muted">本次采集不完整，以下为已取得的正文。</p>':'')+
      (()=>{
        const docs=sources.map(([key,value])=>{
          const kind=key.toUpperCase();
          const text=kind==="OCR"?stripOcrNoise(value.replace(/█+/g,"［已隐藏］")):value.replace(/█+/g,"［已隐藏］");
          return {kind,text,display:kind==="DOM"?cleanResumeText(text):text};
        });
        // 只展示 OCR 文本（没有 OCR 时退到页面文本），不再提供来源切换
        const doc=docs.find(item=>item.kind==="OCR") || docs[0];
        return '<div class="reader-tools"><div class="reader-options"><button type="button" data-reader="search" aria-label="搜索简历" title="搜索简历">'+readerIcon("search")+
          '</button><button type="button" data-reader="copy" aria-label="复制当前文本" title="复制当前文本">'+readerIcon("copy")+'</button></div></div>'+
          '<div class="reader-find" hidden><input type="search" aria-label="查找内容" placeholder="查找简历内容"><span></span><button type="button" data-reader="next">下一个</button><button type="button" data-reader="search">关闭</button></div>'+
          '<div class="reader-feedback" role="status"></div>'+
          '<div class="reader-doc"><p class="reader-note">'+
            (doc.kind==="OCR"?'文字来自简历图片识别，重要信息请以原文为准。':'页面文本来自候选人列表摘要。')+
            '</p><div class="reader-scroll" tabindex="0"><div class="proof-text">'+formatResumeHtml(doc.display)+
            '</div><pre hidden>'+escape(doc.text)+'</pre></div></div>';
      })():
      '<p class="muted">'+(fragments.length?"此批次仅保存了用于筛选和复核的原文片段。":"此批次没有可显示的简历正文。")+'</p>')+
    (fragments.length?'<details class="proof-disclosure" id="candidate-section-evidence"'+(sources.length?'':' open')+
      '><summary>查看已保存的简历片段 <small>（'+fragments.length+' 段 · 已去重）</small></summary>'+
      switches("简历片段排序",[["source","按来源分组"],["offset","按位置顺序"]])+
      '<div class="review-citations proof-source-groups" data-proof-pane="source">'+groups.map(source=>{
        const refs=fragments.filter(ref=>ref.source_type===source);
        return '<details class="proof-disclosure" open><summary>'+escape(sourceLabel(source))+' <small>（'+refs.length+
          ' 段）</small></summary>'+(refs.length?refs.map(ref=>resumeFragment(ref,true)).join(""):'<p class="muted">本批次无此来源的引用片段。</p>')+'</details>';
      }).join("")+'</div><div data-proof-pane="offset" hidden>'+fragments.map(ref=>resumeFragment(ref,false)).join("")+
      '</div></details>':'');
}
function readerFind(section,next=false) {
  const find=section.querySelector(".reader-find");
  const body=section.querySelector(".reader-doc:not([hidden]) .reader-scroll");
  const query=find.hidden?"":find.querySelector("input").value.trim();
  let hits=[...body.querySelectorAll("mark")];
  let index=0;
  if(next && hits.length) {
    index=(hits.findIndex(hit=>hit.classList.contains("current"))+1)%hits.length;
  } else {
    for(const mark of section.querySelectorAll(".reader-scroll mark")) mark.replaceWith(mark.textContent);
    body.normalize();
    hits=[];
    if(query) {
      const pattern=new RegExp(query.replace(/[.*+?^$()|[\]\\]/g,"\\$&"),"gi");
      const walker=document.createTreeWalker(body.querySelector(":scope > :not([hidden])"),NodeFilter.SHOW_TEXT);
      const nodes=[];
      while(walker.nextNode()) nodes.push(walker.currentNode);
      for(const node of nodes) {
        const text=node.data,fragment=document.createDocumentFragment();
        let start=0;
        for(const match of text.matchAll(pattern)) {
          const mark=document.createElement("mark");
          mark.textContent=match[0];
          fragment.append(text.slice(start,match.index),mark);
          hits.push(mark);
          start=match.index+match[0].length;
        }
        if(start) { fragment.append(text.slice(start));node.replaceWith(fragment); }
      }
    }
  }
  find.querySelector("span").textContent=query?(hits.length?(index+1)+" / "+hits.length:"未找到"):"";
  hits.forEach((hit,i)=>hit.classList.toggle("current",i===index));
  if(hits.length) hits[index].scrollIntoView({block:"nearest"});
}
async function readerAction(section,action,index) {
  const docs=[...section.querySelectorAll(".reader-doc")];
  if(!docs.length) {
    const evidence=section.querySelector("#candidate-section-evidence");
    if(evidence) { evidence.open=true; evidence.scrollIntoView({block:"nearest"}); }
    return;
  }
  const current=docs.find(doc=>!doc.hidden);
  const find=section.querySelector(".reader-find");
  const feedback=section.querySelector(".reader-feedback");
  const raw=section.querySelector("[data-resume-open]");
  feedback.textContent="";
  if(action==="copy") {
    try { await navigator.clipboard.writeText(current.querySelector("pre").textContent); feedback.textContent="已复制当前文本"; }
    catch { feedback.textContent="复制失败，请选中文字手动复制。"; }
    return;
  }
  if(action==="search") {
    find.hidden=!find.hidden;
    if(!find.hidden) find.querySelector("input").focus();
    else section.querySelector('[data-reader="search"]').focus();
  } else if(action==="jump" || action==="tab" || action==="raw") {
    if(action==="jump") {
      const doc=current.querySelector("[data-work-heading]")?current:docs.find(item=>item.querySelector("[data-work-heading]"));
      if(!doc) return;
      index=docs.indexOf(doc);
      find.hidden=true;
    }
    if(action==="raw") index=docs.indexOf(current);
    const showRaw=action==="raw" && current.querySelector("pre").hidden;
    raw.lastChild.textContent=showRaw?"返回排版":"查看原文";
    section.querySelectorAll('[data-reader="tab"]').forEach((tab,i)=>tab.setAttribute("aria-pressed",String(i===index)));
    docs.forEach((doc,i)=>{
      doc.hidden=i!==index;
      doc.querySelector("pre").hidden=!showRaw;
      doc.querySelector(".proof-text").hidden=showRaw;
    });
    const doc=docs[index];
    doc.querySelector(".reader-scroll").scrollTop=0;
    if(action==="jump") {
      const heading=doc.querySelector("[data-work-heading]");
      heading.classList.add("reader-target");
      heading.scrollIntoView({block:"center"});
      setTimeout(()=>heading.classList.remove("reader-target"),4000);
    }
  }
  readerFind(section,action==="next");
}
document.addEventListener("input",event=>{
  if(event.target.matches?.(".reader-find input")) readerFind(event.target.closest("#candidate-section-resume"));
});
document.addEventListener("keydown",event=>{
  if(event.target.matches?.(".reader-find input") && ["Enter","Escape"].includes(event.key)) {
    event.preventDefault();
    readerAction(event.target.closest("#candidate-section-resume"),event.key==="Enter"?"next":"search");
  }
});
const shadowLabels={MATCH:"可确认满足",NOT_MATCH:"可确认不符",UNKNOWN:"证据不足",CONFLICT:"证据冲突",NOT_EVALUABLE:"暂不可判"};
const shadowClasses={MATCH:"pass",NOT_MATCH:"fail",UNKNOWN:"unknown",CONFLICT:"conflict",NOT_EVALUABLE:"none"};
function shadowPanel(row) {
  const items=row.shadow_conditions || [];
  if(!items.length) return "";
  return '<section class="candidate-card candidate-shadow"><h3>影子判定 <small class="muted">（仅内部对比，不影响筛选结果）</small></h3>'+
    '<ul class="shadow-list">'+items.map(item=>{
      const state=item.state || "UNKNOWN";
      return '<li><span class="shadow-state is-'+(shadowClasses[state] || "none")+'">'+
        escape(shadowLabels[state] || state)+'</span><b>'+escape(item.source || "")+'</b>'+
        '<span>'+escape(item.reason || "")+'</span>'+
        (item.quotes && item.quotes.length?'<p class="muted">原文：'+escape(item.quotes[0])+'</p>':"")+'</li>';
    }).join("")+'</ul></section>';
}
const reasonIcons={
  PARTIAL:'<svg class="reason-svg" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="5.5"/><path d="M5.5 8h5"/></svg>',
  PASS:'<svg class="reason-svg" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.2 8.4l3.1 3.1 6.5-6.8"/></svg>',
  FAIL:'<svg class="reason-svg" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/></svg>',
  UNKNOWN:'<svg class="reason-svg" viewBox="0 0 16 16" aria-hidden="true"><path d="M5.7 5.8a2.3 2.3 0 1 1 3.5 2c-.7.4-1.2.9-1.2 1.8v.4"/><circle cx="8" cy="12.3" r=".85" fill="currentColor" stroke="none"/></svg>',
};
const reasonOrder={PASS:0,PARTIAL:1,FAIL:2,UNKNOWN:3};
function reasonItemLabel(item) {
  return candidateRequirement(item).replace(/^(?:岗位相关要求|加分项)\s*[:：]\s*/,"");
}
function mergeEducationReasonEntries(entries) {
  const levelIdx=entries.findIndex(entry=>!entry.bonus && entry.item.field==="education_level");
  const modeIdx=entries.findIndex(entry=>!entry.bonus && entry.item.field==="education_mode");
  if(levelIdx<0 || modeIdx<0) return entries;
  const levelItem=entries[levelIdx].item;
  const modeItem=entries[modeIdx].item;
  const statuses=[levelItem.status,modeItem.status];
  if(statuses.includes("PARTIAL"))return entries;
  const mergedStatus=statuses.includes("FAIL")?"FAIL":statuses.includes("UNKNOWN")?"UNKNOWN":"PASS";
  const primary=mergedStatus==="FAIL"?(modeItem.status==="FAIL"?modeItem:levelItem):
    mergedStatus==="UNKNOWN"?(modeItem.status==="UNKNOWN"?modeItem:levelItem):levelItem;
  const modeLabel=expectedLabels[modeItem.expected] || String(modeItem.expected || "");
  const levelLabel=expectedLabels[levelItem.expected] || String(levelItem.expected || "");
  const combinedLabel=(modeLabel+levelLabel) || reasonItemLabel(levelItem);
  const mergedReason=mergedStatus==="PASS"
    ? [levelItem.reason,modeItem.reason].map(text=>String(text || "").trim()).filter(Boolean).join("；")
    : String(primary.reason || "").trim();
  const mergedItem={
    ...primary,
    field:"education_combined",
    status:mergedStatus,
    reason:mergedReason,
    evidence_ids:[...new Set([...(primary.evidence_ids || []),...(levelItem.evidence_ids || []),...(modeItem.evidence_ids || [])])],
    _combinedLabel:combinedLabel,
  };
  const firstIdx=Math.min(levelIdx,modeIdx);
  return entries.reduce((acc,entry,idx)=>{
    if(idx===firstIdx) acc.push({item:mergedItem,bonus:false});
    else if(idx!==levelIdx && idx!==modeIdx) acc.push(entry);
    return acc;
  },[]);
}
function durationDetails(item,evidence) {
  return reviewFlatten([item]).filter(child=>child.duration?.segments?.length).map(child=>{
    let offset=0;
    const segments=child.duration.segments.map(part=>{
      const refs=(child.evidence_ids || []).slice(offset,offset+part.evidence_count);
      offset+=part.evidence_count;
      const overlap=part.months-part.counted;
      const label=part.start+" — "+part.end+" · 计入 "+part.counted+" 个月"+
        (overlap>0?"（扣除重叠 "+overlap+" 个月）":"");
      const quotes=refs.map((id,index)=>{
        const ref=evidence?.[id];
        if(!ref?.quote)return "";
        return '<p class="reason-quote"><button type="button" class="reason-quote-ref" data-review-ref="'+escape(id)+
          '" data-source="'+escape(ref.source_type || "")+'">'+(index?"职责":"日期")+'</button><span>'+
          escape(ref.quote)+'</span></p>';
      }).join("");
      return '<details class="proof-disclosure"><summary>'+escape(label)+'</summary>'+quotes+'</details>';
    }).join("");
    return (child===item?"":'<p class="reason-text">'+escape(candidateRequirement(child)+"，已确认 "+child.duration.months+" 个月")+'</p>')+segments;
  }).join("");
}
function reasonLines(row) {
  const entries=mergeEducationReasonEntries([
    ...(row.official_criteria || []).map(item=>({item,bonus:false})),
    ...(row.preference_criteria || []).map(item=>({item,bonus:true})),
  ]);
  if(!entries.length)return "";
  // 保持同状态内原有顺序便于快速扫读
  const sorted=entries.map((entry,index)=>({...entry,index})).sort((a,b)=>
    (reasonOrder[a.item.status] ?? 3)-(reasonOrder[b.item.status] ?? 3) || a.index-b.index);
  const counts={PASS:0,PARTIAL:0,FAIL:0,UNKNOWN:0};
  const lines=sorted.map(({item,bonus})=>{
    const status=Object.hasOwn(reasonIcons,item.status)?item.status:"UNKNOWN";
    counts[status]+=1;
    const label=item._combinedLabel || reasonItemLabel(item);
    const quoteEntry=(item.evidence_ids || [])
      .map(id=>row.evidence?.[id]?.quote?{id,ref:row.evidence[id]}:null).find(Boolean);
    let detail=String(item.reason || "").trim();
    const generic=!detail || (item.field!=="product_category" && /三值|求值|子条件/.test(detail));
    if(generic)detail=status==="PASS"?"简历原文可支持该条件":status==="PARTIAL"?"简历仅支持部分要求":"简历中未找到可核对的相关描述";
    const cleaned=detail.replace(/[，,。.;；]+$/,"");
    const multiline=cleaned.includes("\n");
    const hasEnding=multiline || (status==="PASS"?/(满足要求|符合要求|符合条件)$/.test(cleaned):
      status==="FAIL"?/(不符合|未满足|不通过)$/.test(cleaned):/(待人工确认|待确认|待核实|核实是否全日制)$/.test(cleaned));
    const tail=multiline?"":item.method==="school_catalog" || status==="PARTIAL" || hasEnding?"。":status==="PASS"?"，满足要求。":status==="FAIL"?"，不符合。":"，待人工确认。";
    const detailHtml=multiline?'<br>'+escape(cleaned).replace(/\n/g,"<br>"):escape(cleaned+tail);
    const categoryChecks=reviewFlatten(item.children || []).filter(child=>child.field==="product_category").map(child=>
      '<p class="reason-text">'+pill(child.status)+' '+escape(candidateRequirement(child))+'：'+escape(child.reason || "未记录核验原因")+'</p>').join("");
    const quoteHtml=(status==="PASS" || status==="PARTIAL" || item.method==="school_catalog") && quoteEntry?
      '<p class="reason-quote"><button type="button" class="reason-quote-ref" data-review-ref="'+escape(quoteEntry.id)+
      '" data-source="'+escape(quoteEntry.ref.source_type || "")+'">原文</button><span>'+
      escape(String(quoteEntry.ref.quote).replace(/\s+/g," ").slice(0,160))+'</span></p>':"";
    return '<li class="reason-line is-'+status.toLowerCase()+'">'+
      '<span class="reason-icon" aria-hidden="true">'+reasonIcons[status]+'</span>'+
      '<div class="reason-content"><p class="reason-text">'+
        (bonus?'<span class="reason-kind">加分</span>':'')+
        (status==="PARTIAL"?pill(status):"")+
        '<strong class="reason-label">'+escape(label)+'：</strong>'+
        '<span class="reason-detail">'+detailHtml+'</span></p>'+categoryChecks+(durationDetails(item,row.evidence) || quoteHtml)+
      '</div></li>';
  }).join("");
  const summaryChips=[
    counts.PASS?'<span class="reason-stat is-pass">已满足 '+counts.PASS+'</span>':"",
    counts.PARTIAL?'<span class="reason-stat is-partial">部分符合 '+counts.PARTIAL+'</span>':"",
    counts.FAIL?'<span class="reason-stat is-fail">不符合 '+counts.FAIL+'</span>':"",
    counts.UNKNOWN?'<span class="reason-stat is-unknown">待核实 '+counts.UNKNOWN+'</span>':"",
  ].filter(Boolean).join("");
  return '<section class="candidate-card candidate-reasons">'+
    '<header class="reason-head">'+
      '<div class="reason-brand">'+
        '<span class="reason-ai-badge" aria-hidden="true">Ai</span>'+
        '<h3>AI 筛选依据</h3>'+
      '</div>'+
      '<div class="reason-meta">'+
        (summaryChips?'<div class="reason-stats">'+summaryChips+'</div>':'')+
        '<span class="reason-caption">对照简历原文核验</span>'+
      '</div>'+
    '</header>'+
    '<ul class="reason-list">'+lines+'</ul></section>';
}
function policyText(row) {
  const mode=row.decision_mode;
  if(mode==="matrix") {
    const tier=row.match_tier?" · 档位 "+row.match_tier:"";
    const veto=row.must_pass_failed?"（必选项未通过）":row.core_circuit_broken?"（核心未达最低达标率）":"";
    return "本次判定：智能矩阵权重（核心最低 ≥"+(row.min_core_percent ?? 70)+"%，加分补足 ≥"+(row.min_bonus_percent ?? 40)+"%）"+tier+veto+"。";
  }
  if(mode==="strict_core")return "本次判定：所有核心要求必须全部满足才能通过（加分项不能弥补核心要求）。";
  if(mode==="weighted")return "本次判定：核心满足 ≥"+(row.min_core_percent ?? 100)+"% 且加分项 ≥"+(row.min_bonus_count ?? 0)+" 项。";
  if(mode==="strict_all")return "本次判定：全部条件（核心+加分）满足才算符合。";
  return "此运行按旧口径判定（优先条件仅计分）；匹配度为按现有条件补算。";
}
function verdictText(row) {
  if(row.strict_all_conditions && row.hard_filter_status==="PASS" && row.official_status!=="PASS")
    return "硬性要求已满足。该历史批次将优先条件也计入了通过门槛。";
  if(row.official_status!=="PASS")return "请查看下方岗位要求。";
  const pending=(row.preference_criteria || []).filter(item=>item.status!=="PASS");
  if(row.strict_all_conditions)return pending.length?"必选条件已满足，但优先条件仍未全部符合。":"全部条件均符合。";
  return pending.length?"满足本次筛选的硬性要求，部分优先条件未命中。":"满足本次筛选的硬性要求。";
}
function renderReviewDetail() {
  const current=reviewState.detail;
  if(!current) return;
  const {candidate:row,history,task,education_history:educationHistory=[]}=current, evidence=row.evidence, raw=row.candidate_evidence;
  const latest=history[0];
  const fragments=resumeFragments(row);
  $("#review-detail").dataset.candidateId=row.candidate_id;
  $("#review-title").textContent=candidateLabel(row);
  $("#review-position").textContent=task.job || "简历与筛选结果";
  const refs=Object.entries(evidence).map(([key,value])=>[key,value.source_type+" · "+(value.quote || "证据不可用").slice(0,65)]);
  const criteria=reviewFlatten(row.official_criteria.concat(row.preference_criteria || [],row.shadow?.criteria || []))
    .map(item=>[item.criterion_id,candidateRequirement(item)+(item.criterion_id.startsWith("official")?"":"（辅助分析）")]);
  const detailReasons=summaryScreeningReasons(row);
  $("#review-body").innerHTML='<section class="candidate-result" data-official-status="'+escape(row.official_status)+'" data-shadow-status="'+
    escape(row.shadow?.status || "")+'"><div class="candidate-heading"><h3>筛选结果</h3>'+pill(row.official_status)+matchPercent(row)+'</div>'+
    (detailReasons.length?renderReasonLines(detailReasons):'<p>'+escape(verdictText(row))+'</p>')+
    '<div class="candidate-actions"><button class="button is-primary" type="button" data-candidate-section="resume">查看简历</button>'+
    '<button class="button" type="button" data-candidate-section="review">人工复核</button></div></section>'+
    reasonLines(row)+
    (typeof experiencePanel==='function'?experiencePanel(row):'')+
    shadowPanel(row)+
    '<div class="candidate-layout"><div class="candidate-main">'+
    '<section class="candidate-card candidate-education">'+educationPanel(raw,evidence,row,educationHistory)+'</section>'+
    '</div><div class="candidate-side">'+
    (row.official_criteria.length || row.preference_criteria?.length?
      '<section class="candidate-card candidate-match"><h3>岗位要求与匹配情况</h3>'+
      '<p class="muted candidate-rule">'+escape(policyText(row))+'</p>'+
      candidateChecks(row.official_criteria,task.hard_filters)+
      (row.preference_criteria?.length?'<h4>加分项</h4>'+candidateChecks(row.preference_criteria,task.soft_preferences):'')+'</section>':'')+
    '</div></div><div class="candidate-proof-grid resume-reader"><section class="candidate-card candidate-experience">'+timelinePanel(raw,evidence,fragments,task,
      Object.values(row.resume_sources || {}).some(text=>/^\s*(工作经历|工作经验|实习经历)/m.test(text)))+
    '</section><section class="candidate-card" id="candidate-section-resume" tabindex="-1">'+resumePanel(row,fragments)+'</section></div>'+
    '<div class="candidate-proof-grid">'+
    '<section class="candidate-card" id="candidate-section-review" tabindex="-1"><h3>人工复核</h3>'+
    '<p class="muted candidate-review-status">'+escape(reviewLabels[latest?.review_status || "PENDING"])+'</p>'+
    '<form id="candidate-review-form" class="form"><label>结论<select name="status">'+
    reviewOptions(Object.entries(reviewLabels),latest?.review_status || "PENDING")+
    '</select></label><label>理由<textarea name="reason" required maxlength="1500"></textarea></label>'+
    '<details><summary>关联岗位要求与简历依据</summary><label>岗位要求<select name="criteria" multiple>'+reviewOptions(criteria)+'</select></label>'+
    '<label>简历依据<select name="evidence" multiple>'+reviewOptions(refs)+'</select></label></details>'+
    '<div class="form-actions"><button class="button is-primary" type="submit">保存人工复核</button><p id="review-feedback" role="status"></p></div></form>'+
    (history.length?history.map(record=>'<article class="evidence"><h3>版本 '+escape(record.version)+' · '+
      escape(reviewLabels[record.review_status])+'</h3><small>'+escape(record.reviewed_at+' · '+record.reviewer_id.slice(0,12))+
      '</small><p>'+escape(record.review_reason)+'</p>'+refLinks(record.evidence_ids,evidence)+'</article>').join(""):
      '<p class="subtitle">暂无复核记录</p>')+'</section>'+
    '<details class="candidate-card" id="candidate-section-technical"><summary>查看详细判定记录</summary>'+
    '<h4>筛选条件</h4>'+reviewCriteria(row.official_criteria,evidence)+
    (row.preference_criteria?.length?'<h4>加分项</h4>'+reviewCriteria(row.preference_criteria,evidence):'')+
    (row.shadow?'<h4>辅助分析 '+pill(row.shadow.status)+'</h4>'+reviewCriteria(row.shadow.criteria || [],evidence):'')+
    (row.capture_reason?'<p>'+escape(row.capture_reason+(row.capture_detail_reason?' ('+row.capture_detail_reason+')':''))+'</p>':'')+
    '<details><summary>运行记录与工作时长计算</summary><p>'+escape(row.candidate_id)+'</p><pre class="response">'+
    escape(JSON.stringify({任务:task,人力资源工作时长:raw.hr_timeline},null,2))+'</pre></details></details></div>';
}
async function showReviewCandidate(id) {
  const request=++reviewState.detailRequest;
  const run=reviewState.run;
  const result=await api(reviewRunUrl()+"/candidates/"+encodeURIComponent(id));
  if(request!==reviewState.detailRequest || run!==reviewState.run) return;
  reviewState.detail=result;
  renderReviewDetail();
  if(!$("#review-detail").open) {
    $("#review-detail").showModal();
    $("#review-body").scrollTop=0;
  }
}

function studyPanel() {
  if(!reviewState.study || state.page!=="differences")return "";
  const {study,sample,caseKey}=reviewState;
  const current=sample?.comparison;
  const controls='<div class="panel-top"><div><h2>合成独立盲标</h2><p>四态差异 '+escape(study.differences)+
    ' · 兼容资格差异 '+escape(study.compatibility_differences)+'</p></div><label>样本 <select id="study-case">'+
    reviewOptions([["","请选择"],...study.cases.map(item=>[item.key,item.case_id+(item.submitted?" · 已提交":"")])],caseKey)+
    '</select></label></div>';
  if(!sample)return '<section class="panel">'+controls+'<p class="empty">请选择合成样本。</p></section>';
  const refs=Object.entries(sample.evidence).map(([key,ref])=>[key,ref.source_type+" · "+ref.quote.slice(0,52)]);
  const affected=new Set(sample.disagreements || []);
  const leaves=reviewFlatten(sample.criteria).filter(item=>!item.children?.length);
  const form=(adjudication)=>'<form id="'+(adjudication?"study-adjudication":"study-annotation")+'" class="form">'+
    leaves.filter(item=>!adjudication || affected.has(item.criterion_id)).map(item=>
      '<fieldset data-study-row="'+escape(item.criterion_id)+'"><legend>'+escape(item.criterion_id+" · "+(fields[item.field] || item.field))+
      '</legend><p>要求 '+escape(item.operator+" "+reviewDisplay(item.value))+'</p><label>状态<select name="status" required>'+
      reviewOptions([["","选择"],...["PASS","FAIL","UNKNOWN","CONFLICT"].map(key=>[key,statusText[key]])])+
      '</select></label><label>依据<textarea name="reason" required maxlength="1500"></textarea></label>'+
      '<label>引用证据<select name="refs" multiple>'+reviewOptions(refs)+'</select></label></fieldset>').join("")+
    (adjudication?'<label>裁决授权密钥<input type="password" required name="key" autocomplete="off"></label>':'')+
    '<div class="form-actions"><button class="button is-primary" type="submit">'+(adjudication?"保存人工裁决":"封存盲标并查看引擎结果")+'</button></div></form>';
  const decisions=record=>'<article class="evidence"><strong>版本 '+escape(record.version)+' · '+escape(record.reviewer_id.slice(0,12))+
    '</strong><small> '+escape(record.reviewed_at)+'</small>'+record.decisions.map(item=>'<p>'+
      escape(item.criterion_id)+' '+pill(item.status)+' '+escape(item.reason)+' '+refLinks(item.evidence_ids,sample.evidence)+'</p>').join("")+'</article>';
  const comparison=current?'<h3>引擎结果</h3><p>旧资格 '+pill(current.legacy_status)+' · 影子资格 '+pill(current.shadow.status)+
    '</p><p class="subtitle">未获独立人工裁决前，差异均待验证。</p>'+
    reviewCriteria(current.shadow.criteria,current.shadow.evidence)+
    '<h3>独立标注</h3>'+sample.annotations.map(decisions).join("")+
    (affected.size?'<h3>分歧与裁决</h3><p>存在分歧的条件 '+escape([...affected].join("、"))+'</p>'+
      (sample.adjudications || []).map(decisions).join("")+form(true):'<p class="subtitle">当前无独立标注分歧。</p>'):
    '<p class="subtitle">提交前只显示任务条件和合成原文。</p>'+form(false);
  const evidence={...sample.evidence,...(current?.shadow.evidence || {})};
  return '<section class="panel">'+controls+'<div class="review-study-body">'+
    (sample.capture_note?'<p class="danger">'+escape(sample.capture_note)+'</p>':'')+
    '<details open><summary>合成原文</summary>'+evidenceCards(evidence,"离线模拟")+'</details>'+
    comparison+'<p id="study-feedback" role="status"></p></div></section>';
}
async function openStudy() {
  reviewState.study=await api("/api/review-study");
  render();
}
async function openStudyCase(key) {
  const serial=++reviewState.studyRequest;
  reviewState.caseKey=key;
  reviewState.sample=null;
  render();
  if(!key)return;
  const sample=await api("/api/review-study/"+encodeURIComponent(key));
  if(serial!==reviewState.studyRequest)return;
  reviewState.sample=sample;
  render();
}
operationPages.review=()=>reviewPage();
operationPages.differences=()=>reviewPage(true);

document.addEventListener("click",async event=>{
  const row=event.target.closest("tr[data-row-candidate]");
  if(row && !event.target.closest("button,a,input,select,label")) {
    try { await showReviewCandidate(row.dataset.rowCandidate); } catch(error) { state.message=error.message; render(); }
    return;
  }
  const data=event.target.closest("button")?.dataset;
  if(!data)return;
  try {
    if(data.page==="review" || data.page==="differences")reviewWorkspaceReady();
    if(data.reviewCandidate) await showReviewCandidate(data.reviewCandidate);
    if(Object.hasOwn(data,"reviewClose")) {
      ++reviewState.detailRequest;
      $("#review-detail").close();
    }
    if(data.candidateSection) {
      const element=$("#candidate-section-"+data.candidateSection);
      const fragments=$("#candidate-section-evidence");
      if(data.candidateSection==="resume" && fragments && !Object.keys(reviewState.detail.candidate.resume_sources || {}).length)
        fragments.open=true;
      element.focus({preventScroll:true});
      element.scrollIntoView({block:"start"});
    }
    if(data.proofMode) {
      const panel=event.target.closest(".candidate-card");
      const controls=event.target.closest(".proof-switch");
      for(const button of controls.querySelectorAll("button")) button.setAttribute("aria-pressed",String(button.dataset.proofMode===data.proofMode));
      for(const pane of panel.querySelectorAll("[data-proof-pane]")) pane.hidden=pane.dataset.proofPane!==data.proofMode;
    }
    if(data.reader || Object.hasOwn(data,"resumeOpen")) {
      await readerAction($("#candidate-section-resume"),data.reader || "raw",Number(data.index));
      return;
    }
    if(Object.hasOwn(data,"resumeDownload")) {
      const row=reviewState.detail.candidate;
      const content=Object.entries(row.resume_sources || {}).filter(([,value])=>value.trim())
        .map(([source,value])=>{
          const kind=source.toUpperCase(), text=value.replace(/█+/g,"［已隐藏］");
          return sourceLabel(kind)+"\n"+(kind==="OCR"?stripOcrNoise(text):text);
        }).join("\n\n");
      if(content) {
        const url=URL.createObjectURL(new Blob(["\uFEFF",content],{type:"text/plain;charset=utf-8"}));
        const link=document.createElement("a");
        link.href=url;
        link.download=candidateLabel(row).replace(/[\\/:*?"<>|]/g,"_")+"-简历.txt";
        link.click();
        setTimeout(()=>URL.revokeObjectURL(url),1000);
      }
    }
    if(data.reviewRef) {
      const inCandidate=Boolean(event.target.closest("#review-detail"));
      const ref=inCandidate?resumeFragments(reviewState.detail.candidate).find(item=>item.ids.includes(data.reviewRef)):null;
      if(ref) $('#candidate-section-resume [data-proof-mode="source"]').click();
      const matches=[...document.querySelectorAll("#review-ref-"+CSS.escape(ref?.ids[0] || data.reviewRef))];
      const element=matches.find(item=>item.closest("dialog")?.open) || matches[0];
      if(element) {
        for(let parent=element.parentElement;parent;parent=parent.parentElement) {
          if(parent.tagName==="DETAILS") parent.open=true;
        }
        element.scrollIntoView({block:"nearest"});
        element.focus({preventScroll:true});
      }
    }
    if(Object.hasOwn(data,"studyOpen"))await openStudy();
  } catch(error) {
    state.message=error.message;
    render();
  }
});
document.addEventListener("change",async event=>{
  const target=event.target;
  try{
    if(target.id==="review-run") await openReviewRun(target.value);
    if(target.dataset.reviewFilter) {
      reviewState.filters[target.dataset.reviewFilter]=target.value;
      render();
    }
    if(target.id==="study-case")await openStudyCase(target.value);
  }catch(error){
    state.message=error.message;
    render();
  }
});
document.addEventListener("input",event=>{
  if(event.target.id!=="review-search")return;
  reviewState.filters.query=event.target.value;
  $("#review-table-results").innerHTML=reviewTable(selectedReviewRows(),false);
});
document.addEventListener("submit",async event=>{
  const form=event.target;
  if(form.dataset.educationReview) {
    event.preventDefault();
    const current=reviewState.detail;
    const run=reviewState.run;
    const row=current.candidate;
    const button=form.querySelector('button[type="submit"]');
    if(button.disabled)return;
    button.disabled=true;
    const feedback=form.querySelector("[role=status]");
    try {
      await post(reviewRunUrl()+"/education-reviews",{
        candidate_id:row.candidate_id,record_id:form.dataset.educationReview,field:form.elements.field.value,
        action:form.elements.action.value,value:form.elements.value.value,reason:form.elements.reason.value,
        evidence_ids:[...form.elements.evidence.selectedOptions].map(option=>option.value),
        expected_version:current.education_history?.at(-1)?.version || 0,evidence_revision:row.evidence_revision,
      });
      if(reviewState.detail===current && reviewState.run===run && $("#review-detail").open) {
        await showReviewCandidate(row.candidate_id);
        const updated=reviewState.detail?.candidate;
        const entry=reviewState.data?.rows.find(item=>item.candidate_id===row.candidate_id);
        if(reviewState.run===run && updated?.candidate_id===row.candidate_id && entry) {
          entry.education_summary=updated.education_summary;
          const cell=document.querySelector('[data-review-education="'+CSS.escape(row.candidate_id)+'"]');
          if(cell)cell.innerHTML=educationSummary(entry);
        }
      }
    } catch(error) {
      feedback.textContent=error.message;
    } finally {
      button.disabled=false;
    }
    return;
  }
  if(!["candidate-review-form","study-annotation","study-adjudication"].includes(form.id))return;
  event.preventDefault();
  const field=form.querySelector("button[type=submit]");
  if(field.disabled)return;
  field.disabled=true;
  const previous=field.textContent;
  field.textContent="正在保存…";
  const selected=select=>[...select.selectedOptions].map(option=>option.value);
  const candidate=form.id==="candidate-review-form";
  const feedback=candidate?"#review-feedback":"#study-feedback";
  try{
    if(candidate) {
      const data=reviewState.detail;
      const id=data.candidate.candidate_id;
      const run=reviewState.run;
      await post(reviewRunUrl()+"/reviews",{candidate_id:id,expected_version:data.history[0]?.version || 0,
        evidence_revision:data.candidate.evidence_revision,review_status:form.elements.status.value,reason:form.elements.reason.value,
        condition_ids:selected(form.elements.criteria),evidence_ids:selected(form.elements.evidence)});
      if(reviewState.run===run) {
        await openReviewRun(run);
        await showReviewCandidate(id);
        $(feedback).textContent="已保存人工复核";
      }
    } else {
      const adjudicate=form.id==="study-adjudication";
      const key=reviewState.caseKey;
      const decisions=[...form.querySelectorAll("[data-study-row]")].map(row=>({criterion_id:row.dataset.studyRow,
        status:row.querySelector("[name=status]").value,reason:row.querySelector("[name=reason]").value,
        evidence_ids:selected(row.querySelector("[name=refs]"))}));
      const payload={expected_version:adjudicate?reviewState.sample.adjudications[0]?.version || 0:0,decisions};
      if(adjudicate)payload.adjudication_key=form.elements.key.value;
      await post("/api/review-study/"+encodeURIComponent(key)+"/"+(adjudicate?"adjudicate":"annotate"),payload);
      if(reviewState.caseKey===key) {
        await openStudy();
        await openStudyCase(key);
        if($(feedback))$(feedback).textContent=adjudicate?"裁决已保存":"独立标注已封存";
      }
    }
  }catch(error){
    if($(feedback))$(feedback).textContent=error.message;
  }finally{
    field.disabled=false;
    field.textContent=previous;
  }
});
