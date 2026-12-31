
/* 单条条件的高级认定规则：稳定 condition_id、规则存取、摘要、弹窗与预览。
   规则按 condition_id 绑定到每条条件，不依赖下标/文本/排序；
   应用高级规则时同步保存岗位要求，重新解析后核验快照。 */

// 生成稳定 ID（同一份表单内唯一）
function crNewId() {
  const rand = (typeof crypto !== "undefined" && crypto.randomUUID)
    ? crypto.randomUUID().replace(/-/g, "")
    : Math.random().toString(36).slice(2, 12);
  return "cond_" + rand;
}

// 读取/写入全部条件规则：{ [conditionId]: { en:true, mode, desc, dims:[{name,req,concepts,aliases}], ex:[], adj:[], ver } }
const crNormalize = raw => {
  if (!raw || typeof raw !== "object") return {};
  const out = {};
  for (const [id, r] of Object.entries(raw)) {
    if (!r || !r.en || !Array.isArray(r.dims) || !r.dims.length) continue;
    out[id] = {
      en: true, ...(["education","skill"].includes(r.kind)?{kind:r.kind,options:{...r.options}}:{}), ...(r.kind==="experience_presence"?{kind:r.kind}:{}),
      mode: ["strict", "standard", "loose"].includes(r.mode) ? r.mode : "standard",
      desc: String(r.desc || ""),
      dims: r.dims.map(d => ({
        name: String(d.name || "条件").trim(),
        req: ["required", "supporting", "off"].includes(d.req) ? d.req : "supporting",
        concepts: (Array.isArray(d.concepts) ? d.concepts : []).map(String).filter(Boolean),
        aliases: (Array.isArray(d.aliases) ? d.aliases : []).map(String).filter(Boolean),
      })),
      ex: (Array.isArray(r.ex) ? r.ex : []).map(String).filter(Boolean),
      adj: (Array.isArray(r.adj) ? r.adj : []).map(String).filter(Boolean),
      ver: Number(r.ver) || 1,
    };
  }
  return out;
};
function crAllRules() {
  if (typeof state.conditionRules === "object" && state.conditionRules) state.conditionRules = crNormalize(state.conditionRules);
  return state.conditionRules || (state.conditionRules = {});
}
const crRuleFor = id => (id ? (crAllRules()[id] || null) : null);
function crRuleSet(id, rule) {
  const all = crAllRules();
  if (!rule) delete all[id];
  else all[id] = { ...crNormalize({ [id]: rule })[id] };
  persistTask();
}

// 规则 → 一句话摘要：平台限天猫 · 店长也算 · 排除纯客服、美工
function crSummary(rule) {
  if (!rule) return "";
  if(rule.kind==="skill")return rule.dims[0].concepts.join("、")+" 任一 · "+rule.options.proof;
  if(rule.kind==="education")return crEducationSummary(rule.options);
  const parts = [];
  for (const d of (rule.dims || [])) {
    const name = d.name || "";
    if (d.req === "required") parts.push(name + "须" + (d.concepts[0] || d.aliases[0] || ""));
    else if (d.req === "supporting") parts.push((d.aliases[0] || d.concepts.at(-1) || name) + "辅助");
  }
  if (rule.mode==="loose" && (rule.adj || []).length) parts.push("相近业务：" + rule.adj.slice(0, 2).join("、"));
  if ((rule.ex || []).length) parts.push("排除" + rule.ex.slice(0, 2).join("、"));
  return parts.length ? parts.slice(0, 4).join(" · ") : (rule.desc || "已自定义认定规则");
}

// 条件类型：经验类 / 其他（用于弹窗展示标识与文案）
const crLevels=["初中","高中","中专","大专","本科","硕士","博士"];
function crEducationSummary(o){
  const range=o.minimum===o.maximum?o.minimum:o.maximum==="博士"?o.minimum+"及以上":o.minimum+"至"+o.maximum;
  return [range,o.form==="不限"?"学习形式不限":o.form,o.graduation==="不限"?"毕业状态不限":o.graduation].join(" · ");
}
function crEducationTemplate(text){
  const levels=text.replace(/专科/g,"大专").replace(/学士/g,"本科").match(/初中|高中|中专|大专|本科|硕士|博士/g)||[];
  const minimum=/以下|不高于/.test(text)?"初中":levels[0]||"初中";
  const maximum=/以下|不高于|仅限/.test(text)?levels[0]||"博士":levels.length===2&&!/以上/.test(text)?levels[1]:"博士";
  const form=/非全日制/.test(text)?"非全日制":/全日制/.test(text)?"全日制":"不限";
  const graduation=/在读可|在读也可|在读不限/.test(text)?"不限":/在读|未毕业/.test(text)?"在读":/已毕业|须毕业/.test(text)?"已毕业":"不限";
  const options={minimum,maximum,form,graduation};
  return {kind:"education",options,desc:crEducationSummary(options),mode:"standard",adj:[],ex:[],
    dims:[{name:"学历",req:"required",concepts:[minimum],aliases:[]}]};
}
function crEducationHtml(o){
  const select=(key,name)=>'<label>'+name+'<select class="cr-dimname" data-edu="'+key+'">'+crLevels.map(v=>
    '<option'+(o[key]===v?' selected':'')+'>'+v+'</option>').join("")+'</select></label>';
  const group=(key,name,values)=>'<section class="cr-card"><h3>'+name+'</h3><div class="cr-modes">'+values.map(v=>
    '<label class="cr-mode'+(o[key]===v?' is-on':'')+'"><input type="radio" data-edu="'+key+'" name="edu-'+key+'" value="'+v+'"'+
    (o[key]===v?' checked':'')+'><span class="cr-mode-t">'+v+'</span></label>').join("")+'</div></section>';
  return '<section class="cr-card"><h3>学历范围</h3><div class="cr-pair">'+select("minimum","最低学历")+select("maximum","最高学历")+
    '</div></section>'+group("form","学习形式",["不限","全日制","非全日制"])+group("graduation","毕业状态",["不限","已毕业","在读"])+
    '<p class="cr-mini">学历、学习形式和毕业状态需由同一条教育记录证明。缺少必要信息时保留待核实。</p>';
}
function crSkillTemplate(text){
  const raw=text.replace(/^(?:要求|需|能够|能|具备|可|有|对|熟练|熟悉|掌握|精通|擅长|了解|使用|操作|运用|应用|常用|主流|\s)+/,"")
    .replace(/(?:等(?:各类|常用)?(?:推广|运营|办公|设计|营销|数据分析|投放|开发|AI)?工具|等软件|等技能|等|的使用|的操作|优先|[。；])+\s*$/i,"");
  const concepts=[...new Set(raw.split(/[,，、；;]|或者|或|以及|及|和|与/).map(x=>x.trim()).filter(Boolean))];
  const proof=/熟练|操作|使用|实操|运用/.test(text)?"实践证据":"明确提及";
  return {kind:"skill",options:{proof},mode:"standard",desc:text,ex:[],adj:[],
    dims:[{name:"技能",req:"required",concepts:concepts.length?concepts:[text],aliases:[]}]};
}
function crSkillHtml(d){
  const input=(name,key,values,hint)=>'<label>'+name+'<input data-skill="'+key+'" value="'+escape(values.join("、"))+'" placeholder="'+hint+'"></label>';
  return '<section class="cr-card"><h3>技能与工具</h3><p class="cr-mini">任一技能满足证据要求即可。多个词用顿号或逗号分隔。</p>'+
    '<div class="cr-pair">'+input("认定关键词","concepts",d.dims[0].concepts,"填写技能或工具名称")+'</div>'+
    '<div class="cr-pair">'+input("同义词或简称（选填）","aliases",d.dims[0].aliases,"其他等价说法")+
    input("排除词（选填）","ex",d.ex,"不认可的表述")+'</div></section>'+
    '<section class="cr-card"><h3>证据要求</h3><div class="cr-pair">'+
    [["明确提及","简历中明确写出技能"],["实践证据","同段说明如何使用"]].map(([v,h])=>
      '<label class="cr-mode'+(d.options.proof===v?' is-on':'')+'"><input type="radio" name="skill-proof" data-proof value="'+v+'"'+
      (d.options.proof===v?' checked':'')+'><span class="cr-mode-t">'+v+'</span><span class="cr-mode-s">'+h+'</span></label>').join("")+
    '</div></section><p class="cr-mini">未提及相关技能，或仅表达学习意向时，保留待核实。</p>';
}
function crAbility(text){
  return /能力|能够独立|能独立/.test(text)&&!/经历|经验|学历/.test(text)&&!crHasDuration(text);
}
function crAbilityDims(text){
  const subject=crSubject(text).replace(/^(?:能够|能|较强的|良好的)/,"").replace(/的?能力(?:强|优先)?[。！]?$/,"")
    .replace(/(GMV|销售额|营收|销售额增长)\s*(?:与|和|及|、)\s*(利润|毛利|净利润)(目标拆解|目标分解)/gi,"$1$3、$2$3");
  const items=[...new Set(subject.split(/、|以及|并且|及|与|和|，/).map(v=>v.trim().replace(/的?能力$/,"")).filter(Boolean))];
  return (items.length&&items.length<=16?items:[subject||text]).map((part,i)=>({
    name:part.length<=12?part:"能力"+(i+1),
    req:"required",concepts:part.split(/或者|或/).filter(Boolean),aliases:[]
  }));
}
function crType(text) {
  if(crAbility(text))return "experience";
  if(!/经验|经历|学历|专业|行业|实操/.test(text)&&/熟悉|熟练|掌握|精通|擅长|工具|软件操作|技能|会使用/.test(text))return "skill";
  if(/学历|初中|高中|中专|大专|专科|本科|学士|硕士|博士/.test(text)&&!/经验|经历|实操/.test(text))return "education";
  return /经验|经历|实操|实战|履历|工作背景|从业背景|项目背景|任职背景|操盘案例|做过|曾任|带过团队|独立完成过|(?:曾经?|独立|实际|深度)(?:参与|负责|操盘|从事|对接|主导|跟进|管理|运营)|(?:参与|负责|操盘|从事|对接|任职|主导|跟进|管理|运营|执行|带领|接触|服务|实施|使用|开展|开发|搭建|组织|操作)过/.test(text) ? "experience" : "generic";
}
function crPresence(text){
  return crType(text)==="experience" && !crHasDuration(text);
}
function crHasDuration(text){
  return /(?:\d+(?:\.\d+)?|[一二三四五六七八九十两]+)\s*(?:个?月|年)(?!\d{1,2}月)|半年/.test(text.replace(/\d{4}年/g,""));
}
const crTypeLabel = { skill:"技能类", education:"学历类", experience: "经验类", generic: "通用条件" };

