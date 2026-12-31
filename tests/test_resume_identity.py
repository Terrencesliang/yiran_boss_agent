from unittest.mock import Mock
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from boss_agent.chrome_debug import (
    ChromeDebugClient,
    build_bind_recommend_detail_expression,
    build_close_recommend_detail_expression_v2,
    build_locate_recommend_candidate_expression,
    build_verified_recommend_detail_expression,
)


def test_ocr_is_discarded_when_verified_document_changes(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    before = {"detailCandidateId": "real-1", "captureStatus": "ready",
              "fullDomText": "简历内容", "resumeFrameSrc": "/frame/one", "canvasExpected": True}
    read = Mock(side_effect=[before, before, {**before, "resumeFrameSrc": "/frame/two"}])
    monkeypatch.setattr(client, "_evaluate_json", read)
    monkeypatch.setattr(client, "_wait_recommend_resume_canvas_ready", lambda *args, **kw: {"ready": True})
    monkeypatch.setattr(client, "_augment_resume_with_canvas_ocr", lambda _, resume: {**resume, "ocrText": "原文"})
    result = client.capture_candidate_resume(expected_candidate_id="real-1")
    assert result == {"captureStatus": "detail_changed_during_ocr"}
    assert read.call_count == 3


def test_ocr_succeeds_when_only_dynamic_dom_text_changes(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    before = {"detailCandidateId": "real-1", "captureStatus": "ready",
              "fullDomText": "经历概览\n某大学 本科", "resumeFrameSrc": "/frame/one", "canvasExpected": True}
    after = {**before, "fullDomText": "经历概览\n某大学 本科\n我的沟通进度\n牛人近期回复率低"}
    read = Mock(side_effect=[before, before, after])
    heartbeats = []
    monkeypatch.setattr(client, "_evaluate_json", read)
    monkeypatch.setattr(client, "_wait_recommend_resume_canvas_ready", lambda *args, **kw: {"ready": True})
    monkeypatch.setattr(
        client,
        "_augment_resume_with_canvas_ocr",
        lambda _, resume, on_heartbeat=None: (on_heartbeat and on_heartbeat(), {**resume, "ocrText": "OCR完整简历"})[1],
    )
    result = client.capture_candidate_resume(
        expected_candidate_id="real-1",
        on_heartbeat=lambda: heartbeats.append("beat"),
    )
    assert result["captureStatus"] == "ready"
    assert result["ocrText"] == "OCR完整简历"
    assert "我的沟通进度" in result["fullDomText"]
    assert len(heartbeats) >= 3


def test_capture_recommend_canvas_ocr_concurrent_preserves_order_and_heartbeats(monkeypatch):
    import time

    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "_find_tesseract", lambda: "tesseract")
    monkeypatch.setattr(client, "_evaluate_json", lambda *args, **kw: {
        "found": True,
        "scrollContainer": {"positions": [0, 500, 1000]},
        "segments": [
            {"dataUrl": "data:image/png;base64,s0", "scrollTop": 0, "width": 10, "height": 10},
            {"dataUrl": "data:image/png;base64,s1", "scrollTop": 500, "width": 10, "height": 10},
            {"dataUrl": "data:image/png;base64,s2", "scrollTop": 1000, "width": 10, "height": 10},
        ],
    })

    # 故意让第一屏最慢完成，验证并发执行且最终文本按原屏幕顺序拼接
    delays = {0: 0.08, 500: 0.03, 1000: 0.01}

    def fake_segment(canvas, tesseract):
        top = canvas["scrollTop"]
        time.sleep(delays[top])
        return {"status": "ok", "scrollTop": top, "text": f"段落{top}"}

    heartbeats = []
    monkeypatch.setattr(client, "_ocr_canvas_data_url_segment", fake_segment)
    result = client._capture_recommend_canvas_ocr("ws://mock", on_heartbeat=lambda: heartbeats.append("beat"))
    assert result["status"] == "ok"
    assert [seg["scrollTop"] for seg in result["segments"]] == [0, 500, 1000]
    assert result["text"].index("段落0") < result["text"].index("段落500") < result["text"].index("段落1000")
    assert len(heartbeats) >= 4


def test_collect_propagates_run_cancelled_from_ocr_heartbeat():
    from boss_agent.recommend_preview import CaptureBatch, _collect_current_view

    class RunCancelled(Exception):
        pass

    class StubClient:
        mock_dir = None

        def capture_recommend_candidates(self, **kw):
            return {"candidates": [{"candidateId": "geek-1", "candidateName": "张三"}]}

        def close_recommend_detail(self, url_contains):
            return {"closed": True, "verifiedClosed": True, "after": {"detailOpen": False}}

        def open_recommend_candidate(self, candidate_id, **kw):
            return {"opened": True, "candidateId": candidate_id}

        def capture_candidate_resume(self, url_contains, *, expected_candidate_id=None, on_heartbeat=None):
            if on_heartbeat is not None:
                on_heartbeat()
            return {"captureStatus": "ready"}

    def cancel_on_progress(batch, candidate_id):
        raise RunCancelled("stopped")

    batch = CaptureBatch()
    with pytest.raises(RunCancelled):
        _collect_current_view(StubClient(), batch, budget=1, url_contains="/web/chat/recommend",
                              job_id=None, delay=0, on_progress=cancel_on_progress)


def test_canvas_resumes_with_same_dom_shell_but_distinct_ocr_are_not_marked_repeated():
    from boss_agent.recommend_preview import CaptureBatch, _collect_current_view

    class TwoCanvasClient:
        mock_dir = None

        def capture_recommend_candidates(self, **kw):
            return {"candidates": [
                {"candidateId": "geek-1", "candidateName": "候选人甲"},
                {"candidateId": "geek-2", "candidateName": "候选人乙"},
            ]}

        def close_recommend_detail(self, url_contains):
            return {"closed": True, "verifiedClosed": True, "after": {"detailOpen": False}}

        def open_recommend_candidate(self, candidate_id, **kw):
            return {"opened": True, "candidateId": candidate_id}

        def capture_candidate_resume(self, url_contains, *, expected_candidate_id=None, on_heartbeat=None):
            ocr = (
                "甲某 本科 计算机科学与技术 2021-2025 示例大学"
                if expected_candidate_id == "geek-1"
                else "乙某 本科 软件工程 2020-2024 另一大学"
            )
            return {
                "detailOpen": True,
                "captureStatus": "ready",
                "detailCandidateId": expected_candidate_id,
                "fullDomText": "收藏\n转发\n举报\n不合适\n打招呼",
                "ocrText": ocr,
            }

    batch = CaptureBatch()
    _collect_current_view(TwoCanvasClient(), batch, budget=2, url_contains="/web/chat/recommend", job_id=None, delay=0)
    assert len(batch.observed) == 2
    assert batch.failed == []


def test_canvas_ocr_runs_with_vision_model_without_tesseract_and_circuits_on_429(monkeypatch):
    from urllib.error import HTTPError

    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "deepseek-flash")
    monkeypatch.setenv("BOSS_AGENT_LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("BOSS_AGENT_LLM_API_KEY", "test-key")
    monkeypatch.setattr(client, "_find_tesseract", lambda: "")
    monkeypatch.setattr(client, "_evaluate_json", lambda *args, **kw: {
        "found": True,
        "scrollContainer": {"positions": [0]},
        "segments": [{"dataUrl": "data:image/png;base64,abc", "scrollTop": 0, "width": 10, "height": 10}],
    })
    monkeypatch.setattr(client, "_model_transcribe_image", lambda *args, **kw: "教育经历 某某大学 本科")
    ok_res = client._capture_recommend_canvas_ocr("ws://mock")
    assert ok_res["status"] == "ok"
    assert "某某大学" in ok_res["text"]

    # 验证 429 限流立即熔断，不再发起第二次 HTTP 请求
    calls = []

    def fake_urlopen(request, timeout=45):
        calls.append(request.full_url)
        raise HTTPError(request.full_url, 429, "Too Many Requests", {}, None)

    client2 = ChromeDebugClient("http://127.0.0.1:9222")
    client2._vision_budget = 8
    monkeypatch.setattr("boss_agent.chrome_debug.urlopen", fake_urlopen)
    assert client2._model_transcribe_image("data:image/png;base64,a") == ""
    assert client2._model_transcribe_image("data:image/png;base64,b") == ""
    assert len(calls) == 1
    assert client2._vision_circuit_open is True


@pytest.mark.skipif(not shutil.which("node"), reason="Node executes the browser identity transaction")
def test_card_open_binds_unlabelled_detail_and_rejects_changed_identity(monkeypatch):
    # 候选人卡片只能通过 CDP 点击，允许收起筛选面板。
    locate = build_locate_recommend_candidate_expression(json.dumps("stable-a"), strict_identity=True)
    bind = build_bind_recommend_detail_expression(json.dumps("stable-a"), "binding-test")
    assert ".click()" not in locate.replace("toggle.click();", "", 1)
    script = """
let activeRoots = [], cardId = 'stable-a', domClicks = 0;
const listeners = {};
const rect = () => ({width:200,height:100,top:20,bottom:120,left:20,right:220});
const style = {innerHeight:800,innerWidth:1200,
  getComputedStyle:()=>({display:'block',visibility:'visible'})};
const doc = {defaultView:style,documentElement:{clientWidth:1200,clientHeight:800},body:{},
  querySelector:()=>null,
  querySelectorAll:selector=>selector.includes('.candidate-card-wrap') && selector.includes('li.card-item') ? [card]
    : selector.includes('.resume-common-dialog') ? activeRoots : [],
  elementFromPoint:()=>card,
  addEventListener:(type,handler)=>{listeners[type]=handler;},
  removeEventListener:(type,handler)=>{if(listeners[type]===handler) delete listeners[type];}};
const root = {ownerDocument:doc,isConnected:true,innerText:'教育经历\\n学历：全日制本科',
  getClientRects:()=>[1],contains:other=>other===root,closest:()=>null,matches:()=>false,
  getAttribute:()=>null,querySelectorAll:()=>[]};
const clickable = {getBoundingClientRect:rect,click:()=>{domClicks++;}};
const card = {isConnected:true,ownerDocument:doc,
  innerText:'stable-a candidate card longer than twenty characters',
  getBoundingClientRect:rect,getAttribute:key=>key==='data-geekid'?cardId:null,
  contains:node=>node===card||node===clickable,
  querySelector:selector=>selector.includes('.card-inner')?clickable:null,
  querySelectorAll:()=>[],matches:()=>true,closest:()=>null,scrollIntoView:()=>{}};
globalThis.document=doc;globalThis.window=style;
globalThis.MutationObserver=class {observe(){} disconnect(){}};
globalThis.setTimeout=callback=>callback();
"""
    read = build_verified_recommend_detail_expression("binding-test")
    wrong_token = build_verified_recommend_detail_expression("other-token")
    script += f"""
(async()=>{{
  const located=JSON.parse(await {locate});
  const empty=JSON.parse({bind});
  activeRoots=[root,{{...root,contains:()=>false}}];
  const ambiguous=JSON.parse({bind});
  if(empty.reason!=='detail_not_open'||ambiguous.reason!=='detail_container_ambiguous') throw Error('root count');
  activeRoots=[];
  const query=doc.querySelectorAll;
  const resumeFrame={{...root,closest:()=>root}};
  doc.querySelectorAll=s=>s.includes('c-resume')?[resumeFrame]:query(s);
  const framed=JSON.parse({bind});
  if(!framed.bound) throw Error('resume iframe');
  doc.querySelectorAll=query;
  activeRoots=[root];
  const bound=JSON.parse({bind});
  const read=()=>JSON.parse({read});
  const ready=read();
  const duplicateOpen=JSON.parse(await {locate});
  cardId='changed';const changedCard=read();cardId='stable-a';
  const wrongToken=JSON.parse({wrong_token});
  listeners.click({{target:{{closest:()=>card}}}});
  const invalidated=read();
  doc[Symbol.for('boss-agent.recommend-detail')].invalidated=false;
  activeRoots=[{{...root}}];const replacedRoot=read();activeRoots=[root];
  root.isConnected=false;const disconnected=read();
  console.log(JSON.stringify({{located,bound,ready,duplicateOpen,changedCard,wrongToken,invalidated,replacedRoot,disconnected,domClicks}}));
}})().catch(error=>{{console.error(error);process.exitCode=1;}});
"""
    completed = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    result = json.loads(completed.stdout)
    assert result["domClicks"] == 0
    assert result["located"]["located"] is True
    assert result["located"]["candidateId"] == result["ready"]["detailCandidateId"] == "stable-a"
    assert result["bound"]["bound"] is True
    assert result["ready"]["captureStatus"] == "ready"
    assert result["ready"]["identitySource"] == "verified_card_open"
    assert result["duplicateOpen"]["reason"] == "prior_detail_not_closed"
    for key in ("changedCard", "wrongToken", "invalidated", "replacedRoot", "disconnected"):
        assert result[key]["captureStatus"] == "detail_identity_unverified"
    assert result["changedCard"]["captureReason"] == "candidate_card_changed"
    assert result["invalidated"]["captureReason"] == "binding_invalidated"
    assert result["replacedRoot"]["captureReason"] == "detail_root_changed"


@pytest.mark.skipif(not shutil.which("node"), reason="Node executes the scoped close control")
def test_close_button_uses_outer_resume_root_and_frame_coordinates():
    locate = build_close_recommend_detail_expression_v2(locate_only=True)
    close = build_close_recommend_detail_expression_v2()
    retry = build_close_recommend_detail_expression_v2(retry_same=True)
    script = """
let clicks=0;
const style={getComputedStyle:()=>({display:'block',visibility:'visible'})};
const rect=()=>({width:40,height:40,left:900,top:10});
const doc={defaultView:style,documentElement:{},querySelectorAll:()=>[inner,root]};
const button={className:'close-btn',innerText:'',ownerDocument:doc,getBoundingClientRect:rect,
  click:()=>{clicks++;}};
const root={className:'lib-standard-resume',innerText:'工作经历'+ '经历'.repeat(30),
  ownerDocument:doc,getBoundingClientRect:rect,closest:()=>root,
  querySelectorAll:selector=>selector==='.close-btn'?[button]:[]};
const inner={...root,closest:selector=>selector.includes('.lib-standard-resume')?root:inner,
  querySelectorAll:()=>[]};
globalThis.document={querySelector:()=>({contentDocument:doc,getBoundingClientRect:()=>({left:100,top:90})})};
button.matches=()=>true;
button.isConnected=true;
button.contains=el=>el===button;
doc.elementFromPoint=()=>button;
const frame=document.querySelector();
document.querySelector=()=>frame;
document.elementFromPoint=()=>frame;
""" + f"""
const located=JSON.parse({locate});
const closed=JSON.parse({close});
const retried=JSON.parse({retry});
JSON.parse({locate});
doc.elementFromPoint=()=>root;
const covered=JSON.parse({retry});
doc.elementFromPoint=()=>button;
const stale=JSON.parse({retry});
console.log(JSON.stringify({{located,closed,retried,covered,stale,clicks}}));
"""
    completed = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    result = json.loads(completed.stdout)
    assert result["located"]["method"] == "locate" and not result["located"]["closed"]
    assert result["located"]["button"]["x"] == 1020
    assert result["located"]["button"]["y"] == 120
    assert result["closed"]["closed"] and result["retried"]["closed"]
    assert not result["covered"]["closed"] and not result["stale"]["closed"]
    assert result["clicks"] == 2


@pytest.mark.parametrize("still_open", [True, False])
def test_close_retry_requires_observed_disappearance(monkeypatch, still_open):
    client = ChromeDebugClient("http://localhost")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    monkeypatch.setattr("boss_agent.chrome_debug.time.monotonic", iter(range(100)).__next__)
    monkeypatch.setattr(client, "_dispatch_human_mouse_click", Mock(return_value={"x": 1, "y": 2}))
    monkeypatch.setattr(client, "_dispatch_escape_key", Mock())
    retried = False

    def evaluate(ws, expr, timeout):
        nonlocal retried
        if expr == build_close_recommend_detail_expression_v2(locate_only=True):
            return {"button": {"x": 1, "y": 2}, "retryable": True}
        if expr == build_close_recommend_detail_expression_v2(retry_same=True):
            retried = True
            return {"closed": True}
        return {"detailOpen": not retried or still_open}

    monkeypatch.setattr(client, "_evaluate_json", evaluate)
    result = client.close_recommend_detail()
    assert retried and result["verifiedClosed"] is not still_open


def test_focus_emulation_is_scoped_to_a_releasable_debug_session(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    socket = Mock()
    monkeypatch.setattr("boss_agent.chrome_debug.create_connection", Mock(return_value=socket))
    send = Mock(return_value={"result": {}})
    monkeypatch.setattr(client, "_send_cdp_command", send)
    client.activate_recommend_page("/recommend")
    assert [call.args[1] for call in send.call_args_list] == ["Page.bringToFront", "Emulation.setFocusEmulationEnabled"]
    socket.close.assert_not_called()
    client.release_recommend_page()
    client.release_recommend_page()
    socket.close.assert_called_once()


def test_capture_recommend_canvas_ocr_pipelines_ocr_during_scrolling(monkeypatch):
    import threading
    import time

    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "_find_tesseract", lambda: "tesseract")
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)

    views = iter([
        {
            "found": True,
            "width": 800,
            "height": 1200,
            "clip": {"x": 300.0, "y": 100.0, "width": 700.0, "height": 500.0},
            "scrollContainer": {
                "scrollTop": 0,
                "scrollHeight": 900,
                "clientHeight": 500,
                "wheelTarget": {"x": 650.0, "y": 350.0, "width": 700.0, "height": 500.0},
            },
        },
        {
            "found": True,
            "width": 800,
            "height": 1200,
            "clip": {"x": 300.0, "y": 100.0, "width": 700.0, "height": 500.0},
            "scrollContainer": {
                "scrollTop": 400,
                "scrollHeight": 900,
                "clientHeight": 500,
                "wheelTarget": {"x": 650.0, "y": 350.0, "width": 700.0, "height": 500.0},
            },
        },
    ])
    monkeypatch.setattr(client, "_evaluate_json", lambda *args, **kw: next(views))
    shot_count = 0

    def fake_clip(ws, clip, scale=1.0):
        nonlocal shot_count
        idx = shot_count
        shot_count += 1
        return f"data:image/png;base64,seg{idx}"

    monkeypatch.setattr(client, "_capture_clip_screenshot", fake_clip)

    first_ocr_started = threading.Event()
    saw_overlap_during_wheel = False

    def fake_wheel(ws, x, y, delta_y, width=0.0, height=0.0):
        nonlocal saw_overlap_during_wheel
        if delta_y > 0:
            saw_overlap_during_wheel = first_ocr_started.wait(timeout=1.0)

    monkeypatch.setattr(client, "_dispatch_human_mouse_wheel", fake_wheel)

    def fake_ocr(segment, tesseract):
        top = segment["scrollTop"]
        if top == 0:
            first_ocr_started.set()
            time.sleep(0.05)
        return {"status": "ok", "scrollTop": top, "text": f"流水线段{top}"}

    monkeypatch.setattr(client, "_ocr_canvas_data_url_segment", fake_ocr)
    result = client._capture_recommend_canvas_ocr("ws://mock")

    assert saw_overlap_during_wheel is True
    assert result["status"] == "ok"
    assert result["scrollContainer"]["reachedBottom"] is True
    assert result["text"].index("流水线段0") < result["text"].index("流水线段400")


