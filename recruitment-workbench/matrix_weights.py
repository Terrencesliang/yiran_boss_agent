"""智能矩阵权重：把逐行权重与「必须满足」标记绑定到任务条件上。

招聘任务（/api/plan）与新招呼回复（new-greeting-*）共用这份逻辑。
"""
from dataclasses import replace


def apply_condition_meta(condition, weight: int, must_pass: bool):
    """递归将权重与必须满足标记写回叶子条件。"""
    if hasattr(condition, "conditions"):
        return replace(condition, conditions=[apply_condition_meta(child, weight, must_pass)
                                              for child in condition.conditions])
    return replace(condition, weight=weight, must_pass=must_pass)


def apply_matrix_weights(task, core_weights, bonus_weights):
    """将矩阵表单中的逐行权重与必选标记绑定到任务条件上。

    core_weights / bonus_weights 形如 [{"text": "本科及以上", "weight": 5, "must_pass": true}]，
    优先按 text 与条件原文匹配，匹配不到时按行号对齐。
    """
    def bind(conditions, items, *, allow_must: bool):
        if not isinstance(items, list) or not items:
            return conditions
        valid_items = [item for item in items if isinstance(item, dict) and str(item.get("text") or "").strip()]
        if not valid_items:
            return conditions
        updated = []
        for index, cond in enumerate(conditions):
            source = getattr(cond, "source", "") or ""
            matched = next((item for item in valid_items if source and str(item["text"]).strip() in source), None)
            if matched is None and index < len(valid_items):
                matched = valid_items[index]
            if matched is None:
                updated.append(cond)
                continue
            must_pass = bool(matched.get("must_pass")) if allow_must else False
            raw_weight = matched.get("weight", 1)
            weight = int(raw_weight) if isinstance(raw_weight, (int, float)) and int(raw_weight) >= 1 else 1
            updated.append(apply_condition_meta(cond, 1 if must_pass else weight, must_pass))
        return updated

    return replace(
        task,
        hard_filters=bind(task.hard_filters, core_weights, allow_must=True),
        soft_preferences=bind(task.soft_preferences, bonus_weights, allow_must=False),
    )