// 默认规则模板（按条件文本推断一个可编辑草稿，未启用；不伪造模型调用）
function crTemplate(text, type) {
  const t = String(text || "");
  if(type==="skill")return crSkillTemplate(t);
  if(type==="education")return crEducationTemplate(t);
  const exp = type === "experience" || /经验|年|个月/.test(t);
  if(crPresence(t)||type==="presence"){
    const dims=crTargetDimensions(t);
    if(crAbility(t))return {kind:"experience_presence",mode:"standard",dims,ex:[],adj:[],
      desc:"需要实际工作或项目证据，分别说明"+dims.map(d=>d.concepts.join("或")).join("、")+"。仅列出技能名称或岗位要求不算。"};
    const subject=crSubject(t)||t;
    return {kind:"experience_presence",mode:"standard",desc:"简历中有「"+subject+"」的实际职责或项目证据才算。",dims,ex:[],adj:[]};
  }
  const level = t.match(/(全日制)?\s*(本科|大专|硕士|博士)/);
  if (level) {
    return {
      mode: "standard", desc: "学历达到「" + (level[0] || "").trim() + "」及以上即算。",
      dims: [{ name: "学历", req: "required", concepts: [level[2] || "本科"], aliases: [] }],
      ex: [], adj: [],
    };
  }
  if (exp && /^天猫(?:店铺)?运营$/.test(crSubject(t))) return {
    mode:"standard",desc:"负责天猫店铺日常运营、活动策划或推广投放的经历都算。天猫店长也算，只做客服或美工的不算。",
    dims:[{name:"平台",req:"required",concepts:["天猫","天猫店铺","天猫店"],aliases:[]},
          {name:"角色",req:"supporting",concepts:["运营","店长"],aliases:[]}],
    ex:["客服","美工"],adj:[]
  };
  if (exp) {
    const dims=crTargetDimensions(t);
    return {mode:"standard",desc:dims.map(d=>d.name+(d.req==="supporting"?"辅助":"")+"："+d.concepts.join("、")).join("；"),dims,ex:[],adj:[]};
  }
  return { mode: "standard", desc: "在简历中明确写明与该条件相关的经历即算。", dims: [{ name: "条件", req: "required", concepts: [t.slice(0, 10) || "条件"], aliases: [] }], ex: [], adj: [] };
}

/* ---------------- 弹窗状态 ---------------- */
const crModal = { open: false, id: "", text: "", category: "core", draft: null, baseline: "", previewTimer: 0, previewSeq: 0 };

async function crSuggest(button){
  const draft=crModal.draft;
  let suggestion=crTemplate(crModal.text,draft.kind==="experience_presence"?"presence":crModal.type);
  let label="模板建议";
  button.disabled=true;
  button.textContent="正在起草…";
  if(workspace.mode!=="mock"){
    try{
      const text=["仅起草以下一项经验认定标准",crModal.text,
        "岗位 JD",(state.pendingJd||crEntries().raw_jd||"").slice(0,5000),
        "已有草稿",JSON.stringify(draft)].join("\n");
      const {policies}=await post("/api/experience",{action:"generate",kind:draft.kind,job_id:state.job,text});
      if(policies?.length===1 && policies[0].dimensions.length){
        const p=policies[0];
        label="模型建议 · "+p.target_experience;
        suggestion={mode:p.strictness,desc:p.description,ex:p.exclusions,adj:p.related_concepts,
          dims:p.dimensions.map(({name,requirement,concepts,aliases})=>({name,req:requirement,concepts,aliases}))};
      }else label="模型未返回唯一标准，使用模板建议";
    }catch{label="模型暂不可用，使用模板建议";}
  }
  if(!crModal.open||draft!==crModal.draft)return;
  button.disabled=false;
  button.textContent="✦ 帮我起草";
  const dialog=document.createElement("dialog");
  dialog.id="cr-suggestion";
  dialog.setAttribute("aria-labelledby","cr-suggestion-title");
  const row=(name,words,style="")=>words?.length?
    '<div class="cs-row '+style+'"><dt>'+escape(name)+'</dt><dd>'+
    words.map(w=>'<span>'+escape(w)+'</span>').join("")+'</dd></div>':"";
  const source=label.split(" · ")[0];
  const scope={strict:"严格",standard:"标准",loose:"宽松"}[suggestion.mode]||"标准";
  dialog.innerHTML='<header><span class="cs-star" aria-hidden="true">✦</span>'+
    '<h2 id="cr-suggestion-title">起草建议</h2><button type="button" aria-label="关闭建议" data-dismiss>×</button></header>'+
    '<main><h3>'+escape(crModal.text)+'</h3><small>'+escape(source)+' · '+scope+'认定</small>'+
    '<p>'+escape(suggestion.desc)+'</p><dl>'+
    suggestion.dims.map(d=>row(d.name,d.concepts,d.req==="required"?"required":"")+
      row(d.name+"同义词",d.aliases)).join("")+
    row("相近业务",suggestion.adj)+row("排除条件",suggestion.ex,"excluded")+'</dl></main>'+
    '<footer><small>采用后可继续编辑，启用状态不变。</small><div>'+
    '<button type="button" data-dismiss>保留原稿</button><button type="button" data-use>采用建议</button></div></footer>';
  document.body.appendChild(dialog);
  dialog.addEventListener("close",()=>dialog.remove(),{once:true});
  dialog.onkeydown=event=>{
    if(event.key!=="Escape")return;
    event.preventDefault();
    event.stopPropagation();
    dialog.close();
  };
  dialog.onclick=event=>{
    if(event.target.closest("[data-dismiss]"))dialog.close();
    if(!event.target.closest("[data-use]"))return;
    dialog.close();
    if(!crModal.open||draft!==crModal.draft)return;
    crResetParser(true);
    Object.assign(draft,suggestion,{_template:label.includes("模板")});
    crRenderModal();
    document.querySelector("#cr-desc")?.focus();
  };
  dialog.showModal();
}

