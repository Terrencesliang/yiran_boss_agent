"""矩阵分档评分与核心熔断补偿机制单元测试。"""

from __future__ import annotations

import json
import unittest

from boss_agent.recommend_preview import load_preview_task
from boss_agent.recommendation import evaluate_matrix_scoring, rank_recruitment_preview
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

        # B 档：核心基本满足 + 加分不够 -> 50%~69% 且不满足
        tier_b = evaluate_matrix_scoring(
            ["PASS", "PASS", "FAIL"],
            [("PASS", 1), ("FAIL", 3)],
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

        # 无加分项且核心基本满足 -> 不直接熔断，返回 UNKNOWN 待定复核（60%~74%）
        near_core = evaluate_matrix_scoring(["PASS", "PARTIAL"], [], min_core_percent=60)
        self.assertEqual(near_core["verdict"], "UNKNOWN")
        self.assertEqual(near_core["match_tier"], "B")
        self.assertTrue(60 <= near_core["match_percent"] <= 74)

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


if __name__ == "__main__":
    unittest.main()
