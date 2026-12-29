
# 相关经验认定 · 影子验证验收

本轮结论为 **PARTIAL**。默认关闭。仅在已确认的岗位快照预览中并行保留一套对照结论。运行逻辑在正式评估完成后执行，耗时会叠加。不会回写正式判定、分数、排序或联系名单。旧报告不重算。未连接真实招聘会话，未触发联系，未提交或推送。

## 如何使用

在招聘任务选择已同步的岗位，在要求下展开「相关经验认定标准」。开启后填写要求，在线模式会在空白草稿上推荐标准，也可主动生成或手动添加。检查目标名称、必要维度、相近业务和排除项后保存。已有草稿不会自动被覆盖。重新解析，核对影子版本，确认快照。建议初次验证使用离线演示。若使用在线工作台，请先关闭自动打招呼。自定义标准不控制原有联系流程。

候选人详情「相关经验 · 影子验证」可查看每段原文、计入月份、机器与人工判断。选择相关、无关或修改时间会要求填写依据。恢复机器判断会追加一条记录。沉淀规则时先查看建议与可能受影响的样本，确认后新增版本。恢复旧版需再次保存。演示模式不调用远程模型，可手工配置和复核。线上使用本地配置的兼容模型服务，传输经现有采集器脱敏的任职片段。未保存的草稿不参与运行。

## Phase 0 · PASS · 调用链审计

- 工作台的 app.js、condition-editor.js 和 task-workflow.js 组织要求及条件编辑。server.py 的 /api/plan 将自然语言交给 semantic_task_parser.py 和 task_parser.py，TaskSnapshots 绑定岗位 ID、版本、原文与解析元数据。integration.py 依据已确认快照执行预览。
- candidate_adapter.py 校验身份并处理 DOM 及 OCR 来源和采集警告。recommend_preview.py 的模型模式调用 resume_model.py。work_timeline.py 使用 index_work_periods 编号，模型决策按条件和编号返回。verify_work_periods 原本拒绝日期重叠引文，多个片段有一个失败就清空该段。职责所属标签没有独立字段。同段限制已有保护，跨经历边界仍依赖文本布局。
- 旧本地路径依赖作用域表达，模型路径可以理解同义词但缺少可配置语义边界。AI 不直接累计月数。rule_engine.py 保守处理无法核实的经历，但原先统一提示无法区分模型漏答、格式问题和真实缺失。recommendation.py 负责条件树、评分与排序。reviews.py、reviews.js 读取报告，人工复核另存。HR 日历周年规则和原有模型月份口径存在区别。
- 对脱敏三段样例实际调用原模型流程，出现 UNKNOWN，提示找不到同时可核验日期和职责的经历。影子流程同一输入得到 8、6、12，共 26 个月，达到 24 个月门槛。采用首尾月均计入的既有月份口径。没有原电脑那次响应，无法证明当时具体丢失在哪一步。

## Phase 1–8 · 实施结果

代码路径均相对于 boss-agent 仓库。工作台文件同步到了工作区根目录的同名副本，已核对文件哈希。

| 阶段 | 状态 | 变更、协议与证据 |
|---|---|---|
| 1 岗位配置 | PASS | recruitment-workbench/app.js、index.html、experience.js 提供折叠配置、增删维度、严格程度、生成与版本恢复。server.py 注册静态资源和 POST /api/experience。SQLite 的 experience_policies 按 job_id 和 version 追加，校验并发版本。实测 AI 生成两种目标，Chromium 完成保存和刷新。 |
| 2 快照与协议 | PASS | src/boss_agent/experience_policy.py 校验 enabled、version、policies，单项含 target_experience、description、strictness、dimensions、related_concepts、exclusions。元数据进入原快照封印。integration.py 只读入队版本。浏览器确认 v1 入队后保存 v2，报告仍为 v1。独立叶子按原 combine_status 执行 AND、OR、NOT。 |
| 3 归一化 | PARTIAL | 同一模块用 NFKC、大小写和空白归一，区分八类关系。严格模式核对必要维度直接原文，宽松模式要求相邻表达在已配置列表中。目标绑定使用规范化名称和既有 HR 字段，未做任意名称的自动模糊绑定。自然语言限制的解释仍依赖模型。 |
| 4 分段识别 | PARTIAL | 复用任职区间索引，保留来源、偏移、公司、职务、段内显式标签、内容、项目职责及业绩。模型逐段输出 MATCH、NO_MATCH、UNKNOWN、CONFLICT 及 FULL、PARTIAL、UNKNOWN。逐条检查引文原文与起止位置。无日期、无标识标签、复杂多栏 OCR 仍可能无法独立成段。 |
| 5 模型与降级 | PARTIAL | 复用 resume_agent.py 客户端。明确全程职责且具备必要维度才走窄范围本地判断。按候选人每项标准批量发送，超时 40 秒，最多两次尝试。手写结构校验，无新增依赖。进程内缓存 128 个批次，键含内容、版本、模型和提示词，报告保留调用、命中和耗时。未压测高并发，缓存按完整批次复用，统计在并发下可能有偏差。 |
| 6 时间与边界 | PARTIAL | 以 confirmed_months、possible_months、unknown_duration 存上下界。内部 UNKNOWN 对应待核实。支持去重、至今、明确子区间、最后 N 个月和上下限。精确到日或历史 HR 字段用周年阈值。部分相对区间采用整月并集。复杂的断续子区间未支持，持续时间无依据时待核实。 |
| 7 解释展示 | PASS | reviews.py、reviews.js、experience.js 在授权详情显示正式与影子对照，按段展开并高亮引文。候选人列表不下发影子履历正文。历史无字段时不渲染。 |
| 8 纠错沉淀 | PARTIAL | experience_reviews 以运行、候选人和版本追加，按条件和段索引定位。本次修改不影响原报告。已测并发冲突、候选人隔离、改时、撤销、版本恢复。AI 建议只在确认后新增辅助维度或排除项。影响范围依据同岗位可访问历史原文中包含该表达的样本，未做全量语义重判。在线建议到确认未完成真实交互验收。 |