// Only extract explicit phrases. Unrecognized prose stays in the description for review.
function crSubject(text){
  return text.replace(/(?:至少|不低于|超过|满)?\s*[≥≤><=]*\s*(?:\d+(?:\.\d+)?|[一二两三四五六七八九十]+)\s*(?:年|个月)(?:及?以上|以内)?|相关|工作经验|经验|经历|优先|[（）()]/g,"").replace(/^(?:具有|具备|有过|有)/,"").trim();
}
function crTargetDimensions(text){
  if(crAbility(text))return crAbilityDims(text);
  const subject=crSubject(text);
  if(!subject)return [];
  const {dims}=crParseDescription(subject);
  if(!dims.length)return [{name:"对象",req:"required",concepts:[subject.slice(0,32)],aliases:[]}];
  if(!dims.some(d=>d.req==="required"))dims[0].req="required";
  return dims;
}
function crParseDescription(text){
  const groups=new Map(), ex=new Set(), adj=new Set(), unresolved=[], synonyms=[], unrestricted=new Set();
  const platforms=/天猫|淘宝|京东|抖音|快手|拼多多|小红书|视频号|微信|亚马逊|独立站|TikTok|Shopee|Lazada|Temu/gi;
  const roles=/前端开发工程师|后端开发工程师|开发工程师|工程师|程序员|会计|销售经理|采购经理|运营主管|运营经理|运营专员|店铺店长|店长|运营|主播|客服|美工|设计师|导购|销售|招聘专员|人事专员|人力资源|产品经理|项目经理|策划师|助理/g;
  const duties=/软件开发|前端开发|后端开发|开发|供应链管理|客户拓展|日常运营|店铺运营|活动策划|推广投放|广告投放|直播运营|直播带货|数据分析|商品上架|选品|投流|投放|推广|招聘|员工关系|培训|薪酬管理/g;
  const add=(name,words,req)=>{
    if(!words.length)return;
    const d=groups.get(name)||{name,req,concepts:[],aliases:[]};
    if(req==="required")d.req=req;
    d.concepts=[...new Set([...d.concepts,...words])];
    groups.set(name,d);
  };
  const split=value=>value.split(/、|或者|以及|或|和|与|[/|]/).map(w=>w.trim()).filter(w=>w&&w.length<=32);
  const normalized=text.replace(/[，,]?[ \t]*(?:行业|业务|岗位)(?:差距|差异|跨度)(?:过大|太大|较大)的?\s*(?:不予考虑|不考虑|不接受)[，,、：: \t]*(?:比如|例如|如|包括)?[：: \t]*/g,"。排除：")
    .replace(/(经验|经历)[，,](?=[^，,。；;\n]+不(?:予)?考虑)/g,"$1。");
  const parts=normalized.replace(/排除：(?=[。！？；;\n]|$)/g,"").replace(/(算|计入|认可|不符合|可接受)[，,]/g,"$1。").split(/[。！？；;\n]|[，,](?=只|仅|不|排除|必须|允许|平台|角色|职责|行业|相近|也|但是|但|纯|[^，,。]{1,12}(?:也叫|又称|也称为|等同于|同义词是|的别称是|也包括))/).map(x=>x.trim()).filter(Boolean);
  for(const part of parts){
    const p=part.replace(/^简历中有「(.+)」的实际职责或项目证据才算$/,"$1也算").replace(/[，,]/g,"、").replace(/^(?:但|但是|其中)(?=只|不|排除|仅)/,"");
    if(/不排除|不是不|不一定|除非|不要求|待核实|未注明/.test(p)){unresolved.push(part);continue;}
    const free=p.match(/^(?:不限|不限制)(平台|角色|岗位|职责|品类|技术|行业)$|^(平台|角色|岗位|职责|品类|技术|行业)(?:不限|不限制)$/);
    if(free){unrestricted.add((free[1]||free[2]).replace("岗位","角色"));continue;}
    const alias=p.match(/^(.{1,20}?)(?:也叫|又称|也称为|等同于|同义词是|的别称是|也包括)[：:\s]*(.+)$/);
    if(alias){synonyms.push([alias[1],split(alias[2]),part]);continue;}
    const negative=p.match(/^(?:排除(?:岗位|条件)?|不予考虑|不考虑|不接受|不计入|不包括|不含|不算|不认可)[：:为\s]*(.+)$/) ||
      p.match(/^(.+?)(?:的经历|经历|岗位|的)?(?:均|都|一律)?(?:不予考虑|不考虑|不算|不计入|不认可|不符合|不接受|不计|除外)$/);
    if(negative){
      const words=split(negative[1].replace(/^(?:仅限|只做|只负责|仅做|纯|仅从事|只从事)/,"").replace(/(?:的经历|岗位|经历|的不算|不算|不计入)$/,""));
      for(const w of words)ex.add(w.replace(/^纯/,""));
      if(!words.length)unresolved.push(part);
      continue;
    }
    if(/不予考虑|不考虑/.test(p)){unresolved.push(part);continue;}
    // 行业背景与销售类型是可替代的经历，不能拆成两个必须同时满足的维度。
    const alternatives=p.replace(/\s+/g,"").replace(/^(?:具备|具有|有过|有)/,"")
      .split(/或者|或|[\/／]/).map(w=>w.replace(/(?:工作)?(?:经验|经历)$/,""));
    const sales=/^(?:大客户|TOB|B2B|KA|企业客户)(?:销售)?$/i;
    if(alternatives.length>1 && alternatives.some(w=>sales.test(w)) &&
       alternatives.every(w=>sales.test(w)||/^(?:快消品?|快速消费品)(?:行业)?$/.test(w))){
      add("经历类型",alternatives.map(w=>sales.test(w)?w.replace(/销售$/,"")+"销售":w.replace(/行业$/,"")),"required");
      continue;
    }
    const near=p.match(/^(.+?)(?:等)?(?:相近业务|相近行业|类似业务)(?:也算|也认可|可以计入)$/);
    if(near){split(near[1].replace(/等$/,"")).forEach(w=>adj.add(w));continue;}
    const related=p.match(/^(?:允许|接受)?(?:相近业务|相关业务|相近行业)[：:为包括\s]*(.+)$/);
    if(related){split(related[1]).forEach(w=>adj.add(w));continue;}
    const explicit=p.match(/^(?:必须|限定|仅限)?(平台|角色|岗位|职责|品类|技术|行业|对象)(必须|辅助|限于|仅限|要求|为|限)?[：:\s]*(.+)$/);
    if(explicit && (explicit[2]||/[：:]/.test(p))){
      const name=explicit[1]==="岗位"?"角色":explicit[1];
      add(name,split(explicit[3].replace(/^(?:是|为)/,"")),explicit[2]==="辅助"?"supporting":"required");
      continue;
    }
    if(/不算|不计|不认可|不得|无需|没有|未从事|不能|不含|不接受|除外/.test(p)){
      unresolved.push(part);
      continue;
    }
    const contacts=p.match(/(?:平台|天猫|淘宝|京东)?小二|平台招商经理|平台经理/g)||[];
    const events=p.match(/大促活动|大促|双十一|双十二|618活动/g)||[];
    add("对接对象",contacts,"required");
    add("活动",events,"required");
    const ps=p.match(platforms)||[], rs=p.match(roles)||[], ds=p.match(duties)||[];
    const hard=/必须|一定要|仅限|只算|需具备/.test(p);
    add("平台",ps,"required");
    add("角色",rs,hard&&!ps.length?"required":"supporting");
    add("职责",ds,hard&&!ps.length?"required":"supporting");
    const sectors=p.match(/快速消费品|快消品?|跨境电商|直播电商|互联网|制造业|医疗器械|医疗|教育|金融|餐饮|零售|物流|房地产|汽车|游戏|SaaS/gi)||[];
    const products=p.match(/服饰|服装|女装|男装|童装|美妆|护肤品|母婴|食品|家居|数码|珠宝/g)||[];
    const tech=p.match(/\b(?:JavaScript|TypeScript|Java|Python|React|Vue|SQL|Golang|PHP)\b|C\+\+/gi)||[];
    add("行业",sectors,"required");
    add("品类",products,"required");
    add("技术",tech,"required");
    if(!contacts.length&&!events.length&&!ps.length&&!rs.length&&!ds.length&&!sectors.length&&!products.length&&!tech.length){
      const word=p.match(/^(.{1,16}?)(?:也算|可以计入|也认可|算数)$/);
      if(word)add("角色",[word[1]],"supporting");
      else unresolved.push(part);
    }
  }
  for(const [word,aliases,part] of synonyms){
    const dim=[...groups.values()].find(d=>d.concepts.includes(word));
    if(!dim){unresolved.push(part);continue;}
    dim.aliases=[...new Set([...dim.aliases,...aliases])].filter(w=>!dim.concepts.includes(w));
  }
  return {dims:[...groups.values()],ex:[...ex].filter(Boolean),adj:[...adj],unresolved,unrestricted};
}
function crParseNow(){
  if(!crModal.parsePending)return;
  crModal.parsePending=false;
  const d=crModal.draft;
  const {unresolved,unrestricted,...parsed}=crParseDescription(d.desc);
  if(crAbility(crModal.text)&&d.desc===crTemplate(crModal.text,"experience").desc){
    parsed.dims=crAbilityDims(crModal.text);
    parsed.ex=[];
    unresolved.length=0;
  }
  crModal.unresolved=unresolved;
  crModal.proposal=null;
  if(!parsed.dims.length && !parsed.ex.length && !parsed.adj.length && !unrestricted.size){
    crModal.parseNote="未提取到明确规则，保留现有设置。可写「平台：天猫；排除：客服」。";
    return;
  }
  if(!parsed.dims.length)parsed.dims=structuredClone(d.dims);
  else if(crModal.type==="experience" && !parsed.dims.some(dim=>dim.name==="经历类型")){
    const base=crTargetDimensions(crModal.text);
    const missing=base.filter(x=>!parsed.dims.some(y=>y.name===x.name) &&
      !x.concepts.some(w=>parsed.ex.includes(w)) && (x.name!=="对象"||!parsed.dims.some(y=>y.req==="required")));
    parsed.dims.unshift(...missing.filter(x=>x.req==="required"));
    parsed.dims.push(...missing.filter(x=>x.req!=="required"));
    if(!parsed.dims.some(x=>x.req==="required")){
      const primary=parsed.dims.find(x=>base.some(y=>y.name===x.name&&y.req==="required"));
      if(primary)primary.req="required";
    }
  }
  for(const dim of parsed.dims){
    const old=d.dims.find(x=>x.name===dim.name && x.concepts.some(w=>dim.concepts.includes(w)));
    if(old && crModal.protect)dim.aliases=[...new Set([...dim.aliases,...old.aliases])].filter(w=>!dim.concepts.includes(w));
  }
  for(const name of unrestricted){
    const dim=parsed.dims.find(x=>x.name===name);
    if(dim)dim.req="off";
    else unresolved.push(name+"不限");
  }
  if(crModal.protect && JSON.stringify(parsed)!==JSON.stringify({dims:d.dims,ex:d.ex,adj:d.adj})){
    crModal.proposal=parsed;
    crModal.parseNote="应用时将采用右侧解析结果。也可以选择保留手动设置。";
  }else{
    Object.assign(d,parsed);
    crModal.parseNote="已解析，可在右侧查看逐段匹配情况。";
  }
}
function crIndustryEnabled(d){
  return d.kind==="experience_presence" && /行业(?:差距|差异|跨度)(?:过大|太大|较大)的?\s*不(?:予考虑|考虑|接受)|按行业相关性判断/.test(d.desc);
}
function crPreviewPolicy(){
  const d={...crModal.draft,...crModal.proposal};
  const rows=[];
  const industry=crIndustryEnabled(d);
  const hints=industry?["仅目标行业","含相近行业","含可迁移的跨行业经验"]:["原文直接证据","同义说法也算","允许相近业务"];
  document.querySelectorAll("#cr-modal .cr-mode-s").forEach((el,i)=>el.textContent=hints[i]);
  if(industry)rows.push(["AI 行业相关性",[hints[["strict","standard","loose"].indexOf(d.mode)]+"，自动判断未列出的行业。明确排除的经历不计入，缺证待核实。"]]);
  for(const dim of d.dims){
    if(dim.req==="off"){rows.push([dim.name,["不限"]]);continue;}
    rows.push([dim.req==="required"?(dim.name==="经历类型"?"满足其一":"必须满足"):"可作参考",[dim.name+" · "+dim.concepts.join(" 或 ")+(dim.aliases.length?"（也叫"+dim.aliases.join("、")+"）":"")]]);
  }
  if(d.ex.length)rows.push(["排除",d.ex]);
  if(d.adj.length)rows.push([d.mode==="loose"?"相近业务":"仅宽松时计入",d.adj]);
  if(d.kind==="skill"){
    const dim=d.dims[0];
    const box=document.querySelector("#cr-parsed");
    box.innerHTML="<strong>认定要求</strong><p>"+escape([...dim.concepts,...dim.aliases].join("、")||"请填写技能")+" · 任一满足</p><p>"+escape(d.options.proof)+"</p>";
    return;
  }
  if(d.kind==="education")return;
  const box=document.querySelector("#cr-parsed");
  if(!box)return;
  box.innerHTML='<strong>'+(crModal.proposal?"待确认的解析结果":"解析结果")+'</strong><span class="cr-state">'+(d.en?"草稿已启用":"仅预览 · 未应用到筛选")+'</span>'+
    rows.map(([name,words])=>'<div class="cr-parsed-line"><span>'+escape(name)+'</span><b>'+escape(words.join("、")||"未填写")+'</b></div>').join("")+
    (crModal.unresolved?.length?'<p class="cr-mini">需人工核对 · '+escape(crModal.unresolved.join("；"))+'</p>':"")+
    (crModal.proposal?'<div class="cr-choice"><button type="button" class="cr-pill" data-cr-adopt>采用解析结果</button><button type="button" class="cr-pill" data-cr-keep>保留手动设置</button></div>':"");
}
function crResetParser(protect){
  clearTimeout(crModal.previewTimer);
  Object.assign(crModal,{protect,parsePending:false,proposal:null,parseNote:"",unresolved:[]});
}
function crQueueParse(){
  clearTimeout(crModal.previewTimer);
  crModal.controller?.abort();
  crModal.previewSeq++;
  crModal.parsePending=true;
  const hint=document.querySelector("#cr-parse-note");
  hint.textContent="正在解析描述…";
  crModal.previewTimer=setTimeout(crRefreshDescription,360);
}
function crRefreshDescription(){
    clearTimeout(crModal.previewTimer);
    crParseNow();
    // Keep the textarea node, selection and undo history while replacing the derived controls.
    const area=document.querySelector("#cr-tags");
    document.querySelector("#cr-synonyms").innerHTML=crSynonymsHtml(crModal.draft);
    area.innerHTML=crTagsHtml(crModal.draft);
    document.querySelector("#cr-adv-body").innerHTML=xpRuleFieldsHtml(crModal.draft);
    document.querySelector("#cr-parse-note").textContent=crModal.parseNote;
    crPreviewRun();

}
function crTagsHtml(d){
  const must=d.dims.filter(x=>x.req==="required").flatMap(x=>[...x.concepts,...x.aliases]);
  const conflict=d.ex.filter(w=>must.some(x=>x.includes(w)||w.includes(x)));
  return (conflict.length?'<div class="cr-warn">请核对同时要求和排除的词：'+escape(conflict.join("、"))+'</div>':"")+
    d.dims.map((dim,i)=>crTagRow(dim.name+" "+({required:"必须",supporting:"辅助",off:"不限"})[dim.req],dim.concepts,"dim:"+i,dim.req)).join("")+
    crTagRow("排除岗位",d.ex,"ex","off");
}

