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

test("screeningReasons 输出具体精简原因而非默认模版或照抄整句要求", () => {
  const ctx = loadReviews();

  // 组合教育条件中 OR(计算机类, 双一流院校) 未通过：不再出现“任选一项的条件不符合要求”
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
  assert.deepEqual(Array.from(orMajorSchool), ["专业及院校不匹配"]);

  // 学历与非全日制、经验年限等结构化条件
  const structured = ctx.screeningReasons({
    official_status: "FAIL",
    official_criteria: [
      {field: "education_level", expected: "bachelor", status: "FAIL", reason: "学历为大专"},
      {field: "education_mode", expected: "full_time", status: "FAIL", reason: "最高学历本科为非全日制"},
      {field: "experience_months:天猫店铺运营", expected: 36, status: "FAIL", reason: "累计约28个月，不足36个月"},
    ],
  });
  assert.deepEqual(Array.from(structured), ["学历不匹配", "非全日制不匹配", "天猫店铺运营年限不足"]);

  // 优先采用模型 short_reason，且自动过滤空泛模版或照抄整句的 short_reason
  const freeText = Array.from(ctx.screeningReasons({
    official_status: "FAIL",
    official_criteria: [
      {
        field: "job_related_requirement",
        expected: "有电商AI自动化实习经验或电商运营经验",
        status: "FAIL",
        short_reason: "自动化要求不匹配",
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
    ],
  }));
  assert.deepEqual(freeText, ["自动化要求不匹配", "ERP系统不匹配", "AI自动化要求不匹配"]);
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
  assert.deepEqual(Array.from(partial), ["数据分析工具部分符合"]);

  // 保留 MAJOR_NOT_PROVIDED 明确提示以兼容既有复核测试
  const majorMissing = ctx.screeningReasons({
    official_status: "UNKNOWN",
    reason_codes: ["MAJOR_NOT_PROVIDED"],
    official_criteria: [{field: "major_group", expected: "计算机类", status: "UNKNOWN"}],
  });
  assert.deepEqual(Array.from(majorMissing), ["未取得专业证据"]);
});

test("reviewTable 超过 3 条原因时精简展示并在 title 保留完整原因", () => {
  const ctx = loadReviews();
  const html = ctx.reviewTable([{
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
  assert.match(html, /学历不匹配；AI自动化要求未体现；ERP系统未体现 等4项/);
  assert.match(html, /title="学历不匹配；AI自动化要求未体现；ERP系统未体现；订单对账未体现"/);
});