def test_vision_ocr_allows_deepseek_by_default_respects_disable_flag_and_persists_400_circuit(monkeypatch):
    from urllib.error import HTTPError

    ChromeDebugClient._UNSUPPORTED_VISION_ENDPOINTS.clear()
    calls = []

    def fake_urlopen(request, timeout=45):
        calls.append(request.full_url)
        raise HTTPError(request.full_url, 400, "Bad Request", {}, None)

    monkeypatch.setattr("boss_agent.chrome_debug.urlopen", fake_urlopen)
    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "deepseek-flash")
    monkeypatch.setenv("BOSS_AGENT_LLM_API_KEY", "test-key")
    monkeypatch.delenv("BOSS_VISION_OCR_ENABLED", raising=False)

    try:
        # DeepSeek Flash 支持视觉输入，默认允许走视觉 OCR
        monkeypatch.setenv("BOSS_AGENT_LLM_BASE_URL", "https://api.deepseek.com")
        client = ChromeDebugClient("http://127.0.0.1:9222")
        client._vision_budget = 8
        assert client._has_vision_model_config() is True

        # 显式关闭开关对任意端点生效，直接跳过视觉请求
        monkeypatch.setenv("BOSS_VISION_OCR_ENABLED", "0")
        assert client._has_vision_model_config() is False
        assert client._model_transcribe_image("data:image/png;base64,a") == ""
        assert calls == []

        # 实际返回 400 后跨实例永久熔断，后续简历自动降级到本地 Tesseract
        monkeypatch.delenv("BOSS_VISION_OCR_ENABLED", raising=False)
        monkeypatch.setenv("BOSS_AGENT_LLM_BASE_URL", "https://api.custom-text.test/v1")
        client1 = ChromeDebugClient("http://127.0.0.1:9222")
        client1._vision_budget = 8
        assert client1._model_transcribe_image("data:image/png;base64,a") == ""
        assert len(calls) == 1

        client2 = ChromeDebugClient("http://127.0.0.1:9222")
        monkeypatch.setattr(client2, "_find_tesseract", lambda: "tesseract")
        monkeypatch.setattr(client2, "_evaluate_json", lambda *args, **kw: {
            "found": True,
            "scrollContainer": {"positions": [0]},
            "segments": [{"dataUrl": "data:image/png;base64,YWJj", "scrollTop": 0, "width": 10, "height": 10}],
        })
        monkeypatch.setattr(
            "boss_agent.chrome_debug.subprocess.run",
            lambda *args, **kw: SimpleNamespace(returncode=0, stdout="教育经历 本科".encode("utf-8"), stderr=b""),
        )
        res = client2._capture_recommend_canvas_ocr("ws://mock")
        assert res["status"] == "ok"
        assert res["text"] == "教育经历本科"
        assert len(calls) == 1
    finally:
        ChromeDebugClient._UNSUPPORTED_VISION_ENDPOINTS.clear()


