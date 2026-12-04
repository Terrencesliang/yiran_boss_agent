"""使用本地 127.0.0.1 仿真页面与无头 Chrome 对推荐页全链路做离线反爬探针验收。"""

from __future__ import annotations

import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from threading import Thread
import time
from urllib.request import urlopen

import pytest

from boss_agent.chrome_debug import ChromeDebugClient


# 模拟 BOSS 顶层推荐页，带左侧栏与顶栏偏移以验证跨 iframe 真实鼠标坐标计算
TOP_PAGE_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>仿真推荐牛人</title>
<style>
  html, body { margin: 0; padding: 0; width: 100%; height: 100%; overflow: hidden; font-family: sans-serif; }
  .topbar { height: 56px; background: #1e293b; color: #fff; line-height: 56px; padding-left: 16px; }
  .shell { display: flex; height: calc(100vh - 56px); }
  .sidebar { width: 112px; background: #f1f5f9; border-right: 1px solid #cbd5e1; }
  iframe.recommend-frame { flex: 1; border: 0; width: calc(100vw - 112px); height: 100%; }
</style>
</head>
<body>
  <div class="topbar">BOSS 仿真反爬探针工作台</div>
  <div class="shell">
    <div class="sidebar"></div>
    <iframe class="recommend-frame" src="/web/frame/recommend"></iframe>
  </div>
</body>
</html>
"""


# 模拟第一层 /web/frame/recommend iframe，内置卡片列表、简历弹窗与全套反爬事件探针
RECOMMEND_FRAME_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<style>
  html, body { margin: 0; padding: 16px; font-family: sans-serif; background: #f8fafc; }
  ul.card-list { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 16px; }
  li.card-item {
    display: flex; justify-content: space-between; align-items: center;
    background: #fff; border: 1px solid #e2e8f0; border-radius: 10px; padding: 18px 20px; width: 920px;
  }
  .card-inner { flex: 1; cursor: pointer; padding-right: 24px; }
  .name { font-size: 18px; font-weight: 700; color: #0f172a; margin-bottom: 6px; }
  .summary { font-size: 14px; color: #475569; line-height: 1.5; }
  button.btn-greet {
    min-width: 104px; height: 38px; border: 0; border-radius: 8px;
    background: #00bebd; color: #fff; font-size: 14px; cursor: pointer;
  }
  .resume-common-dialog {
    display: none; position: fixed; inset: 24px 60px; background: #fff;
    border: 1px solid #cbd5e1; border-radius: 12px; box-shadow: 0 18px 40px rgba(15, 23, 42, 0.18);
    z-index: 99; flex-direction: column; overflow: hidden;
  }
  .resume-common-dialog.active { display: flex; }
  .dialog-head {
    display: flex; justify-content: space-between; align-items: center;
    padding: 14px 20px; border-bottom: 1px solid #e2e8f0; background: #f8fafc;
  }
  .close-btn {
    width: 32px; height: 32px; border: 1px solid #cbd5e1; border-radius: 6px;
    background: #fff; cursor: pointer; font-size: 16px;
  }
  .resume-detail-wrap {
    flex: 1; overflow-y: auto; padding: 16px 20px; height: 420px;
  }
  iframe.c-resume-frame { width: 100%; height: 1120px; border: 0; display: block; }
</style>
</head>
<body>
  <ul class="card-list">
    <li class="card-item" data-geekid="geek-sim-1">
      <div class="card-inner">
        <div class="name">张模拟</div>
        <div class="summary">5年经验 · 全日制本科 · 计算机科学与技术 · 期望职位：电商运营经理 · 杭州 15-20K</div>
      </div>
      <button type="button" class="btn-greet">打招呼</button>
    </li>
    <li class="card-item" data-geekid="geek-sim-2">
      <div class="card-inner">
        <div class="name">李样本</div>
        <div class="summary">3年经验 · 全日制硕士 · 市场营销 · 期望职位：天猫运营 · 杭州 12-18K</div>
      </div>
      <button type="button" class="btn-greet">打招呼</button>
    </li>
  </ul>

  <div class="resume-common-dialog lib-standard-resume" id="resume-dialog">
    <div class="dialog-head">
      <div><strong>张模拟</strong> · 5年经验 · 全日制本科 · 计算机科学与技术 · 工作经历 · 教育经历 · 期望职位：电商运营经理 · 杭州 15-20K · 经历概览</div>
      <button type="button" class="close-btn" aria-label="关闭">×</button>
    </div>
    <div class="resume-detail-wrap" id="resume-scroller">
      <iframe class="c-resume-frame" src="/web/frame/c-resume"></iframe>
    </div>
  </div>

<script>
(() => {
  const telemetry = {
    mouseMoves: [],
    clicks: [],
    canvasReadCalls: 0,
    trustedWheelEvents: 0,
    untrustedWheelEvents: 0,
    untrustedScrollEvents: 0,
    escapeKeyCount: 0,
  };
  window.__ANTI_BOT_TELEMETRY__ = telemetry;

  let lastMouseDownAt = 0;

  document.addEventListener('mousemove', (event) => {
    telemetry.mouseMoves.push({
      x: event.clientX,
      y: event.clientY,
      isTrusted: event.isTrusted,
      at: performance.now(),
    });
  }, true);

  document.addEventListener('mousedown', (event) => {
    if (event.isTrusted) {
      lastMouseDownAt = performance.now();
    }
  }, true);

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape') {
      telemetry.escapeKeyCount += 1;
    }
  }, true);

  const recordClick = (kind, targetEl, event) => {
    const now = performance.now();
    const rect = targetEl.getBoundingClientRect();
    const recentMoves = telemetry.mouseMoves.filter((item) => now - item.at <= 3000 && item.isTrusted);
    const uniquePoints = new Set(recentMoves.map((item) => `${Math.round(item.x)},${Math.round(item.y)}`)).size;
    telemetry.clicks.push({
      kind,
      isTrusted: event.isTrusted,
      clientX: event.clientX,
      clientY: event.clientY,
      inBounds: event.clientX >= rect.left && event.clientX <= rect.right
        && event.clientY >= rect.top && event.clientY <= rect.bottom,
      pressDurationMs: lastMouseDownAt ? Math.round(now - lastMouseDownAt) : 0,
      recentMoveCount: recentMoves.length,
      uniqueMovePoints: uniquePoints,
    });
    lastMouseDownAt = 0;
  };

  const dialog = document.getElementById('resume-dialog');
  const scroller = document.getElementById('resume-scroller');

  scroller.addEventListener('wheel', (event) => {
    if (event.isTrusted) {
      telemetry.trustedWheelEvents += 1;
    } else {
      telemetry.untrustedWheelEvents += 1;
    }
  }, { passive: true });

  scroller.addEventListener('scroll', (event) => {
    if (!event.isTrusted) {
      telemetry.untrustedScrollEvents += 1;
    }
  }, true);

  document.querySelectorAll('li.card-item').forEach((card) => {
    const inner = card.querySelector('.card-inner');
    const greetBtn = card.querySelector('button.btn-greet');
    inner.addEventListener('click', (event) => {
      recordClick('open_detail', inner, event);
      dialog.classList.add('active');
    });
    greetBtn.addEventListener('click', (event) => {
      recordClick('greet', greetBtn, event);
      greetBtn.textContent = '已打招呼';
    });
  });

  const closeBtn = dialog.querySelector('.close-btn');
  closeBtn.addEventListener('click', (event) => {
    recordClick('close_detail', closeBtn, event);
    dialog.classList.remove('active');
  });
})();
</script>
</body>
</html>
"""


# 模拟第二层 /web/frame/c-resume iframe，渲染长简历 Canvas 并对 toDataURL/getImageData 埋点报警
RESUME_CANVAS_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<style>
  html, body { margin: 0; padding: 0; background: #fff; }
  canvas { display: block; width: 760px; height: 1100px; }
</style>
</head>
<body>
  <canvas id="resume" width="760" height="1100"></canvas>
<script>
(() => {
  const reportCanvasRead = () => {
    if (window.parent && window.parent.__ANTI_BOT_TELEMETRY__) {
      window.parent.__ANTI_BOT_TELEMETRY__.canvasReadCalls += 1;
    }
  };

  const originalToDataURL = HTMLCanvasElement.prototype.toDataURL;
  HTMLCanvasElement.prototype.toDataURL = function(...args) {
    reportCanvasRead();
    return originalToDataURL.apply(this, args);
  };

  const originalGetImageData = CanvasRenderingContext2D.prototype.getImageData;
  CanvasRenderingContext2D.prototype.getImageData = function(...args) {
    reportCanvasRead();
    return originalGetImageData.apply(this, args);
  };

  const canvas = document.getElementById('resume');
  window.addEventListener('wheel', (event) => {
    if (window.parent && window.parent.__ANTI_BOT_TELEMETRY__) {
      if (event.isTrusted) {
        window.parent.__ANTI_BOT_TELEMETRY__.trustedWheelEvents += 1;
      } else {
        window.parent.__ANTI_BOT_TELEMETRY__.untrustedWheelEvents += 1;
      }
    }
  }, { passive: true });
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.fillStyle = '#0f172a';
  ctx.font = '20px sans-serif';
  ctx.fillText('工作经历：2021-2026 电商运营经理', 24, 60);
  ctx.fillText('教育经历：全日制本科 计算机科学与技术', 24, 520);
  ctx.fillText('项目业绩：天猫年销售额增长 120%', 24, 980);
})();
</script>
</body>
</html>
"""


def _find_chrome_executable() -> Path | None:
    """按操作系统查找本机可用的 Chrome 可执行文件。"""
    # macOS 优先检查标准 Applications 目录下的 Google Chrome
    if sys.platform == "darwin":
        candidates = [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ]
    else:
        candidates = [Path(found) for name in ("google-chrome", "chromium", "chrome") if (found := shutil.which(name))]
    # 返回首个存在的浏览器可执行文件路径
    return next((path for path in candidates if path.is_file()), None)


def _free_port() -> int:
    """向本机申请一个临时空闲 TCP 端口。"""
    # 绑定 127.0.0.1:0 获取系统分配的可用端口
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _SimulationHandler(BaseHTTPRequestHandler):
    """提供本地仿真推荐页与两层 iframe 静态内容。"""

    def do_GET(self) -> None:
        # 根据请求路径路由到顶层页、推荐 iframe 或简历 Canvas iframe
        routes = {
            "/web/chat/recommend": TOP_PAGE_HTML,
            "/web/frame/recommend": RECOMMEND_FRAME_HTML,
            "/web/frame/c-resume": RESUME_CANVAS_HTML,
        }
        body = routes.get(self.path)
        if body is None:
            self.send_error(404)
            return
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args) -> None:
        # 屏蔽离线单测期间的 HTTP 访问日志输出
        return


def _wait_cdp_ready(port: int, url_contains: str, timeout: float = 12.0) -> str:
    """轮询本机 Chrome 调试端口直至目标仿真标签页就绪并返回 WebSocket 地址。"""
    # 设置最长等待截止时间
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as response:
                pages = json.loads(response.read().decode("utf-8"))
            for page in pages:
                if page.get("type") == "page" and url_contains in page.get("url", "") and page.get("webSocketDebuggerUrl"):
                    return page["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.25)
    raise TimeoutError("本地无头 Chrome 仿真页启动超时")


def test_anti_bot_simulation_end_to_end(tmp_path: Path, monkeypatch) -> None:
    """在本地 127.0.0.1 仿真页与真实 Chrome 中端到端验收全部反爬探针指标。"""
    # 若环境未安装 Chrome 则跳过该离线浏览器端到端测试
    chrome_path = _find_chrome_executable()
    if chrome_path is None:
        pytest.skip("本机未找到 Chrome 可执行文件")

    # 启动仅监听 127.0.0.1 的本地仿真 HTTP 服务
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SimulationHandler)
    http_port = server.server_port
    server_thread = Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    # 为无头 Chrome 分配独立调试端口与临时用户目录
    debug_port = _free_port()
    profile_dir = tmp_path / "sim-chrome-profile"
    target_url = f"http://127.0.0.1:{http_port}/web/chat/recommend"
    chrome_cmd = [
        str(chrome_path),
        "--headless=new",
        f"--remote-debugging-port={debug_port}",
        "--remote-allow-origins=*",
        f"--user-data-dir={profile_dir}",
        "--window-size=1360,860",
        "--no-first-run",
        "--no-default-browser-check",
        target_url,
    ]
    browser = subprocess.Popen(chrome_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    try:
        # 等待无头 Chrome 加载完成本地仿真推荐页
        websocket_url = _wait_cdp_ready(debug_port, "/web/chat/recommend")
        # 等待双层 iframe 渲染就绪
        time.sleep(0.8)

        # 初始化连接本地临时调试端口的 ChromeDebugClient
        client = ChromeDebugClient(endpoint=f"http://127.0.0.1:{debug_port}")

        # 1. 拟人鼠标点击打开候选人简历详情
        opened = client.open_recommend_candidate("geek-sim-1", url_contains="/web/chat/recommend", strict_identity=True)
        assert opened["opened"] is True
        assert opened["candidateId"] == "geek-sim-1"
        assert opened["method"] == "card_human_mouse_click"
        assert opened.get("bindingToken")

        # 2. 用真实滚轮 + CDP 区域裁剪截屏读取长 Canvas 简历，仅桩替换 OCR 文本识别步骤
        captured_png_headers = []
        monkeypatch.setattr(client, "_find_tesseract", lambda: "mock-tesseract")

        def fake_ocr_segment(segment: dict, tesseract: str) -> dict:
            # 校验每段截屏均为真实合法 PNG 数据（\x89PNG 文件头）
            data_url = str(segment.get("dataUrl") or "")
            raw_bytes = base64.b64decode(data_url.split(",", 1)[1])
            captured_png_headers.append(raw_bytes[:8])
            return {
                "status": "ok",
                "scrollTop": segment.get("scrollTop"),
                "text": f"工作经历\n第{segment.get('scrollTop')}段仿真简历内容",
            }

        monkeypatch.setattr(client, "_ocr_canvas_data_url_segment", fake_ocr_segment)
        ocr = client._capture_recommend_canvas_ocr(websocket_url)
        assert ocr["status"] == "ok"
        assert ocr["segmentCount"] >= 2
        assert all(header == b"\x89PNG\r\n\x1a\n" for header in captured_png_headers)
        positions = ocr["scrollContainer"]["positions"]
        assert positions[0] == 0 and positions[-1] > 0

        # 3. 拟人鼠标点击关闭按钮关闭简历弹窗
        closed = client.close_recommend_detail("/web/chat/recommend")
        assert closed["closed"] is True
        assert closed["verifiedClosed"] is True
        assert closed["method"] == "human_mouse_click"

        # 4. 拟人鼠标点击打招呼按钮并等待按钮文案变为已打招呼
        greeted = client.click_recommend_card_greet("geek-sim-1", url_contains="/web/chat/recommend", allow_live=True)
        assert greeted["clicked"] is True
        assert greeted["greeted"] is True
        assert greeted["status"] == "已打招呼"
        assert greeted["method"] == "card_human_mouse_click"

        # 5. 读取仿真页前端反爬探针遥测数据并逐项硬断言
        telemetry = client._evaluate_json(
            websocket_url,
            "JSON.stringify(document.querySelector('iframe[src*=\"/web/frame/recommend\"]').contentWindow.__ANTI_BOT_TELEMETRY__)",
            timeout=10,
        )
        # 输出仿真探针遥测摘要，便于直观核验每次点击、滚轮与 Canvas 拦截指标
        print("ANTI_BOT_TELEMETRY:", json.dumps(telemetry, ensure_ascii=False))
        # 校验全部 3 次点击（开详情、关详情、打招呼）均为真实可信事件且带轨迹与自然按压时长
        assert [item["kind"] for item in telemetry["clicks"]] == ["open_detail", "close_detail", "greet"]
        for click in telemetry["clicks"]:
            assert click["isTrusted"] is True
            assert click["inBounds"] is True
            assert click["clientX"] > 0 and click["clientY"] > 0
            assert click["recentMoveCount"] >= 4
            assert click["uniqueMovePoints"] >= 4
            assert click["pressDurationMs"] >= 40
        # 校验全程 0 次触发 Canvas 读取敏感 API、0 次合成滚动、0 次 Escape 按键、且有真实滚轮事件
        assert telemetry["canvasReadCalls"] == 0
        assert telemetry["trustedWheelEvents"] >= 3
        assert telemetry["untrustedWheelEvents"] == 0
        assert telemetry["untrustedScrollEvents"] == 0
        assert telemetry["escapeKeyCount"] == 0
    finally:
        # 退出前终止临时无头 Chrome 并关闭本地 HTTP 服务
        browser.terminate()
        try:
            browser.wait(timeout=5)
        except subprocess.TimeoutExpired:
            browser.kill()
        server.shutdown()
        server.server_close()
