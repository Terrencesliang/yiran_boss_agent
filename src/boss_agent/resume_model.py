"""AI recognition with source-bound validation for recruitment previews."""

from dataclasses import asdict, replace
import json
import re

from boss_agent.education_pipeline import validate_value
from boss_agent.major_catalog import describe_major
from boss_agent.school_catalog import describe_school, school_in_text
from boss_agent.resume_structure import (
    EDUCATION_FIELDS, EDUCATION_RANGE, NON_EDUCATION_SECTIONS, NON_FULL_TIME_PATTERN, SCHOOL_ACTIVITY,
    ResumeObservation, extract_resume_observations, section_at_offset, trim_before_non_education_heading,
)
from boss_agent.work_timeline import PERIOD, WorkRecord, index_work_periods, is_duration_field, verify_work_periods


# 无起止年份区间时，仅允许有明确入学语义的年份作为入学年份，避免误抓社团或获奖年份
_EXPLICIT_START_YEAR = re.compile(
    r"(?:入学(?:年份|时间)?\s*[:：]?\s*(?P<y1>(?:19|20)\d{2})"
    r"|(?P<y2>(?:19|20)\d{2})\s*(?:年\s*入学|级)"
    r"|(?P<y3>(?:19|20)\d{2})(?:[./年-]\d{1,2}月?)?\s*(?:至|到|[-–—~～])\s*(?:至今|在读|现在|present))",
    re.I,
)


def requirement_key(rule):
    return json.dumps(asdict(rule), sort_keys=True, ensure_ascii=False)


_GENERIC_SHORT_REASONS = re.compile(
    r"^(?:(?:招聘条件|任选一项(?:的条件)?|组合条件|岗位(?:相关)?要求|条件|该项)?(?:不符合(?:要求)?|不满足(?:要求)?|未满足(?:要求)?|不匹配|不通过)|"
    r"(?:未提供|缺少)(?:招聘条件|任选一项(?:的条件)?|组合条件|相关)?(?:的)?证据|证据不足|待核实|待人工核实|待人工确认)$"
)


# 仅接受精简短因，拒绝空泛模版或直接照抄长核心要求原文
def _clean_short_reason(raw, rule, status: str) -> str | None:
    if status == "PASS" or not isinstance(raw, str):
        return None
    cleaned = re.sub(r"\s+", " ", raw).strip().rstrip("，,。.;；:：!！")
    if not cleaned or len(cleaned) > 20 or _GENERIC_SHORT_REASONS.fullmatch(cleaned):
        return None
    expected = rule.value if isinstance(rule.value, str) else " ".join(str(v) for v in rule.value) if isinstance(rule.value, list) else ""
    expected = re.sub(r"\s+", "", expected)
    if len(expected) >= 10 and expected in re.sub(r"\s+", "", cleaned):
        return None
    return cleaned


