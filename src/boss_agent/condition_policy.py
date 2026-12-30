"""Local evidence checks shared by single-condition preview and ranking."""
import re
from .major_catalog import find_major
from .rule_engine import Evidence, Finding

LEVELS = ("初中", "高中", "中专", "大专", "本科", "硕士", "博士")
OPTIONS = {
    "education": {"minimum": LEVELS, "maximum": LEVELS, "form": ("不限", "全日制", "非全日制"),
                  "graduation": ("不限", "已毕业", "在读")},
    "major": {}, "industry": {},
    "skill": {"proof": ("明确提及", "实践证据")},
    "generic": {"proof": ("明确提及", "实践证据", "证书证据")},
}


def settings(raw):
    kind = raw.get("kind", "experience")
    if kind == "experience":
        return {}
    options = raw.get("options", {})
    if kind not in OPTIONS or not isinstance(options, dict):
        raise ValueError("认定类型或选项无效")
    for name, choices in OPTIONS[kind].items():
        if options.get(name) not in choices:
            raise ValueError("请完整设置认定选项")
    if kind == "education" and LEVELS.index(options["minimum"]) > LEVELS.index(options["maximum"]):
        raise ValueError("学历下限不能高于上限")
    return {"kind": kind, "options": {k: options[k] for k in OPTIONS[kind]}}


def contains(line, word):
    pattern = re.escape(word)
    if re.match(r"[a-zA-Z0-9]", word):
        pattern = r"(?<![a-zA-Z0-9])" + pattern
    if re.search(r"[a-zA-Z0-9]$", word):
        pattern += r"(?![a-zA-Z0-9])"
    return bool(re.search(pattern, line, re.I))


def education(line, opts):
    levels = set(re.findall("初中|高中|中专|大专|专科|本科|学士|硕士|博士", line))
    levels = {{"专科": "大专", "学士": "本科"}.get(v, v) for v in levels}
    if not levels:
        return None
    if len(levels) != 1 or re.search("要求|优先|未取得|计划|准备|目标|肄业", line):
        return "UNKNOWN", "学历记录不明确"
    level = levels.pop()
    if not LEVELS.index(opts["minimum"]) <= LEVELS.index(level) <= LEVELS.index(opts["maximum"]):
        return ("FAIL" if "最高学历" in line else "UNKNOWN"), "当前学历不在指定范围内"
    form = "非全日制" if re.search("非全日制|函授|自考", line) else "全日制" if "全日制" in line else ""
    graduation = "在读" if re.search("在读|未毕业|预计毕业", line) else "已毕业" if "毕业" in line else ""
    for label, actual, required in [("学习形式", form, opts["form"]), ("毕业状态", graduation, opts["graduation"])]:
        if required != "不限" and required != actual:
            return ("FAIL" if actual else "UNKNOWN"), label + ("不符" if actual else "未注明")
    return "PASS", "同一记录满足学历范围、学习形式和毕业状态"


def inspect_line(line, policy):
    kind, opts = policy["kind"], policy["options"]
    if re.search(r"^(?:期望|求职意向|招聘要求|岗位要求|希望从事|目标职位)", line):
        return None
    if kind == "education":
        return education(line, opts)
    terms = policy["dimensions"][0]
    words = list(terms["concepts"])
    if policy["mode"] != "strict":
        words += terms["aliases"]
    if policy["mode"] == "loose":
        words += policy["adjacent_keywords"]
    excluded = policy["excluded_keywords"]
    if kind == "major":
        match = re.search(r"(?:所学)?专业\s*[:：]\s*([^，,；;|、\s]+)|([\w]+)专业(?:毕业|$)", line)
        if not match:
            return None
        name = (match[1] or match[2]).removesuffix("专业")
        major = find_major(name)
        names = {name}
        if major:
            names.update((major.name, major.group, major.code))
        hit = next((w for w in words if w in names), None)
        veto = next((w for w in excluded if w in names), None)
    else:
        hit = next((w for w in words if contains(line, w)), None)
        veto = next((w for w in excluded if contains(line, w)), None)
    if not (hit or veto):
        return None
    if re.search(r"未曾|不具备|不熟悉|不会|没有|未使用|不涉及|从未|无相关|并非|尚未|不属于|未取得|未参与|计划学习|希望学习", line):
        return "UNKNOWN", "存在否定或意向描述，不能作为肯定证据"
    if veto:
        return ("UNKNOWN", "命中与排除证据冲突") if hit else ("FAIL", "明确命中排除项「"+veto+"」")
    if kind == "industry" and not re.search("行业|领域|从事|任职|负责|主营|就职|工作经历|公司业务", line):
        return "UNKNOWN", "仅提及行业，缺少从业或业务证据"
    proof = opts.get("proof")
    if proof == "实践证据" and not re.search("负责|开发|设计|搭建|使用|操作|主导|实施|完成|运用|交付|制作|上线|编写", line):
        return "UNKNOWN", "命中「"+hit+"」，缺少同段实践证据"
    if proof == "证书证据" and not re.search("持有|取得|已获|证书编号|通过.{0,12}考试", line):
        return "UNKNOWN", "缺少持证或考试通过证据"
    return "PASS", "命中「"+hit+"」，满足证据要求"


def evaluate(sources, policy, field, expected):
    results = []
    for source, text in sources.items():
        if not isinstance(text, str):
            continue
        for match in re.finditer(r"[^\r\n。；;]+", text):
            result = inspect_line(match[0].strip(), policy)
            if result:
                results.append((*result, Evidence(source, match[0], match.start(), match.end(), field=field)))
    statuses = {row[0] for row in results}
    if {"PASS", "FAIL"} <= statuses or any("冲突" in r[1] for r in results):
        status, reason = "UNKNOWN", "存在冲突，请核对原文"
    elif not results:
        status, reason = "UNKNOWN", "未找到可核实的相关证据"
    else:
        status = "PASS" if "PASS" in statuses else "UNKNOWN" if "UNKNOWN" in statuses else "FAIL"
        reason = next(r[1] for r in results if r[0] == status)
    results.sort(key=lambda row: row[0] != status)
    return Finding(field, expected, status, reason, [r[2] for r in results[:8]], method="condition_policy")
