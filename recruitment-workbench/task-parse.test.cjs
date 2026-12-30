const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const path = require("node:path");

test("task parsing debounces, waits for IME, and ignores an older response", async () => {
  const handlers = {};
  const result = {innerHTML: "", querySelector: () => null};
  const requests = [];
  const timers = new Map();
  let nextTimer = 0;
  const context = vm.createContext({
    crypto: {randomUUID: () => "00000000-0000-0000-0000-000000000001"},
    document: {
      querySelectorAll: () => [],
      querySelector: selector => selector === "#plan-result" ? result : ["#content","#close-detail"].includes(selector) ? {
        addEventListener: (event, handler) => { (handlers[selector + event] ||= []).push(handler); },
      } : null,
      addEventListener() {},
    },
    window: {addEventListener() {}},
    setTimeout: (callback, delay) => {
      const id = ++nextTimer;
      timers.set(id, {callback, delay});
      return id;
    },
    clearTimeout: id => timers.delete(id),
    fetch: (url, options) => {
      if (url !== "/api/plan") return new Promise(() => {});
      return new Promise(resolve => requests.push({body: JSON.parse(options.body), resolve}));
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "app.js"), "utf8"), context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, "condition-rule.js"), "utf8"), context);
  const emit = (event, id, value, isComposing = false) =>
    handlers["#content" + event].forEach(handler => handler({target: {
      id, value, hasAttribute: () => false, closest: () => null, dataset: {}, matches: () => false
    }, isComposing}));
  const fire = () => {
    assert.equal(timers.size, 1);
    const [id, timer] = timers.entries().next().value;
    assert.equal(timer.delay, 650);
    timers.delete(id);
    return timer.callback();
  };
  const response = (level, blockers) => ({ok: true, json: async () => ({
    task: {hard_filters: [{field: "education_level", operator: "equals", value: level}], soft_preferences: []},
    plan: {blockers},
    parsing_metadata: {mode: "rule_fallback", fallback_reason: "timeout"},
  })});

  emit("change", "job", "测试岗位");
  emit("input", "request", "本", true);
  assert.equal(timers.size, 0);
  emit("compositionend", "request", "本科");
  const first = fire();
  assert.equal(requests[0].body.request, "本科");
  emit("input", "request", "硕士");
  emit("input", "request", "硕士及以上");
  const second = fire();
  assert.equal(requests[1].body.request, "硕士及以上");
  requests[1].resolve(response("master", ["preview_requires_matching_rules"]));
  await second;
  requests[0].resolve(response("bachelor", []));
  await first;
  assert.match(result.innerHTML, /硕士/);
  assert.match(result.innerHTML, /模型请求超时/);
  assert.doesNotMatch(result.innerHTML, /本科|data-run-plan/);

  vm.runInContext(`
    state.plan = {
      task: {hard_filters: [], soft_preferences: []},
      plan: {blockers: []},
      snapshot: {status: "draft", expires_at: Date.now()/1000+60}
    };
    updatePlanResult();
  `, context);
  assert.match(result.innerHTML, /data-run-plan[^>]*>确认并开始筛选/);
  vm.runInContext('state.plan.snapshot.status="confirmed"; updatePlanResult()', context);
  assert.match(result.innerHTML, /data-run-plan/);
  vm.runInContext('state.editPlan=true; updatePlanResult()', context);
  assert.doesNotMatch(result.innerHTML, /data-run-plan/);
  vm.runInContext('state.editPlan=false; state.plan.snapshot.expires_at=1; updatePlanResult()', context);
  assert.match(result.innerHTML, /已过期/);
  assert.doesNotMatch(result.innerHTML, /data-run-plan/);
  emit("change", "job", "另一岗位");
  assert.equal(result.innerHTML, "");
});

test("筛选状态与历史列表使用后台判定，失败时不展示联系入口", () => {
  const run = {id:"r", action:"preview", status:"failed", status_label:"岗位切换失败",
    error:"岗位下拉框未展开", result:{reason:"job_selection_unverified",summary:{checked:0,qualified:0}}};
  const context=vm.createContext({
    workspace:{runs:[run],runQuery:""},state:{previewRun:"r"},content:{addEventListener(){}},
    operationPages:{},escape:String,button:String,phases:{completed:"已完成",failed:"执行失败"},
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname,"task-workflow.js"), "utf8"),context);
  for(const html of [context.taskRunPanel(),context.productRunList()]) {
    assert.match(html,/岗位切换失败/);
    assert.doesNotMatch(html,/已完成|查看结果|打招呼/);
  }
  Object.assign(run,{status:"completed",status_label:null,result:{reason:"end_of_list",
    task_action:"screen",summary:{checked:10,qualified:0}}});
  assert.match(context.taskRunPanel(),/已完成，0 人符合要求/);
});


