"""Conservative bilingual resume extraction with source-relative evidence."""

from dataclasses import asdict, dataclass, replace
import re

from boss_agent.major_catalog import find_major, known_major_group, normalize_major_name
from boss_agent.school_catalog import describe_school, school_in_text


HEADINGS = {
    "个人简介": "basic", "基本信息": "basic", "summary": "basic", "profile": "basic",
    "教育经历": "education", "教育背景": "education", "education": "education",
    "工作经历": "work", "工作经验": "work", "work experience": "work", "employment": "work",
    "项目经历": "projects", "项目经验": "projects", "projects": "projects",
    "技能": "skills", "技能与证书": "skills", "专业技能": "skills", "资格证书": "skills",
    "语言能力": "skills", "skills": "skills", "证书": "skills", "certifications": "skills",
    "社团经历": "activities", "社团/组织经历": "activities", "组织经历": "activities",
    "学生工作": "activities", "学生干部经历": "activities", "在校经历": "activities",
    "校园经历": "activities", "校内经历": "activities", "校内活动": "activities",
    "校园活动": "activities", "在校活动": "activities", "社会实践": "activities",
    "实践经历": "activities", "志愿服务": "activities", "志愿者经历": "activities",
    "公益经历": "activities",
    "获奖经历": "awards", "获奖情况": "awards", "荣誉奖项": "awards",
    "所获荣誉": "awards", "在校荣誉": "awards",
    "培训经历": "training",
    "期望职位": "intent", "求职意向": "intent", "期望行业": "intent", "期望城市": "intent",
    "经历概览": "overview", "同事沟通进度": "other_meta", "我的沟通进度": "other_meta",
    "其他信息": "other",
}
# 严格非教育章节：用于阻断社团/项目/工作等时间混入教育经历，同时保留经历概览等合法教育来源
NON_EDUCATION_SECTIONS = frozenset({
    "work", "projects", "skills", "activities", "awards", "training", "intent", "other_meta",
})
_INLINE_NON_EDUCATION_HEADINGS = {
    heading: section for heading, section in HEADINGS.items()
    if section in {"activities", "awards", "training"}
}
_INLINE_NON_EDUCATION_PATTERN = re.compile(
    r"^\s*#*\s*("
    + "|".join(re.escape(name) for name in sorted(_INLINE_NON_EDUCATION_HEADINGS, key=len, reverse=True))
    + r")(?:\s*[:：]|\s+)"
)
# OCR 常把章节标题与首条内容压在同一行（如「工作经历 莱阳东鑫食品有限公司 | ka 2025.06 - 至今」），
# 只按「标题独占一行」识别会整段漏掉工作经历；标题后必须跟冒号或空白，避免正文里的普通词误触发。
_INLINE_HEADING_SECTIONS = {
    heading: section for heading, section in HEADINGS.items()
    if section in {"work", "projects", "education", "skills", "intent", "activities", "awards", "training",
                   "basic", "overview", "other"}
}
_INLINE_HEADING_PATTERN = re.compile(
    r"^\s*#*\s*("
    + "|".join(re.escape(name) for name in sorted(_INLINE_HEADING_SECTIONS, key=len, reverse=True))
    + r")(?:\s*[:：]\s*|\s+)(?=\S)"
)


def _inline_heading_section(line: str, extra_headings: dict[str, str] | None = None) -> str | None:
    if extra_headings:
        sections = {**HEADINGS, **extra_headings}
        # 额外标题（实习经历 / 兼职经历等）也需要支持内联，按合并后的标题表匹配
        names = sorted((name for name in sections if name), key=len, reverse=True)
        match = re.match(
            r"^\s*#*\s*(" + "|".join(re.escape(name) for name in names) + r")(?:\s*[:：]\s*|\s+)(?=\S)",
            line,
        )
        return sections[match[1].casefold()] if match else None
    match = _INLINE_HEADING_PATTERN.match(line)
    if not match:
        return None
    return _INLINE_HEADING_SECTIONS[match[1].casefold()]
