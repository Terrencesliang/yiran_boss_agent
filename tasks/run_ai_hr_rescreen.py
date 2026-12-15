"""Run the authorized AI/HR recommendation screening with saved progress."""

import json
import re
import time
from pathlib import Path

from boss_agent.chrome_debug import ChromeDebugClient
from boss_agent.chrome_debug import build_recommend_detail_greet_state_expression_v2
from boss_agent.cli import _write_recommend_detail_report
from boss_agent.job_agent import load_local_llm_env
from boss_agent.resume_agent import analyze_resume_against_criteria


from boss_agent.contact_policy import LIVE_CONTACT_DISABLED


# This historical per-job workflow bypasses the general recommendation CLI.
raise SystemExit(LIVE_CONTACT_DISABLED)

load_local_llm_env(override=True)
config = json.loads(Path("tasks/recommend_ai_hr_20261119.json").read_text(encoding="utf-8"))
criteria = config["criteria"] + (
    "\n全日制初筛依据可包括普通高校连续四年本科、应届生身份和校内经历的相互印证，"
    "不能只因未逐字写全日制就排除。若据此推断，必须在risks中说明学历性质待核验；"
    "明确为非全日制、函授、自考或继续教育则不符合。人力资源经验与总工作年限分开计算。"
)
client = ChromeDebugClient("http://127.0.0.1:9444")
url_contains = "/web/chat/recommend"
progress_path = Path("reports/recommend_ai_hr_20261119_rescreen.json")
report_path = Path("reports/recommend_ai_hr_20261119_rescreen.csv")
processed = []
seen = set()
greeted_count = 0
stop_reason = ""
if progress_path.exists():
    previous = json.loads(progress_path.read_text(encoding="utf-8"))
    processed = previous.get("processed", [])
    seen = {row["name"] for row in processed}
    greeted_count = sum(bool(row.get("greeted")) for row in processed)


def emit(event, **fields):
    print(json.dumps({"event": event, **fields}, ensure_ascii=False), flush=True)


def evaluate(expression):
    page = next(
        page for page in client.list_pages()
        if page.get("type") == "page" and "zhipin.com" in page.get("url", "")
    )
    return client._evaluate_json(page["webSocketDebuggerUrl"], expression, timeout=15)


def save():
    result = {
        "jobTitle": config["jobTitle"],
        "criteria": criteria,
        "checkedCount": len(processed),
        "greetedCount": greeted_count,
        "stopReason": stop_reason,
        "processed": processed,
    }
    progress_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def detail_greet_state():
    return evaluate("""(() => {
      const doc = document.querySelector('iframe[src*="/web/frame/recommend"]').contentDocument;
      const root = doc.querySelector('.resumeGreet');
      const status = root?.innerText?.trim() || '';
      return JSON.stringify({detailOpen:Boolean(root), status,
        greeted:status === '继续沟通' || status === '已打招呼'});
    })()""")


def greet_detail():
    result = evaluate("""(() => {
      const doc = document.querySelector('iframe[src*="/web/frame/recommend"]').contentDocument;
      const button = doc.querySelector('.resumeGreet .btn-greet');
      if (!button || button.innerText.trim() !== '打招呼') {
        return JSON.stringify({clicked:false});
      }
      button.click();
      return JSON.stringify({clicked:true});
    })()""")
    time.sleep(2)
    return {**result, **detail_greet_state()}


def close_detail():
    result = client.close_recommend_detail(url_contains=url_contains)
    if (result.get("after") or {}).get("detailOpen"):
        evaluate("""(() => {
          const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
          frame.contentWindow.location.reload();
          return JSON.stringify({reloaded: true});
        })()""")
        time.sleep(4)
    client.wait_for_recommend_results_stable(url_contains=url_contains)


def priority(item):
    name = item.get("candidateName", "").splitlines()[0]
    text = item.get("detailTextPreview", "")
    if name == "曹松" or re.search(r"WorkBuddy|Agent|智能体", text, re.IGNORECASE):
        return 0
    if "人工智能" in text or "计算机科学与技术" in text:
        return 1
    return 2