def test_prepare_tesseract_image_bytes_downscales_and_grayscales():
    from io import BytesIO
    from PIL import Image

    raw = BytesIO()
    Image.new("RGBA", (2000, 1000), (255, 128, 64, 255)).save(raw, format="PNG")
    prepared_bytes = ChromeDebugClient._prepare_tesseract_image_bytes(raw.getvalue())

    with Image.open(BytesIO(prepared_bytes)) as img:
        assert img.mode == "L"
        assert img.size == (1400, 700)

    bad_bytes = b"not-a-png"
    assert ChromeDebugClient._prepare_tesseract_image_bytes(bad_bytes) == bad_bytes


def test_vision_ocr_default_priority_jpeg_compression_and_tesseract_fallback(monkeypatch):
    import base64
    from io import BytesIO
    from PIL import Image

    # 校验高分屏 RGBA PNG 会被转为白底、降采样至 1280 宽的 JPEG Data URL，显著减小上传体积
    raw = BytesIO()
    img = Image.new("RGBA", (2000, 1000), (245, 245, 245, 255))
    for x in range(0, 2000, 40):
        img.putpixel((x, 500), (x % 255, (x * 3) % 255, 80, 255))
    img.save(raw, format="PNG")
    png_data_url = "data:image/png;base64," + base64.b64encode(raw.getvalue()).decode("ascii")
    jpeg_data_url = ChromeDebugClient._prepare_vision_image_data_url(png_data_url)
    assert jpeg_data_url.startswith("data:image/jpeg;base64,")
    jpeg_bytes = base64.b64decode(jpeg_data_url.split(",", 1)[1])
    with Image.open(BytesIO(jpeg_bytes)) as converted:
        assert converted.format == "JPEG"
        assert converted.mode == "RGB"
        assert converted.size == (1280, 640)
    assert len(jpeg_data_url) < len(png_data_url)

    bad_url = "data:image/png;base64,not-valid-base64!!!"
    assert ChromeDebugClient._prepare_vision_image_data_url(bad_url) == bad_url

    # 校验默认优先调用视觉模型，视觉返回空串时自动降级到本地 Tesseract
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "deepseek-flash")
    monkeypatch.setenv("BOSS_AGENT_LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("BOSS_AGENT_LLM_API_KEY", "test-key")
    monkeypatch.delenv("BOSS_VISION_OCR_ENABLED", raising=False)

    vision_reply = {"text": "DeepSeek视觉转写"}
    vision_calls = []
    monkeypatch.setattr(
        client,
        "_model_transcribe_image",
        lambda *args, **kw: (vision_calls.append(args), vision_reply["text"])[1],
    )
    monkeypatch.setattr(
        "boss_agent.chrome_debug.subprocess.run",
        lambda *args, **kw: SimpleNamespace(returncode=0, stdout="本地Tesseract文本".encode("utf-8"), stderr=b""),
    )

    seg = {"dataUrl": "data:image/png;base64,YWJj", "scrollTop": 0, "width": 10, "height": 10}
    default_res = client._ocr_canvas_data_url_segment(seg, tesseract="tesseract")
    assert default_res["status"] == "ok"
    assert default_res["text"] == "DeepSeek视觉转写"
    assert default_res.get("vision") is True
    assert len(vision_calls) == 1

    # 视觉返回空串（如失败或触发熔断）时自动降级 Tesseract
    vision_reply["text"] = ""
    fallback_res = client._ocr_canvas_data_url_segment(seg, tesseract="tesseract")
    assert fallback_res["status"] == "ok"
    assert fallback_res["text"] == "本地Tesseract文本"
    assert len(vision_calls) == 2
