"""Evidence-based three-valued rules for recruitment previews."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, replace
from datetime import date
from difflib import SequenceMatcher
from hashlib import sha256
from typing import Callable, Literal
import unicodedata

from boss_agent import brand_resolver, resume_agent
from boss_agent.category_catalog import expand_category_terms, list_category_names, normalize_category_name
from boss_agent.experience_match import _negated, split_sections
from boss_agent.resume_structure import (
    DEGREE_NAME, EDUCATION_FIELDS, EXPLICIT_FULL_TIME_PATTERN, NON_FULL_TIME_PATTERN,
    ResumeObservation, extract_resume_observations, split_resume_sources,
)
from boss_agent.major_catalog import CATALOG_VERSION, find_major, normalize_major_name
from boss_agent.school_catalog import DOUBLE_FIRST_CLASS, VERSION as SCHOOL_VERSION, describe_school, school_in_text
from boss_agent.task_parser import DEGREES, FIELDS, NUMBER, _number, education_requirement
from boss_agent.task_schema import LEGACY_EXPERIENCE_FIELDS, MULTI_VALUE_FIELDS, Condition, ConditionGroup, Criterion, iter_criteria
from boss_agent.task_validator import is_sensitive
from boss_agent.work_timeline import HR_DURATION_POLICY, WorkRecord, extract_work_records, measure_hr_days, measure_work_months


# 单项评估状态：支持完全满足、部分满足(0.5)、不满足与证据不足
type Status = Literal["PASS", "PARTIAL", "FAIL", "UNKNOWN"]
type SemanticJudge = Callable[[Criterion, dict[str, str]], str]


@dataclass(frozen=True)
class Evidence:
    source: str
    quote: str
    start: int
    end: int
    anonymous_candidate_id: str | None = None
    field: str | None = None
    value: str | int | None = None
    date_precision: str | None = None
    conflict: bool = False
    capture_status: str | None = None
    record_id: str | None = None
    record_school: str | None = None
    taxonomy_version: str | None = None


@dataclass(frozen=True)
class Fact:
    value: str | int | None
    evidence: Evidence


@dataclass(frozen=True)
class Finding:
    field: str
    expected: object
    status: Status
    reason: str
    evidence: list[Evidence] = field(default_factory=list)
    children: list[Finding] = field(default_factory=list)
    method: str = "rule"
    duration: dict | None = None
    short_reason: str | None = None

    def to_dict(self) -> dict:
        result = asdict(self)
        if self.duration is None:
            result.pop("duration")
        if self.short_reason is None:
            result.pop("short_reason")
        result["missing_evidence_reason"] = self.reason if self.status == "UNKNOWN" else None
        result["fields_used"] = sorted({item.field for item in self.evidence if item.field})
        result["children"] = [child.to_dict() for child in self.children]
        return result


@dataclass(frozen=True)
class ResumeEvidence:
    sources: dict[str, str]
    facts: dict[str, list[Fact]]
    work_records: list[WorkRecord] = field(default_factory=list)
    as_of: date = field(default_factory=date.today)
    observations: tuple[ResumeObservation, ...] = ()
    anonymous_candidate_id: str | None = None
    capture_status: str | None = None


DEGREE_RANK = {degree: rank for rank, degree in enumerate(DEGREES.values())}
LABELS = {
    **FIELDS, "毕业届别": "graduation_year", "学历": "education_level", "学习形式": "education_mode",
    "应届资格": "graduate_status", "实操工具": "hands_on_tools", "工作经验": "experience_months",
}
_FIELD_LABELS = {
    "education_level": "学历",
    "education_mode": "是否全日制",
    "major": "专业",
    "major_group": "专业类别",
    "school": "院校",
    "graduation_year": "毕业年份",
    "education_start_year": "入学年份",
    "graduate_status": "应届身份",
    "industry_experience": "行业经验",
    "product_category": "类目经验",
    "tools": "工具",
    "hands_on_tools": "实操工具",
    "skills": "技能",
    "certificates": "证书",
    "project_outcomes": "项目成果",
    "project_experience": "项目经历",
    "custom_ability": "岗位能力",
    "experience_months": "工作经验",
    "city": "城市",
    "age": "年龄",
    "expected_salary": "期望薪资",
}

_AGE_NOISE = re.compile(r"宝宝|婴儿|婴幼儿|幼儿|儿童|孩子|小孩|少儿|学生|中老年|人群|年龄段|用户|客群|消费者|受众|适龄|亲子")
_AGE_RANGE_DESC = re.compile(r"\d+\s*[-–—~～到至]\s*\d+\s*岁")
_AGE_HEADER_HINT = re.compile(r"本科|大专|硕士|博士|中专|高中|应届|离职|在职|年经验|年工作|[|｜•·・]")
_BODY_SECTION_HEADING = re.compile(
    r"^\s*(?:工作经历|实习经历|项目经历|教育经历|资格证书|在校经历|培训经历|获奖经历|工作经验|项目经验|个人优势)\s*[:：]?\s*$"
)
_SALARY_NOISE = re.compile(
    r"GMV|业绩|销售额|营收|预算|流水|曝光|粉丝|投放|消耗|单量|产值|融资|估值|成交额|回款",
    re.IGNORECASE,
)
_SALARY_SECTION_START = re.compile(r"^\s*(?:求职期望|期望职位|求职意向)(?:\s*[:：].*)?$")
_SALARY_SECTION_END = re.compile(
    r"^\s*(?:个人优势|工作经历|实习经历|项目经历|教育经历|资格证书|在校经历|培训经历|获奖经历|工作经验|项目经验|自我评价)\s*[:：]?\s*$"
)
_SALARY_UNIT_RE = r"(?:[kKwW千万]|[元块])"
_SALARY_TAIL_RE = r"(?:\s*(?:/\s*月|每月|元\s*/\s*月|[·•*xX]\s*\d+\s*薪))?"
_SALARY_RANGE_RE = re.compile(
    rf"(?<![\d.])(\d+(?:\.\d+)?)\s*({_SALARY_UNIT_RE})?\s*[-~—–到至]\s*(\d+(?:\.\d+)?)\s*({_SALARY_UNIT_RE})?{_SALARY_TAIL_RE}"
)
_SALARY_BOUND_RE = re.compile(
    rf"(?<![\d.])(\d+(?:\.\d+)?)\s*({_SALARY_UNIT_RE})\s*(以上|及以上|以下|以内|及以下)"
)
_SALARY_SINGLE_RE = re.compile(
    rf"(?<![\d.])(\d+(?:\.\d+)?)\s*({_SALARY_UNIT_RE}){_SALARY_TAIL_RE}"
)
_SALARY_NEGOTIABLE_RE = re.compile(r"薪资面议|面议")


def _to_yuan(number_text: str, unit: str | None) -> int | None:
    value = float(number_text)
    if unit in ("k", "K", "千"):
        amount = round(value * 1000)
    elif unit in ("w", "W", "万"):
        amount = round(value * 10000)
    elif unit in ("元", "块"):
        amount = round(value)
    elif value >= 1000:
        amount = round(value)
    else:
        return None
    return amount if 0 < amount <= 1_000_000 else None


def _parse_salary_spans(line_text: str, *, strict_label: bool) -> list[tuple[int, int, tuple[int, int | None] | str]]:
    """提取单行内的薪资区间或面议片段，返回相对行内的起止索引与归一化值。"""
    results: list[tuple[int, int, tuple[int, int | None] | str]] = []
    occupied: list[tuple[int, int]] = []

    def overlaps(start: int, end: int) -> bool:
        return any(start < used_end and used_start < end for used_start, used_end in occupied)

    for match in _SALARY_RANGE_RE.finditer(line_text):
        num_a, unit_a, num_b, unit_b = match.groups()
        if not unit_b and not strict_label:
            continue
        if not strict_label and unit_b not in ("k", "K", "千", "w", "W", "万"):
            continue
        low = _to_yuan(num_a, unit_a or unit_b)
        high = _to_yuan(num_b, unit_b)
        if low is not None and high is not None and low <= high:
            results.append((match.start(), match.end(), (low, high)))
            occupied.append((match.start(), match.end()))

    for match in _SALARY_BOUND_RE.finditer(line_text):
        if overlaps(match.start(), match.end()):
            continue
        num, unit, bound = match.groups()
        if not strict_label and unit not in ("k", "K", "千", "w", "W", "万"):
            continue
        amount = _to_yuan(num, unit)
        if amount is None:
            continue
        value = (amount, None) if "上" in bound else (0, amount)
        results.append((match.start(), match.end(), value))
        occupied.append((match.start(), match.end()))

    for match in _SALARY_SINGLE_RE.finditer(line_text):
        if overlaps(match.start(), match.end()):
            continue
        num, unit = match.groups()
        # 非显式标签行仅接受 K/千 单值，避免把“50W/10万”等业绩数字误判为期望薪资
        if not strict_label and unit not in ("k", "K", "千"):
            continue
        amount = _to_yuan(num, unit)
        if amount is not None:
            results.append((match.start(), match.end(), (amount, amount)))
            occupied.append((match.start(), match.end()))

    for match in _SALARY_NEGOTIABLE_RE.finditer(line_text):
        if overlaps(match.start(), match.end()):
            continue
        results.append((match.start(), match.end(), "negotiable"))
        occupied.append((match.start(), match.end()))

    return sorted(results, key=lambda item: item[0])


def _extract_age_facts(sources: dict[str, str], anonymous_id: str | None, capture_status: str | None) -> list[Fact]:
    """提取候选人自身年龄，优先显式标签与头部信息区，规避母婴/客群年龄段误抓。"""
    facts: list[Fact] = []
    for source, text in sources.items():
        labeled: list[Fact] = []
        header_hits: list[Fact] = []
        fallback_hits: list[Fact] = []
        in_body = False
        for line in re.finditer(r"[^\r\n]+", text):
            line_text = line[0]
            if not in_body and _BODY_SECTION_HEADING.match(line_text):
                in_body = True
            label_match = re.search(r"(?:年龄|年纪)\s*[:：]\s*(\d{2})\s*岁?", line_text)
            if label_match:
                age = int(label_match[1])
                if 16 <= age <= 99:
                    start = line.start() + label_match.start()
                    end = line.start() + label_match.end()
                    evidence = Evidence(source, text[start:end], start, end, anonymous_id, "age", age,
                                        capture_status=capture_status)
                    labeled.append(Fact(age, evidence))
                continue
            if _AGE_NOISE.search(line_text):
                continue
            range_spans = [m.span() for m in _AGE_RANGE_DESC.finditer(line_text)]
            for match in re.finditer(r"(?<!\d)(\d{2})\s*岁", line_text):
                if any(match.start() < end and start < match.end() for start, end in range_spans):
                    continue
                age = int(match[1])
                if not 16 <= age <= 99:
                    continue
                start = line.start() + match.start()
                end = line.start() + match.end()
                evidence = Evidence(source, text[start:end], start, end, anonymous_id, "age", age,
                                    capture_status=capture_status)
                if not in_body:
                    header_hits.append(Fact(age, evidence))
                elif _AGE_HEADER_HINT.search(line_text):
                    fallback_hits.append(Fact(age, evidence))
        facts.extend(labeled or header_hits or fallback_hits)
    return facts


def _extract_salary_facts(sources: dict[str, str], anonymous_id: str | None, capture_status: str | None) -> list[Fact]:
    """提取求职期望薪资，按显式标签、求职期望区块、头部信息区三级优先级取证。"""
    facts: list[Fact] = []
    for source, text in sources.items():
        labeled: list[Fact] = []
        section_hits: list[Fact] = []
        header_hits: list[Fact] = []
        in_expect_section = False
        in_body = False
        for line in re.finditer(r"[^\r\n]+", text):
            line_text = line[0]
            label_match = re.search(r"(?:期望薪资|薪资期望|期望月薪|月薪期望|薪资要求)\s*[:：]\s*(.+)", line_text)
            if label_match:
                base = line.start() + label_match.start(1)
                for s, e, value in _parse_salary_spans(label_match[1], strict_label=True):
                    start, end = base + s, base + e
                    evidence = Evidence(source, text[start:end], start, end, anonymous_id, "expected_salary",
                                        value if isinstance(value, str) else f"{value[0]}-{value[1] or ''}",
                                        capture_status=capture_status)
                    labeled.append(Fact(value, evidence))
                continue
            if _SALARY_SECTION_START.match(line_text):
                in_expect_section = True
                if not _SALARY_NOISE.search(line_text):
                    for s, e, value in _parse_salary_spans(line_text, strict_label=False):
                        start, end = line.start() + s, line.start() + e
                        evidence = Evidence(source, text[start:end], start, end, anonymous_id, "expected_salary",
                                            value if isinstance(value, str) else f"{value[0]}-{value[1] or ''}",
                                            capture_status=capture_status)
                        section_hits.append(Fact(value, evidence))
                continue
            if _SALARY_SECTION_END.match(line_text):
                in_expect_section = False
                in_body = True
                continue
            if _SALARY_NOISE.search(line_text):
                continue
            if in_expect_section:
                for s, e, value in _parse_salary_spans(line_text, strict_label=False):
                    start, end = line.start() + s, line.start() + e
                    evidence = Evidence(source, text[start:end], start, end, anonymous_id, "expected_salary",
                                        value if isinstance(value, str) else f"{value[0]}-{value[1] or ''}",
                                        capture_status=capture_status)
                    section_hits.append(Fact(value, evidence))
            elif not in_body:
                for s, e, value in _parse_salary_spans(line_text, strict_label=False):
                    start, end = line.start() + s, line.start() + e
                    evidence = Evidence(source, text[start:end], start, end, anonymous_id, "expected_salary",
                                        value if isinstance(value, str) else f"{value[0]}-{value[1] or ''}",
                                        capture_status=capture_status)
                    header_hits.append(Fact(value, evidence))
        facts.extend(labeled or section_hits or header_hits)
    return facts


def _field_label(field: str) -> str:
    if field in _FIELD_LABELS:
        return _FIELD_LABELS[field]
    if field.startswith("experience_months:"):
        return f"{field.split(':', 1)[1]}经验"
    return "该项信息"


def _normalize(field: str, value: str) -> str | int | None:
    value = value.strip()
    if not value:
        return None
    if field == "education_level":
        return DEGREES.get(DEGREE_NAME.get(value, value))
    if field == "education_mode":
        if NON_FULL_TIME_PATTERN.search(value):
            return "part_time"
        if EXPLICIT_FULL_TIME_PATTERN.search(value):
            return "full_time"
        return None
    if field == "major":
        major = find_major(value)
        return major.name if major else value
    if field == "major_group":
        return normalize_major_name(value)
    if field == "graduate_status":
        return {"应届": "fresh_graduate", "应届生": "fresh_graduate", "非应届": "not_fresh_graduate"}.get(value)
    if field == "graduation_year":
        match = re.fullmatch(r"(\d{4}|\d{2})(?:年|届)?", value)
        return int(match[1]) + (2000 if len(match[1]) == 2 else 0) if match else None
    if field.startswith("experience_months") or field in LEGACY_EXPERIENCE_FIELDS.values():
        match = re.fullmatch(rf"({NUMBER})\s*(年|个?月)", value)
        return _number(match[1]) * (12 if match[2] == "年" else 1) if match else None
    return value


def _extract_line_facts(field: str, value: str, evidence: Evidence) -> list[Fact]:
    if field in MULTI_VALUE_FIELDS:
        if value.strip() in {"无", "没有"}:
            return [Fact(None, evidence)]
        values = re.split(r"[,，、;；]", value)
    else:
        values = [value]
    normalized = [_normalize(field, item) for item in values]
    return [Fact(item, evidence) for item in normalized if item is not None]


def _local_school_observations(sources, observations):
    """离线简历的院校位于教育记录头；只在同一记录或紧邻日期的校名行取证。"""
    seen = set()
    for item in observations:
        if item.field not in EDUCATION_FIELDS or not item.record_id or item.record_id in seen:
            continue
        seen.add(item.record_id)
        source, _, offset = item.record_id.rpartition(":")
        if source != item.source or not offset.isdecimal():
            continue
        text = sources[source]
        start = int(offset)
        line = text[start:].split("\n", 1)[0].rstrip("\r")
        if re.match(r"\s*(?:19|20)\d{2}", line) and not item.record_school:
            previous = text[:start].rstrip("\r\n")
            start = previous.rfind("\n") + 1
            line = previous[start:]
        header = re.split(r"\s*(?:19|20)\d{2}", line, maxsplit=1)[0].strip()
        header = re.sub(r"^(?:学校|院校|毕业院校)\s*[:：]\s*", "", header)
        first_token = re.split(r"\s*[|｜•·・]\s*", header, maxsplit=1)[0].strip()
        name = (
            header if describe_school(header)["name"]
            else first_token if describe_school(first_token)["name"]
            else item.record_school
        )
        if name and school_in_text(name, text, start, start + len(line)):
            start += line.index(name)
            yield ResumeObservation("school", name, source, name, start, start + len(name), item.quality,
                                    record_id=item.record_id, record_school=name)


def extract_resume_evidence(sources: dict[str, str], *, as_of: date | None = None,
                            candidate_id: str | None = None, capture_status: str | None = None,
                            education_observations=None) -> ResumeEvidence:
    """Extract explicit, labeled observations with exact offsets in their source."""
    facts: dict[str, list[Fact]] = {}
    anonymous_id = sha256(candidate_id.encode()).hexdigest()[:16] if candidate_id else None
    for source, text in sources.items():
        for line in re.finditer(r"[^\r\n]+", text):
            match = re.fullmatch(r"\s*([^:：]+)[:：]\s*(.*?)\s*", line[0])
            if not match:
                continue
            label, value = match.groups()
            label = label.strip()
            field = LABELS.get(label)
            duration_scope = re.fullmatch(r"(.+?)(?:工作)?经验", label)
            if field is None and duration_scope:
                field = LEGACY_EXPERIENCE_FIELDS.get(duration_scope[1], f"experience_months:{duration_scope[1]}")
            if not field:
                continue
            if field in EDUCATION_FIELDS:
                continue
            evidence = Evidence(source, line[0], line.start(), line.end(), anonymous_id,
                                field, value, capture_status=capture_status)
            facts.setdefault(field, []).extend(_extract_line_facts(field, value, evidence))
    observations = tuple(extract_resume_observations(sources) if education_observations is None else education_observations)
    if education_observations is None:
        observations += tuple(_local_school_observations(sources, observations))
    for item in observations:
        value = _normalize(item.field, item.value)
        if value is not None:
            fact = Fact(value, Evidence(item.source, item.quote, item.start, item.end, anonymous_id, item.field,
                                        value, item.date_precision, item.conflict, capture_status, item.record_id,
                                        item.record_school))
            if fact not in facts.setdefault(item.field, []):
                facts[item.field].append(fact)
            major = find_major(item.value) if item.field == "major" else None
            if major and major.group:
                group = Fact(major.group, replace(fact.evidence, field="major_group", value=major.group,
                                                  taxonomy_version=CATALOG_VERSION))
                facts.setdefault("major_group", []).append(group)
    age_facts = _extract_age_facts(sources, anonymous_id, capture_status)
    if age_facts:
        facts["age"] = age_facts
    salary_facts = _extract_salary_facts(sources, anonymous_id, capture_status)
    if salary_facts:
        facts["expected_salary"] = salary_facts
    return ResumeEvidence(dict(sources), facts, extract_work_records(sources), as_of or date.today(),
                          observations, anonymous_id, capture_status)


def _same(a: object, b: object) -> bool:
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().casefold() == b.strip().casefold()
    return type(a) is type(b) and a == b


def _matches(rule: Criterion, value: str | int) -> bool | None:
    def matches(expected):
        if rule.field in {"major", "major_group"} and isinstance(expected, str):
            return _same(value, _normalize(rule.field, expected))
        return _same(value, expected)

    if rule.operator == "equals":
        return matches(rule.value)
    if rule.operator in ("one_of", "has_any"):
        return any(matches(item) for item in rule.value)
    if rule.operator == "between":
        return rule.value[0] <= value <= rule.value[1] if type(value) is int else None
    if rule.operator == "gt":
        return value > rule.value if type(value) is int else None
    if rule.operator in ("gte", "lte"):
        reference = rule.value
        if rule.field == "education_level":
            value = DEGREE_RANK.get(value)
            reference = DEGREE_RANK.get(reference)
        if type(value) is int and type(reference) is int:
            return value >= reference if rule.operator == "gte" else value <= reference
    return None


def verified_work_duration(rule: Criterion, resume: ResumeEvidence, records: list[WorkRecord], *, incomplete: bool) -> Finding:
    # 每条条件使用自己的职责证据，不能把同一候选人的其他岗位月份带入。
    scoped = replace(resume, work_records=records)
    result = _work_duration(rule, scoped, verified=True, incomplete=incomplete)
    return result or Finding(rule.field, rule.value, "UNKNOWN", "未找到可同时核验任职日期和职责的经历", method="timeline")


def _work_duration(rule: Criterion, resume: ResumeEvidence, *, verified=False, incomplete=False) -> Finding | None:
    field = rule.field
    if field == "hr_experience_months" and not verified:
        return _hr_duration(rule, resume)
    legacy_scopes = {alias: scope for scope, alias in LEGACY_EXPERIENCE_FIELDS.items()}
    if field != "experience_months" and not field.startswith("experience_months:") and field not in legacy_scopes:
        return None
    scope = legacy_scopes.get(field, field.removeprefix("experience_months:") if ":" in field else "")
    prefix, separator, value = scope.partition(":")
    category = prefix if separator and prefix in {"role", "industry", "duty", "kind"} else None
    term = value if category else scope or None
    bounds = measure_work_months(resume.work_records, resume.as_of, category=category, term=term, verified=verified)
    if bounds is None:
        # Unclassified history cannot prove a scoped summary false.
        return None
    if verified and not bounds.segments and not bounds.conflict:
        return None
    if incomplete:
        bounds = replace(bounds, maximum=None, uncertain=True)
    observations = bounds.evidence
    if verified and not bounds.conflict:
        observations = tuple(part.record.evidence for part in bounds.segments)
    evidence = _work_evidence(resume, field, observations, bounds.conflict)
    stated = resume.facts.get(field, [])
    if bounds.conflict:
        return Finding(field, rule.value, "UNKNOWN", "不同来源的同一工作记录日期冲突", evidence, method="timeline")
    if any(type(item.value) is int and (
        item.value < bounds.minimum or bounds.maximum is not None and item.value > bounds.maximum
    ) for item in stated):
        return Finding(field, rule.value, "UNKNOWN", "简历自述年限与工作区间冲突",
                       [*evidence, *[item.evidence for item in stated]], method="timeline")
    lo, hi = bounds.minimum, bounds.maximum
    status = "UNKNOWN"
    if rule.operator == "gt" and type(rule.value) is int:
        if hi is not None and hi <= rule.value:
            status = "FAIL"
        elif lo > rule.value:
            status = "PASS"
    elif rule.operator in {"gte", "lte", "between", "equals"}:
        target = rule.value
        limits = {
            "gte": lambda: (target, None),
            "lte": lambda: (0, target),
            "between": lambda: tuple(target),
            "equals": lambda: (target, target),
        }
        floor, ceiling = limits[rule.operator]()
        if type(floor) is int and (ceiling is None or type(ceiling) is int):
            if (ceiling is not None and lo > ceiling) or (hi is not None and hi < floor):
                status = "FAIL"
            elif lo >= floor and (ceiling is None or (hi is not None and hi <= ceiling)):
                status = "PASS"
    reason = f"可确认工作月数范围：{lo} 至 {hi if hi is not None else '上限未知'}"
    if verified:
        reason = f"按任职起止月份去重，已确认相关经验 {lo} 个月"
        if bounds.uncertain:
            reason += "，部分经历的日期或职责待核实"
        # 每段证据依次为日期、职责，审核页按这一顺序关联原文。
        duration = {"months": lo, "maximum": hi, "operator": rule.operator, "segments": [
            {"start": part.record.start, "end": part.record.end, "months": part.months, "counted": part.counted,
             "evidence_count": 1 + len(part.record.duty_evidence)}
            for part in bounds.segments
        ]}
        return Finding(field, rule.value, status, reason, evidence, method="timeline", duration=duration)
    return Finding(field, rule.value, status, reason, evidence, method="timeline")


def _work_evidence(resume, field, observations, conflict):
    records = {record.evidence: record for record in resume.work_records}
    evidence = []
    for item in observations:
        record = records[item]
        evidence.append(Evidence(item.source, item.quote, item.start, item.end, resume.anonymous_candidate_id, field,
                                 f"{record.start or '?'} / {record.end or '?'}",
                                 item.date_precision, conflict, resume.capture_status))
        for ref in record.duty_evidence:
            evidence.append(Evidence(ref.source, ref.quote, ref.start, ref.end, resume.anonymous_candidate_id, field,
                                     conflict=conflict, capture_status=resume.capture_status))
    return evidence


def _hr_duration(rule: Criterion, resume: ResumeEvidence) -> Finding | None:
    bounds = measure_hr_days(resume.work_records, resume.as_of)
    if bounds is None:
        return None
    evidence = _work_evidence(resume, rule.field, bounds.evidence, bounds.conflict)
    lo, hi = bounds.minimum_days, bounds.maximum_days
    if bounds.conflict:
        return Finding(rule.field, rule.value, "UNKNOWN", "同一 HR 工作记录存在日期冲突", evidence, method=HR_DURATION_POLICY)
    stated = resume.facts.get(rule.field, [])
    if any(type(item.value) is int and (
        item.value == 0 and bounds.has_work or
        item.value > 0 and (hi is not None and hi < bounds.threshold(item.value - 1)[0]
                            or lo > bounds.threshold(item.value + 1)[1])
    ) for item in stated):
        return Finding(rule.field, rule.value, "UNKNOWN", "HR 自述与工作记录冲突",
                       [*evidence, *(item.evidence for item in stated)], method=HR_DURATION_POLICY)
    operator, target = rule.operator, rule.value
    if operator == "between":
        lower, upper = target
    else:
        lower = target if operator in {"equals", "gt", "gte"} else None
        upper = target if operator in {"equals", "lte"} else None
    tests = []
    if type(lower) is int:
        lower_min, lower_max = bounds.threshold(lower)
        step = int(operator == "gt")
        tests.append("PASS" if lo >= lower_max + step else
                     "FAIL" if hi is not None and hi < lower_min + step else "UNKNOWN")
    if type(upper) is int:
        upper_min, upper_max = bounds.threshold(upper)
        tests.append("PASS" if hi is not None and hi <= upper_min else "FAIL" if lo > upper_max else "UNKNOWN")
    status = combine_status("AND", tests) if tests else "UNKNOWN"
    return Finding(rule.field, target, status, f"可确认 HR 日数：{lo} 至 {hi if hi is not None else '上限未知'}",
                   evidence, method=HR_DURATION_POLICY)


def _education_year_int(value: str | int | None) -> int | None:
    if type(value) is int and 1900 <= value <= 2099:
        return value
    if isinstance(value, str) and re.fullmatch(r"(?:19|20)\d{2}", value.strip()):
        return int(value.strip())
    return None


def _evaluate_single_education_mode(
    rule: Criterion,
    facts_by_field: dict[str, list[Fact]],
) -> Finding:
    # 1. 有显式学习形式（含非全日制关键词包含匹配）时，始终以显式为准，优先于起止年限推断
    explicit = facts_by_field.get("education_mode", [])
    part_evidence: list[Evidence] = [item.evidence for item in explicit if item.value == "part_time"]
    full_evidence: list[Evidence] = [item.evidence for item in explicit if item.value == "full_time"]
    # 仅在未提取到显式 education_mode 时兜底扫描同一教育记录的其他字段原文，避免带入年份字段的冲突标记
    if not part_evidence and not full_evidence:
        for field_name in EDUCATION_FIELDS:
            for item in facts_by_field.get(field_name, []):
                quote = item.evidence.quote
                if NON_FULL_TIME_PATTERN.search(quote):
                    part_evidence.append(replace(item.evidence, conflict=False))
                elif EXPLICIT_FULL_TIME_PATTERN.search(quote):
                    full_evidence.append(replace(item.evidence, conflict=False))
    part_evidence = list(dict.fromkeys(part_evidence))
    full_evidence = list(dict.fromkeys(full_evidence))
    if (part_evidence and full_evidence) or any(item.evidence.conflict for item in explicit):
        combined = list(dict.fromkeys([*part_evidence, *full_evidence]))
        return Finding(rule.field, rule.value, "UNKNOWN", "全日制信息存在冲突", combined)
    if part_evidence:
        matched = _matches(rule, "part_time")
        return Finding(rule.field, rule.value, "PASS" if matched else "FAIL",
                       "简历标注为非全日制", part_evidence)
    if full_evidence:
        matched = _matches(rule, "full_time")
        return Finding(rule.field, rule.value, "PASS" if matched else "FAIL",
                       "已标注全日制" if matched else "简历标注为全日制", full_evidence)

    # 2. 无显式标注时，按同一教育记录的学历与就读起止年限默认判定（大专满3年、本科满4年默认全日制）
    levels = facts_by_field.get("education_level", [])
    starts = facts_by_field.get("education_start_year", [])
    ends = facts_by_field.get("graduation_year", [])
    if not any(item.evidence.conflict for item in (*levels, *starts, *ends)):
        level_values = {item.value for item in levels if item.value is not None}
        start_years = {year for item in starts if (year := _education_year_int(item.value)) is not None}
        end_years = {year for item in ends if (year := _education_year_int(item.value)) is not None}
        if len(level_values) == 1 and len(start_years) == 1 and len(end_years) == 1:
            level = next(iter(level_values))
            span = next(iter(end_years)) - next(iter(start_years))
            evidence = list(dict.fromkeys(item.evidence for item in (*levels, *starts, *ends)))
            if level == "associate" and span >= 3:
                matched = _matches(rule, "full_time")
                return Finding(rule.field, rule.value, "PASS" if matched else "FAIL",
                               f"大专满{span}年，默认判定为全日制", evidence, method="study_duration")
            if level == "bachelor" and span >= 4:
                matched = _matches(rule, "full_time")
                return Finding(rule.field, rule.value, "PASS" if matched else "FAIL",
                               f"本科满{span}年，默认判定为全日制", evidence, method="study_duration")
            if level == "bachelor" and 0 <= span < 4:
                return Finding(rule.field, rule.value, "UNKNOWN", f"本科未满4年（{span}年），待核实是否全日制", [])
            if level == "associate" and 0 <= span < 3:
                return Finding(rule.field, rule.value, "UNKNOWN", f"大专未满3年（{span}年），待核实是否全日制", [])

    return Finding(rule.field, rule.value, "UNKNOWN", "未注明是否全日制", [])


def _group_education_record_ids(resume: ResumeEvidence) -> list[set[str]]:
    records_by_source: dict[str, dict[str, str | None]] = {}
    for name in EDUCATION_FIELDS | {"school"}:
        for fact in resume.facts.get(name, []):
            if fact.evidence.record_id:
                records_by_source.setdefault(fact.evidence.source, {})[fact.evidence.record_id] = fact.evidence.record_school
    schools = {school for records in records_by_source.values() for school in records.values() if school}
    if len(schools) <= 1 and not any(len(records) > 1 for records in records_by_source.values()):
        return []
    record_groups: dict[str, set[str]] = {}
    for records in records_by_source.values():
        for record_id, school in records.items():
            key = school if school and all(list(group.values()).count(school) <= 1
                                           for group in records_by_source.values()) else record_id
            record_groups.setdefault(key, set()).add(record_id)
    groups = [record_groups[key] for key in sorted(record_groups)]

    # 同起止年、同学历且专业不冲突的无校名残缺组，并入唯一匹配的带校名完整组，避免无校名条目干扰双一流或学历判定
    def _group_values(group: set[str], field: str) -> set:
        return {
            fact.value for fact in resume.facts.get(field, [])
            if fact.evidence.record_id in group and fact.value is not None
        }

    merged_indices: set[int] = set()
    for idx, group in enumerate(groups):
        if _group_values(group, "school"):
            continue
        levels = _group_values(group, "education_level")
        ends = _group_values(group, "graduation_year")
        starts = _group_values(group, "education_start_year")
        majors = _group_values(group, "major")
        if len(levels) != 1 or len(ends) != 1:
            continue
        targets = []
        for other_idx, other in enumerate(groups):
            if other_idx == idx or not _group_values(other, "school"):
                continue
            if _group_values(other, "education_level") != levels or _group_values(other, "graduation_year") != ends:
                continue
            other_starts = _group_values(other, "education_start_year")
            if starts and other_starts and starts != other_starts:
                continue
            other_majors = _group_values(other, "major")
            if majors and other_majors and majors.isdisjoint(other_majors):
                continue
            targets.append(other_idx)
        if len(targets) == 1:
            groups[targets[0]].update(group)
            merged_indices.add(idx)
    return [group for idx, group in enumerate(groups) if idx not in merged_indices]


def education_modes_by_record(resume: ResumeEvidence, rule: Criterion) -> dict[str, Finding]:
    # 列表展示和筛选共用逐段判定，推断结果与简历原始字段分开存放。
    groups = _group_education_record_ids(resume)
    if not groups:
        finding = _evaluate_single_education_mode(rule, resume.facts)
        return {item.record_id: finding for item in resume.observations if item.record_id and item.field in EDUCATION_FIELDS}
    results = {}
    for group in groups:
        facts = {name: [fact for fact in resume.facts.get(name, []) if fact.evidence.record_id in group]
                 for name in EDUCATION_FIELDS}
        finding = _evaluate_single_education_mode(rule, facts)
        results.update(dict.fromkeys(group, finding))
    return results


def _evaluate_education_mode(rule: Criterion, resume: ResumeEvidence) -> Finding:
    segment_findings = list(education_modes_by_record(resume, rule).values())
    if not segment_findings:
        return _evaluate_single_education_mode(rule, resume.facts)
    if len(segment_findings) == 1:
        return segment_findings[0]
    for finding in segment_findings:
        if finding.status == "PASS":
            return finding
    unknowns = [finding for finding in segment_findings if finding.status == "UNKNOWN"]
    if unknowns:
        evidence = list(dict.fromkeys(ev for finding in segment_findings for ev in finding.evidence))
        return Finding(rule.field, rule.value, "UNKNOWN", unknowns[0].reason, evidence)
    evidence = list(dict.fromkeys(ev for finding in segment_findings for ev in finding.evidence))
    return Finding(rule.field, rule.value, "FAIL", segment_findings[0].reason, evidence)


def _category_lines(resume: ResumeEvidence) -> tuple[list[Evidence], list[Evidence]]:
    work, intent = [], []
    for source, text in resume.sources.items():
        cursor = 0
        # 分段会去掉标题、缩进和空行，逐行顺序回定位，避免引用到其他段落的同名词。
        for kind, body in split_sections(text):
            for line in body.splitlines():
                start = text.index(line, cursor)
                cursor = start + len(line)
                if kind in {"work", "project", "intent"}:
                    lines = intent if kind == "intent" else work
                    lines.append(Evidence(source, line, start, cursor, resume.anonymous_candidate_id,
                                          "product_category", capture_status=resume.capture_status))
    return work, intent


def _category_hits(text, targets, pattern, cache_path):
    # 种子品牌也在词典里，同一处命中保留品牌库的细分类目和来源。
    brands = {}
    for entry, start, end in brand_resolver.find_cached_brands_in_text(text, cache_path):
        category = normalize_category_name(entry["category"])
        if category in targets:
            sub = f"（{entry['sub_category']}）" if entry.get("sub_category") else ""
            brands[start, end] = (category, f"识别品牌「{entry['brand']}」→ {category}{sub}（来源：本地品牌库）")
    found = False
    for match in pattern.finditer(text):
        found = True
        if match.span() not in brands:
            yield match.span(), match[0], f"工作或项目经历命中类目词「{match[0]}」"
    for span, (category, reason) in brands.items():
        yield span, category, reason
    # 公司主营方向不能覆盖候选人自己对类目经历的否定或弱提及。
    if found or brands:
        return
    for company in resume_agent._load_company_business_aliases():
        category = next((name for tag in company["businessTags"]
                         if (name := normalize_category_name(tag)) in targets), None)
        if not category:
            continue
        names = [company["company"], *company.get("aliases", [])]
        for match in brand_resolver.term_pattern(*names).finditer(text):
            yield match.span(), category, f"识别公司「{match[0]}」→ {category}（来源：公司知识库）"


def _evaluate_product_category(rule: Criterion, resume: ResumeEvidence, judge: SemanticJudge | None = None,
                               *, llm_client=None, web_search=None, cache_path=None) -> Finding:
    values = rule.value if isinstance(rule.value, list) else [rule.value]
    targets = list(dict.fromkeys(normalize_category_name(str(value)) for value in values if str(value).strip()))
    unknown = Finding(rule.field, rule.value, "UNKNOWN", "缺少可核实的产品或类目经历")
    if not targets:
        return unknown
    work, intent = _category_lines(resume)
    text = "\n".join(line.quote for line in work)
    pattern = brand_resolver.term_pattern(*expand_category_terms(targets))

    def finding(status, reason, start, value, method="rule"):
        line = work[text.count("\n", 0, start)]
        return Finding(rule.field, rule.value, status, reason, [replace(line, value=value)], method=method)

    negative = weak = None
    if text:
        for (start, end), value, reason in _category_hits(text, targets, pattern, cache_path):
            if _negated(text, start):
                negative = finding("FAIL", f"明确否定相关经历，{reason}", start, value)
            elif brand_resolver.category_hedged(text, start, end):
                weak = finding("PARTIAL", f"仅弱提及，{reason}", start, value)
            else:
                return finding("PASS", reason, start, value)
    if negative or weak:
        return negative or weak
    for line in intent:
        if match := pattern.search(line.quote):
            return Finding(rule.field, rule.value, "FAIL", "目标类目仅出现在求职意向，缺少实际经历",
                           [replace(line, value=match[0])])
    if not text:
        return unknown

    inferred = brand_resolver.infer_categories_from_work_text(
        text, targets, llm_client=llm_client, web_search=web_search, cache_path=cache_path,
    )
    if inferred:
        category = inferred["category"]
        status = "PASS" if category in targets else "FAIL"
        name = inferred.get("brand") or inferred.get("product") or inferred.get("shop") or inferred["quote"]
        reason = f"根据工作或项目经历识别「{name}」→ {category}"
        if inferred.get("source") == "web_search":
            reason += "（联网核验）"
        if inferred.get("note"):
            reason += f"，{inferred['note']}"
        return finding(status, reason, text.index(inferred["quote"]), category, "llm")

    # 兼容已有的语义评估器，保留原来源名且只提供工作和项目经历。
    if judge is not None and llm_client is None and not resume_agent._has_llm_config():
        sources = {key: "\n".join(line.quote for line in work if line.source == key) for key in resume.sources}
        judged = _semantic(rule, replace(resume, sources=sources), judge)
        if judged.status in {"PASS", "FAIL"}:
            evidence = [line for line in work for item in judged.evidence
                        if line.source == item.source and item.quote in line.quote]
            if evidence:
                return replace(judged, evidence=evidence)

    for category in list_category_names():
        if category in targets:
            continue
        other = brand_resolver.term_pattern(*expand_category_terms([category]))
        for match in other.finditer(text):
            if not _negated(text, match.start()) and not brand_resolver.category_hedged(text, *match.span()):
                return finding("FAIL", f"经历中的「{match[0]}」属于非目标类目「{category}」", match.start(), category)
    return unknown


def _format_yuan(amount: int) -> str:
    if amount % 1000 == 0:
        return f"{amount // 1000}K"
    if amount % 100 == 0:
        return f"{amount / 1000:g}K"
    return f"{amount}元"


def _format_salary_range(low: int, high: int | None) -> str:
    if high is None:
        return f"{_format_yuan(low)}以上"
    if low == 0:
        return f"{_format_yuan(high)}以下"
    if low == high:
        return _format_yuan(low)
    return f"{_format_yuan(low)}-{_format_yuan(high)}"


def _describe_age_rule(rule: Criterion) -> str:
    val = rule.value
    if rule.operator == "between":
        return f"{val[0]}-{val[1]} 岁"
    if rule.operator == "lte":
        return f"{val} 岁以内"
    if rule.operator == "gte":
        return f"{val} 岁以上"
    if rule.operator == "gt":
        return f"超过 {val} 岁"
    return f"{val} 岁"


def _describe_salary_rule(rule: Criterion) -> str:
    val = rule.value
    if rule.operator == "between":
        return f"{_format_yuan(val[0])}-{_format_yuan(val[1])}"
    if rule.operator == "lte":
        return f"{_format_yuan(val)}以内"
    if rule.operator == "gte":
        return f"{_format_yuan(val)}以上"
    if rule.operator == "gt":
        return f"高于{_format_yuan(val)}"
    return _format_yuan(val)


def _salary_matches(rule: Criterion, cand_low: int, cand_high: int | None) -> bool:
    # 默认口径：候选人期望区间与岗位要求区间存在交集即视为有谈薪空间并判 PASS
    val = rule.value
    if rule.operator == "between":
        return (cand_high is None or cand_high >= val[0]) and cand_low <= val[1]
    if rule.operator == "lte":
        return cand_low <= val
    if rule.operator == "gte":
        return cand_high is None or cand_high >= val
    if rule.operator == "gt":
        return cand_high is None or cand_high > val
    if rule.operator == "equals":
        return cand_low <= val and (cand_high is None or cand_high >= val)
    return False


def _evaluate_age(rule: Criterion, resume: ResumeEvidence) -> Finding:
    facts = [item for item in resume.facts.get("age", []) if type(item.value) is int]
    evidence = list(dict.fromkeys(item.evidence for item in facts))
    values = sorted({item.value for item in facts})
    if not values:
        return Finding("age", rule.value, "UNKNOWN", "未写明年龄", evidence, short_reason="未写明年龄")
    if len(values) > 1:
        text = "/".join(f"{v}岁" for v in values)
        return Finding("age", rule.value, "UNKNOWN", f"年龄信息存在冲突（识别到 {text}）", evidence, short_reason="年龄信息冲突")
    age = values[0]
    desc = _describe_age_rule(rule)
    matched = _matches(rule, age)
    if matched is True:
        return Finding("age", rule.value, "PASS", f"年龄 {age} 岁，符合 {desc}", evidence)
    if rule.operator == "between":
        short_reason = "年龄低于要求" if age < rule.value[0] else "年龄超出要求"
    elif rule.operator == "lte":
        short_reason = "年龄超出要求"
    elif rule.operator in ("gte", "gt"):
        short_reason = "年龄低于要求"
    else:
        short_reason = "年龄不符"
    return Finding("age", rule.value, "FAIL", f"年龄 {age} 岁，不符合 {desc}", evidence, short_reason=short_reason)


def _evaluate_expected_salary(rule: Criterion, resume: ResumeEvidence) -> Finding:
    facts = resume.facts.get("expected_salary", [])
    numeric = [item for item in facts if isinstance(item.value, tuple) and len(item.value) == 2]
    negotiable = [item for item in facts if item.value == "negotiable"]
    if not numeric:
        if negotiable:
            evidence = list(dict.fromkeys(item.evidence for item in negotiable))
            return Finding("expected_salary", rule.value, "UNKNOWN", "期望薪资为面议，待核实", evidence,
                           short_reason="薪资面议待核实")
        return Finding("expected_salary", rule.value, "UNKNOWN", "未写明期望薪资", [], short_reason="未写明期望薪资")
    desc = _describe_salary_rule(rule)
    for item in numeric:
        low, high = item.value
        if _salary_matches(rule, low, high):
            return Finding("expected_salary", rule.value, "PASS",
                           f"期望薪资 {_format_salary_range(low, high)}，符合 {desc}", [item.evidence])
    evidence = list(dict.fromkeys(item.evidence for item in numeric))
    labels = "/".join(dict.fromkeys(_format_salary_range(item.value[0], item.value[1]) for item in numeric))
    if rule.operator == "lte" or (rule.operator == "between" and all(item.value[0] > rule.value[1] for item in numeric)):
        short_reason = "期望薪资偏高"
    elif rule.operator in ("gte", "gt") or (
        rule.operator == "between" and all(item.value[1] is not None and item.value[1] < rule.value[0] for item in numeric)
    ):
        short_reason = "期望薪资偏低"
    else:
        short_reason = "期望薪资不符"
    return Finding("expected_salary", rule.value, "FAIL", f"期望薪资 {labels}，不符合 {desc}", evidence,
                   short_reason=short_reason)


def _deterministic(rule: Criterion, resume: ResumeEvidence, judge: SemanticJudge | None = None,
                   *, llm_client=None, web_search=None, cache_path=None) -> Finding:
    if rule.field == "age":
        return _evaluate_age(rule, resume)
    if rule.field == "expected_salary":
        return _evaluate_expected_salary(rule, resume)
    if rule.field == "product_category":
        return _evaluate_product_category(rule, resume, judge, llm_client=llm_client,
                                          web_search=web_search, cache_path=cache_path)
    if rule.field == "education_mode":
        return _evaluate_education_mode(rule, resume)
    if rule.field == "resume_keywords":
        # 关键词匹配需返回真实原文切片作为证据，并对 ASCII 词加词边界避免子串误中
        keywords = [str(item).strip() for item in (rule.value if isinstance(rule.value, list) else [rule.value]) if str(item).strip()]
        hits: list[str] = []
        evidence: list[Evidence] = []
        for keyword in keywords:
            escaped = re.escape(keyword)
            if keyword[0].isascii() and keyword[0].isalnum():
                escaped = r"(?<![A-Za-z0-9])" + escaped
            if keyword[-1].isascii() and keyword[-1].isalnum():
                escaped = escaped + r"(?![A-Za-z0-9])"
            pattern = re.compile(escaped, re.IGNORECASE)
            for source_name, raw_text in (resume.sources or {}).items():
                text = str(raw_text or "")
                match = pattern.search(text)
                if match:
                    hits.append(keyword)
                    evidence.append(Evidence(
                        source=source_name,
                        quote=text[match.start():match.end()],
                        start=match.start(),
                        end=match.end(),
                        field=rule.field,
                        value=keyword,
                    ))
                    break
        reason = (f"简历出现关键词：{'、'.join(hits)}" if hits
                  else f"简历未出现关键词：{'、'.join(keywords)}")
        return Finding(rule.field, rule.value, "PASS" if hits else "FAIL", reason, evidence)
    duration = _work_duration(rule, resume)
    if duration is not None:
        return duration
    field = rule.field
    label = _field_label(field)
    facts = resume.facts.get(field, [])
    evidence = list(dict.fromkeys(item.evidence for item in facts))
    if any(item.conflict for item in evidence):
        return Finding(field, rule.value, "UNKNOWN", f"{label}信息存在冲突", evidence)
    results = {_matches(rule, item.value) for item in facts if item.value is not None}
    explicit_absence = any(item.value is None for item in facts)
    if field in MULTI_VALUE_FIELDS:
        if explicit_absence and any(item.value is not None for item in facts):
            return Finding(rule.field, rule.value, "UNKNOWN", f"{label}描述前后冲突", evidence)
        if explicit_absence:
            return Finding(rule.field, rule.value, "FAIL", f"简历说明无此{label}", evidence)
        if True in results:
            return Finding(rule.field, rule.value, "PASS", f"已列出匹配{label}", evidence)
        return Finding(rule.field, rule.value, "UNKNOWN", f"现有{label}不足以确认", evidence)
    observed = {item.value for item in facts}
    if len(observed) > 1:
        return Finding(rule.field, rule.value, "UNKNOWN", f"存在多个不同{label}", evidence)
    if results == {True}:
        return Finding(rule.field, rule.value, "PASS", f"{label}符合", evidence)
    if results == {False}:
        return Finding(rule.field, rule.value, "FAIL", f"{label}不符", evidence)
    return Finding(rule.field, rule.value, "UNKNOWN", f"未写明{label}", evidence)


def scope_education_evidence(resume: ResumeEvidence, conditions: list[Condition], *, model_findings=None) -> ResumeEvidence:
    """When there are multiple records, select a single record for the education conjunction."""
    fields = EDUCATION_FIELDS | {"school"}
    relevant = [condition for condition in conditions
                if all(rule.field in fields for rule in iter_criteria(condition))]
    if not relevant or (model_findings is not None and not any(
            rule.field in {"education_mode", "school"} for condition in relevant for rule in iter_criteria(condition))):
        return resume
    groups = _group_education_record_ids(resume)
    if not groups:
        return resume
    projections = [
        replace(resume, facts={
            name: [fact for fact in facts if fact.evidence.record_id in group]
            if name in fields else facts
            for name, facts in resume.facts.items()
        }, observations=tuple(item for item in resume.observations if item.field not in fields or item.record_id in group))
        for group in groups
    ]
    # 无校名片段与完整记录合并后可能只剩一组，但仍含多个原始 ID。
    # 此时没有候选组需要比较，重复计算 AND 优先级会再次进入同一分组。
    if len(projections) == 1:
        return projections[0]

    def priority(projected):
        statuses = [evaluate_condition(condition, projected, model_findings=model_findings).status for condition in relevant]
        overall = combine_status("AND", statuses)
        has_school = 1 if projected.facts.get("school") else 0
        return {"FAIL": 0, "UNKNOWN": 1, "PASS": 2}[overall], statuses.count("PASS"), has_school

    return max(projections, key=priority)


_FACT_DEGREE_TOKENS = ("博士", "硕士", "研究生", "本科", "大专", "专科", "中专", "高中", "初中")
_QUOTE_STRIP_CHARS = set(" \t\r\n,.;:!?\"'()[]{}<>-_/\\|，。；：！？“”‘’（）【】《》·•—…、")


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    positions: list[int] = []
    for index, ch in enumerate(text):
        normalized = unicodedata.normalize("NFKC", ch).lower()
        for sub in normalized:
            if sub in _QUOTE_STRIP_CHARS or sub.isspace():
                continue
            chars.append(sub)
            positions.append(index)
    return "".join(chars), positions


def _bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return {text} if text else set()
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _fact_tokens_compatible(quote_norm: str, candidate_norm: str) -> bool:
    # 防止相似度匹配把模型幻觉改写的学历或数字锚定到冲突事实（如“硕士”锚定到“本科”）
    for token in _FACT_DEGREE_TOKENS:
        if token in quote_norm and token not in candidate_norm:
            return False
    for number in set(re.findall(r"\d+", quote_norm)):
        if number not in candidate_norm:
            return False
    return True


def locate_quote_in_text(text: str, quote: str) -> tuple[int, int] | None:
    """三级容错引文定位：精确子串 -> 忽略空白/标点/大小写映射回溯 -> 省略号拆段 / 长句分段相似度回溯。"""
    if not text or not quote or not quote.strip():
        return None
    exact = text.find(quote)
    if exact >= 0:
        return exact, exact + len(quote)

    norm_quote, _ = _normalize_with_map(quote)
    if not norm_quote:
        return None
    norm_text, orig_positions = _normalize_with_map(text)
    norm_pos = norm_text.find(norm_quote)
    if norm_pos >= 0:
        start = orig_positions[norm_pos]
        end = orig_positions[norm_pos + len(norm_quote) - 1] + 1
        return start, end

    # 兼容模型用省略号截断 OCR/DOM 长句：优先定位最长的有效原文子段
    if re.search(r"\.{2,}|…", quote):
        parts = sorted(
            (part.strip() for part in re.split(r"\.{2,}|…+", quote) if part.strip()),
            key=lambda item: len(_normalize_with_map(item)[0]),
            reverse=True,
        )
        for part in parts:
            if len(_normalize_with_map(part)[0]) < 8:
                continue
            located = locate_quote_in_text(text, part)
            if located is not None:
                return located

    # 仅对较长句段启用相似度回溯，短引文必须满足严格文字一致以防事实篡改
    if len(norm_quote) < 10:
        return None

    spans: list[tuple[int, int]] = []
    cursor = 0
    raw_lines = text.splitlines(keepends=True)
    line_spans: list[tuple[int, int]] = []
    for line in raw_lines:
        stripped = line.strip()
        if stripped:
            lead = len(line) - len(line.lstrip())
            start = cursor + lead
            end = start + len(stripped)
            line_spans.append((start, end))
            spans.append((start, end))
            # 长行再按句末标点细分，便于精准定位到对应句段
            if len(stripped) > 45:
                for seg_match in re.finditer(r"[^。；;！？!\n]{8,}", stripped):
                    spans.append((start + seg_match.start(), start + seg_match.end()))
        cursor += len(line)
    # 合并相邻两行作为跨行候选窗口，兼容 OCR/DOM 断行
    for i in range(len(line_spans) - 1):
        merged_start, merged_end = line_spans[i][0], line_spans[i + 1][1]
        if merged_end - merged_start <= max(len(quote) * 3, 240):
            spans.append((merged_start, merged_end))

    quote_grams = _bigrams(norm_quote)
    best_score = 0.0
    best_span: tuple[int, int] | None = None
    for start, end in spans:
        segment = text[start:end]
        seg_norm, _ = _normalize_with_map(segment)
        if not seg_norm or not _fact_tokens_compatible(norm_quote, seg_norm):
            continue
        seg_grams = _bigrams(seg_norm)
        overlap = len(quote_grams & seg_grams) / len(quote_grams) if quote_grams else 0.0
        jaccard = len(quote_grams & seg_grams) / len(quote_grams | seg_grams) if (quote_grams | seg_grams) else 0.0
        seq_ratio = SequenceMatcher(None, norm_quote, seg_norm).ratio()
        # 若模型引用是某长句的局部改写，使用 overlap 与局部序列比综合评分
        score = max(0.55 * jaccard + 0.45 * seq_ratio, 0.7 * overlap + 0.3 * seq_ratio)
        if score > best_score:
            best_score = score
            best_span = (start, end)
    if best_span is not None and best_score >= 0.55:
        return best_span
    return None


def _read_model_finding(raw: str, provided: dict[str, tuple[str, int, str]]) -> tuple[Status, list[Evidence]]:
    data = json.loads(raw)
    # 允许大模型输出 PASS / PARTIAL / FAIL / UNKNOWN 四态结果
    if type(data) is not dict or set(data) != {"status", "evidence"} or data["status"] not in ("PASS", "PARTIAL", "FAIL", "UNKNOWN"):
        raise ValueError("invalid_model_output")
    if type(data["evidence"]) is not list:
        raise ValueError("invalid_model_evidence")
    evidence = []
    for item in data["evidence"]:
        if type(item) is not dict or set(item) != {"source", "quote"}:
            raise ValueError("invalid_model_evidence")
        key, quote = item["source"], item["quote"]
        if type(key) is not str or type(quote) is not str or not quote.strip():
            raise ValueError("invalid_model_evidence")
        if key not in provided:
            raise ValueError("unknown_model_evidence_source")
        # 优先在指定来源定位，未命中时跨本次简历的其他来源回查（如模型把 ocr 句误标为 dom）
        candidates = [(key, provided[key])] + [
            (alt_key, alt_value) for alt_key, alt_value in provided.items() if alt_key != key
        ]
        matched = None
        for _, (source, offset, text) in candidates:
            located = locate_quote_in_text(text, quote)
            if located is not None:
                start, end = located
                # 始终回写实际命中来源与原文真实切片，确保下游字节级引文复核通过
                matched = Evidence(source, text[start:end], offset + start, offset + end)
                break
        if matched is not None:
            evidence.append(matched)
    # 全部证据均无法在任何原文来源定位时才判不可核验；部分命中时保留已验证证据
    if data["evidence"] and not evidence:
        raise ValueError("unverifiable_model_evidence")
    if data["status"] != "UNKNOWN" and not evidence:
        raise ValueError("missing_model_evidence")
    return data["status"], evidence


def _semantic(rule: Criterion, resume: ResumeEvidence, judge: SemanticJudge | None) -> Finding:
    if not any(text.strip() for text in resume.sources.values()):
        return Finding(rule.field, rule.value, "UNKNOWN", "简历缺少相关依据")
    if judge is None:
        return Finding(rule.field, rule.value, "UNKNOWN", "未启用 AI 语义判断，尚未核验此条件")
    provided_batches = []
    for source, text in resume.sources.items():
        if not text.strip():
            continue
        if len(text) <= 8000:
            provided_batches.append({source: (source, 0, text)})
        else:
            blocks = split_resume_sources({source: text})
            items = [(f"{source}:{index}", (source, block.start, block.text))
                     for index, block in enumerate(blocks)]
            provided_batches.extend(dict(items[index:index + 2]) for index in range(0, len(items), 2))
    if len(provided_batches) > 12:
        return Finding(rule.field, rule.value, "UNKNOWN", "简历较长，未能完整评估", method="llm")
    try:
        observations = [
            _read_model_finding(judge(rule, {key: value[2] for key, value in batch.items()}), batch)
            for batch in provided_batches
        ]
    except Exception:
        return Finding(rule.field, rule.value, "UNKNOWN", "AI 判断失败或引用无法核验", method="llm")
    evidence = list(dict.fromkeys(
        replace(item, anonymous_candidate_id=resume.anonymous_candidate_id, field=rule.field,
                capture_status=resume.capture_status)
        for _, items in observations for item in items
    ))
    decisions = {status for status, _ in observations} - {"UNKNOWN"}
    if len(decisions) > 1:
        return Finding(rule.field, rule.value, "UNKNOWN", "不同段落描述存在冲突", evidence, method="llm")
    status = next(iter(decisions), "UNKNOWN")
    if status == "FAIL" and "UNKNOWN" in {decision for decision, _ in observations}:
        status = "UNKNOWN"
    reason = "简历有对应依据" if status != "UNKNOWN" else "现有信息不足以判定"
    return Finding(rule.field, rule.value, status, reason, evidence, method="llm")


def combine_status(operator: str, statuses: list[Status]) -> Status:
    # NOT 运算保持 PARTIAL 与 UNKNOWN 不变，仅翻转 PASS 与 FAIL
    if operator == "NOT" and len(statuses) == 1:
        return {"PASS": "FAIL", "FAIL": "PASS", "PARTIAL": "PARTIAL", "UNKNOWN": "UNKNOWN"}[statuses[0]]
    # AND 运算按 FAIL > UNKNOWN > PARTIAL > PASS 聚合
    if operator == "AND":
        if "FAIL" in statuses:
            return "FAIL"
        if "UNKNOWN" in statuses:
            return "UNKNOWN"
        if "PARTIAL" in statuses:
            return "PARTIAL"
        return "PASS"
    # OR 运算按 PASS > PARTIAL > UNKNOWN > FAIL 聚合
    if operator == "OR":
        if "PASS" in statuses:
            return "PASS"
        if "PARTIAL" in statuses:
            return "PARTIAL"
        if "UNKNOWN" in statuses:
            return "UNKNOWN"
        return "FAIL"
    return "UNKNOWN"


def _evaluate_school(rule: Criterion, resume: ResumeEvidence) -> Finding:
    checks = []
    for fact in resume.facts.get("school", []):
        ref = fact.evidence
        text = resume.sources.get(ref.source, "")
        if (ref.conflict or not isinstance(ref.value, str) or not 0 <= ref.start < ref.end <= len(text)
                or text[ref.start:ref.end] != ref.quote or not school_in_text(ref.value, text, ref.start, ref.end)):
            continue
        school = describe_school(ref.value)
        if school["included"] is None:
            status, reason = "UNKNOWN", f"未查到院校「{ref.value}」"
        else:
            status = "PASS" if school["included"] else "FAIL"
            reason = f"「{school['name']}」属双一流" if school["included"] else f"「{school['name']}」非双一流"
        checks.append(Finding(rule.field, rule.value, status, reason,
                              [replace(ref, taxonomy_version=SCHOOL_VERSION)], method="school_catalog"))
    if not checks:
        return Finding(rule.field, rule.value, "UNKNOWN", "未写明学校名称", method="school_catalog")
    return max(checks, key=lambda item: {"PASS": 2, "UNKNOWN": 1, "FAIL": 0}[item.status])


def _split_reason_lines(text: str) -> list[str]:
    lines = []
    for raw in str(text or "").splitlines():
        cleaned = re.sub(r"^\d+\.\s*", "", raw.strip())
        if cleaned:
            lines.append(cleaned)
    return lines


def _leaf_summary_reason(child: Finding) -> list[str]:
    if child.field == "education_level":
        return [{"PASS": "学历符合", "FAIL": "学历不符", "UNKNOWN": "学历待核实"}.get(child.status, child.reason)]
    if child.field == "major_group" and child.method != "llm":
        groups = "、".join(dict.fromkeys(str(ref.value) for ref in child.evidence if ref.value))
        return [f"专业归属{groups}" if groups else "专业类别待核实"]
    return _split_reason_lines(child.reason)


# 组合条件未通过/待核实时只提取卡住项并分点列出，通过时仅简述命中的分支
def _summarize_group_reason(operator: str, status: Status, children: list[Finding]) -> str:
    if operator == "NOT":
        selected = children
    elif status == "PASS":
        selected = [child for child in children if child.status == "PASS"] if operator == "OR" else children
    elif operator == "AND":
        blockers = [child for child in children if child.status != "PASS"]
        order = {"FAIL": 0, "UNKNOWN": 1, "PARTIAL": 2}
        selected = sorted(blockers, key=lambda item: order.get(item.status, 3))
    else:
        selected = [child for child in children if child.status != "PASS"]

    points: list[str] = []
    for child in selected:
        for line in _leaf_summary_reason(child):
            if line not in points:
                points.append(line)
    if not points:
        return {"PASS": "符合要求", "FAIL": "不符合要求", "PARTIAL": "部分符合"}.get(status, "待人工核实")
    if len(points) == 1:
        return points[0]
    if status == "PASS":
        return "；".join(points)
    return "\n".join(f"{index}. {point}" for index, point in enumerate(points, 1))


def evaluate_condition(
    condition: Condition, resume: ResumeEvidence, judge: SemanticJudge | None = None,
    *, model_findings=None, llm_client=None, web_search=None, cache_path=None,
) -> Finding:
    if isinstance(condition, ConditionGroup):
        leaves = list(iter_criteria(condition))
        double_first_class_group = (
            any(rule.field == "school" and rule.value == DOUBLE_FIRST_CLASS for rule in leaves)
            and all(rule.field in EDUCATION_FIELDS | {"school"} for rule in leaves)
        )
        # 含双一流豁免的教育条件组：院校由目录核验、学制与学历按同段核验，保留 AI 参考专业目录后对专业/专业大类的语义判定
        group_model_findings = (
            model_findings
            if not double_first_class_group or any(rule.field in {"major", "major_group"} for rule in leaves)
            else None
        )
        if condition.operator == "AND":
            resume = scope_education_evidence(resume, [condition], model_findings=group_model_findings)

        def _child_findings(child: Condition):
            if not double_first_class_group:
                return model_findings
            child_leaves = list(iter_criteria(child))
            if any(rule.field in {"major", "major_group"} for rule in child_leaves):
                return model_findings
            return None

        children = [evaluate_condition(child, resume, judge, model_findings=_child_findings(child),
                                       llm_client=llm_client, web_search=web_search, cache_path=cache_path)
                    for child in condition.conditions]
        status = combine_status(condition.operator, [child.status for child in children]) if children else "UNKNOWN"
        evidence = list(dict.fromkeys(item for child in children for item in child.evidence))
        reason = _summarize_group_reason(condition.operator, status, children)
        method = "school_catalog" if any(child.method == "school_catalog" for child in children) else "rule"
        return Finding(condition.operator, None, status, reason, evidence, children, method=method)
    if is_sensitive(condition):
        return Finding(condition.field, None, "UNKNOWN", "不适当条件已排除")
    # 兼容已经保存为整句语义核验的历史任务。
    if condition.field in {"job_related_requirement", "job_related_preference"} and condition.operator == "verify":
        if group := education_requirement(condition.value, condition.source):
            return evaluate_condition(group, resume, judge, model_findings=model_findings)
        if "双一流" in str(condition.value):
            return Finding(condition.field, condition.value, "UNKNOWN", "院校要求待人工核实")
    if condition.field == "school" and condition.operator == "verify" and condition.value == DOUBLE_FIRST_CLASS:
        return _evaluate_school(condition, resume)
    if condition.field in {"age", "expected_salary"}:
        return _deterministic(condition, resume)
    if condition.field == "product_category":
        return _deterministic(condition, resume, judge, llm_client=llm_client,
                              web_search=web_search, cache_path=cache_path)
    if model_findings is not None:
        from boss_agent.resume_model import requirement_key

        # 某字段只存在于其他学段时，不得复用模型针对整份简历给出的通过结论。
        if condition.field in EDUCATION_FIELDS - {"education_mode"} and resume.facts.get(condition.field) == []:
            return Finding(condition.field, condition.value, "UNKNOWN", f"当前教育经历未写明{_field_label(condition.field)}")
        if condition.field == "major_group" and condition.operator in {"equals", "one_of", "has_any"}:
            catalog_facts = [
                fact for fact in resume.facts.get("major_group", [])
                if fact.evidence.taxonomy_version == CATALOG_VERSION
                and 0 <= fact.evidence.start < fact.evidence.end
                and resume.sources.get(fact.evidence.source, "")[fact.evidence.start:fact.evidence.end] == fact.evidence.quote
            ]
            education_records = {item.record_id for item in resume.observations
                                 if item.field in EDUCATION_FIELDS and item.record_id}
            # 目录直接命中目标大类时直接放行；归属其他大类（如人工智能→电子信息类）时不硬覆盖，交由参考目录的 AI 语义判定
            if catalog_facts and len(education_records) <= 1:
                result = _deterministic(condition, replace(resume, facts={**resume.facts, "major_group": catalog_facts}))
                groups = "、".join(sorted({str(fact.value) for fact in catalog_facts}))
                if result.status == "PASS":
                    return replace(result, reason=f"简历专业经本科专业目录归入{groups}", method="major_catalog")
                ai_finding = model_findings.get(requirement_key(condition))
                if ai_finding is None:
                    reason = result.reason if result.status == "UNKNOWN" else f"简历专业经本科专业目录归入{groups}"
                    return replace(result, reason=reason, method="major_catalog")
                return ai_finding
        if condition.field == "education_mode" and condition.operator == "equals":
            # 模型判定须由同段事实支持，冲突时以明确标注和可复算的学制为准。
            checked = _evaluate_education_mode(condition, resume)
            proposed = model_findings.get(requirement_key(condition))
            if (proposed and proposed.status == checked.status and checked.status in ("PASS", "FAIL")
                    and any(a.source == b.source and a.start < b.end and b.start < a.end
                            for a in proposed.evidence for b in checked.evidence)):
                return replace(checked, method="llm_verified")
            return checked
        if (condition.field == "education_level" and resume.facts.get("education_level")
                and not _group_education_record_ids(resume)):
            return _deterministic(condition, resume)
        if condition.field == "school" and condition.operator == "verify":
            finding = model_findings.get(requirement_key(condition))
            schools = resume.facts.get("school", [])
            if not finding or not any(
                fact.evidence.source == ref.source and fact.value in ref.quote
                and fact.evidence.start <= ref.start < ref.end <= fact.evidence.end
                for fact in schools for ref in finding.evidence
            ):
                return Finding(condition.field, condition.value, "UNKNOWN", "当前教育经历未写明院校")
        return model_findings.get(requirement_key(condition)) or Finding(
            condition.field, condition.value, "UNKNOWN", "未取得有效判定结果", method="llm")
    return _semantic(condition, resume, judge) if condition.operator == "verify" else _deterministic(condition, resume)


if __name__ == "__main__":
    from unittest.mock import Mock
    from boss_agent.work_timeline import index_work_periods, verify_work_periods

    sample = extract_resume_evidence({"dom": "甲公司 客服 2021.01-2023.12"})
    rows = [{"period_id": 0, "related": "yes", "quotes": ["客服"]}]
    records = verify_work_periods(sample.sources, index_work_periods(sample.sources), rows)
    rule = Criterion("experience_months:客服", "gte", 36, "客服经验至少三年")
    print(rule.source, verified_work_duration(rule, sample, records, incomplete=False).to_dict())

    degree = education_requirement("全日制本科及计算机相关专业或双一流院校无专业要求", "示例要求")
    for school in ("深圳大学", "重庆移通学院", "南方科技大学"):
        sample = extract_resume_evidence({"dom": f"教育经历\n{school}\n2021 - 2025\n英语 • 本科"})
        print(school, evaluate_condition(degree, sample).status, evaluate_condition(degree, sample).reason)
    for line in ("软件工程 本科 2022-2026", "软件工程 非全日制本科 2022-2026"):
        sample = extract_resume_evidence({"dom": "教育经历\n示例大学 " + line})
        print(line, evaluate_condition(degree, sample, model_findings={}).status)

    rule = Criterion("product_category", "has_any", ["美妆个护"], "筛选类目：美妆")
    client = Mock(return_value={"items": []})
    for text in ["负责彩妆", "项目经历：UNOVE运营", "了解护肤", "无护肤经验", "负责男装", "运营专员"]:
        result = evaluate_condition(rule, extract_resume_evidence({"dom": text}), llm_client=client)
        print(text, result.status, result.reason, [item.quote for item in result.evidence])