function crOpenModal(id, text, category) {
  if (!id) return;
  const saved = crRuleFor(id);
  crResetParser(Boolean(saved));
  crModal.explicitOff=false;
  crModal.previewSeq++;
  const type = saved?.kind==="experience_presence" && !crHasDuration(text) ? "experience" : crType(text);
  crModal.sample=0;
  crModal.resume="";
  crModal.open = true;
  crModal.id = id;
  crModal.text = text;
  crModal.category = category || "core";
  crModal.type = type;
  // 已有配置完整回显；没有配置时默认沿用原认定（草稿未启用），不因打开弹窗就启用
  crModal.draft = saved ? JSON.parse(JSON.stringify(saved)) : { en: false, ...crTemplate(text, type), _template: true };
  if(!saved && type==="experience" && crModal.draft.desc.startsWith("负责天猫")){
    crModal.parsePending=true;
    crParseNow();
  }
  crModal.baseline = JSON.stringify(crModal.draft);
  crRenderModal();
}
function crCloseModal(force) {
  if (!crModal.open || (crSaving && !force)) return;
  if (!force && JSON.stringify(crModal.draft) !== crModal.baseline) {
    if (typeof window.confirm === "function" && !window.confirm("当前条件的高级认定规则有未应用的修改，确定放弃并关闭？")) return;
  }
  crModal.open = false;
  clearTimeout(crModal.previewTimer);
  crModal.controller?.abort();
  const dlg = document.querySelector("#cr-modal");
  if (dlg) dlg.close();
}
let crSaving=false;
async function crApplyDraft() {
  if(crSaving)return;
  if (!crModal.draft) return;
  crParseNow();
  const d=structuredClone({...crModal.draft,...crModal.proposal});
  if(crModal.type!=="generic" && !crModal.explicitOff)d.en=true;
  if(crPresence(crModal.text)||crModal.draft.kind==="experience_presence")d.kind="experience_presence";
  else if(!["skill","education"].includes(d.kind))delete d.kind;
  const invalid=message=>{
    const note=document.querySelector("#cr-modal .cr-foot-note");
    note.textContent=message;
    note.classList.add("cr-warn");
    note.setAttribute("role","alert");
  };
  if(d.en){
    if(d.kind==="skill"&&!d.dims[0].concepts.length)return invalid("请填写认定关键词");
    if(!d.dims.length || d.dims.length>16)return invalid("请设置 1 至 16 个维度");
    if(d.desc.length>2000)return invalid("说明不能超过 2000 字");
    const names=new Set();
    for(const dim of d.dims){
      if(!dim.name.trim() || names.has(dim.name))return invalid("维度名称不可为空或重复");
      names.add(dim.name);
      dim.aliases=dim.aliases.filter(w=>!dim.concepts.includes(w));
      if(!dim.concepts.length && !dim.aliases.length)return invalid("请为「"+dim.name+"」填写关键词");
    }
    if([d.ex,d.adj,...d.dims.flatMap(x=>[x.concepts,x.aliases])].some(a=>a.length>32))
      return invalid("每组最多 32 个关键词");
    const words=d.dims.filter(x=>x.req!=="off").flatMap(x=>[...x.concepts,...x.aliases]);
    const conflict=d.ex.filter(w=>words.some(m=>m.includes(w)||w.includes(m)));
    if(conflict.length)return invalid("「"+conflict[0]+"」同时被认定和排除，请修改后应用");
    d.ver=(crRuleFor(crModal.id)?.ver||0)+1;
  }
  const previous=crRuleFor(crModal.id);
  crRuleSet(crModal.id, d.en ? d : null);
  const row=condRows(crModal.category).find(r=>r.condition_id===crModal.id);
  const oldText=row.recognizedText;
  row.recognizedText=row.text;
  const dialog=document.querySelector("#cr-modal");
  crSaving=true;
  dialog.inert=true;
  try {
    if(!await crSaveSettings())throw Error("保存已取消，认定规则未生效");
    crCloseModal(true);
  } catch(error) {
    row.recognizedText=oldText;
    crRuleSet(crModal.id,previous);
    invalid("认定规则未生效，请重试。"+error.message);
  } finally {
    crSaving=false;
    dialog.inert=false;
  }
}
function crResetDraft() {
  crResetParser(false);
  crModal.explicitOff=true;
  crModal.draft = { en: false, ...crTemplate(crModal.text, crModal.draft.kind==="experience_presence"?"presence":crModal.type), _template: true };
  crRenderModal();
}