test("异常中止后运行详情不提供复核和联系按钮", () => {
  const events={addEventListener(){}};
  const context=vm.createContext({
    labels:{}, document:events, content:events, $:()=>events, escape:String,
    api:()=>new Promise(()=>{}), setInterval(){},
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname,"operations.js"), "utf8"),context);
  const run={id:"r", action:"preview", status:"failed", error:"岗位发生变化", result:{shortlist:["demo"]}};
  const html=context.renderRun(run,"body");
  assert.match(html,/岗位发生变化/);
  assert.doesNotMatch(html,/review-run|greet-form/);
  Object.assign(run,{status:"completed",error:null});
  context.output=()=> "";
  assert.match(context.renderRun(run,"body"),/greet-form/);
});

test("年龄与期望薪资在预览、复核和条件编辑器中的展示与校验", () => {
  const noop = () => {};
  const el = {addEventListener: noop, querySelectorAll: () => [], querySelector: () => null, innerHTML: "", value: "age"};
  const appContext = vm.createContext({
    document: {querySelector: () => el, addEventListener: noop},
    window: {addEventListener: noop},
    crypto: {randomUUID: () => "00000000-0000-0000-0000-000000000002"},
    setTimeout, clearTimeout,
    fetch: () => new Promise(() => {}),
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "app.js"), "utf8"), appContext);
  assert.equal(appContext.condition({field: "age", operator: "between", value: [25, 35]}), "年龄 为 25–35 岁");
  assert.equal(appContext.condition({field: "age", operator: "lte", value: 35}), "年龄 不超过 35 岁");
  assert.equal(appContext.condition({field: "age", operator: "gte", value: 22}), "年龄 至少 22 岁");
  assert.equal(appContext.condition({field: "age", operator: "gt", value: 25}), "年龄 超过 25 岁");
  assert.equal(appContext.condition({field: "age", operator: "equals", value: 28}), "年龄 为 28 岁");
  assert.equal(appContext.condition({field: "expected_salary", operator: "between", value: [10000, 15500]}), "期望薪资 为 10K–15.5K");
  assert.equal(appContext.condition({field: "expected_salary", operator: "lte", value: 15000}), "期望薪资 不超过 15K");
  assert.equal(appContext.condition({field: "expected_salary", operator: "gte", value: 8000}), "期望薪资 至少 8K");
  assert.equal(appContext.condition({field: "expected_salary", operator: "equals", value: 12345}), "期望薪资 为 12345元");

  vm.runInContext(`
    state.plan = {
      task: {hard_filters: [], soft_preferences: [], unsupported_conditions: []},
      plan: {blockers: ["conflicting_age", "conflicting_expected_salary"]},
      parsing_metadata: {mode: "rule"},
    };
  `, appContext);
  const planHtml = appContext.planResult();
  assert.match(planHtml, /原文中的年龄上下限互相冲突/);
  assert.match(planHtml, /原文中的期望薪资上下限互相冲突/);

  const reviewContext = vm.createContext({
    labels: {},
    $: () => el,
    document: {querySelector: () => el, addEventListener: noop},
    window: {addEventListener: noop},
    content: {addEventListener: noop},
    sessionStorage: {getItem() {}, setItem() {}},
    operationPages: {},
    workspace: {runs: []},
    fields: {},
    conditionNames: {},
    reviewDisplay: String,
    escape: String,
    pill: String,
    statusText: {},
    state: {page: "tasks"},
    api: () => new Promise(() => {}),
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "reviews.js"), "utf8"), reviewContext);
  assert.equal(
    reviewContext.candidateRequirement({field: "age", expected: [25, 35]}, {operator: "between"}),
    "年龄：25 至 35 岁"
  );
  assert.equal(
    reviewContext.candidateRequirement({field: "age", expected: 35}, {operator: "lte"}),
    "年龄：最多 35 岁"
  );
  assert.equal(
    reviewContext.candidateRequirement({field: "expected_salary", expected: [10000, 15500]}, {operator: "between"}),
    "期望薪资：10K 至 15.5K"
  );
  assert.equal(
    reviewContext.candidateRequirement({field: "expected_salary", expected: 15000}, {operator: "lte"}),
    "期望薪资：最多 15K"
  );
  assert.equal(reviewContext.shortTopicForItem({field: "age", expected: [25, 35]}), "年龄");
  assert.equal(reviewContext.shortTopicForItem({field: "expected_salary", expected: 15000}), "期望薪资");

  const editorContext = vm.createContext({
    state: {
      editPlan: {hard: [], soft: [], reason: "调整条件", advanced: false, addTo: "hard"},
      plan: {task: {hard_filters: [], soft_preferences: [], decision_mode: "strict_core"}, changing: false},
    },
    fields: appContext.fields,
    escape: appContext.escape,
    condition: appContext.condition,
    $: selector => selector === "#editor-add-field" ? {value: el.value} : el,
    updatePlanResult: noop,
    categoryList: text => text.split(/[,，、]/).map(s => s.trim()).filter(Boolean),
    FormData: class {
      constructor() { this.map = {reason: "调整年龄与薪资"}; }
      get(key) { return this.map[key]; }
    },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "condition-editor.js"), "utf8"), editorContext);
  editorContext.handleEditorClick({editorInsert: ""});
  assert.deepEqual(
    JSON.parse(JSON.stringify(editorContext.state.editPlan.hard[0])),
    {field: "age", operator: "between", value: [25, 35], source: "人工修订"}
  );
  el.value = "expected_salary";
  editorContext.state.editPlan.addTo = "hard";
  editorContext.handleEditorClick({editorInsert: ""});
  assert.deepEqual(
    JSON.parse(JSON.stringify(editorContext.state.editPlan.hard[1])),
    {field: "expected_salary", operator: "lte", value: 15000, source: "人工修订"}
  );
  const validHtml = editorContext.conditionEditor();
  assert.match(validHtml, /最小年龄（岁）/);
  assert.match(validHtml, /期望薪资（元\/月）/);
  const checked = editorContext.editedConditions({});
  assert.equal(checked.hard_filters.length, 2);

  // 单值切区间应生成合法默认范围
  editorContext.syncEditor({
    type: "change",
    target: {
      form: {id: "revise-plan"},
      dataset: {editorPath: "hard.1", property: "operator"},
      value: "between",
    },
  });
  assert.deepEqual(Array.from(editorContext.state.editPlan.hard[1].value), [10500, 15000]);

  editorContext.state.editPlan.hard[0].value = [40, 30];
  assert.throws(() => editorContext.editedConditions({}), /最小年龄不能大于最大年龄/);
  editorContext.state.editPlan.hard[0].value = [25, 35];
  editorContext.state.editPlan.hard[1].value = [0, 15000];
  assert.throws(() => editorContext.editedConditions({}), /期望薪资必须是 1 到 1000000 之间的正整数/);
});

