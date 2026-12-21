"""新招呼自动回复筛选任务解析单元测试。"""

# 导入路径处理工具
from pathlib import Path
# 导入系统路径控制模块
import sys
# 导入临时目录上下文管理器
import tempfile
# 导入标准库单元测试框架
import unittest


# 定位项目根目录
ROOT = Path(__file__).resolve().parents[1]
# 定位业务源码目录
SRC_DIR = ROOT / "src"
# 定位工作台源码目录
WORKBENCH_DIR = ROOT / "recruitment-workbench"
# 将源码与工作台目录加入模块搜索路径
for directory in (SRC_DIR, WORKBENCH_DIR):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

# 导入工作台核心类
from integration import Workbench


class TestNewGreetingTask(unittest.TestCase):
    def test_accepts_natural_language_and_aligns_matrix_weights(self) -> None:
        # 构造与报错现场一致的 11 条核心要求及权重配置
        core_weights = [
            {"text": "大专及以上学历", "weight": 8, "must_pass": True},
            {"text": "1年以上电商客服经验", "weight": 9, "must_pass": False},
            {"text": "打字速度≥60字/分钟，准确率高", "weight": 8, "must_pass": False},
            {"text": "熟练使用千牛等电商客服工具", "weight": 9, "must_pass": False},
            {"text": "接触过智能客服系统", "weight": 6, "must_pass": False},
            {"text": "逻辑清晰、情绪稳定、抗压能力强", "weight": 8, "must_pass": False},
            {"text": "具备良好的服务意识和同理心", "weight": 8, "must_pass": False},
            {"text": "通过千牛（淘宝/天猫）、京麦（京东）、抖音电商后台、小红书商家后台等工具处理售前咨询、售后问题、物流查询等常规需求", "weight": 9, "must_pass": False},
            {"text": "确保各平台平均响应时长达标（通常≤15秒），高峰期灵活调配资源，保障用户体验", "weight": 8, "must_pass": False},
            {"text": "确保各店铺咨询满意度＞98%", "weight": 8, "must_pass": False},
            {"text": "接受早班（公司办公）、晚班（居家办公）及周末居家排班，月休5天及节假日", "weight": 7, "must_pass": False},
        ]
        # 构造含逗号加分项的 4 条加分配置
        bonus_weights = [
            {"text": "计算机专业优先", "weight": 5},
            {"text": "有美妆客服经验", "weight": 6},
            {"text": "具备基础的数据分析能力（Excel透视表、简单函数）", "weight": 5},
            {"text": "对AI/大语言模型有兴趣，愿意探索新工具提升工作效率", "weight": 4},
        ]
        # 组装新招呼自动回复表单载荷
        payload = {
            "job": "客服专员 _ 深圳 5-10K",
            "decision_mode": "matrix",
            "min_core_percent": 70,
            "min_bonus_percent": 40,
            "criteria": "\n".join(item["text"] for item in core_weights),
            "preferences": "\n".join(item["text"] for item in bonus_weights),
            "core_weights": core_weights,
            "bonus_weights": bonus_weights,
        }
        # 在独立临时目录下构造工作台并执行任务解析
        with tempfile.TemporaryDirectory() as tmp:
            desk = Workbench(Path(tmp) / "runtime", ROOT, "http://127.0.0.1:9445")
            task = desk.new_greeting_task(payload)
        # 校验未再遗留参考条件
        self.assertEqual(task.reference_conditions, [])
        # 校验核心条件条数与表单逐行一致
        self.assertEqual(len(task.hard_filters), len(core_weights))
        # 校验加分条件条数与表单逐行一致（含逗号项未拆分泄漏）
        self.assertEqual(len(task.soft_preferences), len(bonus_weights))
        # 校验结构化核心条件保留字段解析且必选标记生效
        self.assertEqual(task.hard_filters[0].field, "education_level")
        self.assertTrue(task.hard_filters[0].must_pass)
        self.assertEqual(task.hard_filters[1].field, "experience_months:电商客服")
        self.assertEqual(task.hard_filters[1].weight, 9)
        # 校验自然语言核心要求已转为语义核验条件并保留原行文本与权重
        self.assertEqual(task.hard_filters[2].field, "job_related_requirement")
        self.assertEqual(task.hard_filters[2].operator, "verify")
        self.assertEqual(task.hard_filters[2].source, "打字速度≥60字/分钟，准确率高")
        self.assertEqual(task.hard_filters[2].weight, 8)
        # 校验结构化加分项专业值自动归入目录大类且权重对齐
        self.assertEqual(task.soft_preferences[0].field, "major_group")
        self.assertEqual(task.soft_preferences[0].value, "计算机类")
        self.assertEqual(task.soft_preferences[0].source, "计算机专业优先")
        self.assertEqual(task.soft_preferences[0].weight, 5)
        # 校验含逗号的加分项整行保留在加分项中且权重对齐
        self.assertEqual(task.soft_preferences[3].field, "job_related_preference")
        self.assertEqual(task.soft_preferences[3].operator, "verify")
        self.assertEqual(task.soft_preferences[3].source, "对AI/大语言模型有兴趣，愿意探索新工具提升工作效率")
        self.assertEqual(task.soft_preferences[3].weight, 4)

    def test_still_blocks_sensitive_conditions(self) -> None:
        # 构造包含性别限制的核心要求载荷
        payload = {
            "job": "客服专员 _ 深圳 5-10K",
            "criteria": "大专及以上学历\n限男性",
            "preferences": "",
        }
        # 校验敏感条件依然会被拦截
        with tempfile.TemporaryDirectory() as tmp:
            desk = Workbench(Path(tmp) / "runtime", ROOT, "http://127.0.0.1:9445")
            with self.assertRaisesRegex(ValueError, "筛选要求还不能执行"):
                desk.new_greeting_task(payload)

    def test_still_blocks_mismatched_job(self) -> None:
        # 构造声明岗位与所选岗位不一致的载荷
        payload = {
            "job": "客服专员 _ 深圳 5-10K",
            "criteria": "岗位：前端工程师\n大专及以上学历",
            "preferences": "",
        }
        # 校验岗位不一致依然报错
        with tempfile.TemporaryDirectory() as tmp:
            desk = Workbench(Path(tmp) / "runtime", ROOT, "http://127.0.0.1:9445")
            with self.assertRaisesRegex(ValueError, "筛选要求中指定的岗位与所选岗位不一致"):
                desk.new_greeting_task(payload)

    def test_still_blocks_conflicting_duration(self) -> None:
        # 构造互相矛盾的工作年限核心要求
        payload = {
            "job": "客服专员 _ 深圳 5-10K",
            "criteria": "2年以上电商客服经验\n电商客服经验不超过6个月",
            "preferences": "",
        }
        # 校验互斥区间依然会被阻断
        with tempfile.TemporaryDirectory() as tmp:
            desk = Workbench(Path(tmp) / "runtime", ROOT, "http://127.0.0.1:9445")
            with self.assertRaisesRegex(ValueError, "筛选要求还不能执行"):
                desk.new_greeting_task(payload)