DEGREE = r"专升本|博士|硕士|本科|学士|大专|中专|bachelor(?:'s)?|master(?:'s)?|doctorate|phd"
DEGREE_NAME = {"专升本": "大专", "本科": "本科", "硕士": "硕士", "博士": "博士", "大专": "大专", "中专": "中专",
               "学士": "本科", "bachelor": "本科", "master": "硕士", "doctorate": "博士", "phd": "博士"}
# 显式非全日制关键词采用包含匹配，避免漏掉“湖南某某开放大学”等带前缀的学校或描述，同时排除“邮电大学”等误命中“电大”
NON_FULL_TIME_PATTERN = re.compile(
    r"非全日制|非统招|自考|自学考试|成考|成人(?:教育|高考|大专|本科)|"
    r"函授|网络教育|网教|远程教育|开放大学|广播电视大学|(?<![邮机光水发供核微])电大(?!学)|开放教育|在职|夜大|业余"
)
EXPLICIT_FULL_TIME_PATTERN = re.compile(r"(?<!非)全日制")
UPGRADE_TO_BACHELOR_PATTERN = re.compile(r"专升本")
EDUCATION_FIELDS = {"education_level", "education_mode", "major", "major_group", "graduation_year", "education_start_year", "degree"}
EDUCATION_RANGE = re.compile(r"\b(?:19|20)\d{2}(?:[./年-]\d{1,2}月?)?\s*(?:至|到|[-–—~～])\s*((?:19|20)\d{2})([./年-]\d{1,2}月?)?\b")
SCHOOL = re.compile(r"大学|学院|university", re.I)
SCHOOL_KEY = re.compile(r"[\u3400-\u9fff]{1,40}(?:大学|学院)")
SCHOOL_HEADER_PATTERN = re.compile(r"[\u3400-\u9fff·（）()]{2,38}(?:大学|学院|学校)")
SCHOOL_ACTIVITY = re.compile(r"^(?:在校期间|社团经历|校内活动|校园活动)|(?:大学|学院)\s*(?:红十字会|学生会|志愿者协会)")
DOM_EDUCATION_VALUE = re.compile(
    r"\s*(?P<major>[^•·・|｜\r\n]{2,40}?)\s*(?:[•·・|｜]|\s+)\s*(?P<degree>专升本|博士|硕士|本科|大专|中专)\s*"
)
DOM_DEGREE_ONLY = re.compile(r"\s*(?P<degree>专升本|博士|硕士|本科|大专|中专)\s*")
KNOWN_SCHOOLS = ("湖南工业大学科技学院", "广州科技职业技术大学", "广东药科大学", "广东海洋大学",
                 "广东科技学院", "广州华立学院", "湖南工业大学", "武汉工程大学")


def _is_school_header(text: str) -> bool:
    cleaned = text.strip()
    return bool(cleaned and (SCHOOL_HEADER_PATTERN.fullmatch(cleaned) or describe_school(cleaned)["name"] is not None))


