const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function loadReviews() {
  const ctx = vm.createContext({
    labels: {},
    operationPages: {},
    content: {addEventListener() {}},
    statusText: {PASS: "符合", PARTIAL: "部分符合", FAIL: "不符合", UNKNOWN: "待核实", CAPTURE_FAILED: "采集失败"},
    fields: {
      school: "院校", education_level: "学历", education_mode: "学习形式", graduation_year: "毕业届别",
      graduate_status: "应届身份", major: "专业", major_group: "专业类", hr_experience_months: "人力经历（月）",
      hands_on_tools: "实操工具", product_category: "筛选类目", OR: "满足任一专业条件", AND: "全部满足",
    },
    workspace: {runs: []},
    state: {page: "review"},
    escape: value => String(value ?? ""),
    pill: status => `[${status}]`,
    $: () => ({addEventListener() {}}),
    document: {addEventListener() {}, querySelector: () => ({addEventListener() {}})},
    window: {addEventListener() {}},
    sessionStorage: {getItem() {}, setItem() {}},
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "reviews.js"), "utf8"), ctx);
  return ctx;
}

test("screeningReasons 输出自然精简原因而非默认模版或机械拼接", () => {
  const ctx = loadReviews();

  // 组合教育条件中 OR(计算机类, 双一流院校) 未通过：直观写明两项均不满足
  const orMajorSchool = ctx.screeningReasons({
    official_status: "FAIL",
    official_criteria: [{
      field: "AND",
      status: "FAIL",
      children: [
        {field: "education_mode", expected: "full_time", status: "PASS"},
        {field: "education_level", expected: "bachelor", status: "PASS"},
        {
          field: "OR",
          status: "FAIL",
          children: [
            {field: "major_group", expected: "计算机类", status: "FAIL", reason: "专业为应用统计学"},
            {field: "school", expected: "双一流院校", status: "FAIL", reason: "广东财经大学非双一流"},
          ],
        },
      ],
    }],
  });
  assert.deepEqual(Array.from(orMajorSchool), ["非计算机类且非双一流"]);

  // 学历、全日制、经验年限等结构化条件
  const structured = ctx.screeningReasons({
    official_status: "FAIL",
    official_criteria: [
      {field: "education_level", expected: "bachelor", status: "FAIL", reason: "学历为大专"},
      {field: "education_mode", expected: "full_time", status: "FAIL", reason: "最高学历本科为非全日制"},
      {field: "experience_months:天猫店铺运营", expected: 36, status: "FAIL", reason: "累计约28个月，不足36个月"},
    ],
  });
  assert.deepEqual(Array.from(structured), ["未达本科学历", "非全日制学历", "天猫店铺运营年限不足"]);

  // 全日制待核实改为自然表述
  const modeUnknown = ctx.screeningReasons({
    official_status: "UNKNOWN",
    official_criteria: [
      {field: "education_mode", expected: "full_time", status: "UNKNOWN", reason: "缺少可核实的明确观测值"},
    ],
  });
  assert.deepEqual(Array.from(modeUnknown), ["未注明是否全日制"]);

  // 优先采用模型 short_reason，且自动过滤空泛模版或照抄整句的 short_reason
  const freeText = Array.from(ctx.screeningReasons({
    official_status: "FAIL",
    official_criteria: [
      {
        field: "job_related_requirement",
        expected: "有电商AI自动化实习经验或电商运营经验",
        status: "FAIL",
        short_reason: "缺少AI自动化经验",
      },
      {
        field: "job_related_requirement",
        expected: "熟练使用金蝶云或吉客云等ERP系统",
        status: "FAIL",
        short_reason: "招聘条件不符合要求",
      },
      {
        field: "hands_on_tools",
        expected: ["具备电商AI自动化"],
        status: "FAIL",
        short_reason: "有电商AI自动化实习经验或电商运营经验不匹配",
      },
      {
        field: "job_related_requirement",
        expected: "非实习生",
        status: "FAIL",
        reason: "工作经历均标注为实习，属于实习生",
      },
      {
        field: "job_related_requirement",
        expected: "2025-2026届毕业生",
        status: "FAIL",
        reason: "毕业年份为2024年",
      },
      {
        field: "job_related_requirement",
        expected: "熟悉直通车、万相台、淘宝客等推广工具",
        status: "FAIL",
        reason: "简历仅体现千川、Dou+等抖音推广工具",
      },
    ],
  }));
  assert.deepEqual(freeText, [
    "缺少AI自动化经验",
    "缺少ERP系统经验",
    "目前为实习生",
    "非2025-2026届",
    "推广工具不符",
  ]);
  assert.ok(freeText.every(text => !text.includes("招聘条件") && !text.includes("任选一项") && text.length <= 16));

  // PARTIAL 不再直接照抄整句要求
  const partial = ctx.screeningReasons({
    official_status: "PARTIAL",
    official_criteria: [{
      field: "job_related_requirement",
      expected: "熟练使用Excel、PPT做数据分析",
      status: "PARTIAL",
      reason: "仅提及Excel基础表格",
    }],
  });
  assert.deepEqual(Array.from(partial), ["数据分析工具部分满足"]);

  // 保留 MAJOR_NOT_PROVIDED 明确提示以兼容既有复核测试；与院校不符并存时拆成独立条目
  const majorMissing = ctx.screeningReasons({
    official_status: "UNKNOWN",
    reason_codes: ["MAJOR_NOT_PROVIDED"],
    official_criteria: [{
      field: "OR",
      status: "UNKNOWN",
      children: [
        {field: "major_group", expected: "计算机类", status: "UNKNOWN"},
        {field: "school", expected: "双一流院校", status: "FAIL"},
      ],
    }],
  });
  assert.deepEqual(Array.from(majorMissing), ["未取得专业证据", "非双一流院校"]);
});

