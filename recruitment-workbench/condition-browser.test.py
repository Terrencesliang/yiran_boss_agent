"""Offline condition editor acceptance with isolated job state."""
import base64
import runpy
from pathlib import Path
from time import sleep
flow = runpy.run_path(str(Path(__file__).with_name("workflow-browser.test.py")))


def exercise(b, url, desk):
    js, click, wait = b.js, b.click, b.until
    b.command("Emulation.setDeviceMetricsOverride", width=1560, height=1020, deviceScaleFactor=1, mobile=False)
    def shot(name):
        if name!="advanced":
            js("document.querySelector('.task-criteria-card').scrollIntoView({block:'start'})")
            js("document.querySelector('.task-criteria-card').closest('.main')?.scrollBy(0,-64)")
        sleep(.45)
        out = Path(__file__).parent/"acceptance"
        out.mkdir(exist_ok=True)
        (out/(name+".png")).write_bytes(base64.b64decode(b.command("Page.captureScreenshot")["data"]))
    wait("typeof workspace!=='undefined' && workspace.mode==='mock'")
    click('[data-page=tasks]')
    click('[data-sync-task]')
    wait("document.querySelector('#job').options.length===3")
    job=js("document.querySelector('#job').options[1].value")
    b.choose("#job",job)
    js("state.autoGreet=false;window.confirm=()=>true;window.alert=msg=>window.warning=msg")
    def paste(kind, data):
        js("""(()=>{const el=document.querySelector('[data-cond-kind=%s] input'),dt=new DataTransfer();
        dt.setData("text/plain",%r);el.dispatchEvent(new ClipboardEvent("paste",{bubbles:true,clipboardData:dt}))})()"""%(kind,data))
    paste("core","全日制本科及以上\n天猫店铺运营经验 ≥ 2 年\n熟悉主流 AI 工具\n有自动化脚本实操经验")
    paste("bonus","有服饰品牌运营经历\n直播运营经验至少1年")
    js("""document.querySelector('[data-cond-kind=core] input').dispatchEvent(
        new KeyboardEvent("keydown",{key:"Enter",bubbles:true,cancelable:true}))""")
    assert js("state.matrixCore[1].text==='' && state.matrixCore.length===5")
    click('[data-cond-del="core:1"]')
    click('[data-cond-add=core]')
    click('[data-cond-del="core:4"]')
    assert js("state.matrixCore.length===4")
    click('[data-cr-open="core:1"]')
    click('[data-cr-en]')
    sleep(.6)
    wait("document.querySelectorAll('.cr-pv-row').length===3")
    assert js("document.querySelector('.cr-pv-label').textContent.includes('待核实')")
    shot("advanced")
    click('[data-cr-del="dim:1:1"]')
    assert js("crModal.draft.dims[1].concepts.length===1")
    js("window.prompt=()=> '店长、运营、店长'")
    click('[data-cr-add="dim:1"]')
    assert js("crModal.draft.dims[1].concepts.length===2")
    click('[data-cr-resample]')
    wait("document.querySelectorAll('.cr-pv-row').length===1")
    click('[data-cr-try]')
    flow["fill"](b,'.cr-right textarea',"合成公司 天猫店长 2020.01-2021.06\n全程负责天猫店铺运营")
    wait("document.querySelector('.cr-pv-text')?.innerText.includes('合成公司')")
    click('[data-cr-apply]')
    wait("!crSaving && !crModal.open && crEntries().version===1")
    assert js("Object.keys(state.conditionRules).length===1")
    click('[data-cr-open="bonus:1"]')
    click('[data-cr-en]')
    click('[data-cr-close]')
    assert js("Object.keys(state.conditionRules).length===1")
    click('[data-row-action="core:1:up"]')
    click('[data-row-action="core:0:down"]')
    click('[data-row-action="core:1:copy"]')
    assert js("state.matrixCore[1].condition_id!==state.matrixCore[2].condition_id && Object.keys(state.conditionRules).length===2")
    click('[data-cond-del="core:2"]')
    original=js("state.matrixCore[1].condition_id")
    js("window.confirm=msg=>{window.warning=msg;return false}")
    flow["fill"](b,'[data-cond-index="1"][data-cond-kind=core] input',"京东运营经验至少3年")
    click("[data-cond-save]")
    assert "条件已修改" in js("window.warning")
    assert js("state.matrixCore[1].condition_id")==original
    flow["fill"](b,'[data-cond-index="1"][data-cond-kind=core] input',"天猫店铺运营经验 ≥ 2 年")
    js("window.confirm=()=>true")
    shot("normal")
    assert js("Array.from(document.querySelectorAll('[name=policy-mode-radio]'),r=>r.value)")==["strict_core","matrix"]
    for mode in ["matrix","strict_core","matrix"]:
        click(f'[name="policy-mode-radio"][value="{mode}"]')
        assert js("activePolicyMode()")==mode
        assert js("!!crRuleFor(state.matrixCore[1].condition_id)")
    click('[data-matrix-index="0"][data-matrix-kind=core] .matrix-toggle input')
    for i,w in enumerate([8,7,5],1):
        flow["fill"](b,f'[data-matrix-index="{i}"][data-matrix-kind=core] .matrix-weight',str(w))
    for i,w in enumerate([6,4]):
        flow["fill"](b,f'[data-matrix-index="{i}"][data-matrix-kind=bonus] .matrix-weight',str(w))
    assert js("matrixTotalWeight('core')===20 && matrixTotalWeight('bonus')===10")
    assert js("Array.from(document.querySelectorAll('.matrix-pct'),el=>el.textContent)")==["40%","35%","25%","60%","40%"]
    shot("matrix")
    click("[data-cond-save]")
    sleep(1)
    assert js("!!crEntries().condition_rules")
    wait("state.plan?.task?.hard_filters.some(r=>r.condition_id===state.matrixCore[1].condition_id && r.value===24)")
    b.command("Page.reload")
    wait("typeof workspace!=='undefined' && workspace.mode==='mock'")
    click('[data-page=tasks]')
    wait("document.querySelector('#job')?.options.length===3")
    b.choose("#job",job)
    wait("!!document.querySelector('.is-custom[data-cond-id]')")
    js("state.autoGreet=false;window.confirm=()=>true;window.alert=msg=>window.warning=msg")
    assert js("state.matrixCore[1].condition_id")==original
    assert js("crRuleFor(state.matrixCore[1].condition_id).ex.join()")== "客服,美工"
    shot("reload")
    click('[data-cr-open="bonus:1"]')
    click('[data-cr-en]')
    click('[data-cr-apply]')
    wait("!crSaving && crEntries().version===3")
    sleep(1)
    assert js("Object.keys(state.plan?.condition_rules||{}).length===2")
    assert js("crVerifySnapshot()===2")
    assert js("""(()=>{const saved=state.plan.condition_rules;state.plan.condition_rules={};
      try{crVerifySnapshot();return false}catch(e){return e.message.includes("未生效")}
      finally{state.plan.condition_rules=saved}})()""")
    assert js("state.autoGreet===false && workspace.mode==='mock'")
    click("[data-run-plan]")
    wait("document.querySelector('#confirm-dialog').open")
    click("#confirm-submit")
    desk.proceed.set()
    wait("workspace.runs.some(r=>r.action==='preview' && r.status==='completed')")
    assert js("!workspace.runs.some(r=>r.action==='greet')")
    click('[data-cr-open="bonus:1"]')
    click('[data-cr-reset]')
    click('[data-cr-apply]')
    wait('!crSaving && !crModal.open')
    click('[data-cr-open="core:1"]')
    click('[data-cr-reset]')
    click('[data-cr-apply]')
    wait('!crSaving && !crModal.open')
    assert js("!Object.keys(state.conditionRules).length")
    click("[data-cond-cancel]")
    assert js("Object.keys(state.conditionRules).length===0")
    assert not b.runtime_errors,b.runtime_errors
    print("PASS")


flow["main"].__globals__["exercise"] = exercise
flow["main"]()
