"""证据型判定器：行业 / 项目 / 技能经历（影子模式）。

原则：
- 关键词只负责召回，是否算“有经历”要看出现在哪个段落、有没有被否定；
- 证据不足一律 UNKNOWN，不当作不满足；
- 多来源（DOM / OCR）结论相反时给 CONFLICT；
- 无法可靠判定的条件给 NOT_EVALUABLE，交人工。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

MATCH = "MATCH"
NOT_MATCH = "NOT_MATCH"
UNKNOWN = "UNKNOWN"
CONFLICT = "CONFLICT"
NOT_EVALUABLE = "NOT_EVALUABLE"

SECTION_PATTERNS = (
    ("work", r"(工作经历|工作经验|任职经历|职业经历|实习经历)"),
    ("project", r"(项目经历|项目经验)"),
    ("skill", r"(专业技能|技能特长|技能|技术栈|擅长)"),
    ("intent", r"(求职意向|期望职位|期望行业|期望城市|最近关注|自我评价|个人优势)"),
    ("education", r"(教育经历|教育背景|教育)"),
)

# 同义词/上位词：命中任一词即视为命中该主题
TAXONOMY: dict[str, tuple[str, ...]] = {
    "电商": ("电商", "电子商务", "天猫", "淘宝", "京东", "拼多多", "抖店", "抖音电商",
             "直播带货", "亚马逊", "独立站", "shopify", "跨境电商", "店铺运营"),
    "RAG": ("rag", "检索增强", "向量检索", "知识库检索", "embedding", "向量数据库"),
    "Agent": ("agent", "智能体", "multi-agent", "工作流编排", "function calling"),
    "人事": ("人事", "人力资源", "hr", "招聘", "员工关系", "薪酬", "绩效"),
}

NEGATIONS = (
    "不考虑", "不招", "排除", "不要", "无需", "没有", "未曾", "从未",
    "并非", "不是", "不做", "不负责", "不涉及", "未参与", "未接触", "未做过", "没做过", "暂无",
)
# 排除含单字否定语素但表达正向语义的高频词，避免误杀
POSITIVE_PREFIX_EXCLUSIONS = ("非常", "不断", "不仅", "不但", "不止", "不错", "未来", "无缝", "无限", "无比", "无障碍")
SINGLE_NEGATION_RE = re.compile(r"(?:无|没|未|非)(?:相关|实际|直接|做过|参与|接触)?$")
HEDGE_TERMS = ("了解", "熟悉", "知道", "听说过", "感兴趣", "希望", "想从事", "期望")
ACTION_TERMS = ("负责", "参与", "主导", "搭建", "落地", "运营", "开发", "实施", "管理", "交付")


@dataclass
class ExperienceVerdict:
    state: str
    reason: str
    quotes: list[str] = field(default_factory=list)
    sections: list[str] = field(default_factory=list)
    matched_terms: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "state": self.state,
            "reason": self.reason,
            "quotes": self.quotes,
            "sections": self.sections,
            "matched_terms": self.matched_terms,
        }


def expand_terms(keywords: list[str]) -> list[str]:
    terms: list[str] = []
    for keyword in keywords:
        value = str(keyword or "").strip()
        if not value:
            continue
        terms.append(value)
        terms.extend(TAXONOMY.get(value, ()))
    return list(dict.fromkeys(term.lower() for term in terms if term))


# BOSS 聊天页侧栏里的沟通记录/入口文案（非简历内容），出现时另起 other_meta 段，
# 避免其中的岗位名（如「[销售助理跟单（美妆+电商分销）双休]」）被当成候选人自己的经历。
# 只匹配 BOSS 专有、且结构完整的标识，避免误伤简历正文的普通短句（如单独成行的「发起沟通」「合作专享」）。
_COMMUNICATION_META_PATTERN = re.compile(
    r"^(?:同事沟通进度|我的沟通进度|牛人分析器|牛人通常活跃时间|"
    r"Ta向\s*\S+\s*发起沟通\s*\[|"
    r"Ta向\s*\S+\s*发起沟通|"
    r"\d{1,2}月\d{1,2}日\s*沟通的职位)"
)


def split_sections(text: str) -> list[tuple[str, str]]:
    """按常见简历标题切段；只把“短标题行”当标题，避免正文里出现标题词就误切。"""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return []
    headings = (
        ("work", ("工作经历", "工作经验", "任职经历", "职业经历", "实习经历")),
        ("project", ("项目经历", "项目经验")),
        ("skill", ("专业技能", "技能特长", "技能", "技术栈", "擅长")),
        ("intent", ("求职意向", "期望职位", "期望行业", "期望城市", "最近关注", "自我评价", "个人优势")),
        ("education", ("教育经历", "教育背景", "教育")),
        ("other_meta", ("同事沟通进度", "我的沟通进度", "牛人分析器")),
    )
    sections: list[tuple[str, list[str]]] = []
    current = ("work", [])
    for line in lines:
        # 沟通记录块一旦开始，后续直到下一个正式标题前都归入 other_meta
        if _COMMUNICATION_META_PATTERN.match(line):
            if current[0] != "other_meta":
                if current[1]:
                    sections.append((current[0], current[1]))
                current = ("other_meta", [])
            current[1].append(line)
            continue
        matched = None
        for kind, names in headings:
            for name in names:
                if line == name or line.startswith(name + "：") or line.startswith(name + ":"):
                    matched = (kind, line[len(name):].lstrip("：: ").strip())
                    break
            if matched:
                break
        if matched:
            if current[1]:
                sections.append((current[0], current[1]))
            current = (matched[0], [])
            if matched[1]:
                current[1].append(matched[1])
            continue
        current[1].append(line)
    if current[1]:
        sections.append((current[0], current[1]))
    return [(kind, "\n".join(body)) for kind, body in sections]


def _negated(text: str, index: int) -> bool:
    # 仅截取当前分句内关键词前最多 12 字，避免跨分句误判
    window = re.split(r"[，。；、！？\n]", text[max(0, index - 12):index])[-1]
    cleaned = window
    for positive in POSITIVE_PREFIX_EXCLUSIONS:
        cleaned = cleaned.replace(positive, "")
    if any(term in cleaned for term in NEGATIONS):
        return True
    return bool(SINGLE_NEGATION_RE.search(cleaned.strip()))


def _hedged(text: str, index: int) -> bool:
    window = text[max(0, index - 10):index]
    return any(term in window for term in HEDGE_TERMS)


def evaluate_experience(
    keywords: list[str],
    sources: dict[str, str],
    *,
    scope: str = "any_experience",
) -> ExperienceVerdict:
    terms = expand_terms(keywords)
    if not terms:
        return ExperienceVerdict(NOT_EVALUABLE, "条件里没有可核对的关键词")
    if not sources or not any(str(text or "").strip() for text in sources.values()):
        return ExperienceVerdict(UNKNOWN, "没有可用的简历正文")

    allowed = {"any_experience": {"work", "project"},
               "work": {"work"}, "project": {"project"}, "skill": {"skill"}}.get(scope, {"work", "project"})

    # 按来源聚合单来源结论，只有多个不同来源结论对立时才判定为 CONFLICT
    source_verdicts: dict[str, tuple[str, list[str]]] = {}
    for source, text in sources.items():
        sections = split_sections(text)
        in_scope = [(kind, body) for kind, body in sections if kind in allowed]
        intent = "\n".join(body for kind, body in sections if kind == "intent")
        hits: list[tuple[str, str]] = []
        if in_scope:
            for kind, body in in_scope:
                lowered = body.lower()
                for term in terms:
                    start = lowered.find(term)
                    while start >= 0:
                        if _negated(body, start):
                            hits.append((NOT_MATCH, body[max(0, start - 20):start + 30]))
                        elif _hedged(body, start):
                            hits.append((UNKNOWN, body[max(0, start - 20):start + 30]))
                        else:
                            hits.append((MATCH, body[max(0, start - 30):start + 40]))
                            break
                        start = lowered.find(term, start + len(term))
        elif intent and any(term in intent.lower() for term in terms):
            hits.append((NOT_MATCH, "仅出现在求职意向"))
        else:
            others = [(kind, body) for kind, body in sections if kind not in allowed]
            hit = next(((kind, body, term) for kind, body in others for term in terms
                        if term in body.lower()), None)
            if hit:
                kind, body, term = hit
                index = body.lower().find(term)
                if _hedged(body, index) or kind == "intent":
                    hits.append((NOT_MATCH, "仅提及，未参与实际工作"))
                else:
                    hits.append((UNKNOWN, ""))
            else:
                hits.append((UNKNOWN, ""))

        match_quotes = [quote for state, quote in hits if state == MATCH and quote]
        not_match_quotes = [quote for state, quote in hits if state == NOT_MATCH and quote]
        if match_quotes:
            source_verdicts[str(source)] = (MATCH, match_quotes)
        elif not_match_quotes:
            source_verdicts[str(source)] = (NOT_MATCH, not_match_quotes)
        else:
            source_verdicts[str(source)] = (UNKNOWN, [])

    states = {state for state, _ in source_verdicts.values()}
    if len(source_verdicts) > 1 and MATCH in states and NOT_MATCH in states:
        return ExperienceVerdict(CONFLICT, "不同来源对这段经历的判断不一致",
                                 quotes=[quote for state, quotes in source_verdicts.values() if state == MATCH for quote in quotes][:2])
    if MATCH in states:
        quotes = [quote for state, quotes in source_verdicts.values() if state == MATCH for quote in quotes][:3]
        return ExperienceVerdict(MATCH, "工作/项目经历里能定位到相关描述", quotes=quotes,
                                 matched_terms=[term for term in terms if any(term in quote.lower() for quote in quotes)][:5])
    if NOT_MATCH in states:
        quotes = [quote for state, quotes in source_verdicts.values() if state == NOT_MATCH for quote in quotes][:2]
        reason = "简历里明确排除或只出现在求职意向"
        if quotes and quotes[0] == "仅出现在求职意向":
            reason = "只出现在求职意向里，不能算实际经历"
        return ExperienceVerdict(NOT_MATCH, reason, quotes=quotes)
    return ExperienceVerdict(UNKNOWN, "简历里没有找到相关经历描述，需要人工确认")


def extract_keywords(text: str) -> list[str]:
    """从一句业务要求里提取可核对的关键词（英文术语 + 目录同义词）。"""
    value = str(text or "")
    tokens = re.findall(r"[A-Za-z][A-Za-z0-9+.#_-]{1,}", value)
    tokens += [key for key in TAXONOMY if any(alias in value.lower() for alias in (key.lower(), *TAXONOMY[key]))]
    return list(dict.fromkeys(tokens))[:5]
