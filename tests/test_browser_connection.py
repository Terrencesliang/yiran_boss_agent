"""工作台一键连接只操作专用 Chrome 的 BOSS 入口。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from boss_agent.chrome_debug import ChromeDebugClient


def page(path="/web/user/", key="login"):
    return {"type": "page", "id": key, "url": "https://www.zhipin.com" + path,
            "webSocketDebuggerUrl": "ws://127.0.0.1:9445/" + key}


@pytest.fixture
def connection(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "recruitment-workbench"))
    import integration

    with patch.object(integration, "Thread"):
        desk = integration.Workbench(tmp_path, tmp_path, "http://127.0.0.1:9445")
    client = desk.client()
    desk.client = Mock(return_value=client)
    desk.launch_browser = Mock()
    client.list_pages = Mock(return_value=[])
    client.open_recommend_tab = Mock(return_value="new")
    client.focus_boss_tab = Mock(return_value=True)
    clock = iter(i * 0.2 for i in range(300))
    monkeypatch.setattr(integration, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=lambda _: None))
    yield desk, client
    desk.executor.shutdown()


@pytest.mark.parametrize("path,field", [
    ("/web/user/", "auth"), ("/login", "auth"), ("/web/verify", "auth"),
    ("/web/chat/recommend", "recommend"), ("/web/boss/recommend/", "recommend"),
])
def test_existing_entry_is_focused_without_relaunch(connection, path, field):
    desk, client = connection
    entry = page(path)
    client.list_pages.return_value = [entry]
    result = desk.connect_browser()
    assert result[field] and result["opened"]
    client.focus_boss_tab.assert_called_once_with(entry)
    client.open_recommend_tab.assert_not_called()
    desk.launch_browser.assert_not_called()


def test_background_process_opens_one_tab_and_waits_for_redirect(connection):
    desk, client = connection
    tabs = [page("/web/chat/index", "chat"), dict(page(), url="https://example.org/login")]
    entry = page(key="new")
    client.list_pages.side_effect = [tabs, tabs + [dict(entry, url="about:blank")],
                                     tabs + [page("/web/chat/recommend", "new")], tabs + [entry]]
    client.focus_boss_tab.side_effect = [False, True]
    result = desk.connect_browser()
    assert result["opened"] and result["auth"] and not result["recommend"]
    client.open_recommend_tab.assert_called_once()
    assert client.focus_boss_tab.call_args.args == (entry,)
    desk.launch_browser.assert_not_called()


def test_cold_start_reuses_initial_page(connection):
    desk, client = connection
    client.list_pages.side_effect = [ConnectionRefusedError(), ConnectionRefusedError(), [], [page()]]
    assert desk.connect_browser()["opened"]
    desk.launch_browser.assert_called_once_with("/web/chat/recommend")
    client.open_recommend_tab.assert_not_called()


def test_successful_launch_but_no_page_recovers(connection):
    desk, client = connection
    def list_pages():
        if not desk.launch_browser.called:
            raise ConnectionRefusedError()
        return [page()] if client.open_recommend_tab.called else []

    client.list_pages.side_effect = list_pages
    assert desk.connect_browser()["opened"]
    desk.launch_browser.assert_called_once()
    client.open_recommend_tab.assert_called_once()


def test_failed_creation_retries_once(connection):
    desk, client = connection
    client.open_recommend_tab.side_effect = [TimeoutError(), "new"]
    client.list_pages.side_effect = lambda: [page()] if client.open_recommend_tab.call_count == 2 else []
    assert desk.connect_browser()["opened"]
    assert client.open_recommend_tab.call_count == 2


@pytest.mark.parametrize("state", ["empty", "hidden", "offline"])
def test_never_reports_opened_on_timeout(connection, state):
    desk, client = connection
    if state == "hidden":
        client.list_pages.return_value = [page()]
        client.focus_boss_tab.return_value = False
    if state == "offline":
        client.list_pages.side_effect = ConnectionRefusedError()
    result = desk.connect_browser()
    assert not result["opened"] and result["reason"]
    assert client.open_recommend_tab.call_count == (2 if state == "empty" else 0)
    assert desk.launch_browser.call_count == (1 if state == "offline" else 0)


def test_remote_endpoint_is_rejected_before_probing(connection):
    desk, client = connection
    desk.endpoint = "http://remote.invalid:9445"
    with pytest.raises(ValueError, match="本地"):
        desk.connect_browser()
    client.list_pages.assert_not_called()


def test_minimized_window_restored_and_visibility_verified():
    client = ChromeDebugClient("http://localhost:9445")
    client._connect_cdp = Mock(return_value=Mock())
    client._send_cdp_command = Mock(side_effect=[
        {"result": {"windowId": 7, "bounds": {"windowState": "minimized"}}},
        {"result": {}}, {"result": {}}, {"result": {"result": {"value": True}}},
    ])
    assert client.focus_boss_tab(page())
    calls = client._send_cdp_command.call_args_list
    assert [c.args[1] for c in calls] == ["Browser.getWindowForTarget", "Browser.setWindowBounds",
                                        "Page.bringToFront", "Runtime.evaluate"]
    assert calls[1].args[2] == {"windowId": 7, "bounds": {"windowState": "normal"}}
    client._connect_cdp.return_value.close.assert_called_once()


def test_new_tab_is_local_and_requires_id():
    client = ChromeDebugClient("http://127.0.0.1:9445")
    with patch("boss_agent.chrome_debug.urlopen") as request:
        request.return_value.__enter__.return_value.read.side_effect = [b'{}', b'{"id":"created"}']
        with pytest.raises(OSError, match="标签页标识"):
            client.open_recommend_tab()
        assert client.open_recommend_tab() == "created"
        command = request.call_args.args[0]
        assert command.get_method() == "PUT"
        assert command.full_url == "http://127.0.0.1:9445/json/new?https://www.zhipin.com/web/chat/recommend"


@pytest.mark.parametrize("responses", [
    [{"result": {}}, {"error": {"message": "target closed"}}],
    [{"result": {}}, {"result": {}}, {"result": {"result": {"value": False}}}],
])
def test_cdp_failure_or_hidden_tab_cannot_report_success(responses):
    client = ChromeDebugClient("http://localhost:9445")
    client._connect_cdp = Mock(return_value=Mock())
    client._send_cdp_command = Mock(side_effect=responses)
    assert not client.focus_boss_tab(page())
    client._connect_cdp.return_value.close.assert_called_once()


def test_tab_disappears_during_focus(connection):
    desk, client = connection
    client.list_pages.side_effect = [[page()], [], [page(key="new")]]
    client.focus_boss_tab.side_effect = [ConnectionResetError(), True]
    assert desk.connect_browser()["opened"]
    client.open_recommend_tab.assert_called_once()
    desk.launch_browser.assert_not_called()


def test_demo_does_not_access_real_chrome(connection):
    desk, client = connection
    desk.demo = True
    with pytest.raises(ValueError, match="离线演示"):
        desk.connect_browser()
    client.list_pages.assert_not_called()
    desk.launch_browser.assert_not_called()