/* ---------------- 预览 ---------------- */
function crSample(){
  if(crModal.draft.kind==="skill"){
    const word=crModal.draft.dims[0].concepts[0]||"";
    return crModal.sample?"技能清单："+word:"项目职责：使用"+word+"完成日常业务，定期分析数据并优化执行方案。";
  }
  if(crModal.draft.kind==="education"){
    const o=crModal.draft.options;
    return ["最高学历 · "+(o.form==="不限"?"全日制":o.form)+o.minimum+" · "+(o.graduation==="在读"?"在读":"已毕业"),
      "最高学历 · "+o.minimum,"最高学历 · "+(o.form==="非全日制"?"全日制":"非全日制")+o.minimum+" · 已毕业"][crModal.sample];
  }
  if(crModal.draft.kind==="experience_presence"){
    const subject=crSubject(crModal.text);
    if(crAbility(crModal.text)){
      if(/GMV/i.test(subject)&&/利润/.test(subject)&&/数据分析/.test(subject))
        return crModal.sample?"示例公司 · 运营助理\n负责店铺数据分析，整理转化率与客单价周报。":
          "示例公司 · 电商运营\n将季度 GMV 目标拆解至各月和渠道，将利润目标拆解至各品类，按周分析转化率、毛利率和投放成本，调整预算。";
      return crModal.sample?"示例公司 · 项目助理\n整理项目资料，未注明具体职责。":"示例公司 · 项目负责人\n独立负责"+crAbilityDims(crModal.text).map(d=>d.concepts[0]).join("、")+"，完成项目交付。";
    }
    if(crModal.sample)return "示例公司 · 项目助理\n只负责整理会议纪要，未说明具体项目职责。";
    if(subject.includes("天猫")&&subject.includes("小二")&&subject.includes("大促"))
      return "示例公司 · 天猫运营\n直接对接天猫小二争取会场资源，负责双十一大促活动报名、执行和复盘。";
    return "示例公司 · 项目负责人\n实际负责"+subject+"，独立完成方案制定、落地执行和复盘。";
  }
  const target=crModal.text.replace(/\s/g,"").replace(/至少|不超过|相关|经验|以上|以内|[≥≤>=<\s]|\d+(?:年|个月)/g,"");
  if(crModal.sample)return "示例公司 运营专员 2021.01-2023.12\n全程负责"+target+"工作";
  return "示例公司 "+(target.includes("天猫")?"天猫店长":target)+" 2021.01-2022.06\n全程负责"+target+"及活动推广\n样本公司 电商运营 2022.07-2023.06\n负责店铺推广，未注明平台\n演示公司 线下导购 2023.07-2024.02\n仅从事线下门店销售";
}
async function crPreviewRun(){
  const body=document.querySelector("#cr-preview-body");
  if(!body||!crModal.open)return;
  clearTimeout(crModal.previewTimer);
  const seq=++crModal.previewSeq;
  crModal.controller?.abort();
  crModal.controller=new AbortController();
  crParseNow();
  crPreviewPolicy();
  const draft={...crModal.draft,...crModal.proposal,en:true};
  if(crPresence(crModal.text))draft.kind="experience_presence";
  const resume=crModal.resume||crSample();
  if(!draft.dims.length || draft.dims.some(x=>!x.concepts.length&&!x.aliases.length)){
    body.textContent="请为每个维度填写关键词或等价表达，再查看试算结果。";
    return;
  }
  if(draft.mode!=="loose")draft.adj=[];
  const note=document.querySelector(".cr-right-head p");
  note.textContent="按实际筛选规则试算 · 不影响筛选记录";
  body.textContent="正在逐段核对职责和任职时间…";
  try{
    const result=await api("/api/experience",{method:"POST",headers:{"Content-Type":"application/json","X-Workbench":"local-ui"},
      signal:crModal.controller.signal,body:JSON.stringify({action:"preview_condition",job_id:state.job,
        text:crModal.text,draft,resume})});
    if(seq!==crModal.previewSeq || !body.isConnected)return;
    if(["experience_presence","education","skill"].includes(draft.kind)){
      const st=result.status;
      const ai=result.method==="experience_presence_ai";
      note.textContent=draft.kind==="skill"?"技能证据核验 · 与实际筛选共用规则":draft.kind==="education"?"学历证据核验 · 与实际筛选共用规则":ai?"AI 语义判定 · 按实际职责核验":"暂未完成语义核验";
      const style=st==="PASS"?"on":st==="FAIL"?"off":"warn";
      const label={PASS:"符合",FAIL:"不符合",UNKNOWN:"待核实"}[st]||"待核实";
      body.innerHTML='<div class="cr-pv-sum is-'+style+'"><div class="cr-pv-label">'+label+
        '</div><p>'+escape(result.reason)+'</p></div><div class="cr-pv-row"><strong>'+
        (crModal.resume?"试用简历":"模拟简历")+'</strong><p class="cr-pv-text">'+escape(resume)+'</p></div>'+
        (result.evidence||[]).map(e=>'<div class="cr-pv-row"><strong>判定依据</strong><p class="cr-pv-reason">'+escape(e.quote)+'</p></div>').join("");
      return;
    }
    const failed=result.segments.some(r=>/AI 认定失败|未启用模型/.test(r.reason));
    note.textContent=failed?"部分经历未能完成语义核验 · 仅供参考":
      (result.ai_used?"AI 语义判定":"本地规则判定")+" · 与实际筛选共用认定规则";
    const compare=document.querySelector("#cr-alias-compare");
    if(compare)compare.textContent=result.segments.map((row,i)=>
      "经历 "+(i+1)+" · 仅关键词 "+(row.literal_hits.join("、")||"无")+" → 含等价表达 "+(row.hits.join("、")||"无")).join(" ／ ");
    if(!result.segments.length){body.textContent="未识别到工作经历，请提供公司、岗位和起止年月。";return;}
    const {status,confirmed_months:lo,possible_months:hi,rule,segments}=result;
    const keywords=[...new Set(draft.dims.filter(dim=>dim.req!=="off").flatMap(dim=>[...dim.concepts,...dim.aliases]))];
    const explain=row=>{
      const contains=word=>row.text.toLowerCase().includes(word.toLowerCase());
      const hits=keywords.filter(contains);
      const excluded=draft.ex.filter(contains);
      return [hits.length?"字面命中 "+hits.join("、"):"未命中关键词",
        excluded.length?"排除词 "+excluded.join("、"):"",
        row.missing.length?"缺少 "+row.missing.join("、"):""].filter(Boolean).join(" · ");
    };
    const conflict=segments.some(r=>r.decision==="CONFLICT");
    const style=conflict?"conflict":status==="PASS"?"on":status==="FAIL"?"off":"warn";
    const label=conflict?"存在冲突":({PASS:"符合",FAIL:"不符合",UNKNOWN:"待核实"})[status];
    const need=Array.isArray(rule.value)?rule.value[1]:rule.value;
    const min=rule.operator==="gte";
    body.innerHTML='<div class="cr-pv-sum is-'+style+'"><div class="cr-pv-label">'+label+(min&&lo<need?" · 还差 "+(need-lo)+" 个月":"")+
      '</div><div class="cr-pv-nums"><span>已确认 '+lo+' 个月</span><span>最多 '+(hi==null?"未知":hi+" 个月")+'</span><span>要求 '+(min?"≥":"≤")+need+' 个月</span></div></div>'+
      segments.map(r=>'<div class="cr-pv-row"><div class="cr-pv-head"><strong>'+escape(r.title||r.company||"经历")+' · '+(r.months??"未知")+' 个月</strong><span class="cr-tag is-'+(r.decision==="MATCH"?"on":r.decision==="NO_MATCH"?"off":"warn")+'">'+
      ({MATCH:"计入 "+r.counted+" 个月",NO_MATCH:"不计入",CONFLICT:"冲突",UNKNOWN:"待核实"})[r.decision]+'</span></div><div class="cr-pv-text">'+escape(r.text)+'</div><div class="cr-pv-reason">'+escape(r.reason)+'<br>'+escape(explain(r))+'</div></div>').join("");
  }catch(err){
    if(seq!==crModal.previewSeq || !crModal.open || !body.isConnected)return;
    if(draft.kind==="experience_presence" && /认定类型或选项无效|经验标准或逐段证据格式不正确|请填写可解析的经验年限/.test(err.message)){
      body.textContent="当前服务尚未加载无年限经验判定，请重启工作台后再试。";
      return;
    }
    if(!err.message.includes("经验标准或逐段证据格式不正确")){
      body.textContent=err.message;
      return;
    }
    // Older servers reject preview_condition. Keep literal matches separate from engine findings.
    const words=[...new Set(draft.dims.filter(d=>d.req!=="off").flatMap(d=>[...d.concepts,...d.aliases]))];
    const hits=list=>list.filter(word=>resume.includes(word)).join("、")||"无";
    body.innerHTML='<div class="cr-warn">当前服务未能试算月份，请重启工作台服务后重试。</div>'+
      '<div class="cr-pv-row"><strong>模拟简历 · 仅对照文字</strong><p>出现的关键词 · '+escape(hits(words))+
      '</p><p>出现的排除词 · '+escape(hits(draft.ex))+'</p><p class="cr-mini">未作经历判定，不计入正式筛选。</p></div>';
  }
}