def test_grouped_greeting_preserves_one_finding_per_requirement(tmp_path, monkeypatch):
    desk = Workbench(tmp_path, ROOT, "mock://test", mock_dir=tmp_path)
    monkeypatch.setattr("integration.with_recognized_resume", lambda resume, *args: (resume, {}, "completed"))
    monkeypatch.setattr("integration.with_recognized_resume_for_task", lambda resume, *args: (resume, {}, "completed"))
    for first in ["本科或硕士", "不接受大专", "全日制本科及计算机相关专业或双一流院校无专业限制"]:
        task = desk.new_greeting_task({"job": "运营", "criteria": first + "\n熟悉Excel",
                                       "preferences": "熟悉SQL或熟悉Python"})
        decision = desk.evaluate_new_greeting(task, "demo", "学历：本科")["decision"]
        assert [(row["kind"], row["requirement"]) for row in decision["conditions"]] == [
            ("core", first), ("core", "熟悉Excel"), ("bonus", "熟悉SQL或熟悉Python")]
        if first in {"本科或硕士", "不接受大专"}:
            assert decision["conditions"][0]["status"] == "PASS"
    matrix = desk.new_greeting_task({"job": "运营", "criteria": "本科或硕士", "decision_mode": "matrix",
                                     "preferences": "熟悉SQL或熟悉Python"})
    decision = desk.evaluate_new_greeting(matrix, "demo", "学历：本科")["decision"]
    assert decision["conditions"][0]["status"] == "PASS"
    assert decision["conditions"][1]["requirement"] == "熟悉SQL或熟悉Python"


if __name__ == "__main__":
    # 支持直接执行本测试文件
    unittest.main()
