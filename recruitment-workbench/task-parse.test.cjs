const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const path = require("node:path");

test("task parsing debounces, waits for IME, and ignores an older response", async () => {
  const handlers = {};
  const result = {innerHTML: ""};
  const requests = [];
  const timers = new Map();
  let nextTimer = 0;
  const context = vm.createContext({
    crypto: {randomUUID: () => "00000000-0000-0000-0000-000000000001"},
    document: {
      querySelector: selector => selector === "#plan-result" ? result : {
        addEventListener: (event, handler) => { handlers[selector + event] = handler; },
      },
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
  const emit = (event, id, value, isComposing = false) =>
    handlers["#content" + event]({target: {id, value}, isComposing});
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
  assert.match(result.innerHTML, /data-confirm-plan/);
  assert.doesNotMatch(result.innerHTML, /data-run-plan/);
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