/* ---------------- 弹窗渲染 ---------------- */
function crTagRow(label, words, key, dimReq, hint, map) {
  return '<div class="cr-tagrow">' +
    '<span class="cr-taglabel">' + escape(label) + "</span>" +
    '<div class="cr-tags">' +
      words.map((w, i) => '<span class="cr-tag is-' + (dimReq === "required" ? "on" : dimReq === "off" ? "off" : "supporting") + '">' +
        '<span class="cr-tag-text" data-cr-edit="' + key + ":" + (map ? map[i] : i) + '" tabindex="0">' + escape(w) + "</span>" +
        '<button type="button" data-cr-del="' + key + ":" + (map ? map[i] : i) + '" aria-label="删除 ' + escape(w) + '">×</button></span>').join("") +
      '<button type="button" class="cr-tag-add" data-cr-add="' + key + '" data-cr-req="' + (dimReq || "supporting") + '">+</button>' +
    "</div>" +
    (hint ? '<span class="cr-taghint">' + escape(hint) + "</span>" : "") +
  "</div>";
}
function crRenderModal() {
  const d = crModal.draft;
  if (!d) return;
  crParseNow();
  const typeLabel=crAbility(crModal.text)?"能力类":d.kind==="experience_presence"?"经验类 · 不限年限":crTypeLabel[crModal.type]||"通用条件";
  let dlg = document.querySelector("#cr-modal");
  if (!dlg) {
    dlg = document.createElement("dialog");
    dlg.id = "cr-modal";
    dlg.className = "cr-dialog";
    document.body.appendChild(dlg);
  }
  const expanded=dlg.open && dlg.querySelector(".cr-adv")?.open;
  const scroll=dlg.open?dlg.querySelector(".cr-left")?.scrollTop||0:0;
  dlg.innerHTML =
    '<div class="cr-head">' +
      '<div class="cr-head-left"><span class="cr-head-icon" aria-hidden="true">⚙</span><strong>高级编辑</strong>' +
        '<span class="cr-head-sep">|</span><span class="cr-head-text">' + escape(crModal.text) + "</span>" +
        '<span class="cr-type">' + escape(typeLabel) + "</span></div>" +
      '<div class="cr-head-right"><label class="cr-switch"><input type="checkbox" data-cr-en ' + (d.en ? "checked" : "") + '><span class="cr-switch-track" aria-hidden="true"></span><span>自定义认定</span></label>' +
        '<button type="button" class="cr-close" data-cr-close aria-label="关闭">×</button></div>' +
    "</div>" +
    '<div class="cr-body">' +
      '<div class="cr-left">' +
        '<section class="cr-card">' +
          '<div class="cr-card-head"><h3>哪些经历算？</h3><button type="button" class="cr-pill" data-cr-draft>✦ 帮我起草</button></div>' +
          '<textarea id="cr-desc" aria-label="哪些经历算" rows="5" placeholder="例如，必须做过天猫运营，店长也算。店长也叫店铺负责人。只做客服或美工的不算。">' + escape(d.desc || "") + "</textarea>" +
          '<div class="cr-parse-actions"><p id="cr-parse-note" class="cr-mini" role="status">'+escape(crModal.parseNote||"直接写哪些算、哪些不算，系统会自动解析。")+'</p>'+
          '<button type="button" class="cr-btn is-primary" data-cr-parse>一键解析</button></div>'+
          '<div id="cr-synonyms">'+crSynonymsHtml(d)+"</div>"+
        "</section>" +
        '<section class="cr-card">' +
          '<h3>认定范围</h3>' +
          '<div class="cr-modes">' +
            [["strict", "严格", "原文直接证据"], ["standard", "标准（推荐）", "同义说法也算"], ["loose", "宽松", "允许相近业务"]].map(([v, t, s]) =>
              '<label class="cr-mode' + (d.mode === v ? " is-on" : "") + '"><input type="radio" name="cr-mode" value="' + v + '" data-cr-mode ' + (d.mode === v ? "checked" : "") + ">" +
              '<span class="cr-mode-t">' + t + '</span><span class="cr-mode-s">' + s + "</span></label>").join("") +
          "</div>" +
          '<details class="cr-adv"><summary>手动微调 <span>可选，解析有偏差时再修改</span></summary>' +
            '<div id="cr-tags">'+crTagsHtml(d)+'</div>'+
            '<div class="cr-adv-body" id="cr-adv-body">' + (typeof xpMoreSettingsHtml === "function" ? xpMoreSettingsHtml(d) : "") + "</div>" +
          "</details>" +
        "</section>" +
      "</div>" +
      '<aside class="cr-right">' +
        '<div class="cr-right-head"><div><strong>认定效果预览</strong><p>模拟简历 · 按实际筛选规则试算，不影响筛选记录</p></div>' +
          '<span class="cr-pv-tools"><button type="button" class="cr-pill" data-cr-resample>⟳ 换个示例</button></span></div>' +
        '<div id="cr-parsed"></div>'+
        '<div id="cr-preview-body" class="cr-preview-body">' + "正在试算…" + "</div>" +
        '<button type="button" class="cr-outline" data-cr-try>试一段简历</button>' +
      "</aside>" +
    "</div>" +
    '<div class="cr-foot">' +
      '<button type="button" class="cr-ghost" data-cr-reset>⟲ 恢复默认</button>' +
      '<div class="cr-foot-right"><span class="cr-foot-note">应用时将一并保存当前岗位的筛选设置</span>' +
        '<button type="button" class="cr-btn" data-cr-close>取消</button>' +
        '<button type="button" class="cr-btn is-primary" data-cr-apply>应用并保存</button></div>' +
    "</div>";
  if(crAbility(crModal.text)){
    dlg.querySelector(".cr-card-head h3").textContent="哪些证据能证明能力？";
    const desc=dlg.querySelector("#cr-desc");
    desc.setAttribute("aria-label","能力认定说明");
    desc.placeholder="说明需要哪些实际工作成果或项目证据";
  }
  if(d.kind==="skill")dlg.querySelector(".cr-left").innerHTML=crSkillHtml(d);
  if(d.kind==="education"){
    dlg.querySelector(".cr-left").innerHTML=crEducationHtml(d.options);
    dlg.querySelector("#cr-parsed").innerHTML="<strong>认定要求</strong><p>"+escape(crEducationSummary(d.options))+"</p>";
  }
  if(crModal.type==="generic"){
    dlg.querySelector(".cr-body").innerHTML='<section class="cr-card"><h3>通用条件</h3><p>默认沿用原有证据要求。如果这条要求描述实际工作或项目经历，可以按经验编辑。</p>'+
      (crHasDuration(crModal.text)?"":'<button type="button" class="cr-pill" data-cr-presence>按无年限经验编辑</button>')+'</section>';
    dlg.querySelector(".cr-switch").remove();
    dlg.querySelector("[data-cr-apply]").disabled=!crRuleFor(crModal.id);
    dlg.querySelector("[data-cr-reset]").disabled=!crRuleFor(crModal.id);
  }else{
    if(crModal.resume){
      const box=document.createElement("textarea");
      box.placeholder=crModal.draft.kind==="skill"?"粘贴脱敏技能或项目描述":crModal.draft.kind==="education"?"粘贴脱敏教育记录，如全日制大专，已毕业":"请粘贴脱敏经历，已配置 AI 时将发送给模型判定";box.rows=6;box.value=crModal.resume;
      box.oninput=()=>{crModal.resume=box.value;clearTimeout(crModal.previewTimer);crModal.previewTimer=setTimeout(crPreviewRun,800);};
      dlg.querySelector("[data-cr-try]").replaceWith(box);
    }
    if(dlg.querySelector(".cr-adv"))dlg.querySelector(".cr-adv").open=!!expanded;
    dlg.querySelector(".cr-left").scrollTop=scroll;
    crPreviewRun();
  }
  if (!dlg.open) dlg.showModal();
}

/* 更多设置：复用原有经验认定标准的维度结构，与 experience.js 共用同一份规则数据 */
function xpMoreSettingsHtml(rule) {
  if (typeof xpRuleFieldsHtml === "function") return xpRuleFieldsHtml(rule);
  return '<p class="cr-mini">更多设置不可用</p>';
}

