"""矩阵分档评分与核心熔断补偿机制单元测试。"""

from __future__ import annotations

import json
import unittest

from boss_agent.recommend_preview import load_preview_task
from boss_agent.recommendation import evaluate_matrix_scoring, rank_recruitment_preview
from boss_agent.resume_model import recognize_resume, requirement_key, with_recognized_resume_for_task
from boss_agent.rule_engine import extract_resume_evidence
from boss_agent.task_schema import Criterion, RecruitmentTask


class TestMatrixScoring(unittest.TestCase):
    def test_with_bonus_all_tiers_and_ordering(self) -> None:
        # S 档：核心全满 + 强加分 -> 90%~100%
        tier_s = evaluate_matrix_scoring(
            ["PASS", "PASS", "PASS"],
            [("PASS", 3), ("PASS", 2)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(tier_s["verdict"], "PASS")
        self.assertEqual(tier_s["match_tier"], "S")
        self.assertEqual(tier_s["match_percent"], 100)

        # A1 档：核心全满 + 无加分 -> 精准 80%
        tier_a1_zero = evaluate_matrix_scoring(
            ["PASS", "PASS", "PASS"],
            [("FAIL", 3), ("FAIL", 2)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(tier_a1_zero["verdict"], "PASS")
        self.assertEqual(tier_a1_zero["match_tier"], "A1")
        self.assertEqual(tier_a1_zero["match_percent"], 80)

        # A2 档：核心基本满足（含 0.5 部分满足）+ 强加分 -> 75%~79%，严格略低于 A1 的 80%
        tier_a2 = evaluate_matrix_scoring(
            ["PASS", "PASS", "PARTIAL"],
            [("PASS", 3), ("PASS", 2)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(tier_a2["verdict"], "PASS")
        self.assertEqual(tier_a2["match_tier"], "A2")
        self.assertTrue(75 <= tier_a2["match_percent"] <= 79)
        self.assertGreater(tier_a1_zero["match_percent"], tier_a2["match_percent"])

        # B 档（加分项 >= 3 条时启用补足门槛）：核心基本满足 + 加分不够 -> 50%~69% 且不满足
        tier_b = evaluate_matrix_scoring(
            ["PASS", "PASS", "FAIL"],
            [("PASS", 1), ("FAIL", 3), ("FAIL", 2)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(tier_b["verdict"], "FAIL")
        self.assertEqual(tier_b["match_tier"], "B")
        self.assertTrue(50 <= tier_b["match_percent"] <= 69)

        # C 档：核心低于熔断线 -> 直接熔断，不看加分项（即使加分拉满也不通过）
        tier_c = evaluate_matrix_scoring(
            ["PASS", "FAIL", "FAIL"],
            [("PASS", 3), ("PASS", 3)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(tier_c["verdict"], "FAIL")
        self.assertEqual(tier_c["match_tier"], "C")
        self.assertTrue(tier_c["core_circuit_broken"])
        self.assertIsNone(tier_c["bonus_ratio"])
        self.assertTrue(0 <= tier_c["match_percent"] <= 45)

    def test_weighted_bonus_distinguishes_item_importance(self) -> None:
        # 相同核心缺口下，命中高权重加分项（3+2=5/6=83.3%）可触发 A2 补偿通过
        high_weight_hit = evaluate_matrix_scoring(
            ["PASS", "PASS", "PARTIAL"],
            [("PASS", 3), ("PASS", 2), ("FAIL", 1)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        # 仅命中中低权重（2+1=3/6=50%）无法达到 80% 强加分线，落入 B 档不满足
        low_weight_hit = evaluate_matrix_scoring(
            ["PASS", "PASS", "PARTIAL"],
            [("FAIL", 3), ("PASS", 2), ("PASS", 1)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(high_weight_hit["verdict"], "PASS")
        self.assertEqual(high_weight_hit["match_tier"], "A2")
        self.assertEqual(low_weight_hit["verdict"], "FAIL")
        self.assertEqual(low_weight_hit["match_tier"], "B")
        self.assertGreater(high_weight_hit["match_percent"], low_weight_hit["match_percent"])

    def test_without_bonus_dynamic_normalization(self) -> None:
        # 无加分项且核心全满 -> 动态归一化上限 100%
        full_core = evaluate_matrix_scoring(["PASS", "PASS"], [], min_core_percent=60)
        self.assertEqual(full_core["verdict"], "PASS")
        self.assertEqual(full_core["match_tier"], "S")
        self.assertEqual(full_core["match_percent"], 100)

        # 无加分项且核心达标（加分项 < 3 条不设加分门槛）-> 直接通过并进入 A2 档（75%~79%）
        near_core = evaluate_matrix_scoring(["PASS", "PARTIAL"], [], min_core_percent=60)
        self.assertEqual(near_core["verdict"], "PASS")
        self.assertEqual(near_core["match_tier"], "A2")
        self.assertTrue(75 <= near_core["match_percent"] <= 79)

        # 加分项只有 1 条且未命中时，只要核心达标仍直接 PASS，命中加分排序高于未命中
        one_bonus_miss = evaluate_matrix_scoring(
            ["PASS", "PASS", "PARTIAL"],
            [("FAIL", 7)],
            min_core_percent=70,
            min_bonus_percent=40,
        )
        one_bonus_hit = evaluate_matrix_scoring(
            ["PASS", "PASS", "PARTIAL"],
            [("PASS", 7)],
            min_core_percent=70,
            min_bonus_percent=40,
        )
        self.assertEqual(one_bonus_miss["verdict"], "PASS")
        self.assertEqual(one_bonus_miss["match_tier"], "A2")
        self.assertEqual(one_bonus_hit["verdict"], "PASS")
        self.assertEqual(one_bonus_hit["match_tier"], "A2")
        self.assertGreaterEqual(one_bonus_hit["match_percent"], one_bonus_miss["match_percent"])

        # 无加分项且核心低于熔断线 -> 熔断 FAIL（0%~45%）
        broken = evaluate_matrix_scoring(["FAIL", "PARTIAL"], [], min_core_percent=60)
        self.assertEqual(broken["verdict"], "FAIL")
        self.assertEqual(broken["match_tier"], "C")
        self.assertTrue(broken["core_circuit_broken"])
        self.assertTrue(0 <= broken["match_percent"] <= 45)

    def test_rank_preview_skips_bonus_on_circuit_break_and_ranks_tiers(self) -> None:
        # 构造带权重加分项的矩阵任务，并校验序列化往返
        task = RecruitmentTask(
            job="后端工程师",
            hard_filters=[
                Criterion("skill_python", "verify", "熟悉Python", "核心1"),
                Criterion("skill_sql", "verify", "熟悉SQL", "核心2"),
            ],
            soft_preferences=[
                Criterion("bonus_k8s", "verify", "熟悉K8s", "高权加分", weight=3),
                Criterion("bonus_doc", "verify", "文档能力", "低权加分", weight=1),
            ],
            max_checks=10,
            target_success_count=5,
            action="screen",
            decision_mode="matrix",
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(load_preview_task(task.to_dict()), task)

        # 记录被调用过的加分项评估，用于验证熔断候选人不会触发加分项判断
        bonus_called_for: list[str] = []

        def fake_judge(rule: Criterion, sources: dict[str, str]) -> str:
            text = sources["detail"]
            if rule.field.startswith("bonus_"):
                bonus_called_for.append(text.splitlines()[0])
            marker = f"{rule.field}="
            for line in text.splitlines():
                if line.startswith(marker):
                    status = line.split("=", 1)[1].strip()
                    return json.dumps({"status": status, "evidence": [{"source": "detail", "quote": line}]})
            return json.dumps({"status": "FAIL", "evidence": [{"source": "detail", "quote": text.splitlines()[0]}]})

        candidates = [
            {
                "candidate_id": "cand_a2",
                "sources": {"detail": "cand_a2\nskill_python=PASS\nskill_sql=PARTIAL\nbonus_k8s=PASS\nbonus_doc=PASS"},
            },
            {
                "candidate_id": "cand_a1",
                "sources": {"detail": "cand_a1\nskill_python=PASS\nskill_sql=PASS\nbonus_k8s=FAIL\nbonus_doc=FAIL"},
            },
            {
                "candidate_id": "cand_broken",
                "sources": {"detail": "cand_broken\nskill_python=FAIL\nskill_sql=PASS\nbonus_k8s=PASS\nbonus_doc=PASS"},
            },
        ]

        report = rank_recruitment_preview(task, candidates, judge=fake_judge)
        # cand_a1（80%）与 cand_a2（78%）均通过，且 A1 排在 A2 前面
        ranked_ids = [item["candidate_id"] for item in report["ranked_candidates"]]
        self.assertEqual(ranked_ids, ["cand_a1", "cand_a2"])
        self.assertEqual(report["ranked_candidates"][0]["match_tier"], "A1")
        self.assertEqual(report["ranked_candidates"][0]["match_percent"], 80)
        self.assertEqual(report["ranked_candidates"][1]["match_tier"], "A2")
        self.assertTrue(75 <= report["ranked_candidates"][1]["match_percent"] <= 79)

        # cand_broken 核心满足率 50% < 60% 触发熔断，直接跳过加分项调用
        rejected_ids = [item["candidate_id"] for item in report["rejected_candidates"]]
        self.assertEqual(rejected_ids, ["cand_broken"])
        self.assertTrue(report["rejected_candidates"][0]["core_circuit_broken"])
        self.assertNotIn("cand_broken", bonus_called_for)

    def test_recognize_resume_accepts_partial_with_verified_evidence(self) -> None:
        # 验证 recognize_resume 接受 PARTIAL 并核验原文引用
        rule = Criterion("skill_sql", "verify", "熟悉SQL调优", "核心SQL")
        sources = {"ocr_text": "参与过基础MySQL查询编写与报表统计"}

        def fake_model(payload):
            return json.dumps({
                "education": [],
                "work": [],
                "decisions": [{
                    "id": 0,
                    "status": "PARTIAL",
                    "reason": "具备基础SQL能力，但缺少调优经验",
                    "evidence": [{"source": "ocr_text", "quote": "参与过基础MySQL查询编写"}],
                }],
            }, ensure_ascii=False)

        _, _, decisions, status = recognize_resume(sources, fake_model, [rule])
        self.assertEqual(status, "completed")
        finding = decisions[requirement_key(rule)]
        self.assertEqual(finding.status, "PARTIAL")
        self.assertEqual(len(finding.evidence), 1)
        self.assertEqual(finding.evidence[0].quote, "参与过基础MySQL查询编写")

    def test_staged_recognition_skips_bonus_model_call_on_circuit_break(self) -> None:
        # 构造矩阵任务：2 项核心 + 1 项高权加分
        core_py = Criterion("skill_python", "verify", "熟悉Python", "核心Python")
        core_sql = Criterion("skill_sql", "verify", "熟悉SQL", "核心SQL")
        bonus_k8s = Criterion("bonus_k8s", "verify", "熟悉K8s", "加分K8s", weight=3)
        task = RecruitmentTask(
            job="后端工程师",
            hard_filters=[core_py, core_sql],
            soft_preferences=[bonus_k8s],
            max_checks=5,
            target_success_count=2,
            action="screen",
            decision_mode="matrix",
            min_core_percent=60,
            min_bonus_percent=80,
        )

        # 场景 1：核心仅 50%（PASS + FAIL）确定熔断，模型只应被调用 1 次且不含加分项
        broken_calls: list[list[str]] = []

        def broken_model(payload):
            fields = [item["field"] for item in payload["requirements"]]
            broken_calls.append(fields)
            decisions = []
            for item in payload["requirements"]:
                st = "PASS" if item["field"] == "skill_python" else "FAIL"
                decisions.append({
                    "id": item["id"],
                    "status": st,
                    "reason": "核验原文",
                    "evidence": [{"source": "ocr_text", "quote": "三年Python开发，未接触数据库"}],
                })
            return json.dumps({"education": [], "work": [], "decisions": decisions}, ensure_ascii=False)

        broken_sources = {"ocr_text": "三年Python开发，未接触数据库"}
        broken_resume = extract_resume_evidence(broken_sources, candidate_id="c_broken")
        _, broken_findings, status = with_recognized_resume_for_task(broken_resume, "c_broken", broken_model, task)
        self.assertEqual(status, "completed")
        self.assertEqual(broken_calls, [["skill_python", "skill_sql"]])
        self.assertNotIn(requirement_key(bonus_k8s), broken_findings)

        # 场景 2：核心 75%（PASS + PARTIAL）未熔断，模型按两阶段调用 2 次并最终 A2 补偿通过
        passed_calls: list[list[str]] = []

        def passed_model(payload):
            fields = [item["field"] for item in payload["requirements"]]
            passed_calls.append(fields)
            status_map = {"skill_python": "PASS", "skill_sql": "PARTIAL", "bonus_k8s": "PASS"}
            decisions = [{
                "id": item["id"],
                "status": status_map[item["field"]],
                "reason": "核验原文",
                "evidence": [{"source": "ocr_text", "quote": "熟悉Python与基础SQL，有K8s生产经验"}],
            } for item in payload["requirements"]]
            return json.dumps({"education": [], "work": [], "decisions": decisions}, ensure_ascii=False)

        passed_sources = {"ocr_text": "熟悉Python与基础SQL，有K8s生产经验"}
        passed_resume = extract_resume_evidence(passed_sources, candidate_id="c_pass")
        updated_resume, passed_findings, status = with_recognized_resume_for_task(passed_resume, "c_pass", passed_model, task)
        self.assertEqual(status, "completed")
        self.assertEqual(passed_calls, [["skill_python", "skill_sql"], ["bonus_k8s"]])
        report = rank_recruitment_preview(task, [{
            "candidate_id": "c_pass",
            "sources": passed_sources,
            "capture_status": "complete",
            "structured_evidence": updated_resume,
            "model_findings": passed_findings,
        }])
        self.assertEqual(len(report["ranked_candidates"]), 1)
        self.assertEqual(report["ranked_candidates"][0]["match_tier"], "A2")
        self.assertTrue(75 <= report["ranked_candidates"][0]["match_percent"] <= 79)

    def test_must_pass_veto_and_weighted_core_ratio(self) -> None:
        # 必选项不满足时，即便非必选核心(6+4=10分)与加分全满，仍一票否决且不看加分
        vetoed = evaluate_matrix_scoring(
            [("FAIL", 1, True), ("PASS", 6, False), ("PASS", 4, False)],
            [("PASS", 5), ("PASS", 5)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(vetoed["verdict"], "FAIL")
        self.assertTrue(vetoed["must_pass_failed"])
        self.assertTrue(vetoed["core_circuit_broken"])
        self.assertIsNone(vetoed["bonus_ratio"])
        self.assertTrue(0 <= vetoed["match_percent"] <= 30)

        # 必选项通过且不占核心权重：仅非必选核心 6/10 = 60% 达标 + 加分满 -> A2 补偿通过
        weighted_pass = evaluate_matrix_scoring(
            [("PASS", 1, True), ("PASS", 6, False), ("FAIL", 4, False)],
            [("PASS", 5), ("PASS", 5)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(weighted_pass["verdict"], "PASS")
        self.assertEqual(weighted_pass["match_tier"], "A2")
        self.assertAlmostEqual(weighted_pass["core_ratio"], 0.6)

        # 非必选核心仅命中 4/10 = 40% < 60% -> 熔断（说明必选项未计入核心占比分母）
        weighted_broken = evaluate_matrix_scoring(
            [("PASS", 1, True), ("FAIL", 6, False), ("PASS", 4, False)],
            [("PASS", 5), ("PASS", 5)],
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(weighted_broken["verdict"], "FAIL")
        self.assertTrue(weighted_broken["core_circuit_broken"])
        self.assertFalse(weighted_broken["must_pass_failed"])
        self.assertAlmostEqual(weighted_broken["core_ratio"], 0.4)

        # 所有核心项均为必选项且全部 PASS -> 视为核心 100% 满足
        all_must = evaluate_matrix_scoring(
            [("PASS", 1, True), ("PASS", 1, True)],
            [],
            min_core_percent=60,
        )
        self.assertEqual(all_must["verdict"], "PASS")
        self.assertEqual(all_must["match_tier"], "S")
        self.assertEqual(all_must["match_percent"], 100)

    def test_staged_recognition_skips_bonus_on_must_pass_failure(self) -> None:
        # 必选项失败时，两阶段识别应在第 1 阶段直接停止，不调用大模型评加分项
        must_edu = Criterion("edu", "verify", "本科及以上", "本科", must_pass=True)
        core_lg = Criterion("langgraph", "verify", "会LangGraph", "LangGraph", weight=6)
        core_py = Criterion("python", "verify", "Python经验", "Python", weight=4)
        bonus_rag = Criterion("rag", "verify", "RAG经验", "RAG", weight=10)
        task = RecruitmentTask(
            job="AI工程师",
            hard_filters=[must_edu, core_lg, core_py],
            soft_preferences=[bonus_rag],
            max_checks=5,
            target_success_count=2,
            action="screen",
            decision_mode="matrix",
            min_core_percent=60,
            min_bonus_percent=80,
        )
        self.assertEqual(load_preview_task(task.to_dict()), task)

        calls: list[list[str]] = []

        def fake_model(payload):
            calls.append([item["field"] for item in payload["requirements"]])
            status_map = {"edu": "FAIL", "langgraph": "PASS", "python": "PASS"}
            decisions = [{
                "id": item["id"],
                "status": status_map[item["field"]],
                "reason": "核验原文",
                "evidence": [{"source": "ocr_text", "quote": "大专学历，精通LangGraph与Python"}],
            } for item in payload["requirements"]]
            return json.dumps({"education": [], "work": [], "decisions": decisions}, ensure_ascii=False)

        sources = {"ocr_text": "大专学历，精通LangGraph与Python"}
        resume = extract_resume_evidence(sources, candidate_id="c_must_fail")
        _, findings, status = with_recognized_resume_for_task(resume, "c_must_fail", fake_model, task)
        self.assertEqual(status, "completed")
        self.assertEqual(calls, [["edu", "langgraph", "python"]])
        self.assertNotIn(requirement_key(bonus_rag), findings)

    def test_resume_keywords_returns_citation_and_enforces_ascii_word_boundary(self) -> None:
        task = RecruitmentTask(
            job="AI工程师",
            hard_filters=[Criterion("resume_keywords", "has_any", ["AI", "RAG"], "有 AI 或 RAG 经验")],
            soft_preferences=[],
            max_checks=5,
            target_success_count=2,
            action="screen",
            decision_mode="strict_core",
        )
        # 仅含 email/detail 时不应被短英文关键词 "AI" 误命中
        false_candidate = {
            "candidate_id": "c_false",
            "sources": {"ocr_text": "联系 email 查看 detail 页面，有前端开发经验"},
        }
        true_candidate = {
            "candidate_id": "c_true",
            "sources": {"ocr_text": "主导过企业级 RAG 知识库与 AI Agent 落地"},
        }
        preview = rank_recruitment_preview(task, [false_candidate, true_candidate])
        self.assertEqual([row["candidate_id"] for row in preview["rejected_candidates"]], ["c_false"])
        self.assertEqual([row["candidate_id"] for row in preview["ranked_candidates"]], ["c_true"])
        finding = preview["ranked_candidates"][0]["hard_filters"][0]
        self.assertEqual(finding["status"], "PASS")
        self.assertTrue(finding["evidence"])

    def test_weighted_mode_does_not_downgrade_partial_core_pass_with_unknown_item(self) -> None:
        task = RecruitmentTask(
            job="后端工程师",
            hard_filters=[
                Criterion("education_level", "gte", "bachelor", "本科及以上"),
                Criterion("resume_keywords", "has_any", ["Python"], "会 Python"),
                Criterion("major", "equals", "计算机科学与技术", "计算机专业"),
            ],
            soft_preferences=[
                Criterion("resume_keywords", "has_any", ["LangGraph"], "有 LangGraph 经验"),
            ],
            max_checks=5,
            target_success_count=2,
            action="greet",
            decision_mode="weighted",
            min_core_percent=60,
            min_bonus_count=1,
        )
        # 满足 2/3 核心（67% >= 60%）且满足 1 条加分，专业字段缺失（UNKNOWN）时仍应通过预览
        candidate = {
            "candidate_id": "c_weighted",
            "sources": {"ocr_text": "教育经历：本科 某大学\n工作经历：熟悉 Python 与 LangGraph 开发"},
        }
        preview = rank_recruitment_preview(task, [candidate])
        self.assertEqual([row["candidate_id"] for row in preview["ranked_candidates"]], ["c_weighted"])
        self.assertEqual(preview["ranked_candidates"][0]["eligibility_status"], "PASS")
        self.assertEqual(preview["contact_preview"], ["c_weighted"])

    def test_fuzzy_quote_location_recovers_ocr_wrapping_and_paraphrase_while_blocking_forged_facts(self) -> None:
        rule_op = Criterion("job_related_requirement", "verify", "有电商大促和投放经验", "有电商大促和投放经验")
        rule_edu = Criterion("education_level", "gte", "master", "硕士及以上")
        sources = {
            "ocr_text": (
                "教育经历\n"
                "学历：本科\n"
                "工作经历\n"
                "2022.03 - 2025.04 某美妆品牌 天猫店铺运营\n"
                "主导双11大促活动策划\n及千川付费推广投放，年GMV突破3000万。"
            )
        }
        task = RecruitmentTask(
            job="电商运营",
            hard_filters=[rule_op],
            soft_preferences=[rule_edu],
            max_checks=5,
            target_success_count=2,
            action="screen",
            decision_mode="strict_core",
        )

        # 1) 模型引用去掉了 OCR 换行并轻微改写连接词（“及”->“与”），应通过相似度回溯定位并判 PASS
        # 2) 模型伪造“学历：硕士”与原文“学历：本科”冲突，必须被拦截降级为 UNKNOWN
        def fake_model(payload):
            return "```json\n" + json.dumps({
                "education": [],
                "work": [],
                "decisions": [
                    {
                        "id": 0,
                        "status": "PASS",
                        "reason": "负责天猫店铺双11大促与千川投放，符合要求",
                        "evidence": [{"source": "ocr_text", "quote": "主导双11大促活动策划与千川付费推广投放，年GMV突破3000万"}],
                    },
                    {
                        "id": 1,
                        "status": "PASS",
                        "reason": "硕士学历",
                        "evidence": [{"source": "ocr_text", "quote": "学历：硕士"}],
                    },
                ],
            }, ensure_ascii=False) + "\n```"

        resume = extract_resume_evidence(sources, candidate_id="c_fuzzy")
        updated, findings, status = with_recognized_resume_for_task(resume, "c_fuzzy", fake_model, task)
        self.assertEqual(status, "completed")
        preview = rank_recruitment_preview(
            task,
            [{"candidate_id": "c_fuzzy", "sources": sources, "structured_evidence": updated, "model_findings": findings}],
        )
        self.assertEqual([row["candidate_id"] for row in preview["ranked_candidates"]], ["c_fuzzy"])
        hard_finding = preview["ranked_candidates"][0]["hard_filters"][0]
        self.assertEqual(hard_finding["status"], "PASS")
        # 回写的引文必须是简历原文中的精确连续切片
        quote = hard_finding["evidence"][0]["quote"]
        self.assertIn(quote, sources["ocr_text"])
        soft_finding = preview["ranked_candidates"][0]["soft_preferences"][0]
        self.assertEqual(soft_finding["status"], "UNKNOWN")

    def test_matrix_weights_bidirectional_matching_avoids_index_shift(self) -> None:
        import importlib.util
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "recruitment-workbench" / "matrix_weights.py"
        spec = importlib.util.spec_from_file_location("matrix_weights_test_mod", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # 第一行拆出两个子条件时，第二行的权重与红线不应发生错位偏移
        task = RecruitmentTask(
            job="电商运营",
            hard_filters=[
                Criterion("education_level", "gte", "bachelor", "本科及以上"),
                Criterion("experience_months", "gte", 36, "3年电商经验"),
                Criterion("job_related_requirement", "verify", "熟悉千川投放", "熟悉千川投放"),
            ],
            soft_preferences=[],
            max_checks=5,
            target_success_count=2,
            action="screen",
            decision_mode="matrix",
        )
        weighted = mod.apply_matrix_weights(
            task,
            [
                {"text": "本科及以上，3年电商经验", "weight": 8, "must_pass": True},
                {"text": "熟悉千川投放", "weight": 4, "must_pass": False},
            ],
            [],
        )
        self.assertTrue(weighted.hard_filters[0].must_pass)
        self.assertTrue(weighted.hard_filters[1].must_pass)
        self.assertFalse(weighted.hard_filters[2].must_pass)
        self.assertEqual(weighted.hard_filters[2].weight, 4)

    def test_strict_core_requires_all_core_without_bonus_compensation(self) -> None:
        from pathlib import Path
        from boss_agent.recommend_contact import run_recruitment_contacts

        task = RecruitmentTask(
            job="AI电商运营助理",
            hard_filters=[
                Criterion("education_level", "gte", "bachelor", "本科及以上"),
                Criterion("resume_keywords", "has_any", ["AI自动化"], "具备电商AI自动化实操经验"),
            ],
            soft_preferences=[
                Criterion("resume_keywords", "has_any", ["天猫"], "天猫店铺全链路运营经验"),
                Criterion("resume_keywords", "has_any", ["直播"], "达人对接与直播间操盘经验"),
                Criterion("resume_keywords", "has_any", ["Prompt"], "AI工作流与Prompt沉淀经验"),
                Criterion("resume_keywords", "has_any", ["跨团队"], "跨团队项目推进与配合经验"),
            ],
            max_checks=10,
            target_success_count=5,
            action="greet",
            decision_mode="strict_core",
        )
        candidates = [
            {
                "candidate_id": "c_full_core_zero_bonus",
                "capture_status": "complete",
                "sources": {"ocr_text": "学历：本科\n工作经历：负责电商AI自动化流程搭建"},
            },
            {
                "candidate_id": "c_high_bonus_missing_core",
                "capture_status": "complete",
                "sources": {
                    "ocr_text": "学历：大专\n工作经历：负责电商AI自动化、天猫店铺运营、直播间操盘以及Prompt工作流沉淀和跨团队协作"
                },
            },
            {
                "candidate_id": "c_core_fail_and_unknown",
                "capture_status": "complete",
                "sources": {
                    "ocr_text": "学历：大专\n工作经历：负责天猫店铺运营、直播间操盘、Prompt沉淀和跨团队协作"
                },
            },
        ]
        preview = rank_recruitment_preview(task, candidates)
        self.assertEqual(
            {row["candidate_id"] for row in preview["ranked_candidates"]},
            {"c_full_core_zero_bonus"},
        )
        self.assertEqual(
            {row["candidate_id"] for row in preview["rejected_candidates"]},
            {"c_high_bonus_missing_core", "c_core_fail_and_unknown"},
        )
        self.assertEqual(
            set(preview["contact_preview"]),
            {"c_full_core_zero_bonus"},
        )
        # 验证核心全满候选人可通过白名单校验，而加分再多但核心未满的候选人会被拒绝
        dry = run_recruitment_contacts(
            client=None,
            report=preview,
            candidate_ids=["c_full_core_zero_bonus"],
            send=False,
            state_path=Path("/tmp/test_strict_core_contacts_state.json"),
        )
        self.assertEqual(dry["candidate_ids"], ["c_full_core_zero_bonus"])
        with self.assertRaisesRegex(ValueError, "shortlist_not_qualified_in_preview"):
            run_recruitment_contacts(
                client=None,
                report=preview,
                candidate_ids=["c_high_bonus_missing_core"],
                send=False,
                state_path=Path("/tmp/test_strict_core_contacts_state.json"),
            )


if __name__ == "__main__":
    unittest.main()
