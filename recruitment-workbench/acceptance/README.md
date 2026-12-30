# 招聘筛选设置改造与验收

工作区根目录的 recruitment-workbench 用于启动，boss-agent/recruitment-workbench 为仓库副本。下列工作台文件已同步到两处。保留了工作区原有的未提交开发成果，没有提交或推送。

## 功能变化

| 项目 | 接手时的实现 | 本次实现 |
| --- | --- | --- |
| 普通填写 | 行编辑与矩阵分别维护，按文本回找 ID | 两种视图使用同一组行对象。支持多行粘贴、Enter 新增、删除、移动、独立复制 |
| 判定模式 | 默认显示两种模式 | 四种模式均可直接选用。核心与加分独立归一化，硬性项不计入分母 |
| 高级编辑 | 已有初版弹窗和本地示例推算 | 经验年限条件可独立配置。关键词、同义词、维度、排除词、相近业务共用草稿。其余类型提示使用默认解析 |
| 预览 | 前端构造结论 | 服务端通过 jobs、recognize、total 分段、校验及统计。逐段展示原文、月份、判定、原因、关键词命中与缺失 |
| 保存 | 部分输入即自动保存，演示仅更新内存 | 应用仅写主表草稿，保存筛选设置时提交。演示也使用隔离数据目录和真实保存接口 |
| 正式筛选 | 条件级自定义覆盖主要用于核心项 | 核心与加分均可由经验引擎认定，沿用现有全局判定与矩阵熔断逻辑 |

## 变更文件

| 文件 | 用途 |
| --- | --- |
| recruitment-workbench/app.js | 模式切换、统一行数据、批量录入、行操作及提交参数 |
| recruitment-workbench/condition-rule.js | 弹窗、模板与模型建议、校验、预览、草稿与保存 |
| recruitment-workbench/operations.js | 选岗、JD 同步、规则回填和旧配置提示 |
| recruitment-workbench/index.html | 静态资源版本 |
| recruitment-workbench/tailwind.css、recruitment-workbench/vendor/app.css | 工作台与弹窗样式及 Tailwind 构建产物，保留原产物中的类目与复核补充样式 |
| recruitment-workbench/integration.py | 经验年限解析、ID 绑定、预览、版本校验及岗位配置落盘 |
| recruitment-workbench/server.py | 预览路由及解析后绑定顺序 |
| recruitment-workbench/matrix_weights.py | 权重优先按 ID 绑定，兼容旧请求 |
| recruitment-workbench/task-parse.test.cjs | 更新事件委托、弹窗和确认按钮的测试环境 |
| recruitment-workbench/condition-browser.test.py | 新增 Chromium 离线验收与截图 |
| boss-agent/src/boss_agent/experience_policy.py | 避免非经验条件误用经验规则，限制相近业务仅在宽松模式参与 |
| boss-agent/src/boss_agent/recommendation.py | 将单条自定义经验认定接入加分项 |

工作区原有的 condition-rule.css、experience.js、experience-browser.test.py、job_profile.py、task_schema.py、task_snapshot.py 和 test_experience_policy.py 等仍保留。交付或迁移时应一并保留这些依赖。

## 数据流与边界

1. 每条条件保存 condition_id。文字、分值、必须满足、分组跟随行对象。移动保留 ID，复制创建新 ID。规则字典按 ID 索引。
2. 高级编辑深拷贝本条规则。帮我起草在连接模式复用 /api/experience 的 generate，参考本条、已有草稿与岗位 JD。离线或模型不可用时提示模板。采纳前确认，默认不开启。
3. 预览调用同一接口的 preview_condition，只在本地对模拟或手工粘贴的脱敏经历试算，不写候选人记录，不调用外部模型。字面命中只用于解释。原引擎需要模型核验时保留待核实，排除词也不会直接改成不符合。
4. 通过 /api/job-requirements 提交 job_id、行、规则及需要更新的判定参数。服务器校验版本、ID 和经验年限后落盘。遇到重名岗位按 ID 区分，不能仅凭名称核验时阻止 JD 抓取。旧数据不能唯一关联时需人工确认。
5. /api/plan 接收已保存且仍与当前行一致的规则。解析器返回的条件通过分组及规范化原文与请求行核对，再写入 condition_id。无法唯一关联自定义规则时阻止生成错误快照。复合条件建议拆行，同组同文的自定义经验条件需区分后保存。
6. 规则随 experience_policy.conditions 冻结进任务快照。确认后由原队列执行，按 ID 查找经验规则，再交给全局判定。修改后重新解析，不重算历史报告。

## 验收结果

- 新增 Chromium 条件测试通过。覆盖核心和加分多行粘贴、Enter、增删、复制、移动、改名确认、模式往返、标签增删去重、换示例、手工试算、草稿取消、保存刷新、两条规则同时进入快照、离线确认和筛选、恢复默认及主表取消。
- 矩阵核心分值 8、7、5 对应 40%、35%、25%，必选项排除在外。加分 6、4 对应 60%、40%。
- experience-browser.test.py 和 review-browser.test.py 通过，包含旧配置、排队版本、历史详情、人工复核及并发冲突。
- task-parse.test.cjs 6 项通过。Python 的 test_experience_policy.py、test_task_snapshot.py、test_workbench_category_api.py 和 test_matrix_scoring.py 共 71 项通过，2 项失败。
- test_http_snapshot_preview_uses_confirmed_ai_task[30] 和 test_http_confirmed_snapshot_offline_shadow_result 预期 30 人、实际 29 人，在独立导出的 Git HEAD 中同样失败。
- 原 workflow-browser.test.py 未通过。复跑在第 69 行检查“本科及以上，背景合适”是否生成 reference_conditions 时失败。当前解析路径会把未结构化要求转入语义核验。本次未改动原工作流断言或筛选人数逻辑。
- 未连接真实 BOSS、调用在线模型或发送候选人消息。在线 JD 同步、模型起草和真实模型判定未做联网验收。其他条件类型尚无同等的高级认定协议。

## 离线截图

[普通模式](normal.png) · [矩阵模式](matrix.png) · [高级编辑](advanced.png) · [保存刷新](reload.png)