def _strip_json_fence(raw: str) -> str:
    cleaned = str(raw or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _catalog_reference(prompt_sources: dict[str, str]) -> dict:
    # 提取简历中可识别的专业与院校并查官方目录，作为参考上下文提供给 AI 判定
    from boss_agent.rule_engine import _local_school_observations

    observations = list(extract_resume_observations(prompt_sources))
    observations.extend(_local_school_observations(prompt_sources, observations))
    majors, schools = [], []
    seen_majors, seen_schools = set(), set()
    for item in observations:
        if item.field in {"major", "major_group"} and item.value not in seen_majors:
            seen_majors.add(item.value)
            info = describe_major(item.value)
            if info["status"] in {"MATCHED", "GROUP_ONLY"}:
                majors.append({
                    "raw": item.value,
                    "normalized_major": info["normalized_major"],
                    "major_group": info["major_category"],
                    "discipline": info["discipline"],
                })
        elif item.field == "school" and item.value not in seen_schools:
            seen_schools.add(item.value)
            info = describe_school(item.value)
            if info["name"] is not None:
                schools.append({
                    "raw": item.value,
                    "school": info["name"],
                    "double_first_class": info["included"],
                    "catalog_version": info["version"],
                })
    reference = {}
    if majors:
        reference["majors"] = majors
    if schools:
        reference["schools"] = schools
    return reference


# 仅依赖本地确定性数值规则判断、无需调用大模型的字段集合
_PURE_DETERMINISTIC_FIELDS = frozenset({"age", "expected_salary"})


def recognize_resume(sources, request_model, requirements=(), *, allow_partial: bool = False, resume=None):
    # 跳过空或纯空白来源，避免向模型发送无意义的空字段
    prompt_sources = {
        key: re.sub(r"(?<!\d)\d{1,3}\s*岁", lambda match: "█" * len(match[0]), value[:16000])
        for key, value in sources.items()
        if isinstance(value, str) and value.strip()
    }
    # 模型只提取院校原文，名单归属由本地规则核定；年龄与期望薪资走本地确定性数值比对。
    requirements = [rule for rule in requirements if rule.field not in {"school", "age", "expected_salary"} and not (
        rule.field in {"job_related_requirement", "job_related_preference"} and "双一流" in str(rule.value)
    )]
    need_duration = any(is_duration_field(rule.field) for rule in requirements)
    work_periods = index_work_periods(prompt_sources) if need_duration else []
    try:
        payload = {"resume": dict(prompt_sources),
                   "requirements": [{"id": index, **asdict(rule)} for index, rule in enumerate(requirements)]}
        if catalog_reference := _catalog_reference(prompt_sources):
            payload["catalog_reference"] = catalog_reference
        if need_duration:
            # 日期和来源由本地编号，模型只返回相关性与对应职责的原文。
            payload["work_periods"] = [
                {"period_id": index, "source": span.source, "date": prompt_sources[span.source][span.start:span.end],
                 "header": prompt_sources[span.source][span.left:min(span.right, span.left + 120)]}
                for index, span in enumerate(work_periods)
            ]
        # 仅在智能矩阵权重模式下允许大模型返回 PARTIAL 部分满足状态
        if allow_partial:
            payload["allow_partial"] = True
        result = json.loads(_strip_json_fence(request_model(payload)))
        education, work = result["education"], result["work"]
        if not isinstance(education, list) or not isinstance(work, list) or len(education) + len(work) > 100:
            raise ValueError("invalid resume recognition")
    except (OSError, ValueError, TypeError, RuntimeError, KeyError):
        return [], [], {}, "failed"

    from boss_agent.rule_engine import (
        Finding, _read_model_finding, extract_resume_evidence, locate_quote_in_text, verified_work_duration,
    )

    def source_fragments(source, start, end):
        # 等长掩码不改变偏移。只保留能逐字回查的连续片段，避免把隐藏的年龄写回证据。
        text = prompt_sources[source][start:end]
        if text == sources[source][start:end] and re.search(r"\w", text):
            yield text, start
            return
        for part in re.finditer(r"[^█]+", text):
            offset = start + part.start()
            if re.search(r"\w", part[0]) and sources[source][offset:start + part.end()] == part[0]:
                yield part[0], offset

    def quote_anchor(item):
        if not isinstance(item, dict):
            return None
        source, quote = item.get("source"), item.get("quote")
        if not isinstance(source, str) or not isinstance(quote, str) or not quote.strip():
            return None
        text = prompt_sources.get(source, "")
        located = locate_quote_in_text(text, quote)
        if located is None:
            return None
        start, end = located
        if end - start > 900:
            return None
        # 同一条经历只接受连续引文，不能把掩码两侧的不同经历拼成一条。
        fragments = list(source_fragments(source, start, end))
        if len(fragments) > 1 and isinstance(item.get("fields"), dict):
            fragments = [(part, offset) for part, offset in fragments
                         if any(isinstance(raw, str) and raw in part for raw in item["fields"].values())]
        if len(fragments) != 1:
            return None
        return source, *fragments[0]

    observations, records = [], []
    for item in education:
        anchor = quote_anchor(item)
        if not anchor or not isinstance(item.get("fields"), dict):
            continue
        source, quote, start = anchor
        # 过滤落在社团/项目/工作等非教育章节的条目，并截断跨入非教育章节的尾部文本
        section = section_at_offset(sources[source], start)
        if section in NON_EDUCATION_SECTIONS:
            # 即使 OCR 漏掉“教育经历”标题，位于在校/社团子区后的正规“校名+学历”教育头仍允许放行
            school_raw = item["fields"].get("school")
            level_raw = item["fields"].get("education_level")
            is_valid_edu_header = (
                section in {"activities", "awards"}
                and isinstance(school_raw, str) and school_raw in quote
                and isinstance(level_raw, str) and level_raw in quote
                and validate_value("education_level", level_raw) is not None
                and (validate_value("school", school_raw) is not None or describe_school(school_raw)["name"] is not None)
                and school_in_text(school_raw, sources[source], start, start + len(quote))
            )
            if not is_valid_edu_header:
                continue
        quote = trim_before_non_education_heading(quote)
        if not quote or SCHOOL_ACTIVITY.search(quote.strip()):
            continue
        values = {field: raw for field, raw in item["fields"].items()
                  if isinstance(raw, str) and raw in quote and (validate_value(field, raw) or
                     field == "major" and re.fullmatch(r"[\w（）()· -]{2,40}", raw)
                     or field == "school" and describe_school(raw)["name"] is not None
                  ) and not (field == "education_mode" and raw == "全日制" and NON_FULL_TIME_PATTERN.search(quote))}
        if "school" in values and not school_in_text(values["school"], sources[source], start, start + len(quote)):
            del values["school"]
        # 单段引文中已有明确学制时，防止模型漏填年份、串抓社团年份或将两个学段的起止年拼在一起。
        ranges = list(EDUCATION_RANGE.finditer(quote))
        if len(ranges) > 1:
            continue
        if ranges:
            range_start, range_end = ranges[0][0][:4], ranges[0][1]
            if "education_level" in values:
                values.update(education_start_year=range_start, graduation_year=range_end)
            else:
                if "education_start_year" in values:
                    values["education_start_year"] = range_start
                if "graduation_year" in values:
                    values["graduation_year"] = range_end
        elif "education_start_year" in values:
            explicit_starts = {
                year for match in _EXPLICIT_START_YEAR.finditer(quote)
                for year in match.groups() if year
            }
            if values["education_start_year"] not in explicit_starts:
                del values["education_start_year"]
        if "专升本" in quote and values.get("education_level") == "本科":
            values["education_level"] = "专升本"
        for field, value in values.items():
            observations.append(ResumeObservation(field, value, source, quote, start, start+len(quote),
                                                 "ai_verified_text", record_id=f"{source}:{start}",
                                                 record_school=values.get("school")))
    for item in work:
        anchor = quote_anchor(item)
        if not anchor or item.get("hr") not in ("yes", "no", "unclear"):
            continue
        source, quote, start = anchor
        periods = list(PERIOD.finditer(quote))
        begin = end = None
        if len(periods) == 1:
            period = periods[0]
            begin, end = period[1], (period[2] or period[4]).lower()
        related = {"yes": True, "no": False, "unclear": None}[item["hr"]]
        # Missing/ambiguous dates remain visible and make the duration unbounded.
        records.append(WorkRecord(ResumeObservation("work_period", quote, source, quote, start, start+len(quote),
                                                    "ai_verified_text"), begin, end, (), "work_unspecified", related))

    decisions = {}
    provided = {key: (key, 0, text) for key, text in prompt_sources.items()}
    responses = result.get("decisions")
    for index, rule in enumerate(requirements):
        entries = [item for item in responses if isinstance(item, dict) and type(item.get("id")) is int and item["id"] == index
                   ] if isinstance(responses, list) else []
        if len(entries) != 1:
            reason = "模型漏回这条条件" if not entries else "模型为同一条件返回多条判定"
            decisions[requirement_key(rule)] = Finding(rule.field, rule.value, "UNKNOWN", reason, method="llm")
            continue
        item = entries[0]
        if is_duration_field(rule.field):
            # 年限独立于模型汇总结论，即使汇总引文定位失败也可用逐段证据复算。
            if resume is None:
                resume = extract_resume_evidence(sources)
            matched = verify_work_periods(prompt_sources, work_periods, item.get("periods"))
            # 未标日期的任职可能补足年限，只能用已核实月份证明下限。
            incomplete = (any(len(text) > 16000 for text in sources.values())
                          or any(not record.start or not record.end for record in [*resume.work_records, *records]))
            decisions[requirement_key(rule)] = verified_work_duration(rule, resume, matched, incomplete=incomplete)
            continue
        try:
            status, refs = _read_model_finding(json.dumps({"status": item.get("status"), "evidence": item.get("evidence")}), provided)
            evidence = []
            for ref in refs:
                fragments = list(source_fragments(ref.source, ref.start, ref.end))
                if not fragments:
                    continue
                evidence.extend(replace(ref, quote=quote, start=start, end=start + len(quote))
                                for quote, start in fragments)
            if refs and not evidence:
                raise ValueError("unverifiable_model_evidence")
        except (ValueError, TypeError, KeyError) as error:
            reason = {
                "unknown_model_evidence_source": "模型返回的证据来源与本次简历来源不一致",
                "unverifiable_model_evidence": "模型引用的文字未能在对应的简历原文中定位",
                "missing_model_evidence": "模型给出了结论，但没有引用简历原文",
            }.get(str(error), "模型返回的判定或证据格式无效")
            decisions[requirement_key(rule)] = Finding(rule.field, rule.value, "UNKNOWN", reason, method="llm")
            continue
        detail = item.get("reason")
        reason = detail.strip()[:250] if isinstance(detail, str) and detail.strip() else (
            "AI 引用简历原文判定" if status != "UNKNOWN" else "简历证据不足，AI 未能判定")
        short_reason = _clean_short_reason(item.get("short_reason"), rule, status)
        decisions[requirement_key(rule)] = Finding(
            rule.field, rule.value, status, reason, evidence, method="llm", short_reason=short_reason
        )
    return list(dict.fromkeys(observations)), list(dict.fromkeys(records)), decisions, "completed"


def with_recognized_resume(resume, candidate_id, request_model, requirements=(), *, allow_partial: bool = False):
    from boss_agent.rule_engine import extract_resume_evidence

    observations, work, decisions, status = recognize_resume(
        resume.sources, request_model, requirements, allow_partial=allow_partial, resume=resume
    )
    # Reuse the existing source-bound fact conversion and discard heuristic education and HR claims.
    converted = extract_resume_evidence(resume.sources, as_of=resume.as_of, candidate_id=candidate_id,
                                        capture_status=resume.capture_status, education_observations=observations)
    facts = {field: values for field, values in resume.facts.items()
             if field not in EDUCATION_FIELDS | {"school", "hr_experience_months", "graduate_status"}}
    facts.update({field: values for field, values in converted.facts.items() if field in EDUCATION_FIELDS | {"school"}})
    other = [item for item in resume.observations if item.field not in EDUCATION_FIELDS | {"school", "graduate_status"}]
    return replace(resume, facts=facts, observations=tuple(other+observations), work_records=work), decisions, status


def _dedupe_requirements(requirements):
    # 按条件键去重并保留原始顺序，避免重复让大模型评估同一叶子条件
    seen = set()
    ordered = []
    for rule in requirements:
        key = requirement_key(rule)
        if key not in seen:
            seen.add(key)
            ordered.append(rule)
    return ordered


def _deterministic_short_circuit(resume, task, extra_requirements=()) -> bool:
    """用本地确定性规则提前判断是否无需调用大模型（纯确定性任务或核心已确定淘汰）。"""
    from boss_agent.recommendation import _condition_must_pass, _condition_weight
    from boss_agent.rule_engine import evaluate_condition
    from boss_agent.task_schema import iter_criteria

    all_reqs = [
        *(leaf for condition in task.hard_filters for leaf in iter_criteria(condition)),
        *(leaf for condition in task.soft_preferences for leaf in iter_criteria(condition)),
        *extra_requirements,
    ]
    if all_reqs and all(rule.field in _PURE_DETERMINISTIC_FIELDS for rule in all_reqs):
        return True
    if not task.hard_filters:
        return False

    failed_indices: set[int] = set()
    for index, rule in enumerate(task.hard_filters):
        leaves = list(iter_criteria(rule))
        if leaves and all(leaf.field in _PURE_DETERMINISTIC_FIELDS for leaf in leaves):
            if evaluate_condition(rule, resume).status == "FAIL":
                failed_indices.add(index)
    if not failed_indices:
        return False

    mode = getattr(task, "decision_mode", "strict_all")
    if mode in ("strict_all", "strict_core"):
        return True
    if mode == "matrix":
        if any(_condition_must_pass(task.hard_filters[idx]) for idx in failed_indices):
            return True
        weighted_core = [
            (0.0 if idx in failed_indices else 1.0, _condition_weight(rule))
            for idx, rule in enumerate(task.hard_filters)
            if not _condition_must_pass(rule)
        ]
        core_total_weight = sum(weight for _, weight in weighted_core)
        if core_total_weight <= 0:
            return False
        core_max_ratio = sum(score * weight for score, weight in weighted_core) / core_total_weight
        return core_max_ratio < getattr(task, "min_core_percent", 70) / 100.0
    if mode == "weighted":
        max_core_pass = len(task.hard_filters) - len(failed_indices)
        return max_core_pass * 100 < getattr(task, "min_core_percent", 100) * len(task.hard_filters)
    return False


def with_recognized_resume_for_task(resume, candidate_id, request_model, task, extra_requirements=()):
    """按任务模式执行 AI 简历识别；纯确定性或确定淘汰时短路跳过大模型，matrix 模式下核心熔断跳过加分项。"""
    from boss_agent.recommendation import _condition_must_pass, _condition_weight, _status_score
    from boss_agent.rule_engine import evaluate_condition, scope_education_evidence
    from boss_agent.task_schema import iter_criteria

    if _deterministic_short_circuit(resume, task, extra_requirements):
        return resume, {}, "completed"

    core_reqs = _dedupe_requirements(rule for condition in task.hard_filters for rule in iter_criteria(condition))
    core_keys = {requirement_key(rule) for rule in core_reqs}
    bonus_reqs = _dedupe_requirements(
        rule for rule in (
            *(leaf for condition in task.soft_preferences for leaf in iter_criteria(condition)),
            *extra_requirements,
        )
        if requirement_key(rule) not in core_keys
    )

    # 非 matrix 模式或无独立加分项时，保持单次模型调用；仅 matrix 模式允许 PARTIAL
    is_matrix = getattr(task, "decision_mode", "strict_all") == "matrix"
    if not is_matrix or not task.hard_filters or not bonus_reqs:
        return with_recognized_resume(resume, candidate_id, request_model, [*core_reqs, *bonus_reqs],
                                      allow_partial=is_matrix)

    # 阶段 1：先识别核心条件，若模型失败直接返回
    updated_resume, core_findings, core_status = with_recognized_resume(
        resume, candidate_id, request_model, core_reqs, allow_partial=True
    )
    if core_status != "completed":
        return updated_resume, core_findings, core_status

    # 先校验必选红线是否失败，再按非必选核心权重计算最大可能满足率，确定熔断时跳过加分项调用
    scoped = scope_education_evidence(updated_resume, task.hard_filters, model_findings=core_findings)
    evaluated_core = [evaluate_condition(rule, scoped, model_findings=core_findings) for rule in task.hard_filters]
    must_failed = any(
        finding.status in ("FAIL", "PARTIAL")
        for rule, finding in zip(task.hard_filters, evaluated_core)
        if _condition_must_pass(rule)
    )
    if must_failed:
        return updated_resume, core_findings, core_status
    weighted_core = [
        (finding.status, _condition_weight(rule))
        for rule, finding in zip(task.hard_filters, evaluated_core)
        if not _condition_must_pass(rule)
    ]
    core_total_weight = sum(weight for _, weight in weighted_core)
    core_max_ratio = (
        sum(weight * (1.0 if status == "UNKNOWN" else _status_score(status)) for status, weight in weighted_core)
        / core_total_weight
        if core_total_weight > 0 else 1.0
    )
    if core_max_ratio < getattr(task, "min_core_percent", 70) / 100.0:
        return updated_resume, core_findings, core_status

    # 阶段 2：核心未熔断，再请求大模型评估加分项并合并判定结果
    _, _, bonus_findings, bonus_status = recognize_resume(
        updated_resume.sources, request_model, bonus_reqs, allow_partial=True, resume=updated_resume
    )
    if bonus_status != "completed":
        return updated_resume, core_findings, bonus_status
    return updated_resume, {**core_findings, **bonus_findings}, "completed"


if __name__ == "__main__":
    from unittest.mock import Mock
    from boss_agent.rule_engine import evaluate_condition, extract_resume_evidence
    from boss_agent.task_parser import parse_recruitment_task

    task = parse_recruitment_task("岗位：测试，全日制本科")
    sample = extract_resume_evidence({"ocr": "22岁 | 示例大学 本科 2022-2026"})
    ref = {"source": "ocr", "quote": "███ | 示例大学 本科 2022-2026"}
    model = Mock(return_value=json.dumps({"education": [{**ref, "fields": {"education_level": "本科"}}],
                                         "work": [], "decisions": [{"id": 0, "status": "PASS", "evidence": [ref]}]}))
    resume, results, status = with_recognized_resume_for_task(sample, "sample", model, task)
    print(status, model.call_args.args[0]["resume"], evaluate_condition(task.hard_filters[0], resume, model_findings=results))

    task = parse_recruitment_task("岗位：客服，3年以上客服经验")
    sample = extract_resume_evidence({"dom": "工作经历\n甲公司 客服专员 2021.01-2023.12"})
    model.return_value = json.dumps({"education": [], "work": [], "decisions": [
        {"id": 0, "periods": [{"period_id": 0, "related": "yes", "quotes": ["客服专员"]}]}
    ]})
    resume, results, status = with_recognized_resume_for_task(sample, "sample", model, task)
    print(status, model.call_args.args[0]["work_periods"], results)

    task = parse_recruitment_task("岗位：测试，双一流院校")
    sample = extract_resume_evidence({"dom": "南科大 本科"})
    model.return_value = json.dumps({"education": [{"source": "dom", "quote": "南科大 本科",
                                    "fields": {"school": "南科大", "education_level": "本科"}}], "work": []})
    resume, results, status = with_recognized_resume_for_task(sample, "sample", model, task)
    print("模型判定项", model.call_args.args[0]["requirements"], evaluate_condition(task.hard_filters[0], resume).reason)
