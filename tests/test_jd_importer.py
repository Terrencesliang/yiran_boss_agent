"""JD 精炼提炼 Prompt 与后处理去重/限流/噪声过滤测试。"""

import importlib.util
import json
from pathlib import Path


def _load_jd_importer():
    path = Path(__file__).resolve().parents[1] / "recruitment-workbench" / "jd_importer.py"
    spec = importlib.util.spec_from_file_location("jd_importer_test_module", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_jd_system_prompt_enforces_concise_verifiable_points() -> None:
    mod = _load_jd_importer()
    prompt = mod.JD_SYSTEM_PROMPT
    assert "不设条数上限" not in prompt
    assert f"最多 {mod.MAX_CORE_REQUIREMENTS} 条" in prompt
    assert f"最多 {mod.MAX_BONUS_ITEMS} 条" in prompt
    assert "日常职责" in prompt
    assert "软素质" in prompt


def test_parse_jd_filters_soft_noise_dedupes_and_caps_by_priority(monkeypatch) -> None:
    mod = _load_jd_importer()
    monkeypatch.setattr(mod, "load_local_llm_env", lambda override=True: None)
    monkeypatch.setenv("BOSS_AGENT_LLM_API_KEY", "test-key")
    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "test-model")

    fake_response = {
        "core_requirements": [
            {"text": "1. 本科及以上学历。", "weight": 8, "must_pass": True},
            {"text": "具有良好的沟通能力和抗压能力", "weight": 7, "must_pass": False},
            {"text": "2、3年以上天猫/淘宝店铺运营经验；", "weight": 9, "must_pass": False},
            {"text": "本科及以上学历", "weight": 6, "must_pass": False},
            {"text": "熟悉千川或直通车付费投放", "weight": 8, "must_pass": False},
            {"text": "具备美妆或个护类目运营背景", "weight": 7, "must_pass": False},
            {"text": "有独立店铺大促活动策划经验", "weight": 6, "must_pass": False},
            {"text": "会基础办公软件操作", "weight": 2, "must_pass": False},
        ],
        "bonus_items": [
            {"text": "本科及以上学历", "weight": 9},
            {"text": "有团队协作精神与责任心", "weight": 8},
            {"text": "1) 操盘过千万级单品", "weight": 9},
            {"text": "有抖音小店搭建经验", "weight": 7},
            {"text": "熟悉小红书种草投放", "weight": 6},
            {"text": "有知名美妆品牌背景", "weight": 5},
            {"text": "有内容脚本能力", "weight": 2},
        ],
    }
    monkeypatch.setattr(
        mod,
        "_request_json_completion",
        lambda *args, **kwargs: "```json\n" + json.dumps(fake_response, ensure_ascii=False) + "\n```",
    )

    result = mod.parse_jd_with_llm("任意岗位 JD 原文")
    core_texts = [item["text"] for item in result["core_requirements"]]
    bonus_texts = [item["text"] for item in result["bonus_items"]]

    # 软素质套话、重复项被过滤，低权重项被按上限裁剪且保留必选红线与原有顺序
    assert len(core_texts) == mod.MAX_CORE_REQUIREMENTS
    assert core_texts == [
        "本科及以上学历",
        "3年以上天猫/淘宝店铺运营经验",
        "熟悉千川或直通车付费投放",
        "具备美妆或个护类目运营背景",
        "有独立店铺大促活动策划经验",
    ]
    assert result["core_requirements"][0]["must_pass"] is True

    # 加分项去除了与核心重复的“本科及以上学历”、软素质空话及低权重超限项
    assert len(bonus_texts) == mod.MAX_BONUS_ITEMS
    assert bonus_texts == [
        "操盘过千万级单品",
        "有抖音小店搭建经验",
        "熟悉小红书种草投放",
        "有知名美妆品牌背景",
    ]