test("reviewTable 多条原因逐行展示，超过 3 条时折叠提示并在 title 保留完整逐行内容", () => {
  const ctx = loadReviews();
  const multiHtml = ctx.reviewTable([{
    candidate_id: "c-1",
    candidate_name: "测试候选人",
    education_summary: {education_level: ["本科"], school: ["测试大学"]},
    match_percent: 20,
    matched_conditions: 1,
    total_conditions: 5,
    official_status: "UNKNOWN",
    review_status: "PENDING",
    official_criteria: [
      {field: "education_level", expected: "bachelor", status: "FAIL"},
      {field: "job_related_requirement", expected: "熟练使用影刀、扣子等AI工具提效", status: "UNKNOWN", reason: "简历未提及"},
      {field: "job_related_requirement", expected: "熟练使用金蝶云或吉客云等ERP系统", status: "UNKNOWN", reason: "简历未提及"},
      {field: "job_related_requirement", expected: "具备订单处理、对账开票与回款核对经验", status: "UNKNOWN", reason: "简历未提及"},
    ],
  }], false);
  assert.match(multiHtml, /<div class="review-reason-list is-multi">/);
  assert.match(multiHtml, /<div class="review-reason-item">未达本科学历<\/div><div class="review-reason-item">未提及AI自动化<\/div><div class="review-reason-item">未提及ERP系统<\/div><div class="review-reason-more">另有 1 项<\/div>/);
  assert.match(multiHtml, /title="未达本科学历\n未提及AI自动化\n未提及ERP系统\n未提及订单对账"/);

  const singleHtml = ctx.reviewTable([{
    candidate_id: "c-2",
    candidate_name: "单条原因候选人",
    education_summary: {education_level: ["本科"], school: ["测试大学"]},
    match_percent: 50,
    matched_conditions: 1,
    total_conditions: 2,
    official_status: "UNKNOWN",
    review_status: "PENDING",
    official_criteria: [
      {field: "education_mode", expected: "full_time", status: "UNKNOWN", reason: "缺少可核实的明确观测值"},
    ],
  }], false);
  assert.match(singleHtml, /<div class="review-reason-list"><div class="review-reason-item">未注明是否全日制<\/div><\/div>/);
});

