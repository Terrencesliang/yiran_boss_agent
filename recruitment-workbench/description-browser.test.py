"""Offline Chromium regression for description parsing, draft isolation and preview."""
import base64
import os
import time
import runpy
from pathlib import Path

flow = runpy.run_path(str(Path(__file__).with_name("workflow-browser.test.py")))


def exercise(browser, url, desk):
    js, click, wait = browser.js, browser.click, browser.until
    out = Path(__file__).parent / "description-acceptance"
    out.mkdir(exist_ok=True)

    def shot(name):
        (out / f"{name}.png").write_bytes(base64.b64decode(browser.command("Page.captureScreenshot")["data"]))

    def fill(selector, text):
        flow["fill"](browser, selector, text)

    browser.command("Emulation.setDeviceMetricsOverride", width=1480, height=1050, deviceScaleFactor=1, mobile=False)
    wait("typeof workspace!=='undefined' && workspace.mode==='mock'")
    click("[data-page=tasks]")
    js("state.autoGreet=false;window.confirm=()=>true;window.alert=m=>window.warning=m")
    click("[data-sync-task]")
    wait("document.querySelector('#job').options.length===3")
    browser.choose("#job", js("document.querySelector('#job').options[1].value"))
    if os.getenv("VERIFY_SKILL")=="1":
        from boss_agent.recommend_preview import load_preview_task
        from boss_agent.recommendation import rank_recruitment_preview
        fill(".cond-text","熟悉直通车、万相台、淘宝客等推广工具")
        click('[data-cr-open="core:0"]')
        wait("document.querySelector('.cr-pv-label')?.innerText==='符合'")
        assert js("crModal.draft.dims[0].concepts")==["直通车","万相台","淘宝客"]
        click('[data-proof][value="实践证据"]')
        wait("document.querySelector('.cr-pv-label')?.innerText==='符合'")
        shot("skill")
        click("[data-cr-resample]")
        wait("document.querySelector('.cr-pv-label')?.innerText==='待核实'")
        click("[data-cr-apply]")
        wait("!crSaving && !crModal.open")
        wait("!!state.plan?.condition_rules || !!state.plan?.error")
        plan=js("state.plan")
        assert "condition_rules" in plan,plan.get("error")
        report=rank_recruitment_preview(load_preview_task(plan["task"]),
            [{"candidate_id":"fixture","sources":{"resume":"负责万相台日常投放"},"capture_status":"complete"}],
            experience_policy={"conditions":plan["condition_rules"]})
        assert report["ranked_candidates"][0]["hard_filters"][0]["method"]=="condition_policy"
        click('[data-cr-open="core:0"]')
        assert js("crModal.draft.options.proof==='实践证据'")
        assert not browser.runtime_errors
        print("PASS skill")
        return
    if os.getenv("VERIFY_EDUCATION")=="1":
        fill(".cond-text","全日制大专及以上学历")
        click('[data-cr-open="core:0"]')
        wait("document.querySelector('.cr-pv-label')?.innerText==='符合'")
        assert js("crModal.draft.options")==dict(minimum="大专",maximum="博士",form="全日制",graduation="不限")
        shot("education")
        for expected in ("待核实","不符合"):
            click("[data-cr-resample]")
            wait("document.querySelector('.cr-pv-label')?.innerText==="+repr(expected))
        click('[data-edu="graduation"][value="已毕业"]')
        click("[data-cr-apply]")
        wait("!crSaving && !crModal.open")
        wait("!!state.plan?.condition_rules || !!state.plan?.error")
        assert js("Object.values(state.plan.condition_rules)[0].options.graduation")== "已毕业"
        click('[data-cr-open="core:0"]')
        assert js("crModal.draft.options.graduation==='已毕业'")
        assert not browser.runtime_errors
        print("PASS education")
        return
    if os.getenv("VERIFY_SYNTHETIC_AI") in ("1","presence","ability"):
        # Only the preview sees the configured model. The workspace remains an offline demo.
        from boss_agent.job_agent import load_local_llm_env
        load_local_llm_env(flow["harness"].AGENT_ROOT / ".env", override=True)
        desk.experience_model=lambda: os.environ["BOSS_AGENT_LLM_MODEL"]
        preview=desk.preview_condition
        captured={}
        def record(payload):
            result=preview(payload)
            captured.update(payload=payload, result=result)
            return result
        desk.preview_condition=record
        if os.getenv("VERIFY_SYNTHETIC_AI") in ("presence","ability"):
            ability=os.getenv("VERIFY_SYNTHETIC_AI")=="ability"
            from boss_agent.recommend_preview import load_preview_task
            from boss_agent.recommendation import rank_recruitment_preview
            fill(".cond-text","具备GMV与利润目标拆解及数据分析能力" if ability else "有对接天猫小二资源及大促活动经验")
            click('[data-cr-open="core:0"]')
            if ability:
                assert js("crModal.draft.dims.map(d=>d.name)")==["GMV目标拆解","利润目标拆解","数据分析"]
                assert js("crModal.draft.dims.every(d=>d.req==='required')")
            samples=[]
            for sample, expected in [("presence","PASS"),("presence-review","UNKNOWN"),("presence-fail","FAIL")]:
                if expected=="UNKNOWN":
                    captured.clear()
                    click("[data-cr-resample]")
                if expected=="FAIL":
                    captured.clear()
                    click("[data-cr-try]")
                    fill(".cr-right textarea","我从未做过GMV或利润目标拆解，也从未负责数据分析。" if ability else "本人仅做线下导购，从未对接过天猫小二，也从未参与任何大促活动。")
                for _ in range(110):
                    if captured and js("!!document.querySelector('.cr-pv-label')"):
                        break
                    time.sleep(.5)
                shot(sample.replace("presence","ability") if ability else sample)
                print(js("document.querySelector('.cr-right').innerText"))
                assert captured["result"]["status"]==expected
                assert captured["result"]["method"]=="experience_presence_ai"
                assert not js("document.querySelector('.cr-pv-nums')!==null")
                samples.append({"candidate_id":expected,"sources":{"resume":captured["payload"]["resume"]},
                                "capture_status":"complete"})
            click("[data-cr-apply]")
            wait("!crSaving && !crModal.open")
            wait("!!state.plan?.condition_rules || !!state.plan?.error")
            plan=js("state.plan")
            assert "condition_rules" in plan,plan.get("error")
            report=rank_recruitment_preview(load_preview_task(plan["task"]), samples,
                experience_policy={"conditions":plan["condition_rules"]},experience_model=desk.experience_model())
            rows=report["ranked_candidates"]+report["review_candidates"]+report["rejected_candidates"]
            assert len(rows)==3
            for row in rows:
                finding=row["hard_filters"][0]
                assert finding["status"]==row["candidate_id"] and finding["method"]=="experience_presence_ai",finding
            assert js("workspace.runs.every(r=>r.action==='sync')")
            assert not browser.runtime_errors
            print("PASS undated AI preview and actual ranking")
            return
        fill(".cond-text", "2年以上天猫店铺运营经验")
        click('[data-cr-open="core:0"]')
        for _ in range(180):
            if js("document.querySelectorAll('.cr-pv-row').length===3"):
                break
            time.sleep(.5)
        shot("semantic")
        print(js("document.querySelector('.cr-right').innerText"))
        assert js("document.querySelector('.cr-right-head p').innerText.includes('AI 语义判定')")
        assert js("!document.querySelector('.cr-right').innerText.includes('AI 认定失败')")
        assert js("workspace.runs.every(r=>r.action==='sync')")
        assert not browser.runtime_errors
        from dataclasses import replace
        from datetime import date
        from boss_agent.experience_policy import evaluate_rule_for_condition
        payload, result=captured["payload"], captured["result"]
        rule=replace(desk.experience_condition(payload["text"]), condition_id="draft")
        snapshot={"conditions":desk.condition_rules({"draft":payload["draft"]}),"version":0}
        finding=evaluate_rule_for_condition({"resume":payload["resume"]}, "complete", rule,
                                            snapshot, desk.experience_model(), date.today())
        assert finding.status==result["status"]=="UNKNOWN"
        assert finding.duration["months"]==result["confirmed_months"]==18
        assert finding.duration["maximum"]==result["possible_months"]==30
        decisions=[r["decision"] for r in result["segments"]]
        assert [r["decision"] for r in finding.duration["segments"]]==decisions==["MATCH","UNKNOWN","NO_MATCH"]
        print("PASS model preview and screening parity")
        return
    assert js("['有自动化脚本实操经验','有直播跟播经历','参与过跨境选品','有双十一大促活动经验'].every(crPresence)")
    assert js("!crPresence('天猫运营经验 ≥ 2 年') && !crPresence('全日制本科')")
    fill(".cond-text", "3年以上京东美妆运营经验")
    click('[data-cr-open="core:0"]')
    wait("document.querySelectorAll('.cr-word-row input').length===3")
    assert js("crModal.draft.dims.map(d=>d.concepts)") == [["京东"],["运营"],["美妆"]]
    wait("!!document.querySelector('.cr-pv-nums')")
    shot("category")
    click("[data-cr-close]")
    fill(".cond-text", "2年以上天猫店铺运营经验")
    click('[data-cr-open="core:0"]')
    wait("document.querySelectorAll('.cr-pv-row').length===3")
    assert js("document.querySelector('.cr-pv-nums').textContent.includes('24 个月')")
    assert not js("crModal.draft.en")
    original=js("JSON.stringify(crModal.draft)")
    click("[data-cr-draft]")
    wait("!!document.querySelector('#cr-suggestion[open]')")
    shot("draft-dialog")
    click("#cr-suggestion footer [data-dismiss]")
    wait("!document.querySelector('#cr-suggestion')")
    assert js("JSON.stringify(crModal.draft)")==original
    click("[data-cr-draft]")
    wait("!!document.querySelector('#cr-suggestion[open]')")
    browser.command("Input.dispatchKeyEvent",type="keyDown",key="Escape",code="Escape",windowsVirtualKeyCode=27)
    browser.command("Input.dispatchKeyEvent",type="keyUp",key="Escape",code="Escape",windowsVirtualKeyCode=27)
    wait("!document.querySelector('#cr-suggestion')")
    assert js("crModal.open && document.querySelector('#cr-modal').open")
    click("[data-cr-draft]")
    click("#cr-suggestion [data-use]")
    assert js("!crModal.draft.en && crModal.open && document.activeElement.id==='cr-desc'")
    click("[data-cr-close]")
    click('[data-cr-open="core:0"]')
    js("document.querySelector('#cr-desc').focus()")
    fill("#cr-desc", "平台：京东；排除：美工")
    fill("#cr-desc", "负责天猫店铺日常运营、活动策划或推广投放的经历都算。天猫店长也算，只做客服或美工的不算。")
    wait("!crModal.parsePending && document.querySelectorAll('.cr-pv-row').length===3")
    assert js("document.activeElement.id==='cr-desc'")
    assert js("crModal.draft.dims.map(d=>d.name)") == ["平台","角色","职责"]
    assert js("crModal.draft.ex") == ["客服","美工"]
    assert js("document.querySelector('#cr-parsed').innerText.includes('活动策划')")
    assert not js("Object.keys(state.conditionRules).length")
    assert js("!document.querySelector('.cr-adv').open && !document.querySelector('.cr-dimrow').checkVisibility({contentVisibilityAuto:true})")
    fill("#cr-desc","负责天猫店铺日常运营、活动策划或推广投放的经历都算。天猫店长也算，店长也叫店铺负责人。只做客服或美工的不算。")
    click("[data-cr-parse]")
    assert js("!crModal.parsePending && crModal.draft.dims[1].aliases[0]==='店铺负责人'")
    assert js("document.querySelector('[data-cr-dimalias=\"1\"]').value==='店铺负责人'")
    assert not js("crModal.draft.en")
    click("[data-cr-en]")
    wait("document.querySelectorAll('.cr-pv-row').length===3")
    assert js("document.querySelector('.cr-pv-reason').textContent.includes('天猫')")
    shot("preview")
    js("window.workingApi=api;api=async(url,opts)=>{if(url==='/api/experience')throw Error('经验标准或逐段证据格式不正确');return window.workingApi(url,opts)};crPreviewRun()")
    wait("document.querySelector('#cr-preview-body').innerText.includes('仅对照文字')")
    assert js("!document.querySelector('.cr-pv-nums')")
    js("api=window.workingApi;crPreviewRun()")
    wait("document.querySelectorAll('.cr-pv-row').length===3")
    assert js("document.querySelectorAll('.cr-word-row input').length===3")
    fill('[data-cr-dimalias="1"]',"运营主管")
    wait("document.querySelector('#cr-parsed').innerText.includes('运营主管') && document.querySelectorAll('.cr-pv-row').length===3")
    shot("settings")
    fill("#cr-desc","平台：京东；角色辅助：主管；排除：主播")
    wait("!!document.querySelector('[data-cr-adopt]') && document.querySelectorAll('.cr-pv-row').length===3")
    assert js("crModal.draft.dims[1].aliases[0]==='运营主管'")
    assert js("document.querySelector('#cr-parsed').innerText.includes('京东')")
    click("[data-cr-keep]")
    assert js("crModal.draft.dims[1].aliases[0]==='运营主管'")
    fill("#cr-desc","平台：天猫；角色辅助：运营、店长；排除：客服、主播")
    wait("!!document.querySelector('[data-cr-adopt]')")
    js("window.dialogs=[];window.confirm=window.alert=m=>{dialogs.push(m);return false}")
    click("[data-cr-apply]")
    wait("!crSaving")
    assert js("!crModal.open && !document.querySelector('#cr-modal').open && !dialogs.length")
    assert js("Object.values(state.conditionRules)[0].ex")==["客服","主播"]
    shot("applied")
    js("window.confirm=()=>true")
    wait("!crSaving && !crModal.open")
    wait("!!crEntries().condition_rules")
    wait("!!state.plan?.condition_rules")
    assert js("Object.values(state.plan.condition_rules)[0].excluded_keywords")==["客服","主播"]
    click('[data-cr-open="core:0"]')
    assert js("crModal.draft.dims.find(d=>d.name==='角色').aliases")==["运营主管"]
    js("window.confirm=window.alert=m=>{dialogs.push(m);return false}")
    fill("#cr-desc","只做美工的不算")
    wait("!!document.querySelector('[data-cr-adopt]')")
    click("[data-cr-close]")
    assert js("Object.values(state.conditionRules)[0].ex")==["客服","主播"]
    assert js("crModal.open && dialogs.length===1 && dialogs[0].includes('放弃')")
    js("dialogs.length=0")
    fill("#cr-desc","平台：天猫；排除：天猫")
    click("[data-cr-apply]")
    assert js("crModal.open && !dialogs.length && document.querySelector('.cr-foot-note').innerText.includes('同时')")
    js("""(()=>{const t=document.querySelector('#cr-desc');t.value='平台：天猫；排除：导购';
        t.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('[data-cr-apply]').click()})()""")
    wait("!crSaving")
    assert js("!crModal.open && !dialogs.length && Object.values(state.conditionRules)[0].ex[0]==='导购'")
    assert js("workspace.runs.every(r=>r.action==='sync')")
    assert not browser.runtime_errors, browser.runtime_errors
    print("PASS automatic parse, preview, override protection, snapshot and cancel")


flow["main"].__globals__["exercise"] = exercise
flow["main"]()
