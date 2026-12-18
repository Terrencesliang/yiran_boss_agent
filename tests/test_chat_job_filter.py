"""使用临时 Chromium 和离线页面验证真实鼠标点击，不连接工作台的调试端口。"""

from contextlib import closing
import os
from pathlib import Path
import shutil
import subprocess
import time

import pytest

from boss_agent.chrome_debug import ChromeDebugClient


@pytest.fixture(scope="module")
def browser(tmp_path_factory):
    candidates = [
        os.environ.get("PHASE6_CHROMIUM"), shutil.which("google-chrome"), shutil.which("chromium"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    binary = next((path for path in candidates if path and Path(path).is_file()), None)
    if not binary:
        pytest.skip("需设置 PHASE6_CHROMIUM 或安装 Chrome")
    profile = tmp_path_factory.mktemp("chat-filter")
    fixture = profile / "chat-fixture.html"
    fixture.write_text("<!doctype html><body></body>", encoding="utf-8")
    process = subprocess.Popen([
        binary, "--headless=new", "--no-first-run", "--disable-background-networking", "--disable-sync",
        "--disable-extensions", "--disable-default-apps", "--no-default-browser-check",
        "--remote-debugging-port=0", f"--user-data-dir={profile}", "--window-size=800,520", fixture.as_uri(),
    ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        active = profile / "DevToolsActivePort"
        deadline = time.monotonic() + 15
        while not active.exists() or not active.read_text().strip():
            assert time.monotonic() < deadline and process.poll() is None, "Chrome 启动失败"
            time.sleep(0.1)
        client = ChromeDebugClient("http://127.0.0.1:" + active.read_text().splitlines()[0])
        while True:
            page = next((p for p in client.list_pages() if p["url"] == fixture.as_uri()), None)
            if page:
                state = client._evaluate_json(page["webSocketDebuggerUrl"], "({ready:document.readyState})")
                if state["ready"] == "complete":
                    break
            assert time.monotonic() < deadline, "离线页面加载失败"
            time.sleep(0.1)
        yield client, page["webSocketDebuggerUrl"]
    finally:
        process.terminate()
        process.wait(timeout=10)


def render_menu(client, ws, count=20, setup=""):
    client._evaluate_json(ws, """(() => {
      document.body.innerHTML = `
        <style>
          * { margin:0; padding:0 }
          .ui-dropmenu-list { height:120px; width:240px; overflow:auto; scroll-behavior:smooth }
          li,button { width:220px; line-height:40px; display:block }
        </style>
        <div class="job-select"><div class="ui-dropmenu">
          <button class="ui-dropmenu-label">全部职位</button>
          <ul class="ui-dropmenu-list" hidden></ul>
        </div></div>
        <div class="ui-dropmenu-visible"><ul class="ui-dropmenu-list"><li>岗位 2</li></ul></div>`;
      const menu = document.querySelector('.job-select ul');
      const button = document.querySelector('button');
      menu.innerHTML = Array.from({length:COUNT}, (_, i) => '<li><span>岗位 '+(i+1)+'</span></li>').join('');
      button.onclick = () => { menu.hidden = !menu.hidden; };
      document.body.dataset.clicks = '0';
      menu.onclick = event => {
        document.body.dataset.clicks++;
        button.textContent = event.target.closest('li').innerText;
        menu.hidden = true;
      };
      SETUP
      return {};
    })()""".replace("COUNT", str(count)).replace("SETUP", setup))


@pytest.mark.parametrize("count,index", [(5, 1), (20, 6), (50, 50)])
def test_scroll_and_verify_job_filter(browser, count, index):
    client, ws = browser
    render_menu(client, ws, count)
    options = client.capture_job_filter_options("chat-fixture.html")
    assert len(options["options"]) == count
    target = f"岗位 {index}"
    result = client.switch_job_filter(target, "chat-fixture.html")
    assert result["switched"] and result["selected"] == target
    assert client._evaluate_json(ws, "({clicks:document.body.dataset.clicks})")["clicks"] == "1"


def test_job_filter_small_viewport_high_dpi(browser):
    client, ws = browser
    with closing(client._connect_cdp(ws)) as connection:
        client._send_cdp_command(connection, "Emulation.setDeviceMetricsOverride", {
            "width": 360, "height": 260, "deviceScaleFactor": 2, "mobile": False,
        })
        try:
            render_menu(client, ws, count=50)
            assert client._evaluate_json(ws, "({height:innerHeight,dpr:devicePixelRatio})") == {"height": 260, "dpr": 2}
            result = client.switch_job_filter("岗位 25", "chat-fixture.html")
            assert result["switched"] and result["selected"] == "岗位 25"
        finally:
            client._send_cdp_command(connection, "Emulation.clearDeviceMetricsOverride", {})


@pytest.mark.parametrize("setup,reason", [
    ("menu.lastChild.innerText = '岗位 2'", "option_ambiguous"),
    ("button.innerText = menu.lastChild.innerText = '岗位 2'", "option_ambiguous"),
    ("menu.style.overflow = 'clip'", "option_not_visible"),
    ("menu.lastChild.remove()", "option_not_found"),
    ("""const cover = document.createElement('div');
        cover.style.cssText = 'position:fixed;top:41px;bottom:0;left:0;right:0;z-index:9';
        document.body.append(cover);""", "option_obstructed"),
    ("menu.onclick = () => { document.body.dataset.clicks++; }", "job_switch_unverified"),
])
def test_job_filter_stops_on_unsafe_or_unverified_click(browser, setup, reason):
    client, ws = browser
    render_menu(client, ws, setup=setup)
    target = "岗位 2" if reason == "option_ambiguous" else "岗位 20"
    result = client.switch_job_filter(target, "chat-fixture.html")
    assert not result["switched"] and result["reason"] == reason
    clicks = client._evaluate_json(ws, "({clicks:document.body.dataset.clicks})")["clicks"]
    assert clicks == ("1" if reason == "job_switch_unverified" else "0")


@pytest.mark.parametrize("misses", [0, 1, 2, 3])
def test_dropdown_retries_missed_clicks(browser, misses):
    client, ws = browser
    render_menu(client, ws, setup="""
      button.dataset.attempts = '0';
      button.onclick = () => {
        if (++button.dataset.attempts > MISSES) menu.hidden = false;
      };
    """.replace("MISSES", str(misses)))
    result = client.switch_job_filter("岗位 15", "chat-fixture.html")
    attempts = client._evaluate_json(ws, "({n:+document.querySelector('button').dataset.attempts})")["n"]
    assert attempts == min(misses + 1, 3)
    assert result["attempts"] == attempts
    assert result["switched"] is (misses < 3)
    if misses == 3:
        assert result["reason"] == "dropdown_open_failed"
        assert result["trigger_found"] and not result["dropdown_opened"]
        assert result["option_count"] == 0
        assert result["selected"] == "全部职位"


def test_dropdown_waits_for_opening_and_reads_active_option(browser):
    client, ws = browser
    render_menu(client, ws, setup="""
      button.dataset.attempts = '0';
      button.onclick = () => {
        button.dataset.attempts++;
        button.setAttribute('aria-expanded', 'true');
        button.textContent = '';
        menu.children[5].classList.add('active');
        setTimeout(() => {menu.hidden = false;}, 1450);
      };
    """)
    result = client.capture_job_filter_options("chat-fixture.html")
    assert result["opened"] and result["selected"] == "岗位 6"
    assert client._evaluate_json(ws, "({n:+document.querySelector('button').dataset.attempts})")["n"] == 1
    assert client.capture_job_filter_options("chat-fixture.html")["attempts"] == 0


def test_dropdown_does_not_guess_current_job(browser):
    client, ws = browser
    render_menu(client, ws, setup="""
      button.innerText = '';
      menu.hidden = false;
      menu.children[1].classList.add('active');
      menu.children[2].classList.add('active');
    """)
    result = client.switch_job_filter("岗位 15", "chat-fixture.html")
    assert result["reason"] == "job_selection_unknown" and result["attempts"] == 0
    assert client._evaluate_json(ws, "({clicks:document.body.dataset.clicks})")["clicks"] == "0"


def test_recommend_retry_and_scroll_by_id(browser):
    client, ws = browser
    render_menu(client, ws, setup="""
      [...menu.children].forEach((el,i) => {
        el.className = 'job-item';
        el.setAttribute('value', String(i+1));
      });
      menu.firstChild.innerText = menu.lastChild.innerText = '服饰（深圳）+双休';
      button.dataset.opens = 0;
      button.onclick = () => {
        if (++button.dataset.opens < 2) return;
        button.setAttribute('aria-expanded','true');
        setTimeout(() => { menu.hidden = false; }, 1100);
      };
      menu.onclick = event => {
        document.body.dataset.clicks++;
        const item = event.target.closest('li');
        button.innerText = item.innerText;
        menu.hidden = true;
        button.setAttribute('aria-expanded','false');
        setTimeout(() => { item.classList.add('curr'); }, 350);
      };
    """)
    sync = client.capture_recommend_job_filter_options("chat-fixture.html")
    assert sync["attempts"] == 2 and len(sync["jobRecords"]) == 20
    target = "服饰（深圳）+双休"
    ambiguous = client.switch_recommend_job_filter(target, "chat-fixture.html", exact=True)
    assert not ambiguous["switched"] and ambiguous["reason"] == "option_ambiguous"
    result = client.switch_recommend_job_filter(target, "chat-fixture.html", exact=True, expected_job_id="20")
    assert result["switched"] and result["jobId"] == "20" and result["selected"] == target
    assert client._evaluate_json(ws, "({n:+document.body.dataset.clicks})")["n"] == 1


@pytest.mark.parametrize("failure,reason", [
    ("open", "dropdown_open_failed"), ("name", "option_not_found"),
    ("id", "job_id_mismatch"), ("readback", "job_switch_unverified"), ("wrong_id", "job_id_mismatch"),
])
def test_recommend_stops_on_unverified_selection(monkeypatch, failure, reason):
    from unittest.mock import Mock
    client = ChromeDebugClient("http://localhost")
    client.list_pages = Mock(return_value=[{"url": "https://www.zhipin.com/web/chat/recommend",
                                           "webSocketDebuggerUrl": "ws://test"}])
    client._dispatch_mouse_click = Mock()
    state = {"selected": "旧岗位", "trigger": {"x": 12, "y": 10}, "opened": failure != "open", "options": []}
    if state["opened"]:
        state["options"].append({"text": "其他" if failure == "name" else "运营",
                                 "jobId": "A" if failure == "id" else "B", "x": 10, "y": 30})
    if failure == "wrong_id":
        client._dispatch_mouse_click.side_effect = lambda *args: state.update(
            opened=False, selected="运营", jobId="A", options=[])
    client._recommend_job_filter_state = Mock(return_value=state)
    clock = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda delay: clock.__setitem__(0, clock[0] + delay))
    result = client.switch_recommend_job_filter("运营", exact=True, expected_job_id="B")
    assert not result["switched"] and result["reason"] == reason
    assert client._dispatch_mouse_click.call_count == {"open": 3, "readback": 3, "wrong_id": 1}.get(failure, 0)


def test_recommend_verified_selection_skips_click_and_rejects_redirect(monkeypatch):
    from unittest.mock import Mock
    client = ChromeDebugClient("http://localhost")
    client._recommend_page_id = "active"
    page = {"id": "active", "type": "page", "url": "https://www.zhipin.com/web/chat/recommend",
            "webSocketDebuggerUrl": "ws://test"}
    monkeypatch.setattr(client, "list_pages", lambda: [page, {**page, "id": "other",
                                                             "url": "https://www.zhipin.com/web/chat/recommend"}])
    client._recommend_job_filter_state = Mock(return_value={"selected": "运营", "jobId": "A", "opened": False})
    client._dispatch_mouse_click = Mock()
    result = client.switch_recommend_job_filter("运营", exact=True, expected_job_id="A")
    assert result["switched"] and result["alreadySelected"]
    page["url"] = "https://www.zhipin.com/web/user/"
    assert not client.has_recommend_session("/web/chat/recommend")
    with pytest.raises(ValueError, match="session_expired"):
        client.switch_recommend_job_filter("运营", exact=True, expected_job_id="A")
    client._dispatch_mouse_click.assert_not_called()