## Phase 9 · 测试证据

### 真实模型，合成输入

使用项目 .env 通过原有兼容接口实际请求，未使用真实候选人。最初进程环境返回 401，按工作台启动方式加载本地配置后成功。以下为最终轮记录，不含岗位标准生成和复核建议的额外调用。测试脚本没有把预期标签传给模型。

| 指标 | 七种岗位业务样例 | 仓库既有 HR 样本 |
|---|---:|---:|
| 样本单位 | 27 段，7 批 | 21 份历史合成样本 |
| 与参考标签一致 | 27/27 | 21/21 |
| 精确率 | 14/14 | 未按段标注 |
| 召回率 | 14/14 | 未按段标注 |
| 误判率 | 0/11 个明确反例 | 未按段标注 |
| 漏判率 | 0/14 个正例 | 未按段标注 |
| 待核实比例 | 2/27，7.41% | 9/21，42.86% |
| 确认月份与分类同时正确 | 27/27 | 按历史条件判定比对 |
| 引文偏移校验通过 | 29/29 | 未独立统计 |
| 冷启动模型调用 | 7 次，平均每批 1 次 | 16 次，平均每份 0.76 次 |
| 认定阶段耗时 | 总计 13,000 ms，平均每批 1,857 ms | 总计 20,719 ms，平均每份 987 ms |
| 缓存命中率 | 首轮 0/7，原样重复 7/7，合计 50% | 未做热缓存复跑 |

业务样例 14 正例、11 明确反例、2 预期证据不足。两例 UNKNOWN 是一般电商运营和未明确平台的淘系运营。按三分类计准确率，正例返回 UNKNOWN 会记为漏判。最后 6 个月只算 6 个月。引用有效率检查来源和位置，不能单独证明业务理解正确。历史样本用仓库原有 expected，冲突在筛选层映射为 UNKNOWN。该组用于比较条件结论，不能和逐段分类混算。

首轮业务对照 26/27，模型把部分任期返回成完整句子。修复后一次复测仍有 26/27，同业务店长被归为相邻业务。区分角色差异和业务差异后，后续测试通过。历史样本从 16/21 到 20/21 再到 21/21，修复了周年边界、显式零经验和混合职责问题。两组均用于迭代，不能当作独立留出集或生产准确率承诺。

实际模型还成功提取了两项独立标准。复核建议单独使用真实模型和临时数据库，修正接口要求的 JSON 提示后生成可复用表达，并用模型引用的原文短语找回 1 份模拟历史样本。建议请求后版本仍为 1，显式保存才产生版本 2。该测试使用模拟历史报告读取器，未在真实招聘账号上做在线浏览器试验。

### 离线与兼容性

- **PASS** 新增 tests/test_experience_policy.py 共 28 项，通过时间区间、冲突、上下限、无日期、否定与标签隔离、跨岗、异常重试、条件树、历史、并发和显式零声明检查。异常模拟两次失败后待核实。无模拟结果混入上表。
- **PASS** recruitment-workbench/experience-browser.test.py 复用现有 Chromium 驱动与临时演示数据。输出记录为 PASS save/reload, queued v1 after v2 save, demo preview, detail, correction, date edit and undo。
- **PARTIAL** 相关 Python 测试 190 通过、4 失败。test_task_snapshot.py 两例及 test_shadow_rule_engine.py 一例预期 30 份而实际为 29，test_semantic_task_parser.py 的旧请求返回 400。前端 task-parse.test.cjs 为 5 通过、1 失败，模拟弹窗缺少 querySelectorAll。五个失败均在未修改的 fa28e3b 导出副本复现。本次保留原测试和正式流程。
- **BLOCKED** 未获得独立 HR 人员新标注的盲测集。已有用户案例和仓库预标注样本可作回归，无法验证真实招聘人群的误差。上线前还需要独立样本、多版 OCR 布局和延迟预算验收。当前继续保持影子模式。

### 复跑方法

在 boss-agent 目录用 PowerShell 运行。最后两行会使用本地模型配置并产生接口调用，输入为合成样例。

```powershell
$env:PYTHONPATH='src;recruitment-workbench;tests'
.venv/Scripts/python.exe -m pytest tests/test_experience_policy.py tests/test_work_timeline.py tests/test_candidate_evidence.py tests/test_workbench_reviews.py tests/test_task_snapshot.py tests/test_shadow_rule_engine.py tests/test_semantic_task_parser.py -q
node --test recruitment-workbench/task-parse.test.cjs
.venv/Scripts/python.exe recruitment-workbench/experience-browser.test.py
.venv/Scripts/python.exe -X utf8 tests/experience_benchmark.py
.venv/Scripts/python.exe -X utf8 tests/experience_history_benchmark.py
```
