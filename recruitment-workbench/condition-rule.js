
/* 单条条件的高级认定规则：稳定 condition_id、规则存取、摘要、弹窗与预览。
   规则按 condition_id 绑定到每条条件，不依赖下标/文本/排序；
   真正持久化发生在主表单「保存筛选设置」后（写快照 + 岗位要求）。 */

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
      en: true,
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
function crType(text) {
  return /经验.*(?:年|月)|(?:年|月).*经验/.test(String(text || "")) ? "experience" : "generic";
}
const crTypeLabel = { experience: "经验类", generic: "通用条件" };

// 默认规则模板（按条件文本推断一个可编辑草稿，未启用；不伪造模型调用）
function crTemplate(text, type) {
  const t = String(text || "");
  const exp = type === "experience" || /经验|年|个月/.test(t);
  const level = t.match(/(全日制)?\s*(本科|大专|硕士|博士)/);
  if (level) {
    return {
      mode: "standard", desc: "学历达到「" + (level[0] || "").trim() + "」及以上即算。",
      dims: [{ name: "学历", req: "required", concepts: [level[2] || "本科"], aliases: [] }],
      ex: [], adj: [],
    };
  }
  if (exp && t.includes("天猫") && t.includes("运营")) return {
    mode:"standard",desc:"负责天猫店铺日常运营、活动策划或推广投放的经历都算。天猫店长也算，只做客服或美工的不算。",
    dims:[{name:"平台",req:"required",concepts:["天猫","天猫店铺","天猫店"],aliases:[]},
          {name:"角色",req:"supporting",concepts:["运营","店长"],aliases:[]}],
    ex:["客服","美工"],adj:[]
  };
  if (exp) {
    const kw = t.replace(/[≥≤><=]|至少|不超过|以上|以内|经验|相关|优先|\d+\s*(年|个月)/g, "").replace(/[（）()]/g, "").trim();
    const dims = [];
    if (kw) dims.push({ name: "对象", req: "required", concepts: [kw.slice(0, 12)], aliases: [] });
    return { mode: "standard", desc: "简历中有明确对应经验的经历即算；只有相近业务或未写明职责的待核实。", dims, ex: [], adj: [] };
  }
  return { mode: "standard", desc: "在简历中明确写明与该条件相关的经历即算。", dims: [{ name: "条件", req: "required", concepts: [t.slice(0, 10) || "条件"], aliases: [] }], ex: [], adj: [] };
}

/* ---------------- 弹窗状态 ---------------- */
const crModal = { open: false, id: "", text: "", category: "core", draft: null, baseline: "", previewTimer: 0, previewSeq: 0 };

