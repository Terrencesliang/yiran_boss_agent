"""智能矩阵权重：把逐行权重与「必须满足」标记绑定到任务条件上。

招聘任务（/api/plan）与新招呼回复（new-greeting-*）共用这份逻辑。
"""
from dataclasses import replace
from difflib import SequenceMatcher
import math
import re


def _norm_text(value: str) -> str:
    return re.sub(r"[\s，。；;、,：:（）()]+", "", str(value or "")).lower()


def _text_similarity(a: str, b: str) -> float:
    na, nb = _norm_text(a), _norm_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        return 0.85 + 0.14 * (min(len(na), len(nb)) / max(len(na), len(nb)))
    grams_a = {na[i:i + 2] for i in range(len(na) - 1)} if len(na) >= 2 else {na}
    grams_b = {nb[i:i + 2] for i in range(len(nb) - 1)} if len(nb) >= 2 else {nb}
    jaccard = len(grams_a & grams_b) / len(grams_a | grams_b) if (grams_a | grams_b) else 0.0
    return 0.5 * jaccard + 0.5 * SequenceMatcher(None, na, nb).ratio()


def _valid_weight(raw) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return 1
    return max(1, min(10, round(raw)))


def apply_condition_meta(condition, weight: int, must_pass: bool):
    """递归将权重与必须满足标记写回叶子条件。"""
    if hasattr(condition, "conditions"):
        return replace(condition, conditions=[apply_condition_meta(child, weight, must_pass)
                                              for child in condition.conditions])
    return replace(condition, weight=weight, must_pass=must_pass)


def apply_matrix_weights(task, core_weights, bonus_weights):
    """将矩阵表单中的逐行权重与必选标记绑定到任务条件上。

    core_weights / bonus_weights 形如 [{"text": "本科及以上", "weight": 5, "must_pass": true}]，
    优先按归一化文本与双向包含/相似度匹配，避免一行拆多条件后错位，匹配不到时再按行号兜底。
    """
    def bind(conditions, items, *, allow_must: bool):
        if not isinstance(items, list) or not items:
            return conditions
        valid_items = [item for item in items if isinstance(item, dict) and str(item.get("text") or "").strip()]
        if not valid_items:
            return conditions
        by_id = {item["condition_id"]: item for item in valid_items if item.get("condition_id")}
        updated = []
        for index, cond in enumerate(conditions):
            source = getattr(cond, "source", "") or ""
            matched = by_id.get(getattr(cond, "condition_id", ""))
            if matched is None and source:
                scored = [(_text_similarity(str(item["text"]), source), item) for item in valid_items]
                best_score, best_item = max(scored, key=lambda pair: pair[0])
                if best_score >= 0.45:
                    matched = best_item
            if matched is None and index < len(valid_items):
                matched = valid_items[index]
            if matched is None:
                updated.append(cond)
                continue
            must_pass = bool(matched.get("must_pass")) if allow_must else False
            weight = _valid_weight(matched.get("weight", 1))
            updated.append(apply_condition_meta(cond, 1 if must_pass else weight, must_pass))
        return updated

    return replace(
        task,
        hard_filters=bind(task.hard_filters, core_weights, allow_must=True),
        soft_preferences=bind(task.soft_preferences, bonus_weights, allow_must=False),
    )