def _line_school_header(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or SCHOOL_ACTIVITY.search(stripped):
        return None
    head = re.split(r"\s*(?:[|｜•·・/]|\t|\s{2,}|(?:19|20)\d{2})", stripped, maxsplit=1)[0].strip()
    if head and describe_school(head)["name"] is not None and school_in_text(head, stripped, 0, len(stripped)):
        return head
    candidate = school_name(stripped)
    if candidate and school_in_text(candidate, stripped, 0, len(stripped)):
        return candidate
    return None


def _reenters_education(raw_lines: list[re.Match], index: int, section: str, seen_education: bool) -> bool:
    # 教育经历内嵌“在校经历”等子项后，后续再出现正规教育记录头时切回 education，避免漏掉下方学校
    if not seen_education or section not in {"activities", "awards"}:
        return False
    raw = raw_lines[index][0].strip()
    school = _line_school_header(raw)
    if not school:
        return False
    if EDUCATION_RANGE.search(raw) or re.search(DEGREE, raw, re.I):
        return True
    if raw == school:
        # 兼容校名与年份/学历之间夹杂“省部共建”“双一流”等标签行的多行排版
        for follow in raw_lines[index + 1:index + 3]:
            follow_text = follow[0].strip()
            if HEADINGS.get(follow_text.strip(" #：:").casefold()) in NON_EDUCATION_SECTIONS:
                break
            if EDUCATION_RANGE.fullmatch(follow_text) or re.search(DEGREE, follow_text, re.I):
                return True
    return False


def _clean_dom_major(raw_major: str) -> tuple[str, str] | None:
    cleaned = raw_major.strip()
    if not cleaned:
        return None
    truncated = bool(re.search(r"(?:\.{2,}|…+)$", cleaned))
    cleaned = re.sub(r"(?:\.{2,}|…+)$", "", cleaned).strip()
    if not cleaned:
        return None
    if known_major_group(cleaned):
        return ("major_group", normalize_major_name(cleaned))
    if find_major(cleaned):
        return ("major", cleaned)
    # 右侧概览被省略号截断且无法匹配标准专业时，不写入残缺专业名，避免与完整专业产生假冲突
    if truncated:
        return None
    return ("major", cleaned)


def school_name(text):
    compact = re.sub(r"\s+", "", text)
    known = [name for name in KNOWN_SCHOOLS if name in compact]
    if known:
        name = max(known, key=len)
        suffix = compact.partition(name)[2]
        if not re.match(r"[\u3400-\u9fff]{1,8}学院", suffix):
            return name
    match = SCHOOL_KEY.search(text)
    return match[0] if match else None
TOOL = r"[A-Za-z][A-Za-z0-9.+#/-]{0,30}|[\u4e00-\u9fff]{2,12}(?=\s|[、，。；]|$)"
PRACTICE = re.compile(rf"(?:使用|运用|操作|used|worked with)\s*({TOOL})(?:\s*[,、/]\s*({TOOL}))?", re.I)
CERT = re.compile(r"(?:持有|已取得|已通过|获得)\s*([^，。；;]{2,42}?(?:证书|资格证|资格))(?=[，。；;\s]|$)")
OUTCOME = re.compile(r"(?:交付|上线|落地|降低|提升|节约|delivered|launched|reduced|improved)", re.I)
EXPLICIT_FIELD = {
    "学历": "education_level", "学习形式": "education_mode", "专业": "major", "专业大类": "major_group",
    "毕业届别": "graduation_year", "应届资格": "graduate_status",
    "技能": "skills", "工具": "tools", "实操工具": "hands_on_tools", "证书": "certificates",
}
BLOCK_NEGATIVE = re.compile(r"未交付|未上线|未(?:实际)?使用|不会|不能|禁止|从未|无需|没有|\bnot\b|\bnever\b", re.I)


@dataclass(frozen=True)
class ResumeObservation:
    field: str
    value: str
    source: str
    quote: str
    start: int
    end: int
    quality: str
    conflict: bool = False
    record_id: str | None = None
    date_precision: str | None = None
    record_school: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def section_lines(text: str, extra_headings: dict[str, str] | None = None):
    section = "other"
    seen_education = False
    headings = HEADINGS if extra_headings is None else {**HEADINGS, **extra_headings}
    raw_lines = list(re.finditer(r"[^\r\n]+", text))
    for idx, line in enumerate(raw_lines):
        heading = line[0].strip(" #：:").casefold()
        if heading in headings:
            section = headings[heading]
            if section == "education":
                seen_education = True
            elif section in {"work", "projects", "skills", "intent", "overview", "other_meta"}:
                seen_education = False
        else:
            # 兼容 OCR 将章节标题与首条内容拼在同一行的排版（工作经历、项目经验、社团经历等）
            inline_section = _inline_heading_section(line[0], extra_headings)
            if inline_section:
                section = inline_section
                if section == "education":
                    seen_education = True
                elif section in {"work", "projects", "skills", "intent", "overview", "other_meta"}:
                    seen_education = False
            elif _reenters_education(raw_lines, idx, section, seen_education):
                section = "education"
            yield section, line


def section_at_offset(text: str, offset: int) -> str:
    section = "other"
    seen_education = False
    raw_lines = list(re.finditer(r"[^\r\n]+", text))
    for idx, line in enumerate(raw_lines):
        if line.start() > offset:
            break
        heading = line[0].strip(" #：:").casefold()
        if heading in HEADINGS:
            section = HEADINGS[heading]
            if section == "education":
                seen_education = True
            elif section in {"work", "projects", "skills", "intent", "overview", "other_meta"}:
                seen_education = False
        else:
            inline_section = _inline_heading_section(line[0])
            if inline_section:
                section = inline_section
                if section == "education":
                    seen_education = True
                elif section in {"work", "projects", "skills", "intent", "overview", "other_meta"}:
                    seen_education = False
            elif _reenters_education(raw_lines, idx, section, seen_education):
                section = "education"
        if offset < line.end():
            break
    return section


def trim_before_non_education_heading(quote: str) -> str:
    # 若引文跨入社团经历等非教育章节，在非教育标题前截断以保留前段有效教育原文
    for line in re.finditer(r"[^\r\n]+", quote):
        heading = line[0].strip(" #：:").casefold()
        inline_section = _inline_heading_section(line[0])
        if HEADINGS.get(heading) in NON_EDUCATION_SECTIONS or (
                inline_section is not None and inline_section in NON_EDUCATION_SECTIONS):
            return quote[:line.start()].rstrip()
    return quote


REPORT_MAJOR_LABEL = re.compile(
    r"(?:^|[\s，,；;|｜])(?:主修专业|专业名称|专业代码|专业编号|专业)"
    r"\s*[:：]\s*(?P<value>[^，,；;|｜。\r\n]+)"
)


def report_major_observations(sources, observations):
    """Recover explicit inline major labels while keeping the legacy parser intact."""
    anchors = {}
    for item in observations:
        if item.field in EDUCATION_FIELDS:
            for line in re.finditer(r"[^\r\n]+", item.quote):
                anchors[(item.source, item.start + line.start())] = item
    for source, text in sources.items():
        for section, line in section_lines(text):
            if section not in {"education", "basic", "other"} or re.search(r"招聘要求|岗位要求|求职意向|期望岗位", line[0]):
                continue
            for match in REPORT_MAJOR_LABEL.finditer(line[0]):
                value = re.split(r"\s+(?:学历|学校|毕业时间)\s*[:：]", match["value"], maxsplit=1)[0].strip()
                if not value or len(value) > 40:
                    continue
                item = anchors.get((source, line.start()))
                yield ResumeObservation(
                    "major_group" if known_major_group(value) else "major", value, source,
                    line[0], line.start(), line.end(), "ocr_text" if source == "ocr" else "source_text",
                    record_id=item.record_id if item else f"{source}:{line.start()}",
                    record_school=item.record_school if item else None,
                )


def _education_observations(line: str, section: str) -> list[tuple[str, str]]:
    # Natural text is used only when it explicitly describes an education record.
    interval = EDUCATION_RANGE.search(line)
    if section not in {"education", "basic", "other"} or not (
        section == "education" or re.search(r"毕业于|就读于|获.*学位|大学|学院|graduated|degree|university", line, re.I)
        or interval and re.search(DEGREE, line, re.I)
        or re.fullmatch(r"\s*(?:预计\s*)?(?:19|20)\d{2}\s*(?:届|年?\s*毕业)\s*", line)
    ):
        return []
    if re.search(r"要求|招聘|招生|未取得|未毕业|未获得|\bnot\b", line, re.I):
        return []
    values = []
    # 专升本按专科归类，优先级高于同行出现的“本科”字样
    upgrade = UPGRADE_TO_BACHELOR_PATTERN.search(line)
    degree = upgrade or re.search(DEGREE, line, re.I)
    if upgrade:
        values.append(("education_level", "大专"))
    elif degree and degree[0] in {"博士", "硕士", "本科", "大专", "中专"} and not line[degree.end():].startswith("学位"):
        values.append(("education_level", DEGREE_NAME[degree[0].casefold().removesuffix("'s")]))
    for degree_token in re.finditer(r"学士|硕士学位|博士学位|bachelor(?:'s)?|master(?:'s)?|doctorate|phd", line, re.I):
        values.append(("degree", degree_token[0]))
    if NON_FULL_TIME_PATTERN.search(line):
        values.append(("education_mode", "非全日制"))
    elif EXPLICIT_FULL_TIME_PATTERN.search(line):
        values.append(("education_mode", "全日制"))
    # 排除“主修课程：”被误提取为专业名“课程”，避免与同一教育段的真实专业产生假冲突
    major = re.search(r"(?:专业\s*[:：]\s*|主修(?!课程|科目)(?:专业)?(?:\s*[:：]\s*|\s*))([^，。；、:：]{2,28})", line)
    if major:
        values.append(("major", major[1].strip()))
    elif section == "education" and find_major(line):
        values.append(("major", line.strip()))
    elif section == "education" and known_major_group(line):
        values.append(("major_group", normalize_major_name(line)))
    elif degree:
        prefix = line[:degree.start()]
        schools = list(SCHOOL.finditer(prefix))
        if schools:
            prefix = prefix[schools[-1].end():]
        prefix = NON_FULL_TIME_PATTERN.sub("", prefix)
        prefix = EXPLICIT_FULL_TIME_PATTERN.sub("", prefix).strip(" \t,，·•・|｜/\"“’「」")
        if find_major(prefix) or known_major_group(prefix) or (
            (interval or schools) and re.fullmatch(r"[\u3400-\u9fff][\u3400-\u9fff（）()·]{1,27}", prefix)
        ):
            values.append(("major", prefix))
    graduation = re.search(r"(20\d{2})\s*年?\s*(?:毕业|届)", line)
    if graduation:
        values.append(("graduation_year", graduation[1]))
    if interval:
        values.append(("graduation_year", interval[1]))
        values.append(("education_start_year", interval[0][:4]))
    return values


def extract_resume_observations(sources: dict[str, str]) -> list[ResumeObservation]:
    observations = []
    for source, text in sources.items():
        quality = "ocr_text" if source == "ocr" or source.startswith("ocr:") else "source_text"
        record_id = None
        record_has_interval = False
        record_degree = None
        record_school = None
        lines = list(section_lines(text))
        handled = set()
        if source == "dom":
            def _append_dom_record(record, school, school_line, years, years_line, degree_token, degree_line,
                                   major_raw=None, major_line=None):
                dom_items = []
                if major_raw and major_line is not None:
                    major_pair = _clean_dom_major(major_raw)
                    if major_pair:
                        dom_items.append((*major_pair, major_line))
                dom_items.extend([
                    ("education_level", DEGREE_NAME[degree_token], degree_line),
                    ("education_start_year", years[0][:4], years_line),
                    ("graduation_year", years[1], years_line),
                ])
                # 学校名命中开放大学/广播电视大学等非全日制关键词时，直接绑定到同一教育记录
                if NON_FULL_TIME_PATTERN.search(school):
                    dom_items.append(("education_mode", "非全日制", school_line))
                for field, value, item_line in dom_items:
                    observations.append(ResumeObservation(field, value, source, item_line[0], item_line.start(),
                                                          item_line.end(), quality, record_id=record,
                                                          record_school=school))

            for index in range(len(lines)):
                if index in handled:
                    continue
                sec_i, line_i = lines[index]
                text_i = line_i[0].strip()
                # 形态 1/2：校名单独占一行 + 下一行年份 + 后续专业与学历（同行或分行）
                if _is_school_header(text_i) and index + 2 < len(lines):
                    _, years_line = lines[index + 1]
                    _, third_line = lines[index + 2]
                    years = EDUCATION_RANGE.fullmatch(years_line[0].strip())
                    if (years and not text[line_i.end():years_line.start()].strip()
                            and not text[years_line.end():third_line.start()].strip()):
                        fields_match = DOM_EDUCATION_VALUE.fullmatch(third_line[0])
                        degree_only = DOM_DEGREE_ONLY.fullmatch(third_line[0])
                        if fields_match:
                            _append_dom_record(f"{source}:{line_i.start()}", text_i, line_i, years, years_line,
                                               fields_match["degree"], third_line, fields_match["major"], third_line)
                            handled.update((index, index + 1, index + 2))
                            continue
                        if degree_only:
                            _append_dom_record(f"{source}:{line_i.start()}", text_i, line_i, years, years_line,
                                               degree_only["degree"], third_line)
                            handled.update((index, index + 1, index + 2))
                            continue
                        if index + 3 < len(lines):
                            _, fourth_line = lines[index + 3]
                            fourth_degree = DOM_DEGREE_ONLY.fullmatch(fourth_line[0])
                            third_text = third_line[0].strip()
                            if (fourth_degree and not text[third_line.end():fourth_line.start()].strip()
                                    and not _is_school_header(third_text) and not EDUCATION_RANGE.search(third_text)):
                                _append_dom_record(f"{source}:{line_i.start()}", text_i, line_i, years, years_line,
                                                   fourth_degree["degree"], fourth_line, third_text, third_line)
                                handled.update((index, index + 1, index + 2, index + 3))
                                continue
                # 形态 3：右侧经历概览中“校名 + 年份”同行（单行含专业学历，或下一行跟专业学历）
                if sec_i == "overview":
                    years = EDUCATION_RANGE.search(text_i)
                    if not years:
                        continue
                    head_school = text_i[:years.start()].strip(" \t|｜•·・")
                    if not _is_school_header(head_school):
                        continue
                    tail = text_i[years.end():].strip()
                    tail_fields = DOM_EDUCATION_VALUE.fullmatch(tail) if tail else None
                    tail_degree = DOM_DEGREE_ONLY.fullmatch(tail) if tail else None
                    if tail_fields:
                        _append_dom_record(f"{source}:{line_i.start()}", head_school, line_i, years, line_i,
                                           tail_fields["degree"], line_i, tail_fields["major"], line_i)
                        handled.add(index)
                        continue
                    if tail_degree:
                        _append_dom_record(f"{source}:{line_i.start()}", head_school, line_i, years, line_i,
                                           tail_degree["degree"], line_i)
                        handled.add(index)
                        continue
                    if not tail and index + 1 < len(lines):
                        _, next_line = lines[index + 1]
                        if not text[line_i.end():next_line.start()].strip():
                            next_fields = DOM_EDUCATION_VALUE.fullmatch(next_line[0])
                            next_degree = DOM_DEGREE_ONLY.fullmatch(next_line[0])
                            if next_fields:
                                _append_dom_record(f"{source}:{line_i.start()}", head_school, line_i, years, line_i,
                                                   next_fields["degree"], next_line, next_fields["major"], next_line)
                                handled.update((index, index + 1))
                                continue
                            if next_degree:
                                _append_dom_record(f"{source}:{line_i.start()}", head_school, line_i, years, line_i,
                                                   next_degree["degree"], next_line)
                                handled.update((index, index + 1))
                                continue
                            if index + 2 < len(lines):
                                _, third_line = lines[index + 2]
                                third_degree = DOM_DEGREE_ONLY.fullmatch(third_line[0])
                                next_text = next_line[0].strip()
                                if (third_degree and not text[next_line.end():third_line.start()].strip()
                                        and not _is_school_header(next_text) and not EDUCATION_RANGE.search(next_text)):
                                    _append_dom_record(f"{source}:{line_i.start()}", head_school, line_i, years, line_i,
                                                       third_degree["degree"], third_line, next_text, next_line)
                                    handled.update((index, index + 1, index + 2))
                                    continue
        for index, (section, line) in enumerate(lines):
            if index in handled:
                continue
            quote = line[0]
            start = line.start()
            if section == "education" and index:
                previous_section, previous = lines[index-1]
                prefix = previous[0].strip()
                if (previous_section == section and not text[previous.end():start].strip() and
                        any(2 <= len(prefix) < len(name) and name.startswith(prefix) and
                            quote.lstrip().startswith(name[len(prefix):]) for name in KNOWN_SCHOOLS)):
                    start = previous.start()
                    quote = text[start:line.end()]
            school_activity = bool(SCHOOL_ACTIVITY.search(quote.strip()))
            values = [] if school_activity else _education_observations(quote, section)
            label = re.fullmatch(r"\s*([^:：]+)[:：]\s*(.*?)\s*", quote)
            if label and label[1].strip() in EXPLICIT_FIELD and label[2]:
                key = EXPLICIT_FIELD[label[1].strip()]
                if key in {"skills", "tools", "hands_on_tools", "certificates"}:
                    values.extend((key, value.strip()) for value in re.split(r"[,，、;；]", label[2])
                                  if value.strip() not in {"", "无", "没有"})
                elif key not in {"education_level", "education_mode"}:
                    values.append((key, label[2]))
                elif key == "education_level":
                    values.extend(_education_observations(label[2], "education"))
                else:
                    values.append((key, label[2]))
            values = [("major_group", normalize_major_name(value))
                      if field == "major" and known_major_group(value) else (field, value)
                      for field, value in values]
            education_row = any(name in EDUCATION_FIELDS for name, _ in values)
            interval = EDUCATION_RANGE.search(quote) if education_row else None
            school = school_name(quote) if not school_activity and (education_row or section == "education") else None
            degree = next((value for name, value in values if name == "education_level"), None)
            if (school and (section == "education" or school != record_school)) or (
                    education_row and (record_id is None or (interval and record_has_interval)
                                             or degree and record_degree and degree != record_degree)):
                record_id = f"{source}:{start}"
                record_has_interval = False
                record_degree = None
                record_school = school
            record_has_interval |= bool(interval)
            record_degree = degree or record_degree
            if not BLOCK_NEGATIVE.search(quote):
                for match in PRACTICE.finditer(quote):
                    values.extend((field, tool) for tool in match.groups() if tool for field in ("tools", "hands_on_tools"))
                values.extend(("certificates", match[1]) for match in CERT.finditer(quote))
                if section == "projects" and OUTCOME.search(quote):
                    values.append(("achievement", quote.strip()))
            if section in ("work", "projects") and quote.strip():
                values.append(("work_record" if section == "work" else "project_record", quote.strip()))
            observations.extend(ResumeObservation(
                                    field, value, source, quote, start, line.end(), quality,
                                    record_id=record_id if field in EDUCATION_FIELDS else None,
                                    date_precision=("month" if interval and interval[1] == value and interval[2]
                                                    else "year") if field == "graduation_year" else None,
                                    record_school=record_school if field in EDUCATION_FIELDS else None)
                                for field, value in values)
    unique = list(dict.fromkeys(observations))
    records = {}
    for item in unique:
        if item.record_id:
            records.setdefault(item.source, {})[item.record_id] = item.record_school
    schools = {school for entries in records.values() for school in entries.values() if school}
    single = len(schools) <= 1 and all(len(entries) <= 1 for entries in records.values())
    grouped = {}
    for item in unique:
        if item.field not in EDUCATION_FIELDS | {"graduate_status"}:
            continue
        key = item.record_school or item.record_id
        if item.record_school and any(
            list(entries.values()).count(item.record_school) > 1 for entries in records.values()
        ):
            key = item.record_id
        grouped.setdefault((None if single else key, item.field), []).append(item)
    def comparable(item):
        major = find_major(item.value) if item.field == "major" else None
        return normalize_major_name(major.name if major else item.value)

    conflicts = {item for items in grouped.values() if len({comparable(row) for row in items}) > 1
                 for item in items}
    return [replace(item, conflict=True) if item in conflicts else item for item in unique]

@dataclass(frozen=True)
class SourceBlock:
    source: str
    section: str
    start: int
    end: int
    text: str


def split_resume_sources(sources: dict[str, str], max_chars: int = 4000) -> list[SourceBlock]:
    """Partition original strings without dropping whitespace or changing offsets."""
    if max_chars < 1:
        raise ValueError("invalid_block_size")
    result = []
    for source, text in sources.items():
        boundaries = [(0, "basic")]
        for line in re.finditer(r"[^\r\n]+", text):
            heading = line[0].strip(" #：:").casefold()
            if heading in HEADINGS:
                boundaries.append((line.start(), HEADINGS[heading]))
        boundaries.append((len(text), "other"))
        for (start, section), (end, _) in zip(boundaries, boundaries[1:]):
            while start < end:
                stop = min(start + max_chars, end)
                if stop < end:
                    newline = text.rfind("\n", start + 1, stop)
                    if newline >= 0:
                        stop = newline + 1
                result.append(SourceBlock(source, section, start, stop, text[start:stop]))
                start = stop
    return result