close_detail()
stale_rounds = 0
while greeted_count < 10 and len(processed) < 200:
    state = evaluate("""(() => {
      const doc = document.querySelector('iframe[src*="/web/frame/recommend"]').contentDocument;
      return JSON.stringify({text: doc.body.innerText.slice(0, 300)});
    })()""")
    if "电商人事AI助理" not in state.get("text", ""):
        stop_reason = "job_not_verified"
        break
    payload = client.capture_recommend_candidates(max_count=200, url_contains=url_contains)
    candidates = [
        item for item in payload.get("candidates", [])
        if item.get("candidateName", "").splitlines()[0] not in seen
    ]
    if not candidates:
        scroll = evaluate("""(() => {
          const doc = document.querySelector('iframe[src*="/web/frame/recommend"]').contentDocument;
          const nodes = [doc.scrollingElement, ...doc.querySelectorAll('div')]
            .filter(el => el && el.clientHeight > 100 && el.scrollHeight > el.clientHeight + 50)
            .sort((a, b) => (b.scrollHeight-b.clientHeight)-(a.scrollHeight-a.clientHeight));
          const el = nodes[0];
          if (!el) return JSON.stringify({moved:false});
          const before = el.scrollTop;
          el.scrollTop += Math.max(400, el.clientHeight * 0.8);
          el.dispatchEvent(new Event('scroll', {bubbles:true}));
          return JSON.stringify({moved:el.scrollTop !== before, before, after:el.scrollTop});
        })()""")
        time.sleep(2)
        stale_rounds = 0 if scroll.get("moved") else stale_rounds + 1
        if stale_rounds >= 3:
            stop_reason = "recommendation_list_exhausted"
            break
        continue
    stale_rounds = 0
    item = sorted(candidates, key=priority)[0]
    name = item.get("candidateName", "").splitlines()[0]
    seen.add(name)
    row = {"name": name, "candidate": item, "greeted": False, "analysis": {}, "resume": {}}
    emit("opening", name=name, checked=len(processed), greeted=greeted_count)
    try:
        opened = client.open_recommend_candidate(
            candidate_id=str(item.get("candidateId") or ""),
            card_index=int(item.get("cardIndex") or 0),
            url_contains=url_contains,
        )
        row["openCandidate"] = opened
        if not opened.get("opened"):
            row["reason"] = "candidate_not_opened"
        else:
            resume = client.capture_candidate_resume(url_contains=url_contains)
            row["resume"] = resume
            text = str(resume.get("rawTextPreview") or "")
            if not resume.get("detailOpen") or name not in text[:300]:
                row["reason"] = "resume_identity_not_verified"
            else:
                analysis = analyze_resume_against_criteria(text[:6000], criteria)
                if analysis.get("agent") == "rules_fallback_after_llm_error":
                    emit("retry_analysis", name=name, error=analysis.get("llmError"))
                    analysis = analyze_resume_against_criteria(text[:6000], criteria)
                row["analysis"] = analysis
                row["meetsCriteria"] = bool(analysis.get("meetsCriteria"))
                if analysis.get("agent") != "llm":
                    row["reason"] = "llm_unavailable"
                    stop_reason = "llm_unavailable"
                elif not row["meetsCriteria"]:
                    row["reason"] = "criteria_not_met"
                else:
                    before = detail_greet_state()
                    if before.get("greeted"):
                        row["reason"] = "already_contacted"
                    elif not before.get("detailOpen"):
                        row["reason"] = "detail_not_open_before_greet"
                    else:
                        result = greet_detail()
                        row["greet"] = result
                        row["greeted"] = bool(result.get("clicked") and result.get("greeted"))
                        if row["greeted"]:
                            greeted_count += 1
                            row["reason"] = "greeted"
                        elif result.get("clicked"):
                            row["reason"] = "send_unconfirmed"
                            stop_reason = "send_unconfirmed"
                        else:
                            row["reason"] = "greet_not_clicked"
    except Exception as exc:
        row["reason"] = "error"
        row["error"] = str(exc)
    processed.append(row)
    save()
    emit("checked", name=name, reason=row.get("reason"), greeted=greeted_count,
         reasons=row["analysis"].get("reasons"), risks=row["analysis"].get("risks"))
    if stop_reason:
        break
    close_detail()
    time.sleep(1.5)

if greeted_count >= 10:
    stop_reason = "target_reached"
elif not stop_reason:
    stop_reason = "check_limit_reached"
save()
report = _write_recommend_detail_report(report_path, criteria, config["jobTitle"], processed)
emit("finished", checked=len(processed), greeted=greeted_count, reason=stop_reason, report=report)