/* 维度 / 排除条件（更多设置）—— 与 experience.js 的维度结构保持同一份数据 */
const crDimNames = ["平台", "角色", "职责", "行业", "对象"];
function crSynonymsHtml(rule){
  const rows=rule.dims.map((dim,i)=>dim.req==="off"?"":
    '<label class="cr-word-row"><span>'+escape(dim.name)+'</span><b>'+escape(dim.concepts.join("、")||"待补充")+'</b>'+
    '<input aria-label="'+escape(dim.name)+'同义词" data-cr-dimalias="'+i+'" value="'+escape(dim.aliases.join("、"))+'" placeholder="补充同义词或简称"></label>').join("");
  return '<div class="cr-word-title"><strong>补充同义词</strong><span>选填 · 多个词用逗号分隔</span></div>'+
    (rows?'<div class="cr-words"><div class="cr-word-row"><span>维度</span><span>识别出的原词</span><span>同义词</span></div>'+rows+'</div>':'<p class="cr-mini">请在上方写明岗位或职责，解析后可补充同义词。</p>');
}
function xpRuleFieldsHtml(rule) {
  const dims = rule.dims || [];
  const row = (d, i) => '<div class="cr-dimrow" data-cr-dim="' + i + '">' +
    '<select data-cr-dimfield="name" class="cr-dimname">' + [...new Set([...crDimNames, d.name])].map(n =>
      '<option value="' + escape(n) + '"' + (n === d.name ? " selected" : "") + ">" + escape(n) + "</option>").join("") + "</select>" +
    '<div class="cr-dimseg" role="group">' + [["required", "必须满足"], ["supporting", "辅助判断"], ["off", "不限制"]].map(([v, t]) =>
      '<button type="button" class="' + (d.req === v ? "is-on" : "") + '" data-cr-dimreq="' + v + '">' + t + "</button>").join("") + "</div>" +
    '<button type="button" class="cr-iconbtn" data-cr-dimdel="' + i + '" title="删除维度">✕</button>' +
    '</div>';
  return '<div class="cr-settings-title"><strong>调整认定要求</strong><button type="button" class="cr-pill" data-cr-adddim>＋ 添加维度</button></div>'+
    '<div class="cr-dimlist">'+dims.map(row).join("")+'</div>'+
    '<div class="cr-pair">'+
    '<label>相近业务 · 仅宽松模式生效<input data-cr-adj value="'+escape(rule.adj.join("、"))+'" placeholder="如 京东自营"></label></div>'+
    '<details class="cr-alias"><summary>对比等价表达命中情况</summary><p id="cr-alias-compare"></p></details>';
}

/* ---------------- 事件处理（统一用委托，挂在 document 上） ---------------- */
(function () {
  function commitDraft() {
    const d = crModal.draft;
    if (!d) return;
    const ta = document.querySelector("#cr-desc");
    if (ta && d.desc!==ta.value) {
      d.desc=ta.value;
      crModal.parsePending=true;
    }
    crModal.draft = d;
  }
  function tagList(k) {
    const [k0, k1] = String(k).split(":");
    const d = crModal.draft;
    if (k0 === "ex") return d.ex || (d.ex = []);
    if (k0 === "dim") { const dim = d.dims[Number(k1)]; return dim ? [...dim.concepts, ...dim.aliases] : []; }
    return [];
  }
  document.addEventListener("compositionend",event=>{
    if(crModal.open && event.target.id==="cr-desc"){
      crModal.draft.desc=event.target.value;
      crQueueParse();
    }
  });
  document.addEventListener("input", event => {
    if (!crModal.open || !event.target.closest("#cr-modal")) return;
    const t = event.target;
    if(t.id==="cr-desc"){
      crModal.draft.desc=t.value;
      crModal.draft._template=false;
      if(!event.isComposing)crQueueParse();
      else clearTimeout(crModal.previewTimer);
      return;
    }
    if(t.dataset.skill){
      const words=[...new Set(t.value.split(/[,，、;；]/).map(v=>v.trim()).filter(Boolean))];
      if(t.dataset.skill==="ex")crModal.draft.ex=words;
      else crModal.draft.dims[0][t.dataset.skill]=words;
      clearTimeout(crModal.previewTimer);
      crModal.previewTimer=setTimeout(crPreviewRun,300);
      return;
    }
    if(!t.matches("[data-cr-adj],[data-cr-dimalias]"))return;
    crModal.protect=true;
    if(crModal.parsePending)crParseNow();
    const split=()=>[...new Set(t.value.split(/[,，、\n；;]/).map(x=>x.trim()).filter(Boolean))];
    if(t.hasAttribute("data-cr-dimalias")){
      const dim=crModal.draft.dims[Number(t.dataset.crDimalias)];
      dim.aliases=split();
      const proposed=crModal.proposal?.dims.find(x=>x.name===dim.name && x.concepts.some(w=>dim.concepts.includes(w)));
      if(proposed)proposed.aliases=[...dim.aliases];
    }
    if(t.hasAttribute("data-cr-adj")){
      crModal.draft.adj=split();
      if(crModal.proposal)crModal.proposal.adj=split();
    }
    // 实时刷新预览
    clearTimeout(crModal.previewTimer);
    crModal.previewTimer = setTimeout(crPreviewRun, 550);
  });
  document.addEventListener("change", event => {
    if (!crModal.open || !event.target.closest("#cr-modal")) return;
    const t = event.target;
    if(t.hasAttribute("data-proof")){crModal.draft.options.proof=t.value;crRenderModal();return;}
    if(t.dataset.edu){
      const d=crModal.draft,o=d.options,key=t.dataset.edu;
      o[key]=t.value;
      if(crLevels.indexOf(o.minimum)>crLevels.indexOf(o.maximum))o[key==="minimum"?"maximum":"minimum"]=t.value;
      d.desc=crEducationSummary(o);
      d.dims[0].concepts=[o.minimum];
      crRenderModal();
      return;
    }
    if(t.id==="cr-desc")return;
    crParseNow();
    if (t.hasAttribute("data-cr-en")) { crModal.explicitOff=!t.checked; crModal.draft.en = t.checked; crRenderModal(); return; }
    if (t.hasAttribute("data-cr-mode")) { crModal.draft.mode = t.value; crRenderModal(); return; }
    if (t.dataset?.crDimfield === "name") {
      const i = Number(t.closest("[data-cr-dim]").dataset.crDim);
      crModal.protect=true;
      if (crModal.draft.dims[i]) crModal.draft.dims[i].name = t.value;
      crRenderModal();
      return;
    }
  });
  document.addEventListener("click", event => {
    if (!crModal.open) return;
    const dlg = event.target.closest("#cr-modal");
    if (!dlg) return;
    if (!crModal.draft) return;
    const t = event.target;
    if(t.closest("[data-cr-presence]")){
      crModal.type="experience";
      crModal.draft={en:false,...crTemplate(crModal.text,"presence")};
      crRenderModal();
      return;
    }
    if(t.closest("[data-cr-parse]")){
      commitDraft();
      crModal.parsePending=true;
      crRefreshDescription();
      return;
    }
    if (t.closest("[data-cr-close]")) { crCloseModal(); return; }
    if (t.closest("[data-cr-reset]")) { crResetDraft(); return; }
    if (t.closest("[data-cr-apply]")) { commitDraft(); crApplyDraft(); return; }
    if (t.closest("[data-cr-mode]") && t.closest("label")) { return; }
    if(t.closest("[data-cr-adopt],[data-cr-keep]")){
      const adopt=t.closest("[data-cr-adopt]");
      if(adopt)Object.assign(crModal.draft,crModal.proposal);
      crResetParser(true);
      crModal.parseNote=adopt?"已采用解析结果":"已保留手动设置";
      crRenderModal();
      return;
    }
    if(t.closest("[data-cr-add],[data-cr-del],[data-cr-edit],[data-cr-adddim],[data-cr-dimdel],[data-cr-dimreq]")){
      if(crModal.parsePending){crParseNow();crRenderModal();return;}
      crModal.protect=true;
    }
    if(t.closest("[data-cr-draft]")){
      crSuggest(t.closest("[data-cr-draft]"));
      return;
    }
    // 标签新增
    const addBtn = t.closest("[data-cr-add]");
    if (addBtn) {
      commitDraft();
      const key = addBtn.dataset.crAdd, req = addBtn.dataset.crReq || "supporting";
      const status = document.querySelector("#cr-tagstatus");
      const put = value => {
        const v = String(value || "").trim();
        if (!v) return;
        const d = crModal.draft;
        if (key === "ex") { d.ex = d.ex || []; if (!d.ex.includes(v)) d.ex.push(v); }
        else {
          const i = Number(String(key).split(":")[1]); const dim = d.dims[i] ||= {name:"角色",req:"supporting",concepts:[],aliases:[]};
          // 精确去重：同一关键词只保留一次；短的更宽泛的词不因为被长词包含而丢弃
          const all = [...dim.concepts, ...dim.aliases];
          if (all.some(x => x === v)) return;
          dim.concepts.push(v);
          if (req === "required") dim.req = "required";
        }
      };
      const value = window.prompt("输入关键词（多个用顿号或逗号分隔）", "");
      if(value===null)return;
      const words=value.split(/[,，、\n；;]/).map(x=>x.trim()).filter(Boolean);
      if(!words.length)return alert("关键词不能为空");
      words.forEach(put);
      crRenderModal();
      return;
    }
    // 标签删除
    const del = t.closest("[data-cr-del]");
    if (del) {
      commitDraft();
      const [key, dimIndex, offset] = del.dataset.crDel.split(":"); const raw=offset??dimIndex;
      const i = Number(raw); const d = crModal.draft;
      if (key === "ex") { d.ex.splice(i, 1); }
      else if (key === "dim") { const dim = d.dims[Number(dimIndex)]; if (dim) { if (i < dim.concepts.length) dim.concepts.splice(i, 1); else dim.aliases.splice(i - dim.concepts.length, 1); } }
      crRenderModal();
      return;
    }
    // 标签编辑：双击/点击文字修改
    const ed = t.closest("[data-cr-edit]");
    if (ed) {
      commitDraft();
      const [key, dimIndex, offset] = ed.dataset.crEdit.split(":"); const raw=offset??dimIndex;
      const i = Number(raw); const d = crModal.draft;
      let old = "", set = v => {};
      if (key === "ex") { old = d.ex[i] || ""; set = v => { d.ex[i] = v; }; }
      else if (key === "dim") { const dim = d.dims[Number(dimIndex)]; old = dim?.concepts?.[i] || ""; set = v => { if (dim) dim.concepts[i] = v; }; }
      const value = window.prompt("修改关键词", old);
      if (value !== null && String(value).trim()) { if(tagList(key+":"+dimIndex).includes(value.trim()))return; set(value.trim()); crRenderModal(); }
      return;
    }
    // 更多设置：添加/删除维度、维度要求切换
    if (t.closest("[data-cr-adddim]")) {
      commitDraft();
      const used = new Set((crModal.draft.dims || []).map(x => x.name));
      const name=prompt("维度名称",crDimNames.find(n=>!used.has(n))||"自定义维度")?.trim();
      if(!name || used.has(name))return;
      crModal.draft.dims.push({ name, req: "supporting", concepts: [], aliases: [] });
      crRenderModal();
      return;
    }
    const dimdel = t.closest("[data-cr-dimdel]");
    if (dimdel) { commitDraft(); crModal.draft.dims.splice(Number(dimdel.dataset.crDimdel), 1); crRenderModal(); return; }
    const dimreq = t.closest("[data-cr-dimreq]");
    if (dimreq) {
      commitDraft();
      const i = Number(dimreq.closest("[data-cr-dim]").dataset.crDim);
      if (crModal.draft.dims[i]) crModal.draft.dims[i].req = dimreq.dataset.crDimreq;
      crRenderModal();
      return;
    }
    if (t.closest("[data-cr-resample]")) { crModal.resume=""; crModal.sample=(crModal.sample+1)%(crModal.draft.kind==="education"?3:2); crRenderModal(); return; }
    if (t.closest("[data-cr-try]")) {
      const box=document.createElement("textarea");
      box.placeholder=crModal.draft.kind==="skill"?"粘贴脱敏技能或项目描述":crModal.draft.kind==="education"?"粘贴脱敏教育记录，如全日制大专，已毕业":"请粘贴脱敏经历，已配置 AI 时将发送给模型判定";box.rows=6;box.value=crModal.resume;
      box.oninput=()=>{crModal.resume=box.value;clearTimeout(crModal.previewTimer);crModal.previewTimer=setTimeout(crPreviewRun,800);};
      t.closest("button").replaceWith(box);box.focus(); return; }
  });

  // 弹窗外按 Esc / 点遮罩关闭时也走「未保存提示」
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && crModal.open && !document.querySelector("#cr-suggestion[open]")) { event.preventDefault(); crCloseModal(); }
  });
})();