async function crSuggest(button){
  const draft=crModal.draft;
  let suggestion=crTemplate(crModal.text,crModal.type);
  let label="模板建议";
  button.disabled=true;
  button.textContent="正在起草…";
  if(workspace.mode!=="mock"){
    try{
      const text=["仅起草以下一项经验认定标准",crModal.text,
        "岗位 JD",(state.pendingJd||crEntries().raw_jd||"").slice(0,5000),
        "已有草稿",JSON.stringify(draft)].join("\n");
      const {policies}=await post("/api/experience",{action:"generate",job_id:state.job,text});
      if(policies?.length===1 && policies[0].dimensions.length){
        const p=policies[0];
        label="模型建议 · "+p.target_experience;
        suggestion={mode:p.strictness,desc:p.description,ex:p.exclusions,adj:p.related_concepts,
          dims:p.dimensions.map(({name,requirement,concepts,aliases})=>({name,req:requirement,concepts,aliases}))};
      }else label="模型未返回唯一标准，使用模板建议";
    }catch{label="模型暂不可用，使用模板建议";}
  }
  if(!crModal.open||draft!==crModal.draft)return;
  const summary=suggestion.dims.map(d=>d.name+" · "+d.concepts.join("、")).join("\n");
  if(confirm(label+"\n"+suggestion.desc+"\n"+summary+"\n替换当前草稿内容？仍可修改，启用开关保持不变。")){
    Object.assign(draft,suggestion,{_template:label.includes("模板")});
  }
  crRenderModal();
}
function crOpenModal(id, text, category) {
  if (!id) return;
  const saved = crRuleFor(id);
  crModal.previewSeq++;
  const type = crType(text);
  crModal.sample=0;
  crModal.resume="";
  crModal.open = true;
  crModal.id = id;
  crModal.text = text;
  crModal.category = category || "core";
  crModal.type = type;
  // 已有配置完整回显；没有配置时默认沿用原认定（草稿未启用），不因打开弹窗就启用
  crModal.draft = saved ? JSON.parse(JSON.stringify(saved)) : { en: false, ...crTemplate(text, type), _template: true };
  crModal.baseline = JSON.stringify(crModal.draft);
  crRenderModal();
}
function crCloseModal(force) {
  if (!crModal.open) return;
  if (!force && JSON.stringify(crModal.draft) !== crModal.baseline) {
    if (typeof window.confirm === "function" && !window.confirm("当前条件的高级认定规则有未应用的修改，确定放弃并关闭？")) return;
  }
  crModal.open = false;
  clearTimeout(crModal.previewTimer);
  crModal.controller?.abort();
  const dlg = document.querySelector("#cr-modal");
  if (dlg) dlg.close();
}
function crApplyDraft() {
  const d = crModal.draft;
  if (!d) return;
  if(d.en){
    if(!d.dims.length || d.dims.length>16)return alert("请设置 1 至 16 个维度");
    if(d.desc.length>2000)return alert("说明不能超过 2000 字");
    const names=new Set();
    for(const dim of d.dims){
      if(!dim.name.trim() || names.has(dim.name))return alert("维度名称不可为空或重复");
      names.add(dim.name);
      dim.aliases=dim.aliases.filter(w=>!dim.concepts.includes(w));
      if(!dim.concepts.length && !dim.aliases.length)return alert("请为「"+dim.name+"」填写关键词");
    }
    if([d.ex,d.adj,...d.dims.flatMap(x=>[x.concepts,x.aliases])].some(a=>a.length>32))
      return alert("每组最多 32 个关键词");
    const words=d.dims.filter(x=>x.req!=="off").flatMap(x=>[...x.concepts,...x.aliases]);
    const conflict=d.ex.filter(w=>words.some(m=>m.includes(w)||w.includes(m)));
    const warning=conflict.length?"「"+conflict.join("、")+"」同时出现在认定与排除条件中。":"";
    if((warning || (d.desc && JSON.stringify(d)!==crModal.baseline)) &&
        !confirm(warning+"请确认描述与维度、排除词一致。若有矛盾，请返回修改。继续应用吗？"))return;
    d.ver=(crRuleFor(crModal.id)?.ver||0)+1;
  }
  crRuleSet(crModal.id, d.en ? d : null);
  const row=condRows(crModal.category).find(r=>r.condition_id===crModal.id);
  row.recognizedText=row.text;
  state.condNote="已应用到本条，保存筛选设置后生效";
  document.querySelector("#requirements-slot").innerHTML=requirementsEditor(activePolicyMode());
  crRefreshFoot();
  crCloseModal(true);
}
function crResetDraft() {
  crModal.draft = { en: false, ...crTemplate(crModal.text, crModal.type), _template: true };
  crRenderModal();
}