test("全部不满足或大于等于 2 条不满足时列表直接显示不匹配，仅 1 条不满足时显示具体原因", () => {
  const ctx = loadReviews();

  // 2 条明确不满足（即使仍有已通过项）→ 直接显示「不匹配」
  const twoFailed = ctx.reviewTable([{
    candidate_id: "c-fail-2",
    candidate_name: "两条不满足",
    education_summary: {education_level: ["本科"], school: ["南通大学"]},
    match_percent: 33,
    matched_conditions: 1,
    total_conditions: 3,
    official_status: "FAIL",
    review_status: "PENDING",
    official_criteria: [
      {field: "education_level", expected: "bachelor", status: "PASS"},
      {
        field: "OR",
        status: "FAIL",
        children: [
          {field: "major_group", expected: "计算机类", status: "FAIL"},
          {field: "school", expected: "双一流院校", status: "FAIL"},
        ],
      },
      {field: "job_related_requirement", expected: "具备电商AI自动化", status: "FAIL"},
    ],
  }], false);
  assert.match(twoFailed, /<div class="review-reason-list"><div class="review-reason-item">不匹配<\/div><\/div>/);
  assert.doesNotMatch(twoFailed, /非计算机类且非双一流|AI自动化/);

  // 全部不满足（0/2，即使只有 1 条明确 FAIL + 1 条 UNKNOWN）→ 直接显示「不匹配」
  const allUnmatched = ctx.reviewTable([{
    candidate_id: "c-fail-all",
    candidate_name: "全部不满足",
    education_summary: {},
    match_percent: 0,
    matched_conditions: 0,
    total_conditions: 2,
    official_status: "FAIL",
    review_status: "PENDING",
    official_criteria: [
      {field: "education_mode", expected: "full_time", status: "UNKNOWN"},
      {field: "job_related_requirement", expected: "具备电商AI自动化", status: "FAIL"},
    ],
  }], false);
  assert.match(allUnmatched, /<div class="review-reason-list"><div class="review-reason-item">不匹配<\/div><\/div>/);

  // 仅 1 条不满足且非全部不满足（1/2）→ 保留具体自然原因
  const singleFailed = ctx.reviewTable([{
    candidate_id: "c-fail-1",
    candidate_name: "单条不满足",
    education_summary: {education_level: ["本科"], school: ["广东财经大学"]},
    match_percent: 50,
    matched_conditions: 1,
    total_conditions: 2,
    official_status: "FAIL",
    review_status: "PENDING",
    official_criteria: [
      {
        field: "AND",
        status: "FAIL",
        children: [
          {field: "education_level", expected: "bachelor", status: "PASS"},
          {
            field: "OR",
            status: "FAIL",
            children: [
              {field: "major_group", expected: "计算机类", status: "FAIL"},
              {field: "school", expected: "双一流院校", status: "FAIL"},
            ],
          },
        ],
      },
      {field: "job_related_requirement", expected: "具备电商AI自动化", status: "PASS"},
    ],
  }], false);
  assert.match(singleFailed, /<div class="review-reason-list"><div class="review-reason-item">非计算机类且非双一流<\/div><\/div>/);

  // 详情页的「岗位要求与匹配情况」（candidateChecks）依然完整罗列每一项条件
  const checksHtml = ctx.candidateChecks([
    {
      field: "OR",
      status: "FAIL",
      children: [
        {field: "major_group", expected: "计算机类", status: "FAIL"},
        {field: "school", expected: "双一流院校", status: "FAIL"},
      ],
    },
    {field: "job_related_requirement", expected: "具备电商AI自动化", status: "FAIL"},
  ]);
  assert.match(checksHtml, /专业类 计算机类 或 院校 双一流院校/);
  assert.match(checksHtml, /具备电商AI自动化/);
});