function crEntries(){
  return workspace.job_requirements?.[requirementsKey(state.job)]||{};
}
function crPayloadIds(){
  const list=kind=>condRows(kind).filter(r=>r.text.trim()).map(r=>({id:r.condition_id,text:r.text.trim()}));
  return {core:list("core"),bonus:list("bonus")};
}
function crCommittedRules(){
  if(typeof workspace==="undefined" || !state.job)return {};
  const entry=crEntries(),rules={};
  const saved=[...(entry.core_requirements||[]),...(entry.bonus_items||[])];
  for(const row of [...(state.matrixCore||[]),...(state.matrixBonus||[])]){
    const id=row.condition_id;
    if(entry.condition_rules?.[id] && saved.some(r=>r.condition_id===id&&r.text===row.text.trim()))rules[id]=entry.condition_rules[id];
  }
  return rules;
}
function crVerifySnapshot(){
  const intended=crAllRules(), saved=crCommittedRules();
  const rules=state.plan?.parsing_metadata?.condition_rules || state.plan?.condition_rules || {};
  const ids=new Set([...Object.keys(intended),...Object.keys(saved),...Object.keys(rules)]);
  for(const id of ids){
    const rule=intended[id], applied=rules[id];
    if(crSaving || !rule || !saved[id] || !applied?.enabled || applied.version!==rule.ver ||
       applied.description!==rule.desc.trim() || applied.mode!==rule.mode ||
       (applied.kind || "experience")!==(rule.kind || "experience") ||
       JSON.stringify(applied.excluded_keywords)!==JSON.stringify(rule.ex) ||
       JSON.stringify(applied.adjacent_keywords)!==JSON.stringify(rule.adj) ||
       applied.dimensions?.length!==rule.dims.length || rule.dims.some((dim,i)=>{
         const actual=applied.dimensions[i];
         return actual.name!==dim.name.trim() || actual.requirement!==dim.req ||
           JSON.stringify(actual.concepts)!==JSON.stringify(dim.concepts) ||
           JSON.stringify(actual.aliases)!==JSON.stringify(dim.aliases);
       }) ||
       JSON.stringify(crNormalize({[id]:saved[id]})[id])!==JSON.stringify(rule))
      throw Error("高级认定规则未生效，请保存筛选设置并重新确认。");
  }
  if(crSaving)throw Error("正在保存认定规则，请稍后重试。");
  return ids.size;
}
function crFootCount(){
  const ids=[...(state.matrixCore||[]),...(state.matrixBonus||[])].filter(r=>r.text.trim()&&crRuleFor(r.condition_id));
  return '<span class="cond-dot is-core"></span> 已自定义 '+ids.length+' 条认定规则';
}
async function crSaveSettings(){
  if(!state.job)throw Error("请先选择岗位");
  const job=state.job;
  const snap=buildRequirementSnapshot({coreRows:condRows("core"),bonusRows:condRows("bonus")});
  if(state.pendingJd!=null)snap.raw_jd=state.pendingJd;
  snap.condition_rules={};
  for(const row of [...state.matrixCore,...state.matrixBonus]){
    const rule=crRuleFor(row.condition_id);
    if(!rule || !row.text.trim())continue;
    if(row.recognizedText && row.text!==row.recognizedText && !confirm("条件已修改，请确认原认定规则仍适用于「"+row.text+"」"))return;
    snap.condition_rules[row.condition_id]=rule;
  }
  const mode=activePolicyMode();
  if(isPolicyDirty()){
    snap.policy={decision_mode:mode,
      min_core_percent:Number(document.querySelector(mode==="matrix"?"#matrix-min-core":"#min-core")?.value??100),
      min_bonus_count:Number(document.querySelector("#min-bonus")?.value??0),
      min_bonus_percent:Number(document.querySelector("#matrix-min-bonus")?.value??40)};
  }
  if(Object.keys(crEntries().condition_rules||{}).some(id=>!snap.condition_rules[id]) &&
      !confirm("保存后将移除不再关联的原认定规则。确认继续吗？"))return;
  const saved=await post("/api/job-requirements",{job_id:job,expected_version:state.requirementVersion??crEntries().version??0,...snap});
  if(state.job!==job)return true;
  workspace.job_requirements[requirementsKey(job)]=saved;
  applyJobRequirementsToTasks(job,saved,"已保存筛选设置 · v"+saved.version);
  state.condNote="已保存筛选设置 · v"+saved.version;
  crRefreshFoot();
  return true;
}
document.addEventListener("click",async event=>{
  const btn=event.target.closest("[data-cond-save]");
  if(btn){
    btn.disabled=true;
    try{await crSaveSettings();}catch(err){state.condNote=err.message;crRefreshFoot();}finally{btn.disabled=false;}
  }
  if(event.target.closest("[data-cond-cancel]")){
    applyJobRequirementsToTasks(state.job,crEntries(),"已放弃修改");
  }
});
function crRefreshFoot() {
  const el = document.querySelector("[data-cond-count]");
  if (el) el.innerHTML = crFootCount();
  const note = document.querySelector("[data-cond-note]");
  if (note) note.textContent = state.condNote||"";
}