/* ---------------- 预览 ---------------- */
function crSample(){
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
  const draft={...crModal.draft,en:true};
  if(draft.mode!=="loose")draft.adj=[];
  body.textContent="正在按草稿试算…";
  try{
    const result=await api("/api/experience",{method:"POST",headers:{"Content-Type":"application/json","X-Workbench":"local-ui"},
      signal:crModal.controller.signal,body:JSON.stringify({action:"preview_condition",job_id:state.job,
        text:crModal.text,draft,resume:crModal.resume||crSample()})});
    if(seq!==crModal.previewSeq || !body.isConnected)return;
    const compare=document.querySelector("#cr-alias-compare");
    if(compare)compare.textContent=result.segments.map((row,i)=>
      "经历 "+(i+1)+" · 仅关键词 "+(row.literal_hits.join("、")||"无")+" → 含等价表达 "+(row.hits.join("、")||"无")).join(" ／ ");
    if(!result.segments.length){body.textContent="未识别到工作经历，请提供公司、岗位和起止年月。";return;}
    const {status,confirmed_months:lo,possible_months:hi,rule,segments}=result;
    const conflict=segments.some(r=>r.decision==="CONFLICT");
    const style=conflict?"conflict":status==="PASS"?"on":status==="FAIL"?"off":"warn";
    const label=conflict?"存在冲突":({PASS:"符合",FAIL:"不符合",UNKNOWN:"待核实"})[status];
    const need=Array.isArray(rule.value)?rule.value[1]:rule.value;
    const min=rule.operator==="gte";
    body.innerHTML='<div class="cr-pv-sum is-'+style+'"><div class="cr-pv-label">'+label+(min&&lo<need?" · 还差 "+(need-lo)+" 个月":"")+
      '</div><div class="cr-pv-nums"><span>已确认 '+lo+' 个月</span><span>最多 '+(hi==null?"未知":hi+" 个月")+'</span><span>要求 '+(min?"≥":"≤")+need+' 个月</span></div></div>'+
      segments.map(r=>'<div class="cr-pv-row"><div class="cr-pv-head"><strong>'+escape(r.title||r.company||"经历")+' · '+(r.months??"未知")+' 个月</strong><span class="cr-tag is-'+(r.decision==="MATCH"?"on":r.decision==="NO_MATCH"?"off":"warn")+'">'+
      ({MATCH:"计入 "+r.counted+" 个月",NO_MATCH:"不计入",CONFLICT:"冲突",UNKNOWN:"待核实"})[r.decision]+'</span></div><div class="cr-pv-text">'+escape(r.text)+'</div><div class="cr-pv-reason">'+escape(r.reason)+' · 字面命中 '+escape(r.hits.join("、")||"无")+' · 缺少 '+escape(r.missing.join("、")||"无")+'</div></div>').join("");
  }catch(err){if(seq===crModal.previewSeq)body.textContent=err.message;}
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
  const dims = d.dims || [];
  const must = dims[0] || { name: "必须项", concepts: [], aliases: [] };
  const supp = dims[1] || { name: "辅助项", concepts: [], aliases: [] };
  const rest = dims.slice(2);
  const typeLabel = crTypeLabel[crModal.type] || "通用条件";

  const conflict = (() => {
    const m = dims.filter(x => x.req === "required").flatMap(x => [...x.concepts, ...x.aliases]);
    return (d.ex || []).filter(w => m.some(x => x.includes(w) || w.includes(x)));
  })();
  let dlg = document.querySelector("#cr-modal");
  if (!dlg) {
    dlg = document.createElement("dialog");
    dlg.id = "cr-modal";
    dlg.className = "cr-dialog";
    document.body.appendChild(dlg);
  }
  const expanded=dlg.open && dlg.querySelector(".cr-adv")?.open;
  const scroll=dlg.querySelector(".cr-left")?.scrollTop||0;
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
          '<textarea id="cr-desc" rows="3" placeholder="描述哪些岗位或职责算这类经验，哪些不算">' + escape(d.desc || "") + "</textarea>" +
          '<p class="cr-mini">' + (d._template?"模板建议可修改。":"") + '描述供模型参考，同一维度关键词任选其一。</p>' +
          (conflict.length ? '<div class="cr-warn">「' + escape(conflict.join("、")) + "」同时出现在必须满足和排除条件里，请确认。</div>" : "") +
          crTagRow(must.name + (must.req === "required" ? " 必须" : ""), must.concepts, "dim:0", must.req || "required") +
          crTagRow(supp.name + (supp.req === "supporting" ? " 辅助" : ""), supp.concepts, "dim:1", supp.req || "supporting") +
          crTagRow("排除岗位", d.ex || [], "ex", "off") +
          (rest.length ? '<div class="cr-more">' + rest.map((x, i) => crTagRow(x.name, x.concepts, "dim:" + (i + 2), x.req)).join("") + "</div>" : "") +
        "</section>" +
        '<section class="cr-card">' +
          '<h3>认定范围</h3>' +
          '<div class="cr-modes">' +
            [["strict", "严格", "原文直接证据"], ["standard", "标准（推荐）", "同义说法也算"], ["loose", "宽松", "允许相近业务"]].map(([v, t, s]) =>
              '<label class="cr-mode' + (d.mode === v ? " is-on" : "") + '"><input type="radio" name="cr-mode" value="' + v + '" data-cr-mode ' + (d.mode === v ? "checked" : "") + ">" +
              '<span class="cr-mode-t">' + t + '</span><span class="cr-mode-s">' + s + "</span></label>").join("") +
          "</div>" +
          '<details class="cr-adv"><summary>› 更多设置 <span>维度 / 等价表达 / 相近业务</span></summary>' +
            '<div class="cr-adv-body" id="cr-adv-body">' + (typeof xpMoreSettingsHtml === "function" ? xpMoreSettingsHtml(d) : "") + "</div>" +
          "</details>" +
        "</section>" +
      "</div>" +
      '<aside class="cr-right">' +
        '<div class="cr-right-head"><div><strong>认定效果预览</strong><p>模拟简历 · 本地试算草稿，需模型核验的证据保留待核实</p></div>' +
          '<span class="cr-pv-tools"><button type="button" class="cr-pill" data-cr-resample>⟳ 换个示例</button></span></div>' +
        '<div id="cr-preview-body" class="cr-preview-body">' + "正在试算…" + "</div>" +
        '<button type="button" class="cr-outline" data-cr-try>试一段简历</button>' +
      "</aside>" +
    "</div>" +
    '<div class="cr-foot">' +
      '<button type="button" class="cr-ghost" data-cr-reset>⟲ 恢复默认</button>' +
      '<div class="cr-foot-right"><span class="cr-foot-note">仅修改当前条件，不影响其他条件</span>' +
        '<button type="button" class="cr-btn" data-cr-close>取消</button>' +
        '<button type="button" class="cr-btn is-primary" data-cr-apply>应用到本条</button></div>' +
    "</div>";
  if(crModal.type!=="experience"){
    dlg.querySelector(".cr-body").innerHTML='<p class="cr-warn">当前引擎仅支持对经验年限自定义认定。此条件沿用原有解析和证据要求。</p>';
    dlg.querySelector(".cr-switch").remove();
    dlg.querySelector("[data-cr-apply]").disabled=!crRuleFor(crModal.id);
    dlg.querySelector("[data-cr-reset]").disabled=!crRuleFor(crModal.id);
  }else{
    if(crModal.resume){
      const box=document.createElement("textarea");
      box.rows=6;box.value=crModal.resume;
      box.oninput=()=>{crModal.resume=box.value;clearTimeout(crModal.previewTimer);crModal.previewTimer=setTimeout(crPreviewRun,250);};
      dlg.querySelector("[data-cr-try]").replaceWith(box);
    }
    dlg.querySelector(".cr-adv").open=!!expanded;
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
function xpRuleFieldsHtml(rule) {
  const dims = rule.dims || [];
  const row = (d, i) => '<div class="cr-dimrow" data-cr-dim="' + i + '">' +
    '<select data-cr-dimfield="name" class="cr-dimname">' + [...new Set([...crDimNames, d.name])].map(n =>
      '<option value="' + escape(n) + '"' + (n === d.name ? " selected" : "") + ">" + escape(n) + "</option>").join("") + "</select>" +
    '<div class="cr-dimseg" role="group">' + [["required", "必须满足"], ["supporting", "辅助判断"], ["off", "不限制"]].map(([v, t]) =>
      '<button type="button" class="' + (d.req === v ? "is-on" : "") + '" data-cr-dimreq="' + v + '">' + t + "</button>").join("") + "</div>" +
    '<button type="button" class="cr-iconbtn" data-cr-dimdel="' + i + '" title="删除维度">✕</button>' +
    '<div class="cr-dimsub"><span>等价表达</span><input data-cr-dimalias="' + i + '" value="' + escape((d.aliases || []).join("、")) + '" placeholder="同一意思的其他说法，用顿号分隔"></div>' +
    '</div>';
  return '<div class="cr-dimlist">' + dims.map(row).join("") + "</div>" +
    '<div class="cr-adv-actions"><button type="button" class="cr-pill" data-cr-adddim>＋ 添加维度</button></div>' +
    '<div class="cr-fieldrow"><label>相近业务<input data-cr-adj value="' + escape((rule.adj || []).join("、")) + '" placeholder="仅宽松模式认可"></label>' +
    '<label>排除条件<input data-cr-ex value="' + escape((rule.ex || []).join("、")) + '" placeholder="命中时需核对职责边界"></label></div>' +
    '<div class="cr-fieldnote">等价表达效果对比（字面命中维度）<p id="cr-alias-compare"></p></div>'+
    '<div class="cr-fieldnote">相近业务仅在「宽松」模式下参与正式认定；疑似符合的经历如同时命中排除词，需核对冲突。</div>';
}

/* ---------------- 事件处理（统一用委托，挂在 document 上） ---------------- */
(function () {
  function commitDraft() {
    const d = crModal.draft;
    if (!d) return;
    const ta = document.querySelector("#cr-desc");
    if (ta && document.activeElement === ta) d.desc = ta.value;
    else if (ta) d.desc = ta.value;
    crModal.draft = d;
  }
  function tagList(k) {
    const [k0, k1] = String(k).split(":");
    const d = crModal.draft;
    if (k0 === "ex") return d.ex || (d.ex = []);
    if (k0 === "dim") { const dim = d.dims[Number(k1)]; return dim ? [...dim.concepts, ...dim.aliases] : []; }
    return [];
  }
  document.addEventListener("input", event => {
    if (!crModal.open || !event.target.closest("#cr-modal")) return;
    const t = event.target;
    if (t.id === "cr-desc") { crModal.draft.desc = t.value; }
    const split=()=>[...new Set(t.value.split(/[,，、\n；;]/).map(x=>x.trim()).filter(Boolean))];
    if(t.hasAttribute("data-cr-dimalias"))crModal.draft.dims[Number(t.dataset.crDimalias)].aliases=split();
    if(t.hasAttribute("data-cr-adj"))crModal.draft.adj=split();
    if(t.hasAttribute("data-cr-ex")){
      crModal.draft.ex=split();
      const tags=document.querySelector('[data-cr-add="ex"]').closest(".cr-tagrow");
      tags.outerHTML=crTagRow("排除岗位",crModal.draft.ex,"ex","off");
    }
    // 实时刷新预览
    clearTimeout(crModal.previewTimer);
    crModal.previewTimer = setTimeout(crPreviewRun, 120);
  });
  document.addEventListener("change", event => {
    if (!crModal.open || !event.target.closest("#cr-modal")) return;
    const t = event.target;
    if (t.hasAttribute("data-cr-en")) { crModal.draft.en = t.checked; crRenderModal(); return; }
    if (t.hasAttribute("data-cr-mode")) { crModal.draft.mode = t.value; crRenderModal(); return; }
    if (t.dataset?.crDimfield === "name") {
      const i = Number(t.closest("[data-cr-dim]").dataset.crDim);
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
    if (t.closest("[data-cr-close]")) { crCloseModal(); return; }
    if (t.closest("[data-cr-reset]")) { crResetDraft(); return; }
    if (t.closest("[data-cr-apply]")) { commitDraft(); crApplyDraft(); return; }
    if (t.closest("[data-cr-mode]") && t.closest("label")) { return; }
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
    if (t.closest("[data-cr-resample]")) { crModal.resume=""; crModal.sample^=1; crRenderModal(); return; }
    if (t.closest("[data-cr-try]")) {
      const box=document.createElement("textarea");
      box.rows=6;box.placeholder="粘贴脱敏经历，包含公司、职位、年月及职责";box.value=crModal.resume;
      box.oninput=()=>{crModal.resume=box.value;clearTimeout(crModal.previewTimer);crModal.previewTimer=setTimeout(crPreviewRun,250);};
      t.closest("button").replaceWith(box);box.focus(); return; }
  });

  // 弹窗外按 Esc / 点遮罩关闭时也走「未保存提示」
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && crModal.open) { event.preventDefault(); crCloseModal(); }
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
  await refreshWorkspace(false);
  if(state.job!==job)return;
  workspace.job_requirements[requirementsKey(job)]=saved;
  applyJobRequirementsToTasks(job,saved,"已保存筛选设置 · v"+saved.version);
  state.condNote="已保存筛选设置 · v"+saved.version;
  crRefreshFoot();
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
