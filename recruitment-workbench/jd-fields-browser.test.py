"""Exercise the actual JD extraction script against isolated synthetic forms."""
import json
import os
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory

harness = runpy.run_path(str(Path(__file__).with_name("review-browser.test.py")))
from boss_agent.chrome_debug import ChromeDebugClient

binary = next(Path(x) for x in (os.getenv("PHASE6_CHROMIUM"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe") if x and Path(x).exists())
with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    browser = harness["Chromium"](binary, Path(tmp)/"profile", "http://127.0.0.1:1/")
    try:
        browser.navigate("about:blank")
        browser.until("location.href==='about:blank' && !!document.body")
        client = ChromeDebugClient("http://example.invalid")
        client._evaluate_json = lambda ws, script: json.loads(browser.js(script))
        for html, expected in [
            ('<textarea name="description">任职要求：示例</textarea>', "任职要求：示例"),
            ('<textarea name="note">这是一段很长的备注而非职位描述</textarea>'
             '<div contenteditable="true" aria-label="职位描述">研发职责</div>', "研发职责"),
            ('<textarea style="display:none" name="description">旧数据</textarea>'
             '<textarea placeholder="请输入岗位职责">新数据</textarea>', "新数据"),
            ('<textarea name="note">备注</textarea>', ""),
            ('<textarea name="description"></textarea><textarea>备注</textarea>', ""),
            ('<textarea name="jobDesc">A</textarea><textarea name="description">B</textarea>', ""),
        ]:
            browser.js("document.body.innerHTML="+json.dumps('<input name="jobName" value="测试岗">'+html))
            state = client._job_management_edit_state("synthetic")
            assert state["description"] == expected, state
            if expected:
                assert state["isEditPage"]
        print("PASS 6 synthetic JD forms")
    finally:
        browser.close()