test("筛选进度文案区分已完成人数与当前阶段，后台滞后时冻结已用时间", () => {
  const startMs = Date.UTC(2026, 11, 25, 8, 0, 0);
  const lastSyncMs = startMs + 50_000;
  let nowMs = lastSyncMs + 2_000;
  const fakeDate = class extends Date {
    constructor(...args) { super(...args); }
    static now() { return nowMs; }
  };
  const workspace = {runs: [], lastSyncedAt: lastSyncMs, connection: "online"};
  const doc = {hidden: false};
  const context = vm.createContext({
    workspace,
    state: {previewRun: "r1", plan: {task: {max_checks: 20}}},
    content: {addEventListener() {}},
    operationPages: {},
    escape: String,
    button: String,
    phases: {running: "正在执行"},
    document: doc,
    Date: fakeDate,
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "task-workflow.js"), "utf8"), context);

  const started = new Date(startMs).toISOString();
  const htmlOpening = context.runProgress({
    status: "running", started,
    progress: {phase: "collect", stage: "opening", current: 2, checked: 1, budget: 20},
  }, false);
  assert.match(htmlOpening, /已完成 1 \/ 20 人 · 正在核验第 2 人（打开简历）/);
  assert.match(htmlOpening, /value="5"/);
  assert.match(htmlOpening, /已用 0:52/);
  assert.doesNotMatch(htmlOpening, /页面在后台，进度可能滞后/);

  const htmlReading = context.runProgress({
    status: "running", started,
    progress: {phase: "collect", stage: "reading", current: 3, checked: 2, budget: 20},
  }, false);
  assert.match(htmlReading, /已完成 2 \/ 20 人 · 正在核验第 3 人（读取\/OCR 简历）/);

  const htmlEval = context.runProgress({
    status: "running", started,
    progress: {phase: "ranking", stage: "evaluating", current: 2, checked: 2, budget: 20},
  }, false);
  assert.match(htmlEval, /已完成 1 \/ 20 人 · 正在核验第 2 人（评估筛选条件）/);

  const htmlGreet = context.runProgress({
    status: "running", started,
    progress: {phase: "contact", stage: "greeting", current: 2, checked: 2, budget: 20, greeted: 1},
  }, false);
  assert.match(htmlGreet, /已完成 1 \/ 20 人 · 正在核验第 2 人（发送招呼）/);
  assert.match(htmlGreet, /已打招呼 1 位/);

  const htmlScroll = context.runProgress({
    status: "running", started,
    progress: {phase: "collect", stage: "scrolling", checked: 4, budget: 20},
  }, false);
  assert.match(htmlScroll, /已完成 4 \/ 20 人 · 正在滚动加载更多候选人/);

  const htmlLegacy = context.runProgress({
    status: "running", started,
    progress: {phase: "collect", checked: 1, budget: 20},
  }, false);
  assert.match(htmlLegacy, /已完成 1 \/ 20 人 · 正在核验第 2 人/);

  // 超过 6 秒未成功刷新时，冻结「已用」在 lastSyncedAt（0:50）并提示滞后
  nowMs = lastSyncMs + 120_000;
  const htmlStale = context.runProgress({
    status: "running", started,
    progress: {phase: "collect", stage: "reading", current: 2, checked: 1, budget: 20},
  }, false);
  assert.match(htmlStale, /已用 0:50/);
  assert.match(htmlStale, /页面在后台，进度可能滞后/);
});

