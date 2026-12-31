"""Run a structured recommendation preview via the existing Chrome client."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, fields, replace
from datetime import date
from hashlib import sha256
from uuid import uuid4
import inspect
import json
import os
import random
import re
import time

from boss_agent.candidate_adapter import adapt_recommend_candidate, stable_candidate_id
from boss_agent.candidate_evidence import VERSION as EVIDENCE_VERSION, evidence_report
from boss_agent.chrome_debug import ChromeDebugClient
from boss_agent.job_profile import JobProfile, load_condition
from boss_agent.recommendation import _scoring_dimensions, prepare_recruitment_preview, rank_recruitment_preview
from boss_agent.rule_engine import SemanticJudge, education_modes_by_record
from boss_agent.resume_model import with_recognized_resume, with_recognized_resume_for_task
from boss_agent.task_parser import DEGREES
from boss_agent.task_planner import plan_recruitment_task
from boss_agent.task_schema import LOCAL_CITY_FILTER, ConditionGroup, Criterion, RecruitmentTask, iter_criteria, validate_boss_page_filters
from boss_agent.task_validator import SENSITIVE
from boss_agent.shadow_rule_engine import LEGACY_VERSION, VERSION as SHADOW_VERSION, evaluate_shadow


def load_preview_task(payload: object) -> RecruitmentTask:
    if type(payload) is not dict:
        raise ValueError("invalid_recruitment_task")
    data = dict(payload.get("task", payload)) if type(payload.get("task", payload)) is dict else {}
    required = {"job", "hard_filters", "soft_preferences", "max_checks", "target_success_count", "action"}
    if not required <= data.keys() or data.keys() - {field.name for field in fields(RecruitmentTask)}:
        raise ValueError("invalid_recruitment_task")
    for field in ("hard_filters", "soft_preferences"):
        if type(data[field]) is not list:
            raise ValueError("invalid_conditions")
        data[field] = [load_condition(item) for item in data[field]]
    for field in ("ambiguous_fields", "unsupported_conditions"):
        value = data.get(field, [])
        if type(value) is not list or any(type(item) is not str for item in value):
            raise ValueError(f"invalid_{field}")
    if data["job"] is not None and (type(data["job"]) is not str or not data["job"].strip()):
        raise ValueError("invalid_job")
    if data["action"] not in ("screen", "greet"):
        raise ValueError("invalid_action")
    reference = data.get("reference_conditions", [])
    if type(reference) is not list or any(type(item) is not str or not item.strip() for item in reference):
        raise ValueError("invalid_reference_conditions")
    # 允许 strict_all / strict_core / weighted / matrix 四种判定模式
    if data.get("decision_mode", "strict_all") not in ("strict_all", "strict_core", "weighted", "matrix"):
        raise ValueError("invalid_decision_mode")
    # 校验核心最低占比、加分最少条数与矩阵强加分占比阈值
    for field, low, high, default in (
        ("min_core_percent", 0, 100, 0),
        ("min_bonus_count", 0, 50, 0),
        ("min_bonus_percent", 0, 100, 40),
    ):
        value = data.get(field, default)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"invalid_{field}")
    for field in ("max_checks", "target_success_count"):
        value = data[field]
        if value is not None and (type(value) is not int or value < 1):
            raise ValueError(f"invalid_{field}")
    for field in ("approval_required", "dry_run", "contact_limit_only"):
        if field in data and type(data[field]) is not bool:
            raise ValueError(f"invalid_{field}")
    if data.get("contact_limit_only") and data["action"] != "greet":
        raise ValueError("contact_limit_requires_greet")
    if data.get("platform", "boss_zhipin") != "boss_zhipin" or data.get("entry_page", "recommend") != "recommend":
        raise ValueError("unsupported_recruitment_platform_or_page")
    validate_boss_page_filters(data.get("boss_page_filters", {}))
    return RecruitmentTask(**{**data, "approval_required": True, "dry_run": True})


def _page_filters(task: RecruitmentTask) -> dict[str, str]:
    """Only translate mandatory, exact degrees the existing UI can represent."""
    pending = list(task.hard_filters)
    degrees = set()
    labels = {value: label for label, value in DEGREES.items() if label in {"大专", "本科", "硕士", "博士"}}
    while pending:
        condition = pending.pop()
        if isinstance(condition, ConditionGroup) and condition.operator == "AND":
            pending.extend(condition.conditions)
        if isinstance(condition, Criterion) and condition.field == "education_level" and condition.operator == "equals":
            degree = labels.get(condition.value) if isinstance(condition.value, str) else None
            if degree:
                degrees.add(degree)
    filters = dict(validate_boss_page_filters(task.boss_page_filters))
    if len(degrees) == 1:
        filters["学历"] = next(iter(degrees))
    return filters


def _detail_closed(client: ChromeDebugClient, url_contains: str) -> bool:
    result = client.close_recommend_detail(url_contains)
    return bool(result.get("closed") and result.get("verifiedClosed") is not False
                and not (result.get("after") or {}).get("detailOpen"))


@dataclass
class CaptureBatch:
    greetings: list[dict] = field(default_factory=list)
    observed: list[dict] = field(default_factory=list)
    failed: list[dict] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    # 记录本轮滑过并见到的全部候选人 ID（含已读跳过），用于判断列表是否仍在加载新卡片
    encountered: set[str] = field(default_factory=set)
    previous_fingerprints: dict[str, str] = field(default_factory=dict)
    duplicates: int = 0
    skipped_viewed: int = 0
    consecutive_failures: int = 0
    scrolls: int = 0
    stop_reason: str | None = None

    @property
    def checked(self) -> int:
        return len(self.observed) + len(self.failed)


def _record_capture_failure(
    client: ChromeDebugClient,
    batch: CaptureBatch,
    failed_row: dict,
    url_contains: str,
    max_consecutive_failures: int,
) -> None:
    batch.failed.append(failed_row)
    batch.consecutive_failures += 1
    # 连续失败达到阈值时立即复查风控与登录态，避免单屏内继续刷出批量失败
    if max_consecutive_failures > 0 and batch.consecutive_failures >= max_consecutive_failures:
        if client.has_recommend_challenge(url_contains):
            batch.stop_reason = "page_challenge_detected"
        elif not client.has_recommend_session(url_contains):
            batch.stop_reason = "session_expired"
        else:
            batch.stop_reason = "consecutive_capture_failures"


def _emit_progress(
    on_progress,
    batch: CaptureBatch,
    candidate_id: str | None,
    *,
    stage: str | None = None,
    current: int | None = None,
) -> None:
    if on_progress is None:
        return
    # 兼容只接受 (batch, candidate_id) 两个位置参数的旧回调
    params = inspect.signature(on_progress).parameters
    accepts_stage = "stage" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_stage:
        on_progress(batch, candidate_id, stage=stage, current=current)
    else:
        on_progress(batch, candidate_id)


def _collect_current_view(client: ChromeDebugClient, batch: CaptureBatch, budget: int,
                          url_contains: str, job_id: str | None, delay: float, on_progress=None, on_candidate=None,
                          max_consecutive_failures: int = 3) -> None:
    payload = client.capture_recommend_candidates(max_count=max(budget * 3, 60), url_contains=url_contains)
    # 整屏存在候选人区卡片却完全提取不到 data-geekid，说明页面可能改版或异常，提前中止而非静默漏人
    if payload.get("identityUnavailable") is True:
        batch.stop_reason = "recommend_card_identity_unavailable"
        return
    # 记录上一个候选人是否已确认关闭弹窗，避免相邻候选人重复做关窗校验
    detail_verified_closed = False
    for card in payload.get("candidates", []):
        if batch.checked >= budget:
            break
        candidate_id = stable_candidate_id(card)
        if candidate_id is None:
            _record_capture_failure(
                client,
                batch,
                {"candidate_id": None, "capture_status": "failed", "reason": "candidate_id_required"},
                url_contains,
                max_consecutive_failures,
            )
            if batch.stop_reason:
                break
            continue
        if candidate_id in batch.encountered:
            batch.duplicates += 1
            continue
        batch.encountered.add(candidate_id)
        # 跳过 BOSS 页面已标记为已查看的简历，不点开也不消耗检查预算
        if card.get("viewed") is True:
            batch.skipped_viewed += 1
            continue
        batch.seen.add(candidate_id)
        current_index = batch.checked + 1
        _emit_progress(on_progress, batch, candidate_id, stage="opening", current=current_index)
        detail_reason: str | None = None
        detail_opened_at: float | None = None
        greetings_before = len(batch.greetings)
        try:
            if not detail_verified_closed:
                if not _detail_closed(client, url_contains):
                    batch.failed.append({"candidate_id": candidate_id, "capture_status": "failed", "reason": "prior_detail_not_closed"})
                    batch.stop_reason = "prior_detail_not_closed"
                    break
                detail_verified_closed = True
            opened = client.open_recommend_candidate(candidate_id, url_contains=url_contains, strict_identity=True)
            # 通用弹层可能先于简历出现。只对没有详情容器的情况重试同一 ID 一次。
            if (opened.get("bindingReason") == "detail_not_open" and opened.get("opened") is True
                    and opened.get("candidateId") == candidate_id and not opened.get("bindingToken")):
                if client.has_recommend_challenge(url_contains):
                    batch.stop_reason = "page_challenge_detected"
                    break
                if not client.has_recommend_session(url_contains):
                    batch.stop_reason = "session_expired"
                    break
                if not _detail_closed(client, url_contains):
                    batch.stop_reason = "detail_cleanup_unverified"
                    break
                _emit_progress(on_progress, batch, candidate_id, stage="opening", current=current_index)
                opened = client.open_recommend_candidate(candidate_id, url_contains=url_contains, strict_identity=True)
            if opened.get("opened") is not True or opened.get("candidateId") != candidate_id:
                detail = {}
                raw_reason = opened.get("reason") if opened.get("opened") is not True else "opened_candidate_id_mismatch"
                if isinstance(raw_reason, str) and re.fullmatch(r"[a-z0-9_]{1,64}", raw_reason):
                    detail_reason = raw_reason
            else:
                detail_verified_closed = False
                detail_opened_at = time.monotonic()
                _emit_progress(on_progress, batch, candidate_id, stage="reading", current=current_index)
                capture_kwargs = {}
                if on_progress is not None:
                    params = inspect.signature(client.capture_candidate_resume).parameters
                    if "on_heartbeat" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                        capture_kwargs["on_heartbeat"] = lambda cid=candidate_id, idx=current_index: _emit_progress(
                            on_progress, batch, cid, stage="reading", current=idx,
                        )
                detail = client.capture_candidate_resume(
                    url_contains, expected_candidate_id=candidate_id, **capture_kwargs,
                )
                if detail.get("captureStatus") != "ready":
                    raw_reason = detail.get("captureReason") or detail.get("captureStatus") or opened.get("bindingReason")
                    if raw_reason == "binding_missing" and opened.get("bindingReason"):
                        raw_reason = opened["bindingReason"]
                    if isinstance(raw_reason, str) and re.fullmatch(r"[a-z0-9_]{1,64}", raw_reason):
                        detail_reason = raw_reason
            standard = adapt_recommend_candidate(card, opened, detail, job_id=job_id)
            fingerprints = {
                key: sha256(text.strip().encode()).hexdigest()
                for key, value in (("dom", "fullDomText"), ("ocr", "ocrText"))
                if isinstance(text := detail.get(value), str) and text.strip()
            }
            shared_sources = [source for source in fingerprints if source in batch.previous_fingerprints]
            # 纯 Canvas 简历外层 DOM 模板文案可能相同，存在 OCR 时以 OCR 指纹为准避免误判串人
            if "ocr" in shared_sources:
                stale = batch.previous_fingerprints["ocr"] == fingerprints["ocr"]
            else:
                stale = bool(shared_sources) and all(
                    batch.previous_fingerprints[source] == fingerprints[source]
                    for source in shared_sources
                )
            batch.previous_fingerprints = fingerprints
            if stale:
                raise ValueError("repeated_detail_content_identity_unverified")
            batch.observed.append(standard.to_ranking_input())
            batch.consecutive_failures = 0
        except ValueError as exc:
            # Adapter errors are short identifiers; transport details never enter a report.
            reason = str(exc)
            if reason not in {
                "card_open_failed_or_identity_mismatch", "detail_identity_mismatch_or_unverified",
                "detail_not_ready", "resume_evidence_missing", "repeated_detail_content_identity_unverified",
                "detail_missing", "detail_changed_during_ocr",
            }:
                reason = "candidate_capture_error"
            failed_row = {"candidate_id": candidate_id, "capture_status": "failed", "reason": reason}
            if detail_reason:
                failed_row["detail_reason"] = detail_reason
            _record_capture_failure(client, batch, failed_row, url_contains, max_consecutive_failures)
        except Exception as exc:
            # 任务取消/看门狗中断异常直接向上抛出，不能被单人采集兜底吞掉
            if exc.__class__.__name__ == "RunCancelled":
                raise
            failed_row = {"candidate_id": candidate_id, "capture_status": "failed", "reason": "candidate_capture_error"}
            if detail_reason:
                failed_row["detail_reason"] = detail_reason
            _record_capture_failure(client, batch, failed_row, url_contains, max_consecutive_failures)
        else:
            if on_candidate is not None:
                on_candidate(batch, batch.observed[-1])
        _emit_progress(on_progress, batch, candidate_id, stage="waiting", current=None)
        if batch.stop_reason:
            break
        # 单份详情最低驻留护栏：避免短简历或短路淘汰秒开秒关触发风控
        if detail_opened_at is not None and len(batch.greetings) == greetings_before:
            target_dwell = _min_detail_dwell(client)
            remaining = target_dwell - (time.monotonic() - detail_opened_at)
            if remaining > 0:
                time.sleep(remaining)
        # 候选人判定完成后立即关闭简历弹窗，回到列表页再做间隔等待
        if not _detail_closed(client, url_contains):
            batch.stop_reason = "detail_cleanup_unverified"
            break
        detail_verified_closed = True
        wait = delay if delay > 0 else _human_delay(client)
        if wait:
            time.sleep(wait)


def _collect(client: ChromeDebugClient, budget: int, url_contains: str, job_title: str,
             job_id: str | None, delay: float, max_scrolls: int | None, no_new_limit: int,
             on_progress=None, on_candidate=None) -> CaptureBatch:
    batch = CaptureBatch()
    consecutive_empty = 0
    # 每次筛选都先把推荐列表滚回顶部，避免复用浏览器标签时从上次滚动位置继续，
    # 导致第二次筛选「从筛过的人继续」或重复联系已处理过的候选人。
    try:
        client.advance_recommend_viewport(url_contains, to_top=True)
    except Exception:
        pass
    while True:
        try:
            if not client.has_recommend_session(url_contains):
                batch.stop_reason = "session_expired"
                break
            if client.has_recommend_challenge(url_contains):
                batch.stop_reason = "page_challenge_detected"
                break
            if not client.verify_recommend_job_context(job_title, job_id, url_contains):
                batch.stop_reason = "job_context_changed"
                break
            before = len(batch.encountered)
            _collect_current_view(client, batch, budget, url_contains, job_id, delay,
                                  on_progress=on_progress, on_candidate=on_candidate)
            # 按是否滑出未见过的新卡片 ID 判断停滞，避免连续滑过已读区时误报无新候选人
            consecutive_empty = consecutive_empty + 1 if len(batch.encountered) == before else 0
            if batch.stop_reason:
                break
            scroll_limit_hit = max_scrolls is not None and batch.scrolls >= max_scrolls
            if batch.checked >= budget or scroll_limit_hit or consecutive_empty >= no_new_limit:
                batch.stop_reason = ("check_limit_reached" if batch.checked >= budget else
                                     "no_new_candidates" if consecutive_empty >= no_new_limit else "scroll_limit_reached")
                break
            if not _detail_closed(client, url_contains):
                batch.stop_reason = "prior_detail_not_closed"
                break
            if not client.verify_recommend_job_context(job_title, job_id, url_contains):
                batch.stop_reason = "job_context_changed"
                break
            move = client.advance_recommend_viewport(url_contains)
            if move.get("advanced") is not True:
                batch.stop_reason = str(move.get("reason") or "scroll_unverified")
                break
            batch.scrolls += 1
            if not client.verify_recommend_job_context(job_title, job_id, url_contains):
                batch.stop_reason = "job_context_changed"
                break
            if client.wait_for_recommend_results_stable(url_contains).get("stable") is not True:
                batch.stop_reason = "recommend_results_unstable"
                break
        except Exception as exc:
            if exc.__class__.__name__ == "RunCancelled":
                raise
            batch.stop_reason = "recommend_viewport_capture_error"
            break
        # 每次滑屏后刷新进度心跳并响应手动中断，避免连续滑过大量已读简历时触发无进展超时
        _emit_progress(on_progress, batch, None, stage="scrolling", current=None)
    return batch


def run_recommend_preview(
    client: ChromeDebugClient, task: RecruitmentTask, *,
    profile: JobProfile | None = None, template: str | None = None,
    profile_version: str | None = None, original_request: str | None = None,
    default_max_checks: int = 200, url_contains: str = "/web/chat/recommend",
    operation_delay: float = 0, max_filter_retries: int = 2, judge: SemanticJudge | None = None,
    allow_live_preview: bool = False, max_scrolls: int | None = None, no_new_limit: int = 2, on_prepared=None,
    expected_job_id: str | None = None,
    shadow_evaluation: bool = False,
    include_candidate_profile: bool = False,
    education_model=None,
    resume_model=None,
    progress=None,
    greet_current=None,
    experience_policy=None,
    experience_model=None,
) -> dict:
    if shadow_evaluation and client.mock_dir is None:
        raise ValueError("shadow_evaluation_requires_simulated_browser")
    # An explicitly selected profile adds requirements; conflicts never overwrite the task.
    requested = replace(task, dry_run=True, approval_required=True)
    planned_task, dimensions = prepare_recruitment_preview(requested, profile, template)
    if greet_current is not None and planned_task.action != "greet":
        raise ValueError("incremental_greeting_requires_confirmed_contact_task")
    requirements = [rule for condition in [*planned_task.hard_filters,
                    *(item.condition for item in _scoring_dimensions(planned_task, dimensions))]
                    for rule in iter_criteria(condition)] if resume_model is not None else []

    extra_requirements = [
        rule for item in _scoring_dimensions(planned_task, dimensions) for rule in iter_criteria(item.condition)
    ] if resume_model is not None else []

    def recognize_candidate(candidate):
        # 统一走任务级识别入口，所有模式均享受确定性规则前置短路与条件去重
        return with_recognized_resume_for_task(
            candidate["structured_evidence"], candidate["candidate_id"], resume_model, planned_task, extra_requirements
        )

    def apply_model(candidate):
        resume, findings, status = recognize_candidate(candidate)
        candidate.update(structured_evidence=resume, resume_model_status=status, model_findings=findings)
    if planned_task.job and SENSITIVE.search(planned_task.job):
        raise ValueError("invalid_job")
    budget = planned_task.max_checks or default_max_checks
    if type(budget) is not int or not 1 <= budget <= 500:
        raise ValueError("max_checks_must_be_between_1_and_500")
    if client.mock_dir is None and not allow_live_preview:
        raise ValueError("live_preview_requires_explicit_authorization")
    if not 0 <= operation_delay <= 60 or not 0 <= max_filter_retries <= 5:
        raise ValueError("invalid_browser_preview_limits")
    if (max_scrolls is not None and (type(max_scrolls) is not int or not 0 <= max_scrolls <= 40)
            or type(no_new_limit) is not int or not 1 <= no_new_limit <= 5):
        raise ValueError("invalid_scroll_limits")
    started_on = date.today()
    plan = plan_recruitment_task(planned_task, preview_only=True)
    if dimensions:
        plan["blockers"] = [reason for reason in plan["blockers"] if reason != "criteria_required"]
    if plan["blockers"]:
        raise ValueError(", ".join(plan["blockers"]))
    plan["status"] = "planned"
    filters = _page_filters(planned_task)
    if on_prepared is not None:
        on_prepared(planned_task, plan, filters, budget)
    client.pin_recommend_page(url_contains)
    try:
        client.activate_recommend_page(url_contains)
        stop_reason = None
        batch = CaptureBatch()
        job_diagnostics = {}
        job_id = None
        cleared_filters = []
        filter_checks = {}
        if client.open_recommend_page(url_contains).get("opened") is not True:
            stop_reason = "recommend_page_unavailable"
        elif client.has_recommend_challenge(url_contains):
            stop_reason = "page_challenge_detected"
        elif not _detail_closed(client, url_contains):
            stop_reason = "prior_detail_not_closed"
        elif not client.wait_for_recommend_job_filter_ready(url_contains):
            # 跳转后页面岗位下拉仍未就绪，等待超时则中止而非误判岗位
            if not client.has_recommend_session(url_contains):
                stop_reason = "session_expired"
            elif client.has_recommend_challenge(url_contains):
                stop_reason = "page_challenge_detected"
            else:
                stop_reason = "recommend_job_filter_not_ready"
        else:
            identity = {"expected_job_id": expected_job_id} if expected_job_id is not None else {}
            job = client.switch_recommend_job_filter(planned_task.job, url_contains, exact=True, **identity)
            if (job.get("switched") is not True or job.get("selected") != " ".join(planned_task.job.split())
                    or expected_job_id is not None and job.get("jobId") != expected_job_id):
                stop_reason = "job_selection_unverified"
                # 只记录定位切换失败所需字段，不保存岗位列表或页面内容。
                job_diagnostics = {key: job[key] for key in (
                    "reason", "attempts", "selection_attempts", "elapsed_ms", "trigger_found",
                    "dropdown_opened", "option_count", "selected", "jobId") if key in job}
                job_diagnostics["expected_job_id"] = expected_job_id
                mismatch = expected_job_id is not None and job.get("jobId") != expected_job_id
                job_diagnostics.setdefault("reason", "job_id_mismatch" if mismatch else "job_switch_unverified")
            else:
                job_id = job.get("jobId")
                reset = client.check_recommend_filters(url_contains, {}, reset=True)
                filter_checks["reset"] = reset.get("verified") is True
                if not filter_checks["reset"] or client.has_recommend_filter_tags(url_contains):
                    stop_reason = "existing_page_filters_require_reset"
                else:
                    cleared_filters = [{"key": key, "cleared": True, "selectedBefore": values, "remaining": []}
                                       for key, values in (reset.get("before") or {}).items()]
                panel_filters = filters.copy()
                local_only = panel_filters.pop(LOCAL_CITY_FILTER, None) == "是"
                if panel_filters and stop_reason is None:
                    filter_options = {"confirmed_page_filters": True} if "年龄" in planned_task.boss_page_filters else {}
                    result = client.apply_recommend_filters(
                        job_title="", city="", filters=panel_filters, url_contains=url_contains,
                        operation_delay_seconds=operation_delay, max_filter_retries=max_filter_retries,
                        **filter_options,
                    )
                    if result.get("filterVerificationPassed") is not True or result.get("resultVerificationPassed") is False:
                        stop_reason = "page_filters_unverified"
                if stop_reason is None:
                    filter_checks["city"] = client.sync_recommend_city(url_contains, local_only)
                    if not filter_checks["city"]:
                        stop_reason = "page_filters_unverified"
                if stop_reason is None and client.wait_for_recommend_results_stable(url_contains).get("stable") is not True:
                    stop_reason = "recommend_results_unstable"
                if stop_reason is None:
                    final = client.check_recommend_filters(url_contains, panel_filters)
                    filter_checks["final"] = final.get("verified") is True
                    if filter_checks["final"]:
                        filter_checks["city"] = client.sync_recommend_city(url_contains, local_only, verify_only=True)
                    if not filter_checks["final"] or not filter_checks["city"]:
                        stop_reason = "page_filters_unverified"
                if stop_reason is None:
                    llm_executor: ThreadPoolExecutor | None = None
                    llm_cancelled = False
                    pending_models: dict[str, Any] = {}
                    try:
                        on_progress = None
                        if progress is not None:
                            def on_progress(batch, candidate_id, *, stage=None, current=None, _budget=budget):
                                progress(phase="collect", stage=stage, current=current, checked=batch.checked,
                                         budget=_budget, candidate=candidate_id,
                                         **({"greeted": sum(item["greeted"] for item in batch.greetings)}
                                            if greet_current is not None else {}))

                        if greet_current is not None:
                            def on_candidate(current_batch, candidate):
                                if progress is not None:
                                    progress(phase="ranking", stage="evaluating", current=current_batch.checked,
                                             checked=current_batch.checked, budget=budget,
                                             candidate=candidate["candidate_id"])
                                if resume_model is not None:
                                    apply_model(candidate)
                                # 仅设联系上限时，用完额度仍继续筛选，后续候选人不再发起联系。
                                sent = sum(item["greeted"] for item in current_batch.greetings)
                                if sent >= planned_task.target_success_count:
                                    return
                                preview = rank_recruitment_preview(requested, [candidate], profile=profile,
                                                                   template=template, judge=judge, as_of=started_on,
                                                                   experience_policy=experience_policy,
                                                                   experience_model=experience_model)
                                if not preview["contact_preview"]:
                                    return
                                if progress is not None:
                                    progress(phase="contact", stage="greeting", current=current_batch.checked,
                                             checked=current_batch.checked, budget=budget,
                                             candidate=candidate["candidate_id"])
                                candidate_id = candidate["candidate_id"]
                                try:
                                    event, reason = greet_current(client, candidate_id, planned_task.job, job_id, url_contains)
                                except (OSError, ValueError):
                                    reason = "send_state_unverified"
                                    event = {"candidate_id": candidate_id, "greeted": False, "reason": reason}
                                current_batch.greetings.append(event)
                                current_batch.stop_reason = reason
                                if (not reason and not planned_task.contact_limit_only
                                        and sent + event["greeted"] >= planned_task.target_success_count):
                                    current_batch.stop_reason = "contact_target_reached"
                        elif resume_model is not None:
                            # 纯筛选模式下边采集边后台并发调 LLM，避免采集完毕后再串行等待
                            llm_executor = ThreadPoolExecutor(max_workers=_llm_workers())

                            def on_candidate(_current_batch, candidate):
                                cid = candidate["candidate_id"]
                                pending_models[cid] = llm_executor.submit(recognize_candidate, candidate)
                        else:
                            on_candidate = None

                        try:
                            batch = _collect(client, budget, url_contains, planned_task.job, job_id,
                                             operation_delay, max_scrolls, no_new_limit, on_progress=on_progress,
                                             on_candidate=on_candidate)
                            stop_reason = batch.stop_reason
                        finally:
                            try:
                                if stop_reason not in {"page_challenge_detected", "job_context_changed", "session_expired"}:
                                    if client.has_recommend_challenge(url_contains):
                                        stop_reason = "page_challenge_detected"
                                    elif not _detail_closed(client, url_contains):
                                        stop_reason = "detail_cleanup_unverified"
                            except Exception:
                                stop_reason = "detail_cleanup_failed"

                        if progress is not None:
                            progress(phase="ranking", stage="evaluating", current=None, checked=batch.checked, budget=budget)
                        if resume_model is not None:
                            for candidate in batch.observed:
                                if "model_findings" not in candidate:
                                    # 批量大模型识别期间逐人上报心跳，防止看门狗误判并及时响应取消
                                    cid = candidate.get("candidate_id")
                                    if progress is not None:
                                        progress(phase="ranking", stage="evaluating", current=None,
                                                 checked=batch.checked, budget=budget, candidate=cid)
                                    future = pending_models.pop(cid, None)
                                    if future is not None:
                                        resume, findings, status = future.result()
                                        candidate.update(
                                            structured_evidence=resume,
                                            resume_model_status=status,
                                            model_findings=findings,
                                        )
                                    else:
                                        apply_model(candidate)
                    except BaseException:
                        if llm_executor is not None:
                            llm_cancelled = True
                            llm_executor.shutdown(wait=False, cancel_futures=True)
                        raise
                    finally:
                        if llm_executor is not None and not llm_cancelled:
                            llm_executor.shutdown(wait=True)

        if progress is not None and resume_model is None:
            progress(phase="ranking", stage="evaluating", current=None, checked=batch.checked, budget=budget)
        if resume_model is not None:
            for candidate in batch.observed:
                if "model_findings" not in candidate:
                    if progress is not None:
                        progress(phase="ranking", stage="evaluating", current=None, checked=batch.checked,
                                 budget=budget, candidate=candidate.get("candidate_id"))
                    apply_model(candidate)
        on_rank_progress = (
            (lambda candidate_id: progress(phase="ranking", stage="evaluating", current=None, checked=batch.checked,
                                           budget=budget, candidate=candidate_id))
            if progress is not None else None
        )
        result = rank_recruitment_preview(
            requested, batch.observed, profile=profile, template=template, judge=judge,
            default_max_checks=default_max_checks, as_of=started_on, on_progress=on_rank_progress,
            experience_policy=experience_policy, experience_model=experience_model,
        )
        for rank, row in enumerate(result["ranked_candidates"], 1):
            row["rank"] = rank
        capture_batch_id = uuid4().hex
        observed = {candidate["candidate_id"]: candidate for candidate in batch.observed}
        for key in ("ranked_candidates", "rejected_candidates", "review_candidates"):
            for row in result[key]:
                if progress is not None and education_model is not None:
                    progress(phase="ranking", stage="evaluating", current=None, checked=batch.checked,
                             budget=budget, candidate=row["candidate_id"])
                row["job"] = planned_task.job
                candidate = observed[row["candidate_id"]]
                row["candidate_evidence"] = evidence_report(candidate, capture_batch_id, started_on, task=planned_task,
                                                             education_model=education_model)
                modes = education_modes_by_record(candidate["structured_evidence"],
                                                  Criterion("education_mode", "equals", "full_time", "全日制"))
                for record in row["candidate_evidence"]["education_records"]:
                    mode = modes.get(record["record_id"])
                    if mode:
                        record["full_time_check"] = {"status": mode.status, "reason": mode.reason,
                                                     "inferred": mode.method == "study_duration"}
                if include_candidate_profile:
                    row["candidate_profile"] = {
                        "name": candidate["candidate_name"] or None,
                        "resume_sources": candidate["sources"],
                    }
        result["summary"].update({
            "checked": batch.checked, "capture_failed": len(batch.failed),
            "recommended_contacts": len(result["contact_preview"]),
            "actual_successful_contacts": sum(item["greeted"] for item in batch.greetings),
            "duplicate_cards_skipped": batch.duplicates,
            **({"viewed_cards_skipped": batch.skipped_viewed} if batch.skipped_viewed else {}),
        })
        if shadow_evaluation:
            official_rows = [row for key in ("ranked_candidates", "rejected_candidates", "review_candidates")
                             for row in result[key]]
            comparisons = []
            scoring = _scoring_dimensions(planned_task, dimensions)
            for row in official_rows + batch.failed:
                key = row["candidate_id"]
                legacy = row.get("eligibility_status", "CAPTURE_FAILED")
                evidence = row.get("candidate_evidence") or {
                    "identity_status": "UNVERIFIED", "capture_status": "failed", "issues": [row["reason"]],
                }
                shadow = evaluate_shadow(planned_task, evidence, observed.get(key, {}), scoring)
                comparisons.append({"candidate_id": key, "official_status": legacy, "official_score": row.get("score"),
                                    "official_rank": row.get("rank"), "official_criteria": row.get("hard_filters", []),
                                    "shadow": shadow, "qualification_changed": shadow["compatibility_status"] != legacy})
            result["shadow_evaluation"] = {
                "official_rule_version": LEGACY_VERSION, "shadow_rule_version": SHADOW_VERSION,
                "rows": comparisons, "shadow_ranked_candidate_ids": [
                    row["candidate_id"] for row in sorted(
                        (item for item in comparisons if item["shadow"]["status"] == "PASS"),
                        key=lambda item: (-item["shadow"]["score"], item["candidate_id"]),
                    )
                ],
            }
        return {
            **result, "plan": plan, "job": planned_task.job, "job_id": job_id, "profile_version": profile_version,
            "original_request": original_request, "page_filters": filters, "max_checks": budget,
            "page_filter_checks": filter_checks,
            **({"cleared_page_filters": cleared_filters} if cleared_filters else {}),
            "candidate_evidence_version": EVIDENCE_VERSION, "capture_batch_id": capture_batch_id,
            "capture_failed_candidates": [{**row, "job": planned_task.job, "eligibility_status": "CAPTURE_FAILED",
                                           "candidate_evidence": {"version": EVIDENCE_VERSION,
                                                                  "capture_batch_id": capture_batch_id,
                                                                  "identity_status": "UNVERIFIED",
                                                                  "capture_status": "failed",
                                                                  "issues": [row["reason"]], "evidence": {}}}
                                          for row in batch.failed],
            "stop_reason": stop_reason, "scrolls": batch.scrolls,
            **({"job_filter_diagnostics": job_diagnostics} if job_diagnostics else {}),
            **({"inline_greetings": batch.greetings, "execution_mode": "screen_and_greet"} if greet_current is not None else {}),
            "visited_candidate_ids": sorted(batch.seen),
            "data_source": "simulated_browser" if client.mock_dir is not None else "boss_browser_preview",
        }
    finally:
        client.release_recommend_page()


def profile_fingerprint(data: dict) -> str:
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _llm_workers() -> int:
    try:
        workers = int(os.environ.get("BOSS_AGENT_LLM_WORKERS", "3"))
    except ValueError:
        workers = 3
    return max(1, min(6, workers))


def _min_detail_dwell(client: ChromeDebugClient) -> float:
    """真人节奏：单份简历详情最低驻留 5.5–8.5 秒，防止短简历或短路秒开秒关。"""
    if client.mock_dir is not None:
        return 0.0
    try:
        low = float(os.environ.get("BOSS_AGENT_MIN_DETAIL_DWELL_MIN", "5.5"))
        high = float(os.environ.get("BOSS_AGENT_MIN_DETAIL_DWELL_MAX", "8.5"))
    except ValueError:
        low, high = 5.5, 8.5
    if high <= 0:
        return 0.0
    if high < low:
        low = high
    return random.uniform(low, high)


def _human_delay(client: ChromeDebugClient) -> float:
    """真人节奏：默认列表页候选人之间随机停 1.5–3.0 秒，消除固定周期特征。"""
    if client.mock_dir is not None:
        return 0
    try:
        low = float(os.environ.get("BOSS_AGENT_CANDIDATE_DELAY_MIN", "1.5"))
        high = float(os.environ.get("BOSS_AGENT_CANDIDATE_DELAY_MAX", "3.0"))
    except ValueError:
        low, high = 1.5, 3.0
    if high <= 0:
        return 0
    if high < low:
        low = high
    return random.uniform(low, high)


if __name__ == "__main__":
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from unittest.mock import Mock
    from boss_agent.task_parser import parse_recruitment_task

    with TemporaryDirectory() as directory:
        fixtures = Path(directory)
        cards = [{"candidateId": str(i)} for i in range(12)]
        records = {str(i): {"detailCandidateId": str(i), "detailOpen": True, "captureStatus": "ready",
                            "fullDomText": f"样本{i}\n教育经历\n示例大学 本科 2022-2026"} for i in range(12)}
        (fixtures / "recommend_candidates.json").write_text(json.dumps({"candidates": cards}), encoding="utf-8")
        (fixtures / "candidate_resumes.json").write_text(json.dumps(records), encoding="utf-8")
        client = ChromeDebugClient("mock://test", fixtures)
        task = parse_recruitment_task("岗位：测试，全日制本科，检查12份简历，最多联系12人")
        send = Mock(side_effect=lambda client, key, *args: ({"candidate_id": key, "greeted": True}, None))
        result = run_recommend_preview(client, task, greet_current=send)
        print(result["summary"], result["stop_reason"], send.call_count)
        client.switch_recommend_job_filter = Mock(return_value={"switched": False, "reason": "dropdown_open_failed"})
        result = run_recommend_preview(client, task, expected_job_id="demo")
        print("未采集", result["summary"]["checked"], result["job_filter_diagnostics"])
