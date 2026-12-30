
"""Offline browser smoke test using the existing isolated workbench harness."""
import runpy
from pathlib import Path

flow = runpy.run_path(str(Path(__file__).with_name("workflow-browser.test.py")))


def exercise(browser, url, desk):
    import shutil
    import json
    desk.mock_dir = shutil.copytree(desk.mock_dir, desk.directory.parent/"synthetic")
    path = desk.mock_dir/"candidate_resumes.json"
    cases = json.loads(path.read_text("utf8"))
    cases["mock-01"]["fullDomText"] += "\n工作经历\n示例公司 招聘专员 2022.01-2023.12\n负责招聘"
    path.write_text(json.dumps(cases), "utf8")
    browser.until("typeof workspace!=='undefined' && workspace.mode==='mock'")
    browser.click('[data-page=tasks]')
    browser.until("Boolean(document.querySelector('[data-sync-task]'))")
    browser.click("[data-sync-task]")
    browser.until("document.querySelector('#job').options.length===3")
    browser.choose("#job", browser.js("document.querySelector('#job').options[1].value"))
    # 经验认定标准已迁到「岗位管理 → 编辑岗位」表单：编辑一个与 BOSS 岗位同名的本地岗位
    browser.js("document.querySelector('[data-page=jobs]').click()")
    browser.until("state.page==='jobs' && Boolean(document.querySelector('#xp-manage-slot'))")
    browser.js("const rec=(workspace.job_records||[]).find(r=>r.job_id===state.job);"
               "workspace.edit={id:'',name:rec?rec.job_name:'',request:'',enabled:false,interval:0};render();")
    browser.until("Boolean(document.querySelector('#xp-manage-slot details'))")
    browser.js("document.querySelector('.legacy-xp')?.setAttribute('open','')")
    browser.click('#xp-manage-slot [data-key="enabled"]')
    browser.js("window.prompt=()=>'人力资源'")
    browser.click('#xp-manage-slot [data-xp="add"]')
    browser.until("Boolean(document.querySelector('#xp-manage-slot [data-key=target_experience]'))")
    flow["fill"](browser, '#xp-manage-slot [data-key="target_experience"]', "人力资源")
    flow["fill"](browser, '#xp-manage-slot [data-key="description"]', "实际从事招聘或员工关系")
    browser.click('#xp-manage-slot [data-xp="save"]')
    browser.until("document.querySelector('#xp-manage-slot .xp-head-main')?.innerText.includes('v1')")
    browser.command("Page.reload")
    browser.until("typeof workspace!=='undefined' && workspace.mode==='mock'")
    browser.click('[data-page=tasks]')
    browser.until("document.querySelector('#job')?.options.length===3")
    browser.choose("#job", browser.js("document.querySelector('#job').options[1].value"))
    browser.js("document.querySelector('[data-page=jobs]').click()")
    browser.until("state.page==='jobs' && Boolean(document.querySelector('#xp-manage-slot'))")
    browser.js("const rec=(workspace.job_records||[]).find(r=>r.job_id===state.job);"
               "workspace.edit={id:'',name:rec?rec.job_name:'',request:'',enabled:false,interval:0};render();")
    browser.until("document.querySelector('#xp-manage-slot [data-key=description]')?.value==='实际从事招聘或员工关系'")
    browser.click('[data-page=tasks]')
    browser.until("Boolean(document.querySelector('#plan'))")
    flow["fill"](browser, "#request", "人力资源经验不超过一年，最多检查10份简历")
    browser.until("Boolean(state.plan?.snapshot)")
    assert browser.js("state.plan.experience_version") == 1
    browser.click("[data-run-plan]")
    browser.until("document.querySelector('#confirm-dialog').open")
    browser.click("#confirm-submit")
    from boss_agent.experience_policy import config
    job = browser.js("state.job")
    config(desk.snapshots, job, dict(action="save", enabled=False, version=1, policies=[]))
    desk.proceed.set()
    browser.until("workspace.runs.some(r=>r.action==='preview' && r.status==='completed')")
    browser.js("reviewState.run=workspace.runs.find(r=>r.action==='preview').id")
    browser.js("showReviewCandidate('mock-01')")
    browser.until("Boolean(document.querySelector('[data-result]'))")
    browser.click("[data-result] summary")
    browser.until("Boolean(document.querySelector('[data-correct]'))")
    browser.js("window.prompt=()=> '核实职责及任期'")
    browser.click("[data-correct=MATCH]")
    browser.until("reviewState.detail.candidate.experience_shadow.events.length===1")
    assert browser.js("reviewState.detail.candidate.experience_shadow.version") == 1
    browser.js("window.prompt=question=>question.includes('区间')?'2022.01-2022.06':'核实任职起止时间'")
    browser.click("[data-correct=time]")
    browser.until("reviewState.detail.candidate.experience_shadow.events.length===2")
    browser.click("[data-correct=RESET]")
    browser.until("reviewState.detail.candidate.experience_shadow.events.length===3")
    assert browser.js("reviewState.detail.candidate.experience_shadow.results[0].segments[0].decision") == "UNKNOWN"
    print("PASS save/reload, queued v1 after v2 save, demo preview, detail, correction, date edit and undo")


flow["main"].__globals__["exercise"] = exercise
flow["main"]()