test("visibilitychange 切回前台立即刷新状态，并按需加载精简的运行详情", async () => {
  const docHandlers = {};
  const winHandlers = {};
  const fetched = [];
  const doc = {
    hidden: true,
    addEventListener: (event, handler) => { docHandlers[event] = handler; },
  };
  const win = {
    addEventListener: (event, handler) => { winHandlers[event] = handler; },
  };
  const events = {addEventListener() {}};
  const context = vm.createContext({
    labels: {},
    document: doc,
    window: win,
    content: events,
    $: () => events,
    state: {page: "runs", job: ""},
    render() {},
    escape: String,
    api: async url => {
      fetched.push(url);
      if (url === "/api/workspace") return {runs: [], job_records: [], published_jobs: []};
      if (url === "/api/runs/run123456789") {
        return {
          id: "run123456789", action: "preview", status: "completed",
          result: {summary: {checked: 1, qualified: 1}, ranked_candidates: [{candidate_id: "c1"}]},
        };
      }
      throw new Error("unexpected url: " + url);
    },
    setInterval() {},
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "operations.js"), "utf8"), context);
  // 等待初始化 refreshWorkspace 完成
  await new Promise(resolve => setImmediate(resolve));
  const initialCount = fetched.length;
  assert.equal(initialCount, 1);
  assert.ok(vm.runInContext("workspace.lastSyncedAt", context) > 0);

  // 切回前台触发 visibilitychange，立即发起一次 /api/workspace 请求
  doc.hidden = false;
  docHandlers.visibilitychange();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(fetched.length, initialCount + 1);
  assert.equal(fetched[fetched.length - 1], "/api/workspace");

  // 精简运行在未缓存详情前显示按需加载按钮；加载后显示完整明细
  const truncatedRun = {
    id: "run123456789", action: "preview", status: "completed", result_truncated: true,
    result: {summary: {checked: 1, qualified: 1}, shortlist: ["c1"]},
  };
  context.output = value => JSON.stringify(value);
  const beforeHtml = context.renderRun(truncatedRun, "body");
  assert.match(beforeHtml, /data-load-run-detail="run123456789"/);
  assert.match(beforeHtml, /review-run/);
  await context.loadRunDetail("run123456789");
  const afterHtml = context.renderRun(truncatedRun, "body");
  assert.match(afterHtml, /ranked_candidates/);
  assert.equal(fetched.filter(u => u === "/api/runs/run123456789").length, 1);
});
