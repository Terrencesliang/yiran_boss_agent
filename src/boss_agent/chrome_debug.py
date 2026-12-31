from __future__ import annotations

import base64
import json
# 导入数学库，用于计算拟人鼠标轨迹步数与曲线插值
import math
import os
# 导入随机数库，用于生成拟人落点偏移、轨迹扰动与操作停顿
import random
import re
import shutil
import struct
import subprocess
# 导入系统平台标识，用于按操作系统定位本地 Tesseract 可执行文件
import sys
import tempfile
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from io import BytesIO
from pathlib import Path
import threading
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote, urljoin, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4
from websocket import WebSocketException, create_connection

from boss_agent.contact_policy import CONFIRMED_CONTACT_STATES, blocked_contact
from boss_agent.job_agent import analyze_job_for_communication

# 定义 BOSS 岗位状态优先级，用于在同名岗位去重时优先保留更活跃的状态
BOSS_JOB_STATE_PRIORITY = (
    "open",
    "reviewing",
    "pending",
    "rejected",
    "closed",
    "expired",
    "unknown",
    "delete",
)


def normalize_boss_job_state(status_text: str, status_class: str = "") -> str:
    """将 BOSS 职位管理页的中文状态文案或样式类名归一化为英文枚举值。"""
    # 清洗状态文案中的多余空白字符
    text = " ".join(str(status_text or "").split())
    # 清洗样式类名字符串
    css_class = str(status_class or "")
    # 匹配开放中状态
    if "开放中" in text or "status-opening" in css_class:
        return "open"
    # 匹配审核未通过状态，需置于审核中之前避免误匹配
    if "审核未通过" in text or "未通过" in text or "status-reject" in css_class:
        return "rejected"
    # 匹配审核中状态
    if "审核中" in text or "status-audit" in css_class or "status-review" in css_class:
        return "reviewing"
    # 匹配待开放状态
    if "待开放" in text or "status-wait-open" in css_class:
        return "pending"
    # 匹配已关闭状态
    if "已关闭" in text or "status-close" in css_class:
        return "closed"
    # 匹配已失效状态
    if "已失效" in text or "status-invalid" in css_class:
        return "expired"
    # 未匹配到已知状态时返回 unknown
    return "unknown"


def format_boss_job_display_name(title: str, city: str = "", salary: str = "") -> str:
    """按 BOSS 推荐牛人下拉列表一致的格式拼接岗位展示名。"""
    # 归一化岗位标题空白
    clean_title = " ".join(str(title or "").split())
    # 归一化城市名空白
    clean_city = " ".join(str(city or "").split())
    # 去掉薪资后缀中的多薪标识（如 ·13薪）以对齐推荐牛人下拉文本
    base_salary = re.sub(r"[·•]\s*\d+\s*薪$", "", " ".join(str(salary or "").split())).strip()
    # 组装城市与基础薪资后缀
    meta = " ".join(part for part in (clean_city, base_salary) if part)
    # 若存在城市或薪资信息则按“岗位名 _ 城市 薪资”格式拼接
    if meta:
        return f"{clean_title} _ {meta}"
    # 缺失附加信息时直接返回岗位标题
    return clean_title


def match_recommend_job_to_management(
    recommend_text: str,
    management_jobs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """将推荐牛人下拉列表中的岗位选项匹配到职位管理页采集到的岗位记录。"""
    # 归一化推荐页下拉文本
    target = " ".join(str(recommend_text or "").split())
    # 文本为空时直接返回空匹配
    if not target:
        return None
    # 建立状态优先级索引，同名岗位优先命中更活跃的状态
    priority_rank = {state: idx for idx, state in enumerate(BOSS_JOB_STATE_PRIORITY)}
    # 先按完整展示名进行精确匹配
    exact_matches = [
        item for item in management_jobs
        if " ".join(str(item.get("displayName") or "").split()) == target
    ]
    # 命中精确匹配时按状态优先级返回首项
    if exact_matches:
        return min(exact_matches, key=lambda item: priority_rank.get(str(item.get("state") or "unknown"), 99))
    # 拆分推荐页“岗位名 _ 城市 薪资”结构用于兜底匹配
    parts = target.split(" _ ", 1)
    # 提取岗位标题
    rec_title = parts[0].strip()
    # 提取城市与薪资附加信息
    rec_meta = parts[1].strip() if len(parts) > 1 else ""
    # 按标题一致且城市兼容的规则筛选候选记录
    fuzzy_matches = [
        item for item in management_jobs
        if " ".join(str(item.get("title") or "").split()) == rec_title
        and (not item.get("city") or not rec_meta or str(item["city"]) in rec_meta)
    ]
    # 命中兜底匹配时按状态优先级返回首项
    if fuzzy_matches:
        return min(fuzzy_matches, key=lambda item: priority_rank.get(str(item.get("state") or "unknown"), 99))
    # 均未命中时返回空
    return None



class ChromeDebugClient:
    # 记录已确认不支持图片输入的接口与模型，避免后续简历反复撞 400/404/422
    _UNSUPPORTED_VISION_ENDPOINTS: set[tuple[str, str]] = set()
    _UNSUPPORTED_VISION_LOCK = threading.Lock()

    def __init__(self, endpoint: str, mock_dir: Path | None = None) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.mock_dir = mock_dir
        self._message_id = 0
        self._mock_current_candidate_id = ""
        self._chat_page_id: str | None = None
        self._recommend_page_id: str | None = None
        self._mock_recommend_viewport = 0
        self._recommend_binding_token: str | None = None
        self._recommend_focus_socket = None
        # 记录上一次 CDP 鼠标停放坐标，用于生成连续的拟人移动轨迹
        self._cursor_position: tuple[float, float] | None = None
        self._vision_budget_lock = threading.Lock()
        self._vision_failures = 0
        self._vision_circuit_open = False

    @staticmethod
    def _connect_cdp(websocket_url: str, timeout: float = 5):
        # 禁止 websocket-client 自动附带 Origin 头，使移除 --remote-allow-origins=* 后后端仍可直连 Chrome
        return create_connection(websocket_url, timeout=timeout, suppress_origin=True)

    def version(self) -> dict[str, Any]:
        return self._get_json("/json/version", "version.json")

    def list_pages(self) -> list[dict[str, Any]]:
        payload = self._get_json("/json/list", "list.json")
        if not isinstance(payload, list):
            raise TypeError("Expected list payload from /json/list")
        return payload

    _CHAT_PAGE_RETRY_SECONDS = 3.0
    _CHAT_PAGE_RETRY_INTERVAL = 0.3
    # BOSS 招聘者端同账号下会互相踢出的工作页路径
    _BOSS_WORKSPACE_PATHS = frozenset({
        "/web/chat/recommend",
        "/web/boss/recommend",
        "/web/chat/index",
        "/web/chat/job/list",
    })

    @staticmethod
    def _is_zhipin_page(page: dict[str, Any]) -> bool:
        url = urlsplit(page.get("url", ""))
        return (
            page.get("type") == "page"
            and url.scheme == "https"
            and url.hostname in {"www.zhipin.com", "zhipin.com"}
        )

    @classmethod
    def _is_zhipin_workspace_path(cls, path: str) -> bool:
        return path.rstrip("/") in cls._BOSS_WORKSPACE_PATHS

    @staticmethod
    def _is_zhipin_job_editor_path(path: str) -> bool:
        normalized = path.rstrip("/").lower()
        return normalized.startswith("/web/chat/job/edit") or normalized.startswith("/web/chat/job/add")

    @classmethod
    def _zhipin_page_paths(cls, pages: list[dict[str, Any]]) -> list[str]:
        return [
            urlsplit(page.get("url", "")).path.rstrip("/") or "/"
            for page in pages
            if cls._is_zhipin_page(page)
        ]

    @staticmethod
    def _is_zhipin_auth_or_verify_path(path: str) -> bool:
        lowered = path.lower()
        return lowered.startswith("/web/user") or "/login" in lowered or "/verify" in lowered

    def _consolidate_zhipin_workspace_tabs(
        self,
        keep_tab_id: str | None,
        pages: list[dict[str, Any]] | None = None,
    ) -> list[str]:
        """仅关闭多余的 BOSS 工作页标签，避免互踢且不误关编辑页、登录页或非 BOSS 页面。"""
        if self.mock_dir is not None or not keep_tab_id:
            return []
        current_pages = pages if pages is not None else self.list_pages()
        closed: list[str] = []
        for page in current_pages:
            if not self._is_zhipin_page(page):
                continue
            tab_id = page.get("id")
            if not tab_id or tab_id == keep_tab_id:
                continue
            path = urlsplit(page.get("url", "")).path.rstrip("/")
            if self._is_zhipin_workspace_path(path):
                self._close_debug_tab(tab_id)
                closed.append(tab_id)
        return closed

    def _navigate_tab(self, websocket_url: str, target_url: str, *, bring_to_front: bool = False) -> None:
        with closing(self._connect_cdp(websocket_url, timeout=10)) as ws:
            if bring_to_front:
                self._send_cdp_command(ws, "Page.bringToFront", {})
            self._send_cdp_command(ws, "Page.navigate", {"url": target_url})

    def _pick_reusable_zhipin_tab(
        self,
        pages: list[dict[str, Any]],
        accept_paths: set[str],
    ) -> dict[str, Any] | None:
        """按“已在目标页 > 其他工作页 > 普通 BOSS 页 > 登录页”顺序挑选单标签复用目标，避开职位编辑页。"""
        zhipin_pages = [
            page for page in pages
            if self._is_zhipin_page(page) and page.get("webSocketDebuggerUrl")
        ]
        if not zhipin_pages:
            return None
        for page in zhipin_pages:
            if urlsplit(page.get("url", "")).path.rstrip("/") in accept_paths:
                return page
        for page in zhipin_pages:
            if self._is_zhipin_workspace_path(urlsplit(page.get("url", "")).path):
                return page
        for page in zhipin_pages:
            path = urlsplit(page.get("url", "")).path.rstrip("/")
            if not self._is_zhipin_auth_or_verify_path(path) and not self._is_zhipin_job_editor_path(path):
                return page
        for page in zhipin_pages:
            path = urlsplit(page.get("url", "")).path.rstrip("/")
            if not self._is_zhipin_job_editor_path(path):
                return page
        return None

    def _ensure_single_zhipin_tab(
        self,
        target_path: str,
        *,
        accept_paths: set[str] | None = None,
        bring_to_front: bool = False,
    ) -> dict[str, Any]:
        """复用唯一 BOSS 标签页跳转到目标路径并收敛多余工作页；无可用 BOSS 标签时才新建。"""
        endpoint = urlsplit(self.endpoint)
        if endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("自动打开 BOSS 页面需要本机 Chrome 调试连接")

        accepted = {path.rstrip("/") for path in (accept_paths or {target_path}) if path}
        pages = self.list_pages()
        chosen = self._pick_reusable_zhipin_tab(pages, accepted)
        if chosen is not None:
            tab_id = chosen.get("id")
            previous_url = chosen.get("url", "")
            previous_path = urlsplit(previous_url).path.rstrip("/")
            self._consolidate_zhipin_workspace_tabs(tab_id, pages)
            navigated = previous_path not in accepted
            if navigated:
                self._navigate_tab(
                    chosen["webSocketDebuggerUrl"],
                    "https://www.zhipin.com" + target_path,
                    bring_to_front=bring_to_front,
                )
            elif bring_to_front:
                with closing(self._connect_cdp(chosen["webSocketDebuggerUrl"], timeout=10)) as ws:
                    self._send_cdp_command(ws, "Page.bringToFront", {})
            return {
                "tab_id": tab_id,
                "page": chosen,
                "previous_url": previous_url,
                "previous_path": previous_path,
                "navigated": navigated,
                "created": False,
            }

        created_tab_id = self._open_zhipin_tab(target_path)
        return {
            "tab_id": created_tab_id,
            "page": None,
            "previous_url": "",
            "previous_path": "",
            "navigated": False,
            "created": True,
        }

    def navigate_boss_tab(
        self,
        page: dict[str, Any],
        path: str = "/web/chat/recommend",
        *,
        pages: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """在已有的 BOSS 标签页上原地跳转到目标工作页并收敛多余工作页。"""
        endpoint = urlsplit(self.endpoint)
        if self.mock_dir or endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("打开 BOSS 需要本机 Chrome 调试连接")
        ws_url = page.get("webSocketDebuggerUrl")
        if not self._is_zhipin_page(page) or not ws_url:
            raise ValueError("当前标签页不支持跳转到 BOSS 页面")
        tab_id = page.get("id")
        self._consolidate_zhipin_workspace_tabs(tab_id, pages)
        self._navigate_tab(ws_url, "https://www.zhipin.com" + path, bring_to_front=True)
        return tab_id

    def open_recommend_tab(self) -> str:
        """在当前没有可复用 BOSS 标签页时，在本机实例中新建推荐页入口。"""
        endpoint = urlsplit(self.endpoint)
        if self.mock_dir or endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("打开 BOSS 需要本机 Chrome 调试连接")
        request = Request(f"{self.endpoint}/json/new?https://www.zhipin.com/web/chat/recommend", method="PUT")
        with urlopen(request, timeout=2) as response:
            tab = json.load(response)
        if not isinstance(tab, dict) or not isinstance(tab.get("id"), str) or not tab["id"]:
            raise OSError("Chrome 未返回新标签页标识")
        return tab["id"]

    def focus_boss_tab(self, page: dict[str, Any]) -> bool:
        """恢复最小化的目标窗口，核对置前后实际加载的页面。"""
        if not self._is_zhipin_page(page) or not page.get("webSocketDebuggerUrl"):
            return False
        with closing(self._connect_cdp(page["webSocketDebuggerUrl"], timeout=2)) as ws:
            window = self._send_cdp_command(ws, "Browser.getWindowForTarget", {}).get("result", {})
            if window.get("bounds", {}).get("windowState") == "minimized":
                restored = self._send_cdp_command(ws, "Browser.setWindowBounds", {
                    "windowId": window["windowId"], "bounds": {"windowState": "normal"},
                })
                if "error" in restored:
                    return False
            if "error" in self._send_cdp_command(ws, "Page.bringToFront", {}):
                return False
            # 重定向期间标签可能仍显示推荐页地址，不能据此认定已打开。
            url = urlsplit(page["url"])
            expected = json.dumps(url.scheme + "://" + url.netloc + url.path)
            check = self._send_cdp_command(ws, "Runtime.evaluate", {
                "expression": "document.visibilityState === 'visible' && document.hasFocus() && "
                              "document.readyState !== 'loading' && location.origin + location.pathname === " + expected,
                "returnByValue": True,
            })
            return check.get("result", {}).get("result", {}).get("value") is True

    def switch_login_to_sms(self, page: dict[str, Any], *, allow_switch: bool = True) -> dict[str, Any]:
        """在 BOSS 登录页关闭遮挡提示并切换到手机号短信验证码登录。"""
        if not self._is_zhipin_page(page) or not page.get("webSocketDebuggerUrl"):
            return {"ready": False, "reason": "not_zhipin_page"}
        with closing(self._connect_cdp(page["webSocketDebuggerUrl"], timeout=2)) as ws:
            response = self._send_cdp_command(ws, "Runtime.evaluate", {
                "expression": build_switch_login_to_sms_expression(allow_switch=allow_switch),
                "returnByValue": True,
            })
        if "error" in response:
            return {"ready": False, "reason": "cdp_error"}
        raw = response.get("result", {}).get("result", {}).get("value")
        if not isinstance(raw, str):
            return {"ready": False, "reason": "invalid_payload"}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {"ready": False, "reason": "invalid_payload"}

    def _chat_pages(self, pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # 同一任务始终操作同一个标签页，关闭后不能接管其他会话。
        if self._chat_page_id is None:
            return [page for page in pages if self._is_zhipin_page(page)]
        for page in pages:
            if (page.get("id") or page.get("webSocketDebuggerUrl")) == self._chat_page_id:
                return [page]
        return []

    def ensure_chat_page(self, timeout: float = 15) -> bool:
        if self.mock_dir is not None:
            return True
        endpoint = urlsplit(self.endpoint)
        if endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("自动打开沟通页需要本机 Chrome 调试连接")
        path = "/web/chat/index"
        target = "https://www.zhipin.com" + path
        all_pages = self.list_pages()
        pages = [page for page in self._chat_pages(all_pages) if page.get("webSocketDebuggerUrl")]
        if self._chat_page_id and not pages:
            raise ValueError("当前任务使用的 BOSS 沟通标签页已关闭或不可用")
        chat = next((page for page in pages if self._is_zhipin_page(page)
                     and urlsplit(page["url"]).path.rstrip("/") == path), None)
        # 避免误用其他标签页上的登录或验证页面。
        existing = chat or next((page for page in pages if self._is_zhipin_page(page)
                                 and not self._is_zhipin_auth_or_verify_path(urlsplit(page["url"]).path)
                                 and not self._is_zhipin_job_editor_path(urlsplit(page["url"]).path)), None)
        if existing:
            self._consolidate_zhipin_workspace_tabs(existing.get("id"), all_pages)
            with closing(self._connect_cdp(existing["webSocketDebuggerUrl"], timeout=10)) as connection:
                self._send_cdp_command(connection, "Page.bringToFront", {})
                if chat is None:
                    self._send_cdp_command(connection, "Page.navigate", {"url": target})
        elif self._chat_page_id:
            raise ValueError("BOSS 沟通页已离开工作页面，请检查登录或安全验证页")
        else:
            request = Request(f"{self.endpoint}/json/new?{quote(target, safe=':/')}", method="PUT")
            with urlopen(request, timeout=5) as response:
                existing = json.load(response)
        self._chat_page_id = existing.get("id") or existing.get("webSocketDebuggerUrl")
        if not self._chat_page_id:
            raise ValueError("无法确认新建的 BOSS 沟通标签页")

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            tabs = self._chat_pages(self.list_pages())
            if not tabs:
                raise ValueError("当前任务使用的 BOSS 沟通标签页已关闭")
            page = tabs[0]
            if self._is_zhipin_page(page):
                current_path = urlsplit(page["url"]).path.rstrip("/")
                if self._is_zhipin_auth_or_verify_path(current_path):
                    raise ValueError("BOSS 沟通页已跳转至登录或安全验证页，请在浏览器完成登录或验证后重试")
                if current_path == path and page.get("webSocketDebuggerUrl"):
                    state = self._chat_job_filter_state(page["webSocketDebuggerUrl"])
                    if state.get("trigger") or state.get("selected"):
                        with closing(self._connect_cdp(page["webSocketDebuggerUrl"])) as connection:
                            self._send_cdp_command(connection, "Page.bringToFront", {})
                        return True
            time.sleep(0.3)
        return False

    def ensure_recommend_page(self, url_contains: str = "/web/chat/recommend", timeout: float = 10) -> bool:
        """检测浏览器是否已在「推荐牛人」页，不在则跳转过去并等待页面就绪。

        仅针对本机 Chrome 调试连接（127.0.0.1/localhost/::1）。复用已有标签页优先，
        避免反复新开标签；跳转采用 CDP Page.navigate 而非脚本直连，节奏与人工一致。
        """
        if self.mock_dir is not None:
            return True
        endpoint = urlsplit(self.endpoint)
        if endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("自动跳转推荐页需要本机 Chrome 调试连接")

        def recommend_tabs(current_pages=None):
            source = self.list_pages() if current_pages is None else current_pages
            return [page for page in source
                    if page.get("type") == "page"
                    and (url := urlsplit(page.get("url", ""))).scheme == "https"
                    and url.hostname in {"www.zhipin.com", "zhipin.com"}
                    and url.path.rstrip("/") in {"/web/chat/recommend", "/web/boss/recommend"}]

        pages = self.list_pages()
        tabs = recommend_tabs(pages)
        target = "https://www.zhipin.com" + url_contains
        if tabs:
            # 已有推荐页时仍收敛重复推荐页及其他互踢工作页，避免 pin_recommend_page 报错或双页互踢
            self._consolidate_zhipin_workspace_tabs(tabs[0].get("id"), pages)
        else:
            # 优先复用已有 BOSS 标签页原地导航并收敛多余工作页，避免并存多标签触发互踢
            existing = self._pick_reusable_zhipin_tab(pages, {"/web/chat/recommend", "/web/boss/recommend"})
            ws_url = existing.get("webSocketDebuggerUrl") if existing else None
            if existing and ws_url:
                self._consolidate_zhipin_workspace_tabs(existing.get("id"), pages)
                self._navigate_tab(ws_url, target)
            else:
                with urlopen(Request(f"{self.endpoint}/json/new?{quote(target, safe=':/')}", method="PUT"), timeout=5):
                    pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            tabs = recommend_tabs()
            if tabs and tabs[0].get("webSocketDebuggerUrl"):
                return True
            time.sleep(0.4)
        return bool(recommend_tabs())

    def capture_visible_text(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return json.loads((self.mock_dir / "evaluate_chat_text.json").read_text(encoding="utf-8"))

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(() => {
  const text = document.body ? document.body.innerText : "";
  return JSON.stringify({
    title: document.title,
    text,
    url: location.href
  });
})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        runtime_result = response.get("result", {}).get("result", {})
        if "exceptionDetails" in response.get("result", {}) or "value" not in runtime_result:
            raise RuntimeError(f"Chrome Runtime.evaluate failed: {response}")
        result = runtime_result["value"]
        payload = json.loads(result)
        return {
            "title": payload.get("title", page.get("title", "")),
            "text": payload.get("text", ""),
            "url": payload.get("url", page.get("url", "")),
        }

    def capture_conversation(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            fixture_name = "hr_conversation_structured.json" if url_contains and "/web/chat/index" in url_contains else "conversation_structured.json"
            return json.loads((self.mock_dir / fixture_name).read_text(encoding="utf-8"))

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = build_capture_conversation_expression()

        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        runtime_result = response.get("result", {}).get("result", {})
        if "exceptionDetails" in response.get("result", {}) or "value" not in runtime_result:
            raise RuntimeError(f"Chrome Runtime.evaluate failed: {response}")
        result = runtime_result["value"]
        if isinstance(result, dict):
            return result
        return json.loads(result)

    def fill_chat_input(self, body: str, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "filled": True,
                "selector": ".chat-input",
                "body": body,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        escaped_body = json.dumps(body, ensure_ascii=False)
        expression = f"""
(() => {{
  const selectors = ['.chat-input', '.boss-chat-editor-input', '[contenteditable=\"true\"]'];
  const el = selectors.map((selector) => document.querySelector(selector)).find(Boolean);
  if (!el) {{
    return JSON.stringify({{"filled": false, "selector": selectors.join(', '), "reason": "not_found"}});
  }}
  el.focus();
  el.innerHTML = '';
  el.textContent = {escaped_body};
  el.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertText', data: {escaped_body} }}));
  return JSON.stringify({{"filled": true, "selector": selectors.find((selector) => document.querySelector(selector) === el) || 'dynamic', "body": {escaped_body}}});
}})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        runtime_result = response.get("result", {}).get("result", {})
        if "value" not in runtime_result:
            return {
                "filled": False,
                "selector": ".chat-input",
                "body": body,
                "reason": "runtime_evaluate_no_value",
                "response": response,
            }
        result = runtime_result["value"]
        if isinstance(result, dict):
            return result
        return json.loads(result)

    def click_resume_consent(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "clicked": True,
                "selector": ".op a.btn",
                "text": "同意",
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(() => {
  const candidates = Array.from(document.querySelectorAll('.op a.btn, a.btn, button'))
    .filter((el) => (el.innerText || '').trim() === '同意');
  const target = candidates[0];
  if (!target) {
    return JSON.stringify({clicked: false, selector: '.op a.btn', text: '同意', reason: 'not_found'});
  }
  target.click();
  return JSON.stringify({clicked: true, selector: '.op a.btn', text: '同意'});
})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        runtime_result = response.get("result", {}).get("result", {})
        if "value" not in runtime_result:
            return {
                "clicked": False,
                "selector": ".op a.btn",
                "text": "同意",
                "reason": "runtime_evaluate_no_value",
                "response": response,
            }
        result = runtime_result["value"]
        if isinstance(result, dict):
            return result
        return json.loads(result)

    def detect_resume_consent_prompt(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            fixture = self.mock_dir / "resume_consent_prompt.json"
            if fixture.exists():
                return json.loads(fixture.read_text(encoding="utf-8"))
            return {
                "visible": False,
                "text": "",
                "hasAgreeButton": False,
                "hasRejectButton": False,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(() => {
  const text = (el) => el ? (el.innerText || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none';
  };
  const agreeButton = Array.from(document.querySelectorAll('.op a.btn, a.btn, button'))
    .find((el) => text(el) === '同意' && isVisible(el));
  const rejectButton = Array.from(document.querySelectorAll('.op a.btn, a.btn, button'))
    .find((el) => text(el) === '拒绝' && isVisible(el));
  const container = agreeButton?.closest('.item-resume, .message-item, .op') || rejectButton?.closest('.item-resume, .message-item, .op');
  const containerText = text(container);
  const promptVisible = Boolean(
    (agreeButton && rejectButton)
    || containerText.includes('对方想发送附件简历给您，您是否同意')
  );
  return JSON.stringify({
    visible: promptVisible,
    text: containerText,
    hasAgreeButton: Boolean(agreeButton),
    hasRejectButton: Boolean(rejectButton)
  });
})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True},
            )
        finally:
            ws.close()

        runtime_result = response.get("result", {}).get("result", {})
        if "value" not in runtime_result:
            return {
                "visible": False,
                "text": "",
                "hasAgreeButton": False,
                "hasRejectButton": False,
                "reason": "runtime_evaluate_no_value",
                "response": response,
            }
        result = runtime_result["value"]
        if isinstance(result, dict):
            return result
        return json.loads(result)

    def capture_attachment_preview_link(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return json.loads((self.mock_dir / "attachment_link.json").read_text(encoding="utf-8"))

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            self._send_cdp_command(ws, "Network.enable", {})
            response = self._send_cdp_command(
                ws,
                "Runtime.evaluate",
                {"expression": build_attachment_preview_probe_expression(), "returnByValue": True},
            )
            probe = json.loads(response["result"]["result"]["value"])
            if not probe.get("found"):
                return {
                    "type": "attachment_preview",
                    "previewUrl": "",
                    "viewerUrl": "",
                    "checkUrl": "",
                }
            end = time.time() + 5
            found: dict[str, Any] = {
                "type": "attachment_preview",
                "previewUrl": "",
                "viewerUrl": "",
                "checkUrl": "",
            }
            if probe.get("alreadyOpen"):
                found["previewUrl"] = "already_open"
            ws.settimeout(0.5)
            while time.time() < end:
                try:
                    raw = ws.recv()
                except Exception:
                    continue
                message = json.loads(raw)
                if message.get("method") != "Network.requestWillBeSent":
                    continue
                request = message["params"]["request"]
                url = request.get("url", "")
                if "preview/check.json" in url:
                    found["checkUrl"] = url
                elif "pdf-viewer-b" in url:
                    found["viewerUrl"] = url
                elif "preview4boss" in url:
                    found["previewUrl"] = url
                if found["previewUrl"] and found["viewerUrl"] and found["checkUrl"]:
                    break
            return found
        finally:
            ws.close()

    def capture_inbox(self, url_contains: str | None = None, filter_label: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            fixture_name = "inbox_all_today.json" if filter_label == "全部" else "inbox_unread.json"
            return json.loads((self.mock_dir / fixture_name).read_text(encoding="utf-8"))

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(() => {
  const text = (node) => node ? (node.innerText || '').trim() : '';
  const filterTabs = Array.from(document.querySelectorAll('.chat-message-filter-left span')).map((el) => ({
    label: text(el),
    active: el.classList.contains('active')
  }));
  const activeFilter = filterTabs.find((item) => item.active)?.label || '';
  const items = Array.from(document.querySelectorAll('.user-list [role="listitem"] .geek-item')).map((el) => ({
    dataId: el.getAttribute('data-id') || '',
    unreadCount: text(el.querySelector('.badge-count')),
    time: text(el.querySelector('.title .time')),
    candidateName: text(el.querySelector('.geek-name')),
    jobTitle: text(el.querySelector('.source-job')),
    summary: text(el.querySelector('.desc')) || text(el.querySelector('.text.uid')).split('\\n').slice(-1)[0] || '',
    selected: el.classList.contains('selected') || !!el.closest('.geek-item-wrap.selected')
  })).filter((item) => item.dataId);

  return JSON.stringify({
    title: document.title,
    url: location.href,
    activeFilter,
    filterTabs,
    count: items.length,
    conversations: items
  });
})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True},
            )
        finally:
            ws.close()

        result = response["result"]["result"]["value"]
        payload = json.loads(result)
        if filter_label:
            payload["activeFilter"] = filter_label
        return payload

    def capture_unread_inbox(self, url_contains: str | None = None) -> dict[str, Any]:
        return self.capture_inbox(url_contains=url_contains, filter_label="未读")

    def capture_inbox_scrolled(
        self,
        url_contains: str | None = None,
        filter_label: str | None = None,
        max_items: int = 200,
        max_scrolls: int = 20,
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            payload = self.capture_inbox(url_contains=url_contains, filter_label=filter_label)
            payload["scrollCapture"] = {
                "enabled": True,
                "maxItems": max_items,
                "maxScrolls": max_scrolls,
                "scrolls": 0,
                "exhausted": True,
            }
            payload["count"] = len(payload.get("conversations", []))
            return payload

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = f"""
(async () => {{
  const maxItems = {int(max_items)};
  const maxScrolls = {int(max_scrolls)};
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (node) => node ? (node.innerText || '').trim() : '';
  const collect = () => Array.from(document.querySelectorAll('.user-list [role="listitem"] .geek-item')).map((el) => ({{
    dataId: el.getAttribute('data-id') || '',
    unreadCount: text(el.querySelector('.badge-count')),
    time: text(el.querySelector('.title .time')),
    candidateName: text(el.querySelector('.geek-name')),
    jobTitle: text(el.querySelector('.source-job')),
    summary: text(el.querySelector('.desc')) || text(el.querySelector('.text.uid')).split('\\n').slice(-1)[0] || '',
    selected: el.classList.contains('selected') || !!el.closest('.geek-item-wrap.selected')
  }})).filter((item) => item.dataId);
  const findScroller = () => {{
    const firstItem = document.querySelector('.user-list [role="listitem"] .geek-item');
    const candidates = Array.from(document.querySelectorAll('.user-list, .user-list *, .chat-conversation, .chat-conversation *'))
      .filter((el) => el.scrollHeight > el.clientHeight + 8 && (!firstItem || el.contains(firstItem)));
    candidates.sort((a, b) => (b.clientHeight * b.clientWidth) - (a.clientHeight * a.clientWidth));
    return candidates[0] || document.querySelector('.user-list') || null;
  }};
  const filterTabs = Array.from(document.querySelectorAll('.chat-message-filter-left span')).map((el) => ({{
    label: text(el),
    active: el.classList.contains('active')
  }}));
  const activeFilter = filterTabs.find((item) => item.active)?.label || '';
  const scroller = findScroller();
  const byId = new Map();
  let scrolls = 0;
  let exhausted = true;
  if (scroller) {{
    scroller.scrollTop = 0;
    await wait(350);
  }}
  for (;;) {{
    for (const item of collect()) {{
      if (!byId.has(item.dataId)) byId.set(item.dataId, item);
    }}
    if (!scroller || byId.size >= maxItems || scrolls >= maxScrolls) {{
      exhausted = !scroller || (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 8);
      break;
    }}
    const beforeTop = scroller.scrollTop;
    scroller.scrollTop = Math.min(scroller.scrollHeight, scroller.scrollTop + Math.max(120, Math.floor(scroller.clientHeight * 0.85)));
    scrolls += 1;
    await wait(450);
    const atBottom = scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 8;
    if (atBottom || scroller.scrollTop === beforeTop) {{
      for (const item of collect()) {{
        if (!byId.has(item.dataId)) byId.set(item.dataId, item);
      }}
      exhausted = true;
      break;
    }}
  }}
  const conversations = Array.from(byId.values()).slice(0, maxItems);
  return JSON.stringify({{
    title: document.title,
    url: location.href,
    activeFilter,
    filterTabs,
    count: conversations.length,
    conversations,
    scrollCapture: {{
      enabled: true,
      maxItems,
      maxScrolls,
      scrolls,
      exhausted,
      scrollTop: scroller ? scroller.scrollTop : 0,
      scrollHeight: scroller ? scroller.scrollHeight : 0,
      clientHeight: scroller ? scroller.clientHeight : 0
    }}
  }});
}})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        payload = json.loads(response["result"]["result"]["value"])
        if filter_label:
            payload["activeFilter"] = filter_label
        return payload

    def capture_unread_inbox_scrolled(
        self,
        url_contains: str | None = None,
        max_items: int = 200,
        max_scrolls: int = 20,
    ) -> dict[str, Any]:
        return self.capture_inbox_scrolled(
            url_contains=url_contains,
            filter_label="\u672a\u8bfb",
            max_items=max_items,
            max_scrolls=max_scrolls,
        )

    def open_conversation(
        self,
        data_id: str | None = None,
        candidate_name: str | None = None,
        url_contains: str | None = None,
        max_scrolls: int = 20,
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            return json.loads((self.mock_dir / "open_conversation.json").read_text(encoding="utf-8"))

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        escaped_data_id = json.dumps(data_id or "", ensure_ascii=False)
        escaped_name = json.dumps(candidate_name or "", ensure_ascii=False)
        expression = f"""
(async () => {{
  const maxScrolls = {int(max_scrolls)};
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (node) => node ? (node.innerText || '').trim() : '';
  const findTarget = () => {{
    const items = Array.from(document.querySelectorAll('.user-list [role="listitem"] .geek-item'));
    return items.find((el) => {{
      const currentDataId = el.getAttribute('data-id') || '';
      const currentName = text(el.querySelector('.geek-name'));
      if ({escaped_data_id} && currentDataId === {escaped_data_id}) return true;
      if (!{escaped_data_id} && {escaped_name} && currentName === {escaped_name}) return true;
      return false;
    }});
  }};
  const findScroller = () => {{
    const firstItem = document.querySelector('.user-list [role="listitem"] .geek-item');
    const candidates = Array.from(document.querySelectorAll('.user-list, .user-list *, .chat-conversation, .chat-conversation *'))
      .filter((el) => el.scrollHeight > el.clientHeight + 8 && (!firstItem || el.contains(firstItem)));
    candidates.sort((a, b) => (b.clientHeight * b.clientWidth) - (a.clientHeight * a.clientWidth));
    return candidates[0] || document.querySelector('.user-list') || null;
  }};
  const scroller = findScroller();
  let target = findTarget();
  let scrolls = 0;
  while (!target && scroller && scrolls < maxScrolls) {{
    const beforeTop = scroller.scrollTop;
    scroller.scrollTop = Math.min(scroller.scrollHeight, scroller.scrollTop + Math.max(120, Math.floor(scroller.clientHeight * 0.85)));
    scrolls += 1;
    await wait(450);
    target = findTarget();
    if (scroller.scrollTop === beforeTop || scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 8) break;
  }}
  if (!target) {{
    return JSON.stringify({{ opened: false, reason: 'not_found', scrolls }});
  }}
  target.scrollIntoView({{ block: 'center' }});
  target.click();
  return JSON.stringify({{
    opened: true,
    dataId: target.getAttribute('data-id') || '',
    candidateName: text(target.querySelector('.geek-name')),
    jobTitle: text(target.querySelector('.source-job')),
    scrolls
  }});
}})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        result = response["result"]["result"]["value"]
        return json.loads(result)

    def wait_for_conversation_ready(
        self,
        expected_candidate_name: str | None = None,
        expected_job_title: str | None = None,
        url_contains: str | None = None,
        timeout_seconds: float = 6.0,
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            fixture = self.mock_dir / "conversation_ready.json"
            if fixture.exists():
                return json.loads(fixture.read_text(encoding="utf-8"))
            return {
                "ready": True,
                "candidateMatched": True,
                "jobMatched": True,
                "hasMessages": True,
                "conversation": self.capture_conversation(url_contains=url_contains),
            }

        deadline = time.time() + timeout_seconds
        latest: dict[str, Any] = {}
        expected_candidate_name = (expected_candidate_name or "").strip()
        expected_job_title = (expected_job_title or "").strip()

        while time.time() < deadline:
            latest = self.capture_conversation(url_contains=url_contains)
            actual_candidate = (latest.get("candidateName") or "").strip()
            actual_job = (latest.get("jobTitle") or "").strip()
            messages = latest.get("messages", [])
            candidate_matched = (not expected_candidate_name) or actual_candidate == expected_candidate_name
            job_matched = (not expected_job_title) or actual_job == expected_job_title
            has_messages = bool(messages)
            not_placeholder = bool(actual_candidate) and actual_candidate != "\u5728\u7ebf\u7b80\u5386"

            if candidate_matched and job_matched and not_placeholder and (has_messages or bool(actual_job)):
                return {
                    "ready": True,
                    "candidateMatched": candidate_matched,
                    "jobMatched": job_matched,
                    "hasMessages": has_messages,
                    "conversation": latest,
                }
            time.sleep(0.5)

        actual_candidate = (latest.get("candidateName") or "").strip()
        actual_job = (latest.get("jobTitle") or "").strip()
        messages = latest.get("messages", [])
        return {
            "ready": False,
            "candidateMatched": (not expected_candidate_name) or actual_candidate == expected_candidate_name,
            "jobMatched": (not expected_job_title) or actual_job == expected_job_title,
            "hasMessages": bool(messages),
            "conversation": latest,
        }

    def switch_message_filter(self, label: str, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "switched": True,
                "label": label,
                "selector": ".chat-message-filter-left span",
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        escaped_label = json.dumps(label, ensure_ascii=False)
        expression = f"""
(() => {{
  const target = Array.from(document.querySelectorAll('.chat-message-filter-left span'))
    .find((el) => ((el.innerText || '').trim() === {escaped_label}));
  if (!target) {{
    return JSON.stringify({{ switched: false, label: {escaped_label}, selector: '.chat-message-filter-left span', reason: 'not_found' }});
  }}
  target.click();
  return JSON.stringify({{ switched: true, label: {escaped_label}, selector: '.chat-message-filter-left span' }});
}})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True},
            )
        finally:
            ws.close()

        return json.loads(response["result"]["result"]["value"])

    def switch_conversation_status_tab(self, label: str, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "switched": True,
                "label": label,
                "matchedText": f"{label}(45)" if label == "\u65b0\u62db\u547c" else label,
                "selector": ".chat-message-status span",
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        escaped_label = json.dumps(label, ensure_ascii=False)
        expression = f"""
(async () => {{
  const text = (node) => node ? (node.innerText || '').trim() : '';
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none';
  }};
  const normalize = (value) => String(value || '').replace(/\\s+/g, '').replace(/[（(]\\d+[）)]/g, '');
  const targetLabel = normalize({escaped_label});
  const categories = [...document.querySelectorAll('.label-list .chat-label-item')].filter(isVisible);
  if (categories.length) {{
    const matches = categories.filter(item => normalize(text(item.querySelector('.badge .content'))) === targetLabel);
    if (matches.length !== 1) return JSON.stringify({{switched: false, reason: 'category_not_found'}});
    const category = matches[0];
    if (!category.classList.contains('selected')) {{
      category.click();
      for (let attempt = 0; attempt < 10 && !category.classList.contains('selected'); attempt++) {{
        await new Promise(resolve => setTimeout(resolve, 100));
      }}
    }}
    return JSON.stringify({{switched: category.classList.contains('selected'), label: {escaped_label}}});
  }}
  const candidates = Array.from(document.querySelectorAll(
    '.chat-message-status span, .chat-message-status a, .chat-message-status li, .chat-status span, .chat-status a, .chat-status li, .chat-tab span, .chat-tab a, .chat-tab li, span, a, li'
  )).filter(isVisible);
  const target = candidates.find((el) => normalize(text(el)) === targetLabel);
  if (!target) {{
    return JSON.stringify({{
      switched: false,
      label: {escaped_label},
      selector: '.chat-message-status span',
      reason: 'not_found',
      visibleTabs: candidates.map((el) => text(el)).filter(Boolean).slice(0, 40)
    }});
  }}
  target.click();
  return JSON.stringify({{
    switched: true,
    label: {escaped_label},
    matchedText: text(target),
    selector: '.chat-message-status span'
  }});
}})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        return json.loads(response["result"]["result"]["value"])

    def click_request_resume_button(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            fixture = self.mock_dir / "request_resume_button.json"
            if fixture.exists():
                return json.loads(fixture.read_text(encoding="utf-8"))
            return {
                "clicked": True,
                "selector": ".conversation-editor",
                "text": "\u6c42\u7b80\u5386",
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(() => {
  const text = (node) => node ? (node.innerText || node.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none';
  };
  const root = document.querySelector('.conversation-operate')
    || document.querySelector('.chat-conversation, .conversation, .chat-main, .chat-container')
    || document;
  const candidates = Array.from(root.querySelectorAll('button, a, span, div, [role="button"]'))
    .filter((el) => isVisible(el) && text(el) === '求简历');
  const target = candidates[0];
  if (!target) {
    return JSON.stringify({
      clicked: false,
      selector: '.conversation-editor',
      text: '求简历',
      reason: 'not_found',
      visibleButtons: Array.from(root.querySelectorAll('button, a, [role="button"], span'))
        .filter(isVisible)
        .map((el) => text(el))
        .filter(Boolean)
        .slice(0, 40)
    });
  }
  const rect = target.getBoundingClientRect();
  const payload = {
    clicked: true,
    selector: '.conversation-editor',
    text: text(target),
    x: rect.left + rect.width / 2,
    y: rect.top + rect.height / 2
  };
  target.dispatchEvent(new MouseEvent('mouseover', { bubbles: true, clientX: payload.x, clientY: payload.y }));
  target.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, clientX: payload.x, clientY: payload.y, button: 0 }));
  target.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: payload.x, clientY: payload.y, button: 0 }));
  target.click();
  return JSON.stringify(payload);
})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True},
            )
        finally:
            ws.close()

        payload = json.loads(response["result"]["result"]["value"])
        if payload.get("clicked") and "x" in payload and "y" in payload:
            self._dispatch_mouse_click(websocket_url, payload["x"], payload["y"])
            confirm = self._click_request_resume_confirm(websocket_url)
            payload["confirm"] = confirm
        return payload

    def _click_request_resume_confirm(self, websocket_url: str) -> dict[str, Any]:
        expression = """
(() => {
  const text = (node) => node ? (node.innerText || node.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none';
  };
  const tooltip = Array.from(document.querySelectorAll('.exchange-tooltip, .boss-popover, .popover, div'))
    .find((el) => text(el).includes('确定向牛人索取简历吗'));
  if (!tooltip) {
    return JSON.stringify({ clicked: false, reason: 'confirm_not_visible' });
  }
  const target = Array.from(tooltip.querySelectorAll('button, a, span, div, [role="button"]'))
    .filter((el) => isVisible(el) && text(el) === '确定')
    .pop();
  if (!target) {
    const rect = tooltip.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      return JSON.stringify({
        clicked: true,
        text: '确定',
        fallback: 'tooltip_rect',
        x: rect.left + rect.width * 0.82,
        y: rect.top + rect.height * 0.72
      });
    }
    return JSON.stringify({ clicked: false, reason: 'confirm_button_not_found', text: text(tooltip) });
  }
  const rect = target.getBoundingClientRect();
  return JSON.stringify({
    clicked: true,
    text: text(target),
    x: rect.left + rect.width / 2,
    y: rect.top + rect.height / 2
  });
})()
""".strip()
        deadline = time.time() + 3.0
        latest: dict[str, Any] = {"clicked": False, "reason": "confirm_not_checked"}
        while time.time() < deadline:
            latest = self._evaluate_json(websocket_url, expression, timeout=5)
            if latest.get("clicked") and "x" in latest and "y" in latest:
                self._dispatch_mouse_click(websocket_url, latest["x"], latest["y"])
                return latest
            time.sleep(0.25)
        return latest

    def capture_job_filter_options(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "selected": "全部职位",
                "opened": False,
                "options": ["全部职位", "文员 _ 珠海 5-6K"],
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        state = self._open_chat_job_menu(websocket_url)
        return {**state, "options": [option["text"] for option in state["options"]]}

    def _check_chat_tab(self, websocket_url: str) -> None:
        # 等待期间标签页可能被关闭或重定向，不能继续点击失效的页面。
        pages = self.list_pages()
        if self._chat_page_id:
            pages = [self._select_page(pages, "/web/chat/index")]
        if not any(page.get("webSocketDebuggerUrl") == websocket_url for page in pages):
            raise ValueError("当前任务使用的 BOSS 沟通标签页已关闭或不可用")

    def _check_recommend_tab(self, websocket_url: str) -> None:
        pages = self.list_pages()
        if self._recommend_page_id:
            pages = [self._select_page(pages, "/web/chat/recommend")]
        page = next((page for page in pages if page.get("webSocketDebuggerUrl") == websocket_url), None)
        if not page:
            raise ValueError("推荐牛人标签页已关闭或不可用")
        if self._is_zhipin_page(page):
            path = urlsplit(page["url"]).path.rstrip("/")
            if self._is_zhipin_auth_or_verify_path(path):
                raise ValueError("session_expired")
            if path not in {"/web/chat/recommend", "/web/boss/recommend"}:
                raise ValueError("pinned_recommendation_tab_unavailable")

    def _open_chat_job_menu(self, websocket_url: str, target: str = "", *, recommend: bool = False,
                            expected_job_id: str | None = None, exact: bool = True) -> dict[str, Any]:
        """只对确认关闭且坐标稳定的下拉框重试，展开与加载共用时间预算。"""
        started = time.monotonic()
        deadline = started + 6
        waits = (1.0, 1.5, 2.0)
        retry_at = started
        attempts = 0
        previous = None
        read_state = self._recommend_job_filter_state if recommend else self._chat_job_filter_state
        check_tab = self._check_recommend_tab if recommend else self._check_chat_tab
        while True:
            state = read_state(websocket_url)
            now = time.monotonic()
            trigger = state.get("trigger")
            options = state.get("options", [])
            ready = state.get("opened") and not state.get("loading")
            reason = None
            # 缺少预期 ID 时必须展开列表排除同名岗位，不能只凭已选文字放行。
            if (recommend and target and expected_job_id is not None and not state.get("opened")
                    and not state.get("loading") and state.get("selected") == target
                    and state.get("jobId") == expected_job_id):
                matches = []
                break
            labels = [item for item in options if not target or item["text"] == target
                      or (not exact and target in item["text"])]
            matches = [item for item in labels if expected_job_id is None or item.get("jobId") == expected_job_id]
            if ready and matches:
                break
            if state.get("opened") or state.get("loading"):
                # 展开动画和空列表加载期间再次点击会把菜单收起。
                reason = "option_not_found" if ready and options else "dropdown_loading_timeout"
                if ready and labels and not matches:
                    reason = "job_id_mismatch"
                previous = None
            elif not recommend and target == "全部职位" and state["selected"] == target:
                break
            elif not trigger:
                reason = "trigger_obstructed" if state.get("trigger_found") else "trigger_not_found"
                previous = None
            else:
                stable = previous == trigger
                previous = trigger
                reason = "dropdown_open_failed" if stable and attempts else "trigger_unstable"
                if stable and now >= retry_at:
                    if attempts == len(waits) or now >= deadline:
                        break
                    # 点击前确认窗口未最小化：最小化时 CDP 点击不生效，下拉不会展开
                    self._bring_recommend_to_front(websocket_url)
                    self._dispatch_mouse_click(websocket_url, trigger["x"], trigger["y"])
                    retry_at = time.monotonic() + waits[attempts]
                    attempts += 1
                    previous = None
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.15, remaining))
            check_tab(websocket_url)
        return {
            "selected": state.get("selected", ""), "opened": bool(state.get("opened")), "options": options,
            **({"jobId": state.get("jobId"), "matches": matches} if recommend else {}),
            "attempts": attempts, "elapsed_ms": round((time.monotonic() - started) * 1000),
            "trigger_found": bool(state.get("trigger_found", trigger)), "dropdown_opened": bool(state.get("opened")),
            "option_count": len(options), **({"reason": reason} if reason else {}),
        }

    def switch_job_filter(self, job_text: str, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "switched": True,
                "jobText": job_text,
                "selected": job_text,
                "options": ["全部职位", "文员 _ 珠海 5-6K"],
            }

        page = self._select_page(self.list_pages(), url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        target = " ".join(job_text.split())
        if not target:
            return {"switched": False, "jobText": job_text, "reason": "option_not_found"}
        state = self._open_chat_job_menu(websocket_url, target)
        options = [item["text"] for item in state["options"]]
        result = {**state, "switched": False, "jobText": job_text, "options": options}
        if state.get("reason"):
            return result
        if options.count(target) > 1:
            return {**result, "reason": "option_ambiguous"}
        if target == "全部职位" and state["selected"] == target and not state["opened"]:
            return {**result, "switched": True, "alreadySelected": True}
        if not state["selected"]:
            return {**result, "reason": "job_selection_unknown"}
        if state["selected"] == target:
            result["alreadySelected"] = True

        # 滚动后重新查找同一岗位并核对命中元素，绝不回退到旧坐标。
        for _ in range(3):
            position = self._chat_job_filter_state(websocket_url, target, reveal=True)
            if position.get("reason") == "option_ambiguous":
                return {**result, "reason": "option_ambiguous"}
            time.sleep(0.1)
            self._check_chat_tab(websocket_url)
            hit = self._chat_job_filter_state(websocket_url, target)
            if hit.get("reason") == "option_ambiguous":
                return {**result, "reason": "option_ambiguous"}
            if hit.get("ok") and position.get("x") == hit["x"] and position.get("y") == hit["y"]:
                break
        else:
            return {**result, "reason": hit.get("reason", "option_not_visible")}

        self._dispatch_mouse_click(websocket_url, hit["x"], hit["y"])
        result["clickPoint"] = {"x": hit["x"], "y": hit["y"]}
        return self._verify_job_selection(websocket_url, target, result)

    def _verify_job_selection(self, websocket_url, target, result, *, recommend=False, expected_job_id=None):
        """等菜单关闭后回读，推荐页同时校验平台岗位标识。"""
        deadline = time.monotonic() + 2
        read_state = self._recommend_job_filter_state if recommend else self._chat_job_filter_state
        check_tab = self._check_recommend_tab if recommend else self._check_chat_tab
        while True:
            verified = read_state(websocket_url)
            result.update(selected=verified.get("selected", ""), opened=bool(verified.get("opened")))
            if recommend:
                result["jobId"] = verified.get("jobId")
            mismatch = expected_job_id is not None and verified.get("jobId") != expected_job_id
            if result["selected"] == target and not mismatch and not result["opened"] and not verified.get("loading"):
                return {**result, "switched": True}
            if time.monotonic() >= deadline:
                reason = "job_id_mismatch" if result["selected"] == target and mismatch else "job_switch_unverified"
                return {**result, "reason": reason}
            time.sleep(0.1)
            check_tab(websocket_url)

    def traverse_job_search(
        self,
        max_count: int = 20,
        max_scrolls: int = 20,
        wait_timeout_seconds: float = 15.0,
        url_contains: str | None = "zhipin.com",
        send: bool = False,
        max_communications: int | None = None,
        model: str | None = None,
        operation_delay_seconds: float = 1.5,
        expectation: str | None = None,
    ) -> dict[str, Any]:
        """Open the job-search view and traverse the left-card/right-detail layout."""
        if max_count < 1:
            raise ValueError("max_count must be at least 1")
        if max_scrolls < 0:
            raise ValueError("max_scrolls cannot be negative")
        if wait_timeout_seconds <= 0:
            raise ValueError("wait_timeout_seconds must be positive")
        if max_communications is not None and max_communications < 1:
            raise ValueError("max_communications must be at least 1")
        if operation_delay_seconds < 0:
            raise ValueError("operation_delay_seconds cannot be negative")

        if self.mock_dir is not None:
            jobs = [
                {
                    "key": "mock-ai-director",
                    "title": "AI应用技术总监",
                    "salary": "16-25K",
                    "company": "璨宸科技",
                    "location": "深圳",
                    "experience": "3-5年",
                    "education": "本科",
                    "description": "负责AI自动化产品的软件开发、编码与技术架构规划。",
                    "recruiterName": "周总",
                    "recruiterRole": "技术总监",
                    "semanticAnalysis": {
                        "agent": "mock_llm",
                        "matched": True,
                        "communicate": True,
                        "jobMatched": True,
                        "decisionMaker": True,
                        "roleEvidence": True,
                        "jobScore": 95,
                        "authorityScore": 95,
                        "reason": "semantic_job_and_decision_maker_match",
                        "rule": "LLM job relevance AND explicit recruiter decision-maker role AND both scores >= 75",
                    },
                    "rawText": "AI应用技术总监\n16-25K\n深圳\n3-5年\n本科",
                },
                {
                    "key": "mock-architecture",
                    "title": "国际认证架构",
                    "salary": "18-35K",
                    "company": "某中型物联网通信设备公司",
                    "location": "深圳",
                    "experience": "3-5年",
                    "education": "本科",
                    "description": "",
                    "recruiterName": "李女士",
                    "recruiterRole": "招聘顾问",
                    "semanticAnalysis": {
                        "agent": "mock_llm",
                        "matched": False,
                        "communicate": False,
                        "jobMatched": False,
                        "decisionMaker": False,
                        "roleEvidence": False,
                        "jobScore": 10,
                        "authorityScore": 5,
                        "reason": "semantic_criteria_not_met",
                        "rule": "LLM job relevance AND explicit recruiter decision-maker role AND both scores >= 75",
                    },
                    "rawText": "国际认证架构\n18-35K\n深圳\n3-5年\n本科",
                },
            ][:max_count]
            communication_total = 0
            for job in jobs:
                match = dict(job.pop("semanticAnalysis"))
                job["aiWorkMatch"] = match
                job["semanticJudgment"] = match
                allowed_to_send = (
                    send
                    and match["matched"]
                    and (max_communications is None or communication_total < max_communications)
                )
                job["communication"] = {
                    "matched": match["matched"],
                    "clicked": allowed_to_send,
                    "dryRun": not send,
                    "text": "立即沟通",
                }
                if allowed_to_send:
                    communication_total += 1
                if match["matched"] and not send:
                    job["communication"]["wouldClick"] = True
            return {
                "started": True,
                "ready": True,
                "navigation": {"clicked": True, "text": "职位", "mock": True},
                "expectationSelection": {
                    "requested": expectation or "",
                    "selected": bool(expectation),
                    "text": expectation or "",
                    "mock": True,
                },
                "count": len(jobs),
                "matchedCount": sum(1 for job in jobs if job["aiWorkMatch"]["matched"]),
                "communicationCount": sum(1 for job in jobs if job["communication"]["clicked"]),
                "jobs": jobs,
                "scrolls": 0,
                "stopReason": (
                    "max_communications"
                    if max_communications is not None and communication_total >= max_communications
                    else "max_count" if len(jobs) == max_count else "list_exhausted"
                ),
                "mock": True,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        navigation = self._evaluate_json(
            websocket_url,
            build_job_search_navigation_probe_expression(),
            timeout=10,
        )
        if not navigation.get("ready"):
            button = navigation.get("button")
            if not button:
                return {
                    "started": False,
                    "ready": False,
                    "navigation": navigation,
                    "count": 0,
                    "jobs": [],
                    "scrolls": 0,
                    "stopReason": "job_button_not_found",
                }
            self._dispatch_mouse_click(websocket_url, button["x"], button["y"])
            navigation = {**navigation, "clicked": True, "text": "职位"}

        expectation_selection: dict[str, Any] = {
            "requested": str(expectation or "").strip(),
            "selected": False,
        }
        if expectation_selection["requested"]:
            expectation_deadline = time.time() + wait_timeout_seconds
            while time.time() < expectation_deadline:
                expectation_selection = self._evaluate_json(
                    websocket_url,
                    build_job_search_expectation_expression(expectation_selection["requested"]),
                    timeout=10,
                )
                button = expectation_selection.get("button")
                if button:
                    self._dispatch_mouse_click(websocket_url, button["x"], button["y"])
                    expectation_selection = {**expectation_selection, "selected": True}
                    if operation_delay_seconds:
                        time.sleep(operation_delay_seconds)
                    break
                time.sleep(0.25)
            if not expectation_selection.get("selected"):
                return {
                    "started": True,
                    "ready": False,
                    "navigation": navigation,
                    "expectationSelection": expectation_selection,
                    "count": 0,
                    "jobs": [],
                    "scrolls": 0,
                    "stopReason": "expectation_not_found",
                }

        deadline = time.time() + wait_timeout_seconds
        layout: dict[str, Any] = {}
        stable_signature = ""
        stable_hits = 0
        while time.time() < deadline:
            layout = self._evaluate_json(websocket_url, build_job_search_layout_expression(), timeout=10)
            signature = str(layout.get("signature") or "")
            if layout.get("ready") and signature and signature == stable_signature:
                stable_hits += 1
            else:
                stable_hits = 0
            stable_signature = signature
            if layout.get("ready") and stable_hits >= 1:
                break
            time.sleep(0.25)

        if not layout.get("ready"):
            return {
                "started": True,
                "ready": False,
                "navigation": navigation,
                "layout": layout,
                "count": 0,
                "jobs": [],
                "scrolls": 0,
                "stopReason": "split_layout_timeout",
            }

        self._evaluate_json(websocket_url, build_reset_job_search_list_expression(), timeout=10)
        time.sleep(0.4)

        jobs: list[dict[str, Any]] = []
        seen: set[str] = set()
        scrolls = 0
        stagnant_scrolls = 0
        stop_reason = "list_exhausted"

        while len(jobs) < max_count:
            if max_communications is not None and sum(
                1 for job in jobs if job.get("communication", {}).get("clicked")
            ) >= max_communications:
                stop_reason = "max_communications"
                break
            layout = self._evaluate_json(websocket_url, build_job_search_layout_expression(), timeout=10)
            card = next(
                (item for item in layout.get("cards", []) if str(item.get("key") or "") not in seen),
                None,
            )
            if not card:
                if scrolls >= max_scrolls:
                    stop_reason = "max_scrolls"
                    break
                scroll_result = self._evaluate_json(
                    websocket_url,
                    build_scroll_job_search_list_expression(),
                    timeout=10,
                )
                scrolls += 1
                if scroll_result.get("moved"):
                    stagnant_scrolls = 0
                else:
                    stagnant_scrolls += 1
                if stagnant_scrolls >= 2:
                    stop_reason = "list_exhausted"
                    break
                time.sleep(0.4)
                continue

            key = str(card.get("key") or "")
            seen.add(key)
            point = card.get("point") or {}
            if "x" not in point or "y" not in point:
                jobs.append(
                    {
                        "key": key,
                        "title": card.get("title", ""),
                        "rawText": card.get("text", ""),
                        "captured": False,
                        "reason": "card_point_not_found",
                    }
                )
                continue

            before_signature = str(layout.get("detailSignature") or "")
            self._dispatch_mouse_click(websocket_url, point["x"], point["y"])

            detail_deadline = time.time() + wait_timeout_seconds
            detail_signature = ""
            detail_stable_hits = 0
            detail_ready = False
            while time.time() < detail_deadline:
                current = self._evaluate_json(websocket_url, build_job_search_layout_expression(), timeout=10)
                current_signature = str(current.get("detailSignature") or "")
                active_key = str(current.get("activeKey") or "")
                changed = bool(current_signature) and (
                    current_signature != before_signature or active_key == key or not jobs
                )
                if changed and current_signature == detail_signature:
                    detail_stable_hits += 1
                else:
                    detail_stable_hits = 0
                detail_signature = current_signature
                if changed and detail_stable_hits >= 1:
                    detail_ready = True
                    break
                time.sleep(0.25)

            detail = self._evaluate_json(
                websocket_url,
                build_capture_job_search_detail_expression(key, str(card.get("text") or "")),
                timeout=10,
            )
            match = analyze_job_for_communication(detail, model=model)
            eligible = match["matched"] and detail_ready
            communication: dict[str, Any] = {
                "matched": match["matched"],
                "eligible": eligible,
                "clicked": False,
                "dryRun": not send,
                "text": "立即沟通",
            }
            if eligible:
                if send:
                    communication = self._click_job_search_immediate_communication(
                        websocket_url=websocket_url,
                        return_url=str(layout.get("url") or page.get("url") or ""),
                        wait_timeout_seconds=wait_timeout_seconds,
                    )
                else:
                    communication["wouldClick"] = True
            elif match["matched"]:
                communication["reason"] = "detail_not_ready"
            jobs.append(
                {
                    **detail,
                    "key": key,
                    "captured": detail_ready and bool(detail.get("rawText")),
                    "detailReady": detail_ready,
                    "aiWorkMatch": match,
                    "semanticJudgment": match,
                    "communication": communication,
                }
            )
            if max_communications is not None and sum(
                1 for job in jobs if job.get("communication", {}).get("clicked")
            ) >= max_communications:
                stop_reason = "max_communications"
                break
            if operation_delay_seconds:
                time.sleep(operation_delay_seconds)

        if len(jobs) >= max_count:
            stop_reason = "max_count"

        return {
            "started": True,
            "ready": True,
            "navigation": navigation,
            "expectationSelection": expectation_selection,
            "count": len(jobs),
            "matchedCount": sum(1 for job in jobs if job.get("aiWorkMatch", {}).get("matched")),
            "communicationCount": sum(1 for job in jobs if job.get("communication", {}).get("clicked")),
            "jobs": jobs,
            "scrolls": scrolls,
            "stopReason": stop_reason,
            "url": layout.get("url", page.get("url", "")),
            "sent": send,
            "maxCommunications": max_communications,
        }

    def _click_job_search_immediate_communication(
        self,
        websocket_url: str,
        return_url: str,
        wait_timeout_seconds: float,
    ) -> dict[str, Any]:
        state = self._evaluate_json(
            websocket_url,
            build_job_search_immediate_communication_expression(),
            timeout=10,
        )
        button = state.get("button")
        if not button:
            return {
                **state,
                "matched": True,
                "clicked": False,
                "dryRun": False,
                "text": "立即沟通",
            }

        self._dispatch_mouse_click(websocket_url, button["x"], button["y"])
        result: dict[str, Any] = {
            **state,
            "matched": True,
            "clicked": True,
            "dryRun": False,
            "text": "立即沟通",
        }
        time.sleep(0.8)

        try:
            layout = self._evaluate_json(websocket_url, build_job_search_layout_expression(), timeout=10)
            result["afterClickUrl"] = layout.get("url", "")
            recovery: dict[str, Any] = {"action": "none"}
            recovery_deadline = time.time() + min(5.0, max(2.0, wait_timeout_seconds))
            while time.time() < recovery_deadline:
                recovery = self._evaluate_json(
                    websocket_url,
                    build_return_to_job_search_expression(return_url),
                    timeout=10,
                )
                if recovery.get("stayButton") or recovery.get("closeButton"):
                    break
                if recovery.get("action") not in {None, "none"}:
                    break
                time.sleep(0.25)
            result["recovery"] = recovery
            stay_button = recovery.get("stayButton")
            close_button = recovery.get("closeButton")
            if stay_button:
                self._dispatch_mouse_click(websocket_url, stay_button["x"], stay_button["y"])
                result["stayOnPageClicked"] = True
                time.sleep(0.4)
            elif close_button:
                self._dispatch_mouse_click(websocket_url, close_button["x"], close_button["y"])
                time.sleep(0.4)
            elif layout.get("ready") and recovery.get("action") == "none":
                result["continuedOnJobPage"] = True
                return result

            deadline = time.time() + wait_timeout_seconds
            while time.time() < deadline:
                recovered = self._evaluate_json(websocket_url, build_job_search_layout_expression(), timeout=10)
                if recovered.get("ready"):
                    result["continuedOnJobPage"] = True
                    result["recoveredUrl"] = recovered.get("url", "")
                    return result
                time.sleep(0.25)
            result["continuedOnJobPage"] = False
            result["reason"] = "job_page_recovery_timeout"
            return result
        except Exception as exc:
            return {
                **result,
                "continuedOnJobPage": False,
                "reason": "post_click_state_failed",
                "error": str(exc),
            }

    def _open_zhipin_tab(self, path: str) -> str | None:
        """在本机 Chrome 调试会话中临时打开指定 BOSS 页面并返回标签页 ID。"""
        # 解析当前调试端点以校验其为本机 HTTP 地址
        endpoint = urlsplit(self.endpoint)
        # 拒绝向非本机调试端点发起打开标签页请求
        if endpoint.scheme != "http" or endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("自动打开 BOSS 页面需要本机 Chrome 调试连接")
        # 组装目标 BOSS 页面完整 URL 并编码
        target = quote("https://www.zhipin.com" + path, safe=":/")
        # 通过 CDP HTTP 接口打开新标签页
        with urlopen(Request(f"{self.endpoint}/json/new?{target}", method="PUT"), timeout=5) as response:
            # 读取并反序列化新建标签页元数据
            payload = json.loads(response.read().decode("utf-8"))
        # 返回新建标签页 ID 以便后续精准关闭
        return payload.get("id") if isinstance(payload, dict) else None

    def _close_debug_tab(self, tab_id: str | None) -> None:
        """关闭由同步流程临时创建的 Chrome 标签页。"""
        # 未记录临时标签页 ID 时无需关闭
        if not tab_id:
            return
        # 调用 CDP 关闭标签页接口，忽略标签页已被手动关闭的网络边界异常
        try:
            with urlopen(f"{self.endpoint}/json/close/{tab_id}", timeout=5):
                pass
        except OSError:
            pass

    def _find_zhipin_tab(self, path_fragment: str, tab_id: str | None = None) -> dict[str, Any] | None:
        """在当前 Chrome 页面列表中查找匹配的 BOSS 标签页。"""
        # 拉取全部调试目标列表
        pages = self.list_pages()
        # 优先按显式创建的标签页 ID 匹配
        if tab_id:
            matched = next((page for page in pages if page.get("id") == tab_id), None)
            if matched is not None:
                return matched
        # 退回到按页面类型与 URL 路径片段匹配
        for page in pages:
            # 跳过非顶层网页目标
            if page.get("type") != "page":
                continue
            # 解析页面 URL 确认属于 BOSS 直聘域名并包含目标路径
            url = page.get("url", "")
            parsed = urlsplit(url)
            if parsed.hostname in {"www.zhipin.com", "zhipin.com"} and path_fragment in parsed.path:
                return page
        # 未找到匹配标签页时返回空
        return None

    def _job_management_list_state(self, websocket_url: str) -> dict[str, Any]:
        """读取 BOSS 职位管理页 iframe 中的标签栏与全部岗位卡片信息。"""
        # 定义在职位管理页执行的 DOM 采集脚本
        expression = r"""
(() => {
  const frame = document.querySelector('iframe[src*="/web/frame/job"]');
  const doc = frame?.contentDocument || document;
  const win = doc.defaultView || window;
  const frameRect = frame ? frame.getBoundingClientRect() : { left: 0, top: 0 };
  const norm = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = win.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const center = (el) => {
    const rect = el.getBoundingClientRect();
    return {
      x: frameRect.left + rect.left + rect.width / 2,
      y: frameRect.top + rect.top + rect.height / 2
    };
  };
  const bodyText = norm(doc?.body?.innerText || '');
  const filterWrap = doc?.querySelector('.job-filter-container');
  const tabs = Array.from(doc?.querySelectorAll('.job-filter-container .base-tabs .tab-item') || []);
  const activeTabNode = tabs.find((el) => el.classList.contains('active')) || null;
  const allTabNode = tabs.find((el) => norm(el.innerText).startsWith('全部')) || null;
  const loading = bodyText.includes('正在加载中');
  const cardNodes = Array.from(doc?.querySelectorAll('li.job-item-container') || []);
  const items = cardNodes.map((el) => {
    const title = norm(el.querySelector('.job-name')?.innerText || '');
    const labels = Array.from(el.querySelectorAll('.info-labels .divider-label-text'))
      .map((node) => norm(node.innerText))
      .filter(Boolean);
    const city = labels[0] || '';
    const salary = labels.find((label) => /[KkwW万千元]|面议/.test(label)) || '';
    const statusBox = el.querySelector('.job-status-wrapper .status-top .status-box')
      || el.querySelector('.job-status-wrapper .status-top');
    return {
      title,
      city,
      salary,
      labels,
      statusText: norm(statusBox?.innerText || ''),
      statusClass: String(statusBox?.className || '')
    };
  }).filter((item) => item.title);
  const empty = !loading && Boolean(filterWrap) && items.length === 0
    && (bodyText.includes('共0个职位') || bodyText.includes('暂无') || Boolean(doc?.querySelector('.empty-box, .no-data, .job-empty')));
  return JSON.stringify({
    url: location.href,
    frameUrl: frame?.src || '',
    hasFilter: Boolean(filterWrap),
    loading,
    empty,
    activeTab: norm(activeTabNode?.innerText || ''),
    allTab: allTabNode && isVisible(allTabNode) ? center(allTabNode) : null,
    items
  });
})()
""".strip()
        # 在目标页面执行脚本并返回解析后的 JSON 状态
        return self._evaluate_json(websocket_url, expression)

    def capture_job_management_list(
        self,
        url_contains: str | None = "/web/chat/job/list",
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """采集 BOSS 职位管理页全部可见岗位及其状态（开放中、待开放、已失效等）。"""
        # 模拟模式下返回与 mock 推荐页对齐的模拟岗位列表
        if self.mock_dir is not None:
            return {
                "loaded": True,
                "activeTab": "全部",
                "jobs": [
                    {
                        "title": "电商运营经理（美妆）",
                        "city": "",
                        "salary": "",
                        "baseSalary": "",
                        "displayName": "电商运营经理（美妆）",
                        "statusText": "开放中",
                        "statusClass": "status-box status-opening",
                        "state": "open",
                    },
                    {
                        "title": "高级天猫运营",
                        "city": "",
                        "salary": "",
                        "baseSalary": "",
                        "displayName": "高级天猫运营",
                        "statusText": "开放中",
                        "statusClass": "status-box status-opening",
                        "state": "open",
                    },
                ],
                "total": 2,
                "mock": True,
            }

        path_fragment = url_contains or "/web/chat/job/list"
        # 复用唯一 BOSS 标签页跳转到职位管理页，避免新开第二个工作页触发 BOSS 互踢
        tab_info = self._ensure_single_zhipin_tab("/web/chat/job/list", accept_paths={path_fragment})
        target_tab_id = tab_info["tab_id"]
        switched_to_all = False
        state: dict[str, Any] = {}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            page = self._find_zhipin_tab(path_fragment, tab_id=target_tab_id)
            if page is None or not page.get("webSocketDebuggerUrl"):
                time.sleep(0.3)
                continue
            current_path = urlsplit(page.get("url", "")).path.rstrip("/")
            if self._is_zhipin_page(page) and self._is_zhipin_auth_or_verify_path(current_path):
                raise ValueError("session_expired")
            # 等待 Page.navigate 实际切到职位管理页后再采集 DOM，避免读到旧页面内容
            if page.get("url") and path_fragment not in current_path:
                time.sleep(0.3)
                continue
            websocket_url = page["webSocketDebuggerUrl"]
            try:
                state = self._job_management_list_state(websocket_url)
            except (RuntimeError, WebSocketException, OSError):
                # Page.navigate 切换文档期间执行上下文会短暂重建，等待下一轮重读
                time.sleep(0.3)
                continue
            if not state.get("hasFilter") or state.get("loading"):
                time.sleep(0.3)
                continue
            if state.get("activeTab") and not state["activeTab"].startswith("全部"):
                if not switched_to_all and state.get("allTab"):
                    self._dispatch_mouse_click(websocket_url, state["allTab"]["x"], state["allTab"]["y"])
                    switched_to_all = True
                time.sleep(0.4)
                continue
            if state.get("items") or state.get("empty"):
                break
            time.sleep(0.3)

        # 未能加载出职位管理筛选栏时返回失败结果
        if not state.get("hasFilter") or state.get("loading"):
            return {
                "loaded": False,
                "activeTab": state.get("activeTab", ""),
                "jobs": [],
                "total": 0,
            }

        # 归一化每条职位记录的状态枚举与统一展示名
        normalized_jobs: list[dict[str, Any]] = []
        for raw in state.get("items", []):
            # 提取岗位标题、城市与原始薪资文案
            title = " ".join(str(raw.get("title") or "").split())
            city = " ".join(str(raw.get("city") or "").split())
            salary = " ".join(str(raw.get("salary") or "").split())
            # 去掉多薪后缀生成基础薪资文本
            base_salary = re.sub(r"[·•]\s*\d+\s*薪$", "", salary).strip()
            # 映射中文状态文案与样式类到英文枚举值
            job_state = normalize_boss_job_state(raw.get("statusText", ""), raw.get("statusClass", ""))
            # 按与推荐牛人一致的口径生成岗位展示名
            display_name = format_boss_job_display_name(title, city, salary)
            # 追加归一化后的岗位信息
            normalized_jobs.append({
                "title": title,
                "city": city,
                "salary": salary,
                "baseSalary": base_salary,
                "displayName": display_name,
                "statusText": str(raw.get("statusText") or ""),
                "statusClass": str(raw.get("statusClass") or ""),
                "state": job_state,
            })

        # 返回职位管理页完整采集结果
        return {
            "loaded": True,
            "activeTab": state.get("activeTab", ""),
            "jobs": normalized_jobs,
            "total": len(normalized_jobs),
        }

    def _locate_job_management_edit_button(self, websocket_url: str, card_index: int) -> dict[str, Any]:
        """将职位管理页指定序号的岗位卡片滚入视口并读取其「编辑」按钮坐标。"""
        # 构造定位卡片并计算编辑按钮页面坐标的脚本
        expression = f"""
(() => {{
  const frame = document.querySelector('iframe[src*="/web/frame/job"]');
  const doc = frame?.contentDocument || document;
  const cards = Array.from(doc?.querySelectorAll('li.job-item-container') || []);
  const card = cards[{int(card_index)}];
  if (!card) return JSON.stringify({{ found: false, reason: 'card_not_found' }});
  card.scrollIntoView({{ block: 'center', behavior: 'instant' }});
  const frameRect = frame ? frame.getBoundingClientRect() : {{ left: 0, top: 0 }};
  const buttons = Array.from(card.querySelectorAll('.operation-container .operate-btn'));
  const editBtn = buttons.find((node) => String(node.innerText || '').trim() === '编辑');
  if (!editBtn) return JSON.stringify({{ found: false, reason: 'edit_button_not_found' }});
  const rect = editBtn.getBoundingClientRect();
  return JSON.stringify({{
    found: rect.width > 0 && rect.height > 0,
    x: frameRect.left + rect.left + rect.width / 2,
    y: frameRect.top + rect.top + rect.height / 2
  }});
}})()
""".strip()
        # 在职位管理页执行脚本并返回按钮坐标信息
        return self._evaluate_json(websocket_url, expression)

    def _job_edit_page_opened(self, tab_id: str, timeout: float = 2.0) -> bool:
        """轮询判断是否已进入职位编辑页（URL 或 iframe 指向 /job/edit）。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            page = self._find_zhipin_tab("/web/chat/job", tab_id=tab_id)
            if page and page.get("webSocketDebuggerUrl"):
                try:
                    state = self._job_management_edit_state(page["webSocketDebuggerUrl"])
                    if state.get("isEditPage"):
                        return True
                except (RuntimeError, WebSocketException, OSError):
                    pass
            time.sleep(0.3)
        return False

    def _dom_click_job_management_edit_button(self, websocket_url: str, card_index: int) -> None:
        """在 iframe 内直接调用「编辑」按钮的 DOM click，作为坐标点击失效时的兜底。"""
        expression = f"""
(() => {{
  const frame = document.querySelector('iframe[src*="/web/frame/job"]');
  const doc = frame?.contentDocument || document;
  const cards = Array.from(doc?.querySelectorAll('li.job-item-container') || []);
  const card = cards[{int(card_index)}];
  if (!card) return JSON.stringify({{ clicked: false, reason: 'card_not_found' }});
  const buttons = Array.from(card.querySelectorAll('.operation-container .operate-btn'));
  const editBtn = buttons.find((node) => String(node.innerText || '').trim() === '编辑');
  if (!editBtn) return JSON.stringify({{ clicked: false, reason: 'edit_button_not_found' }});
  editBtn.click();
  return JSON.stringify({{ clicked: true }});
}})()
""".strip()
        try:
            self._evaluate_json(websocket_url, expression)
        except (RuntimeError, WebSocketException, OSError):
            pass

    def _job_management_edit_state(self, websocket_url: str) -> dict[str, Any]:
        """读取 BOSS 职位编辑页中的岗位名称与完整职位描述（JD）正文。"""
        # 构造在职位编辑页 iframe 内提取岗位名与描述文本的脚本
        expression = r"""
(() => {
  const frames = Array.from(document.querySelectorAll('iframe[src*="/web/frame/job"]'))
    .filter(f=>f.getClientRects().length);
  const frame = frames.find(f=>f.src.includes('/job/edit')) || frames[0];
  const doc = frame ? frame.contentDocument : document;
  const frameUrl = frame?.src || '';
  const visible = n => n.getClientRects().length && n.ownerDocument.defaultView.getComputedStyle(n).visibility !== 'hidden';
  const jobName = doc?.querySelector('input[name="jobName"]')?.value?.trim() || '';
  const editors = Array.from(doc?.querySelectorAll('textarea,[contenteditable="true"],[contenteditable=""],[role="textbox"]:not(input)') || [])
    .filter(visible);
  const explicit = editors.filter(n=>{
    // 除自身属性外，还检查父级容器 class（BOSS 用 .job-description-textarea 包描述框，自身无 name/class）
    const parentCls = (n.parentElement?.getAttribute?.('class') || '') + ' '
      + (n.closest('[class*="description"], [class*="job-desc"]')?.getAttribute?.('class') || '');
    const hint = ['name','id','placeholder','data-placeholder','aria-label','class']
      .map(k=>n.getAttribute(k)||'').join(' ') + ' ' + parentCls + ' '
      + (n.closest('.form-item,.form-group,.el-form-item')?.querySelector('label')?.innerText||'');
    return /职位描述|岗位描述|岗位职责|职位职责|工作内容|job[-_]?desc|description|\bjd\b/i.test(hint);
  });
  const isEditPage = location.pathname.includes('/job/edit') || frameUrl.includes('/job/edit')
    || Boolean(jobName && explicit.length);
  const loading = !doc?.body || doc.readyState==='loading' || doc.body.innerText.includes('正在加载中');
  // 兜底：BOSS 描述框常带「请勿填写QQ…」等提示性 placeholder，不能因有 placeholder 就排除；
  // 只要无 name 且内容含 JD 关键词，仍可认定为职位描述框。
  const fields = explicit.length ? explicit : editors.filter(n=>!n.getAttribute('name')
    && /岗位职责|任职要求|职位描述|工作内容|岗位要求|职位要求/.test(n.value || n.innerText || ''));
  const node = fields.length===1 ? fields[0] : null;
  const description = String(node?.value ?? node?.innerText ?? '').replace(/[\u200b\ufeff]/g,'').trim();
  return JSON.stringify({isEditPage, loading, jobName, description,
    fieldFound: Boolean(node && explicit.length), ambiguous: fields.length>1,
    frameUnavailable: Boolean(frame && !doc)});
})()
""".strip()
        # 在编辑页执行脚本并返回采集到的 JD 状态
        return self._evaluate_json(websocket_url, expression)

    def capture_job_management_detail(
        self,
        job_name: str,
        *,
        url_contains: str | None = "/web/chat/job/list",
        timeout: float = 20.0,
    ) -> dict[str, Any]:
        """从 BOSS 职位管理页定位指定岗位并进入编辑页抓取完整 JD 文本。"""
        # 归一化目标岗位名称
        target_job = " ".join(str(job_name or "").split())
        # 岗位名称为空时直接报错
        if not target_job:
            raise ValueError("请先选择需要同步 JD 的 BOSS 岗位")

        # 模拟模式下返回确定性的测试 JD 文本
        if self.mock_dir is not None:
            mock_desc = "岗位职责：\n1、负责日常业务跟进与执行。\n任职要求：\n1、大专及以上学历。\n2、1年以上相关工作经验。\n加分项：\n1、有 AI 工具使用经验优先。"
            return {
                "loaded": True,
                "jobName": target_job,
                "title": target_job,
                "labels": ["深圳", "1-3年", "大专"],
                "description": mock_desc,
                "jdText": f"职位名称：{target_job}\n基本要求：深圳 / 1-3年 / 大专\n职位描述：\n{mock_desc}",
                "state": "open",
                "mock": True,
            }

        path_fragment = url_contains or "/web/chat/job/list"
        # 复用唯一 BOSS 标签页跳转到职位管理页，避免双标签把原工作页踢回首页
        tab_info = self._ensure_single_zhipin_tab("/web/chat/job/list", accept_paths={path_fragment})
        target_tab_id = tab_info["tab_id"]
        switched_to_all = False
        matched_card: dict[str, Any] | None = None
        edit_state: dict[str, Any] = {}
        try:
            list_deadline = time.monotonic() + timeout
            websocket_url = ""
            while time.monotonic() < list_deadline:
                page = self._find_zhipin_tab(path_fragment, tab_id=target_tab_id)
                if page is None or not page.get("webSocketDebuggerUrl"):
                    time.sleep(0.3)
                    continue
                current_path = urlsplit(page.get("url", "")).path.rstrip("/")
                if self._is_zhipin_page(page) and self._is_zhipin_auth_or_verify_path(current_path):
                    raise ValueError("session_expired")
                if page.get("url") and path_fragment not in current_path:
                    time.sleep(0.3)
                    continue
                websocket_url = page["webSocketDebuggerUrl"]
                try:
                    list_state = self._job_management_list_state(websocket_url)
                except (RuntimeError, WebSocketException, OSError):
                    time.sleep(0.3)
                    continue
                if not list_state.get("hasFilter") or list_state.get("loading"):
                    time.sleep(0.3)
                    continue
                normalized_cards: list[dict[str, Any]] = []
                for card_index, raw in enumerate(list_state.get("items", [])):
                    title = " ".join(str(raw.get("title") or "").split())
                    city = " ".join(str(raw.get("city") or "").split())
                    salary = " ".join(str(raw.get("salary") or "").split())
                    labels = [str(label).strip() for label in raw.get("labels", []) if str(label).strip()]
                    job_state = normalize_boss_job_state(raw.get("statusText", ""), raw.get("statusClass", ""))
                    display_name = format_boss_job_display_name(title, city, salary)
                    normalized_cards.append({
                        "cardIndex": card_index,
                        "title": title,
                        "city": city,
                        "salary": salary,
                        "labels": labels,
                        "displayName": display_name,
                        "state": job_state,
                    })
                matched_card = match_recommend_job_to_management(target_job, normalized_cards)
                if matched_card is not None:
                    break
                if list_state.get("activeTab") and not list_state["activeTab"].startswith("全部"):
                    if not switched_to_all and list_state.get("allTab"):
                        self._dispatch_mouse_click(websocket_url, list_state["allTab"]["x"], list_state["allTab"]["y"])
                        switched_to_all = True
                        time.sleep(0.5)
                        continue
                if list_state.get("items") or list_state.get("empty"):
                    break
                time.sleep(0.3)

            if matched_card is None or not websocket_url:
                return {
                    "loaded": False,
                    "reason": "job_not_found",
                    "jobName": target_job,
                    "description": "",
                    "jdText": "",
                }

            edit_btn = self._locate_job_management_edit_button(websocket_url, matched_card["cardIndex"])
            if not edit_btn.get("found"):
                return {
                    "loaded": False,
                    "reason": str(edit_btn.get("reason") or "edit_button_not_found"),
                    "jobName": matched_card["displayName"],
                    "description": "",
                    "jdText": "",
                }

            self._dispatch_mouse_click(websocket_url, edit_btn["x"], edit_btn["y"])
            # 某些 Chrome 版本下 CDP 坐标点击可能无法穿透 iframe 命中「编辑」按钮，导致永远进不到编辑页。
            # 坐标点击后短暂等待；若仍未进入编辑页，则用 DOM click 兜底（已验证在 iframe 内可触发跳转）。
            if not self._job_edit_page_opened(target_tab_id, timeout=2.0):
                self._dom_click_job_management_edit_button(websocket_url, matched_card["cardIndex"])
            failure = "edit_timeout"
            edit_deadline = time.monotonic() + timeout
            while time.monotonic() < edit_deadline:
                page = self._find_zhipin_tab("/web/chat/job", tab_id=target_tab_id)
                if page is None or not page.get("webSocketDebuggerUrl"):
                    time.sleep(0.3)
                    continue
                current_path = urlsplit(page.get("url", "")).path.rstrip("/")
                if self._is_zhipin_page(page) and self._is_zhipin_auth_or_verify_path(current_path):
                    raise ValueError("session_expired")
                try:
                    edit_state = self._job_management_edit_state(page["webSocketDebuggerUrl"])
                except (RuntimeError, WebSocketException, OSError):
                    time.sleep(0.3)
                    continue
                title_seen = "".join(str(edit_state.get("jobName") or "").split())
                if edit_state.get("frameUnavailable"):
                    failure = "edit_frame_unavailable"
                elif not edit_state.get("isEditPage") or edit_state.get("loading"):
                    failure = "edit_timeout"
                elif title_seen and title_seen != "".join(matched_card["title"].split()):
                    failure = "edit_job_mismatch"
                elif str(edit_state.get("description") or "").strip():
                    failure = ""
                    break
                elif edit_state.get("fieldFound"):
                    failure = "description_empty"
                else:
                    failure = "description_field_missing"
                time.sleep(0.3)
        finally:
            if tab_info["created"]:
                self._close_debug_tab(target_tab_id)
            else:
                # 离开职位编辑页避免残留可编辑表单；仅在原页面为有效工作页时切回原页，否则退回职位列表页
                restore_url = (
                    tab_info["previous_url"]
                    if self._is_zhipin_workspace_path(tab_info["previous_path"])
                    else "https://www.zhipin.com/web/chat/job/list"
                )
                try:
                    current_page = self._find_zhipin_tab("/web/chat/job", tab_id=target_tab_id)
                    if current_page and current_page.get("webSocketDebuggerUrl"):
                        current_path = urlsplit(current_page.get("url", "")).path.rstrip("/")
                        if not self._is_zhipin_auth_or_verify_path(current_path) and current_page.get("url") != restore_url:
                            self._navigate_tab(current_page["webSocketDebuggerUrl"], restore_url)
                except (OSError, WebSocketException):
                    pass

        # 提取职位描述正文并校验非空
        description = str(edit_state.get("description") or "").strip()
        if failure or not description:
            return {
                "loaded": False,
                "reason": failure or "description_empty",
                "jobName": matched_card["displayName"],
                "description": "",
                "jdText": "",
            }

        # 组合岗位名称、卡片基本要求标签与完整职位描述作为标准 JD 文本
        title = str(edit_state.get("jobName") or matched_card["title"]).strip()
        labels = matched_card.get("labels", [])
        jd_lines = [f"职位名称：{title}"]
        if labels:
            jd_lines.append("基本要求：" + " / ".join(labels))
        jd_lines.append("职位描述：\n" + description)
        # 返回完整的岗位 JD 采集结果
        return {
            "loaded": True,
            "jobName": matched_card["displayName"],
            "title": title,
            "labels": labels,
            "description": description,
            "jdText": "\n".join(jd_lines),
            "state": matched_card["state"],
        }

    def capture_recommend_job_filter_options(
        self,
        url_contains: str | None = "/web/chat/recommend",
        *,
        open_if_missing: bool = False,
        timeout: float = 12.0,
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "selected": "\u7535\u5546\u8fd0\u8425\u7ecf\u7406\uff08\u7f8e\u5986\uff09",
                "opened": False,
                "options": ["\u7535\u5546\u8fd0\u8425\u7ecf\u7406\uff08\u7f8e\u5986\uff09", "\u9ad8\u7ea7\u5929\u732b\u8fd0\u8425"],
                "jobRecords": [
                    {"text": "电商运营经理（美妆）", "jobId": "mock-commerce"},
                    {"text": "高级天猫运营", "jobId": "mock-tmall"},
                ],
                "mock": True,
            }

        state: dict[str, Any] = {}
        websocket_url = ""
        if open_if_missing:
            # 复用唯一 BOSS 标签页跳转到推荐牛人页并收敛多余工作页，同步结束后保持停留在推荐页
            accept_paths = {"/web/chat/recommend", "/web/boss/recommend"}
            if url_contains and url_contains.startswith("/"):
                accept_paths.add(url_contains.rstrip("/"))
            tab_info = self._ensure_single_zhipin_tab("/web/chat/recommend", accept_paths=accept_paths)
            target_tab_id = tab_info["tab_id"]
            if tab_info["navigated"] or tab_info["created"]:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    page = self._find_zhipin_tab(url_contains or "/web/chat/recommend", tab_id=target_tab_id)
                    if page and page.get("webSocketDebuggerUrl"):
                        current_path = urlsplit(page.get("url", "")).path.rstrip("/")
                        if self._is_zhipin_page(page) and self._is_zhipin_auth_or_verify_path(current_path):
                            raise ValueError("session_expired")
                        if page.get("url") and current_path not in accept_paths:
                            time.sleep(0.3)
                            continue
                        websocket_url = page["webSocketDebuggerUrl"]
                        try:
                            state = self._recommend_job_filter_state(websocket_url)
                        except (RuntimeError, WebSocketException, OSError):
                            time.sleep(0.3)
                            continue
                        if state.get("opened") or state.get("trigger") or state.get("selected"):
                            break
                    time.sleep(0.3)
            elif tab_info["page"] is not None:
                websocket_url = tab_info["page"].get("webSocketDebuggerUrl") or ""
        else:
            pages = self.list_pages()
            page = self._select_page(pages, url_contains=url_contains)
            websocket_url = page.get("webSocketDebuggerUrl") or ""
            if not websocket_url:
                raise ValueError("Selected page does not have webSocketDebuggerUrl")

        if websocket_url:
            self._check_recommend_tab(websocket_url)
            # 推荐页若不在前台，CDP 坐标点击不会触发下拉展开；先置前再操作。
            self._bring_recommend_to_front(websocket_url)
            state = self._open_chat_job_menu(websocket_url, recommend=True)
        if state.get("reason"):
            state["options"] = []

        return {
            "selected": state.get("selected", ""),
            "opened": state.get("opened", False),
            "options": list(dict.fromkeys(option["text"] for option in state.get("options", []) if option.get("text"))),
            **{key: state[key] for key in ("reason", "attempts", "elapsed_ms") if key in state},
            "jobRecords": [{"text": option["text"], "jobId": option.get("jobId")}
                           for option in state.get("options", []) if option.get("text")],
        }

    def switch_recommend_job_filter(
        self,
        job_text: str,
        url_contains: str | None = "/web/chat/recommend",
        *, exact: bool = False, expected_job_id: str | None = None,
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "switched": True,
                "jobText": job_text,
                "selected": job_text,
                "jobId": expected_job_id,
                "options": [job_text, "线上分销（美妆）"],
                "mock": True,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        target = " ".join(job_text.split())
        if not target:
            return {"switched": False, "jobText": job_text, "reason": "option_not_found"}
        self._check_recommend_tab(websocket_url)
        started = time.monotonic()
        attempts = 0
        for selection in range(3):
            state = self._open_chat_job_menu(websocket_url, target, recommend=True, exact=exact,
                                             expected_job_id=expected_job_id)
            attempts += state["attempts"]
            matches = state.pop("matches")
            result = {**state, "jobText": job_text, "switched": False, "attempts": attempts,
                      "selection_attempts": selection, "options": [item["text"] for item in state["options"]]}
            if state.get("reason"):
                break
            if not state["opened"]:
                result.update(switched=True, alreadySelected=selection == 0)
                break
            if len(matches) != 1:
                result["reason"] = "option_ambiguous"
                break
            option = matches[0]
            if exact and not option.get("jobId"):
                result["reason"] = "job_id_mismatch"
                break
            # 长列表必须在滚动后重新定位，不能点击滚动前的坐标。
            if not option.get("clickable", True):
                refreshed = self._recommend_job_filter_state(websocket_url, reveal=option)
                visible = [item for item in refreshed["options"] if item["text"] == option["text"]
                           and item.get("jobId") == option.get("jobId")]
                if len(visible) != 1 or not visible[0].get("clickable"):
                    result["reason"] = "option_obstructed"
                    break
                option = visible[0]
            self._dispatch_mouse_click(websocket_url, option["x"], option["y"])
            result["selection_attempts"] = selection + 1
            result = self._verify_job_selection(websocket_url, option["text"], result, recommend=True,
                                                expected_job_id=expected_job_id or option.get("jobId"))
            if result["switched"] or result.get("reason") == "job_id_mismatch":
                break
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        return result

    def close_attachment_preview(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "closed": True,
                "selector": ".boss-popup__close",
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(async () => {
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none';
  };
  const hasResumePanel = () => {
    const selectors = [
      'iframe[src*="/web/frame/c-resume"]',
      '.resume-common-dialog',
      '.search-resume',
      '.dialog-resume-full',
      '.dialog-wrap.active .resume-layout-wrap',
      '.dialog-wrap.active .resume-detail-wrap',
      '.boss-popup__wrapper canvas',
      '.boss-dialog__body canvas'
    ];
    if (selectors.some((selector) => Array.from(document.querySelectorAll(selector)).some(isVisible))) {
      return true;
    }
    const popupText = Array.from(document.querySelectorAll('.dialog-wrap.active, .boss-popup__wrapper, .boss-dialog__body'))
      .filter(isVisible)
      .map((el) => (el.innerText || el.textContent || '').trim())
      .join('\\n');
    return popupText.includes('在线简历')
      || popupText.includes('工作经历')
      || popupText.includes('教育经历')
      || popupText.includes('期望职位')
      || popupText.includes('个人优势');
  };
  if (!hasResumePanel()) {
    return JSON.stringify({ closed: false, selector: 'resume_panel', reason: 'resume_panel_not_open' });
  }
  const target = Array.from(document.querySelectorAll(
    '.resume-common-dialog .close-btn, .search-resume .close-btn, .new-chat-resume-dialog-main-ui .close-btn, .resume-container .close-btn, .resume-common-dialog .boss-popup__close, .resume-common-dialog .resume-custom-close, .search-resume .boss-popup__close, .search-resume .resume-custom-close, .dialog-resume-full .close, .dialog-resume-full .boss-popup__close, .dialog-wrap.active .close, .dialog-wrap.active .boss-popup__close, .boss-dialog__body .boss-popup__close, .boss-popup__wrapper .boss-popup__close'
  )).find((el) => isVisible(el));
  if (!target) {
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true }));
    await wait(500);
    return JSON.stringify({
      closed: !hasResumePanel(),
      selector: 'Escape',
      reason: hasResumePanel() ? 'close_not_found' : '',
      escapeFallback: true
    });
  }
  target.click();
  await wait(500);
  if (!hasResumePanel()) {
    return JSON.stringify({ closed: true, selector: '.boss-popup__close' });
  }
  document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', code: 'Escape', bubbles: true }));
  await wait(500);
  return JSON.stringify({
    closed: !hasResumePanel(),
    selector: '.boss-popup__close',
    escapeFallback: true,
    reason: hasResumePanel() ? 'panel_still_open' : ''
  });
})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        runtime_result = response.get("result", {}).get("result", {})
        if "value" not in runtime_result:
            return {
                "closed": False,
                "selector": "resume_panel",
                "reason": "runtime_evaluate_no_value",
                "response": response,
            }
        result = runtime_result["value"]
        if isinstance(result, dict):
            return result
        return json.loads(result)

    def open_online_resume(self, url_contains: str | None = "/web/chat/index") -> dict[str, Any]:
        if self.mock_dir is not None:
            fixture = self.mock_dir / "online_resume_open.json"
            if fixture.exists():
                return json.loads(fixture.read_text(encoding="utf-8"))
            return {
                "opened": True,
                "selector": "text:在线简历",
                "text": "\u5728\u7ebf\u7b80\u5386",
                "mock": True,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(async () => {
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (node) => node ? (node.innerText || node.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none';
  };
  const hasResumePanel = () => {
    const selectors = [
      'iframe[src*="/web/frame/c-resume"]',
      '.dialog-resume-full',
      '.lib-standard-resume',
      '.resume-layout-wrap',
      '.resume-detail-wrap',
      '.boss-popup__wrapper canvas',
      '.boss-dialog__body canvas'
    ];
    if (selectors.some((selector) => Array.from(document.querySelectorAll(selector)).some(isVisible))) {
      return true;
    }
    const popupText = text(document.querySelector('.boss-popup__wrapper, .boss-dialog__body, .dialog-wrap.active'));
    return popupText.includes('在线简历')
      || popupText.includes('工作经历')
      || popupText.includes('教育经历')
      || popupText.includes('期望职位')
      || popupText.includes('个人优势');
  };
  if (hasResumePanel()) {
    return JSON.stringify({ opened: true, alreadyOpen: true, selector: 'resume_panel' });
  }
  const roots = [
    document.querySelector('.chat-conversation'),
    document.querySelector('.conversation-container'),
    document.querySelector('.chat-im'),
    document.body
  ].filter(Boolean);
  const candidates = [];
  for (const root of roots) {
    for (const el of Array.from(root.querySelectorAll('button, a, span, div, [role="button"]'))) {
      const label = text(el).replace(/\\s+/g, '');
      if (label === '在线简历') {
        const rect = el.getBoundingClientRect();
        candidates.push({ el, area: rect.width * rect.height });
      }
    }
  }
  candidates.sort((a, b) => a.area - b.area);
  const targetItem = candidates.find((item) => isVisible(item.el));
  const target = targetItem?.el || null;
  if (!target) {
    return JSON.stringify({ opened: false, selector: 'text:在线简历', reason: 'not_found' });
  }
  target.scrollIntoView({ block: 'center' });
  target.click();
  for (let i = 0; i < 24; i += 1) {
    await wait(250);
    if (hasResumePanel()) {
      return JSON.stringify({ opened: true, selector: 'text:在线简历', text: text(target), waits: i + 1 });
    }
  }
  return JSON.stringify({ opened: false, selector: 'text:在线简历', text: text(target), reason: 'resume_panel_not_loaded' });
})()
""".strip()

        return self._evaluate_json(websocket_url, expression, timeout=10)

    def click_first_common_phrase(self, url_contains: str | None = "/web/chat/index") -> dict[str, Any]:
        if self.mock_dir is not None:
            fixture = self.mock_dir / "first_common_phrase.json"
            if fixture.exists():
                return json.loads(fixture.read_text(encoding="utf-8"))
            return {
                "clicked": True,
                "selector": "text:\u5e38\u7528\u8bed",
                "phraseText": "\u4f60\u597d\u554a\uff0c\u53ef\u4ee5\u804a\u4e00\u804a~",
                "mock": True,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(async () => {
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (node) => node ? (node.innerText || node.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none';
  };
  const root = document.querySelector('.conversation-operate')
    || document.querySelector('.chat-conversation, .conversation, .chat-main, .chat-container')
    || document;
  const commonButton = document.querySelector('.conversation-operate .toolbar-icon.changyongyu')
    || Array.from(root.querySelectorAll('.operate-icon-item, button, a, span, div, [role="button"]'))
      .find((el) => isVisible(el) && text(el).replace(/\\s+/g, '') === '常用语');
  if (!commonButton) {
    return JSON.stringify({
      clicked: false,
      selector: 'text:常用语',
      reason: 'common_phrase_button_not_found',
      visibleButtons: Array.from(root.querySelectorAll('button, a, [role="button"], span, div'))
        .filter(isVisible)
        .map((el) => text(el))
        .filter(Boolean)
        .slice(0, 60)
    });
  }
  commonButton.click();
  await wait(700);
  const panelCandidates = Array.from(document.querySelectorAll(
    '.phrase-content, .boss-popover, .popover, .common-phrase, .phrase-list, [class*="phrase"]'
  )).filter(isVisible);
  const panel = panelCandidates.find((el) => el.classList.contains('phrase-content'))
    || panelCandidates
    .filter((el) => text(el).length > 0)
    .sort((a, b) => text(b).length - text(a).length)[0]
    || null;
  if (!panel) {
    return JSON.stringify({
      clicked: false,
      selector: 'first_common_phrase',
      reason: 'common_phrase_panel_not_found'
    });
  }
  const phraseCandidates = Array.from(panel.querySelectorAll('li, p, a, span, div, [role="button"]'))
    .filter(isVisible)
    .map((el) => ({ el, value: text(el), className: String(el.className || '') }))
    .filter((item) => {
      const value = item.value.replace(/\\s+/g, ' ').trim();
      if (!value) return false;
      if (value.includes('常用语') || value.includes('快捷回复') || value.includes('话术')) return false;
      if (value.includes('添加') || value.includes('管理') || value.includes('搜索') || value.includes('设置')) return false;
      if (item.className.includes('sentence-blank') || item.className.includes('link-add') || item.className.includes('title')) return false;
      return item.value.length >= 2 && item.value.length <= 200;
    });
  const target = phraseCandidates[0]?.el || null;
  if (!target) {
    return JSON.stringify({
      clicked: false,
      selector: 'first_common_phrase',
      reason: 'common_phrase_not_found',
      panelText: text(panel).slice(0, 500)
    });
  }
  const phraseText = text(target);
  target.click();
  return JSON.stringify({ clicked: true, selector: 'first_common_phrase', phraseText });
})()
""".strip()

        return self._evaluate_json(websocket_url, expression, timeout=10)

    def send_current_message(self, url_contains: str | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "sent": True,
                "selector": ".conversation-editor .submit.active",
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(() => {
  const input = document.querySelector('.boss-chat-editor-input, .chat-input, [contenteditable="true"]');
  const text = input ? (input.innerText || input.textContent || '').trim() : '';
  if (!text) {
    return JSON.stringify({ sent: false, selector: '.conversation-editor .submit.active', reason: 'empty_input' });
  }
  const target = document.querySelector('.conversation-editor .submit.active');
  if (!target) {
    return JSON.stringify({ sent: false, selector: '.conversation-editor .submit.active', reason: 'not_found' });
  }
  target.click();
  return JSON.stringify({ sent: true, selector: '.conversation-editor .submit.active' });
})()
""".strip()

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True},
            )
        finally:
            ws.close()

        return json.loads(response["result"]["result"]["value"])

    def download_resume(self, url_contains: str | None = None, downloads_dir: Path | None = None) -> dict[str, Any]:
        if self.mock_dir is not None:
            return json.loads((self.mock_dir / "download_resume.json").read_text(encoding="utf-8"))

        if downloads_dir is None:
            downloads_dir = Path.home() / "Downloads"

        started_at = time.time()

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        ws = self._connect_cdp(websocket_url, timeout=5)
        try:
            self._send_cdp_command(ws, method="Page.bringToFront", params={})
            preview_response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": build_attachment_preview_probe_expression(), "returnByValue": True},
            )
            preview_probe = json.loads(preview_response["result"]["result"]["value"])
            if not preview_probe.get("found"):
                return {"clicked": False, "downloaded": False, "file": ""}
            probe: dict[str, Any] = {"found": False}
            probe_deadline = time.time() + 5
            while time.time() < probe_deadline:
                response = self._send_cdp_command(
                    ws,
                    method="Runtime.evaluate",
                    params={"expression": build_download_click_probe_expression(), "returnByValue": True},
                )
                probe = json.loads(response["result"]["result"]["value"])
                if probe.get("found"):
                    break
                time.sleep(0.5)
            if not probe.get("found"):
                return {"clicked": False, "downloaded": False, "file": ""}

            x = probe["x"]
            y = probe["y"]
            self._send_cdp_command(
                ws,
                method="Input.dispatchMouseEvent",
                params={"type": "mouseMoved", "x": x, "y": y, "button": "left", "clickCount": 1},
            )
            self._send_cdp_command(
                ws,
                method="Input.dispatchMouseEvent",
                params={"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
            )
            self._send_cdp_command(
                ws,
                method="Input.dispatchMouseEvent",
                params={"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
            )
        finally:
            ws.close()

        end = time.time() + 10
        while time.time() < end:
            latest = self.find_latest_downloaded_file(downloads_dir=downloads_dir, not_before=started_at)
            if latest is not None:
                return {
                    "clicked": True,
                    "downloaded": True,
                    "file": str(latest),
                }
            time.sleep(1)

        return {
            "clicked": True,
            "downloaded": False,
            "file": "",
        }

    def find_latest_downloaded_file(self, downloads_dir: Path, not_before: float) -> Path | None:
        if not downloads_dir.exists():
            return None

        candidates = [
            file for file in downloads_dir.iterdir()
            if file.is_file()
            and not file.name.endswith(".crdownload")
            and file.stat().st_mtime >= not_before
        ]
        if not candidates:
            return None
        return sorted(candidates, key=lambda item: item.stat().st_mtime, reverse=True)[0]

    def pin_recommend_page(self, url_contains: str) -> None:
        if self.mock_dir is not None:
            self._mock_recommend_viewport = 0
            return
        from urllib.parse import urlsplit

        matches = [
            page for page in self.list_pages()
            if page.get("type") == "page"
            and urlsplit(page.get("url", "")).scheme == "https"
            and urlsplit(page.get("url", "")).hostname == "www.zhipin.com"
            and urlsplit(page.get("url", "")).path.rstrip("/") in {"/web/chat/recommend", "/web/boss/recommend"}
            and url_contains in page.get("url", "")
        ]
        if len(matches) != 1 or not matches[0].get("id") or not matches[0].get("webSocketDebuggerUrl"):
            # 推荐牛人标签页缺失时，先尝试跳转过去再重查，而不是直接报错
            try:
                self.ensure_recommend_page(url_contains)
            except (OSError, ValueError):
                raise ValueError("unique_recommendation_tab_required")
            matches = [
                page for page in self.list_pages()
                if page.get("type") == "page"
                and urlsplit(page.get("url", "")).scheme == "https"
                and urlsplit(page.get("url", "")).hostname == "www.zhipin.com"
                and urlsplit(page.get("url", "")).path.rstrip("/") in {"/web/chat/recommend", "/web/boss/recommend"}
                and url_contains in page.get("url", "")
            ]
        if len(matches) != 1 or not matches[0].get("id") or not matches[0].get("webSocketDebuggerUrl"):
            raise ValueError("unique_recommendation_tab_required")
        self._recommend_page_id = matches[0]["id"]

    def _bring_recommend_to_front(self, websocket_url: str) -> None:
        """将推荐页标签置前；若 Chrome 窗口最小化则先恢复，确保 CDP 坐标点击能命中页面元素。

        窗口最小化时 Chrome 不处理 Input.dispatchMouseEvent 模拟输入，会导致点击下拉框
        「无反应」→ 下拉未展开（dropdown_open_failed）。这里用 getWindowForTarget 检查状态，
        最小化时用 setWindowBounds 恢复（最大化），再 Page.bringToFront。
        """
        if self.mock_dir is not None:
            return
        ws = None
        try:
            ws = self._connect_cdp(websocket_url, timeout=5)
            window = self._send_cdp_command(ws, "Browser.getWindowForTarget", {})
            window_id = (window.get("result") or {}).get("windowId")
            bounds = (window.get("result") or {}).get("bounds") or {}
            if window_id is not None and bounds.get("windowState") == "minimized":
                # 最小化 -> 先 normal 再 maximized（部分 Chrome 版本直接设 maximized 不生效）
                self._send_cdp_command(ws, "Browser.setWindowBounds",
                                       {"windowId": window_id, "bounds": {"windowState": "normal"}})
                self._send_cdp_command(ws, "Browser.setWindowBounds",
                                       {"windowId": window_id, "bounds": {"windowState": "maximized"}})
            self._send_cdp_command(ws, "Page.bringToFront", {})
        except (OSError, WebSocketException, RuntimeError, ValueError):
            pass
        finally:
            if ws is not None:
                ws.close()

    def activate_recommend_page(self, url_contains: str) -> None:
        if self.mock_dir is not None:
            return
        self.release_recommend_page()
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        ws = self._connect_cdp(page["webSocketDebuggerUrl"], timeout=10)
        try:
            # 窗口最小化时 CDP 坐标点击不生效：先恢复窗口再置前
            window = self._send_cdp_command(ws, "Browser.getWindowForTarget", {})
            window_id = (window.get("result") or {}).get("windowId")
            bounds = (window.get("result") or {}).get("bounds") or {}
            if window_id is not None and bounds.get("windowState") == "minimized":
                self._send_cdp_command(ws, "Browser.setWindowBounds",
                                       {"windowId": window_id, "bounds": {"windowState": "normal"}})
                self._send_cdp_command(ws, "Browser.setWindowBounds",
                                       {"windowId": window_id, "bounds": {"windowState": "maximized"}})
            response = self._send_cdp_command(ws, "Page.bringToFront", {})
            if response.get("error"):
                raise RuntimeError("recommendation_tab_activation_failed")
            response = self._send_cdp_command(ws, "Emulation.setFocusEmulationEnabled", {"enabled": True})
            if response.get("error"):
                raise RuntimeError("recommendation_focus_emulation_failed")
        except BaseException:
            ws.close()
            raise
        self._recommend_focus_socket = ws

    def release_recommend_page(self) -> None:
        ws = self._recommend_focus_socket
        self._recommend_focus_socket = None
        if ws is not None:
            ws.close()

    def open_recommend_page(self, url_contains: str | None = "/web/chat/recommend") -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "opened": True,
                "url": "https://www.zhipin.com/web/chat/recommend",
                "mock": True,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = """
(() => {
  const isRecommend = location.href.includes('/web/chat/recommend') || location.href.includes('/web/boss/recommend');
  return JSON.stringify({
    opened: isRecommend,
    navigated: false,
    url: location.href,
    reason: isRecommend ? '' : 'current_page_is_not_recommend'
  });
})()
""".strip()
        return self._evaluate_json(websocket_url, expression)

    def has_recommend_filter_tags(self, url_contains: str) -> bool:
        if self.mock_dir is not None:
            return False
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        result = self._evaluate_json(page["webSocketDebuggerUrl"], build_recommend_filter_tags_expression())
        # 无法判断页面标签时保守处理：按「有残留」对待，避免用脏筛选跑一批人
        return result.get("active") is not False

    def sync_recommend_city(self, url_contains: str, enabled: bool, *, verify_only=False) -> bool:
        if self.mock_dir is not None:
            return True
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        result = self._evaluate_json(page["webSocketDebuggerUrl"],
                                     build_city_filter_expression(enabled, verify_only), timeout=12)
        return bool(result and result.get("verified") is True)

    def check_recommend_filters(self, url_contains: str, expected: dict[str, str], *, reset=False) -> dict:
        """提交清除后重新打开面板，或核对本次已提交的全部选项。"""
        if self.mock_dir is not None:
            return {"verified": True}
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        state = self._evaluate_json(page["webSocketDebuggerUrl"],
                                    build_recommend_filter_check_expression(reset), timeout=20)
        wanted = {}
        for key, value in expected.items():
            name = self._normalize_recommend_filter_key(key)
            values = sorted(value.split(","))
            if name in wanted and wanted[name] != values:
                return {"verified": False}
            wanted[name] = values
        return {**state, "verified": state.get("closed") is True and state.get("selected") == wanted}

    def clear_recommend_major_filter(self, url_contains: str = "/web/chat/recommend") -> dict[str, Any]:
        """清理 BOSS 推荐页残留的「专业」筛选；未声明专业时必须清空，否则页面仍按上次专业过滤。

        返回值 ``cleared`` 为 True 表示当前页面已没有生效的专业筛选（原本为空或已清掉、仅剩「不限」）。
        """
        if self.mock_dir is not None:
            return {"cleared": True, "selectedBefore": [], "remaining": []}
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")
        expression = build_clear_recommend_major_filter_expression()
        return self._evaluate_json(websocket_url, expression, timeout=30) or {"cleared": False}

    def apply_recommend_filters(
        self,
        job_title: str,
        city: str,
        filters: dict[str, Any] | None = None,
        url_contains: str | None = "/web/chat/recommend",
        operation_delay_seconds: float = 0,
        max_filter_retries: int = 2,
        _attempt: int = 1,
        confirmed_page_filters: bool = False,
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            tasks = [
                {
                    "rawKey": str(key),
                    "rawValue": value,
                    "expectedValues": self._split_filter_values(value),
                    "clickedValues": self._split_filter_values(value),
                    "missingValues": [],
                    "normalizedKey": self._normalize_recommend_filter_key(key),
                    "controlType": "mock",
                    "status": "verified",
                    "evidence": ["mock"],
                }
                for key, value in (filters or {}).items()
            ]
            return {
                "searched": True,
                "jobTitle": job_title,
                "city": city,
                "filters": filters or {},
                "appliedFilters": list((filters or {}).keys()),
                "clickedFilters": list((filters or {}).keys()),
                "missingFilters": [],
                "unverifiedFilters": [],
                "filterTasks": tasks,
                "filterVerificationPassed": True,
                "clearedFilters": [],
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        raw_filters = filters or {}
        age_filter_items = [
            (key, value) for key, value in raw_filters.items()
            if self._is_age_filter_key(key) and self._parse_age_range(value)
        ]
        remaining_filters = {
            key: value for key, value in raw_filters.items()
            if key not in {item[0] for item in age_filter_items}
        }
        escaped_job_title = json.dumps(job_title, ensure_ascii=False)
        escaped_city = json.dumps(city, ensure_ascii=False)
        escaped_filters = json.dumps(remaining_filters, ensure_ascii=False)
        expression = build_apply_recommend_filters_expression(
            escaped_job_title=escaped_job_title,
            escaped_city=escaped_city,
            escaped_filters=escaped_filters,
            escaped_auto_confirm="false" if age_filter_items else "true",
            operation_delay_seconds=operation_delay_seconds,
        )
        option_count = sum(len(self._split_filter_values(value)) for value in remaining_filters.values())
        filter_action_count = max(1, option_count + len(age_filter_items))
        expression_timeout = max(
            20,
            int(20 + ((operation_delay_seconds or 1) * max(3, filter_action_count * 4))),
        )
        payload = self._evaluate_json(websocket_url, expression, timeout=expression_timeout)
        age_applied_filters: list[str] = []
        age_clicked_filters: list[str] = []
        age_missing_filters: list[str] = []
        age_special_filters: dict[str, Any] = {}
        age_filter_tasks: list[dict[str, Any]] = []
        for key, value in age_filter_items:
            result = self._apply_recommend_age_slider(
                websocket_url=websocket_url,
                raw_value=value,
                confirm=False,
                operation_delay_seconds=operation_delay_seconds,
            )
            age_special_filters[key] = result
            if result.get("applied"):
                age_clicked_filters.append(key)
            if result.get("applied"):
                if result.get("verified"):
                    age_applied_filters.append(key)
            else:
                age_missing_filters.append(key)
            age_filter_tasks.append(
                {
                    "rawKey": str(key),
                    "rawValue": value,
                    "expectedValues": self._split_filter_values(value),
                    "clickedValues": [str(value)] if result.get("applied") else [],
                    "missingValues": [] if result.get("applied") else [str(value)],
                    "normalizedKey": self._normalize_recommend_filter_key(key),
                    "controlType": result.get("method") or "slider",
                    "status": "verified" if result.get("verified") else ("unverified" if result.get("applied") else "missing"),
                    "evidence": ["age_slider_actual_value"] if result.get("verified") else [],
                    "actual": result.get("actual", []),
                    "verified": bool(result.get("verified")),
                }
            )
        stage_verified = all(payload.get("verification", {}).get(key, {}).get("verified") for key in remaining_filters)
        age_ready = bool(age_filter_items) and stage_verified and len(age_applied_filters) == len(age_filter_items)
        require_closed = confirmed_page_filters and bool(age_filter_items)
        should_confirm = age_ready if require_closed else (payload.get("needsConfirm") or age_clicked_filters)
        if should_confirm and not payload.get("confirmed"):
            confirm_result = (self._confirm_recommend_filter_panel(websocket_url, exact_only=True) if require_closed
                              else self._confirm_recommend_filter_panel(websocket_url))
            if operation_delay_seconds > 0:
                time.sleep(operation_delay_seconds)
            payload["confirmResult"] = confirm_result
            payload["confirmed"] = bool(confirm_result.get("clicked") and
                                        (not require_closed or confirm_result.get("panelClosed")))
        payload["filters"] = raw_filters
        payload.setdefault("specialFilters", {}).update(age_special_filters)
        payload["appliedFilters"] = payload.get("appliedFilters", []) + age_applied_filters
        payload["clickedFilters"] = payload.get("clickedFilters", []) + age_clicked_filters
        payload["missingFilters"] = payload.get("missingFilters", []) + age_missing_filters
        payload["filterTasks"] = payload.get("filterTasks", []) + age_filter_tasks
        verification = payload.setdefault("verification", {})
        for key, value in age_filter_items:
            result = age_special_filters.get(key, {})
            verification[key] = {
                "applied": bool(result.get("applied")),
                "verified": bool(result.get("verified")) and (not require_closed or bool(payload.get("confirmed"))),
                "expected": value,
                "actual": result.get("actual", []),
            }
        if require_closed and not payload.get("confirmed"):
            for key in remaining_filters:
                verification.setdefault(key, {})["verified"] = False
        payload["unverifiedFilters"] = [
            str(key) for key, item in verification.items()
            if not item.get("verified")
        ]
        unverified_filters = [str(item) for item in payload.get("unverifiedFilters", [])]
        if unverified_filters:
            missing = list(payload.get("missingFilters", []))
            payload["missingFilters"] = missing + [item for item in unverified_filters if item not in missing]
        if not unverified_filters and raw_filters:
            time.sleep(1.0)
            result_verification = self._verify_recommend_result_filters(websocket_url, raw_filters)
            payload["resultVerification"] = result_verification
            failed_result_filters = [
                str(item.get("key") or "")
                for item in result_verification.get("failedFilters", [])
                if item.get("key")
            ]
            payload["resultFailedFilters"] = failed_result_filters
            payload["resultVerificationPassed"] = not failed_result_filters
        elif raw_filters:
            payload.setdefault("resultVerification", None)
            payload.setdefault("resultFailedFilters", [])
            payload.setdefault("resultVerificationPassed", False)
        payload["filterVerificationPassed"] = not unverified_filters
        payload["skippedSearch"] = not (
            payload.get("applied", {}).get("jobTitle", {}).get("applied")
            or payload.get("applied", {}).get("city", {}).get("applied")
            or payload.get("appliedFilters")
        )
        failed_retry_filters = self._recommend_failed_retry_filters(raw_filters, payload)
        if failed_retry_filters and _attempt <= max(0, max_filter_retries):
            retry_payload = self.apply_recommend_filters(
                job_title=job_title,
                city=city,
                filters=failed_retry_filters,
                url_contains=url_contains,
                operation_delay_seconds=operation_delay_seconds,
                max_filter_retries=max_filter_retries,
                _attempt=_attempt + 1,
                confirmed_page_filters=confirmed_page_filters,
            )
            return self._merge_recommend_filter_retry_payloads(
                base=payload,
                retry=retry_payload,
                raw_filters=raw_filters,
                retried_filters=failed_retry_filters,
                attempt=_attempt + 1,
            )
        payload.setdefault("retryCount", _attempt - 1)
        payload.setdefault("retryHistory", [])
        return payload

    @staticmethod
    def _recommend_failed_retry_filters(
        raw_filters: dict[str, Any],
        payload: dict[str, Any],
    ) -> dict[str, str]:
        verification = payload.get("verification") or {}
        failed_keys: list[str] = []
        for key in payload.get("unverifiedFilters", []) or []:
            if str(key) not in failed_keys:
                failed_keys.append(str(key))
        for key in payload.get("missingFilters", []) or []:
            key_text = str(key)
            item = verification.get(key_text) or {}
            if (not item or not item.get("verified")) and key_text not in failed_keys:
                failed_keys.append(key_text)
        retry_filters: dict[str, Any] = {}
        for key, value in raw_filters.items():
            if str(key) not in failed_keys:
                continue
            item = verification.get(str(key)) or verification.get(key) or {}
            missing_values = [
                str(item_value)
                for item_value in item.get("missingValues", [])
                if str(item_value).strip()
            ]
            retry_filters[key] = ",".join(missing_values) if missing_values else value
        return retry_filters

    @classmethod
    def _merge_recommend_filter_retry_payloads(
        cls,
        base: dict[str, Any],
        retry: dict[str, Any],
        raw_filters: dict[str, Any],
        retried_filters: dict[str, Any],
        attempt: int,
    ) -> dict[str, Any]:
        merged = {**base, **retry}
        merged["filters"] = raw_filters
        merged["previousAttempt"] = base
        merged["retryCount"] = max(
            int(base.get("retryCount") or 0),
            int(retry.get("retryCount") or 0),
            attempt - 1,
        )
        merged["retryHistory"] = [
            *list(base.get("retryHistory") or []),
            {"attempt": attempt, "filters": retried_filters},
            *list(retry.get("retryHistory") or []),
        ]

        special_filters = {
            **(base.get("specialFilters") or {}),
            **(retry.get("specialFilters") or {}),
        }
        verification = {
            **(base.get("verification") or {}),
            **(retry.get("verification") or {}),
        }
        merged["specialFilters"] = special_filters
        merged["verification"] = verification
        merged["clearedFilters"] = list(retry.get("clearedFilters") or base.get("clearedFilters") or [])

        merged["filterTasks"] = cls._merge_filter_tasks(
            list(base.get("filterTasks") or []),
            list(retry.get("filterTasks") or []),
        )
        merged["appliedFilters"] = cls._ordered_unique(
            list(base.get("appliedFilters") or []) + list(retry.get("appliedFilters") or [])
        )
        merged["clickedFilters"] = cls._ordered_unique(
            list(base.get("clickedFilters") or []) + list(retry.get("clickedFilters") or [])
        )
        unverified = [
            str(key) for key in raw_filters
            if not (verification.get(str(key)) or verification.get(key) or {}).get("verified")
        ]
        merged["unverifiedFilters"] = unverified
        missing = cls._ordered_unique(
            [
                str(item) for item in (
                    list(base.get("missingFilters") or []) + list(retry.get("missingFilters") or []) + unverified
                )
                if str(item) in {str(key) for key in raw_filters}
                and not (verification.get(str(item)) or {}).get("verified")
            ]
        )
        merged["missingFilters"] = missing
        merged["filterVerificationPassed"] = not unverified
        merged["skippedSearch"] = not (
            merged.get("applied", {}).get("jobTitle", {}).get("applied")
            or merged.get("applied", {}).get("city", {}).get("applied")
            or merged.get("appliedFilters")
        )
        return merged

    @staticmethod
    def _merge_filter_tasks(
        base_tasks: list[dict[str, Any]],
        retry_tasks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for task in base_tasks + retry_tasks:
            key = str(task.get("rawKey") or "")
            if not key:
                key = f"__index_{len(order)}"
            if key not in merged:
                order.append(key)
            merged[key] = task
        return [merged[key] for key in order]

    @staticmethod
    def _ordered_unique(items: list[Any]) -> list[Any]:
        result: list[Any] = []
        seen: set[str] = set()
        for item in items:
            key = str(item)
            if key in seen:
                continue
            seen.add(key)
            result.append(item)
        return result

    @staticmethod
    def _split_filter_values(value: Any) -> list[str]:
        if isinstance(value, (list, tuple, set)):
            raw_items = [str(item) for item in value]
        else:
            raw_items = re.split(r"[,，、;；|]|(?:\s+or\s+)|或", str(value or ""), flags=re.IGNORECASE)
        return [item.strip() for item in raw_items if item.strip()]

    @staticmethod
    def _normalize_recommend_filter_key(key: str) -> str:
        # 统一规范英文与中文筛选别名，避免键名分叉
        raw = str(key or "").strip().lower()
        aliases = {
            "salary": "薪资待遇",
            "薪资": "薪资待遇",
            "薪资待遇": "薪资待遇",
            "薪资待遇[单选]": "薪资待遇",
            "experience": "经验要求",
            "经验": "经验要求",
            "工作经验": "经验要求",
            "经验要求": "经验要求",
            "education": "学历要求",
            "degree": "学历要求",
            "学历": "学历要求",
            "学历要求": "学历要求",
            "active": "活跃度",
            "活跃": "活跃度",
            "活跃度": "活跃度",
        }
        return aliases.get(raw, str(key or "").strip())

    def _verify_recommend_result_filters(
        self,
        websocket_url: str,
        filters: dict[str, Any],
        sample_size: int = 8,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        candidates: list[dict[str, Any]] = []
        last_error = ""
        for _ in range(6):
            try:
                payload = self._evaluate_json(
                    websocket_url,
                    build_capture_recommend_candidates_expression_v2(max_count=sample_size),
                    timeout=10,
                )
                candidates = payload.get("candidates", [])
                if candidates:
                    break
            except Exception as exc:
                last_error = str(exc)
            time.sleep(0.8)
        if last_error and not candidates:
            return {
                "verified": False,
                "reason": "capture_candidates_failed",
                "error": last_error,
                "failedFilters": [{"key": key, "reason": "capture_failed"} for key in filters],
            }
        if not candidates:
            return {
                "verified": False,
                "reason": "no_candidates_after_filter",
                "failedFilters": [{"key": key, "reason": "no_candidates"} for key in filters],
                "sampleCount": 0,
            }

        failed_filters: list[dict[str, Any]] = []
        checks: dict[str, Any] = {}
        for key, expected in filters.items():
            normalized_key = str(key).lower()
            if self._is_age_filter_key(key):
                age_range = self._parse_age_range(expected)
                if not age_range:
                    continue
                lower, upper = age_range
                mismatches = []
                unknown = []
                for item in candidates:
                    raw = str(item.get("detailTextPreview") or "")
                    match = re.search(r"(\d{1,2})\s*\u5c81", raw)
                    if not match:
                        unknown.append(item.get("candidateName") or item.get("cardIndex"))
                        continue
                    age = int(match.group(1))
                    if age < lower or age > upper:
                        mismatches.append(
                            {
                                "candidate": item.get("candidateName"),
                                "age": age,
                                "preview": raw[:120],
                            }
                        )
                checks[key] = {"expected": expected, "mismatches": mismatches, "unknown": unknown}
                if mismatches:
                    failed_filters.append({"key": key, "reason": "candidate_age_out_of_range", "mismatches": mismatches})
            elif any(label in normalized_key for label in ("\u5b66\u5386", "\u6559\u80b2")):
                expected_levels = [
                    level for level in (
                        self._normalize_education_level(value)
                        for value in self._split_filter_values(expected)
                    )
                    if level
                ]
                if not expected_levels:
                    continue
                mismatches = []
                unknown = []
                for item in candidates:
                    raw = str(item.get("detailTextPreview") or "")
                    level = self._highest_education_level(raw)
                    if not level:
                        unknown.append(item.get("candidateName") or item.get("cardIndex"))
                        continue
                    if not any(self._education_meets(level, expected_level) for expected_level in expected_levels):
                        mismatches.append(
                            {
                                "candidate": item.get("candidateName"),
                                "education": level,
                                "preview": raw[:120],
                            }
                        )
                checks[key] = {"expected": expected, "mismatches": mismatches, "unknown": unknown}
                if mismatches:
                    failed_filters.append({"key": key, "reason": "candidate_education_below_expected", "mismatches": mismatches})
            elif any(label in normalized_key for label in ("\u85aa\u8d44", "\u5f85\u9047")):
                salary_ranges = [
                    salary_range for salary_range in (
                        self._parse_salary_range(value)
                        for value in self._split_filter_values(expected)
                    )
                    if salary_range
                ]
                if not salary_ranges:
                    continue
                mismatches = []
                unknown = []
                for item in candidates:
                    raw_salary = str(item.get("salary") or "")
                    parsed = self._parse_salary_range(raw_salary)
                    if not parsed:
                        unknown.append(item.get("candidateName") or item.get("cardIndex"))
                        continue
                    item_lower, item_upper = parsed
                    if not any(item_upper >= lower and item_lower <= upper for lower, upper in salary_ranges):
                        mismatches.append(
                            {
                                "candidate": item.get("candidateName"),
                                "salary": raw_salary,
                                "preview": str(item.get("detailTextPreview") or "")[:120],
                            }
                        )
                checks[key] = {"expected": expected, "mismatches": mismatches, "unknown": unknown}
                if mismatches:
                    failed_filters.append({"key": key, "reason": "candidate_salary_out_of_range", "mismatches": mismatches})
            elif any(label in normalized_key for label in ("\u7ecf\u9a8c", "\u5de5\u4f5c\u7ecf\u9a8c")):
                experience_ranges = [
                    experience_range for experience_range in (
                        self._parse_experience_filter_range(value)
                        for value in self._split_filter_values(expected)
                    )
                    if experience_range
                ]
                if not experience_ranges:
                    continue
                mismatches = []
                unknown = []
                for item in candidates:
                    raw = str(item.get("detailTextPreview") or "")
                    years = self._parse_card_work_years(raw)
                    if years is None:
                        unknown.append(item.get("candidateName") or item.get("cardIndex"))
                        continue
                    if not any(lower <= years <= upper for lower, upper in experience_ranges):
                        mismatches.append(
                            {
                                "candidate": item.get("candidateName"),
                                "workYears": years,
                                "preview": raw[:120],
                            }
                        )
                checks[key] = {"expected": expected, "mismatches": mismatches, "unknown": unknown}
                if mismatches:
                    failed_filters.append({"key": key, "reason": "candidate_experience_out_of_range", "mismatches": mismatches})
        return {
            "verified": not failed_filters,
            "sampleCount": len(candidates),
            "checks": checks,
            "failedFilters": failed_filters,
            "candidates": candidates,
        }

    @staticmethod
    def _normalize_education_level(value: str) -> str:
        raw = str(value or "")
        levels = ["\u521d\u4e2d", "\u4e2d\u4e13", "\u9ad8\u4e2d", "\u5927\u4e13", "\u672c\u79d1", "\u7855\u58eb", "\u7814\u7a76\u751f", "\u535a\u58eb"]
        for level in reversed(levels):
            if level in raw:
                return "\u7855\u58eb" if level == "\u7814\u7a76\u751f" else level
        return ""

    @staticmethod
    def _highest_education_level(value: str) -> str:
        raw = str(value or "")
        order = ["\u521d\u4e2d", "\u4e2d\u4e13", "\u9ad8\u4e2d", "\u5927\u4e13", "\u672c\u79d1", "\u7855\u58eb", "\u7814\u7a76\u751f", "\u535a\u58eb"]
        found = [level for level in order if level in raw]
        if "\u7814\u7a76\u751f" in found:
            found.append("\u7855\u58eb")
        rank = {"\u521d\u4e2d": 1, "\u4e2d\u4e13": 2, "\u9ad8\u4e2d": 2, "\u5927\u4e13": 3, "\u672c\u79d1": 4, "\u7855\u58eb": 5, "\u7814\u7a76\u751f": 5, "\u535a\u58eb": 6}
        return max(found, key=lambda item: rank.get(item, 0), default="")

    @staticmethod
    def _education_meets(actual: str, expected: str) -> bool:
        rank = {"\u521d\u4e2d": 1, "\u4e2d\u4e13": 2, "\u9ad8\u4e2d": 2, "\u5927\u4e13": 3, "\u672c\u79d1": 4, "\u7855\u58eb": 5, "\u7814\u7a76\u751f": 5, "\u535a\u58eb": 6}
        return rank.get(actual, 0) >= rank.get(expected, 0)

    @staticmethod
    def _parse_salary_range(value: str) -> tuple[int, int] | None:
        raw = str(value or "").lower()
        numbers = [int(item) for item in re.findall(r"\d+", raw)]
        if not numbers:
            return None
        if len(numbers) == 1:
            return numbers[0], numbers[0]
        lower, upper = numbers[0], numbers[1]
        if lower > upper:
            lower, upper = upper, lower
        return lower, upper

    @staticmethod
    def _parse_experience_filter_range(value: str) -> tuple[int, int] | None:
        raw = str(value or "")
        if "\u4e0d\u9650" in raw:
            return None
        if "\u5e94\u5c4a" in raw or "\u5728\u6821" in raw:
            return 0, 0
        numbers = [int(item) for item in re.findall(r"\d+", raw)]
        if not numbers:
            return None
        if "\u4ee5\u4e0a" in raw or len(numbers) == 1:
            return numbers[0], 99
        lower, upper = numbers[0], numbers[1]
        if lower > upper:
            lower, upper = upper, lower
        return lower, upper

    @staticmethod
    def _parse_card_work_years(value: str) -> int | None:
        raw = str(value or "")
        if "\u5e94\u5c4a" in raw or "\u5728\u6821" in raw:
            return 0
        match = re.search(r"(\d{1,2})\s*\u5e74(?:\s|\u672c\u79d1|\u5927\u4e13|\u7855\u58eb|\u535a\u58eb|\u9ad8\u4e2d|\u4e2d\u4e13)", raw)
        if match:
            return int(match.group(1))
        match = re.search(r"(\d{1,2})\s*\u5e74\u4ee5\u4e0a", raw)
        if match:
            return int(match.group(1))
        return None

    @staticmethod
    def _is_age_filter_key(key: str) -> bool:
        normalized = str(key or "").strip().lower()
        age_labels = ("年龄", "年纪", "age")
        return any(label.lower() in normalized for label in age_labels)

    @staticmethod
    def _parse_age_range(raw_value: str) -> tuple[int, int] | None:
        digits: list[str] = []
        current = ""
        for char in str(raw_value):
            if char.isdigit():
                current += char
            elif current:
                digits.append(current)
                current = ""
        if current:
            digits.append(current)
        if len(digits) < 2:
            return None
        lower = int(digits[0])
        upper = int(digits[1])
        if lower > upper:
            lower, upper = upper, lower
        return lower, upper

    def _apply_recommend_age_slider(
        self,
        websocket_url: str,
        raw_value: str,
        confirm: bool = True,
        operation_delay_seconds: float = 0,
    ) -> dict[str, Any]:
        age_range = self._parse_age_range(raw_value)
        if not age_range:
            return {"applied": False, "reason": "invalid_age_range"}
        lower, upper = age_range

        open_result = self._recommend_filter_panel_state(websocket_url)
        if not open_result.get("panelOpen"):
            filter_button = open_result.get("filterButton")
            if not filter_button:
                return {"applied": False, "reason": "filter_button_not_found"}
            self._dispatch_mouse_click(websocket_url, filter_button["x"], filter_button["y"])
            time.sleep(operation_delay_seconds if operation_delay_seconds > 0 else 0.6)

        slider = self._read_age_values_until_ready(websocket_url)
        if not self._is_age_slider_ready(slider):
            forced = self._force_recommend_age_slider_value(websocket_url, lower, upper)
            time.sleep(0.5)
            slider = self._read_age_values_until_ready(websocket_url, max_attempts=2)
            slider["forceSet"] = forced
            if not self._is_age_slider_ready(slider):
                return {"applied": False, "reason": "age_slider_not_found", "state": slider}

        lower_result = self._drag_age_handle_until_value(websocket_url, 0, lower)
        if operation_delay_seconds > 0:
            time.sleep(operation_delay_seconds)
        upper_result = self._drag_age_handle_until_value(websocket_url, 1, upper)
        if operation_delay_seconds > 0:
            time.sleep(operation_delay_seconds)
        age_attempts = lower_result.get("attempts", []) + upper_result.get("attempts", [])

        verified_slider = self._read_age_values(websocket_url)
        verified_labels = [str(dot.get("label") or "") for dot in verified_slider.get("dots", [])[:2]]
        verified = str(lower) in verified_labels and str(upper) in verified_labels

        confirm_button = self._recommend_filter_panel_state(websocket_url).get("confirmButton")
        if confirm and confirm_button:
            self._dispatch_mouse_click(websocket_url, confirm_button["x"], confirm_button["y"])
            time.sleep(operation_delay_seconds if operation_delay_seconds > 0 else 1.0)

        return {
            "applied": True,
            "method": "cdp_slider",
            "min": lower,
            "max": upper,
            "calibratedFrom": [dot.get("label") for dot in sorted(slider.get("dots", [])[:2], key=lambda item: item["x"])],
            "actual": verified_labels,
            "verified": verified,
            "ageAttempts": age_attempts,
            "lowerResult": lower_result,
            "upperResult": upper_result,
            "fallbackScale": lower_result.get("fallbackScale") or upper_result.get("fallbackScale"),
            "reason": "" if verified else self._age_failure_reason(lower, upper, verified_labels, lower_result, upper_result),
            "confirmed": bool(confirm and confirm_button),
            "frameUrl": slider.get("frameUrl", ""),
        }

    def _age_failure_reason(
        self,
        lower: int,
        upper: int,
        actual: list[str],
        lower_result: dict[str, Any],
        upper_result: dict[str, Any],
    ) -> str:
        if not lower_result.get("verified"):
            actual_lower = (actual or ["\u672a\u77e5"])[0]
            return f"\u5e74\u9f84\u5de6\u6ed1\u5757\u76ee\u6807{lower}\uff0c\u8fde\u7eed{lower_result.get('attemptCount', 0)}\u6b21\u540e\u4ecd\u4e3a{actual_lower}"
        if not upper_result.get("verified"):
            actual_upper = actual[1] if len(actual) > 1 else "\u672a\u77e5"
            if upper_result.get("reason") == "age_unlimited_not_resolved" or any(
                item.get("beforeUnlimited") or item.get("afterUnlimited")
                for item in upper_result.get("attempts", [])
            ):
                return f"\u5e74\u9f84\u53f3\u6ed1\u5757\u76ee\u6807{upper}\uff0c\u4ece\u4e0d\u9650\u5411\u5de6\u62d6\u52a8{upper_result.get('attemptCount', 0)}\u6b21\u540e\u4ecd\u672a\u8bfb\u5230{upper}\uff0c\u5b9e\u9645\u4e3a{actual_upper}"
            return f"\u5e74\u9f84\u53f3\u6ed1\u5757\u76ee\u6807{upper}\uff0c\u8fde\u7eed{upper_result.get('attemptCount', 0)}\u6b21\u540e\u4ecd\u4e3a{actual_upper}"
        return ""

    def _read_age_values(self, websocket_url: str) -> dict[str, Any]:
        return self._recommend_age_slider_state(websocket_url)

    def _read_age_values_until_ready(self, websocket_url: str, max_attempts: int = 6) -> dict[str, Any]:
        latest: dict[str, Any] = {}
        for attempt in range(1, max_attempts + 1):
            prep = self._prepare_recommend_age_slider(websocket_url, reopen=attempt in {4, 6})
            time.sleep(0.25 if attempt < 4 else 0.6)
            latest = self._read_age_values(websocket_url)
            latest["prepareAttempt"] = attempt
            latest["prepare"] = prep
            if self._is_age_slider_ready(latest):
                return latest
        return latest

    @staticmethod
    def _is_age_slider_ready(slider: dict[str, Any]) -> bool:
        rail = slider.get("rail") or {}
        dots = sorted(slider.get("dots", [])[:2], key=lambda item: item.get("x", 0))
        if not rail or float(rail.get("w") or 0) < 80 or len(dots) < 2:
            return False
        labels = [str(dot.get("label") or "").strip() for dot in dots]
        values = [dot.get("value") for dot in dots]
        if labels == ["0", "0"] or values == [0, 0]:
            return False
        if len(dots) == 1 and values[0] == 0:
            return False
        return True

    def _prepare_recommend_age_slider(self, websocket_url: str, reopen: bool = False) -> dict[str, Any]:
        expression = f"""
(async () => {{
  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const win = doc.defaultView || window;
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const visible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = win.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  }};
  const clickElement = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    for (const type of ['mouseover', 'mousemove', 'mousedown', 'mouseup', 'click']) {{
      el.dispatchEvent(new win.MouseEvent(type, {{
        bubbles: true,
        cancelable: true,
        view: win,
        clientX: x,
        clientY: y,
        button: 0,
        buttons: type === 'mousedown' ? 1 : 0
      }}));
    }}
    el.click?.();
    return true;
  }};
  const filterButton = () => Array.from(doc.querySelectorAll('.recommend-filter, .filter-label-wrap, .filter-label, button, a, span, label, li, div'))
    .filter((el) => visible(el) && text(el).includes('\\u7b5b\\u9009'))
    .sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width)[0];
  if ({str(reopen).lower()} && doc.querySelector('.filter-panel')) {{
    clickElement(filterButton());
    await delay(250);
  }}
  if (!doc.querySelector('.filter-panel')) {{
    clickElement(filterButton());
    await delay(500);
  }}
  const panel = doc.querySelector('.filter-panel');
  const age = doc.querySelector('.filter-item.age')
    || Array.from(doc.querySelectorAll('.filter-item, .condition-item, .filter-wrap'))
      .find((el) => text(el).includes('\\u5e74\\u9f84'));
  if (panel) {{
    panel.scrollTop = 0;
    for (const el of Array.from(panel.querySelectorAll('*'))) {{
      if (el.scrollHeight > el.clientHeight + 20) el.scrollTop = 0;
    }}
  }}
  if (age) {{
    age.scrollIntoView?.({{ block: 'center', inline: 'nearest' }});
    await delay(300);
    const parent = age.closest('.filter-panel, .filter-content, .condition-list') || panel;
    if (parent && parent.scrollHeight > parent.clientHeight) {{
      parent.scrollTop = Math.max(0, age.offsetTop - 80);
      await delay(300);
    }}
  }}
  const rail = age?.querySelector('.vue-slider-rail');
  const dots = Array.from(age?.querySelectorAll('.vue-slider > .vue-slider-dot, .vue-slider-rail > .vue-slider-dot') || []);
  const rect = (el) => {{
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {{ x: r.x, y: r.y, width: r.width, height: r.height, top: r.top, bottom: r.bottom }};
  }};
  return JSON.stringify({{
    panelOpen: Boolean(doc.querySelector('.filter-panel')),
    ageFound: Boolean(age),
    ageText: text(age).slice(0, 200),
    ageRect: rect(age),
    railRect: rect(rail),
    dotCount: dots.length,
    dots: dots.slice(0, 4).map((dot) => ({{ text: text(dot), rect: rect(dot) }})),
    frameUrl: frame?.src || ''
  }});
}})()
""".strip()
        return self._evaluate_json(websocket_url, expression, timeout=10)

    def _force_recommend_age_slider_value(self, websocket_url: str, lower: int, upper: int) -> dict[str, Any]:
        expression = f"""
(() => {{
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const age = doc.querySelector('.filter-item.age')
    || Array.from(doc.querySelectorAll('.filter-item, .condition-item, .filter-wrap'))
      .find((el) => text(el).includes('\\u5e74\\u9f84'));
  const slider = age?.querySelector('.vue-slider');
  const vue = slider?.__vue__;
  const parent = vue?.$parent;
  const before = {{
    value: vue?._props?.value,
    dotsValue: vue?._data?.control?.dotsValue,
    text: text(age),
    dotCount: age?.querySelectorAll('.vue-slider-dot').length || 0
  }};
  const target = [{int(lower)}, {int(upper)}];
  const calls = [];
  try {{
    if (vue?.setValue) {{
      vue.setValue(target);
      calls.push('vue.setValue');
    }}
  }} catch (error) {{
    calls.push('vue.setValue error ' + String(error));
  }}
  try {{
    if (parent?.changeAge) {{
      parent.changeAge(target);
      calls.push('parent.changeAge');
    }}
  }} catch (error) {{
    calls.push('parent.changeAge error ' + String(error));
  }}
  try {{
    vue?.$emit?.('change', target);
    calls.push('vue.emit.change');
  }} catch (error) {{
    calls.push('vue.emit.change error ' + String(error));
  }}
  const input = age?.querySelector('input[type="range"]');
  if (input) {{
    input.value = String({int(lower)});
    input.dispatchEvent(new Event('input', {{ bubbles: true }}));
    input.dispatchEvent(new Event('change', {{ bubbles: true }}));
    calls.push('input.change');
  }}
  return JSON.stringify({{
    applied: calls.length > 0,
    calls,
    before,
    after: {{
      value: vue?._props?.value,
      dotsValue: vue?._data?.control?.dotsValue,
      text: text(age),
      dotCount: age?.querySelectorAll('.vue-slider-dot').length || 0
    }}
  }});
}})()
""".strip()
        return self._evaluate_json(websocket_url, expression, timeout=10)

    def _drag_age_handle_until_value(
        self,
        websocket_url: str,
        handle_index: int,
        target_age: int,
        max_attempts: int = 8,
    ) -> dict[str, Any]:
        attempts: list[dict[str, Any]] = []
        pixels_per_year: float | None = None
        fallback_scale = None
        no_change_count = 0

        for attempt_index in range(1, max_attempts + 1):
            state = self._read_age_values(websocket_url)
            rail = state.get("rail") or {}
            dots = sorted(state.get("dots", [])[:2], key=lambda item: item.get("x", 0))
            if not rail or len(dots) < 2:
                return {
                    "verified": False,
                    "target": target_age,
                    "handleIndex": handle_index,
                    "attempts": attempts,
                    "attemptCount": len(attempts),
                    "reason": "age_slider_state_missing",
                }

            dot = dots[handle_index]
            current = dot.get("value")
            if current == target_age:
                return {
                    "verified": True,
                    "target": target_age,
                    "handleIndex": handle_index,
                    "actual": current,
                    "attempts": attempts,
                    "attemptCount": len(attempts),
                    "fallbackScale": fallback_scale,
                }
            if not isinstance(current, int):
                if not (handle_index == 1 and dot.get("isUnlimited")):
                    return {
                        "verified": False,
                        "target": target_age,
                        "handleIndex": handle_index,
                        "attempts": attempts,
                        "attemptCount": len(attempts),
                        "reason": "age_handle_value_missing",
                    }

            measured_pixels = self._resolve_age_pixels_per_year(dots)
            if measured_pixels is not None:
                pixels_per_year = measured_pixels
            if pixels_per_year is None:
                fallback_scale = [16, 46]
                pixels_per_year = float(rail.get("w", 0) or 0) / (fallback_scale[1] - fallback_scale[0])
            if not pixels_per_year:
                return {
                    "verified": False,
                    "target": target_age,
                    "handleIndex": handle_index,
                    "attempts": attempts,
                    "attemptCount": len(attempts),
                    "reason": "age_pixels_per_year_missing",
                }

            phase = "calibrate_to_target"
            current_for_delta = current
            if not isinstance(current_for_delta, int) and handle_index == 1 and dot.get("isUnlimited"):
                phase = "leave_unlimited"
                current_for_delta = 46
                if no_change_count:
                    current_for_delta += no_change_count * 2
            delta_years = target_age - current_for_delta
            direction = -1 if delta_years < 0 else 1
            multiplier = 1 + (0.55 * no_change_count)
            pixel_delta = delta_years * pixels_per_year * multiplier
            minimum_delta = direction * max(4.0, abs(pixels_per_year) * min(abs(delta_years), 1))
            if abs(pixel_delta) < abs(minimum_delta):
                pixel_delta = minimum_delta

            min_x = rail.get("left", rail.get("x", 0))
            max_x = rail.get("right", rail.get("x", 0) + rail.get("w", 0))
            if handle_index == 0:
                max_x = min(max_x, dots[1]["x"] - 2)
            else:
                min_x = max(min_x, dots[0]["x"] + 2)
            target_x = max(min_x, min(max_x, dot["x"] + pixel_delta))
            target_y = rail.get("y", dot.get("y"))

            self._dispatch_mouse_drag_precise(websocket_url, dot["x"], dot["y"], target_x, target_y)
            time.sleep(0.35)

            after_state = self._read_age_values(websocket_url)
            after_dots = sorted(after_state.get("dots", [])[:2], key=lambda item: item.get("x", 0))
            after_dot = after_dots[handle_index] if len(after_dots) > handle_index else {}
            after_value = after_dot.get("value")
            changed_years = after_value - current if isinstance(after_value, int) and isinstance(current, int) else None
            if isinstance(after_value, int) and not isinstance(current, int) and dot.get("isUnlimited"):
                changed_years = after_value - current_for_delta
            if changed_years:
                observed_pixels_per_year = abs(target_x - dot["x"]) / abs(changed_years)
                pixels_per_year = (pixels_per_year * 0.45) + (observed_pixels_per_year * 0.55)
                no_change_count = 0
            else:
                no_change_count += 1

            attempt = {
                "handleIndex": handle_index,
                "attempt": attempt_index,
                "target": target_age,
                "before": current,
                "after": after_value,
                "beforeLabel": dot.get("label") or "",
                "afterLabel": after_dot.get("label") or "",
                "beforeUnlimited": bool(dot.get("isUnlimited")),
                "afterUnlimited": bool(after_dot.get("isUnlimited")),
                "phase": phase,
                "direction": "left" if direction < 0 else "right",
                "pixels": round(target_x - dot["x"], 2),
                "hit": after_value == target_age,
                "pixelsPerYear": round(pixels_per_year, 4) if pixels_per_year else None,
            }
            attempts.append(attempt)
            if after_value == target_age:
                return {
                    "verified": True,
                    "target": target_age,
                    "handleIndex": handle_index,
                    "actual": after_value,
                    "attempts": attempts,
                    "attemptCount": len(attempts),
                    "fallbackScale": fallback_scale,
                }

        final_state = self._read_age_values(websocket_url)
        final_dots = sorted(final_state.get("dots", [])[:2], key=lambda item: item.get("x", 0))
        final_dot = final_dots[handle_index] if len(final_dots) > handle_index else {}
        final_value = final_dot.get("value")
        return {
            "verified": final_value == target_age,
            "target": target_age,
            "handleIndex": handle_index,
            "actual": final_value,
            "attempts": attempts,
            "attemptCount": len(attempts),
            "fallbackScale": fallback_scale,
            "reason": "age_unlimited_not_resolved" if final_dot.get("isUnlimited") else "",
        }

    @staticmethod
    def _resolve_age_pixels_per_year(dots: list[dict[str, Any]]) -> float | None:
        if len(dots) < 2:
            return None
        left = dots[0]
        right = dots[1]
        if not isinstance(left.get("value"), int) or not isinstance(right.get("value"), int):
            return None
        if left["value"] == right["value"]:
            return None
        return (right["x"] - left["x"]) / (right["value"] - left["value"])

    def _recommend_filter_panel_state(self, websocket_url: str) -> dict[str, Any]:
        expression = r"""
(() => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const frameRect = frame ? frame.getBoundingClientRect() : { left: 0, top: 0 };
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const visible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = (doc.defaultView || window).getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const point = (el) => {
    if (!el) return null;
    const rect = el.getBoundingClientRect();
    return { x: frameRect.left + rect.left + rect.width / 2, y: frameRect.top + rect.top + rect.height / 2, text: text(el) };
  };
  const filterButton = Array.from(doc.querySelectorAll('.filter-label, .filter-label-wrap, .recommend-filter, button, a, span, label, li, div'))
    .filter((el) => visible(el) && text(el).includes('\u7b5b\u9009'))
    .sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width)[0];
  const confirmButton = Array.from(doc.querySelectorAll('button, a, span, label, li, div'))
    .filter((el) => visible(el) && text(el) === '\u786e\u5b9a')
    .sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width)[0];
  return JSON.stringify({
    panelOpen: Boolean(doc.querySelector('.filter-panel')),
    filterButton: point(filterButton),
    confirmButton: point(confirmButton),
    frameUrl: frame?.src || ''
  });
})()
""".strip()
        return self._evaluate_json(websocket_url, expression)

    def _confirm_recommend_filter_panel(self, websocket_url: str, *, exact_only: bool = False) -> dict[str, Any]:
        expression = r"""
(async () => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const win = doc.defaultView || window;
  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const visible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = win.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const clickElement = (el) => {
    const rect = el.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    for (const type of ['mouseover', 'mousemove', 'mousedown', 'mouseup', 'click']) {
      el.dispatchEvent(new win.MouseEvent(type, {
        bubbles: true,
        cancelable: true,
        view: win,
        clientX: x,
        clientY: y,
        button: 0,
        buttons: type === 'mousedown' ? 1 : 0
      }));
    }
    if (typeof el.click === 'function') el.click();
  };
  const findFilterRootVue = (start) => {
    let current = start;
    while (current) {
      if (current.__vue__?._data && Object.prototype.hasOwnProperty.call(current.__vue__._data, 'checkedFilters')) {
        return current.__vue__;
      }
      current = current.parentElement;
    }
    return Array.from(doc.querySelectorAll('.filter-wrap, .filter-panel, .filters-wrap'))
      .map((el) => el.__vue__)
      .find((vm) => vm?._data && Object.prototype.hasOwnProperty.call(vm._data, 'checkedFilters')) || null;
  };
  const panel = doc.querySelector('.filter-panel');
  if (!panel) return JSON.stringify({ clicked: false, panelClosed: true, reason: 'panel_not_open' });
  const exactButton = Array.from(panel.querySelectorAll('button, a, .btn, span, div'))
    .filter(visible)
    .filter((el) => ['\u786e\u5b9a', '\u786e\u8ba4', '\u5b8c\u6210'].includes(text(el)))
    .map((el) => {
      const rect = el.getBoundingClientRect();
      return { el, area: rect.width * rect.height, top: rect.top, left: rect.left };
    })
    .filter((item) => item.area > 100 && item.area < 20000)
    .sort((a, b) => (b.top - a.top) || (b.left - a.left) || (a.area - b.area))[0]?.el || null;
  if (exactButton) {
    if (__EXACT_ONLY__) exactButton.click();
    else clickElement(exactButton);
    await delay(900);
    if (!doc.querySelector('.filter-panel')) {
      return JSON.stringify({ clicked: true, method: 'dom_exact_button', panelClosed: true });
    }
  }
  if (__EXACT_ONLY__) {
    return JSON.stringify({ clicked: Boolean(exactButton), panelClosed: !visible(panel) });
  }
  const rootVm = findFilterRootVue(panel);
  if (rootVm?.confirm) {
    try {
      rootVm.confirm();
      await delay(1200);
      return JSON.stringify({
        clicked: true,
        method: 'vue_confirm',
        panelClosed: !doc.querySelector('.filter-panel'),
        checkedFilters: rootVm._data?.checkedFilters || {}
      });
    } catch (error) {
      return JSON.stringify({
        clicked: Boolean(exactButton),
        method: exactButton ? 'dom_exact_button' : 'none',
        panelClosed: !doc.querySelector('.filter-panel'),
        reason: String(error?.message || error),
        checkedFilters: rootVm._data?.checkedFilters || {}
      });
    }
  }
  return JSON.stringify({
    clicked: Boolean(exactButton),
    method: exactButton ? 'dom_exact_button' : 'none',
    panelClosed: !doc.querySelector('.filter-panel'),
    reason: exactButton ? '' : 'confirm_button_not_found'
  });
})()
""".strip().replace("__EXACT_ONLY__", "true" if exact_only else "false")
        return self._evaluate_json(websocket_url, expression, timeout=10)

    def _recommend_age_slider_state(self, websocket_url: str) -> dict[str, Any]:
        expression = r"""
(() => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const frameRect = frame ? frame.getBoundingClientRect() : { left: 0, top: 0 };
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const age = doc.querySelector('.filter-item.age');
  const rail = age?.querySelector('.vue-slider-rail');
  const railRect = rail?.getBoundingClientRect();
  const dots = Array.from(age?.querySelectorAll('.vue-slider > .vue-slider-dot, .vue-slider-rail > .vue-slider-dot') || [])
    .slice(0, 2)
    .map((el) => {
      const rect = el.getBoundingClientRect();
      const label = text(el.querySelector('.vue-slider-dot-tooltip-text')) || text(el);
      const match = label.match(/\d{1,2}/);
      const ariaValueNow = el.getAttribute('aria-valuenow') || el.querySelector('[aria-valuenow]')?.getAttribute('aria-valuenow') || '';
      const ariaValueText = el.getAttribute('aria-valuetext') || el.querySelector('[aria-valuetext]')?.getAttribute('aria-valuetext') || '';
      const rawText = text(el);
      const tooltip = text(el.querySelector('.vue-slider-dot-tooltip-text'));
      const combined = `${label} ${ariaValueNow} ${ariaValueText} ${rawText} ${tooltip}`;
      const x = frameRect.left + rect.left + rect.width / 2;
      const railRight = railRect ? frameRect.left + railRect.right : 0;
      const nearRightEdge = railRight ? Math.abs(x - railRight) <= Math.max(6, rect.width + 2) : false;
      const isUnlimited = combined.includes('不限') || (!match && nearRightEdge);
      return {
        x,
        y: frameRect.top + rect.top + rect.height / 2,
        label,
        value: match ? Number(match[0]) : null,
        isUnlimited,
        ariaValueNow,
        ariaValueText,
        text: rawText,
        tooltip
      };
    });
  return JSON.stringify({
    frameUrl: frame?.src || '',
    rail: railRect ? {
      x: frameRect.left + railRect.left,
      y: frameRect.top + railRect.top + railRect.height / 2,
      w: railRect.width,
      left: frameRect.left + railRect.left,
      right: frameRect.left + railRect.right,
      top: frameRect.top + railRect.top,
      bottom: frameRect.top + railRect.bottom
    } : null,
    dots
  });
})()
""".strip()
        return self._evaluate_json(websocket_url, expression)

    def _chat_job_filter_state(self, websocket_url: str, target: str = "", *, reveal: bool = False) -> dict[str, Any]:
        """在同一个岗位菜单中采集选项、滚动以及复核点击位置。"""
        expression = r"""
(({target, reveal}) => {
  const norm = value => String(value || '').replace(/\s+/g, ' ').trim();
  const visible = el => {
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && style.visibility === 'visible'
      && Number(style.opacity) > 0.05 && !el.closest('[hidden],[aria-hidden="true"]')
      && (!el.checkVisibility || el.checkVisibility({checkOpacity:true}));
  };
  const center = el => {
    const r = el.getBoundingClientRect();
    return {x:r.left + r.width/2, y:r.top + r.height/2};
  };
  const label = Array.from(document.querySelectorAll('.dropmenu-label.chat-select-job')).find(visible);
  const trigger = label?.closest('.ui-dropmenu-label') || Array.from(document.querySelectorAll(
    '.job-select .ui-dropmenu-label, .chat-job .ui-dropmenu-label'
  )).find(visible);
  const labelText = norm((trigger?.querySelector('.dropmenu-label.chat-select-job') || trigger)?.innerText);
  const root = trigger?.closest('.job-select, .chat-job') || trigger?.closest('.ui-dropmenu');
  let lists = Array.from(root?.querySelectorAll('.ui-dropmenu-list') || []).filter(visible);
  // 浮层可能挂在 body 下，仅在能明确归属时使用。
  if (!lists.length && trigger && !root?.querySelector('.ui-dropmenu-list')) {
    const controlled = document.getElementById(trigger.getAttribute('aria-controls') || '');
    if (controlled) {
      lists = controlled.matches('.ui-dropmenu-list') ? [controlled].filter(visible)
        : Array.from(controlled.querySelectorAll('.ui-dropmenu-list')).filter(visible);
    } else if (trigger.closest('.ui-dropmenu-visible') || trigger.getAttribute('aria-expanded') === 'true') {
      lists = Array.from(document.querySelectorAll('.ui-dropmenu-visible .ui-dropmenu-list')).filter(visible);
    }
  }
  const menu = lists.length === 1 ? lists[0] : null;
  const nodes = Array.from(menu?.querySelectorAll('li') || []).filter(visible);
  const text = el => norm(el.innerText || el.textContent);
  if (!target) {
    const point = trigger && center(trigger);
    // BOSS 展开岗位搜索框时会隐藏标签文字，只使用当前菜单内唯一的选中项。
    const active = nodes.filter(el => el.matches('.active,[aria-selected="true"]'));
    const selected = labelText || (active.length === 1 ? text(active[0]) : '');
    const expanding = trigger?.closest('.ui-dropmenu-visible,[aria-expanded="true"]');
    const busy = root?.querySelector('[aria-busy="true"]') || root?.matches('[aria-busy="true"]');
    const loading = Boolean(busy || lists.length > 1 || (!menu && expanding));
    const clickable = point && !trigger.matches('[disabled],[aria-disabled="true"]')
      && trigger.contains(document.elementFromPoint(point.x, point.y));
    return {selected, opened:Boolean(menu), loading, trigger_found:Boolean(trigger),
      trigger:clickable ? point : null,
      options:nodes.map(el => ({text:text(el)})).filter(option => option.text)};
  }
  const matches = nodes.filter(el => text(el) === target);
  if (matches.length !== 1) return {reason: matches.length ? 'option_ambiguous' : 'option_not_found'};
  const el = matches[0];
  if (reveal) {
    el.scrollIntoView({block:'center', inline:'nearest', behavior:'instant'});
    return center(el);
  }
  const {x,y} = center(el);
  const bounds = menu.getBoundingClientRect();
  if (x < 0 || x >= innerWidth || y < 0 || y >= innerHeight ||
      x < bounds.left || x >= bounds.right || y < bounds.top || y >= bounds.bottom)
    return {reason:'option_not_visible'};
  if (el.matches('[aria-disabled="true"],[disabled],.disabled') || !el.contains(document.elementFromPoint(x,y)))
    return {reason:'option_obstructed'};
  return {ok:true, x, y};
})
""".strip()
        params = json.dumps({"target": target, "reveal": reveal}, ensure_ascii=False)
        return self._evaluate_json(websocket_url, f"{expression}({params})")

    def _recommend_job_filter_state(self, websocket_url: str, *, reveal: dict | None = None) -> dict[str, Any]:
        expression = r"""
((reveal) => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const win = doc.defaultView || window;
  const frameRect = frame ? frame.getBoundingClientRect() : { left: 0, top: 0 };
  const norm = (value) => String(value || '').replace(/\s+/g, ' ').trim();

  function isVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = win.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && !el.closest('[hidden],[aria-hidden="true"]')
      && (!el.checkVisibility || el.checkVisibility({checkOpacity:true}))
      && style.display !== 'none'
      && style.visibility !== 'hidden'
      && Number(style.opacity || 1) > 0.05;
  }

  function center(el) {
    const rect = el.getBoundingClientRect();
    return {
      x: frameRect.left + rect.left + rect.width / 2,
      y: frameRect.top + rect.top + rect.height / 2,
      left: frameRect.left + rect.left,
      top: frameRect.top + rect.top,
      width: rect.width,
      height: rect.height
    };
  }

  function clickable(el) {
    if (!el || el.matches('[disabled],[aria-disabled="true"],.disabled')) return false;
    const {x,y} = center(el);
    return (!frame || document.elementFromPoint(x,y) === frame)
      && el.contains(doc.elementFromPoint(x-frameRect.left,y-frameRect.top));
  }

  const text = (el) => norm(el?.innerText || el?.textContent || '');
  const triggerSelectors = [
    '.job-selecter-wrap .ui-dropmenu-label',
    '.job-select .ui-dropmenu-label',
    '.recommend-job-select .ui-dropmenu-label',
    '.filter-job-select .ui-dropmenu-label',
    '.dropmenu-label.chat-select-job'
  ];
  const triggers = triggerSelectors
    .flatMap((selector) => Array.from(doc.querySelectorAll(selector)))
    .filter(isVisible)
    .sort((a, b) => {
      const ar = a.getBoundingClientRect();
      const br = b.getBoundingClientRect();
      return (br.top < 160 ? 1 : 0) - (ar.top < 160 ? 1 : 0) || ar.top - br.top;
    });
  const trigger = triggers[0] || null;
  const selectedNode = trigger?.querySelector('.dropmenu-label.chat-select-job') || trigger;
  const selected = text(selectedNode)
    || text(trigger)
    || '';

  const jobMenu = trigger?.closest('.job-selecter-wrap, .job-select, .recommend-job-select, .filter-job-select');
  const optionNodes = Array.from(jobMenu?.querySelectorAll('li.job-item, li[data-job-id]') || []);
  const jobIdentity = (el) => el?.getAttribute('data-job-id')
    || (el?.matches('li.job-item') && jobMenu?.contains(el) ? el.getAttribute('value') : null);
  // The selected item stays marked even when the menu is collapsed.
  const activeItems = Array.from(jobMenu?.querySelectorAll('li.job-item.curr,li.job-item.active,li[aria-selected="true"]') || []);
  const activeItem = activeItems.length === 1 && text(activeItems[0]) === selected ? activeItems[0] : null;
  if (reveal) {
    const matches = optionNodes.filter(el => isVisible(el) && text(el) === reveal.text && jobIdentity(el) === reveal.jobId);
    if (matches.length === 1) matches[0].scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
  }
  const seen = new Set();
  const duplicateLabels = new Set();
  const options = [];
  for (const el of optionNodes) {
    if (!isVisible(el)) continue;
    const value = text(el);
    if (!value) continue;
    if (seen.has(value)) {
      duplicateLabels.add(value);
    }
    seen.add(value);
    options.push({ text: value, jobId: jobIdentity(el), clickable:clickable(el), ...center(el) });
  }

  const expanding = trigger?.closest('.ui-dropmenu-visible,[aria-expanded="true"]');
  const busy = jobMenu?.matches('[aria-busy="true"]') || jobMenu?.querySelector('[aria-busy="true"]');
  const opened = options.length > 0 || Array.from(jobMenu?.querySelectorAll('.ui-dropmenu-list') || []).some(isVisible);
  return JSON.stringify({
    selected,
    jobId: selectedNode?.closest('[data-job-id]')?.getAttribute('data-job-id') || jobIdentity(activeItem) || null,
    duplicateLabels: [...duplicateLabels],
    opened, loading:Boolean(busy || (!opened && expanding)),
    trigger_found:Boolean(trigger),
    trigger:clickable(trigger) ? center(trigger) : null,
    options,
    frameUrl: frame?.src || ''
  });
})
""".strip()
        params = {"text": reveal["text"], "jobId": reveal.get("jobId")} if reveal else None
        return self._evaluate_json(websocket_url, f"{expression}({json.dumps(params)})")

    def _recommend_results_signature(self, websocket_url: str) -> dict[str, Any]:
        expression = r"""
(() => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const win = doc.defaultView || window;
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const visible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = win.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const cards = Array.from(doc.querySelectorAll('li.card-item, [data-geekid], [data-geek-id], .geek-card, .recommend-card, .candidate-card'))
    .filter((el) => visible(el) && text(el).length > 20);
  const firstText = cards.slice(0, 5).map((el) => text(el).slice(0, 120)).join('|');
  return JSON.stringify({
    cardCount: cards.length,
    firstText,
    frameUrl: frame?.src || '',
    url: location.href,
    signature: [frame?.src || location.href, cards.length, firstText].join('::')
  });
})()
""".strip()
        return self._evaluate_json(websocket_url, expression)

    def _recommend_greet_button_point(self, websocket_url: str, name: str) -> dict[str, Any]:
        escaped_name = json.dumps(name, ensure_ascii=False)
        expression = f"""
(async () => {{
  const targetName = {escaped_name};
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame && frame.contentDocument ? frame.contentDocument : document;
  const frameRect = frame ? frame.getBoundingClientRect() : {{ left: 0, top: 0 }};
  const scroller = doc.scrollingElement || doc.body;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = doc.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  }};
  const lines = (el) => text(el).split('\\n').map((line) => line.trim()).filter(Boolean);
  const hasTargetName = (el) => lines(el).includes(targetName);
  const statusFrom = (raw) => {{
    if (raw.includes('继续沟通')) return '继续沟通';
    if (raw.includes('已打招呼')) return '已打招呼';
    if (raw.includes('打招呼')) return '打招呼';
    return '';
  }};
  const candidateSelectors = [
    '.candidate-card-wrap',
    '.similar-geek-wrap .geek-card',
    '.card-inner',
    'li.card-item'
  ];
  const findCards = () => {{
    const seen = new Set();
    const cards = [];
    for (const selector of candidateSelectors) {{
      for (const el of Array.from(doc.querySelectorAll(selector))) {{
        if (!isVisible(el) || !hasTargetName(el) || seen.has(el)) continue;
        seen.add(el);
        cards.push(el);
      }}
    }}
    return cards.sort((a, b) => text(a).length - text(b).length);
  }};
  const findButton = (card) => Array.from(card.querySelectorAll('button.btn-greet, button, a, span, div'))
    .filter((el) => isVisible(el) && text(el) === '打招呼')
    .sort((a, b) => {{
      const ar = a.getBoundingClientRect();
      const br = b.getBoundingClientRect();
      return (ar.width * ar.height) - (br.width * br.height);
    }})[0] || null;

  scroller.scrollTo(0, 0);
  await sleep(250);
  for (let step = 0; step < 18; step += 1) {{
    const cards = findCards();
    if (cards.length) {{
      let fallback = null;
      for (const card of cards) {{
        card.scrollIntoView({{ block: 'center', inline: 'center' }});
        await sleep(250);
        const raw = text(card);
        const status = statusFrom(raw);
        const button = findButton(card);
        fallback = fallback || {{ raw, status }};
        if (!button) continue;
        button.scrollIntoView({{ block: 'center', inline: 'center' }});
        await sleep(300);
        const rect = button.getBoundingClientRect();
        return JSON.stringify({{
          found: true,
          name: targetName,
          status,
          rawPreview: raw.slice(0, 240),
          button: {{
            x: frameRect.left + rect.left + rect.width / 2,
            y: frameRect.top + rect.top + rect.height / 2,
            left: frameRect.left + rect.left,
            top: frameRect.top + rect.top,
            width: rect.width,
            height: rect.height
          }}
        }});
      }}
      return JSON.stringify({{
        found: true,
        name: targetName,
        status: fallback?.status || '',
        button: null,
        rawPreview: (fallback?.raw || '').slice(0, 240)
      }});
    }}
    if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 5) break;
    scroller.scrollTo(0, Math.min(scroller.scrollTop + Math.floor(scroller.clientHeight * 0.85), scroller.scrollHeight));
    await sleep(400);
  }}
  return JSON.stringify({{ found: false, name: targetName, reason: 'candidate_not_found' }});
}})()
""".strip()
        return self._evaluate_json(websocket_url, expression, timeout=30)

    def _dispatch_mouse_click(self, websocket_url: str, x: float, y: float) -> None:
        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            def send_event(params: dict[str, Any]) -> None:
                self._message_id += 1
                ws.send(json.dumps({"id": self._message_id, "method": "Input.dispatchMouseEvent", "params": params}))
                time.sleep(0.05)

            for event_type, buttons in (("mouseMoved", 0), ("mousePressed", 1), ("mouseReleased", 0)):
                params: dict[str, Any] = {
                    "type": event_type,
                    "x": x,
                    "y": y,
                    "button": "left",
                    "clickCount": 1,
                }
                if buttons:
                    params["buttons"] = buttons
                send_event(params)
        finally:
            ws.close()

    def _dispatch_human_mouse_click(
        self,
        websocket_url: str,
        x: float,
        y: float,
        *,
        width: float = 0.0,
        height: float = 0.0,
    ) -> dict[str, float]:
        """通过 CDP 发送带曲线轨迹、按钮内随机落点与自然按压耗时的真实鼠标点击。"""
        # 在按钮中心安全区域内做随机偏移，避免每次点击几何正中心
        offset_x = random.uniform(-width * 0.25, width * 0.25) if width > 4 else 0.0
        # 在按钮垂直方向安全区域内做随机偏移
        offset_y = random.uniform(-height * 0.25, height * 0.25) if height > 4 else 0.0
        # 计算最终目标落点横坐标
        target_x = round(max(1.0, float(x) + offset_x), 2)
        # 计算最终目标落点纵坐标
        target_y = round(max(1.0, float(y) + offset_y), 2)

        # 优先承接上次停放光标位置作为轨迹起点，无历史坐标时在附近自然偏移生成起点
        if self._cursor_position is not None:
            start_x, start_y = self._cursor_position
        else:
            # 随机决定起点在目标点左侧或右侧
            direction = random.choice((-1.0, 1.0))
            # 生成合理的初始水平偏移坐标
            start_x = round(max(8.0, target_x + direction * random.uniform(90.0, 240.0)), 2)
            # 生成合理的初始垂直偏移坐标
            start_y = round(max(8.0, target_y + random.uniform(-160.0, 160.0)), 2)

        # 计算起点到目标点的欧氏距离，用于动态决定轨迹步数
        distance = math.hypot(target_x - start_x, target_y - start_y)
        # 按距离映射移动步数，保持平稳不过慢也不过快
        steps = max(10, min(24, int(distance / 28) + random.randint(8, 12)))
        # 生成二次贝塞尔曲线中间控制点，使移动路径带轻微弧度
        control_x = (start_x + target_x) / 2 + random.uniform(-45.0, 45.0)
        # 生成控制点纵坐标偏移
        control_y = (start_y + target_y) / 2 + random.uniform(-35.0, 35.0)

        # 建立 CDP 连接并通过命令确认机制依次派发真实输入事件
        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            # 按 ease-out 缓动节奏逐帧发送 mouseMoved 事件
            for step in range(1, steps + 1):
                # 计算线性进度比例
                ratio = step / steps
                # 应用二次缓出函数模拟人手减速接近目标
                eased = 1.0 - (1.0 - ratio) ** 2
                # 按二次贝塞尔公式插值当前帧横坐标
                cur_x = ((1.0 - eased) ** 2) * start_x + 2 * (1.0 - eased) * eased * control_x + (eased ** 2) * target_x
                # 按二次贝塞尔公式插值当前帧纵坐标
                cur_y = ((1.0 - eased) ** 2) * start_y + 2 * (1.0 - eased) * eased * control_y + (eased ** 2) * target_y
                # 仅在中间路径点叠加微小手部抖动，最后一帧精确落在目标点
                if step < steps:
                    cur_x = max(1.0, cur_x + random.uniform(-1.2, 1.2))
                    cur_y = max(1.0, cur_y + random.uniform(-1.2, 1.2))
                else:
                    cur_x, cur_y = target_x, target_y
                # 派发浏览器原生 mouseMoved 事件
                self._send_cdp_command(
                    ws,
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseMoved",
                        "x": round(cur_x, 2),
                        "y": round(cur_y, 2),
                        "button": "none",
                        "buttons": 0,
                    },
                )
                # 每帧间隔加入微小随机时间抖动
                time.sleep(random.uniform(0.008, 0.022))

            # 光标悬停在按钮上后做短暂视觉确认停顿
            time.sleep(random.uniform(0.08, 0.22))
            # 派发浏览器原生左键按下事件（isTrusted=true）
            self._send_cdp_command(
                ws,
                "Input.dispatchMouseEvent",
                {
                    "type": "mousePressed",
                    "x": target_x,
                    "y": target_y,
                    "button": "left",
                    "buttons": 1,
                    "clickCount": 1,
                },
            )
            # 模拟真实手指按压按键的停留耗时
            time.sleep(random.uniform(0.055, 0.145))
            # 派发浏览器原生左键抬起事件完成点击
            self._send_cdp_command(
                ws,
                "Input.dispatchMouseEvent",
                {
                    "type": "mouseReleased",
                    "x": target_x,
                    "y": target_y,
                    "button": "left",
                    "buttons": 0,
                    "clickCount": 1,
                },
            )
        finally:
            # 确保退出前关闭本次 CDP 会话连接
            ws.close()

        # 更新最近光标停放坐标供下一次交互连续移动
        self._cursor_position = (target_x, target_y)
        # 返回本次实际落点坐标用于审计与测试校验
        return {"x": target_x, "y": target_y}

    def _dispatch_mouse_drag(self, websocket_url: str, start_x: float, start_y: float, end_x: float, end_y: float) -> None:
        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            def send_event(params: dict[str, Any]) -> None:
                self._message_id += 1
                ws.send(json.dumps({"id": self._message_id, "method": "Input.dispatchMouseEvent", "params": params}))
                time.sleep(0.05)

            send_event({"type": "mouseMoved", "x": start_x, "y": start_y})
            send_event({"type": "mousePressed", "x": start_x, "y": start_y, "button": "left", "buttons": 1, "clickCount": 1})
            for step in range(1, 9):
                x = start_x + ((end_x - start_x) * step / 8)
                y = start_y + ((end_y - start_y) * step / 8)
                send_event({"type": "mouseMoved", "x": x, "y": y, "button": "left", "buttons": 1})
            send_event({"type": "mouseReleased", "x": end_x, "y": end_y, "button": "left", "clickCount": 1})
        finally:
            ws.close()

    def _dispatch_mouse_drag_precise(self, websocket_url: str, start_x: float, start_y: float, end_x: float, end_y: float) -> None:
        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            def send_event(params: dict[str, Any], delay_seconds: float = 0.035) -> None:
                self._message_id += 1
                ws.send(json.dumps({"id": self._message_id, "method": "Input.dispatchMouseEvent", "params": params}))
                time.sleep(delay_seconds)

            send_event({"type": "mouseMoved", "x": start_x, "y": start_y})
            send_event({"type": "mousePressed", "x": start_x, "y": start_y, "button": "left", "buttons": 1, "clickCount": 1}, 0.08)
            for step in range(1, 17):
                ratio = step / 16
                x = start_x + ((end_x - start_x) * ratio)
                y = start_y + ((end_y - start_y) * ratio)
                send_event({"type": "mouseMoved", "x": x, "y": y, "button": "left", "buttons": 1})
            send_event({"type": "mouseReleased", "x": end_x, "y": end_y, "button": "left", "buttons": 0, "clickCount": 1}, 0.08)
        finally:
            ws.close()

    def _dispatch_human_mouse_wheel(
        self,
        websocket_url: str,
        x: float,
        y: float,
        delta_y: float,
        *,
        width: float = 0.0,
        height: float = 0.0,
    ) -> None:
        """通过 CDP 发送多格真实鼠标滚轮事件，替代直接赋值 scrollTop。"""
        # 在简历滚动区域内部安全区选取随机悬停点
        hover_x = round(max(4.0, float(x) + (random.uniform(-width * 0.18, width * 0.18) if width > 20 else 0.0)), 2)
        # 计算垂直方向随机悬停坐标
        hover_y = round(max(4.0, float(y) + (random.uniform(-height * 0.18, height * 0.18) if height > 20 else 0.0)), 2)
        # 承接上次鼠标坐标，若无历史坐标则在悬停点附近偏移生成起点
        if self._cursor_position is not None:
            start_x, start_y = self._cursor_position
        else:
            start_x = round(max(8.0, hover_x + random.uniform(-120.0, 120.0)), 2)
            start_y = round(max(8.0, hover_y + random.uniform(-90.0, 90.0)), 2)
        # 将总滚动量拆分成 5 至 10 格细粒度滚轮事件，兼顾浏览速度与拟人节奏
        wheel_ticks = max(5, min(10, int(abs(delta_y) / 80) + random.randint(2, 4)))
        # 为每格滚轮分配随机权重使每步幅度略有波动
        weights = [random.uniform(0.75, 1.25) for _ in range(wheel_ticks)]
        total_weight = sum(weights)

        # 建立 CDP 会话先移动光标进入滚动容器，再分段发送 mouseWheel
        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            # 用 6 至 10 步将光标平滑移动到悬停点
            move_steps = random.randint(6, 10)
            for step in range(1, move_steps + 1):
                ratio = step / move_steps
                eased = 1.0 - (1.0 - ratio) ** 2
                cur_x = start_x + (hover_x - start_x) * eased
                cur_y = start_y + (hover_y - start_y) * eased
                self._send_cdp_command(
                    ws,
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseMoved",
                        "x": round(cur_x, 2),
                        "y": round(cur_y, 2),
                        "button": "none",
                        "buttons": 0,
                    },
                )
                time.sleep(random.uniform(0.008, 0.02))

            # 按随机权重逐格派发浏览器原生滚轮事件
            dispatched = 0.0
            for index, weight in enumerate(weights):
                if index == wheel_ticks - 1:
                    step_delta = round(float(delta_y) - dispatched, 2)
                else:
                    step_delta = round(float(delta_y) * (weight / total_weight), 2)
                    dispatched += step_delta
                self._send_cdp_command(
                    ws,
                    "Input.dispatchMouseEvent",
                    {
                        "type": "mouseWheel",
                        "x": hover_x,
                        "y": hover_y,
                        "deltaX": 0,
                        "deltaY": step_delta,
                    },
                )
                time.sleep(random.uniform(0.04, 0.085))
        finally:
            # 结束前关闭本次 CDP 连接
            ws.close()

        # 更新光标历史位置供后续交互衔接
        self._cursor_position = (hover_x, hover_y)

    def _dispatch_escape_key(self, websocket_url: str) -> None:
        ws = self._connect_cdp(websocket_url, timeout=10)
        try:
            # 按下 Escape 键并等待 CDP 确认
            self._send_cdp_command(
                ws,
                "Input.dispatchKeyEvent",
                {
                    "type": "keyDown",
                    "key": "Escape",
                    "code": "Escape",
                    "windowsVirtualKeyCode": 27,
                    "nativeVirtualKeyCode": 27,
                },
            )
            # 随机按键按压耗时，消除固定 50ms 机械间隔
            time.sleep(random.uniform(0.045, 0.115))
            # 抬起 Escape 键并等待 CDP 确认
            self._send_cdp_command(
                ws,
                "Input.dispatchKeyEvent",
                {
                    "type": "keyUp",
                    "key": "Escape",
                    "code": "Escape",
                    "windowsVirtualKeyCode": 27,
                    "nativeVirtualKeyCode": 27,
                },
            )
        finally:
            ws.close()

    def capture_recommend_candidates(
        self,
        max_count: int = 20,
        url_contains: str | None = "/web/chat/recommend",
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            fixture = self.mock_dir / "recommend_viewports.json"
            if fixture.is_file():
                payload = json.loads(fixture.read_text(encoding="utf-8"))[self._mock_recommend_viewport]
            else:
                payload = json.loads((self.mock_dir / "recommend_candidates.json").read_text(encoding="utf-8"))
            payload["candidates"] = payload.get("candidates", [])[:max_count]
            payload["count"] = len(payload["candidates"])
            return payload

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        expression = build_capture_recommend_candidates_expression_v2(max_count=max_count, minimize=self._recommend_page_id is not None)
        return self._evaluate_json(websocket_url, expression)

    def has_recommend_session(self, url_contains: str) -> bool:
        """判断推荐页还在不在：被踢回登录页就说明会话失效。"""
        if self.mock_dir is not None:
            return True
        return any((self._recommend_page_id is None or item.get("id") == self._recommend_page_id)
                   and url_contains in item.get("url", "")
                   and not self._is_zhipin_auth_or_verify_path(urlsplit(item["url"]).path)
                   for item in self.list_pages())

    def has_recommend_challenge(self, url_contains: str) -> bool:
        if self.mock_dir is not None:
            return False
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        result = self._evaluate_json(page["webSocketDebuggerUrl"], """
(() => {
  const iframe = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = iframe?.contentDocument || document;
  const text = (doc.body?.innerText || '').slice(0, 350);
  return JSON.stringify({blocked: /安全验证|访问异常|访问过于频繁|请完成验证码/.test(text)});
})()
""".strip())
        return result.get("blocked") is not False

    def advance_recommend_viewport(self, url_contains: str, *, to_top: bool = False) -> dict[str, Any]:
        if self.mock_dir is not None:
            if to_top:
                self._mock_recommend_viewport = 0
                return {"advanced": True}
            fixture = self.mock_dir / "recommend_viewports.json"
            if not fixture.is_file() or self._mock_recommend_viewport + 1 >= len(
                json.loads(fixture.read_text(encoding="utf-8"))
            ):
                return {"advanced": False, "reason": "end_of_list"}
            self._mock_recommend_viewport += 1
            return {"advanced": True}
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        return self._evaluate_json(page["webSocketDebuggerUrl"], build_advance_recommend_viewport_expression(to_top=to_top))

    def verify_recommend_job_context(self, expected: str, job_id: str | None, url_contains: str) -> bool:
        if self.mock_dir is not None:
            return True
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        state = self._recommend_job_filter_state(page["webSocketDebuggerUrl"])
        return (not state.get("opened") and not state.get("loading")
                and state.get("selected") == " ".join(expected.split())
                and (job_id is None or state.get("jobId") == job_id))

    def wait_for_recommend_job_filter_ready(
        self,
        url_contains: str | None = "/web/chat/recommend",
        timeout: float = 15,
    ) -> bool:
        """等待「推荐牛人」页的岗位下拉触发器/已选岗位渲染就绪。

        跳转过去后页面异步加载，岗位下拉（trigger）或已选岗位（selected）可能尚未出现，
        此时直接切岗位会得到 trigger_not_found / option_not_found。此方法轮询等待其就绪，
        避免筛选流程因页面未加载完成而提前中止。
        """
        if self.mock_dir is not None:
            return True
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                page = self._select_page(self.list_pages(), url_contains=url_contains)
                websocket_url = page.get("webSocketDebuggerUrl")
                if websocket_url:
                    state = self._recommend_job_filter_state(websocket_url)
                    if state.get("trigger") or state.get("selected"):
                        return True
            except (OSError, ValueError, RuntimeError):
                pass
            time.sleep(0.4)
        return False

    def wait_for_recommend_results_stable(
        self,
        url_contains: str | None = "/web/chat/recommend",
        timeout_seconds: float = 20,
        stable_seconds: float = 1.5,
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            payload = self.capture_recommend_candidates(max_count=20, url_contains=url_contains)
            return {
                "stable": True,
                "elapsedSeconds": 0,
                "cardCount": payload.get("count", 0),
                "signature": "mock",
                "mock": True,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        start = time.time()
        stable_since: float | None = None
        previous_signature = ""
        latest: dict[str, Any] = {}
        while time.time() - start <= timeout_seconds:
            latest = self._recommend_results_signature(websocket_url)
            signature = str(latest.get("signature") or "")
            if signature and signature == previous_signature:
                if stable_since is None:
                    stable_since = time.time()
                if time.time() - stable_since >= stable_seconds:
                    latest["stable"] = True
                    latest["elapsedSeconds"] = round(time.time() - start, 2)
                    return latest
            else:
                stable_since = None
                previous_signature = signature
            time.sleep(0.5)

        latest["stable"] = False
        latest["elapsedSeconds"] = round(time.time() - start, 2)
        latest.setdefault("reason", "timeout")
        return latest

    def capture_recommend_resume_cards(
        self,
        max_scrolls: int = 12,
        url_contains: str | None = "/web/chat/recommend",
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            payload = json.loads((self.mock_dir / "recommend_candidates.json").read_text(encoding="utf-8"))
            cards = []
            for item in payload.get("candidates", []):
                raw_text = item.get("detailTextPreview", "")
                cards.append(
                    {
                        "name": item.get("candidateName", ""),
                        "summary": " ".join(
                            part
                            for part in (item.get("experience", ""), item.get("education", ""))
                            if part
                        ),
                        "rawText": raw_text,
                    }
                )
            return {"count": len(cards), "cards": cards, "mock": True}

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        return self._evaluate_json(
            websocket_url,
            build_capture_recommend_resume_cards_expression(max_scrolls=max_scrolls),
            timeout=max(10, max_scrolls),
        )

    def open_recommend_candidate(
        self,
        candidate_id: str | None = None,
        card_index: int | None = None,
        url_contains: str | None = "/web/chat/recommend",
        *, strict_identity: bool = False,
    ) -> dict[str, Any]:
        if strict_identity and not candidate_id:
            return {"opened": False, "reason": "candidate_id_required"}
        if self.mock_dir is not None:
            self._mock_current_candidate_id = candidate_id or f"candidate-{card_index or 0}"
            return {
                "opened": True,
                "candidateId": candidate_id or f"candidate-{card_index or 0}",
                "cardIndex": card_index or 0,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        escaped_candidate_id = json.dumps(candidate_id or "", ensure_ascii=False)
        index = 0 if card_index is None else card_index
        binding_token = uuid4().hex if strict_identity else ""
        self._recommend_binding_token = None
        # 先在页面中定位目标候选人卡片的安全点击区（避开打招呼按钮），不直接调用 DOM .click()
        located = self._evaluate_json(
            websocket_url,
            build_locate_recommend_candidate_expression(
                escaped_candidate_id,
                card_index=index,
                strict_identity=strict_identity,
            ),
            timeout=10,
        )
        # 卡片未定位成功（如旧详情未关、被遮挡、未找到或身份变更）直接返回
        if not located.get("located"):
            return {**located, "opened": False}

        # 读取经过视口与遮挡校验的安全点击区域
        point = located["point"]
        # 点击前模拟短暂视觉定位停顿
        time.sleep(random.uniform(0.25, 0.65))
        # 通过 CDP 拟人鼠标轨迹点击卡片打开简历详情（isTrusted=true）
        clicked_point = self._dispatch_human_mouse_click(
            websocket_url,
            float(point["x"]),
            float(point["y"]),
            width=float(point.get("width", 0.0)),
            height=float(point.get("height", 0.0)),
        )
        # 点击后留出自然加载等待时间，让简历弹窗渲染完成
        time.sleep(random.uniform(0.45, 0.85))

        # 轮询确认详情弹窗已打开
        detail: dict[str, Any] = {}
        deadline = time.monotonic() + 3.5
        while True:
            detail = self._evaluate_json(websocket_url, build_recommend_detail_open_state_expression_v2(), timeout=10)
            if detail.get("detailOpen") or time.monotonic() >= deadline:
                break
            time.sleep(random.uniform(0.22, 0.42))

        payload: dict[str, Any] = {
            **located,
            "opened": bool(detail.get("detailOpen")),
            "detailOpen": bool(detail.get("detailOpen")),
            "detailState": detail,
            "method": "card_human_mouse_click",
            "clickedPoint": clicked_point,
        }
        if not payload["opened"]:
            payload["reason"] = "detail_open_timeout"
        # 严格身份模式下，弹窗打开后建立卡片与详情容器的防串人事务绑定。
        # wasm 简历弹窗（lib-standard-resume）渲染较慢，detailRoots 可能尚未就绪，
        # 因此绑定失败时轮询重试，避免因时序问题导致后续身份核验误判为串人。
        if strict_identity and payload["opened"]:
            bind_deadline = time.monotonic() + 6.0
            bound: dict[str, Any] = {}
            while time.monotonic() < bind_deadline:
                bound = self._evaluate_json(
                    websocket_url,
                    build_bind_recommend_detail_expression(
                        json.dumps(str(located.get("candidateId") or ""), ensure_ascii=False),
                        binding_token,
                    ),
                    timeout=10,
                )
                if bound.get("bound") and bound.get("bindingToken") == binding_token:
                    break
                time.sleep(random.uniform(0.22, 0.42))
            payload["bindingToken"] = bound.get("bindingToken", "")
            if bound.get("bound") and bound.get("bindingToken") == binding_token:
                self._recommend_binding_token = binding_token
            else:
                payload["bindingReason"] = str(bound.get("reason") or "binding_failed")
        return payload

    def capture_candidate_resume(
        self,
        url_contains: str | None = "/web/chat/recommend",
        *, expected_candidate_id: str | None = None,
        on_heartbeat=None,
    ) -> dict[str, Any]:
        if expected_candidate_id is not None:
            return self._capture_verified_recommend_resume(
                expected_candidate_id, url_contains, on_heartbeat=on_heartbeat,
            )
        if self.mock_dir is not None:
            if self._mock_current_candidate_id:
                candidates = json.loads((self.mock_dir / "recommend_candidates.json").read_text(encoding="utf-8"))
                matched = next(
                    (
                        item for item in candidates.get("candidates", [])
                        if str(item.get("candidateId") or "") == self._mock_current_candidate_id
                    ),
                    None,
                )
                if matched is not None:
                    return {
                        "name": matched.get("candidateName", ""),
                        "candidateName": matched.get("candidateName", ""),
                        "expectedTitle": matched.get("expectedTitle", ""),
                        "expectedCity": matched.get("expectedCity", ""),
                        "yearsOfExperience": matched.get("experience", ""),
                        "education": matched.get("education", ""),
                        "skills": matched.get("tags", []),
                        "workHighlights": [matched.get("detailTextPreview", "")],
                        "rawTextPreview": matched.get("detailTextPreview", ""),
                        "sourceUrl": "mock",
                        "detailOpen": True,
                    }
            payload = json.loads((self.mock_dir / "candidate_resume.json").read_text(encoding="utf-8"))
            payload.setdefault("detailOpen", True)
            return payload

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        deadline = time.time() + 16
        latest: dict[str, Any] = {}
        while time.time() < deadline:
            latest = self._evaluate_json(websocket_url, build_capture_recommend_detail_resume_expression_v3())
            preview = str(latest.get("rawTextPreview") or "")
            if latest.get("detailOpen"):
                canvas_ready = self._wait_recommend_resume_canvas_ready(websocket_url, timeout_seconds=8)
                latest["canvasReady"] = canvas_ready
                if canvas_ready.get("ready"):
                    latest = self._augment_resume_with_canvas_ocr(websocket_url, latest)
                    return latest
                if self._resume_detail_preview_ready(preview):
                    return latest
            time.sleep(0.5)
        if latest.get("detailOpen"):
            latest["canvasReady"] = self._wait_recommend_resume_canvas_ready(websocket_url, timeout_seconds=3)
            if latest["canvasReady"].get("ready"):
                latest = self._augment_resume_with_canvas_ocr(websocket_url, latest)
            elif self._resume_detail_preview_ready(str(latest.get("rawTextPreview") or "")):
                latest.setdefault("captureStatus", "preview_only_canvas_not_ready")
            else:
                latest["captureStatus"] = "canvas_not_ready"
                latest.setdefault("ocrStatus", "skipped_canvas_not_ready")
        return latest

    def _capture_verified_recommend_resume(
        self,
        candidate_id: str,
        url_contains: str | None,
        *,
        on_heartbeat=None,
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            if self._mock_current_candidate_id != candidate_id:
                return {"captureStatus": "detail_identity_mismatch"}
            records = json.loads((self.mock_dir / "candidate_resumes.json").read_text(encoding="utf-8"))
            return records.get(candidate_id, {"captureStatus": "detail_missing"})

        page = self._select_page(self.list_pages(), url_contains=url_contains)
        websocket_url = page["webSocketDebuggerUrl"]
        expression = build_verified_recommend_detail_expression(self._recommend_binding_token)
        deadline = time.monotonic() + 16
        latest: dict[str, Any] = {}
        previous_signature = None
        while time.monotonic() < deadline:
            if on_heartbeat is not None:
                on_heartbeat()
            latest = self._evaluate_json(websocket_url, expression)
            signature = (latest.get("fullDomText"), latest.get("resumeFrameSrc"))
            verified = latest.get("detailCandidateId") == candidate_id and latest.get("captureStatus") == "ready"
            if verified and signature == previous_signature:
                if not latest.get("canvasExpected"):
                    return latest
                canvas = self._wait_recommend_resume_canvas_ready(websocket_url, timeout_seconds=12)
                if on_heartbeat is not None:
                    on_heartbeat()
                if canvas.get("ready"):
                    if on_heartbeat is not None:
                        latest = self._augment_resume_with_canvas_ocr(websocket_url, latest, on_heartbeat=on_heartbeat)
                    else:
                        latest = self._augment_resume_with_canvas_ocr(websocket_url, latest)
                    ocr = latest.get("ocr") or {}
                    scroll = ocr.get("scrollContainer") or {}
                    positions = scroll.get("positions") or []
                    ocr_text = str(ocr.get("text") or "")
                    # 判据一：采集循环当次已判定触底（reachedBottom），直接视为完整，
                    # 不再用滚动结束后重新读取的 scrollHeight 反推——BOSS 简历面板懒加载会使高度在采集后继续增长。
                    if scroll and scroll.get("reachedBottom"):
                        latest["ocrTruncated"] = False
                    # 判据二：OCR 文本已包含页面底部特征（免责声明/牛人分析器），同样视为已采到末尾。
                    elif ocr_text and self._ocr_text_reached_page_bottom(ocr_text):
                        latest["ocrTruncated"] = False
                    elif scroll and positions:
                        expected_end = max(0, scroll.get("scrollHeight", 0) - scroll.get("clientHeight", 0))
                        latest["ocrTruncated"] = positions[-1] < expected_end - 2
                    elif ocr.get("scrolledFallbackReason"):
                        latest["ocrTruncated"] = True
                else:
                    latest["ocrStatus"] = "canvas_not_ready"
                # 仅校验候选人身份、详情就绪状态与简历 iframe 未切换，避免侧栏异步动态文案变动误杀有效 OCR 结果
                after = self._evaluate_json(websocket_url, expression)
                if (
                    after.get("detailCandidateId") == candidate_id
                    and after.get("captureStatus") == "ready"
                    and after.get("resumeFrameSrc") == latest.get("resumeFrameSrc")
                ):
                    return {**latest, "fullDomText": after.get("fullDomText") or latest.get("fullDomText", "")}
                return {"captureStatus": "detail_changed_during_ocr"}
            previous_signature = signature if verified else None
            time.sleep(0.25)
        return {
            **latest, "captureReason": latest.get("captureReason") or latest.get("captureStatus"),
            "captureStatus": "detail_not_ready_or_identity_unverified",
        }

    @staticmethod
    def _ocr_text_reached_page_bottom(text: str) -> bool:
        """OCR 文本已包含 BOSS 简历面板底部特征时，判定采集已到达页面末尾（避免滚动高度误判截断）。"""
        raw = str(text or "")
        if not raw.strip():
            return False
        bottom_markers = (
            "为妥善保护牛人",           # BOSS 简历底部免责声明开头
            "牛人分析器",               # 简历面板底部「牛人分析器」模块
            "未经BOSS直聘及牛人本人书面授权",  # 免责声明正文
        )
        return any(marker in raw for marker in bottom_markers)

    @staticmethod
    def _resume_detail_preview_ready(preview: str) -> bool:
        raw = str(preview or "").strip()
        if not raw:
            return False
        loading_markers = ("正在加载", "loading")
        action_lines = {
            "\u6536\u85cf",
            "\u8f6c\u53d1",
            "\u4e3e\u62a5",
            "\u4e0d\u5408\u9002",
            "\u6253\u62db\u547c",
            "\u7ee7\u7eed\u6c9f\u901a",
        }
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        if any(any(marker.lower() in line.lower() for marker in loading_markers) for line in lines):
            return False
        useful_lines = [
            line
            for line in lines
            if line not in action_lines and not any(marker.lower() in line.lower() for marker in loading_markers)
        ]
        useful_text = "\n".join(useful_lines).strip()
        if len(useful_text) < 80 or len(useful_lines) < 4:
            return False
        resume_markers = (
            "\u671f\u671b",
            "\u4f18\u52bf",
            "\u7ecf\u5386\u6982\u89c8",
            "\u5de5\u4f5c\u7ecf\u5386",
            "\u6559\u80b2\u7ecf\u5386",
            "\u8fd0\u8425",
            "\u672c\u79d1",
            "\u5927\u4e13",
        )
        return any(marker in useful_text for marker in resume_markers)

    def _wait_recommend_resume_canvas_ready(self, websocket_url: str, timeout_seconds: float = 8) -> dict[str, Any]:
        deadline = time.time() + timeout_seconds
        last: dict[str, Any] = {}
        stable_hits = 0
        previous_signature = ""
        while time.time() < deadline:
            try:
                last = self._evaluate_json(
                    websocket_url,
                    build_recommend_resume_canvas_ready_expression(),
                    timeout=5,
                )
            except Exception as exc:
                last = {"ready": False, "error": str(exc)}
            signature = str(last.get("signature") or "")
            if last.get("ready") and signature and signature == previous_signature:
                stable_hits += 1
            else:
                stable_hits = 0
            if last.get("ready") and stable_hits >= 1:
                return {**last, "stable": True}
            previous_signature = signature
            time.sleep(0.25)
        return {**last, "stable": False, "timeout": True}

    def _augment_resume_with_canvas_ocr(
        self,
        websocket_url: str,
        resume: dict[str, Any],
        *,
        on_heartbeat=None,
    ) -> dict[str, Any]:
        if not resume.get("detailOpen"):
            return resume
        if on_heartbeat is not None:
            ocr = self._capture_recommend_canvas_ocr(websocket_url, on_heartbeat=on_heartbeat)
        else:
            ocr = self._capture_recommend_canvas_ocr(websocket_url)
        resume = {**resume, "ocr": ocr, "ocrStatus": ocr.get("status", "")}
        text = str(ocr.get("text") or "").strip()
        if not text:
            return resume
        raw = str(resume.get("rawTextPreview") or "").strip()
        merged = "\n\n".join(part for part in [raw, "OCR简历全文\n" + text] if part)
        return {
            **resume,
            "ocrText": text,
            "ocrSections": ocr.get("sections", {}),
            "rawTextPreview": merged[:12000],
            "resumeSource": ocr.get("resumeSource") or "detail+canvas_ocr",
        }

    def _capture_recommend_canvas_ocr(
        self,
        websocket_url: str,
        *,
        on_heartbeat=None,
    ) -> dict[str, Any]:
        with self._vision_budget_lock:
            self._vision_budget = 8
            self._vision_failures = 0
            self._vision_circuit_open = False
        tesseract = self._find_tesseract()
        if not tesseract and not self._has_vision_model_config():
            return {"status": "ocr_tesseract_not_found"}

        # 通过真实鼠标滚轮 + CDP 视口区域截图分段采集简历，全程不调用 canvas.toDataURL
        segments: list[dict[str, Any]] = []
        positions: list[float] = []
        last_scroll_container: dict[str, Any] = {}
        reached_bottom = False
        fallback_reason = ""
        max_segments = 24
        previous_scroll_top: float | None = None
        reset_attempted = False
        stalled_retries = 0
        # 采集阶段即启动后台 OCR 线程池，利用滚动与阅读停顿时间并行转写已截屏分段
        executor = ThreadPoolExecutor(max_workers=4)
        future_to_index: dict[Any, int] = {}
        cancelled = False

        try:
            for _ in range(max_segments):
                if on_heartbeat is not None:
                    on_heartbeat()
                try:
                    view = self._evaluate_json(
                        websocket_url,
                        build_inspect_recommend_canvas_viewport_expression(),
                        timeout=10,
                    )
                except Exception as exc:
                    fallback_reason = str(exc) or "viewport_inspect_failed"
                    break
                # 兼容旧单测直接桩返回分段列表的情形
                if isinstance(view.get("segments"), list):
                    segments = [item for item in view["segments"] if isinstance(item, dict)]
                    last_scroll_container = view.get("scrollContainer", {})
                    break
                if not view.get("found"):
                    fallback_reason = str(view.get("reason") or "canvas_not_found")
                    break
                clip = view.get("clip") or {}
                if float(clip.get("width", 0)) < 20 or float(clip.get("height", 0)) < 20:
                    fallback_reason = "canvas_clip_invalid"
                    break
                scroll_info = view.get("scrollContainer") or {}
                scroll_top = scroll_info.get("scrollTop")
                client_height = float(scroll_info.get("clientHeight", 0) or 0)
                scroll_height = float(scroll_info.get("scrollHeight", 0) or 0)
                current_top = float(scroll_top or 0)
                wheel_target = scroll_info.get("wheelTarget") or {
                    "x": float(clip["x"]) + float(clip["width"]) / 2,
                    "y": float(clip["y"]) + float(clip["height"]) / 2,
                    "width": float(clip["width"]),
                    "height": float(clip["height"]),
                }
                # 若首次进入时弹窗未在顶部，先用真实向上滚轮复位到开头避免漏抓上半部分
                if not segments and not reset_attempted and scroll_info and current_top > 20:
                    reset_attempted = True
                    self._dispatch_human_mouse_wheel(
                        websocket_url,
                        float(wheel_target["x"]),
                        float(wheel_target["y"]),
                        -current_top,
                        width=float(wheel_target.get("width", 0)),
                        height=float(wheel_target.get("height", 0)),
                    )
                    time.sleep(random.uniform(0.5, 0.8))
                    continue
                # 若上一轮向下滚轮后滚动位置未推进，改向画布中心重试一次再决定结束，防止提前截断漏掉底部学历
                if previous_scroll_top is not None and current_top <= previous_scroll_top + 1:
                    if stalled_retries == 0 and scroll_info and current_top + client_height < scroll_height - 6:
                        stalled_retries += 1
                        retry_delta = max(160.0, client_height * random.uniform(0.80, 0.88))
                        self._dispatch_human_mouse_wheel(
                            websocket_url,
                            float(clip["x"]) + float(clip["width"]) / 2,
                            float(clip["y"]) + float(clip["height"]) / 2,
                            retry_delta,
                            width=float(clip["width"]),
                            height=float(clip["height"]),
                        )
                        time.sleep(random.uniform(0.45, 0.8))
                        continue
                    break
                stalled_retries = 0
                # 截取当前可见视口并本地裁剪 Canvas 区域，避免 CDP clip/scale 导致页面放大闪动
                data_url = self._capture_clip_screenshot(websocket_url, clip)
                if scroll_top is not None:
                    positions.append(scroll_top)
                segment = {
                    "status": "captured" if data_url else "capture_failed",
                    "found": True,
                    "readable": bool(data_url),
                    "scrollTop": scroll_top,
                    "width": view.get("width", clip.get("width", 0)),
                    "height": view.get("height", clip.get("height", 0)),
                    "cssWidth": clip.get("width", 0),
                    "cssHeight": clip.get("height", 0),
                    "dataUrl": data_url,
                }
                segments.append(segment)
                future = executor.submit(self._ocr_canvas_data_url_segment, segment, tesseract=tesseract)
                future_to_index[future] = len(segments) - 1
                if scroll_info:
                    last_scroll_container = {**scroll_info, "positions": list(positions), "reachedBottom": False}
                # 无可滚动容器或已滚动至底部时结束采集
                if not scroll_info or scroll_height <= client_height + 6:
                    # 无可滚动容器（内容本就不足一屏）或内容高度不超过视口：整份简历一屏可见，视为已到底
                    reached_bottom = True
                    break
                if current_top + client_height >= scroll_height - 6:
                    # 当次判定已触底：采完这一屏即视为完整，避免后续懒加载增长被误判为截断
                    reached_bottom = True
                    # 触底采集完成后按 30% 概率回滚至简历中部（35%-55%），消除固定回滚机械特征
                    max_scroll_top = max(0.0, scroll_height - client_height)
                    back_delta = current_top - max_scroll_top * random.uniform(0.35, 0.55)
                    if back_delta > 40.0 and random.random() < 0.30:
                        self._dispatch_human_mouse_wheel(
                            websocket_url,
                            float(wheel_target["x"]),
                            float(wheel_target["y"]),
                            -back_delta,
                            width=float(wheel_target.get("width", 0)),
                            height=float(wheel_target.get("height", 0)),
                        )
                        time.sleep(random.uniform(0.25, 0.45))
                    break
                previous_scroll_top = current_top
                # 保留 12%-20% 安全重叠减少无效重复屏，并派发真实 mouseWheel 事件
                step_delta = max(160.0, client_height * random.uniform(0.80, 0.88))
                self._dispatch_human_mouse_wheel(
                    websocket_url,
                    float(wheel_target["x"]),
                    float(wheel_target["y"]),
                    step_delta,
                    width=float(wheel_target.get("width", 0)),
                    height=float(wheel_target.get("height", 0)),
                )
                # 段间模拟人工停顿阅读后再采集下一屏
                time.sleep(random.uniform(0.45, 0.95))

            if segments:
                ocr_segments: list[Any] = [None] * len(segments)
                # 兼容桩直接返回整批分段列表的情形，按原并发策略提交转写
                if not future_to_index:
                    if len(segments) == 1:
                        ocr_segments = [self._ocr_canvas_data_url_segment(segments[0], tesseract=tesseract)]
                        if on_heartbeat is not None:
                            on_heartbeat()
                    else:
                        future_to_index = {
                            executor.submit(self._ocr_canvas_data_url_segment, segment, tesseract=tesseract): idx
                            for idx, segment in enumerate(segments)
                        }
                if future_to_index:
                    for future in as_completed(future_to_index):
                        idx = future_to_index[future]
                        ocr_segments[idx] = future.result()
                        if on_heartbeat is not None:
                            on_heartbeat()
        except BaseException:
            cancelled = True
            executor.shutdown(wait=False, cancel_futures=True)
            raise
        finally:
            if not cancelled:
                executor.shutdown(wait=True)

        if segments:
            texts = []
            errors = []
            for segment_result in ocr_segments:
                segment_text = str(segment_result.get("text") or "").strip()
                if segment_text:
                    texts.append(segment_text)
                if segment_result.get("status") != "ok":
                    errors.append(segment_result)
            merged_text = self._merge_ocr_segment_texts(texts)
            # 若仅采到单屏且 OCR 全空（常见于刚打开时画布仍在绘制），稍作等待后补截一次
            if not merged_text and len(segments) == 1:
                time.sleep(0.8)
                try:
                    retry_view = self._evaluate_json(
                        websocket_url,
                        build_inspect_recommend_canvas_viewport_expression(),
                        timeout=10,
                    )
                except Exception:
                    retry_view = {}
                retry_clip = retry_view.get("clip") or {}
                if retry_view.get("found") and float(retry_clip.get("width", 0)) >= 20 and float(retry_clip.get("height", 0)) >= 20:
                    retry_url = self._capture_clip_screenshot(websocket_url, retry_clip)
                    if retry_url:
                        retry_result = self._ocr_canvas_data_url_segment(
                            {**segments[0], "dataUrl": retry_url},
                            tesseract=tesseract,
                        )
                        retry_text = str(retry_result.get("text") or "").strip()
                        if retry_text:
                            ocr_segments = [retry_result]
                            errors = [] if retry_result.get("status") == "ok" else [retry_result]
                            merged_text = self._merge_ocr_segment_texts([retry_text])
            if merged_text:
                status = "ok" if not errors else "partial"
                scroll_payload = {**last_scroll_container, "reachedBottom": reached_bottom}
                return {
                    "status": status,
                    "text": merged_text,
                    "sections": self._extract_ocr_sections(merged_text),
                    "segments": ocr_segments,
                    "segmentCount": len(ocr_segments),
                    "successfulSegmentCount": len([item for item in ocr_segments if item.get("status") == "ok"]),
                    "scrollContainer": scroll_payload,
                    "resumeSource": "detail+canvas_ocr_scrolled",
                    "tesseract": tesseract,
                }

        fallback = self._capture_recommend_canvas_ocr_single(websocket_url, tesseract=tesseract)
        if fallback_reason:
            fallback["scrolledFallbackReason"] = fallback_reason
        return fallback

    def _capture_recommend_canvas_ocr_single(self, websocket_url: str, tesseract: str | None = None) -> dict[str, Any]:
        with self._vision_budget_lock:
            self._vision_budget = 2
            self._vision_failures = 0
            self._vision_circuit_open = False
        tesseract = tesseract or self._find_tesseract()
        if not tesseract and not self._has_vision_model_config():
            return {"status": "ocr_tesseract_not_found"}

        # 优先按 Canvas 视口裁剪框直接通过 CDP 截屏，避免调用 canvas.toDataURL
        try:
            view = self._evaluate_json(websocket_url, build_inspect_recommend_canvas_viewport_expression(), timeout=10)
        except Exception as exc:
            return {"status": "ocr_canvas_capture_failed", "error": str(exc)}
        if not view.get("found"):
            return {"status": "ocr_canvas_not_found"}
        clip = view.get("clip") or {}
        if float(clip.get("width", 0)) < 20 or float(clip.get("height", 0)) < 20:
            return {"status": "ocr_canvas_empty"}
        data_url = self._capture_clip_screenshot(websocket_url, clip)
        if "," not in data_url:
            return {"status": "ocr_canvas_empty"}

        canvas = {
            "width": view.get("width", clip.get("width", 0)),
            "height": view.get("height", clip.get("height", 0)),
            "cssWidth": clip.get("width", 0),
            "cssHeight": clip.get("height", 0),
            "dataUrl": data_url,
        }
        result = self._ocr_canvas_data_url_segment(canvas, tesseract=tesseract)
        text = str(result.get("text") or "")
        if result.get("status") != "ok" or not text or "空白" in text[:12]:
            shot = self._capture_page_screenshot(websocket_url)
            vision = self._model_transcribe_image(shot, (
                "这是一张招聘网站的截图。只转写右侧候选人简历面板里的文字（经历、公司、职位、时间、学校、专业、技能），"
                "忽略左侧列表、顶部导航和按钮文字；按原顺序分段，不要总结。")) if shot else ""
            if vision:
                return {
                    "status": "ok",
                    "text": vision,
                    "sections": self._extract_ocr_sections(vision),
                    "stderr": "",
                    "vision": True,
                    "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
                    "resumeSource": "detail+screenshot_vision",
                }
        if result.get("status") != "ok":
            return {
                **result,
                "tesseract": tesseract,
            }
        return {
            "status": "ok",
            "text": text,
            "sections": self._extract_ocr_sections(text),
            "stderr": result.get("stderr", ""),
            "tesseract": tesseract,
            "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
            "resumeSource": "detail+canvas_ocr",
        }

    def _capture_clip_screenshot(self, websocket_url: str, clip: dict[str, Any], scale: float = 1.0) -> str:
        """截取当前可见视口画面并在本地按 clip 坐标裁剪，返回 PNG Data URL。"""
        # 不向 CDP 传 clip 或 scale，避免有界面 Chrome 覆写视口导致页面放大与回弹
        params = {
            "format": "png",
            "fromSurface": True,
        }
        ws = self._connect_cdp(websocket_url, timeout=60)
        try:
            response = self._send_cdp_command(ws, method="Page.captureScreenshot", params=params)
        finally:
            ws.close()
        data = (response.get("result") or {}).get("data") or ""
        if not data:
            return ""
        cropped = self._crop_png_base64(data, clip)
        return "data:image/png;base64," + cropped if cropped else ""

    def _capture_page_screenshot(self, websocket_url: str, scale: float = 1.0) -> str:
        # 直接截取当前可见视口，不传 clip/scale 避免视口缩放闪动
        ws = self._connect_cdp(websocket_url, timeout=60)
        try:
            response = self._send_cdp_command(
                ws,
                method="Page.captureScreenshot",
                params={"format": "png", "fromSurface": True},
            )
        finally:
            ws.close()
        data = (response.get("result") or {}).get("data") or ""
        return "data:image/png;base64," + data if data else ""

    @classmethod
    def _crop_png_base64(cls, b64_data: str, clip: dict[str, Any]) -> str:
        """将整屏 PNG Base64 按 CSS 坐标框裁剪后返回新的 Base64。"""
        try:
            png_bytes = base64.b64decode(b64_data)
        except Exception:
            return b64_data
        cropped = cls._crop_png_bytes(png_bytes, clip)
        if cropped == png_bytes:
            return b64_data
        return base64.b64encode(cropped).decode("ascii")

    @classmethod
    def _crop_png_bytes(cls, png_bytes: bytes, clip: dict[str, Any]) -> bytes:
        """按 CSS 视口裁剪框与设备像素比在本地裁剪 PNG 字节。"""
        ihdr = cls._parse_png_ihdr(png_bytes)
        if ihdr is None:
            return png_bytes
        img_w, img_h, bit_depth, color_type, interlace = ihdr
        x = max(0.0, float(clip.get("x", 0.0)))
        y = max(0.0, float(clip.get("y", 0.0)))
        w = float(clip.get("width", 0.0))
        h = float(clip.get("height", 0.0))
        if w <= 0 or h <= 0:
            return png_bytes
        viewport_w = float(clip.get("viewportWidth") or 0.0)
        viewport_h = float(clip.get("viewportHeight") or 0.0)
        if viewport_w > 0 and viewport_h > 0:
            scale_x = img_w / viewport_w
            scale_y = img_h / viewport_h
        else:
            dpr = float(clip.get("devicePixelRatio") or 1.0)
            scale_x = scale_y = dpr if dpr > 0 else 1.0
        left = max(0, min(img_w, int(round(x * scale_x))))
        top = max(0, min(img_h, int(round(y * scale_y))))
        right = max(0, min(img_w, int(round((x + w) * scale_x))))
        bottom = max(0, min(img_h, int(round((y + h) * scale_y))))
        if right <= left or bottom <= top:
            return png_bytes
        if left == 0 and top == 0 and right == img_w and bottom == img_h:
            return png_bytes

        # 优先使用 Pillow 内存裁剪（低压缩级别加快无损编码），无依赖时在 macOS 回退原生 sips，最终回退纯标准库 PNG 裁剪
        try:
            from PIL import Image

            with Image.open(BytesIO(png_bytes)) as img:
                out = BytesIO()
                img.crop((left, top, right, bottom)).save(out, format="PNG", compress_level=1)
                return out.getvalue()
        except Exception:
            pass

        if sys.platform == "darwin" and Path("/usr/bin/sips").is_file():
            try:
                with tempfile.TemporaryDirectory() as tmp_dir:
                    src = Path(tmp_dir) / "src.png"
                    dst = Path(tmp_dir) / "dst.png"
                    src.write_bytes(png_bytes)
                    # sips 参数顺序为先 Y/高、后 X/宽
                    completed = subprocess.run(
                        [
                            "/usr/bin/sips",
                            "--cropOffset",
                            str(top),
                            str(left),
                            "-c",
                            str(bottom - top),
                            str(right - left),
                            str(src),
                            "--out",
                            str(dst),
                        ],
                        capture_output=True,
                        timeout=15,
                    )
                    if completed.returncode == 0 and dst.is_file():
                        return dst.read_bytes()
            except Exception:
                pass

        if bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 4, 6):
            return png_bytes
        return cls._crop_png_bytes_pure_python(png_bytes, left, top, right, bottom)

    @staticmethod
    def _parse_png_ihdr(png_bytes: bytes) -> tuple[int, int, int, int, int] | None:
        if len(png_bytes) < 33 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n" or png_bytes[12:16] != b"IHDR":
            return None
        width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", png_bytes[16:29])
        if width <= 0 or height <= 0:
            return None
        return width, height, bit_depth, color_type, interlace

    @staticmethod
    def _crop_png_bytes_pure_python(png_bytes: bytes, left: int, top: int, right: int, bottom: int) -> bytes:
        """零外部依赖的 8-bit 非交错 PNG 裁剪实现，用于跨平台兜底。"""
        pos = 8
        width = height = bit_depth = color_type = 0
        idats: list[bytes] = []
        total_len = len(png_bytes)
        while pos + 12 <= total_len:
            chunk_len = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
            chunk_type = png_bytes[pos + 4 : pos + 8]
            chunk_data = png_bytes[pos + 8 : pos + 8 + chunk_len]
            pos += 12 + chunk_len
            if chunk_type == b"IHDR":
                width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", chunk_data)
            elif chunk_type == b"IDAT":
                idats.append(chunk_data)
            elif chunk_type == b"IEND":
                break
        bpp = {0: 1, 2: 3, 4: 2, 6: 4}.get(color_type)
        if not bpp or not idats:
            return png_bytes
        raw = memoryview(zlib.decompress(b"".join(idats)))
        row_len = width * bpp + 1
        # 仅解码到裁剪区右边界与下边界，减少无效扫描开销
        need = right * bpp
        x0 = left * bpp
        prev = bytearray(need)
        out = bytearray()
        for row_idx in range(bottom):
            base = row_idx * row_len
            ftype = raw[base]
            src = raw[base + 1 : base + 1 + need]
            if ftype == 0:
                cur = bytearray(src)
            elif ftype == 1:
                cur = bytearray(src)
                for idx in range(bpp, need):
                    cur[idx] = (cur[idx] + cur[idx - bpp]) & 0xFF
            elif ftype == 2:
                cur = bytearray((src[idx] + prev[idx]) & 0xFF for idx in range(need))
            elif ftype == 3:
                cur = bytearray(need)
                for idx in range(min(bpp, need)):
                    cur[idx] = (src[idx] + (prev[idx] >> 1)) & 0xFF
                for idx in range(bpp, need):
                    cur[idx] = (src[idx] + ((cur[idx - bpp] + prev[idx]) >> 1)) & 0xFF
            elif ftype == 4:
                cur = bytearray(need)
                for idx in range(min(bpp, need)):
                    cur[idx] = (src[idx] + prev[idx]) & 0xFF
                for idx in range(bpp, need):
                    a = cur[idx - bpp]
                    b = prev[idx]
                    c = prev[idx - bpp]
                    p = a + b - c
                    pa = p - a if p >= a else a - p
                    pb = p - b if p >= b else b - p
                    pc = p - c if p >= c else c - p
                    pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                    cur[idx] = (src[idx] + pr) & 0xFF
            else:
                return png_bytes
            if row_idx >= top:
                out.append(0)
                out.extend(cur[x0:need])
            prev = cur

        def pack_chunk(tag: bytes, payload: bytes) -> bytes:
            crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
            return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

        ihdr_data = struct.pack(">IIBBBBB", right - left, bottom - top, bit_depth, color_type, 0, 0, 0)
        return (
            b"\x89PNG\r\n\x1a\n"
            + pack_chunk(b"IHDR", ihdr_data)
            + pack_chunk(b"IDAT", zlib.compress(bytes(out), level=1))
            + pack_chunk(b"IEND", b"")
        )

    @classmethod
    def _is_vision_ocr_allowed(cls, base: str, model: str) -> bool:
        flag = os.environ.get("BOSS_VISION_OCR_ENABLED", "").strip().lower()
        if flag in {"0", "false", "no", "off"}:
            return False
        with cls._UNSUPPORTED_VISION_LOCK:
            return (base, model) not in cls._UNSUPPORTED_VISION_ENDPOINTS

    @staticmethod
    def _prepare_vision_image_data_url(data_url: str, max_width: int = 1280, quality: int = 82) -> str:
        """将高分屏截图转为适度降采样的白底 JPEG Data URL，缩小视觉接口上传体积。"""
        if "," not in data_url:
            return data_url
        try:
            from PIL import Image

            raw_bytes = base64.b64decode(data_url.split(",", 1)[1])
            with Image.open(BytesIO(raw_bytes)) as img:
                if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                    rgba = img.convert("RGBA")
                    background = Image.new("RGB", rgba.size, (255, 255, 255))
                    background.paste(rgba, mask=rgba.split()[3])
                    prepared = background
                else:
                    prepared = img.convert("RGB")
                if prepared.width > max_width:
                    new_height = max(1, round(prepared.height * max_width / prepared.width))
                    prepared = prepared.resize((max_width, new_height), Image.Resampling.LANCZOS)
                out = BytesIO()
                prepared.save(out, format="JPEG", quality=quality, optimize=True)
                return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")
        except Exception:
            return data_url

    @classmethod
    def _has_vision_model_config(cls) -> bool:
        model = os.environ.get("BOSS_AGENT_LLM_MODEL") or ""
        base = (os.environ.get("BOSS_AGENT_LLM_BASE_URL") or "").rstrip("/")
        key = os.environ.get("BOSS_AGENT_LLM_API_KEY") or ""
        return bool(model and base and key and cls._is_vision_ocr_allowed(base, model))

    def _model_transcribe_image(self, data_url: str, prompt: str | None = None) -> str:
        """优先用多模态模型转写简历图片；失败、熔断或超额时返回空串，交给 Tesseract。"""
        model = os.environ.get("BOSS_AGENT_LLM_MODEL")
        base = (os.environ.get("BOSS_AGENT_LLM_BASE_URL") or "").rstrip("/")
        key = os.environ.get("BOSS_AGENT_LLM_API_KEY") or ""
        if not (model and base and key) or not self._is_vision_ocr_allowed(base, model):
            return ""
        # 并发转写多屏截图时加锁扣减视觉预算并检查异常熔断状态
        with self._vision_budget_lock:
            if self._vision_circuit_open or getattr(self, "_vision_budget", 0) <= 0:
                return ""
            self._vision_budget -= 1
        upload_url = self._prepare_vision_image_data_url(data_url)
        payload = {
            "model": model, "temperature": 0, "max_tokens": 2000,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": prompt or ("逐字转写这张简历图片中的全部文字：按原顺序分段，保留公司、职位、时间、学校、专业等，"
                                                    "不要总结，不要补充图片里没有的内容。只输出转写文本。")},
                {"type": "image_url", "image_url": {"url": upload_url}},
            ]}],
        }
        if (base + "/").startswith("https://api.deepseek.com/"):
            payload["thinking"] = {"type": "disabled"}
        try:
            request = Request(base + "/chat/completions", data=json.dumps(payload).encode("utf-8"),
                              headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                              method="POST")
            with urlopen(request, timeout=45) as response:
                body = json.loads(response.read().decode("utf-8"))
            text = str(body["choices"][0]["message"].get("content") or "").strip()
            with self._vision_budget_lock:
                if text:
                    self._vision_failures = 0
                else:
                    self._vision_failures += 1
                    if self._vision_failures >= 2:
                        self._vision_circuit_open = True
            return text
        except HTTPError as exc:
            # 命中模型不支持图片的状态码时跨简历永久熔断，避免后续简历重复请求
            if exc.code in {400, 404, 422}:
                with self._UNSUPPORTED_VISION_LOCK:
                    self._UNSUPPORTED_VISION_ENDPOINTS.add((base, model))
                with self._vision_budget_lock:
                    self._vision_circuit_open = True
                return ""
            # 命中鉴权失败或限流时立即熔断本份简历剩余视觉调用，避免连续撞超时
            with self._vision_budget_lock:
                self._vision_failures += 1
                if exc.code in {401, 403, 429} or self._vision_failures >= 2:
                    self._vision_circuit_open = True
            return ""
        except Exception:
            with self._vision_budget_lock:
                self._vision_failures += 1
                if self._vision_failures >= 2:
                    self._vision_circuit_open = True
            return ""

    @staticmethod
    def _prepare_tesseract_image_bytes(image_bytes: bytes, max_width: int = 1400) -> bytes:
        """将高分屏彩色截图转为灰度并适度降采样，缩短 Tesseract OCR 耗时。"""
        try:
            from PIL import Image

            with Image.open(BytesIO(image_bytes)) as img:
                prepared = img
                if prepared.width > max_width:
                    new_height = max(1, round(prepared.height * max_width / prepared.width))
                    prepared = prepared.resize((max_width, new_height), Image.Resampling.LANCZOS)
                if prepared.mode != "L":
                    prepared = prepared.convert("L")
                out = BytesIO()
                prepared.save(out, format="PNG", compress_level=1)
                return out.getvalue()
        except Exception:
            return image_bytes

    def _ocr_canvas_data_url_segment(self, canvas: dict[str, Any], tesseract: str) -> dict[str, Any]:
        data_url = str(canvas.get("dataUrl") or "")
        if "," not in data_url:
            return {
                "status": "ocr_canvas_empty",
                "scrollTop": canvas.get("scrollTop"),
                "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
            }
        vision_text = self._model_transcribe_image(data_url)
        if vision_text:
            return {
                "status": "ok",
                "text": vision_text,
                "stderr": "",
                "vision": True,
                "scrollTop": canvas.get("scrollTop"),
                "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
            }
        if not tesseract:
            return {
                "status": "ocr_tesseract_not_found",
                "scrollTop": canvas.get("scrollTop"),
                "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
            }
        try:
            image_bytes = base64.b64decode(data_url.split(",", 1)[1])
            prepared_bytes = self._prepare_tesseract_image_bytes(image_bytes)
            completed = subprocess.run(
                [tesseract, "stdin", "stdout", "-l", "chi_sim+eng", "--psm", "6"],
                input=prepared_bytes,
                capture_output=True,
                timeout=60,
            )
        except Exception as exc:
            return {
                "status": "ocr_failed",
                "error": str(exc),
                "scrollTop": canvas.get("scrollTop"),
                "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
            }

        stdout = completed.stdout.decode("utf-8", errors="replace")
        stderr = completed.stderr.decode("utf-8", errors="replace")
        text = self._clean_ocr_text(stdout)
        if completed.returncode != 0:
            return {
                "status": "ocr_failed",
                "returnCode": completed.returncode,
                "error": stderr[-1000:],
                "scrollTop": canvas.get("scrollTop"),
                "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
            }
        if not text:
            return {
                "status": "ocr_empty",
                "stderr": stderr[-1000:],
                "scrollTop": canvas.get("scrollTop"),
                "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
            }
        return {
            "status": "ok",
            "text": text,
            "stderr": stderr[-1000:],
            "scrollTop": canvas.get("scrollTop"),
            "canvas": {key: canvas.get(key) for key in ("width", "height", "cssWidth", "cssHeight")},
        }

    def _find_tesseract(self) -> str:
        # 优先使用环境变量显式指定的 Tesseract 路径
        configured = os.environ.get("BOSS_TESSERACT_EXE")
        if configured and Path(configured).is_file():
            return configured
        # 其次查找当前进程 PATH 中的 tesseract 命令
        on_path = shutil.which("tesseract")
        if on_path:
            return on_path
        # 按操作系统拼接常见安装位置的候选路径
        if sys.platform == "darwin":
            # 覆盖 macOS Apple Silicon 与 Intel 芯片的 Homebrew 默认安装路径
            locations = [
                Path("/opt/homebrew/bin/tesseract"),
                Path("/usr/local/bin/tesseract"),
            ]
        else:
            # 保留 Windows 常见安装路径与历史自定义目录
            locations = [Path(r"D:\tesseract-ocr\tesseract.exe")]
            locations.extend(Path(base) / "Tesseract-OCR" / "tesseract.exe"
                             for name in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
                             if (base := os.environ.get(name)))
        # 返回首个存在的 Tesseract 可执行文件路径
        return next((str(path) for path in locations if path.is_file()), "")

    @staticmethod
    def _clean_ocr_text(value: str) -> str:
        text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
        for _ in range(4):
            text = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])", "", text)
        text = re.sub(r"(?<=[\u4e00-\u9fff])\s+([，。；：、）])", r"\1", text)
        text = re.sub(r"([（])\s+(?=[\u4e00-\u9fff])", r"\1", text)
        text = re.sub(r"[ \t]+", " ", text)
        lines = [line.strip() for line in text.split("\n")]
        return "\n".join(line for line in lines if line).strip()

    @staticmethod
    def _merge_ocr_segment_texts(values: list[str]) -> str:
        merged: list[str] = []
        seen: set[str] = set()
        repeated_headings = {
            "\u5de5\u4f5c\u7ecf\u5386",
            "\u9879\u76ee\u7ecf\u5386",
            "\u6559\u80b2\u7ecf\u5386",
            "\u6280\u80fd\u8bc1\u4e66",
            "\u4e2a\u4eba\u4f18\u52bf",
            "\u6c42\u804c\u671f\u671b",
        }
        punctuation_pattern = r"[\u3001\u3002\uff0c\uff1b\uff1a\uff08\uff09\u3010\u3011\uff5c\uff0f,.;:|/\\\-—_()\[\]\"'“”‘’]+"
        for value in values:
            for raw_line in str(value or "").split("\n"):
                line = raw_line.strip()
                if not line:
                    continue
                comparable = re.sub(r"\s+", "", line).lower()
                comparable = re.sub(punctuation_pattern, "", comparable)
                if not comparable:
                    continue
                if comparable in seen:
                    continue
                if line in repeated_headings and line in merged:
                    continue
                seen.add(comparable)
                merged.append(line)
        return "\n".join(merged).strip()

    @staticmethod
    def _extract_ocr_sections(text: str) -> dict[str, str]:
        headings = [
            "\u5de5\u4f5c\u7ecf\u5386",
            "\u9879\u76ee\u7ecf\u5386",
            "\u6559\u80b2\u7ecf\u5386",
            "\u6280\u80fd\u8bc1\u4e66",
            "\u4e2a\u4eba\u4f18\u52bf",
            "\u6c42\u804c\u671f\u671b",
        ]
        positions = []
        for heading in headings:
            match = re.search(re.escape(heading), text)
            if match:
                positions.append((match.start(), heading))
        positions.sort()
        sections: dict[str, str] = {}
        for index, (start, heading) in enumerate(positions):
            end = positions[index + 1][0] if index + 1 < len(positions) else len(text)
            sections[heading] = text[start:end].strip()
        return sections

    def dismiss_recommend_popup_cards(
        self,
        url_contains: str | None = "/web/chat/recommend",
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {"skipped": False, "dismissed": False, "method": "mock", "reason": "mock_noop"}

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        payload = self._evaluate_json(
            websocket_url,
            build_dismiss_recommend_popup_cards_expression(),
            timeout=8,
        )
        time.sleep(0.4)
        # double-check: run again to catch any remaining embedded recommendation blocks
        if payload.get("skipped") or payload.get("dismissed"):
            time.sleep(0.4)
            self._evaluate_json(
                websocket_url,
                build_dismiss_recommend_popup_cards_expression(),
                timeout=8,
            )
        return payload

    def click_recommend_detail_greet(
        self,
        url_contains: str | None = "/web/chat/recommend",
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "greeted": True,
                "clicked": True,
                "status": "mock_greeted",
                "mock": True,
            }

        return blocked_contact()

    def inspect_recommend_card_contact_status(
        self,
        candidate_id: str,
        url_contains: str | None = "/web/chat/recommend",
    ) -> dict[str, Any]:
        """只读核查当前推荐页卡片的联系状态，不触发任何点击或写入。"""
        if not candidate_id or not candidate_id.strip():
            return {"candidateId": candidate_id, "confirmed": False, "status": "", "reason": "candidate_id_required"}
        if self.mock_dir is not None:
            return {"candidateId": candidate_id, "confirmed": False, "status": "", "mock": True}
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        websocket_url = page["webSocketDebuggerUrl"]
        encoded_id = json.dumps(candidate_id, ensure_ascii=False)
        verified = self._evaluate_json(
            websocket_url,
            build_click_recommend_card_greet_expression(encoded_id, verify_only=True),
            timeout=10,
        )
        status = str(verified.get("status") or "").strip()
        confirmed = verified.get("candidateId") == candidate_id and self._is_recommend_greeted_status(status)
        return {**verified, "confirmed": confirmed, "status": status}

    def click_recommend_card_greet(
        self,
        candidate_id: str | None = None,
        card_index: int | None = None,
        url_contains: str | None = "/web/chat/recommend",
        *, allow_live: bool = False,
    ) -> dict[str, Any]:
        if not candidate_id or not candidate_id.strip():
            return {"greeted": False, "clicked": False, "reason": "candidate_id_required"}
        if self.mock_dir is not None:
            return {"greeted": True, "clicked": True, "candidateId": candidate_id, "mock": True,
                    "status": "已打招呼"}
        if allow_live is not True:
            return blocked_contact()
        if self.has_recommend_challenge(url_contains):
            return {"clicked": False, "greeted": False, "reason": "page_challenge_detected"}
        page = self._select_page(self.list_pages(), url_contains=url_contains)
        websocket_url = page["webSocketDebuggerUrl"]
        encoded_id = json.dumps(candidate_id, ensure_ascii=False)
        # 先在页面中定位目标按钮、滚入视口并校验未被遮挡，不直接调用 DOM .click()
        located = self._evaluate_json(
            websocket_url,
            build_click_recommend_card_greet_expression(encoded_id, locate_only=True),
            timeout=10,
        )
        # 若按钮未成功定位或已联系，直接透传定位结果不执行点击
        if not located.get("located"):
            return located
        # 定位按钮后模拟人眼确认停顿再发起鼠标移动与点击
        time.sleep(random.uniform(0.55, 1.35))
        # 停顿结束后即时复核按钮实时坐标与遮挡状态，防止期间滚动尾段或列表重排导致点偏
        rechecked = self._evaluate_json(
            websocket_url,
            build_click_recommend_card_greet_expression(encoded_id, locate_only=True),
            timeout=10,
        )
        if not rechecked.get("located"):
            return rechecked
        # 读取包含 iframe 偏移的真实视口坐标与尺寸
        button = rechecked["button"]
        # 通过 CDP 拟人鼠标事件完成真实点击（isTrusted=true）
        clicked_point = self._dispatch_human_mouse_click(
            websocket_url,
            float(button["x"]),
            float(button["y"]),
            width=float(button.get("width", 0.0)),
            height=float(button.get("height", 0.0)),
        )
        # 构造本次真实鼠标点击的结果载荷
        result = {
            "candidateId": candidate_id,
            "cardIndex": rechecked.get("cardIndex", located.get("cardIndex", 0)),
            "clicked": True,
            "method": "card_human_mouse_click",
            "point": clicked_point,
        }
        # 点击后留出自然等待时间，避免 0ms 立即高频轮询
        time.sleep(random.uniform(0.65, 1.15))
        deadline = time.monotonic() + 12
        last_verified: dict[str, Any] = {}
        last_error = ""
        while time.monotonic() < deadline:
            try:
                verified = self._evaluate_json(
                    websocket_url, build_click_recommend_card_greet_expression(encoded_id, verify_only=True), timeout=10,
                )
                last_verified = verified
                last_error = ""
            except Exception as exc:
                # 轮询窗口内偶发 CDP 读取波动时继续重试，避免瞬断直接误报待核实
                last_error = f"{exc.__class__.__name__}: {exc}"
                time.sleep(random.uniform(0.65, 1.15))
                continue
            if verified.get("candidateId") == candidate_id and self._is_recommend_greeted_status(verified.get("status")):
                return {**result, "greeted": True, "status": verified["status"]}
            # 使用随机轮询间隔消除固定周期特征
            time.sleep(random.uniform(0.65, 1.15))
        diagnostics = {
            "observed": last_verified.get("observed"),
            "verifyReason": last_verified.get("reason"),
            "detailOpen": last_verified.get("detailOpen"),
            "pageNotice": last_verified.get("pageNotice"),
            **({"error": last_error} if last_error else {}),
        }
        print(
            f"[boss-agent] click_recommend_card_greet send_unconfirmed candidateId={candidate_id!r} "
            f"diagnostics={json.dumps(diagnostics, ensure_ascii=False)}",
            file=sys.stderr,
            flush=True,
        )
        return {**result, "greeted": False, "reason": "send_unconfirmed", "diagnostics": diagnostics}

    @staticmethod
    def _is_recommend_greeted_status(status: str) -> bool:
        return str(status or "").strip() in CONFIRMED_CONTACT_STATES

    def close_recommend_detail(self, url_contains: str | None = "/web/chat/recommend") -> dict[str, Any]:
        self._recommend_binding_token = None
        if self.mock_dir is not None:
            return {
                "closed": True,
                "selector": ".boss-popup__close",
                "mock": True,
            }

        pages = self.list_pages()
        page = self._select_page(pages, url_contains=url_contains)
        websocket_url = page.get("webSocketDebuggerUrl")
        if not websocket_url:
            raise ValueError("Selected page does not have webSocketDebuggerUrl")

        before = self._evaluate_json(websocket_url, build_recommend_detail_open_state_expression_v2(), timeout=10)
        if not before.get("detailOpen"):
            return {"closed": True, "alreadyClosed": True, "before": before}

        # 优先定位简历弹窗关闭按钮并通过 CDP 拟人鼠标点击关闭，替代机械按键与 DOM .click()
        located = self._evaluate_json(
            websocket_url, build_close_recommend_detail_expression_v2(locate_only=True), timeout=10,
        )
        point = located.get("button") or {}
        after: dict[str, Any] = {}
        if point.get("x") is not None and point.get("y") is not None:
            # 点击关闭按钮前模拟短暂自然停顿
            time.sleep(random.uniform(0.2, 0.5))
            # 通过 CDP 拟人鼠标轨迹点击关闭按钮（isTrusted=true）
            clicked_point = self._dispatch_human_mouse_click(
                websocket_url,
                float(point["x"]),
                float(point["y"]),
                width=float(point.get("width", 0.0)),
                height=float(point.get("height", 0.0)),
            )
            deadline = time.monotonic() + 2.8
            while time.monotonic() < deadline:
                time.sleep(random.uniform(0.22, 0.42))
                after = self._evaluate_json(websocket_url, build_recommend_detail_open_state_expression_v2(), timeout=10)
                if not after.get("detailOpen"):
                    # 记录实际生效的关闭方式与点击坐标，便于排查弹窗关闭偏移
                    print(
                        f"[boss-agent] close_recommend_detail method=human_mouse_click "
                        f"selector={located.get('selector')!r} point=({clicked_point['x']},{clicked_point['y']})",
                        file=sys.stderr,
                        flush=True,
                    )
                    return {
                        **located,
                        "closed": True,
                        "method": "human_mouse_click",
                        "verifiedClosed": True,
                        "before": before,
                        "after": after,
                    }

        # 关闭按钮不可定位或点击后未关闭时，兜底发送带随机按压时长的 Escape 键
        self._dispatch_escape_key(websocket_url)
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            time.sleep(random.uniform(0.22, 0.42))
            after = self._evaluate_json(websocket_url, build_recommend_detail_open_state_expression_v2(), timeout=10)
            if not after.get("detailOpen"):
                print(
                    f"[boss-agent] close_recommend_detail method=escape_fallback "
                    f"reason={located.get('reason')!r} selector={located.get('selector')!r} "
                    f"button=({point.get('x')},{point.get('y')})",
                    file=sys.stderr,
                    flush=True,
                )
                return {
                    **located,
                    "closed": True,
                    "verifiedClosed": True,
                    "escapeFallback": True,
                    "before": before,
                    "after": after,
                }
        # 仅重试同一个简历弹窗的关闭按钮，不能对替换后的弹窗执行点击。
        if located.get("retryable") and after.get("detailOpen") is True:
            retry = self._evaluate_json(websocket_url, build_close_recommend_detail_expression_v2(
                retry_same=True), timeout=10)
            if retry.get("closed"):
                for _ in range(10):
                    time.sleep(0.2)
                    after = self._evaluate_json(websocket_url, build_recommend_detail_open_state_expression_v2(), timeout=10)
                    if after.get("detailOpen") is False:
                        return {**located, "closed": True, "verifiedClosed": True,
                                "method": "verified_close_button", "before": before, "after": after}
        print(
            f"[boss-agent] close_recommend_detail method=failed "
            f"reason={located.get('reason')!r} selector={located.get('selector')!r} "
            f"button=({point.get('x')},{point.get('y')})",
            file=sys.stderr,
            flush=True,
        )
        return {**located, "closed": False, "verifiedClosed": False, "before": before, "after": after}

    def greet_candidate(
        self,
        message: str,
        send: bool = False,
        url_contains: str | None = "/web/chat/recommend",
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "prepared": bool(message.strip()),
                "sent": bool(send and message.strip()),
                "body": message,
                "mock": True,
            }

        if send:
            return {**blocked_contact(), "prepared": False, "body": message}
        return {"prepared": bool(message.strip()), "sent": False, "body": message, "dryRun": True}

    def greet_recommend_candidates_by_name(
        self,
        names: list[str],
        url_contains: str | None = "/web/chat/recommend",
    ) -> dict[str, Any]:
        if self.mock_dir is not None:
            return {
                "results": [
                    {"name": name, "greeted": True, "status": "mock_greeted"}
                    for name in names
                ],
                "mock": True,
            }

        return {"results": [], **blocked_contact()}

    def _get_json(self, path: str, fixture_name: str) -> Any:
        if self.mock_dir is not None:
            return json.loads((self.mock_dir / fixture_name).read_text(encoding="utf-8"))

        with urlopen(urljoin(self.endpoint + "/", path.lstrip("/")), timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def _select_page(
        self,
        pages: list[dict[str, Any]],
        url_contains: str | None = None,
    ) -> dict[str, Any]:
        if self._recommend_page_id is not None:
            for page in pages:
                url = urlsplit(page.get("url", ""))
                if (page.get("id") == self._recommend_page_id and self._is_zhipin_page(page)
                        and self._is_zhipin_auth_or_verify_path(url.path)):
                    raise ValueError("session_expired")
                if (page.get("id") == self._recommend_page_id and url.scheme == "https" and url.hostname == "www.zhipin.com"
                        and url.path.rstrip("/") in {"/web/chat/recommend", "/web/boss/recommend"}):
                    return page
            raise ValueError("pinned_recommendation_tab_unavailable")
        if url_contains == "/web/chat/index":
            deadline = time.monotonic() + self._CHAT_PAGE_RETRY_SECONDS
            while True:
                current_pages = self._chat_pages(pages)
                for page in current_pages:
                    if self._is_zhipin_page(page) and urlsplit(page["url"]).path.rstrip("/") == url_contains:
                        self._chat_page_id = page.get("id") or page.get("webSocketDebuggerUrl")
                        return page
                boss_paths = self._zhipin_page_paths(current_pages)
                if self._chat_page_id and not current_pages:
                    raise ValueError("当前任务使用的 BOSS 沟通标签页已关闭")
                if boss_paths and all(self._is_zhipin_auth_or_verify_path(item) for item in boss_paths):
                    raise ValueError("BOSS 沟通页已跳转至登录或安全验证页，请在浏览器完成登录或验证后重试")
                if self.mock_dir is not None or time.monotonic() >= deadline:
                    break
                time.sleep(self._CHAT_PAGE_RETRY_INTERVAL)
                pages = self.list_pages()
            if boss_paths:
                raise ValueError(f"未找到 BOSS 沟通页（当前页面：{', '.join(boss_paths)}）")
            raise ValueError("未找到 BOSS 沟通页（当前无已打开的 BOSS 标签页）")
        if url_contains:
            for page in pages:
                if url_contains in page.get("url", ""):
                    return page
        if not pages:
            raise ValueError("No pages returned from Chrome debugging endpoint")
        return pages[0]

    def _send_cdp_command(self, ws: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._message_id += 1
        ws.send(json.dumps({"id": self._message_id, "method": method, "params": params}))
        while True:
            message = json.loads(ws.recv())
            if message.get("id") == self._message_id:
                return message

    def _evaluate_json(self, websocket_url: str, expression: str, timeout: float = 5) -> dict[str, Any]:
        ws = self._connect_cdp(websocket_url, timeout=timeout)
        try:
            response = self._send_cdp_command(
                ws,
                method="Runtime.evaluate",
                params={"expression": expression, "returnByValue": True, "awaitPromise": True},
            )
        finally:
            ws.close()

        runtime_result = response.get("result", {}).get("result", {})
        if "exceptionDetails" in response.get("result", {}) or "value" not in runtime_result:
            raise RuntimeError(f"Chrome Runtime.evaluate failed: {response}")
        result = runtime_result["value"]
        if isinstance(result, dict):
            return result
        return json.loads(result)


def match_job_description_for_ai_work(description: str) -> dict[str, Any]:
    normalized = " ".join(str(description or "").lower().split())
    ai_terms = (
        "人工智能", "大模型", "aigc", "llm", "机器学习", "深度学习",
        "自然语言处理", "计算机视觉", "具身智能", "生成式ai", "智能体",
        "gpt", "copilot", "agent", "ai",
    )
    automation_terms = (
        "自动化", "rpa", "工作流", "流程编排", "机器人流程自动化",
        "智能体", "agent", "低代码",
    )
    development_terms = (
        "软件开发", "软件工程", "系统开发", "应用开发", "平台开发",
        "后端开发", "前端开发", "全栈", "算法开发", "python", "java",
        "c++", "编程", "编码", "研发", "工程化", "api",
    )

    def matched_terms(terms: tuple[str, ...]) -> list[str]:
        matches: list[str] = []
        for term in terms:
            if term in {"ai", "api", "llm", "rpa", "gpt", "copilot", "agent", "java", "python"}:
                if re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", normalized):
                    matches.append(term)
            elif term in normalized:
                matches.append(term)
        return matches

    ai_matches = matched_terms(ai_terms)
    automation_matches = matched_terms(automation_terms)
    development_matches = matched_terms(development_terms)
    matched = bool(ai_matches and (automation_matches or development_matches))
    return {
        "matched": matched,
        "rule": "AI AND (automation OR software development)",
        "aiTerms": ai_matches,
        "automationTerms": automation_matches,
        "developmentTerms": development_matches,
        "reason": "ai_automation_or_software_development" if matched else "criteria_not_met",
    }


def build_job_search_expectation_expression(expectation: str) -> str:
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const expected = clean(__EXPECTATION__);
  const candidates = Array.from(document.querySelectorAll(
    '.expect-item, a, button, [role="button"], span'
  )).filter(isVisible).map((el) => ({ el, text: clean(el.innerText || el.textContent) }))
    .filter((item) => item.text && item.text.length <= 80);
  const matched = candidates.find((item) => item.text === expected)
    || candidates.find((item) => !expected.includes('(') && item.text.startsWith(`${expected}(`));
  const target = matched && (matched.el.closest('a, button, [role="button"]') || matched.el);
  if (!target) {
    return JSON.stringify({
      found: false,
      selected: false,
      requested: expected,
      reason: 'expectation_not_found',
      candidates: candidates.map((item) => item.text)
        .filter((text) => text.includes(expected) || expected.includes(text)).slice(0, 20)
    });
  }
  const rect = target.getBoundingClientRect();
  return JSON.stringify({
    found: true,
    selected: false,
    requested: expected,
    text: clean(target.innerText || target.textContent),
    button: { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }
  });
})()
""".strip()
    return expression.replace("__EXPECTATION__", json.dumps(expectation, ensure_ascii=False))


def build_job_search_navigation_probe_expression() -> str:
    return r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const cardSelector = '.job-card-wrapper, .job-card-box, .job-list-item, [class*="job-card"]';
  const detailSelector = '.job-detail-box, .job-detail, .job-detail-container, [class*="job-detail"]';
  const cards = Array.from(document.querySelectorAll(cardSelector)).filter(isVisible);
  const details = Array.from(document.querySelectorAll(detailSelector)).filter(isVisible);
  const ready = cards.length > 0 && details.length > 0;
  if (ready) {
    return JSON.stringify({ ready: true, clicked: false, reason: 'already_on_job_search', url: location.href });
  }
  const firstVisibleCard = cards.find((el) => {
    const rect = el.getBoundingClientRect();
    return rect.bottom > 0 && rect.top < innerHeight && rect.right > 0 && rect.left < innerWidth;
  });
  if (firstVisibleCard && details.length === 0) {
    const rect = firstVisibleCard.getBoundingClientRect();
    return JSON.stringify({
      ready: false,
      clicked: false,
      reason: 'select_first_job',
      url: location.href,
      button: {
        x: (Math.max(0, rect.left) + Math.min(innerWidth, rect.right)) / 2,
        y: (Math.max(0, rect.top) + Math.min(innerHeight, rect.bottom)) / 2
      }
    });
  }

  const candidates = Array.from(document.querySelectorAll('a, button, [role="button"], li, span'))
    .filter((el) => isVisible(el) && clean(el.textContent) === '职位')
    .filter((el) => !el.closest(cardSelector));
  const target = candidates
    .map((el) => el.closest('a, button, [role="button"], li') || el)
    .sort((a, b) => {
      const rank = (el) => (el.closest('header, nav, [class*="header"], [class*="nav"]') ? 0 : 1);
      return rank(a) - rank(b);
    })[0];
  if (!target) {
    return JSON.stringify({
      ready: false,
      clicked: false,
      reason: 'job_button_not_found',
      url: location.href,
      visibleNavigation: Array.from(document.querySelectorAll('header a, nav a, [class*="nav"] a'))
        .filter(isVisible).map((el) => clean(el.textContent)).filter(Boolean).slice(0, 30)
    });
  }
  const rect = target.getBoundingClientRect();
  return JSON.stringify({
    ready: false,
    clicked: false,
    reason: 'navigation_required',
    url: location.href,
    button: { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }
  });
})()
""".strip()


def build_job_search_keyword_probe_expression(keyword: str) -> str:
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const inputs = Array.from(document.querySelectorAll('input')).filter(isVisible);
  const input = inputs.find((el) => /搜索职位|公司|职位/.test(el.placeholder || ''))
    || inputs.find((el) => ['search', 'text'].includes(el.type || 'text'));
  if (!input) return JSON.stringify({ ready: false, reason: 'search_input_not_found' });
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  setter.call(input, __KEYWORD__);
  input.dispatchEvent(new Event('input', { bubbles: true }));
  input.dispatchEvent(new Event('change', { bubbles: true }));
  const root = input.closest('form, [class*="search"]') || document;
  const candidates = Array.from(root.querySelectorAll('button, a, [role="button"]')).filter(isVisible);
  const button = candidates.find((el) => clean(el.innerText || el.textContent) === '搜索');
  if (!button) return JSON.stringify({ ready: false, reason: 'search_button_not_found', value: input.value });
  const rect = button.getBoundingClientRect();
  return JSON.stringify({
    ready: true,
    value: input.value,
    button: { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }
  });
})()
""".strip()
    return expression.replace("__KEYWORD__", json.dumps(keyword, ensure_ascii=False))


def build_job_search_layout_expression() -> str:
    return r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const cardSelector = [
    '.job-card-wrapper', '.job-card-box', '.job-list-item',
    '.job-list li', '.job-list-box li', '[class*="job-card"]'
  ].join(', ');
  const allCards = Array.from(document.querySelectorAll(cardSelector)).filter((el) => {
    if (!isVisible(el)) return false;
    const rect = el.getBoundingClientRect();
    return rect.bottom > 0 && rect.top < innerHeight && rect.right > 0 && rect.left < innerWidth;
  });
  const cardSet = new Set(allCards);
  const cards = allCards.filter((el) => {
    let parent = el.parentElement;
    while (parent) {
      if (cardSet.has(parent)) return false;
      parent = parent.parentElement;
    }
    return clean(el.innerText || el.textContent).length >= 4;
  });
  const details = Array.from(document.querySelectorAll(
    '.job-detail-box, .job-detail-container, .job-detail, .job-detail-wrap, [class*="job-detail"]'
  )).filter(isVisible).sort((a, b) => {
    const ar = a.getBoundingClientRect();
    const br = b.getBoundingClientRect();
    return (br.width * br.height) - (ar.width * ar.height);
  });
  const detail = details[0] || null;
  const payloadCards = cards.map((el, index) => {
    const rect = el.getBoundingClientRect();
    const text = clean(el.innerText || el.textContent);
    const link = el.querySelector('a[href]');
    const key = clean(
      el.getAttribute('data-jobid') || el.getAttribute('data-job-id') ||
      el.getAttribute('data-id') || el.getAttribute('ka') ||
      (link && link.href) || text.slice(0, 240)
    );
    const titleNode = el.querySelector('.job-name, .job-title, [class*="job-name"], h3, h4');
    const active = el.matches('.active, .selected, [aria-selected="true"]')
      || Boolean(el.querySelector('.active, .selected, [aria-selected="true"]'));
    return {
      key: key || `card-${index}`,
      title: clean(titleNode ? titleNode.textContent : text.split(' ')[0]),
      text,
      active,
      point: {
        x: (Math.max(0, rect.left) + Math.min(innerWidth, rect.right)) / 2,
        y: (Math.max(0, rect.top) + Math.min(innerHeight, rect.bottom)) / 2
      }
    };
  });
  const detailText = detail ? clean(detail.innerText || detail.textContent) : '';
  const activeCard = payloadCards.find((item) => item.active);
  const signature = `${document.readyState}|${payloadCards.length}|${detailText.slice(0, 400)}`;
  return JSON.stringify({
    ready: document.readyState === 'complete' && payloadCards.length > 0 && Boolean(detail) && detailText.length > 0,
    readyState: document.readyState,
    url: location.href,
    cards: payloadCards,
    cardCount: payloadCards.length,
    activeKey: activeCard ? activeCard.key : '',
    detailSignature: detailText.slice(0, 500),
    signature
  });
})()
""".strip()


def build_scroll_job_search_list_expression() -> str:
    return r"""
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const card = Array.from(document.querySelectorAll(
    '.job-card-wrapper, .job-card-box, .job-list-item, .job-list li, .job-list-box li, [class*="job-card"]'
  )).find(isVisible);
  let scroller = card ? card.parentElement : null;
  while (scroller && scroller !== document.body) {
    const style = getComputedStyle(scroller);
    if (/(auto|scroll)/.test(style.overflowY) && scroller.scrollHeight > scroller.clientHeight + 2) break;
    scroller = scroller.parentElement;
  }
  if (!scroller || scroller === document.body) scroller = document.scrollingElement || document.documentElement;
  const before = scroller.scrollTop;
  const amount = Math.max(240, Math.floor((scroller.clientHeight || innerHeight) * 0.75));
  scroller.scrollTop = Math.min(scroller.scrollHeight, before + amount);
  scroller.dispatchEvent(new Event('scroll', { bubbles: true }));
  return JSON.stringify({
    moved: scroller.scrollTop > before,
    before,
    after: scroller.scrollTop,
    max: Math.max(0, scroller.scrollHeight - scroller.clientHeight)
  });
})()
""".strip()


def build_reset_job_search_list_expression() -> str:
    return r"""
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const card = Array.from(document.querySelectorAll(
    '.job-card-wrapper, .job-card-box, .job-list-item, .job-list li, .job-list-box li, [class*="job-card"]'
  )).find(isVisible);
  let scroller = card ? card.parentElement : null;
  while (scroller && scroller !== document.body) {
    const style = getComputedStyle(scroller);
    if (/(auto|scroll)/.test(style.overflowY) && scroller.scrollHeight > scroller.clientHeight + 2) break;
    scroller = scroller.parentElement;
  }
  if (!scroller || scroller === document.body) scroller = document.scrollingElement || document.documentElement;
  const before = scroller.scrollTop;
  scroller.scrollTop = 0;
  scroller.dispatchEvent(new Event('scroll', { bubbles: true }));
  return JSON.stringify({ reset: true, before, after: scroller.scrollTop });
})()
""".strip()


def build_capture_job_search_detail_expression(card_key: str, card_text: str) -> str:
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const lines = (value) => String(value || '').split(/\n+/).map(clean).filter(Boolean);
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const details = Array.from(document.querySelectorAll(
    '.job-detail-box, .job-detail-container, .job-detail, .job-detail-wrap, [class*="job-detail"]'
  )).filter(isVisible).sort((a, b) => {
    const ar = a.getBoundingClientRect();
    const br = b.getBoundingClientRect();
    return (br.width * br.height) - (ar.width * ar.height);
  });
  const detail = details[0] || null;
  const rawText = detail ? String(detail.innerText || detail.textContent || '').trim() : '';
  const detailLines = lines(rawText);
  const cardLines = lines(__CARD_TEXT__);
  const pick = (selectors) => {
    if (!detail) return '';
    for (const selector of selectors) {
      const node = Array.from(detail.querySelectorAll(selector)).find(isVisible);
      const value = clean(node && (node.innerText || node.textContent));
      if (value) return value;
    }
    return '';
  };
  const salaryPattern = /(?:\d+(?:\.\d+)?[-~—]\d+(?:\.\d+)?K|\d+K以上|薪资面议)/i;
  const experiencePattern = /(?:经验不限|应届生|在校生|\d+年以内|\d+[-~—]\d+年|\d+年以上)/;
  const educationPattern = /(?:学历不限|初中|中专\/中技|高中|大专|本科|硕士|博士)/;
  const salary = pick(['.salary', '.job-salary', '[class*="salary"]'])
    || [...detailLines, ...cardLines].find((line) => salaryPattern.test(line)) || '';
  const experience = [...detailLines.slice(0, 20), ...cardLines].find((line) => experiencePattern.test(line)) || '';
  const education = [...detailLines.slice(0, 20), ...cardLines].find((line) => educationPattern.test(line)) || '';
  const title = pick(['.job-name', '.job-title', '[class*="job-name"]', 'h1', 'h2']) || cardLines[0] || '';
  const company = pick(['.company-name', '.company-info a', '[class*="company-name"]']);
  const locationText = pick(['.job-address', '.location-address', '[class*="location"]'])
    || detailLines.find((line) => /北京|上海|深圳|广州|杭州|成都|武汉|南京|苏州|重庆|西安/.test(line)) || '';
  const description = pick([
    '.job-sec-text', '.job-description', '.job-detail-section',
    '[class*="job-description"]', '[class*="job-sec-text"]'
  ]);
  const tags = detail ? Array.from(detail.querySelectorAll(
    '.job-tags span, .job-tag, [class*="job-tag"] span, [class*="tag-list"] span'
  )).filter(isVisible).map((el) => clean(el.textContent)).filter(Boolean) : [];
  const actionTexts = detail ? Array.from(detail.querySelectorAll('button, a, [role="button"]'))
    .filter(isVisible)
    .map((el) => clean(el.innerText || el.textContent))
    .filter((value) => ['立即沟通', '继续沟通', '已沟通'].includes(value)) : [];
  const recruiterBox = detail && detail.querySelector('.job-boss-info');
  const recruiterNameNode = recruiterBox && recruiterBox.querySelector('.name');
  let recruiterName = '';
  if (recruiterNameNode) {
    const clone = recruiterNameNode.cloneNode(true);
    clone.querySelectorAll('*').forEach((node) => node.remove());
    recruiterName = clean(clone.textContent);
  }
  const recruiterAttr = clean(recruiterBox && recruiterBox.querySelector('.boss-info-attr')?.textContent);
  const recruiterParts = recruiterAttr.split(/\s*[·]\s*/).map(clean).filter(Boolean);
  const recruiterRole = recruiterParts.length > 1 ? recruiterParts[recruiterParts.length - 1] : '';
  const recruiterCompany = recruiterParts.length > 1 ? recruiterParts.slice(0, -1).join(' · ') : '';
  const link = detail && detail.querySelector('a[href*="job_detail"], a[href*="/job/"]');
  return JSON.stringify({
    key: __CARD_KEY__, title, salary, company, location: locationText, experience, education,
    tags: Array.from(new Set(tags)), actionTexts: Array.from(new Set(actionTexts)), description, rawText,
    recruiterName, recruiterRole, recruiterCompany,
    detailUrl: link ? link.href : window.location.href
  });
})()
""".strip()
    return expression.replace("__CARD_KEY__", json.dumps(card_key, ensure_ascii=False)).replace(
        "__CARD_TEXT__",
        json.dumps(card_text, ensure_ascii=False),
    )


def build_job_search_immediate_communication_expression() -> str:
    return r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const details = Array.from(document.querySelectorAll(
    '.job-detail-box, .job-detail-container, .job-detail, .job-detail-wrap, [class*="job-detail"]'
  )).filter(isVisible).sort((a, b) => {
    const ar = a.getBoundingClientRect();
    const br = b.getBoundingClientRect();
    return (br.width * br.height) - (ar.width * ar.height);
  });
  const detail = details[0] || document.body;
  const buttons = Array.from(detail.querySelectorAll('button, a, [role="button"]')).filter(isVisible);
  const target = buttons.find((el) => clean(el.innerText || el.textContent) === '立即沟通');
  if (!target) {
    return JSON.stringify({
      found: false,
      reason: 'immediate_communication_button_not_found',
      visibleButtons: buttons.map((el) => clean(el.innerText || el.textContent)).filter(Boolean).slice(0, 30),
      url: location.href
    });
  }
  const rect = target.getBoundingClientRect();
  return JSON.stringify({
    found: true,
    url: location.href,
    button: { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 },
    text: '立即沟通'
  });
})()
""".strip()


def build_return_to_job_search_expression(return_url: str) -> str:
    expression = r"""
(() => {
  const clean = (value) => String(value || '').replace(/\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return rect.width > 0 && rect.height > 0
      && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const returnUrl = __RETURN_URL__;
  const stayCandidate = Array.from(document.querySelectorAll(
    'button, a, [role="button"], span, div'
  )).find((el) => isVisible(el) && clean(el.innerText || el.textContent) === '留在此页');
  const stay = stayCandidate
    ? (stayCandidate.closest('button, a, [role="button"]') || stayCandidate)
    : null;
  if (stay) {
    const rect = stay.getBoundingClientRect();
    return JSON.stringify({
      action: 'stay_on_page',
      stayButton: { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 },
      text: '留在此页'
    });
  }
  if (returnUrl && location.href !== returnUrl && history.length > 1) {
    history.back();
    return JSON.stringify({ action: 'history_back', from: location.href, to: returnUrl });
  }
  const modal = Array.from(document.querySelectorAll(
    '[role="dialog"], .boss-dialog, .dialog-wrap, .boss-popup__wrapper, .modal'
  )).filter(isVisible).sort((a, b) => {
    const ar = a.getBoundingClientRect();
    const br = b.getBoundingClientRect();
    return (br.width * br.height) - (ar.width * ar.height);
  })[0];
  const close = modal && Array.from(modal.querySelectorAll(
    '.boss-popup__close, .close, .close-btn, [aria-label="关闭"], [aria-label="Close"]'
  )).find(isVisible);
  if (close) {
    const rect = close.getBoundingClientRect();
    return JSON.stringify({
      action: 'close_overlay',
      closeButton: { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }
    });
  }
  if (returnUrl && location.href !== returnUrl) {
    location.href = returnUrl;
    return JSON.stringify({ action: 'navigate_back', to: returnUrl });
  }
  return JSON.stringify({ action: 'none', url: location.href });
})()
""".strip()
    return expression.replace("__RETURN_URL__", json.dumps(return_url, ensure_ascii=False))


def build_switch_login_to_sms_expression(*, allow_switch: bool = True) -> str:
    expression = """
(() => {
  const allowSwitch = __ALLOW_SWITCH__;
  const textOf = (el) => ((el && (el.innerText || el.textContent)) || '').replace(/\\s+/g, ' ').trim();
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none'
      && style.opacity !== '0';
  };

  // 先关闭「扫码失败，请重试」等模态提示，避免遮挡登录切换入口。
  let dismissedModal = false;
  const modalConfirm = Array.from(document.querySelectorAll('button, a, span, div')).find((el) => {
    if (!isVisible(el)) return false;
    const text = textOf(el);
    if (text !== '我知道了') return false;
    return el.children.length === 0 || el.tagName === 'BUTTON' || el.tagName === 'A';
  });
  if (modalConfirm) {
    modalConfirm.click();
    dismissedModal = true;
  }

  const findPhoneInput = () => Array.from(document.querySelectorAll('input')).find((el) => {
    if (!isVisible(el) || el.disabled) return false;
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (['hidden', 'checkbox', 'radio', 'submit', 'button', 'password'].includes(type)) return false;
    const placeholder = (el.getAttribute('placeholder') || '').trim();
    const name = (el.getAttribute('name') || '').toLowerCase();
    const cls = (el.className || '').toString().toLowerCase();
    return placeholder.includes('手机号') || name.includes('phone') || name.includes('account')
      || type === 'tel' || cls.includes('ipt-phone');
  });

  const findCodeInput = () => Array.from(document.querySelectorAll('input')).find((el) => {
    if (!isVisible(el) || el.disabled) return false;
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (['hidden', 'checkbox', 'radio', 'submit', 'button', 'password'].includes(type)) return false;
    const placeholder = (el.getAttribute('placeholder') || '').trim();
    const name = (el.getAttribute('name') || '').toLowerCase();
    const cls = (el.className || '').toString().toLowerCase();
    return placeholder.includes('验证码') || name.includes('code') || cls.includes('ipt-sms');
  });

  const findSmsTrigger = () => Array.from(document.querySelectorAll('button, a, span, div')).find((el) => {
    if (!isVisible(el)) return false;
    const text = textOf(el);
    if (!text || text.length > 16) return false;
    return (text.includes('发送验证码') || text.includes('获取验证码'))
      && (el.children.length === 0 || el.tagName === 'BUTTON' || el.tagName === 'A');
  });

  let phoneInput = findPhoneInput();
  let codeInput = findCodeInput();
  let smsTrigger = findSmsTrigger();
  let clickedSwitch = false;

  // 仅在尚未处于短信验证码表单时触发切换，避免重复点击切回扫码登录。
  if (!(phoneInput && (codeInput || smsTrigger)) && allowSwitch) {
    const switchCandidates = Array.from(document.querySelectorAll('button, a, span, div, i'));
    const byText = switchCandidates.find((el) => {
      if (!isVisible(el)) return false;
      const text = textOf(el);
      if (!text || text.length > 16) return false;
      if (text.includes('扫码')) return false;
      return (text.includes('验证码登录') || text.includes('短信登录') || text.includes('手机号登录'))
        && (el.children.length === 0 || el.tagName === 'BUTTON' || el.tagName === 'A');
    });
    let switchTarget = byText
      ? (byText.closest('.btn-switch, .btn-sign-switch, .switch-btn, .qr-switch, button, a') || byText)
      : null;
    // 密码登录页已存在手机号框时，不回退到通用角标，以免误切回扫码。
    if (!switchTarget && !phoneInput) {
      switchTarget = Array.from(document.querySelectorAll(
        '.btn-switch, .btn-sign-switch, .switch-btn, .qr-switch, [ka*="sms"], [ka*="phone"]'
      )).find((el) => isVisible(el) && !textOf(el).includes('扫码')) || null;
    }
    if (switchTarget) {
      switchTarget.click();
      // 若提示气泡自身无点击事件，补点同级角标切换按钮。
      if (!findPhoneInput() && byText && switchTarget === byText) {
        const tipBox = byText.closest('[class*="tip"]') || byText;
        const container = tipBox.parentElement;
        if (container) {
          const siblingSwitch = Array.from(container.children).find(
            (child) => child !== tipBox && isVisible(child) && !textOf(child).includes('扫码')
          );
          if (siblingSwitch) siblingSwitch.click();
        }
      }
      clickedSwitch = true;
    }
    phoneInput = findPhoneInput();
    codeInput = findCodeInput();
    smsTrigger = findSmsTrigger();
  }

  // 表单出现后优先切到招聘者身份（「我要招人」）。
  let switchedRecruiter = false;
  if (phoneInput) {
    const recruiterTab = Array.from(document.querySelectorAll('button, a, span, div, li')).find((el) => {
      if (!isVisible(el)) return false;
      const text = textOf(el);
      if (!['我要招人', '我是Boss', '我要招聘'].includes(text)) return false;
      return el.children.length === 0 || ['BUTTON', 'A', 'LI'].includes(el.tagName);
    });
    if (recruiterTab) {
      const cls = ((recruiterTab.className || '') + ' ' + ((recruiterTab.parentElement && recruiterTab.parentElement.className) || '')).toLowerCase();
      const selected = recruiterTab.getAttribute('aria-selected') === 'true'
        || /\\b(active|cur|current|selected)\\b/.test(cls);
      if (!selected) {
        recruiterTab.click();
        switchedRecruiter = true;
        phoneInput = findPhoneInput();
        codeInput = findCodeInput();
        smsTrigger = findSmsTrigger();
      }
    }
  }

  const ready = Boolean(phoneInput && (codeInput || smsTrigger));
  if (ready) {
    phoneInput.focus();
  }
  return JSON.stringify({
    ready,
    dismissedModal,
    clickedSwitch,
    switchedRecruiter,
    hasPhoneInput: Boolean(phoneInput),
    hasCodeInput: Boolean(codeInput),
    hasSmsTrigger: Boolean(smsTrigger),
  });
})()
""".strip()
    return expression.replace("__ALLOW_SWITCH__", "true" if allow_switch else "false")


def build_chrome_launch_command(
    chrome_path: Path,
    user_data_dir: Path,
    port: int,
    urls: list[str] | None = None,
) -> list[str]:
    command = [
        str(chrome_path),
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
    ]
    command.extend(urls or [])
    return command


def launch_chrome(
    chrome_path: Path,
    user_data_dir: Path,
    port: int,
    urls: list[str] | None = None,
) -> list[str]:
    command = build_chrome_launch_command(
        chrome_path=chrome_path,
        user_data_dir=user_data_dir,
        port=port,
        urls=urls,
    )
    user_data_dir.mkdir(parents=True, exist_ok=True)
    subprocess.Popen(command)
    return command


def build_download_click_probe_expression() -> str:
    return """
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none'
      && style.pointerEvents !== 'none';
  };

  const useNode = Array.from(document.querySelectorAll('use')).find(
    (node) => node.getAttribute('xlink:href') === '#icon-attacthment-download'
      && isVisible(node.ownerSVGElement || node)
  );
  const svg = useNode ? (useNode.ownerSVGElement || useNode.closest('svg')) : null;
  const target = svg ? (svg.closest('.popover.icon-content.popover-bottom') || svg.closest('button') || svg.parentElement) : null;
  if (!target || !isVisible(target)) {
    return JSON.stringify({ found: false });
  }

  target.scrollIntoView({ block: 'center', inline: 'center' });
  const rect = target.getBoundingClientRect();
  return JSON.stringify({
    found: true,
    x: rect.left + (rect.width / 2),
    y: rect.top + (rect.height / 2)
  });
})()
""".strip()


def build_attachment_preview_probe_expression() -> str:
    return """
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0
      && rect.height > 0
      && style.visibility !== 'hidden'
      && style.display !== 'none';
  };

  const overlay = Array.from(document.querySelectorAll('.resume-common-dialog.search-resume, .dialog-resume-full'))
    .find((el) => isVisible(el));
  if (overlay) {
    return JSON.stringify({ found: true, alreadyOpen: true });
  }

  const previewButton = Array.from(document.querySelectorAll('.card-btn')).find(
    (node) => (node.innerText || '').trim() === '点击预览附件简历'
  );
  if (!previewButton) {
    return JSON.stringify({ found: false });
  }

  previewButton.scrollIntoView({ block: 'center' });
  previewButton.click();
  return JSON.stringify({ found: true, alreadyOpen: false });
})()
""".strip()


def build_apply_recommend_filters_expression(
    escaped_job_title: str,
    escaped_city: str,
    escaped_filters: str,
    escaped_auto_confirm: str = "true",
    operation_delay_seconds: float = 0,
) -> str:
    from boss_agent.boss_major_filters import BOSS_MAJOR_CATEGORY
    from boss_agent.task_schema import BOSS_PAGE_FILTERS

    strict_filter_names = json.dumps(list(BOSS_PAGE_FILTERS), ensure_ascii=False)
    major_categories = json.dumps(BOSS_MAJOR_CATEGORY, ensure_ascii=False)
    action_delay_ms = max(0, int(float(operation_delay_seconds or 0) * 1000))
    return f"""
(async () => {{
  const jobTitle = {escaped_job_title};
  const city = {escaped_city};
  const filters = {escaped_filters};
  const strictKeys = new Set({strict_filter_names});
  const majorCategories = {major_categories};
  const strictRun = Object.keys(filters || {{}}).some(key => strictKeys.has(key));
  const autoConfirm = {escaped_auto_confirm};
  const actionDelayMs = {action_delay_ms};
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const rootDocument = frame?.contentDocument || document;
  const rootWindow = rootDocument.defaultView || window;
  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const optionClickDelayMs = actionDelayMs || 1000;
  const waitAfterOptionClick = async () => {{
    await delay(optionClickDelayMs);
  }};
  const text = (el) => el ? (el.innerText || el.textContent || el.value || '').trim() : '';
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = rootWindow.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  }};
  const visibleNodes = (selector) => Array.from(rootDocument.querySelectorAll(selector)).filter(isVisible);
  const clickElement = (el) => {{
    const rect = el.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    for (const type of ['mouseover', 'mousemove', 'mousedown', 'mouseup', 'click']) {{
      el.dispatchEvent(new rootWindow.MouseEvent(type, {{
        bubbles: true,
        cancelable: true,
        view: rootWindow,
        clientX: x,
        clientY: y,
        button: 0,
        buttons: type === 'mousedown' ? 1 : 0
      }}));
    }}
    if (typeof el.click === 'function') {{
      el.click();
    }}
  }};
  const dismissLastFilterPrompt = async () => {{
    const panel = rootDocument.querySelector('.filter-panel') || rootDocument;
    const panelText = text(panel);
    if (!panelText.includes('\\u662f\\u5426\\u5e94\\u7528\\u4e0a\\u6b21\\u7684\\u7b5b\\u9009\\u6761\\u4ef6')) {{
      return {{ dismissed: false, reason: 'prompt_not_found' }};
    }}
    const cancelButton = visibleNodes('button, a, span, .btn, div')
      .filter((el) => text(el) === '\\u53d6\\u6d88')
      .sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width)[0];
    if (!cancelButton) return {{ dismissed: false, reason: 'cancel_not_found' }};
    clickElement(cancelButton);
      await delay(actionDelayMs || 1000);
    return {{ dismissed: true }};
  }};
  const openFilterPanel = async () => {{
    if (rootDocument.querySelector('.filter-panel')) {{
      await dismissLastFilterPrompt();
      return {{ opened: true, alreadyOpen: true }};
    }}
    const filterTrigger = visibleNodes('.recommend-filter, .filter-label-wrap, .filter-label, button, a, span, label, li, div')
      .filter((el) => text(el).includes('\u7b5b\u9009'))
      .sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width)[0];
    if (!filterTrigger) return {{ opened: false, reason: 'filter_button_not_found' }};
    await delay(1000);
    clickElement(filterTrigger);
    await delay(actionDelayMs || 1000);
    await dismissLastFilterPrompt();
    return {{ opened: Boolean(rootDocument.querySelector('.filter-panel')), alreadyOpen: false }};
  }};
  const splitFilterValues = (value) => {{
    if (Array.isArray(value)) return value.map((item) => String(item).trim()).filter(Boolean);
    return String(value || '')
      .split(new RegExp('[,，、;；|/]|(?:\\\\s+or\\\\s+)|或', 'i'))
      .map((item) => item.trim())
      .filter(Boolean);
  }};
  const normalizeComparable = (value) => String(value || '')
    .replace(/\\s+/g, '')
    .replace(/[\\[\\]【】（）()]/g, '')
    .toLowerCase();
  const canonicalFilterLabel = (key) => {{
    const aliasMap = {{
      education: '\u5b66\u5386\u8981\u6c42',
      degree: '\u5b66\u5386\u8981\u6c42',
      salary: '\u85aa\u8d44\u5f85\u9047',
      experience: '\u7ecf\u9a8c\u8981\u6c42',
      active: '\u6d3b\u8dc3\u5ea6',
      '\u5b66\u5386': '\u5b66\u5386\u8981\u6c42',
      '\u5b66\u5386\u8981\u6c42': '\u5b66\u5386\u8981\u6c42',
      '\u85aa\u8d44': '\u85aa\u8d44\u5f85\u9047',
      '\u85aa\u8d44\u5f85\u9047': '\u85aa\u8d44\u5f85\u9047',
      '\u85aa\u8d44\u5f85\u9047[\u5355\u9009]': '\u85aa\u8d44\u5f85\u9047',
      '\u7ecf\u9a8c': '\u7ecf\u9a8c\u8981\u6c42',
      '\u5de5\u4f5c\u7ecf\u9a8c': '\u7ecf\u9a8c\u8981\u6c42',
      '\u7ecf\u9a8c\u8981\u6c42': '\u7ecf\u9a8c\u8981\u6c42',
      '\u6d3b\u8dc3': '\u6d3b\u8dc3\u5ea6',
      '\u6d3b\u8dc3\u5ea6': '\u6d3b\u8dc3\u5ea6'
    }};
    const raw = String(key || '').trim();
    return aliasMap[raw] || aliasMap[raw.toLowerCase()] || raw;
  }};
  const normalizeFilterLabel = (value) => String(value || '')
    .replace(/\\s+/g, '')
    .replace(/[\\[\\]【】（）()]/g, '');
  const findFilterItem = (key) => {{
    const aliases = {{
      education: '学历要求',
      degree: '学历要求',
      activity: '活跃度',
      active: '活跃度',
      gender: '性别',
      status: '求职意向',
      salary: '薪资待遇',
      experience: '经验要求',
      school: '院校',
      major: '专业',
      keyword: '牛人关键词'
    }};
    const normalizedKey = aliases[String(key || '').trim().toLowerCase()] || String(key || '').trim();
    const comparableKey = normalizeFilterLabel(normalizedKey);
    if (!normalizedKey) return null;
    return visibleNodes('.filter-item, .condition-item, .filter-wrap')
      .filter((el) => text(el).includes(normalizedKey) || normalizeFilterLabel(text(el)).includes(comparableKey))
      .sort((a, b) => a.getBoundingClientRect().height - b.getBoundingClientRect().height)[0] || null;
  }};
  const findFilterItemV2 = (key) => {{
    const aliasMap = {{
      '\u5b66\u5386': '\u5b66\u5386\u8981\u6c42',
      '\u5b66\u5386\u8981\u6c42': '\u5b66\u5386\u8981\u6c42',
      '\u5e74\u9f84': '\u5e74\u9f84',
      '\u6d3b\u8dc3': '\u6d3b\u8dc3\u5ea6',
      '\u6d3b\u8dc3\u5ea6': '\u6d3b\u8dc3\u5ea6',
      '\u8fd1\u671f\u6ca1\u6709\u770b\u8fc7': '\u8fd1\u671f\u6ca1\u6709\u770b\u8fc7',
      '\u6c42\u804c\u72b6\u6001': '\u6c42\u804c\u610f\u5411',
      '\u6c42\u804c\u610f\u5411': '\u6c42\u804c\u610f\u5411',
      '\u85aa\u8d44': '\u85aa\u8d44\u5f85\u9047',
      '\u85aa\u8d44\u5f85\u9047': '\u85aa\u8d44\u5f85\u9047',
      '\u85aa\u8d44\u5f85\u9047[\u5355\u9009]': '\u85aa\u8d44\u5f85\u9047',
      '\u7ecf\u9a8c': '\u7ecf\u9a8c\u8981\u6c42',
      '\u7ecf\u9a8c\u8981\u6c42': '\u7ecf\u9a8c\u8981\u6c42',
      '\u9662\u6821': '\u9662\u6821',
      '\u5b66\u6821': '\u9662\u6821',
      '\u4e13\u4e1a': '\u4e13\u4e1a',
      '\u5173\u952e\u8bcd': '\u725b\u4eba\u5173\u952e\u8bcd',
      '\u725b\u4eba\u5173\u952e\u8bcd': '\u725b\u4eba\u5173\u952e\u8bcd'
    }};
    const normalize = (value) => String(value || '')
      .replace(/\\s+/g, '')
      .replace(/[\\[\\]【】（）()]/g, '')
      .toLowerCase();
    const raw = String(key || '').trim();
    const wanted = normalize(aliasMap[raw] || aliasMap[raw.toLowerCase()] || raw);
    if (!wanted) return null;
    const groups = visibleNodes('.filter-item, .condition-item').map((el) => {{
      const labelNode = el.querySelector('.name, .filter-name, .label') || el.firstElementChild || el;
      const label = text(labelNode);
      return {{
        el,
        label,
        normalizedLabel: normalize(label),
        normalizedText: normalize(text(el))
      }};
    }}).filter((item) =>
      item.normalizedLabel.includes(wanted)
      || wanted.includes(item.normalizedLabel)
      || item.normalizedText.includes(wanted)
    );
    groups.sort((a, b) => {{
      const exact = Number(b.normalizedLabel === wanted) - Number(a.normalizedLabel === wanted);
      if (exact) return exact;
      const starts = Number(b.normalizedLabel.startsWith(wanted) || wanted.startsWith(b.normalizedLabel))
        - Number(a.normalizedLabel.startsWith(wanted) || wanted.startsWith(a.normalizedLabel));
      if (starts) return starts;
      return a.el.getBoundingClientRect().height - b.el.getBoundingClientRect().height;
    }});
    return groups[0]?.el || null;
  }};
  const strictGroup = (key) => visibleNodes('.filter-panel .filter-item, .filter-panel .condition-item').find(el => {{
    const label = text(el.querySelector('.name, .filter-name, .label') || el.firstElementChild);
    return label.replace(/[\\s]/g,'').replace(/[\\[【（(]单选[\\]】）)]$/, '') === key;
  }}) || null;
  const filterGroup = key => strictKeys.has(key)?strictGroup(key):(findFilterItemV2(key) || findFilterItem(key));
  const sameOption = (first, second) => first.replace(/\\s+/g,'') === second.replace(/\\s+/g,'');
  const findOption = (scope, value, exact = false) => {{
    const selectors = '.option, .default, .operate-btn, button, a, span, label, li';
    const normalizedValue = String(value || '').trim().toLowerCase();
    const candidates = Array.from((scope || rootDocument).querySelectorAll(selectors))
      .filter(isVisible)
      .filter((el) => {{
        const nodeText = text(el);
        const normalizedText = nodeText.toLowerCase();
        return exact ? sameOption(nodeText, value)
          : nodeText === value || nodeText.includes(value) || normalizedText === normalizedValue || normalizedText.includes(normalizedValue);
      }})
      .sort((a, b) => {{
        const textDelta = Number(text(a) !== value) - Number(text(b) !== value);
        if (textDelta) return textDelta;
        const rectA = a.getBoundingClientRect();
        const rectB = b.getBoundingClientRect();
        return (rectA.width * rectA.height) - (rectB.width * rectB.height);
      }});
    return candidates[0] || null;
  }};
  const openMajorPopup = async () => {{
    const group = strictGroup('专业');
    if (!group) return null;
    if (isVisible(group.querySelector('.options .option'))) return group;
    const opener = group.querySelector('.check-box.major .option') || group.querySelector('.check-box.major');
    if (!opener) return group;
    clickElement(opener);
    await waitAfterOptionClick();
    return group;
  }};
  const dialogVisible = () => visibleNodes('.filter-subject-dialog').find(
    (el) => !String(el.className || '').includes('subject-leave'));
  const prepareMajorOptions = async values => {{
    const group = await openMajorPopup();
    if (!group) return;
    if (values.every(value => findOption(group, value, true))) return;
    const trigger = group.querySelector('.operate-btn.major');
    if (!isVisible(trigger) || !values.every(value => Object.hasOwn(majorCategories,value))) return;
    trigger.click();
    let dialog = null;
    for (let attempt = 0; attempt < 16 && !dialog; attempt += 1) {{
      await delay(150);
      dialog = dialogVisible();
    }}
    if (!dialog) return;
    const footerButton = label => Array.from(dialog.querySelectorAll('.major-footer-btns button'))
      .find(button => text(button) === label && isVisible(button) && !button.disabled);
    const selected = () => Array.from(dialog.querySelectorAll('.major-select-item'));
    let saved = false;
    try {{
      // 先补齐目标专业，再删多余的：BOSS 至少保留 1 项，删空会失败
      for (let guard = 0; guard < 6; guard += 1) {{
        const missing = values.filter(value => !selected().some(item => text(item) === value));
        if (!missing.length || selected().length + missing.length <= 5) break;
        const extra = selected().find(item => !values.includes(text(item)));
        if (!extra) break;
        extra.querySelector('.iboss-close')?.click();
        await delay(200);
      }}
      for (const value of values) {{
        if (selected().some(item => text(item) === value)) continue;
        const category = Array.from(dialog.querySelectorAll('.filter-major-cate > div'))
          .find(item => text(item) === majorCategories[value]);
        if (!isVisible(category)) return;
        category.click();
        let option = null;
        for (let attempt = 0; attempt < 10 && !option; attempt += 1) {{
          await delay(100);
          option = Array.from(dialog.querySelectorAll('.filter-major-names > div'))
            .find(item => text(item) === value);
        }}
        if (!isVisible(option)) return;
        option.click();
        for (let attempt = 0; attempt < 8 && !selected().some(item => text(item) === value); attempt += 1) {{
          await delay(120);
        }}
      }}
      for (let guard = 0; guard < 8; guard += 1) {{
        const extra = selected().filter(item => !values.includes(text(item)));
        if (!extra.length) break;
        extra[0].querySelector('.iboss-close')?.click();
        await delay(200);
      }}
      const picked = selected().map(text);
      const confirm = footerButton('确定');
      if (picked.length !== values.length || !values.every(value => picked.includes(value)) || !confirm) return;
      confirm.click();
      for (let attempt = 0; attempt < 12 && dialogVisible(); attempt += 1) {{
        await delay(150);
      }}
      saved = !dialogVisible();
    }} finally {{
      if (!saved && dialogVisible()) footerButton('取消')?.click();
      await openMajorPopup();
    }}
  }};
  // 未在 filters 里声明「专业」时，必须把 BOSS 页面上遗留的（例如上次任务选过的计算机类）清掉，
  // 否则页面筛选仍按专业过滤，工作台却显示「未选择」。BOSS 要求至少保留 1 项，清到只剩 1 项即交给「不限」重置。
  const clearMajorFilter = async () => {{
    const group = await openMajorPopup();
    if (!group) return {{ cleared: false, remaining: [], reason: 'major_group_missing' }};
    const selectedTexts = () => selectedTextsInGroup(group);
    const selectedBefore = selectedTexts();
    if (!selectedBefore.length) return {{ cleared: true, remaining: [], selectedBefore: [] }};
    const trigger = group.querySelector('.operate-btn.major');
    if (!isVisible(trigger)) return {{ cleared: false, remaining: selectedBefore, reason: 'major_trigger_missing' }};
    trigger.click();
    let dialog = null;
    for (let attempt = 0; attempt < 16 && !dialog; attempt += 1) {{
      await delay(150);
      dialog = dialogVisible();
    }}
    if (!dialog) return {{ cleared: false, remaining: selectedBefore, reason: 'major_dialog_missing' }};
    const footerButton = label => Array.from(dialog.querySelectorAll('.major-footer-btns button'))
      .find(button => text(button) === label && isVisible(button) && !button.disabled);
    const selected = () => Array.from(dialog.querySelectorAll('.major-select-item'));
    let saved = false;
    try {{
      for (let guard = 0; guard < 8; guard += 1) {{
        const items = selected();
        if (items.length <= 1) break;
        const close = items[items.length - 1].querySelector('.iboss-close');
        if (!close) break;
        close.click();
        await delay(200);
        if (selected().length >= items.length) break;
      }}
      const picked = selected().map(text);
      if (picked.length <= 1) {{
        footerButton('确定')?.click();
        for (let attempt = 0; attempt < 12 && dialogVisible(); attempt += 1) await delay(150);
        saved = !dialogVisible();
      }}
    }} finally {{
      if (!saved && dialogVisible()) footerButton('取消')?.click();
      await openMajorPopup();
    }}
    const remaining = selectedTexts();
    if (remaining.length === 1) {{
      const resetOption = findOption(group, '不限', true);
      if (resetOption) {{
        clickElement(resetOption);
        await waitAfterOptionClick();
      }} else {{
        const vue = group.__vue__ || group.closest('.filter-item, .condition-item')?.__vue__;
        if (vue && typeof vue.reset === 'function') {{
          try {{ vue.reset(); await waitAfterOptionClick(); }} catch (error) {{}}
        }}
      }}
    }}
    const after = selectedTexts();
    return {{ cleared: after.length === 0, remaining: after, selectedBefore }};
  }};
  const clickOptionAndReadSelected = async (scope, value, strict = false) => {{
    const target = strict ? (scope && findOption(scope, value, true))
      : findOption(scope, value) || findOption(rootDocument.querySelector('.filter-panel') || rootDocument, value);
    if (!target) {{
      return {{ clicked: false, selected: [], reason: 'option_not_found' }};
    }}
    const clickTarget = target.closest('button, a, label, li, .option, .default, .operate-btn') || target;
    clickTarget.scrollIntoView?.({{ block: 'center', inline: 'center' }});
    await waitAfterOptionClick();
    if (strict) clickTarget.click();
    else clickElement(clickTarget);
    await waitAfterOptionClick();
    const group = scope || clickTarget.closest('.filter-item, .condition-item, .filter-wrap') || rootDocument;
    let selected = selectedTextsInGroup(group);
    let vueForced = null;
    if (!strict && !valuesVerifiedBySelected([value], selected)) {{
      vueForced = forceOptionViaVue(group, value);
      if (vueForced.applied) {{
        await waitAfterOptionClick();
        selected = selectedTextsInGroup(group);
      }}
    }}
    return {{
      clicked: true,
      selected,
      vueForced,
      targetText: text(clickTarget) || text(target),
      groupText: text(group).slice(0, 300)
    }};
  }};
  const forceOptionViaVue = (scope, value) => {{
    const group = scope || rootDocument;
    const target = findOption(group, value);
    const optionVm = target?.__vue__;
    const checkbox = target?.closest('.check-box') || group.querySelector?.('.check-box');
    const checkboxVm = checkbox?.__vue__;
    const parentVm = checkboxVm?.$parent || optionVm?.$parent?.$parent || optionVm?.$parent;
    const filterRootVm = findFilterRootVue(target || group);
    const optionItem = optionVm?._props?.optionItem
      || (checkboxVm?._props?.option?.options || []).find((item) => normalizeComparable(item?.name) === normalizeComparable(value));
    const paramName = checkboxVm?._props?.option?.paramName || optionVm?.$parent?._props?.option?.paramName || '';
    const code = optionItem?.code;
    if (!target || !optionItem || !paramName || typeof code === 'undefined' || (!parentVm && !filterRootVm)) {{
      return {{
        applied: false,
        reason: 'vue_option_context_not_found',
        hasTarget: Boolean(target),
        hasOptionItem: Boolean(optionItem),
        paramName,
        hasParent: Boolean(parentVm),
        hasFilterRoot: Boolean(filterRootVm)
      }};
    }}
    const current = {{
      ...(filterRootVm?._data?.checkedFilters || {{}}),
      ...(parentVm?._props?.value || parentVm?.value || {{}})
    }};
    const multiple = checkboxVm?._props?.multiple !== false;
    const existing = Array.isArray(current[paramName]) ? current[paramName] : [];
    current[paramName] = multiple ? [...new Set([...existing, code])] : code;
    try {{
      if (filterRootVm?._data) {{
        filterRootVm._data.checkedFilters = {{ ...(filterRootVm._data.checkedFilters || {{}}), ...current }};
        filterRootVm.$set?.(filterRootVm._data.checkedFilters, paramName, current[paramName]);
        filterRootVm.$forceUpdate?.();
      }}
      parentVm?.$emit?.('change', current);
      try {{ parentVm?.change?.(current); }} catch (error) {{}}
      optionVm?.$forceUpdate?.();
      checkboxVm?.$forceUpdate?.();
      parentVm?.$forceUpdate?.();
      return {{
        applied: true,
        method: 'vue_filter_value_change',
        paramName,
        code,
        optionName: optionItem.name,
        multiple,
        checkedFilters: filterRootVm?._data?.checkedFilters || current
      }};
    }} catch (error) {{
      return {{ applied: false, reason: String(error?.message || error), paramName, code, optionName: optionItem.name }};
    }}
  }};
  const findFilterRootVue = (start) => {{
    let current = start;
    while (current) {{
      if (current.__vue__?._data && Object.prototype.hasOwnProperty.call(current.__vue__._data, 'checkedFilters')) {{
        return current.__vue__;
      }}
      current = current.parentElement;
    }}
    return visibleNodes('.filter-wrap, .filter-panel, .filters-wrap')
      .map((el) => el.__vue__)
      .find((vm) => vm?._data && Object.prototype.hasOwnProperty.call(vm._data, 'checkedFilters')) || null;
  }};
  const selectedTextsInGroup = (scope) => {{
    if (!scope) return [];
    const selectedSelectors = [
      '.selected',
      '.active',
      '.checked',
      '.is-selected',
      '.is-active',
      '[aria-selected="true"]',
      '[aria-checked="true"]',
      'input:checked'
    ];
    return selectedSelectors
      .flatMap((selector) => Array.from(scope.querySelectorAll(selector)))
      .filter(isVisible)
      .map((node) => text(node.closest('label, li, button, a, .option, .default, .operate-btn') || node))
      .filter(Boolean)
      .filter((item, index, list) => list.indexOf(item) === index)
      .slice(0, 20);
  }};
  const valuesVerifiedBySelected = (values, selectedTexts) => {{
    const normalizedSelected = (selectedTexts || []).map(normalizeComparable);
    return values.every((item) => {{
      const wanted = normalizeComparable(item);
      return normalizedSelected.some((actual) => actual === wanted || actual.includes(wanted) || wanted.includes(actual));
    }});
  }};
  const matchingValuesBySelected = (values, selectedTexts) => {{
    const normalizedSelected = (selectedTexts || []).map(normalizeComparable);
    return (values || []).filter((item) => {{
      const wanted = normalizeComparable(item);
      return normalizedSelected.some((actual) => actual === wanted || actual.includes(wanted) || wanted.includes(actual));
    }});
  }};
  const scanPanelCapabilities = () => {{
    const groups = visibleNodes('.filter-item, .condition-item, .filter-wrap')
      .map((el) => {{
        const labelNode = el.querySelector('.name, .filter-name, .label') || el.firstElementChild || el;
        const options = Array.from(el.querySelectorAll('.option, .default, .operate-btn, button, a, span, label, li'))
          .filter(isVisible)
          .map((node) => text(node))
          .filter(Boolean)
          .filter((item, index, list) => list.indexOf(item) === index)
          .slice(0, 40);
        const selected = selectedTextsInGroup(el);
        const inputCount = Array.from(el.querySelectorAll('input, textarea, [contenteditable="true"]')).filter(isVisible).length;
        const sliderCount = Array.from(el.querySelectorAll('.vue-slider-rail, .boss-slider__runway, .el-slider__runway, [role="slider"], [class*="slider"]')).filter(isVisible).length;
        return {{
          label: text(labelNode),
          text: text(el).slice(0, 300),
          options,
          selected,
          controlType: sliderCount ? 'slider' : (inputCount ? 'input' : 'options')
        }};
      }})
      .filter((item) => item.label || item.text || item.options.length);
    const pageTags = visibleNodes('.filter-label, .filter-label-wrap, .recommend-filter, .filter-selected, .selected-filter, .condition-selected')
      .map(text)
      .filter(Boolean)
      .slice(0, 30);
    return {{ panelOpen: Boolean(rootDocument.querySelector('.filter-panel')), groups, pageTags }};
  }};
  const similarPanelItems = (key, value, panelScan) => {{
    const wantedKey = normalizeComparable(canonicalFilterLabel(key));
    const wantedValues = splitFilterValues(value).map(normalizeComparable);
    const groups = (panelScan?.groups || [])
      .map((group) => {{
        const label = normalizeComparable(group.label);
        const body = normalizeComparable(group.text);
        const keyScore = Number(label.includes(wantedKey) || wantedKey.includes(label))
          + Number(body.includes(wantedKey) || wantedKey.includes(body));
        const optionScore = (group.options || []).filter((option) => {{
          const normalized = normalizeComparable(option);
          return wantedValues.some((wanted) => normalized.includes(wanted) || wanted.includes(normalized));
        }}).length;
        return {{ label: group.label, options: group.options, controlType: group.controlType, score: keyScore + optionScore }};
      }})
      .filter((group) => group.score > 0)
      .sort((a, b) => b.score - a.score)
      .slice(0, 5);
    const options = groups.flatMap((group) => group.options || [])
      .filter((item, index, list) => item && list.indexOf(item) === index)
      .slice(0, 20);
    return {{ groups, options }};
  }};
  const setElementValue = (target, value) => {{
    target.focus();
    if (target.isContentEditable) {{
      target.innerHTML = '';
      target.textContent = value;
    }} else {{
      target.value = value;
    }}
    target.dispatchEvent(new InputEvent('input', {{ bubbles: true, inputType: 'insertText', data: value }}));
    target.dispatchEvent(new Event('change', {{ bubbles: true }}));
  }};
  const setInput = (labels, value) => {{
    if (!value) return {{ applied: false, reason: 'empty_value' }};
    const inputs = visibleNodes('input, textarea, [contenteditable="true"]');
    const target = inputs.find((el) => {{
      const placeholder = el.getAttribute('placeholder') || '';
      const aria = el.getAttribute('aria-label') || '';
      const parentText = text(el.closest('.form-item, .filter-item, .condition-item, li, div'));
      return labels.some((label) => placeholder.includes(label) || aria.includes(label) || parentText.includes(label));
    }});
    if (!target) return {{ applied: false, reason: 'input_not_found' }};
    setElementValue(target, value);
    return {{ applied: true }};
  }};
  const parseAgeRange = (rawValue) => {{
    const value = String(rawValue || '').trim();
    const match = value.match(/(\\d{{1,2}})\\D+(\\d{{1,2}})/);
    if (!match) return null;
    return {{ min: Number(match[1]), max: Number(match[2]) }};
  }};
  const isAgeFilterKey = (key) => ['年龄', '年纪', 'age'].some((label) => String(key).toLowerCase().includes(label.toLowerCase()));
  const nearestText = (el) => text(el.closest('.form-item, .filter-item, .condition-item, .dropdown, .select, li, div'));
  const dispatchMouse = (target, type, x, y, buttons = 1) => {{
    target.dispatchEvent(new rootWindow.MouseEvent(type, {{
      bubbles: true,
      cancelable: true,
      view: rootWindow,
      clientX: x,
      clientY: y,
      button: 0,
      buttons
    }}));
  }};
  const dragHandle = (handle, x, y) => {{
    const rect = handle.getBoundingClientRect();
    const startX = rect.left + rect.width / 2;
    const startY = rect.top + rect.height / 2;
    dispatchMouse(handle, 'mouseover', startX, startY, 0);
    dispatchMouse(handle, 'mousemove', startX, startY, 0);
    dispatchMouse(handle, 'mousedown', startX, startY, 1);
    const steps = 8;
    for (let step = 1; step <= steps; step += 1) {{
      const nextX = startX + ((x - startX) * step / steps);
      dispatchMouse(rootDocument, 'mousemove', nextX, y, 1);
    }}
    dispatchMouse(rootDocument, 'mouseup', x, y, 0);
  }};
  const applyAgeSlider = (range) => {{
    const ageItem = visibleNodes('.filter-item.age, .filter-item')
      .find((el) => text(el).includes('\u5e74\u9f84') || text(el).includes('\u5c81'));
    const scope = ageItem || rootDocument;
    const vueHandles = Array.from(scope.querySelectorAll('.vue-slider > .vue-slider-dot, .vue-slider-rail > .vue-slider-dot'))
      .filter(isVisible);
    const handles = (vueHandles.length >= 2 ? vueHandles : Array.from(scope.querySelectorAll('.boss-slider__button, .el-slider__button, .slider-handle, [role="slider"], [class*="slider"][class*="button"], [class*="slider"][class*="handle"]')))
      .filter(isVisible);
    const track = Array.from(scope.querySelectorAll('.vue-slider-rail, .boss-slider__runway, .boss-slider, .el-slider__runway, .slider-track, .slider, [class*="slider"]'))
      .filter(isVisible)
      .map((el) => ({{ el, rect: el.getBoundingClientRect() }}))
      .filter((item) => item.rect.width > 80 && item.rect.height <= 60)
      .sort((a, b) => b.rect.width - a.rect.width)[0];
    if (handles.length < 2 || !track) {{
      return {{ applied: false, reason: 'age_slider_not_found', handleCount: handles.length }};
    }}

    const sortedHandles = handles
      .map((el) => {{
        const rect = el.getBoundingClientRect();
        const tooltip = el.querySelector('.vue-slider-dot-tooltip-text');
        const label = Number(((tooltip ? text(tooltip) : text(el)).match(/\\d{{1,2}}/) || [])[0]);
        return {{ el, rect, label }};
      }})
      .sort((a, b) => a.rect.left - b.rect.left);
    const sliderHandles = sortedHandles.slice(0, 2);

    const numericHandles = sliderHandles.filter((item) => Number.isFinite(item.label));
    let pixelsPerYear = 0;
    if (numericHandles.length >= 2 && numericHandles[0].label !== numericHandles[1].label) {{
      pixelsPerYear = (numericHandles[1].rect.left - numericHandles[0].rect.left) / (numericHandles[1].label - numericHandles[0].label);
    }}

    const minAge = 16;
    const maxAge = 46;
    const clamp = (value) => Math.max(minAge, Math.min(maxAge, value));
    const toX = (age, handle) => {{
      if (pixelsPerYear && Number.isFinite(handle.label)) {{
        return handle.rect.left + handle.rect.width / 2 + (age - handle.label) * pixelsPerYear;
      }}
      const ratio = (clamp(age) - minAge) / (maxAge - minAge);
      return track.rect.left + ratio * track.rect.width;
    }};
    const y = track.rect.top + track.rect.height / 2;
    dragHandle(sliderHandles[0].el, toX(range.min, sliderHandles[0]), y);
    dragHandle(sliderHandles[1].el, toX(range.max, sliderHandles[1]), y);
    return {{
      applied: true,
      method: 'slider',
      min: range.min,
      max: range.max,
      calibratedFrom: sliderHandles.map((item) => Number.isFinite(item.label) ? item.label : text(item.el)),
      fallbackScale: pixelsPerYear ? null : [minAge, maxAge],
      handleCount: handles.length
    }};
  }};
  const applyAgeInputs = (range) => {{
    const inputs = visibleNodes('input, textarea, [contenteditable="true"]');
    const ageInputs = inputs.filter((el) => {{
      const placeholder = el.getAttribute('placeholder') || '';
      const aria = el.getAttribute('aria-label') || '';
      const parentText = nearestText(el);
      return /年龄|岁|最小|最大|min|max|开始|结束/.test(`${{placeholder}} ${{aria}} ${{parentText}}`);
    }});
    const targets = ageInputs.length >= 2 ? ageInputs.slice(0, 2) : inputs.slice(-2);
    if (targets.length < 2) return {{ applied: false, reason: 'age_inputs_not_found' }};
    setElementValue(targets[0], String(range.min));
    setElementValue(targets[1], String(range.max));
    return {{ applied: true, method: 'inputs', min: range.min, max: range.max }};
  }};
  const applyAgeFilter = async (rawValue) => {{
    const range = parseAgeRange(rawValue);
    if (!range) return {{ applied: false, reason: 'invalid_age_range' }};
    const filterTrigger = visibleNodes('.recommend-filter, .filter-label-wrap, .filter-label, button, a, span, label, li, div')
      .filter((el) => text(el).includes('\u7b5b\u9009'))
      .sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width)[0];
    if (!rootDocument.querySelector('.filter-panel') && filterTrigger) {{
      clickElement(filterTrigger);
    }}
    await delay(actionDelayMs || 1000);
    const ageTrigger = visibleNodes('.filter-item.age, .filter-item, button, a, span, label, li, div')
      .find((el) => text(el) === '年龄' || text(el).startsWith('年龄\\n') || text(el).includes('年龄'));
    if (!ageTrigger) return {{ applied: false, reason: 'age_trigger_not_found', filterOpened: Boolean(rootDocument.querySelector('.filter-panel')) }};

    const sliderResult = applyAgeSlider(range);
    const inputResult = sliderResult.applied ? null : applyAgeInputs(range);

    const result = sliderResult.applied ? sliderResult : inputResult;
    await delay(actionDelayMs || 1000);
    return {{
      ...result,
      min: range.min,
      max: range.max,
      triggerText: text(ageTrigger),
      confirmed: false
    }};
  }};
  const captureFilterEcho = () => {{
    const panel = rootDocument.querySelector('.filter-panel') || rootDocument;
    const selectedSelectors = [
      '.selected',
      '.active',
      '.checked',
      '.is-selected',
      '.is-active',
      '[aria-selected="true"]',
      '[aria-checked="true"]',
      'input:checked'
    ];
    const selectedText = selectedSelectors
      .flatMap((selector) => Array.from(panel.querySelectorAll(selector)))
      .filter(isVisible)
      .map((el) => text(el.closest('label, li, button, a, .option, .default, .operate-btn, .filter-item, .condition-item') || el))
      .filter(Boolean)
      .slice(0, 80);
    const summaryText = visibleNodes('.filter-label, .filter-label-wrap, .recommend-filter, .filter-selected, .selected-filter, .condition-selected')
      .map(text)
      .filter(Boolean)
      .slice(0, 20);
    return {{
      panelOpen: Boolean(rootDocument.querySelector('.filter-panel')),
      selectedText,
      summaryText,
      combinedText: [...selectedText, ...summaryText].join('\\n')
    }};
  }};
  const confirmFilterPanel = async () => {{
    const panel = rootDocument.querySelector('.filter-panel');
    if (!panel) return {{ clicked: false, reason: 'panel_not_open' }};
    const exactConfirmButton = Array.from(panel.querySelectorAll('button, a, .btn, span, div'))
      .filter(isVisible)
      .filter((el) => ['\u786e\u5b9a', '\u786e\u8ba4', '\u5b8c\u6210'].includes(text(el)))
      .map((el) => {{
        const rect = el.getBoundingClientRect();
        return {{ el, area: rect.width * rect.height, top: rect.top, left: rect.left }};
      }})
      .filter((item) => item.area > 100 && item.area < 20000)
      .sort((a, b) => (b.top - a.top) || (b.left - a.left) || (a.area - b.area))[0]?.el || null;
    if (exactConfirmButton) {{
      if (strictRun) exactConfirmButton.click();
      else clickElement(exactConfirmButton);
      await delay(actionDelayMs || 1000);
      if (!rootDocument.querySelector('.filter-panel')) {{
        return {{ clicked: true, method: 'dom_exact_button', panelClosed: true }};
      }}
    }}
    const rootVm = findFilterRootVue(panel);
    if (rootVm?.confirm) {{
      try {{
        rootVm.confirm();
        await delay(actionDelayMs || 1000);
        return {{
          clicked: true,
          method: 'vue_confirm',
          panelClosed: !rootDocument.querySelector('.filter-panel'),
          checkedFilters: rootVm._data?.checkedFilters || {{}}
        }};
      }} catch (error) {{
        return {{
          clicked: Boolean(exactConfirmButton),
          method: exactConfirmButton ? 'dom_exact_button' : 'none',
          panelClosed: false,
          reason: String(error?.message || error)
        }};
      }}
    }}
    return {{
      clicked: Boolean(exactConfirmButton),
      method: exactConfirmButton ? 'dom_exact_button' : 'none',
      panelClosed: !rootDocument.querySelector('.filter-panel')
    }};
  }};
  const isFirstDegreeKey = (key) => String(key || '').trim() === '只看第一学历';
  const firstDegreeWrap = () => {{
    const group = strictGroup('院校') || filterGroup('院校');
    const panel = rootDocument.querySelector('.filter-panel') || rootDocument;
    return (group && group.querySelector('.first-degree-wrap')) || panel.querySelector('.first-degree-wrap');
  }};
  const clearFirstDegreeFilter = async () => {{
    const wrap = firstDegreeWrap();
    if (!wrap) return {{ cleared: false, reason: 'first_degree_toggle_missing' }};
    const box = wrap.querySelector('.check-box') || wrap;
    if (!String(box.className || '').includes('checked')) return {{ cleared: false, reason: 'already_unchecked' }};
    clickElement(box);
    await waitAfterOptionClick();
    return {{ cleared: !String(box.className || '').includes('checked'), checked: String(box.className || '').includes('checked') }};
  }};
  const applyFirstDegreeFilter = async () => {{
    const wrap = firstDegreeWrap();
    if (!wrap) return {{ applied: false, checked: false, reason: 'first_degree_toggle_missing' }};
    const box = wrap.querySelector('.check-box') || wrap;
    const readChecked = () => String(box.className || '').includes('checked');
    if (!readChecked()) {{
      clickElement(box);
      await waitAfterOptionClick();
    }}
    const checked = readChecked();
    return {{ applied: checked, checked, method: 'checkbox' }};
  }};
  const valueVerified = (key, value, result, echo) => {{
    if (!result?.applied) return false;
    if (isAgeFilterKey(key)) {{
      const combined = String(echo?.combinedText || '').toLowerCase().replace(/\\s+/g, '');
      const range = parseAgeRange(value);
      return Boolean(range && combined.includes(String(range.min)) && combined.includes(String(range.max)));
    }}
    const values = splitFilterValues(value);
    if (Array.isArray(result.selectedAfterClick) && valuesVerifiedBySelected(values, result.selectedAfterClick)) return true;
    if (Array.isArray(result.selectedBeforeConfirm) && valuesVerifiedBySelected(values, result.selectedBeforeConfirm)) return true;
    if (Array.isArray(result.selectedAfterConfirm) && valuesVerifiedBySelected(values, result.selectedAfterConfirm)) return true;
    return false;
  }};
  const applied = {{
    jobTitle: setInput(['职位', '岗位', '搜索牛人'], jobTitle),
    city: setInput(['城市', '地点', '期望城市'], city)
  }};
  const appliedFilters = [];
  const missingFilters = [];
  const specialFilters = {{}};
  const filterEntries = Object.entries(filters || {{}});
  const filterTasks = filterEntries.map(([key, value]) => ({{
    rawKey: key,
    rawValue: value,
    normalizedKey: canonicalFilterLabel(key),
    controlType: 'unknown',
    status: 'pending',
    evidence: [],
    similarGroups: [],
    similarOptions: []
  }}));
  if (filterEntries.length > 0) {{
    await openFilterPanel();
  }}
  const panelScanBefore = filterEntries.length > 0 ? scanPanelCapabilities() : {{ panelOpen: false, groups: [], pageTags: [] }};
  const clearedFilters = [];
  // 工作台没有传「专业」时，把 BOSS 页面上残留的专业筛选清掉；
  // 否则页面继续按上次的专业（如计算机类）过滤，属于「没选却生效」。
  if (!Object.prototype.hasOwnProperty.call(filters || {{}}, '专业')) {{
    if (!rootDocument.querySelector('.filter-panel')) await openFilterPanel();
    const cleared = await clearMajorFilter();
    clearedFilters.push({{ key: '专业', ...cleared }});
  }}
  for (const [key, value] of Object.entries(filters || {{}})) {{
    const task = filterTasks.find((item) => item.rawKey === key);
    if (isFirstDegreeKey(key)) continue;
    if (isAgeFilterKey(key)) {{
      const result = await applyAgeFilter(value);
      specialFilters[key] = result;
      if (task) {{
        task.controlType = result.method || 'slider';
        task.status = result.applied ? 'clicked' : 'missing';
        task.evidence = result.applied ? ['age_control_changed'] : [];
        const similar = similarPanelItems(key, value, panelScanBefore);
        task.similarGroups = similar.groups;
        task.similarOptions = similar.options;
      }}
      if (result.applied) {{
        appliedFilters.push(key);
      }} else {{
        missingFilters.push(key);
      }}
      continue;
    }}
    const values = splitFilterValues(value);
    if (key === '专业') await prepareMajorOptions(values);
    const filterItem = filterGroup(key);
    const strict = strictKeys.has(key);
    const confirms = (item, selected) => strict?selected.some(value=>sameOption(value,item)):valuesVerifiedBySelected([item], selected);
    const similar = similarPanelItems(key, value, panelScanBefore);
    const clickedValues = [];
    const missingValues = [];
    const selectedSnapshots = [];
    for (const item of values) {{
      const selectedBefore = selectedTextsInGroup(filterItem || (strict?null:rootDocument));
      const firstClick = confirms(item, selectedBefore)
        ? {{ clicked: true, selected: selectedBefore, alreadySelected: true }}
        : await clickOptionAndReadSelected(filterItem, item, strict);
      if (firstClick.clicked) {{
        let latestClick = firstClick;
        let retried = false;
        if (firstClick.alreadySelected) {{
          await waitAfterOptionClick();
        }}
        if (!strict && !firstClick.alreadySelected && !valuesVerifiedBySelected([item], firstClick.selected)) {{
          retried = true;
          latestClick = await clickOptionAndReadSelected(filterItem, item);
        }}
        clickedValues.push(item);
        selectedSnapshots.push({{
          value: item,
          selected: latestClick.selected,
          firstSelected: firstClick.selected,
          alreadySelected: Boolean(firstClick.alreadySelected),
          retried,
          vueForced: latestClick.vueForced || firstClick.vueForced || null,
          targetText: latestClick.targetText || firstClick.targetText || '',
          groupText: latestClick.groupText || firstClick.groupText || ''
        }});
      }} else {{
        missingValues.push(item);
        await waitAfterOptionClick();
      }}
      await waitAfterOptionClick();
    }}
    const selectedAfterClick = selectedTextsInGroup(filterItem || (strict?null:rootDocument));
    specialFilters[key] = {{
      applied: clickedValues.length > 0,
      method: 'panel_options',
      values,
      clickedValues,
      missingValues,
      selectedAfterClick,
      selectedSnapshots,
      scoped: Boolean(filterItem),
      groupText: filterItem ? text(filterItem).slice(0, 300) : '',
      similarGroups: similar.groups,
      similarOptions: similar.options
    }};
    if (task) {{
      task.controlType = 'options';
      task.status = clickedValues.length === values.length ? 'clicked' : (clickedValues.length > 0 ? 'partial' : 'missing');
      task.evidence = clickedValues.length > 0 ? ['option_clicked'] : [];
      task.similarGroups = similar.groups;
      task.similarOptions = similar.options;
      task.expectedValues = values;
      task.clickedValues = clickedValues;
      task.missingValues = missingValues;
      task.selectedAfterClick = selectedAfterClick;
      task.selectedSnapshots = selectedSnapshots;
    }}
    if (clickedValues.length > 0) {{
      appliedFilters.push(key);
    }} else {{
      missingFilters.push(key);
    }}
  }}
  const echoBeforeConfirm = captureFilterEcho();
  for (const [key] of Object.entries(filters || {{}})) {{
    const result = specialFilters[key];
    if (result?.method === 'panel_options') {{
      const filterItem = filterGroup(key);
      result.selectedBeforeConfirm = selectedTextsInGroup(filterItem || (strictKeys.has(key)?null:rootDocument));
    }}
  }}
  const strictReady = !strictRun || filterEntries.every(([key,value]) =>
    isFirstDegreeKey(key)?true:
    strictKeys.has(key)?splitFilterValues(value).every(item =>
      (specialFilters[key]?.selectedBeforeConfirm || []).some(selected=>sameOption(selected,item))):
      valueVerified(key, value, specialFilters[key], echoBeforeConfirm));
  const confirmButton = !strictRun && autoConfirm && filterEntries.length > 0 && appliedFilters.length > 0
    ? visibleNodes('button, a, .btn, span')
        .find((el) => /\u786e\u5b9a|\u786e\u8ba4|\u5b8c\u6210|\u7b5b\u9009/.test(text(el)))
    : null;
  if (confirmButton) {{
    clickElement(confirmButton);
    await delay(actionDelayMs || 1000);
  }}
  if (Object.prototype.hasOwnProperty.call(filters || {{}}, '只看第一学历')) {{
    const firstDegree = await applyFirstDegreeFilter();
    specialFilters['只看第一学历'] = firstDegree;
    (firstDegree.checked ? appliedFilters : missingFilters).push('只看第一学历');
  }} else {{
    // 未勾选时必须显式取消，否则 BOSS 会沿用上一次的勾选状态
    const cleared = await clearFirstDegreeFilter();
    if (cleared.cleared) specialFilters['只看第一学历'] = cleared;
  }}
  let exactConfirmed = false;
  if (autoConfirm && strictReady && rootDocument.querySelector('.filter-panel')) {{
    const exactConfirmButton = visibleNodes('.filter-panel button, .filter-panel a, .filter-panel .btn, .filter-panel span, .filter-panel div')
      .filter((el) => ['\u786e\u5b9a', '\u786e\u8ba4', '\u5b8c\u6210'].includes(text(el)))
      .sort((a, b) => {{
        const ar = a.getBoundingClientRect();
        const br = b.getBoundingClientRect();
        return (br.top - ar.top) || ((ar.width * ar.height) - (br.width * br.height));
      }})[0];
    if (exactConfirmButton) {{
      clickElement(exactConfirmButton);
      exactConfirmed = true;
      await delay(actionDelayMs || 1000);
    }}
  }}
  const confirmResult = !strictRun && autoConfirm && filterEntries.length > 0 && appliedFilters.length > 0
    ? await confirmFilterPanel()
    : {{ clicked: exactConfirmed || Boolean(confirmButton), reason: 'auto_confirm_disabled_or_no_filters' }};
  const echoAfterConfirm = captureFilterEcho();
  const panelScanAfter = scanPanelCapabilities();
  for (const [key] of Object.entries(filters || {{}})) {{
    const result = specialFilters[key];
    if (result?.method === 'panel_options') {{
      const filterItem = filterGroup(key);
      result.selectedAfterConfirm = selectedTextsInGroup(filterItem || (strictKeys.has(key)?null:rootDocument));
    }}
  }}
  const verification = {{}};
  const verifiedAppliedFilters = [];
  const unverifiedFilters = [];
  for (const [key, value] of Object.entries(filters || {{}})) {{
    const result = specialFilters[key];
    if (isFirstDegreeKey(key)) {{
      const checked = Boolean(result?.checked);
      const firstDegreeTask = filterTasks.find((item) => item.rawKey === key);
      if (firstDegreeTask) {{
        firstDegreeTask.controlType = 'checkbox';
        firstDegreeTask.status = checked ? 'verified' : 'missing';
        firstDegreeTask.verified = checked;
        firstDegreeTask.evidence = checked ? ['first_degree_checked'] : [];
      }}
      if (checked) verifiedAppliedFilters.push(key);
      verification[key] = {{
        applied: checked, verified: checked, expected: value, expectedValues: [value],
        verifiedValues: checked ? [value] : [], missingValues: checked ? [] : [value],
        actual: [], selectedAfterClick: [], selectedBeforeConfirm: [], selectedAfterConfirm: [],
        selectedSnapshots: [], evidence: checked ? ['first_degree_checked'] : [],
        similarGroups: [], controlType: 'checkbox'
      }};
      continue;
    }}
    const verifiedBeforeConfirm = valueVerified(key, value, result, echoBeforeConfirm);
    const verifiedAfterConfirm = valueVerified(key, value, result, echoAfterConfirm);
    const verified = strictRun
      ? (strictReady && (!autoConfirm || exactConfirmed && visibleNodes('.filter-panel').length === 0) &&
         (strictKeys.has(key) || verifiedBeforeConfirm || verifiedAfterConfirm))
      : verifiedBeforeConfirm || verifiedAfterConfirm;
    const expectedValues = splitFilterValues(value);
    const verifiedValues = isAgeFilterKey(key)
      ? (verified ? expectedValues : [])
      : Array.from(new Set([
          ...matchingValuesBySelected(expectedValues, result?.selectedAfterClick || []),
          ...matchingValuesBySelected(expectedValues, result?.selectedBeforeConfirm || []),
          ...matchingValuesBySelected(expectedValues, result?.selectedAfterConfirm || [])
        ]));
    const missingValues = expectedValues.filter((item) => !verifiedValues.includes(item));
    const task = filterTasks.find((item) => item.rawKey === key);
    const evidence = [];
    if (valuesVerifiedBySelected(splitFilterValues(value), result?.selectedAfterClick || [])) evidence.push('group_selected_after_click');
    if (valuesVerifiedBySelected(splitFilterValues(value), result?.selectedBeforeConfirm || [])) evidence.push('group_selected_before_confirm');
    if (valuesVerifiedBySelected(splitFilterValues(value), result?.selectedAfterConfirm || [])) evidence.push('group_selected_after_confirm');
    if (verifiedBeforeConfirm && isAgeFilterKey(key)) evidence.push('age_echo_before_confirm');
    if (verifiedAfterConfirm && isAgeFilterKey(key)) evidence.push('age_echo_after_confirm');
    if (verifiedValues.length > 0) verifiedAppliedFilters.push(key);
    if (task) {{
      task.status = verified ? 'verified' : (verifiedValues.length > 0 ? 'partial' : (result?.applied ? 'unverified' : 'missing'));
      task.evidence = [...new Set([...(task.evidence || []), ...evidence])];
      task.actual = result?.actual || result?.clickedValues || [];
      task.expectedValues = expectedValues;
      task.verifiedValues = verifiedValues;
      task.missingValues = missingValues;
      task.verified = verified;
    }}
    verification[key] = {{
      applied: Boolean(result?.applied),
      verified,
      expected: value,
      expectedValues,
      verifiedValues,
      missingValues,
      actual: result?.actual || result?.clickedValues || [],
      selectedAfterClick: result?.selectedAfterClick || [],
      selectedBeforeConfirm: result?.selectedBeforeConfirm || [],
      selectedAfterConfirm: result?.selectedAfterConfirm || [],
      selectedSnapshots: result?.selectedSnapshots || [],
      evidence,
      similarGroups: result?.similarGroups || [],
      similarOptions: result?.similarOptions || [],
      beforeConfirmText: echoBeforeConfirm.combinedText,
      afterConfirmText: echoAfterConfirm.combinedText
    }};
    if (!verified) unverifiedFilters.push(key);
  }}
  const shouldSearch = applied.jobTitle.applied || applied.city.applied || appliedFilters.length > 0;
  const searchButton = shouldSearch && filterEntries.length === 0
    ? visibleNodes('button, a, .btn')
        .find((el) => isVisible(el) && /\u641c\u7d22|\u786e\u5b9a|\u786e\u8ba4|\u7b5b\u9009|\u5b8c\u6210/.test(text(el)))
    : null;
  if (searchButton) clickElement(searchButton);
  await delay(actionDelayMs || 1000);
  return JSON.stringify({{
    searched: Boolean(searchButton),
    skippedSearch: !shouldSearch,
    jobTitle,
    city,
    filters,
    applied,
    specialFilters,
    filterTasks,
    panelScanBefore,
    panelScanAfter,
    clickedFilters: appliedFilters,
    appliedFilters: verifiedAppliedFilters,
    missingFilters,
    clearedFilters,
    verification,
    unverifiedFilters,
    needsConfirm: appliedFilters.length > 0,
    confirmed: Boolean(confirmResult.clicked),
    confirmResult,
    url: location.href,
    frameUrl: frame?.src || ''
  }});
}})()
""".strip()


# BOSS 已应用条件时会在入口追加计数，例如「筛选·4」。
_FILTER_LABEL_JS = r"/^筛选(?:\s*·\s*\d+)?$/"


def build_city_filter_expression(enabled: bool, verify_only: bool) -> str:
    from boss_agent.task_schema import LOCAL_CITY_FILTER

    return r"""
(async (wanted, verifyOnly, caption) => {
  const doc = document.querySelector('iframe[src*="/web/frame/recommend"]')?.contentDocument;
  const root = () => doc?.querySelector('.head-wrap .trade-entry-warp');
  const find = selector => root()?.querySelector(selector);
  const label = () => find('.check-area-bottom-left label.checkbox');
  const box = () => label()?.textContent.trim() === caption && label().querySelector('input[type=checkbox]');
  const visible = el => !!el?.getClientRects().length;
  const open = () => visible(label());
  const matches = () => box()?.checked === wanted && label().classList.contains('checked') === wanted;
  const wait = async test => {
    for (let i=0; i<40; i++) {
      if (test()) return true;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    return false;
  };
  const fail = {verified:false};
  // BOSS 折叠菜单后仍保留复选框，可直接读取，避免重复提交。
  if (!root()) return {verified: !!doc && !wanted};
  if (!box() || open()) return fail;
  if (matches() || verifyOnly) return {verified:matches()};
  const trigger = find('.trade-entry');
  if (!visible(trigger)) return fail;
  trigger.click();
  try {
    if (!await wait(open) || !box() || box().disabled) return fail;
    const confirm = find('.check-area-bottom-right button.confirm-btn');
    if (!visible(confirm) || confirm.textContent.trim() !== '确认') return fail;
    if (box().checked !== wanted) label().click();
    if (!await wait(matches) || confirm.disabled) return fail;
    confirm.click();
    return {verified:await wait(() => !open() && matches())};
  } finally {
    if (open()) find('.trade-entry')?.click();
  }
})(""" + json.dumps(enabled) + ", " + json.dumps(verify_only) + ", " + json.dumps(LOCAL_CITY_FILTER) + ")"


def build_recommend_filter_check_expression(reset: bool) -> str:
    return r"""
(async () => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame ? frame.contentDocument : document;
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const visible = el => el && el.getClientRects().length && doc.defaultView.getComputedStyle(el).visibility !== 'hidden';
  const one = (root, selector, label) => {
    const matches = [...root.querySelectorAll(selector)].filter(e => visible(e) && (!label || e.innerText.trim() === label));
    return matches.length === 1 ? matches[0] : null;
  };
  const toggle = () => one(doc, '.recommend-filter .filter-label-wrap');
  const panel = () => one(doc, '.recommend-filter .filter-panel');
  const wait = async test => {
    for (let i=0; i<25; i++) {
      await sleep(100);
      if (test()) return true;
    }
    return false;
  };
  const closed = () => toggle() && !toggle().classList.contains('expand') && !panel();
  const open = async () => {
    if (closed()) toggle().click();
    return wait(() => panel()?.querySelector('.filter-item') && toggle()?.classList.contains('expand'));
  };
  const read = () => {
    const selected = {}, seen = new Set();
    for (const group of panel().querySelectorAll('.filter-item')) {
      if (!visible(group)) continue;
      const lines = group.innerText.split(/\n/).map(s => s.trim()).filter(Boolean);
      const name = lines[0]?.replace(/\[单选\]$/, '');
      if (!name || seen.has(name)) return null;
      seen.add(name);
      if (name === '年龄') {
        const age = panel().parentElement.__vue__?.checkedFilters?.age;
        if (!Array.isArray(age) || age.length !== 2 || !age.every(Number.isFinite)) return null;
        if (age[0] !== 16 || age[1] !== 61) selected[name] = [age.join('-')];
        continue;
      }
      const active = [...group.querySelectorAll('.active,.selected,[aria-selected=true]')]
        .filter(e => visible(e) && !e.closest('.first-degree-wrap')).map(e => e.innerText.trim());
      if (!active.length || active.some(s => !s)) return null;
      if (active.length !== 1 || active[0] !== '不限') selected[name] = active.sort();
    }
    if (!['年龄','专业','院校','学历要求','经验要求','薪资待遇','求职状态'].every(k => seen.has(k))) return null;
    if (panel().querySelector('.first-degree-wrap .checked,.first-degree-wrap.checked')) selected['只看第一学历'] = ['是'];
    return selected;
  };
  const fail = {closed:false};
  if (!doc || !toggle() || !__FILTER_LABEL__.test(toggle().querySelector('.filter-label')?.innerText.trim())) return fail;
  let before;
  if (RESET) {
    if (!await open()) return fail;
    before = read();
    const clear = one(panel(), '.btns .btn', '清除');
    if (!clear) return fail;
    clear.click();
    if (!await wait(() => panel() && JSON.stringify(read()) === '{}')) return fail;
    const ok = one(panel(), '.btns .btn', '确定');
    if (!ok) return fail;
    ok.click();
    if (!await wait(closed)) return fail;
    await sleep(600);
  }
  if (!closed() || !await open()) return fail;
  await sleep(250);
  const selected = read();
  toggle().click();
  return {before, selected, closed:await wait(closed)};
})()
""".replace("RESET", json.dumps(reset)).replace("__FILTER_LABEL__", _FILTER_LABEL_JS).strip()


def build_recommend_filter_tags_expression() -> str:
    """识别推荐页上已生效的筛选标签。

    active=True 表示还有需要用户先重置的筛选（沿用原有行为）；
    major=True / blocking=False 表示只剩「专业」类标签，交给 clear_recommend_major_filter 精确清掉。
    """
    return """
(() => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const tags = [...doc.querySelectorAll('.filter-selected, .selected-filter, .condition-selected')]
    .filter(el => el.getClientRects().length && (el.innerText || '').trim());
  const labels = tags.map(el => (el.innerText || '').trim());
  const isMajorLabel = (label) => /^专业[:：]/.test(label)
    || (/专业/.test(label) && /类|专业|不限/.test(label));
  const major = labels.some(isMajorLabel);
  const blocking = labels.some(label => !isMajorLabel(label));
  return JSON.stringify({active: Boolean(blocking), major: Boolean(major), blocking: Boolean(blocking), labels});
})()
""".strip()


def build_clear_recommend_major_filter_expression() -> str:
    """清空 BOSS 推荐页残留的「专业」筛选（未在 filters 声明专业时调用）。

    注意：专业选择弹窗里不能把已选项删到 0（BOSS 至少保留 1 项），
    因此这里删到只剩 1 项就关闭弹窗，再点「不限」把剩下那一项取消掉。
    返回 {cleared: bool, selectedBefore: [...], remaining: [...], reason?}。
    """
    return """
(async () => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const rootDocument = frame?.contentDocument || document;
  const rootWindow = rootDocument.defaultView || window;
  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (el) => el ? (el.innerText || el.textContent || el.value || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = rootWindow.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const visibleNodes = (selector) => Array.from(rootDocument.querySelectorAll(selector)).filter(isVisible);
  const clickElement = (el) => {
    const rect = el.getBoundingClientRect();
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    for (const type of ['mouseover', 'mousemove', 'mousedown', 'mouseup', 'click']) {
      el.dispatchEvent(new rootWindow.MouseEvent(type, {
        bubbles: true, cancelable: true, view: rootWindow,
        clientX: x, clientY: y, button: 0, buttons: type === 'mousedown' ? 1 : 0
      }));
    }
    if (typeof el.click === 'function') el.click();
  };
  const filterRootVue = (start) => {
    let current = start;
    while (current) {
      if (current.__vue__?._data && Object.prototype.hasOwnProperty.call(current.__vue__._data, 'checkedFilters')) {
        return current.__vue__;
      }
      current = current.parentElement;
    }
    return visibleNodes('.filter-wrap, .filter-panel, .filters-wrap')
      .map((el) => el.__vue__)
      .find((vm) => vm?._data && Object.prototype.hasOwnProperty.call(vm._data, 'checkedFilters')) || null;
  };
  const selectedTextsInGroup = (scope) => {
    if (!scope) return [];
    const selectedSelectors = [
      '.selected', '.active', '.checked', '.is-selected', '.is-active',
      '[aria-selected="true"]', '[aria-checked="true"]', 'input:checked'
    ];
    return selectedSelectors
      .flatMap((selector) => Array.from(scope.querySelectorAll(selector)))
      .filter(isVisible)
      .map((node) => text(node.closest('label, li, button, a, .option, .default, .operate-btn') || node))
      .filter(Boolean)
      .filter((item, index, list) => list.indexOf(item) === index)
      .slice(0, 20);
  };
  const sameOption = (first, second) => first.replace(/\\s+/g, '') === second.replace(/\\s+/g, '');
  const findOption = (scope, value, exact = false) => {
    const selectors = '.option, .default, .operate-btn, button, a, span, label, li';
    const normalizedValue = String(value || '').trim().toLowerCase();
    const candidates = Array.from((scope || rootDocument).querySelectorAll(selectors))
      .filter(isVisible)
      .filter((el) => {
        const nodeText = text(el);
        const normalizedText = nodeText.toLowerCase();
        return exact ? sameOption(nodeText, value)
          : nodeText === value || nodeText.includes(value) || normalizedText === normalizedValue || normalizedText.includes(normalizedValue);
      })
      .sort((a, b) => {
        const textDelta = Number(text(a) !== value) - Number(text(b) !== value);
        if (textDelta) return textDelta;
        const rectA = a.getBoundingClientRect();
        const rectB = b.getBoundingClientRect();
        return (rectA.width * rectA.height) - (rectB.width * rectB.height);
      });
    return candidates[0] || null;
  };
  const strictMajorGroup = () => visibleNodes('.filter-panel .filter-item, .filter-panel .condition-item').find((el) => {
    const label = text(el.querySelector('.name, .filter-name, .label') || el.firstElementChild);
    return label.replace(/[\\s]/g, '').replace(/[\\[【（(]单选[\\]】）)]$/, '') === '专业';
  }) || null;
  const openFilterPanel = async () => {
    if (rootDocument.querySelector('.filter-panel')) return true;
    const trigger = visibleNodes('.recommend-filter, .filter-label-wrap, .filter-label, button, a, span, label, li, div')
      .filter((el) => text(el).includes('筛选'))
      .sort((a, b) => a.getBoundingClientRect().width - b.getBoundingClientRect().width)[0];
    if (!trigger) return false;
    clickElement(trigger);
    for (let attempt = 0; attempt < 12 && !rootDocument.querySelector('.filter-panel'); attempt += 1) {
      await delay(200);
    }
    return Boolean(rootDocument.querySelector('.filter-panel'));
  };
  const openMajorPopup = async (group) => {
    if (!group) return null;
    if (isVisible(group.querySelector('.options .option'))) return group;
    const opener = group.querySelector('.check-box.major .option') || group.querySelector('.check-box.major');
    if (!opener) return group;
    clickElement(opener);
    await delay(1000);
    return group;
  };
  const dialogVisible = () => visibleNodes('.filter-subject-dialog').find(
    (el) => !String(el.className || '').includes('subject-leave'));
  await openFilterPanel();
  const group = strictMajorGroup();
  if (!group) return JSON.stringify({ cleared: true, selectedBefore: [], remaining: [] });
  await openMajorPopup(group);
  const selectedBefore = selectedTextsInGroup(group);
  if (!selectedBefore.length) return JSON.stringify({ cleared: true, selectedBefore: [], remaining: [] });
  const trigger = group.querySelector('.operate-btn.major');
  if (!isVisible(trigger)) {
    return JSON.stringify({ cleared: false, selectedBefore, remaining: selectedBefore, reason: 'major_trigger_missing' });
  }
  trigger.click();
  let dialog = null;
  for (let attempt = 0; attempt < 16 && !dialog; attempt += 1) {
    await delay(200);
    dialog = dialogVisible();
  }
  if (!dialog) {
    return JSON.stringify({ cleared: false, selectedBefore, remaining: selectedBefore, reason: 'major_dialog_missing' });
  }
  const footerButton = (label) => Array.from(dialog.querySelectorAll('.major-footer-btns button'))
    .find((button) => text(button) === label && isVisible(button) && !button.disabled);
  const selected = () => Array.from(dialog.querySelectorAll('.major-select-item'));
  let saved = false;
  try {
    // BOSS 至少保留 1 项，删到只剩 1 项就够，剩下那项用「不限」取消
    for (let guard = 0; guard < 8; guard += 1) {
      const items = selected();
      if (items.length <= 1) break;
      const close = items[items.length - 1].querySelector('.iboss-close');
      if (!close) break;
      close.click();
      await delay(250);
      if (selected().length >= items.length) break;
    }
    if (selected().length <= 1) {
      footerButton('确定')?.click();
      for (let attempt = 0; attempt < 12 && dialogVisible(); attempt += 1) await delay(200);
      saved = !dialogVisible();
    }
  } finally {
    if (!saved && dialogVisible()) footerButton('取消')?.click();
    await openMajorPopup(group);
  }
  let remaining = selectedTextsInGroup(group);
  if (remaining.length >= 1) {
    const resetOption = findOption(group, '不限', true);
    if (resetOption) {
      clickElement(resetOption);
      await delay(1000);
    } else {
      const vm = group.__vue__ || filterRootVue(group);
      if (vm && typeof vm.reset === 'function') {
        try { vm.reset(); await delay(1000); } catch (error) {}
      }
    }
    remaining = selectedTextsInGroup(group);
  }
  // 关闭筛选面板，避免留着半开状态影响后续配置
  const panel = rootDocument.querySelector('.filter-panel');
  if (panel) {
    const vm = filterRootVue(panel);
    if (vm && typeof vm.cancel === 'function') {
      try { vm.cancel(); } catch (error) {}
    }
  }
  return JSON.stringify({
    cleared: remaining.length === 0,
    selectedBefore,
    remaining,
    ...(remaining.length ? { reason: 'major_still_selected' } : {})
  });
})()
""".strip()


def build_capture_recommend_candidates_expression(max_count: int) -> str:
    return f"""
(() => {{
  const text = (el) => el ? (el.innerText || '').trim() : '';
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  }};
  const firstLineMatching = (lines, patterns) => lines.find((line) => patterns.some((pattern) => pattern.test(line))) || '';
  {_recommend_card_identity_javascript()}
  const parseCard = (el, index) => {{
    const raw = text(el);
    const lines = raw.split('\\n').map((line) => line.trim()).filter(Boolean);
    const tags = Array.from(el.querySelectorAll('.tag, .label, .badge, [class*="tag"], [class*="label"]'))
      .map(text)
      .filter(Boolean)
      .slice(0, 12);
    const candidateName = text(el.querySelector('.name, .geek-name, [class*="name"]')) || lines[0] || '';
    return {{
      candidateName,
      expectedTitle: firstLineMatching(lines, [/期望/, /求职/, /岗位/, /运营/, /经理/, /专员/]),
      expectedCity: firstLineMatching(lines, [/深圳|广州|上海|北京|杭州|成都|东莞|佛山/]),
      experience: firstLineMatching(lines, [/经验|年/]),
      education: firstLineMatching(lines, [/本科|大专|硕士|研究生|博士|学历/]),
      tags,
      activeStatus: firstLineMatching(lines, [/在线|活跃|刚刚|今日|本周|近期/]),
      detailTextPreview: raw.slice(0, 500),
      cardIndex: index,
      candidateId: cardIdentity(el) || el.getAttribute('data-id') || ''
    }};
  }};
  const cards = Array.from(document.querySelectorAll('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li, [data-geekid], [data-geek-id], [data-id], .geek-card, .recommend-card, .candidate-card, .card'))
    .filter((el) => isVisible(el) && text(el).length > 20);
  const seen = new Set();
  const candidates = [];
  cards.forEach((card) => {{
    const item = parseCard(card, candidates.length);
    const key = item.candidateId + ':' + item.candidateName + ':' + item.detailTextPreview.slice(0, 30);
    if (!seen.has(key) && item.candidateName) {{
      seen.add(key);
      candidates.push(item);
    }}
  }});
  return JSON.stringify({{
    title: document.title,
    url: location.href,
    count: candidates.slice(0, {max_count}).length,
    candidates: candidates.slice(0, {max_count})
  }});
}})()
""".strip()


def _recommend_card_identity_javascript() -> str:
    return """
  const cardIdentity = (card) => {
    const nodes = [card, ...(card.querySelectorAll?.('[data-geekid], [data-geek-id]') || [])];
    const ids = new Set(nodes.flatMap(node => [
      node.getAttribute?.('data-geekid'), node.getAttribute?.('data-geek-id')
    ]).filter(Boolean));
    if (ids.size === 0) {
      const legacy = card.getAttribute?.('data-id') || '';
      if (legacy) return legacy;
    }
    if (ids.size === 1) return [...ids][0];
    if (ids.size > 1) return '';
    // BOSS 新版推荐页不再在卡片上输出 data-geekid，身份只在 Vue 组件状态里：
    // 卡片元素本身或其内部节点挂在 Vue 实例上，优先 encryptGeekId（与旧值格式一致），再退 geekId。
    const vues = [];
    const pushVue = (node) => {
      if (!node) return;
      if (node.__vue__) vues.push(node.__vue__);
    };
    pushVue(card);
    (card.querySelectorAll?.('.candidate-card-wrap, .card-inner, [class*="candidate-card"]') || []).forEach(pushVue);
    for (const vue of vues) {
      const info = vue.geekInfo || vue.geek?.geekInfo || vue.$props?.geekInfo || vue.$props?.geek;
      const id = info?.encryptGeekId || info?.geekId || info?.encryptId || '';
      if (id) return String(id);
    }
    // 再兜底：若卡片所在行（li / .recommend-card-list 子项）上有 Vue 实例
    const row = card.closest?.('.candidate-card-wrap, li, [class*="card"]');
    const rowVue = row?.__vue__;
    if (rowVue) {
      const info = rowVue.geekInfo || rowVue.geek?.geekInfo || rowVue.$props?.geekInfo || rowVue.$props?.geek;
      const id = info?.encryptGeekId || info?.geekId || info?.encryptId || '';
      if (id) return String(id);
    }
    return '';
  };
""".strip()


def _recommend_main_card_filter_javascript() -> str:
    """统一过滤推荐页中的非候选人卡片（热搜牛人引导、曝光升级广告、为你推荐相似牛人）。"""
    return r"""
  const nonCandidateCardSelectors = ['.anonymous-geek-guide-card', '.quick-top-item'];
  const isNonCandidateCard = (el, item) => nonCandidateCardSelectors.some((sel) => {
    const cls = sel.slice(1);
    return Boolean(el.classList?.contains(cls) || el.closest?.(sel) || (item || el).querySelector?.(sel));
  });
  const cardItemOf = (el) => el?.matches?.('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li')
    ? el
    : (el?.closest?.('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li') || null);
  const isSimilarRecommendItem = (el) => {
    const item = cardItemOf(el);
    if (!item) return false;
    const titleText = text(item.querySelector?.('div.title, .title'));
    const raw = text(item);
    const hasSimilarTitle = (titleText.includes('\u4e3a\u4f60\u63a8\u8350') && titleText.includes('\u76f8\u4f3c'))
      || (raw.includes('\u4e3a\u4f60\u63a8\u8350') && raw.includes('\u76f8\u4f3c'));
    return hasSimilarTitle && (item.querySelectorAll?.('div.geek-card, .geek-card') || []).length > 0;
  };
  const isMainCandidateCard = (el) => {
    const raw = text(el);
    if (raw.length <= 20) return false;
    const item = cardItemOf(el);
    if (isNonCandidateCard(el, item)) return false;
    if (isSimilarRecommendItem(el)) return false;
    const titleText = text((item || el).querySelector?.('div.title, .title'));
    return !(titleText.includes('\u4e3a\u4f60\u63a8\u8350') && titleText.includes('\u76f8\u4f3c'));
  };
  // 新版推荐页同一个候选人会命中两个嵌套节点（外层 li.card-item + 内层 .candidate-card-wrap），
  // 基于 ID 去重后读取卡片不受影响，但点开卡片 / 打招呼要求「唯一匹配」，必须只保留一个节点。
  // 规则：优先保留外层 li.card-item；若被保留的节点里又包含另一个候选节点，只保留外层。
  const dedupeCandidateCards = (el) => {{
    const nodes = el.filter((node) => node && isVisible(node) && isMainCandidateCard(node));
    const outer = nodes.filter((node) => !nodes.some((other) => other !== node && other.contains?.(node)));
    return outer.length ? outer : nodes;
  }};
""".strip()


def _recommend_detail_binding_javascript() -> str:
    return r"""
  const detailVisible = el => Boolean(el?.getClientRects().length
    && el.ownerDocument.defaultView.getComputedStyle(el).display !== 'none'
    && el.ownerDocument.defaultView.getComputedStyle(el).visibility !== 'hidden');
  const detailRoots = () => {
    const roots = [...doc.querySelectorAll(
      '.resume-common-dialog, .search-resume, .new-resume-online-main-ui, .lib-standard-resume, .resume-layout-wrap, .resume-detail-wrap, .lib-resume-recommend'
    )].filter(detailVisible);
    // 仅识别有简历专属内容的弹窗，普通提示框不能作为身份凭据。
    for (const frame of doc.querySelectorAll('iframe[src*="/web/frame/c-resume"]')) {
      if (!detailVisible(frame) || roots.some(root => root.contains(frame))) continue;
      const modal = frame.closest('.dialog-wrap.active, .boss-popup__wrapper');
      if (modal && detailVisible(modal)) roots.push(modal);
    }
    return roots;
  };
  const uniqueDetailRoot = () => {
    const roots = detailRoots();
    return roots.find(el => roots.every(other => el === other || el.contains(other))) || null;
  };
""".strip()


def build_capture_recommend_candidates_expression_v2(max_count: int, *, minimize: bool = False) -> str:
    return f"""
(() => {{
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame && frame.contentDocument ? frame.contentDocument : document;
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = (doc.defaultView || window).getComputedStyle(el);
    const viewportHeight = (doc.defaultView || window).innerHeight || document.documentElement.clientHeight || 0;
    const viewportWidth = (doc.defaultView || window).innerWidth || document.documentElement.clientWidth || 0;
    return rect.width > 0
      && rect.height > 0
      && rect.bottom >= -200
      && rect.top <= viewportHeight + 2000
      && rect.right >= 0
      && rect.left <= viewportWidth
      && style.display !== 'none'
      && style.visibility !== 'hidden';
  }};
  const firstLineMatching = (lines, patterns) => lines.find((line) => patterns.some((pattern) => pattern.test(line))) || '';
  const minimized = {json.dumps(minimize)};
  {_recommend_card_identity_javascript()}
  // 识别 BOSS 推荐卡片原生已查看状态（优先 DOM .has-viewed，兜底读取卡片 Vue 组件状态）
  const cardViewed = (el) => {{
    if (el.classList?.contains('has-viewed') || el.querySelector?.('.has-viewed')) return true;
    const wrap = el.matches?.('.candidate-card-wrap') ? el : el.querySelector?.('.candidate-card-wrap');
    const inner = el.matches?.('.card-inner') ? el : el.querySelector?.('.card-inner');
    const vue = wrap?.__vue__ || inner?.__vue__ || el.__vue__;
    return Boolean(vue?.hasViewed || vue?.geekInfo?.viewed);
  }};
  const parseCard = (el, index) => {{
    if (minimized) {{
      const item = {{
        candidateId: cardIdentity(el),
        candidateName: text(el.querySelector('.name, .geek-name'))
      }};
      if (cardViewed(el)) item.viewed = true;
      return item;
    }}
    const raw = text(el);
    const lines = raw.split('\\n').map((line) => line.trim()).filter(Boolean);
    const tags = Array.from(el.querySelectorAll('.tag, .label, .badge, [class*="tag"], [class*="label"]'))
      .map(text)
      .filter(Boolean)
      .slice(0, 12);
    const salary = firstLineMatching(lines, [/\\d+\\s*-\\s*\\d+\\s*[kK]/, /面议/]);
    const candidateName = text(el.querySelector('.name, .geek-name, [class*="name"]'))
      || (salary && lines[1])
      || lines.find((line, idx) => idx > 0 && line.length <= 12 && !/\\d+\\s*-\\s*\\d+\\s*[kK]/.test(line))
      || lines[0]
      || '';
    return {{
      candidateName,
      salary,
      expectedTitle: firstLineMatching(lines, [/期望/, /求职/, /岗位/, /职位/, /运营/, /经理/, /专员/]),
      expectedCity: firstLineMatching(lines, [/深圳|广州|上海|北京|杭州|成都|东莞|佛山/]),
      experience: firstLineMatching(lines, [/经验|\\d+年/]),
      education: firstLineMatching(lines, [/本科|大专|硕士|研究生|博士|高中|中专|学历/]),
      age: firstLineMatching(lines, [/\\d+\\s*岁/]),
      tags,
      activeStatus: firstLineMatching(lines, [/在线|活跃|刚刚|今日|本周|近期/]),
      detailTextPreview: raw.slice(0, 800),
      cardIndex: index,
      candidateId: cardIdentity(el) || el.getAttribute('data-id') || '',
      viewed: cardViewed(el)
    }};
  }};
  {_recommend_main_card_filter_javascript()}
  const primaryCards = dedupeCandidateCards(Array.from(doc.querySelectorAll('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li')));
  const cards = (primaryCards.length ? primaryCards : dedupeCandidateCards(Array.from(doc.querySelectorAll('[data-geekid], [data-geek-id], .geek-card, .recommend-card, .candidate-card'))))
    .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
  const seen = new Set();
  const candidates = [];
  let skippedWithoutIdentity = 0;
  cards.forEach((card) => {{
    const item = parseCard(card, candidates.length);
    if (minimized) {{
      if (!item.candidateId) {{
        skippedWithoutIdentity += 1;
        return;
      }}
      if (seen.has(item.candidateId)) return;
      seen.add(item.candidateId);
      candidates.push(item);
      return;
    }}
    const key = item.candidateId + ':' + item.candidateName + ':' + (item.detailTextPreview || '').slice(0, 60);
    if (!seen.has(key) && item.candidateName) {{
      seen.add(key);
      candidates.push(item);
    }}
  }});
  return JSON.stringify({{
    title: document.title,
    url: location.href,
    frameUrl: frame?.src || '',
    count: candidates.slice(0, {max_count}).length,
    candidates: candidates.slice(0, {max_count}),
    skippedWithoutIdentity,
    identityUnavailable: minimized && cards.length > 0 && candidates.length === 0
  }});
}})()
""".strip()


def build_capture_recommend_resume_cards_expression(max_scrolls: int) -> str:
    return f"""
(async () => {{
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame && frame.contentDocument ? frame.contentDocument : document;
  const scroller = doc.scrollingElement || doc.body;
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const hasSalaryLine = (line) => /(?:\\d+-\\d+K|面议)/.test(line || '');
  const looksLikeSectionTitle = (line) => /为你推荐|当前职位|牛人/.test(line || '');
  const degreeLine = (lines) => lines.find((line) =>
    line.includes('岁') && ['本科', '大专', '硕士', '博士', '研究生'].some((degree) => line.includes(degree))
  ) || '';
  const parseCard = (el, index) => {{
    const raw = text(el);
    const lines = raw.split('\\n').map((line) => line.trim()).filter(Boolean);
    let name = lines.find((line, idx) => idx > 0 && hasSalaryLine(lines[idx - 1]) && !looksLikeSectionTitle(line)) || lines[0] || '';
    return {{
      index,
      name,
      summary: degreeLine(lines),
      rawText: raw,
    }};
  }};
  const seen = new Map();
  function collect() {{
    const cards = Array.from(doc.querySelectorAll('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li'));
    cards.forEach((card, index) => {{
      const item = parseCard(card, index);
      if (!item.rawText || item.rawText.length < 20) return;
      if (item.name.includes('当前职位')) return;
      const key = [item.name, item.summary, item.rawText.slice(0, 120)].join('::');
      if (!seen.has(key)) seen.set(key, item);
    }});
  }}

  scroller.scrollTo(0, 0);
  await sleep(500);
  const scrollStates = [];
  for (let step = 0; step < {max_scrolls}; step += 1) {{
    collect();
    scrollStates.push({{
      scrollTop: scroller.scrollTop,
      scrollHeight: scroller.scrollHeight,
      clientHeight: scroller.clientHeight,
    }});
    if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 5) break;
    scroller.scrollTo(0, Math.min(scroller.scrollTop + Math.floor(scroller.clientHeight * 0.85), scroller.scrollHeight));
    await sleep(700);
  }}
  collect();
  return JSON.stringify({{
    title: document.title,
    url: location.href,
    frameUrl: frame?.src || '',
    count: seen.size,
    cards: Array.from(seen.values()),
    scrollStates,
  }});
}})()
""".strip()


def build_capture_candidate_resume_expression() -> str:
    return """
(() => {
  const text = (el) => el ? (el.innerText || '').trim() : '';
  const allText = document.body ? (document.body.innerText || '').trim() : '';
  const lines = allText.split('\\n').map((line) => line.trim()).filter(Boolean);
  const firstLineMatching = (patterns) => lines.find((line) => patterns.some((pattern) => pattern.test(line))) || '';
  const collect = (patterns) => lines.filter((line) => patterns.some((pattern) => pattern.test(line))).slice(0, 8);
  const name = text(document.querySelector('.name, .geek-name, .resume-name, [class*="name"]')) || lines[0] || '';
  const tags = Array.from(document.querySelectorAll('.tag, .label, .badge, [class*="tag"], [class*="label"]'))
    .map(text)
    .filter(Boolean)
    .slice(0, 20);
  return JSON.stringify({
    name,
    candidateName: name,
    expectedTitle: firstLineMatching([/期望.*(职位|岗位|工作)/, /求职意向/, /运营/, /经理/, /专员/]),
    expectedCity: firstLineMatching([/期望.*城市/, /深圳|广州|上海|北京|杭州|成都|东莞|佛山/]),
    yearsOfExperience: firstLineMatching([/经验/, /\\d+年/]),
    education: firstLineMatching([/本科|大专|硕士|研究生|博士|学历/]),
    currentTitle: firstLineMatching([/当前职位|现任|目前|在职/]),
    skills: tags,
    workHighlights: collect([/天猫|淘宝|京东|抖音|小红书|美妆|个护|分销|渠道|GMV|gmv|销售额|增长|团队|管理|投放|推广/]),
    rawTextPreview: allText.slice(0, 2000),
    sourceUrl: location.href
  });
})()
""".strip()


def build_capture_recommend_detail_resume_expression() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const recommendFrame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const rootDocument = recommendFrame?.contentDocument || document;
  const overlay = Array.from(rootDocument.querySelectorAll(
    '.resume-common-dialog, .dialog-resume-full, .search-resume, [class*="resume"][class*="dialog"], [class*="resume"][class*="detail"]'
  )).filter(isVisible).sort((a, b) => text(b).length - text(a).length)[0];
  const root = overlay || rootDocument.body || document.body;
  const allText = root ? text(root) : '';
  const lines = allText.split('\n').map((line) => line.trim()).filter(Boolean);
  const firstLineMatching = (patterns) => lines.find((line) => patterns.some((pattern) => pattern.test(line))) || '';
  const collect = (patterns) => lines.filter((line) => patterns.some((pattern) => pattern.test(line))).slice(0, 8);
  const name = text(root.querySelector?.('.name, .geek-name, .resume-name, [class*="name"]')) || lines[0] || '';
  const tags = Array.from(root.querySelectorAll?.('.tag, .label, .badge, [class*="tag"], [class*="label"]') || [])
    .map(text)
    .filter(Boolean)
    .slice(0, 20);
  return JSON.stringify({
    name,
    candidateName: name,
    expectedTitle: firstLineMatching([/期望.*(职位|岗位|工作)/, /求职意向/, /运营/, /经理/, /专员/]),
    expectedCity: firstLineMatching([/期望.*城市/, /深圳|广州|上海|北京|杭州|成都|东莞|佛山/]),
    yearsOfExperience: firstLineMatching([/经验/, /\d+年/]),
    education: firstLineMatching([/本科|大专|硕士|研究生|博士|学历/]),
    currentTitle: firstLineMatching([/当前职位|现任|目前|在职/]),
    skills: tags,
    workHighlights: collect([/天猫|淘宝|京东|抖音|小红书|美妆|个护|分销|渠道|GMV|gmv|销售额|增长|团队|管理|投放|推广/]),
    rawTextPreview: allText.slice(0, 6000),
    sourceUrl: rootDocument.location?.href || location.href,
    detailOpen: Boolean(overlay)
  });
})()
""".strip()


def build_advance_recommend_viewport_expression(*, to_top: bool = False) -> str:
    expression = r"""
(() => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const hasChallenge = /验证码|安全验证|访问异常|访问过于频繁/.test((doc.body?.innerText || '').slice(0, 600));
  if (hasChallenge) return JSON.stringify({advanced: false, reason: 'page_challenge_detected'});
  const card = [...doc.querySelectorAll('li.card-item[data-geekid], li.card-item[data-geek-id], .candidate-card-wrap[data-geekid], .candidate-card-wrap[data-geek-id], .card-inner[data-geekid], .card-inner[data-geek-id], [data-geekid], [data-geek-id]')]
    .find(el => el.getClientRects().length);
  const toTop = __to_top__;
  let scroller = card?.parentElement;
  let candidateContainer = null;
  // 标准模式下 body 的 scrollTop 赋值无效，向上遍历时跳过 body/html，交由 doc.scrollingElement 统一处理
  while (scroller && scroller !== doc.body && scroller !== doc.documentElement) {
    const overflowY = doc.defaultView.getComputedStyle(scroller).overflowY;
    if (/auto|scroll|overlay/.test(overflowY)) {
      if (scroller.scrollHeight > scroller.clientHeight) break;
      if (!candidateContainer && scroller.clientHeight > 0) candidateContainer = scroller;
    }
    scroller = scroller.parentElement;
  }
  if ((!scroller || scroller === doc.body || scroller === doc.documentElement)
      && card && doc.scrollingElement?.contains(card)
      && doc.scrollingElement.scrollHeight > doc.scrollingElement.clientHeight) {
    scroller = doc.scrollingElement;
  } else if (scroller === doc.body || scroller === doc.documentElement) {
    scroller = null;
  }
  if (!scroller) {
    // 列表已有卡片但总高度不足一屏时，回顶视为已就位，向下翻页判为已见底而非容器校验失败
    const fallback = candidateContainer || (
      card && doc.scrollingElement?.contains(card) && doc.scrollingElement.clientHeight > 0
        ? doc.scrollingElement : null
    );
    if (fallback) {
      if (toTop && (fallback.scrollTop || 0) === 0) return JSON.stringify({advanced: true, reason: ''});
      if (!toTop) return JSON.stringify({advanced: false, reason: 'end_of_list'});
    }
    return JSON.stringify({advanced: false, reason: 'scroll_container_unverified'});
  }
  const before = scroller.scrollTop;
  scroller.scrollTop = toTop ? 0 : before + Math.max(1, Math.floor(scroller.clientHeight * 0.8));
  const advanced = toTop ? scroller.scrollTop === 0 : scroller.scrollTop > before;
  return JSON.stringify({advanced, reason: advanced ? '' : 'end_of_list'});
})()
""".strip()
    return expression.replace("__to_top__", json.dumps(to_top))


def build_locate_recommend_candidate_expression(
    escaped_candidate_id: str,
    card_index: int = 0,
    *,
    strict_identity: bool = False,
) -> str:
    """定位推荐牛人卡片的安全点击坐标（避开打招呼按钮），不直接触发 DOM .click()。"""
    # 返回异步定位脚本，完成平滑滚动、视口与遮挡校验及安全坐标计算
    return f"""
(async () => {{
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame && frame.contentDocument ? frame.contentDocument : document;
  const win = doc.defaultView || window;
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = win.getComputedStyle(el);
    const viewportHeight = win.innerHeight || doc.documentElement.clientHeight || 0;
    const viewportWidth = win.innerWidth || doc.documentElement.clientWidth || 0;
    return rect.width > 0
      && rect.height > 0
      && rect.bottom >= -200
      && rect.top <= viewportHeight + 2000
      && rect.right >= 0
      && rect.left <= viewportWidth
      && style.display !== 'none'
      && style.visibility !== 'hidden';
  }};
  {_recommend_main_card_filter_javascript()}
  const primaryCards = dedupeCandidateCards(Array.from(doc.querySelectorAll('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li')));
  const cards = (primaryCards.length ? primaryCards : dedupeCandidateCards(Array.from(doc.querySelectorAll('[data-geekid], [data-geek-id], .geek-card, .recommend-card, .candidate-card'))))
    .sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
  const strict = {json.dumps(strict_identity)};
  {_recommend_card_identity_javascript()}
  {_recommend_detail_binding_javascript()}
  if (strict && detailRoots().length) {{
    return JSON.stringify({{located: false, opened: false, reason: 'prior_detail_not_closed'}});
  }}
  const matches = cards.filter((el) => {{
    const id = cardIdentity(el) || (!strict && el.getAttribute('data-id')) || '';
    return {escaped_candidate_id} && id === {escaped_candidate_id};
  }});
  // 防御：即使调用方传入的 cards 里仍有嵌套重复（例如同一 ID 同时出现在 li.card-item 和 .candidate-card-wrap），
  // 也只保留最外层那个节点，避免 strict 模式因为 matches.length === 2 而永远 not_found。
  // 去重后 strict 仍要求「刚好 1 个」：matches.length === 1 的语义不变，只是先去掉了嵌套重复
  const uniqueMatches = matches.filter((el) => !matches.some((other) => other !== el && other.contains?.(el)));
  const target = strict ? (uniqueMatches.length === 1 ? uniqueMatches[0] : null) : (uniqueMatches[0] || cards[{int(card_index)}]);
  if (!target) {{
    return JSON.stringify({{located: false, opened: false, reason: 'not_found', cardIndex: {int(card_index)}}});
  }}
  const viewWidth = win.innerWidth || doc.documentElement?.clientWidth || 0;
  const viewHeight = win.innerHeight || doc.documentElement?.clientHeight || 0;
  const inViewport = (r) => r.width > 0 && r.height > 0
    && r.top >= 4 && r.left >= 4
    && (!viewHeight || r.bottom <= viewHeight - 4)
    && (!viewWidth || r.right <= viewWidth - 4);
  if (!inViewport(target.getBoundingClientRect()) && typeof target.scrollIntoView === 'function') {{
    target.scrollIntoView({{ behavior: 'smooth', block: 'center', inline: 'nearest' }});
    // 轮询等待平滑滚动停止且目标进入视口，避免固定 280ms 过早判越界或遮挡
    let prevTop = null;
    let stableTicks = 0;
    for (let tick = 0; tick < 12; tick += 1) {{
      await sleep(100);
      const rect = target.getBoundingClientRect();
      const curTop = Math.round(rect.top);
      if (prevTop !== null && Math.abs(curTop - prevTop) <= 1 && inViewport(rect)) {{
        stableTicks += 1;
        if (stableTicks >= 2) break;
      }} else {{
        stableTicks = 0;
      }}
      prevTop = curTop;
    }}
  }}
  // 后台标签页或窗口缩放可能中断平滑滚动。仅纠正同一张卡片，不复用滚动前坐标。
  const needsCenter = r => r.top < 60 || (viewHeight && r.bottom > viewHeight - 4);
  if (needsCenter(target.getBoundingClientRect()) && target.scrollIntoView) {{
    target.scrollIntoView({{behavior:'instant', block:'center', inline:'nearest'}});
    let last = target.getBoundingClientRect();
    for (let n = 0; n < 6; n++) {{
      await sleep(80);
      const now = target.getBoundingClientRect();
      if (Math.abs(now.top - last.top) < 1 && Math.abs(now.left - last.left) < 1) break;
      last = now;
    }}
  }}
  const actualId = cardIdentity(target) || (!strict && target.getAttribute('data-id')) || '';
  if (strict && (!target.isConnected || actualId !== {escaped_candidate_id})) {{
    return JSON.stringify({{located: false, opened: false, reason: 'candidate_card_changed'}});
  }}
  const clickable = target.querySelector('.name, .geek-name, .info-primary, .geek-info, .card-inner, [class*="content"]') || target;
  const clickRect = clickable.getBoundingClientRect();
  const cardRect = target.getBoundingClientRect();
  const box = (clickRect.width > 8 && clickRect.height > 8) ? clickRect : cardRect;
  const actionButtons = Array.from(target.querySelectorAll('button.btn-greet, .btn-greet, button, [role="button"]'))
    .filter(isVisible);
  const overlapsAction = (px, py) => actionButtons.some((btn) => {{
    const br = btn.getBoundingClientRect();
    return px >= br.left - 6 && px <= br.right + 6 && py >= br.top - 6 && py <= br.bottom + 6;
  }});
  let safeWidth = Math.min(box.width * 0.45, Math.max(24, box.width - 24));
  let safeHeight = Math.min(box.height * 0.45, Math.max(16, box.height - 16));
  let localX = box.left + Math.min(Math.max(20, box.width * 0.3), box.width - 12);
  let localY = box.top + box.height * 0.5;
  if (overlapsAction(localX, localY)) {{
    localX = cardRect.left + Math.min(Math.max(20, cardRect.width * 0.22), cardRect.width - 12);
    localY = cardRect.top + Math.min(Math.max(18, cardRect.height * 0.35), cardRect.height - 12);
    safeWidth = Math.min(40, cardRect.width * 0.2);
    safeHeight = Math.min(24, cardRect.height * 0.25);
  }}
  if (localX < 4 || localY < 4 || (viewWidth && localX > viewWidth - 4) || (viewHeight && localY > viewHeight - 4)) {{
    return JSON.stringify({{located: false, opened: false, reason: 'card_out_of_viewport'}});
  }}
  if (overlapsAction(localX, localY)) {{
    return JSON.stringify({{located: false, opened: false, reason: 'card_click_point_overlaps_action'}});
  }}
  if (typeof doc.elementFromPoint === 'function') {{
    let hit = doc.elementFromPoint(localX, localY);
    // 只收起实际挡住卡片的推荐筛选面板，不操作“应用”或“重置”。
    const panel = hit?.closest?.('.filter-panel');
    const toggle = panel?.closest?.('.recommend-filter')?.querySelector('.filter-label-wrap.expand');
    if (toggle && isVisible(toggle) && {_FILTER_LABEL_JS}.test(text(toggle.querySelector('.filter-label')))) {{
      toggle.click();
      for (let tick = 0; tick < 10; tick++) {{
        await sleep(80);
        hit = doc.elementFromPoint(localX, localY);
        if (!panel.contains(hit) && !toggle.classList.contains('expand')) break;
      }}
      if (!target.isConnected || (strict && cardIdentity(target) !== actualId)) {{
        return JSON.stringify({{located: false, opened: false, reason: 'candidate_card_changed'}});
      }}
      const current = target.getBoundingClientRect();
      if (toggle.classList.contains('expand') || ['left','top','width','height'].some(k => Math.abs(current[k] - cardRect[k]) > 1)
          || overlapsAction(localX, localY)) {{
        return JSON.stringify({{located: false, opened: false, reason: 'card_occluded'}});
      }}
    }}
    const inTarget = Boolean(hit && (hit === target || target.contains?.(hit)));
    const hitAction = Boolean(hit && hit.closest?.('button.btn-greet, .btn-greet, button, [role="button"]'));
    if (!inTarget || hitAction) {{
      return JSON.stringify({{located: false, opened: false, reason: 'card_occluded'}});
    }}
  }}
  const frameRect = frame ? frame.getBoundingClientRect() : {{ left: 0, top: 0 }};
  if (frame && document.elementFromPoint(frameRect.left + localX, frameRect.top + localY) !== frame) {{
    return JSON.stringify({{located:false, opened:false, reason:'frame_occluded'}});
  }}
  safeWidth = Math.min(safeWidth, 4);
  safeHeight = Math.min(safeHeight, 4);
  return JSON.stringify({{
    located: true,
    candidateId: actualId,
    cardIndex: cards.indexOf(target),
    point: {{
      x: frameRect.left + localX,
      y: frameRect.top + localY,
      left: frameRect.left + localX - safeWidth / 2,
      top: frameRect.top + localY - safeHeight / 2,
      width: safeWidth,
      height: safeHeight
    }}
  }});
}})()
""".strip()


def build_bind_recommend_detail_expression(escaped_candidate_id: str, binding_token: str) -> str:
    """在拟人鼠标点击打开简历弹窗后，建立卡片与详情容器的防串人事务绑定。"""
    # 返回同步绑定脚本，挂载 MutationObserver 与 click 失效监听
    return f"""
(() => {{
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame && frame.contentDocument ? frame.contentDocument : document;
  {_recommend_card_identity_javascript()}
  {_recommend_detail_binding_javascript()}
  const root = uniqueDetailRoot();
  if (!root) {{
    const count = detailRoots().length;
    return JSON.stringify({{bound:false, detailOpen:count > 0,
      reason:count ? 'detail_container_ambiguous' : 'detail_not_open'}});
  }}
  const candidates = Array.from(doc.querySelectorAll(
    'li.card-item, .candidate-card-wrap, ul.recommend-card-list > li, [data-geekid], [data-geek-id], .geek-card, .recommend-card, .candidate-card'))
    .filter((el) => el.isConnected && !root.contains(el) && cardIdentity(el) === {escaped_candidate_id});
  const outer = candidates.filter(el => !candidates.some(other => other !== el && other.contains(el)));
  if (outer.length > 1) return JSON.stringify({{bound:false, detailOpen:true, reason:'candidate_card_ambiguous'}});
  const card = outer[0];
  if (!card) return JSON.stringify({{bound: false, detailOpen: true, reason: 'candidate_card_missing'}});
  const key = Symbol.for('boss-agent.recommend-detail');
  doc[key]?.dispose?.();
  const binding = {{
    candidateId: {escaped_candidate_id},
    card,
    root,
    token: {json.dumps(binding_token)},
    invalidated: false
  }};
  const invalidate = (event) => {{
    const el = event.target?.closest?.('li.card-item, .candidate-card-wrap, .close-btn, .boss-popup__close');
    if (el) binding.invalidated = true;
  }};
  const observer = new MutationObserver(() => {{
    if (!root.isConnected || uniqueDetailRoot() !== root) binding.invalidated = true;
  }});
  observer.observe(doc.body, {{ childList: true, subtree: true }});
  doc.addEventListener('click', invalidate, true);
  binding.dispose = () => {{ observer.disconnect(); doc.removeEventListener('click', invalidate, true); }};
  doc[key] = binding;
  return JSON.stringify({{bound: true, detailOpen: true, bindingToken: binding.token}});
}})()
""".strip()


def build_inspect_recommend_canvas_viewport_expression() -> str:
    """只读检测简历 Canvas 在视口内的可见裁剪框与滚动容器状态，不写 scrollTop、不调用 toDataURL。"""
    # 返回只读视口与滚动状态探测脚本，供 CDP 真实滚轮与区域截图配合使用
    return r"""
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = Array.from(document.querySelectorAll('iframe[src*="/web/frame/recommend"]')).find(isVisible);
  const doc = frame?.contentDocument || document;
  const resumeFrame = Array.from(doc.querySelectorAll('iframe[src*="/web/frame/c-resume"]')).find(isVisible);
  const resumeDoc = resumeFrame?.contentDocument || null;
  const canvas = resumeDoc?.querySelector('canvas#resume') || resumeDoc?.querySelector('canvas')
    || Array.from(doc.querySelectorAll('canvas')).find(isVisible) || null;
  if (!canvas) {
    return JSON.stringify({
      found: false,
      reason: 'canvas_not_found',
      frameFound: Boolean(resumeFrame),
      frameSrc: resumeFrame?.getAttribute('src') || ''
    });
  }
  const scrollableScore = (el) => el ? Math.max(0, (el.scrollHeight || 0) - (el.clientHeight || 0)) : -1;
  const isScrollable = (el) => {
    if (!el || scrollableScore(el) <= 40) return false;
    const ownerDoc = el.ownerDocument;
    if (el === ownerDoc?.scrollingElement || el === ownerDoc?.documentElement || el === ownerDoc?.body) {
      return true;
    }
    const overflowY = ownerDoc?.defaultView?.getComputedStyle(el)?.overflowY || '';
    return overflowY === 'auto' || overflowY === 'scroll' || overflowY === 'overlay';
  };
  const collectScrollableAncestors = (startNode) => {
    const found = [];
    let cur = startNode?.parentElement || null;
    while (cur) {
      if (isVisible(cur) && isScrollable(cur)) {
        found.push(cur);
      }
      cur = cur.parentElement;
    }
    return found;
  };
  const parentScrollCandidates = collectScrollableAncestors(resumeFrame || canvas);
  const parentScrollContainer = parentScrollCandidates[0] || null;
  const resumeScrollCandidates = resumeDoc
    ? [
        ...collectScrollableAncestors(canvas),
        resumeDoc.scrollingElement,
        resumeDoc.documentElement,
        resumeDoc.body
      ].filter((el, idx, arr) => Boolean(el) && arr.indexOf(el) === idx && isScrollable(el))
    : [];
  const resumeScrollContainer = resumeScrollCandidates[0] || null;
  const scrollContainer = scrollableScore(parentScrollContainer) >= scrollableScore(resumeScrollContainer)
    ? parentScrollContainer
    : resumeScrollContainer;

  const topWidth = window.innerWidth || document.documentElement?.clientWidth || 1440;
  const topHeight = window.innerHeight || document.documentElement?.clientHeight || 900;
  const frameRect = frame ? frame.getBoundingClientRect() : { left: 0, top: 0, right: topWidth, bottom: topHeight };
  const resumeFrameRect = resumeFrame
    ? resumeFrame.getBoundingClientRect()
    : { left: 0, top: 0, right: frameRect.right - frameRect.left, bottom: frameRect.bottom - frameRect.top };
  const inResumeFrame = Boolean(resumeDoc && canvas.ownerDocument === resumeDoc);
  const canvasRect = canvas.getBoundingClientRect();
  const baseLeft = frameRect.left + (inResumeFrame ? resumeFrameRect.left : 0);
  const baseTop = frameRect.top + (inResumeFrame ? resumeFrameRect.top : 0);

  let clipLeft = Math.max(0, baseLeft + canvasRect.left);
  let clipTop = Math.max(0, baseTop + canvasRect.top);
  let clipRight = Math.min(topWidth, baseLeft + canvasRect.right);
  let clipBottom = Math.min(topHeight, baseTop + canvasRect.bottom);

  if (frame) {
    clipLeft = Math.max(clipLeft, frameRect.left);
    clipTop = Math.max(clipTop, frameRect.top);
    clipRight = Math.min(clipRight, frameRect.right);
    clipBottom = Math.min(clipBottom, frameRect.bottom);
  }
  if (inResumeFrame && resumeFrame) {
    clipLeft = Math.max(clipLeft, frameRect.left + resumeFrameRect.left);
    clipTop = Math.max(clipTop, frameRect.top + resumeFrameRect.top);
    clipRight = Math.min(clipRight, frameRect.left + resumeFrameRect.right);
    clipBottom = Math.min(clipBottom, frameRect.top + resumeFrameRect.bottom);
  }
  if (scrollContainer && typeof scrollContainer.getBoundingClientRect === 'function') {
    const sRect = scrollContainer.getBoundingClientRect();
    const sBaseLeft = frameRect.left + (scrollContainer.ownerDocument === resumeDoc ? resumeFrameRect.left : 0);
    const sBaseTop = frameRect.top + (scrollContainer.ownerDocument === resumeDoc ? resumeFrameRect.top : 0);
    clipLeft = Math.max(clipLeft, sBaseLeft + sRect.left);
    clipTop = Math.max(clipTop, sBaseTop + sRect.top);
    clipRight = Math.min(clipRight, sBaseLeft + sRect.right);
    clipBottom = Math.min(clipBottom, sBaseTop + sRect.bottom);
  }

  const clipWidth = Math.max(0, clipRight - clipLeft);
  const clipHeight = Math.max(0, clipBottom - clipTop);
  let scrollInfo = null;
  if (scrollContainer) {
    const sRect = scrollContainer.getBoundingClientRect();
    const sBaseLeft = frameRect.left + (scrollContainer.ownerDocument === resumeDoc ? resumeFrameRect.left : 0);
    const sBaseTop = frameRect.top + (scrollContainer.ownerDocument === resumeDoc ? resumeFrameRect.top : 0);
    const wLeft = Math.max(0, sBaseLeft + sRect.left);
    const wTop = Math.max(0, sBaseTop + sRect.top);
    const wRight = Math.min(topWidth, sBaseLeft + sRect.right);
    const wBottom = Math.min(topHeight, sBaseTop + sRect.bottom);
    scrollInfo = {
      document: scrollContainer.ownerDocument === resumeDoc ? 'resumeFrame' : 'parent',
      scrollTop: scrollContainer.scrollTop,
      scrollHeight: scrollContainer.scrollHeight,
      clientHeight: scrollContainer.clientHeight,
      maxScrollTop: Math.max(0, scrollContainer.scrollHeight - scrollContainer.clientHeight),
      wheelTarget: {
        x: (wLeft + wRight) / 2,
        y: (wTop + wBottom) / 2,
        width: Math.max(0, wRight - wLeft),
        height: Math.max(0, wBottom - wTop)
      }
    };
  }
  return JSON.stringify({
    found: true,
    width: canvas.width,
    height: canvas.height,
    frameSrc: resumeFrame?.getAttribute('src') || '',
    clip: {
      x: Math.round(clipLeft * 100) / 100,
      y: Math.round(clipTop * 100) / 100,
      width: Math.round(clipWidth * 100) / 100,
      height: Math.round(clipHeight * 100) / 100,
      viewportWidth: topWidth,
      viewportHeight: topHeight,
      devicePixelRatio: Number(window.devicePixelRatio || 1)
    },
    scrollContainer: scrollInfo
  });
})()
""".strip()


def build_verified_recommend_detail_expression(binding_token: str | None = None) -> str:
    """Read the native detail identity or the root created by a verified card open."""
    expression = r"""
(() => {
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  /* binding_helpers */
  const visible = el => Boolean(el?.getClientRects().length
    && el.ownerDocument.defaultView.getComputedStyle(el).visibility !== 'hidden');
  const ownerSelector = '[data-geekid], [data-geek-id], .candidate-card-wrap, ul.recommend-card-list > li';
  const details = detailRoots();
  const identity = el => {
    const first = el.getAttribute('data-geekid');
    const second = el.getAttribute('data-geek-id');
    if (first && second && first !== second) return '';
    if (first || second) return first || second;
    // 新版页面卡片不再带 data-geekid，身份从 Vue 组件状态读（与 cardIdentity 同口径）
    return cardIdentity(el) || '';
  };
  const owners = [...new Set(details.map(el => el.closest(ownerSelector)).filter(Boolean))].filter(visible);
  let owner = owners.length === 1 ? owners[0] : null;
  let binding = null;
  if (!owner || !identity(owner)) {
    const active = doc[Symbol.for('boss-agent.recommend-detail')];
    const failure = !__binding_token__ || !active ? 'binding_missing'
      : active.token !== __binding_token__ ? 'binding_token_changed'
      : !active.root.isConnected || active.root.ownerDocument !== doc || uniqueDetailRoot() !== active.root ? 'detail_root_changed'
      : !active.card.isConnected || cardIdentity(active.card) !== active.candidateId ? 'candidate_card_changed'
      : active.invalidated ? 'binding_invalidated'
      : owners.length > 0 ? 'detail_owner_ambiguous' : '';
    if (failure) {
      return JSON.stringify({detailOpen: Boolean(details.length), captureStatus: 'detail_identity_unverified', captureReason: failure});
    }
    binding = active;
    owner = active.root;
  }
  if (owner.matches?.('li.card-item, .candidate-card-wrap')) {
    return JSON.stringify({detailOpen: true, captureStatus: 'detail_identity_unverified', captureReason:'detail_owner_is_card'});
  }
  const roots = details.filter(el => binding ? el === owner || owner.contains(el) : el.closest(ownerSelector) === owner);
  const root = roots.find(el => roots.every(other => other === el || el.contains(other))) || null;
  if (!root) return JSON.stringify({detailOpen: true, captureStatus: 'detail_container_ambiguous'});
  const fullDomText = (root.innerText || '').trim();
  const frames = [...doc.querySelectorAll('iframe[src*="/web/frame/c-resume"]')].filter(visible);
  const canvasExpected = frames.length > 0 || [...root.querySelectorAll('canvas')].some(visible);
  const foreignCanvas = frames.length > 1 || frames.some(el =>
    !root.contains(el) || (el.matches(ownerSelector) && identity(el) !== (binding?.candidateId || identity(owner)))
  );
  const resumeFrameSrc = frames[0]?.getAttribute('src') || '';
  const loading = [...root.querySelectorAll('[aria-busy="true"], .loading, .resume-loading')].some(visible)
    || fullDomText.split(String.fromCharCode(10)).some(line => /^(?:正在加载(?:中)?|加载中|loading)[.…]*$/i.test(line.trim()));
  return JSON.stringify({
    detailOpen: true, detailCandidateId: binding?.candidateId || identity(owner),
    identitySource: binding ? 'verified_card_open' : 'detail_attribute', fullDomText, canvasExpected, resumeFrameSrc,
    captureStatus: loading ? 'detail_loading' : foreignCanvas ? 'canvas_identity_unverified' : 'ready'
  });
})()
""".strip()
    return expression.replace(
        "/* binding_helpers */",
        _recommend_card_identity_javascript() + "\n" + _recommend_detail_binding_javascript(),
    ).replace("__binding_token__", json.dumps(binding_token))


def build_capture_recommend_detail_resume_expression_v3() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = Array.from(document.querySelectorAll('iframe[src*="/web/frame/recommend"]')).find(isVisible);
  const doc = frame?.contentDocument || document;
  const overlay = Array.from(doc.querySelectorAll(
    '.dialog-wrap.active, .boss-popup__wrapper, .boss-dialog__body, .resume-common-dialog, .search-resume, .new-resume-online-main-ui, .lib-standard-resume, .resume-layout-wrap, .resume-right-side, .resume-detail-wrap'
  )).filter(isVisible).sort((a, b) => text(b).length - text(a).length)[0];
  const rightSide = doc.querySelector('.resume-right-side, .resume-simple-box, .resume-item-detail');
  const centerSide = doc.querySelector('.resume-center-side, .resume-detail-wrap');
  const hasDetail = Boolean(overlay || (rightSide && isVisible(rightSide)));
  if (!hasDetail) {
    return JSON.stringify({
      name: '',
      candidateName: '',
      expectedTitle: '',
      expectedCity: '',
      yearsOfExperience: '',
      education: '',
      currentTitle: '',
      skills: [],
      workHighlights: [],
      rawTextPreview: '',
      sourceUrl: doc.location?.href || location.href,
      detailOpen: false,
      reason: 'detail_not_open'
    });
  }
  const root = (rightSide && isVisible(rightSide) && text(rightSide).length > 40 ? rightSide : overlay);
  const actionLine = /^(收藏|转发|举报|不合适|打招呼|立即沟通|联系|询问Ta)$/;
  const sectionStop = /^(合作专享|同事沟通进度|我的沟通进度|其他名企大厂经历牛人|推荐牛人)$/;
  const cleanLines = (value) => {
    const lines = String(value || '').split('\n').map((line) => line.trim()).filter(Boolean);
    const cleaned = [];
    for (const line of lines) {
      if (sectionStop.test(line)) break;
      if (actionLine.test(line)) continue;
      cleaned.push(line);
    }
    return cleaned.join('\n');
  };
  const rootText = cleanLines(text(root));
  const centerText = centerSide && isVisible(centerSide) ? cleanLines(text(centerSide)) : '';
  const centerLooksLikeOtherCandidates = /其他名企大厂经历牛人|推荐牛人/.test(centerText);
  const centerLooksLikeCurrentResume =
    /期望职位|工作经历|教育经历|项目经历|个人优势|求职意向/.test(centerText)
    && !centerLooksLikeOtherCandidates;
  const currentCardText = (() => {
    const rootLines = rootText.split('\n').map((line) => line.trim()).filter(Boolean);
    const signalLines = rootLines.filter((line) =>
      line.length >= 3
      && !/^(经历概览|收藏|转发|举报|不合适|打招呼|立即沟通|联系|询问Ta)$/.test(line)
      && !/^\d{4}[.\-\/\u5e74]/.test(line)
      && !/^\d+\u5e74/.test(line)
    );
    const cards = Array.from(doc.querySelectorAll('.card-item, .candidate-card-wrap, .card-inner'))
      .filter(isVisible)
      .map((el) => {
        const value = cleanLines(text(el));
        const score = signalLines.reduce((sum, signal) => sum + (value.includes(signal) ? 1 : 0), 0);
        const rect = el.getBoundingClientRect();
        return { value, score, top: rect.top };
      })
      .filter((item) => item.value && item.value.length > 40 && !/\u4e3a\u4f60\u63a8\u8350/.test(item.value));
    cards.sort((a, b) => b.score - a.score || Math.abs(a.top) - Math.abs(b.top));
    const matched = cards.find((item) => item.score > 0) || cards[0];
    return matched ? matched.value : '';
  })();
  const combinedText = [
    centerLooksLikeCurrentResume ? centerText : '',
    currentCardText,
    rootText,
  ].filter(Boolean).join('\n');
  const lines = combinedText.split('\n').map((line) => line.trim()).filter(Boolean);
  const firstLineMatching = (patterns) => lines.find((line) => patterns.some((pattern) => pattern.test(line))) || '';
  const collect = (patterns) => lines.filter((line) => patterns.some((pattern) => pattern.test(line))).slice(0, 12);
  const badName = /^(收藏|已收藏|转发|举报|不合适|打招呼|经历概览|推荐|最新|深圳)$/;
  const name = text(root.querySelector?.('.name, .geek-name, .resume-name'))
    || lines.find((line) => line && /[先生女士]$/.test(line) && !badName.test(line) && !/公司|大学|学院|学校|\d|K|k|岁|年|期望|优势|活跃/.test(line))
    || '';
  const tags = Array.from(root.querySelectorAll?.('.tag, .label, .badge, [class*="tag"], [class*="label"]') || [])
    .map(text)
    .filter(Boolean)
    .slice(0, 20);
  return JSON.stringify({
    name,
    candidateName: name,
    expectedTitle: firstLineMatching([/\u671f\u671b.*(\u804c\u4f4d|\u5c97\u4f4d|\u5de5\u4f5c)/, /\u6c42\u804c\u610f\u5411/, /\u8fd0\u8425/, /\u7ecf\u7406/, /\u4e13\u5458/]),
    expectedCity: firstLineMatching([/\u671f\u671b.*\u57ce\u5e02/, /^(深圳|广州|上海|北京|杭州|成都|东莞|佛山)$/]),
    yearsOfExperience: firstLineMatching([/\u7ecf\u9a8c/, /\d+\u5e74/]),
    education: firstLineMatching([/\u672c\u79d1|\u5927\u4e13|\u7855\u58eb|\u7814\u7a76\u751f|\u535a\u58eb|\u5b66\u5386/]),
    currentTitle: firstLineMatching([/\u5f53\u524d\u804c\u4f4d|\u73b0\u4efb|\u76ee\u524d|\u5728\u804c/]),
    skills: tags,
    workHighlights: collect([/\u5929\u732b|\u6dd8\u5b9d|\u4eac\u4e1c|\u6296\u97f3|\u5c0f\u7ea2\u4e66|\u7f8e\u5986|\u4e2a\u62a4|\u5206\u9500|\u6e20\u9053|GMV|gmv|\u9500\u552e\u989d|\u589e\u957f|\u56e2\u961f|\u7ba1\u7406|\u6295\u653e|\u63a8\u5e7f|\u6d3b\u52a8/]),
    rawTextPreview: combinedText.slice(0, 6000),
    sourceUrl: doc.location?.href || location.href,
    detailOpen: true
  });
})()
""".strip()


def build_capture_recommend_canvas_data_url_expression() -> str:
    return r"""
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = Array.from(document.querySelectorAll('iframe[src*="/web/frame/recommend"]')).find(isVisible);
  const doc = frame?.contentDocument || document;
  const resumeFrame = Array.from(doc.querySelectorAll('iframe[src*="/web/frame/c-resume"]')).find(isVisible);
  const resumeDoc = resumeFrame?.contentDocument;
  const canvas = resumeDoc?.querySelector('canvas#resume') || resumeDoc?.querySelector('canvas');
  if (!canvas) {
    return JSON.stringify({
      found: false,
      frameFound: Boolean(resumeFrame),
      frameSrc: resumeFrame?.getAttribute('src') || ''
    });
  }
  try {
    const rect = canvas.getBoundingClientRect();
    return JSON.stringify({
      found: true,
      readable: true,
      width: canvas.width,
      height: canvas.height,
      cssWidth: rect.width,
      cssHeight: rect.height,
      dataUrl: canvas.toDataURL('image/png')
    });
  } catch (error) {
    return JSON.stringify({
      found: true,
      readable: false,
      error: String(error)
    });
  }
})()
""".strip()


def build_capture_recommend_canvas_scrolled_data_urls_expression(max_segments: int = 6) -> str:
    return f"""
(async () => {{
  const maxSegments = {int(max_segments)};
  const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  }};
  const frame = Array.from(document.querySelectorAll('iframe[src*="/web/frame/recommend"]')).find(isVisible);
  const doc = frame?.contentDocument || document;
  let resumeFrame = null;
  let resumeDoc = null;
  let canvas = null;
  for (let attempt = 0; attempt < 24; attempt += 1) {{
    resumeFrame = Array.from(doc.querySelectorAll('iframe[src*="/web/frame/c-resume"]')).find(isVisible);
    resumeDoc = resumeFrame?.contentDocument;
    canvas = resumeDoc?.querySelector('canvas#resume') || resumeDoc?.querySelector('canvas');
    const rootText = String(doc.querySelector('.resume-detail-wrap')?.innerText || doc.body?.innerText || '');
    const loading = rootText.includes('\u6b63\u5728\u52a0\u8f7d') || rootText.toLowerCase().includes('loading');
    if (canvas && canvas.width > 100 && canvas.height > 100 && !loading) break;
    await delay(350);
  }}
  const scrollableScore = (el) => el ? Math.max(0, (el.scrollHeight || 0) - (el.clientHeight || 0)) : -1;
  const isScrollable = (el) => {{
    if (!el || scrollableScore(el) <= 40) return false;
    const ownerDoc = el.ownerDocument;
    if (el === ownerDoc?.scrollingElement || el === ownerDoc?.documentElement || el === ownerDoc?.body) {{
      return true;
    }}
    const overflowY = ownerDoc?.defaultView?.getComputedStyle(el)?.overflowY || '';
    return overflowY === 'auto' || overflowY === 'scroll' || overflowY === 'overlay';
  }};
  const collectScrollableAncestors = (startNode) => {{
    const found = [];
    let cur = startNode?.parentElement || null;
    while (cur) {{
      if (isVisible(cur) && isScrollable(cur)) {{
        found.push(cur);
      }}
      cur = cur.parentElement;
    }}
    return found;
  }};
  const parentScrollCandidates = collectScrollableAncestors(resumeFrame || canvas);
  const parentScrollContainer = parentScrollCandidates[0] || null;
  const resumeScrollCandidates = resumeDoc
    ? [
        ...collectScrollableAncestors(canvas),
        resumeDoc.scrollingElement,
        resumeDoc.documentElement,
        resumeDoc.body
      ].filter((el, idx, arr) => Boolean(el) && arr.indexOf(el) === idx && isScrollable(el))
    : [];
  const resumeScrollContainer = resumeScrollCandidates[0] || null;
  const scrollContainer = scrollableScore(parentScrollContainer) >= scrollableScore(resumeScrollContainer)
    ? parentScrollContainer
    : resumeScrollContainer;
  const scrollWindow = scrollContainer?.ownerDocument?.defaultView || resumeDoc?.defaultView || doc.defaultView || window;
  if (!canvas) {{
    return JSON.stringify({{
      found: false,
      frameFound: Boolean(resumeFrame),
      frameSrc: resumeFrame?.getAttribute('src') || ''
    }});
  }}
  const capture = (scrollTop) => {{
    try {{
      const rect = canvas.getBoundingClientRect();
      return {{
        status: 'captured',
        found: true,
        readable: true,
        scrollTop,
        width: canvas.width,
        height: canvas.height,
        cssWidth: rect.width,
        cssHeight: rect.height,
        dataUrl: canvas.toDataURL('image/png')
      }};
    }} catch (error) {{
      return {{
        status: 'capture_failed',
        found: true,
        readable: false,
        scrollTop,
        error: String(error)
      }};
    }}
  }};
  if (!scrollContainer) {{
    return JSON.stringify({{
      found: true,
      reason: 'scroll_container_not_found',
      segments: [capture(null)],
      frameSrc: resumeFrame?.getAttribute('src') || ''
    }});
  }}
  const originalScrollTop = scrollContainer.scrollTop;
  const maxScrollTop = Math.max(0, scrollContainer.scrollHeight - scrollContainer.clientHeight);
  const step = Math.max(160, Math.floor(scrollContainer.clientHeight * 0.75));
  const positions = [];
  for (let top = 0; top <= maxScrollTop && positions.length < maxSegments; top += step) {{
    positions.push(Math.min(maxScrollTop, top));
  }}
  if (positions.length === 0) positions.push(0);
  if (positions[positions.length - 1] !== maxScrollTop && positions.length < maxSegments) {{
    positions.push(maxScrollTop);
  }}
  const uniquePositions = [...new Set(positions)];
  const segments = [];
  for (const top of uniquePositions) {{
    scrollContainer.scrollTop = top;
    scrollContainer.dispatchEvent(new Event('scroll', {{ bubbles: true }}));
    scrollWindow?.dispatchEvent?.(new Event('scroll'));
    if (typeof scrollWindow?.scrollTo === 'function' && scrollContainer === (resumeDoc?.scrollingElement || resumeDoc?.documentElement || resumeDoc?.body)) {{
      scrollWindow.scrollTo(0, top);
    }}
    await delay(1000);
    segments.push(capture(scrollContainer.scrollTop));
  }}
  scrollContainer.scrollTop = originalScrollTop;
  scrollContainer.dispatchEvent(new Event('scroll', {{ bubbles: true }}));
  if (typeof scrollWindow?.scrollTo === 'function' && scrollContainer === (resumeDoc?.scrollingElement || resumeDoc?.documentElement || resumeDoc?.body)) {{
    scrollWindow.scrollTo(0, originalScrollTop);
  }}
  await delay(300);
  if (Math.abs((scrollContainer.scrollTop || 0) - originalScrollTop) > 2) {{
    scrollContainer.scrollTop = originalScrollTop;
    scrollContainer.dispatchEvent(new Event('scroll', {{ bubbles: true }}));
    await delay(300);
  }}
  return JSON.stringify({{
    found: true,
    frameSrc: resumeFrame?.getAttribute('src') || '',
    scrollContainer: {{
      selector: scrollContainer.matches?.('.iframe-resume-detail') ? '.iframe-resume-detail'
        : scrollContainer.matches?.('.resume-detail-chat') ? '.resume-detail-chat'
        : scrollContainer.matches?.('.resume-detail-wrap') ? '.resume-detail-wrap'
        : '',
      document: scrollContainer.ownerDocument === resumeDoc ? 'resumeFrame' : 'parent',
      originalScrollTop,
      restoredScrollTop: scrollContainer.scrollTop,
      scrollHeight: scrollContainer.scrollHeight,
      clientHeight: scrollContainer.clientHeight,
      maxScrollTop,
      step,
      positions: segments.map(segment => segment.scrollTop)
    }},
    segments
  }});
}})()
""".strip()


def build_recommend_resume_canvas_ready_expression() -> str:
    """只读检测简历画布是否已可见且尺寸稳定，不调用 canvas.toDataURL。"""
    # 返回无侵入的 Canvas 就绪探测脚本，兼容 iframe 简历与聊天页弹窗直出 Canvas
    return r"""
(() => {
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = Array.from(document.querySelectorAll('iframe[src*="/web/frame/recommend"]')).find(isVisible);
  const doc = frame?.contentDocument || document;
  const root = doc.querySelector('.resume-detail-wrap, .resume-layout-wrap, .dialog-resume-full, .dialog-wrap.active, .boss-popup__wrapper, .boss-dialog__body') || doc.body;
  const rootText = String(root?.innerText || root?.textContent || '').trim();
  const resumeFrame = Array.from(doc.querySelectorAll('iframe[src*="/web/frame/c-resume"]')).find(isVisible);
  const resumeDoc = resumeFrame?.contentDocument;
  const canvas = resumeDoc?.querySelector('canvas#resume')
    || resumeDoc?.querySelector('canvas')
    || Array.from(doc.querySelectorAll('.dialog-resume-full canvas, .lib-standard-resume canvas, .resume-layout-wrap canvas, .resume-detail-wrap canvas, .boss-popup__wrapper canvas, .boss-dialog__body canvas')).find(isVisible)
    || null;
  const loadingNodes = root ? Array.from(root.querySelectorAll('[aria-busy="true"], .loading, .resume-loading')).some(isVisible) : false;
  const loadingLines = rootText.split('\n').some((line) => /^(?:正在加载(?:中)?|加载中|loading)[.…]*$/i.test(line.trim()));
  const loading = loadingNodes || loadingLines;
  const rect = canvas ? canvas.getBoundingClientRect() : null;
  const width = canvas?.width || 0;
  const height = canvas?.height || 0;
  const cssWidth = rect?.width || 0;
  const cssHeight = rect?.height || 0;
  const frameSrc = resumeFrame?.getAttribute('src') || '';
  const signature = canvas && width > 0 && height > 0
    ? `${frameSrc}:${width}x${height}:${Math.round(cssWidth)}x${Math.round(cssHeight)}`
    : '';
  const ready = Boolean(canvas && width > 100 && height > 100 && cssWidth > 100 && cssHeight > 100 && !loading);
  return JSON.stringify({
    ready,
    reason: !canvas ? 'canvas_not_found' : loading ? 'detail_loading' : (width <= 100 || height <= 100 || cssWidth <= 100 || cssHeight <= 100) ? 'canvas_too_small' : '',
    frameFound: Boolean(resumeFrame),
    frameSrc,
    canvasFound: Boolean(canvas),
    width,
    height,
    cssWidth,
    cssHeight,
    loading,
    textPreview: rootText.slice(0, 160),
    signature
  });
})()
""".strip()


def build_recommend_detail_greet_state_expression() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const overlay = Array.from(document.querySelectorAll(
    '.resume-common-dialog, .dialog-resume-full, .search-resume, [class*="resume"][class*="dialog"], [class*="resume"][class*="detail"]'
  )).filter(isVisible).sort((a, b) => text(b).length - text(a).length)[0] || document;
  const buttons = Array.from(overlay.querySelectorAll('button, a, .btn, span, div'))
    .filter((el) => isVisible(el) && text(el).length <= 20);
  const statusNode = buttons.find((el) => /已打招呼|继续沟通|已沟通/.test(text(el)));
  const greetNode = buttons.find((el) => /打招呼|立即沟通|沟通|联系/.test(text(el)));
  const status = text(statusNode || greetNode);
  return JSON.stringify({
    greeted: Boolean(statusNode) || (status && !/打招呼|立即沟通|联系/.test(status)),
    status,
    detailOpen: overlay !== document
  });
})()
""".strip()


def build_recommend_detail_open_state_expression() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const overlay = Array.from(document.querySelectorAll(
    '.resume-common-dialog, .dialog-resume-full, .search-resume, [class*="resume"][class*="dialog"], [class*="resume"][class*="detail"]'
  )).filter(isVisible).sort((a, b) => text(b).length - text(a).length)[0];
  return JSON.stringify({
    detailOpen: Boolean(overlay),
    textPreview: overlay ? text(overlay).slice(0, 240) : ''
  });
})()
""".strip()


def build_recommend_detail_open_state_expression_v2() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const overlay = Array.from(doc.querySelectorAll(
    '.dialog-wrap.active, .boss-popup__wrapper, .boss-dialog__body, .lib-standard-resume, .resume-layout-wrap, .resume-right-side, .resume-detail-wrap'
  )).filter(isVisible).sort((a, b) => text(b).length - text(a).length)[0];
  return JSON.stringify({
    detailOpen: Boolean(overlay),
    textPreview: overlay ? text(overlay).slice(0, 240) : '',
    capturedFromFrame: Boolean(frame)
  });
})()
""".strip()


def build_click_recommend_detail_greet_expression() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const overlay = Array.from(document.querySelectorAll(
    '.resume-common-dialog, .dialog-resume-full, .search-resume, [class*="resume"][class*="dialog"], [class*="resume"][class*="detail"]'
  )).filter(isVisible).sort((a, b) => text(b).length - text(a).length)[0] || document;
  const candidates = Array.from(overlay.querySelectorAll('button, a, .btn, span, div'))
    .filter((el) => isVisible(el) && /打招呼|立即沟通|沟通|联系/.test(text(el)))
    .sort((a, b) => {
      const ar = a.getBoundingClientRect();
      const br = b.getBoundingClientRect();
      return (ar.width * ar.height) - (br.width * br.height);
    });
  const button = candidates.find((el) => el.matches?.('button.btn-greet'))
    || candidates.find((el) => text(el) === '\u6253\u62db\u547c' && el.tagName === 'BUTTON')
    || candidates.find((el) => el.querySelector?.('button.btn-greet'))?.querySelector('button.btn-greet')
    || candidates[0];
  if (!button) {
    return JSON.stringify({ greeted: false, clicked: false, reason: 'greet_button_not_found', detailOpen: overlay !== document });
  }
  const rect = button.getBoundingClientRect();
  return JSON.stringify({
    greeted: false,
    clicked: false,
    status: text(button),
    button: {
      x: rect.left + rect.width / 2,
      y: rect.top + rect.height / 2,
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height
    },
    detailOpen: overlay !== document
  });
})()
""".strip()


def build_recommend_detail_greet_state_expression_v2() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const roots = Array.from(doc.querySelectorAll(
    '.resume-right-side, .dialog-footer, .dialog-wrap.active, .lib-standard-resume, .resume-layout-wrap, .boss-dialog__body'
  )).filter(isVisible);
  const root = roots.find((el) => text(el).includes('\u6253\u62db\u547c')) || roots[0] || doc;
  const buttons = Array.from(root.querySelectorAll('button.btn-greet, .button-chat-wrap.button-chat, .resumeGreet, button, a, span, div'))
    .filter((el) => isVisible(el))
    .filter((el) => text(el).length <= 20 || /resumeGreet|button-chat-wrap|btn-greet/.test(String(el.className || '')))
    .sort((a, b) => {
      const exact = Number(text(b) === '\u6253\u62db\u547c') - Number(text(a) === '\u6253\u62db\u547c');
      if (exact) return exact;
      const ar = a.getBoundingClientRect();
      const br = b.getBoundingClientRect();
      return (ar.width * ar.height) - (br.width * br.height);
    });
  const statusNode = buttons.find((el) => /^\s*(\u5df2\u6253\u62db\u547c|\u7ee7\u7eed\u6c9f\u901a|\u5df2\u6c9f\u901a|\u6c9f\u901a\u4e2d)\s*$/.test(text(el)));
  const greetNode = buttons.find((el) => /^\s*(\u6253\u62db\u547c|\u7acb\u5373\u6c9f\u901a|\u8054\u7cfb)\s*$/.test(text(el)));
  const status = text(statusNode || greetNode);
  return JSON.stringify({
    greeted: Boolean(statusNode) || (Boolean(status) && !/\u6253\u62db\u547c|\u7acb\u5373\u6c9f\u901a|\u8054\u7cfb/.test(status)),
    status,
    detailOpen: roots.length > 0,
    foundGreetButton: Boolean(greetNode)
  });
})()
""".strip()


def build_dismiss_recommend_popup_cards_expression() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const isSimilarRecommendItem = (item) => {
    if (!item || !item.matches?.('li.card-item')) return false;
    const title = item.querySelector('div.title, .title');
    const titleText = text(title);
    const raw = text(item);
    const geekCardCount = item.querySelectorAll('div.geek-card, .geek-card').length;
    return geekCardCount > 0
      && (
        (titleText.includes('\u4e3a\u4f60\u63a8\u8350') && titleText.includes('\u76f8\u4f3c'))
        || (raw.includes('\u4e3a\u4f60\u63a8\u8350') && raw.includes('\u76f8\u4f3c'))
      );
  };

  const similarItems = Array.from(doc.querySelectorAll('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li'))
    .filter(isVisible)
    .filter(isSimilarRecommendItem);
  const item = similarItems[0] || null;
  if (!item) {
    return JSON.stringify({
      skipped: false,
      dismissed: false,
      reason: 'no_similar_recommend_card_item'
    });
  }
  const closeTargets = similarItems
    .map((similarItem) => Array.from(similarItem.querySelectorAll(
      'i.close.iboss-close, .close.iboss-close, i.close, [class*="close"]'
    )).find(isVisible))
    .filter(Boolean);
  if (closeTargets.length) {
    const closedTitles = [];
    closeTargets.forEach((closeEl) => {
      const similarItem = closeEl.closest('li.card-item');
      closedTitles.push(text(similarItem?.querySelector('div.title, .title')));
      closeEl.click();
    });
    return JSON.stringify({
      skipped: true,
      dismissed: true,
      method: 'similar_recommend_close_click',
      reason: 'similar_recommend_card_item_closed',
      closedCount: closeTargets.length,
      title: closedTitles[0] || text(item.querySelector('div.title, .title')),
      closedTitles,
      geekCardCount: item.querySelectorAll('div.geek-card, .geek-card').length
    });
  }
  return JSON.stringify({
    skipped: false,
    dismissed: false,
    method: 'similar_recommend_close_missing',
    reason: 'similar_recommend_close_button_not_found',
    title: text(item.querySelector('div.title, .title')),
    geekCardCount: item.querySelectorAll('div.geek-card, .geek-card').length
  });
})()
""".strip()


def build_click_recommend_card_greet_expression(
    escaped_candidate_id: str,
    card_index: int = 0,
    *,
    verify_only: bool = False,
    locate_only: bool = False,
) -> str:
    # 定位模式需要平滑滚动后异步等待布局稳定，其余模式保持同步返回
    if locate_only:
        return f"""
(async () => {{
  const candidateId = {escaped_candidate_id};
  const cardIndex = {int(card_index)};
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const win = doc.defaultView || (typeof window !== 'undefined' ? window : null);
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const normalize = (value) => String(value || '').replace(/\\s+/g, '').trim();
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  }};
  {_recommend_main_card_filter_javascript()}
  const primaryCards = dedupeCandidateCards(Array.from(doc.querySelectorAll('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li')));
  const cards = (primaryCards.length
    ? primaryCards
    : dedupeCandidateCards(Array.from(doc.querySelectorAll('[data-geekid], [data-id], .candidate-card-wrap, .geek-card, .card-inner, li, [class*="card"]')))
  );
  {_recommend_card_identity_javascript()}
  const matches = cards.filter((el) => candidateId && cardIdentity(el) === candidateId);
  const uniqueMatches = matches.filter((el) => !matches.some((other) => other !== el && other.contains?.(el)));
  const result = (fields) => JSON.stringify({{candidateId, cardIndex, clicked: false, located: false, ...fields}});
  if (uniqueMatches.length !== 1) return result({{reason: 'candidate_id_not_unique_or_missing'}});
  const target = uniqueMatches[0];
  const buttons = Array.from(target.querySelectorAll('button.btn-greet, .btn-greet, button, [role="button"]'))
    .filter(isVisible);
  const statusNodes = Array.from(target.querySelectorAll('button.btn-greet, .btn-greet, .button-chat-wrap, button, a, [role="button"], span.btn-greet, div.btn-greet'))
    .filter(isVisible);
  const success = {json.dumps(CONFIRMED_CONTACT_STATES)};
  const matchStatus = (label) => {{
    const clean = normalize(label);
    return success.find((item) => clean === item) || '';
  }};
  const status = statusNodes.map((el) => matchStatus(text(el))).find(Boolean) || '';
  const pending = buttons.filter((button) => normalize(text(button)) === '打招呼');
  if (status) return result({{status, reason: 'already_contacted'}});
  if (pending.length !== 1 || pending[0].disabled || pending[0].getAttribute('aria-disabled') === 'true') {{
    return result({{reason: 'card_greet_button_not_found'}});
  }}
  const btn = pending[0];
  const viewWidth = win?.innerWidth || doc.documentElement?.clientWidth || 0;
  const viewHeight = win?.innerHeight || doc.documentElement?.clientHeight || 0;
  const inViewport = (r) => r.width > 0 && r.height > 0
    && r.top >= 4 && r.left >= 4
    && (!viewHeight || r.bottom <= viewHeight - 4)
    && (!viewWidth || r.right <= viewWidth - 4);
  if (!inViewport(btn.getBoundingClientRect()) && typeof target.scrollIntoView === 'function') {{
    target.scrollIntoView({{ behavior: 'smooth', block: 'center', inline: 'nearest' }});
    // 轮询等待平滑滚动彻底停稳，避免固定延时在滚动中途读取到过期坐标
    let prevTop = null;
    let stableTicks = 0;
    for (let tick = 0; tick < 12; tick += 1) {{
      await sleep(100);
      const currentRect = btn.getBoundingClientRect();
      const curTop = Math.round(currentRect.top);
      if (prevTop !== null && Math.abs(curTop - prevTop) <= 1 && (inViewport(currentRect) || tick >= 3)) {{
        stableTicks += 1;
        if (stableTicks >= 2) break;
      }} else {{
        stableTicks = 0;
      }}
      prevTop = curTop;
    }}
  }}
  if (target.isConnected === false || cardIdentity(target) !== candidateId) {{
    return result({{reason: 'candidate_card_changed'}});
  }}
  const rect = btn.getBoundingClientRect();
  if (!inViewport(rect)) {{
    return result({{reason: 'card_greet_button_out_of_viewport'}});
  }}
  const centerX = rect.left + rect.width / 2;
  const centerY = rect.top + rect.height / 2;
  if (typeof doc.elementFromPoint === 'function') {{
    const hit = doc.elementFromPoint(centerX, centerY);
    const sameTarget = Boolean(hit && (hit === btn || btn.contains?.(hit) || hit.contains?.(btn)));
    if (!sameTarget) {{
      return result({{reason: 'card_greet_button_occluded'}});
    }}
  }}
  const frameRect = frame ? frame.getBoundingClientRect() : {{ left: 0, top: 0 }};
  const pageX = frameRect.left + centerX;
  const pageY = frameRect.top + centerY;
  const pageLeft = frameRect.left + rect.left;
  const pageRight = frameRect.left + rect.right;
  const pageTop = frameRect.top + rect.top;
  const pageBottom = frameRect.top + rect.bottom;
  const topWin = typeof window !== 'undefined' ? window : null;
  const topWidth = topWin?.innerWidth || document.documentElement?.clientWidth || 0;
  const topHeight = topWin?.innerHeight || document.documentElement?.clientHeight || 0;
  if (pageLeft < 4 || pageTop < 4 || (topWidth && pageRight > topWidth - 4) || (topHeight && pageBottom > topHeight - 4)) {{
    return result({{reason: 'card_greet_button_out_of_viewport'}});
  }}
  if (frame && typeof document.elementFromPoint === 'function') {{
    const topHit = document.elementFromPoint(pageX, pageY);
    const sameFrame = Boolean(topHit && (topHit === frame || frame.contains?.(topHit)));
    if (!sameFrame) {{
      return result({{reason: 'card_greet_button_occluded'}});
    }}
  }}
  return result({{
    located: true,
    method: 'card_cdp_locate',
    button: {{
      x: pageX,
      y: pageY,
      left: pageLeft,
      top: pageTop,
      width: rect.width,
      height: rect.height
    }}
  }});
}})()
""".strip()

    return f"""
(() => {{
  const candidateId = {escaped_candidate_id};
  const cardIndex = {int(card_index)};
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const normalize = (value) => String(value || '').replace(/\\s+/g, '').trim();
  const isVisible = (el) => {{
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  }};
  const collectNotice = () => {{
    const patterns = [
      /今日.*(?:沟通|打招呼|次数).*(?:上限|用完|不足)/,
      /(?:沟通|打招呼)(?:次数|额度).*(?:上限|用完|不足)/,
      /购买.*(?:加油包|权益|畅聊)/,
      /安全验证|访问异常|访问过于频繁|请完成验证码/,
      /暂不可沟通|无法沟通|已下线/
    ];
    const roots = [doc, document].filter(Boolean);
    for (const root of roots) {{
      const nodes = Array.from(root.querySelectorAll?.('.boss-dialog__body, .dialog-wrap, .boss-popup__content, .el-message, .toast, [role="dialog"], [role="alert"]') || []);
      for (const node of nodes) {{
        if (!isVisible(node)) continue;
        const sample = text(node).slice(0, 120);
        const hit = patterns.find((pattern) => pattern.test(sample));
        if (hit) return sample.replace(/\\s+/g, ' ').slice(0, 60);
      }}
    }}
    return '';
  }};
  const hasDetailOpen = () => {{
    const detailNodes = Array.from(doc.querySelectorAll?.('.resume-right-side, .dialog-wrap.active, .lib-standard-resume, .boss-dialog__body') || []);
    return detailNodes.some(isVisible);
  }};
  {_recommend_main_card_filter_javascript()}
  const primaryCards = dedupeCandidateCards(Array.from(doc.querySelectorAll('li.card-item, .candidate-card-wrap, ul.recommend-card-list > li')));
  const cards = (primaryCards.length
    ? primaryCards
    : dedupeCandidateCards(Array.from(doc.querySelectorAll('[data-geekid], [data-id], .candidate-card-wrap, .geek-card, .card-inner, li, [class*="card"]')))
  );
  const verifyOnly = {json.dumps(verify_only)};
  {_recommend_card_identity_javascript()}
  const matches = cards.filter((el) => candidateId && cardIdentity(el) === candidateId);
  const uniqueMatches = matches.filter((el) => !matches.some((other) => other !== el && other.contains?.(el)));
  const result = (fields) => JSON.stringify({{candidateId, cardIndex, clicked: false, ...fields}});
  if (uniqueMatches.length !== 1) {{
    return result({{
      reason: 'candidate_id_not_unique_or_missing',
      ...(verifyOnly ? {{detailOpen: hasDetailOpen(), pageNotice: collectNotice()}} : {{}})
    }});
  }}
  const target = uniqueMatches[0];
  const buttons = Array.from(target.querySelectorAll('button.btn-greet, .btn-greet, button, [role="button"]'))
    .filter(isVisible);
  const statusNodes = Array.from(target.querySelectorAll('button.btn-greet, .btn-greet, .button-chat-wrap, button, a, [role="button"], span.btn-greet, div.btn-greet'))
    .filter(isVisible);
  const observed = Array.from(new Set(statusNodes.map((el) => normalize(text(el))).filter(Boolean))).slice(0, 8);
  const success = {json.dumps(CONFIRMED_CONTACT_STATES)};
  const matchStatus = (label) => {{
    const clean = normalize(label);
    return success.find((item) => clean === item) || '';
  }};
  const status = statusNodes.map((el) => matchStatus(text(el))).find(Boolean) || '';
  const pending = buttons.filter((button) => normalize(text(button)) === '打招呼');
  if (verifyOnly) return result({{status, observed, detailOpen: hasDetailOpen(), pageNotice: collectNotice()}});
  if (status) return result({{status, reason: 'already_contacted'}});
  if (pending.length !== 1 || pending[0].disabled || pending[0].getAttribute('aria-disabled') === 'true') {{
    return result({{reason: 'card_greet_button_not_found'}});
  }}
  pending[0].click();
  return result({{clicked: true, method: 'card_dom_click'}});
}})()
""".strip()


def build_click_recommend_detail_greet_expression_v2() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const roots = Array.from(doc.querySelectorAll(
    '.resume-right-side, .dialog-footer, .dialog-wrap.active, .lib-standard-resume, .resume-layout-wrap, .boss-dialog__body'
  )).filter(isVisible);
  const root = roots.find((el) => text(el).includes('\u6253\u62db\u547c')) || roots[0] || doc;
  const candidates = Array.from(root.querySelectorAll('button.btn-greet, .button-chat-wrap.button-chat, .resumeGreet, button, a, span, div'))
    .filter((el) => isVisible(el))
    .filter((el) => text(el) === '\u6253\u62db\u547c' || /\u7acb\u5373\u6c9f\u901a|\u8054\u7cfb/.test(text(el)) || /resumeGreet|button-chat-wrap|btn-greet/.test(String(el.className || '')))
    .sort((a, b) => {
      const ar = a.getBoundingClientRect();
      const br = b.getBoundingClientRect();
      return (ar.width * ar.height) - (br.width * br.height);
    });
  const button = candidates[0];
  if (!button) {
    return JSON.stringify({ greeted: false, clicked: false, reason: 'greet_button_not_found', detailOpen: roots.length > 0 });
  }
  const rect = button.getBoundingClientRect();
  button.click();
  return JSON.stringify({
    greeted: false,
    clicked: true,
    method: 'dom_click',
    status: text(button),
    selector: button.tagName.toLowerCase() + (button.className ? '.' + String(button.className).trim().replace(/\s+/g, '.') : ''),
    button: {
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height
    },
    detailOpen: roots.length > 0
  });
})()
""".strip()


def build_close_recommend_detail_expression() -> str:
    return r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const selectors = [
    '.boss-popup__close',
    '.resume-custom-close',
    '.dialog-resume-full .close',
    '.resume-common-dialog .close',
    '[class*="close"]'
  ];
  const nodes = selectors.flatMap((selector) => Array.from(document.querySelectorAll(selector)));
  const button = nodes.find(isVisible)
    || Array.from(document.querySelectorAll('button, a, span, div'))
      .find((el) => isVisible(el) && ['x', 'X', '关闭'].includes(text(el)));
  if (!button) {
    return JSON.stringify({ closed: false, reason: 'close_button_not_found' });
  }
  const rect = button.getBoundingClientRect();
  return JSON.stringify({
    closed: false,
    selector: button.className || button.tagName,
    button: {
      x: rect.left + rect.width / 2,
      y: rect.top + rect.height / 2,
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height
    }
  });
})()
""".strip()


def build_close_recommend_detail_expression_v2(*, locate_only: bool = False, retry_same: bool = False) -> str:
    expression = r"""
(() => {
  const text = (el) => el ? String(el.innerText || el.textContent || '').trim() : '';
  const isVisible = (el) => {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = el.ownerDocument.defaultView.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' && style.visibility !== 'hidden';
  };
  const frame = document.querySelector('iframe[src*="/web/frame/recommend"]');
  const doc = frame?.contentDocument || document;
  const detailCandidates = Array.from(doc.querySelectorAll(
    '.dialog-wrap.active, .boss-popup__wrapper, .boss-dialog__body, .lib-standard-resume, .resume-layout-wrap, .resume-right-side, .resume-detail-wrap'
  ))
    .filter(isVisible)
    .filter((el) => {
      const value = text(el);
      return value.length > 40 && /(\u6253\u62db\u547c|\u5de5\u4f5c\u7ecf\u5386|\u6559\u80b2\u7ecf\u5386|\u7ecf\u5386\u6982\u89c8|\u671f\u671b\u804c\u4f4d)/.test(value);
    })
    .sort((a, b) => text(b).length - text(a).length);
  const detail = detailCandidates[0] || null;
  if (!detail) {
    return JSON.stringify({ closed: false, reason: 'detail_not_open' });
  }
  const root = detail.closest('.lib-standard-resume, .resume-common-dialog, .dialog-wrap.active, .boss-popup__wrapper')
    || detail.closest('.boss-dialog__body, .resume-layout-wrap')
    || detail;
  const selectors = [
    '.close-btn',
    '.boss-popup__close',
    '.resume-custom-close',
    '.dialog-resume-full .close',
    '.resume-common-dialog .close'
  ];
  const greetButtons = Array.from(root.querySelectorAll('button.btn-greet, .btn-greet, .button-chat-wrap.button-chat, .resumeGreet, button, [role="button"]'))
    .filter((el) => isVisible(el) && /(\u6253\u62db\u547c|\u7acb\u5373\u6c9f\u901a|\u7ee7\u7eed\u6c9f\u901a)/.test(text(el)));
  const isSafeCloseButton = (el) => {
    if (!isVisible(el)) return false;
    if (/(\u6253\u62db\u547c|\u7acb\u5373\u6c9f\u901a|\u7ee7\u7eed\u6c9f\u901a)/.test(text(el))) return false;
    const r = el.getBoundingClientRect();
    const cx = r.left + r.width / 2;
    const cy = r.top + r.height / 2;
    const overlapsGreet = greetButtons.some((btn) => {
      if (btn === el || btn.contains?.(el) || el.contains?.(btn)) return true;
      const br = btn.getBoundingClientRect();
      return cx >= br.left - 4 && cx <= br.right + 4 && cy >= br.top - 4 && cy <= br.bottom + 4;
    });
    return !overlapsGreet;
  };
  const nodes = selectors.flatMap((selector) => Array.from(root.querySelectorAll(selector)));
  const button = nodes.find(isSafeCloseButton)
    || Array.from(root.querySelectorAll('button, a, span, div'))
      .find((el) => isSafeCloseButton(el) && ['x', 'X', '\u00d7', '\u5173\u95ed'].includes(text(el)));
  if (!button) {
    return JSON.stringify({ closed: false, reason: 'close_button_not_found' });
  }
  const rect = button.getBoundingClientRect();
  const frameRect = frame ? frame.getBoundingClientRect() : {left:0, top:0};
  const click = __click__;
  const key = Symbol.for('boss-agent.resume-close-button');
  const retryable = button.matches?.('.dialog-wrap.active .lib-resume-recommend > .close-btn') === true;
  if (!click) doc[key] = retryable ? button : null;
  if (__retry_same__) {
    const same = doc[key] === button;
    delete doc[key];
    const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
    if (!same || !retryable || !button.isConnected ||
        !button.contains(doc.elementFromPoint(x, y)) ||
        (frame && document.elementFromPoint(frameRect.left + x, frameRect.top + y) !== frame)) {
      return JSON.stringify({closed:false, reason:'close_target_unverified'});
    }
  }
  if (click) button.click();
  return JSON.stringify({
    retryable,
    closed: click,
    method: click ? 'dom_click' : 'locate',
    selector: button.className || button.tagName,
    button: {
      x: frameRect.left + rect.left + rect.width / 2,
      y: frameRect.top + rect.top + rect.height / 2,
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height
    }
  });
})()
""".strip()
    return expression.replace("__click__", json.dumps(not locate_only)).replace("__retry_same__", json.dumps(retry_same))


def build_capture_conversation_expression() -> str:
    return """
(() => {
  const text = (selector) => {
    const el = document.querySelector(selector);
    return el ? (el.innerText || '').trim() : '';
  };
  const visibleText = (el) => el ? (el.innerText || '').trim() : '';
  const firstNonEmpty = (values) => values.find(Boolean) || '';
  const sidebarText = visibleText(document.querySelector('.chat-conversation'));
  const isHrPage = location.href.includes('/web/chat/index');

  const messages = Array.from(document.querySelectorAll('.message-item')).map((el) => {
    const selfNode = el.querySelector('.item-myself');
    const friendNode = el.querySelector('.item-friend');
    const systemNode = el.querySelector('.item-system, .item-resume');
    const direction = selfNode ? 'outbound' : friendNode ? 'inbound' : 'system';
    const time = firstNonEmpty([
      visibleText(el.querySelector('.message-time .time')),
      visibleText(el.querySelector('.item-time .time')),
    ]);
    const status = firstNonEmpty([
      visibleText(el.querySelector('.status')),
      visibleText(el.querySelector('.message-status')),
    ]);
    let body = '';
    if (selfNode || friendNode) {
      body = firstNonEmpty([
        visibleText((selfNode || friendNode).querySelector('.text')),
        visibleText((selfNode || friendNode).querySelector('span')),
      ]);
    } else if (systemNode) {
      body = visibleText(systemNode);
    } else {
      body = visibleText(el);
    }
    body = body
      .split('\\n')
      .map((line) => line.trim())
      .filter((line) => line && line !== time && line !== status)
      .join('\\n');
    return {
      direction,
      time,
      status,
      text: body
    };
  }).filter((item) => item.text);

  const candidateName = isHrPage
    ? firstNonEmpty([
        text('.chat-conversation .name'),
        text('.chat-conversation .resume-name'),
        sidebarText.split('\\n').map((line) => line.trim()).find(Boolean) || '',
      ])
    : text('.name-text');

  const jobTitle = firstNonEmpty([
    text('.position-name'),
    (sidebarText.match(/沟通职位：\\s*(.+?)\\s*(?:\\n|$)/) || [])[1] || '',
  ]);

  const salary = isHrPage
    ? firstNonEmpty([
        (sidebarText.match(/(\\d+\\s*-\\s*\\d+\\s*[kK])/i) || [])[1] || '',
        text('.salary'),
      ])
    : text('.salary');

  const city = isHrPage
    ? firstNonEmpty([
        (sidebarText.match(/期望：\\s*([^·\\n]+?)\\s*·/) || [])[1] || '',
        text('.city'),
      ])
    : text('.city');

  return JSON.stringify({
    title: document.title,
    url: location.href,
    candidateName,
    company: text('.user-info .base-info > span'),
    role: text('.user-info .base-title'),
    jobTitle,
    salary,
    city,
    sidebarText,
    candidateProfileText: sidebarText,
    profileTimeline: {
      rawText: sidebarText,
      workExperiences: [],
      educations: []
    },
    messages
  });
})()
""".strip()


def classify_page(page: dict[str, Any]) -> dict[str, Any]:
    url = page.get("url", "")
    title = page.get("title", "")

    platform = "unknown"
    page_type = "unknown"

    if "zhipin.com" in url:
        platform = "boss"
        if "/chat" in url:
            page_type = "chat"
        elif "recommend" in url:
            page_type = "candidate"
        elif "job" in url:
            page_type = "job"

    return {
        "title": title,
        "url": url,
        "type": page.get("type", ""),
        "platform": platform,
        "pageType": page_type,
    }


if __name__ == "__main__":
    from unittest.mock import Mock

    # 离线演示同名岗位保护，不连接调试浏览器。
    demo = ChromeDebugClient("http://localhost")
    demo_tab = {"id": "demo", "type": "page", "url": "https://www.zhipin.com/web/chat/index",
                "webSocketDebuggerUrl": "ws://demo"}
    demo.list_pages = Mock(return_value=[demo_tab])
    demo._chat_job_filter_state = Mock(return_value={
        "selected": "全部职位", "opened": True, "options": [{"text": "客服"}, {"text": "客服"}],
    })
    demo._dispatch_mouse_click = Mock()
    print(demo.switch_job_filter("客服", "/web/chat/index"))
    print("绑定标签页", demo._chat_page_id, "点击次数", demo._dispatch_mouse_click.call_count)

    # 第一次点击未展开，第二次展开后触发器文字消失，由列表选中项提供岗位名称。
    closed_menu = {"opened": False, "selected": "全部职位", "trigger": {"x": 180, "y": 40}, "options": []}
    open_menu = {"opened": True, "selected": "全部职位", "options": [{"text": "客服"}]}
    demo._chat_job_filter_state.side_effect = lambda ws: (
        open_menu if demo._dispatch_mouse_click.call_count == 2 else closed_menu
    )
    print("展开重试", demo.capture_job_filter_options("/web/chat/index"))

    demo_tab["url"] = "https://www.zhipin.com/web/chat/recommend"
    demo._recommend_job_filter_state = Mock(side_effect=[
        {**open_menu, "options": [{"text": "客服", "jobId": "B", "x": 50, "y": 80}]},
        {"selected": "客服", "jobId": "B", "opened": False},
    ])
    print("推荐页回读", demo.switch_recommend_job_filter("客服", exact=True, expected_job_id="B"))

    from unittest.mock import patch

    with patch(__name__ + ".urlopen") as request:
        request.return_value.__enter__.return_value.read.return_value = b'{"id":"demo"}'
        print("新建入口", demo.open_recommend_tab(), request.call_args.args[0].full_url)
    demo._connect_cdp = Mock(return_value=Mock())
    demo._send_cdp_command = Mock(side_effect=[
        {"result": {"windowId": 9, "bounds": {"windowState": "minimized"}}},
        {"result": {}}, {"result": {}}, {"result": {"result": {"value": True}}},
    ])
    print("恢复并置前", demo.focus_boss_tab(demo_tab), [call.args[1] for call in demo._send_cdp_command.call_args_list])
    demo._send_cdp_command = Mock(return_value={
        "result": {"result": {"value": json.dumps({"ready": True, "clickedSwitch": True, "switchedRecruiter": True})}}
    })
    print("切换验证码登录", demo.switch_login_to_sms(demo_tab))
