from base64 import b64decode
from io import BytesIO
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from boss_agent.job_agent import load_local_llm_env
from boss_agent.resume_agent import _request_json_completion

# 允许上传的岗位 JD 文件后缀集合
SUPPORTED_EXTENSIONS = {".txt", ".md", ".docx", ".xlsx", ".pdf"}

# 判定扫描件或图片型 PDF 的最小有效字符阈值
MIN_PDF_TEXT_CHARS = 20

# 发送给大模型的岗位 JD 最大字符数限制
MAX_JD_PROMPT_CHARS = 12000

# Word XML 命名空间定义
DOCX_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}

# Excel XML 命名空间定义
XLSX_NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

# 大模型拆解岗位 JD 的系统提示词
JD_SYSTEM_PROMPT = (
    "你是资深招聘顾问，负责将岗位 JD 文本拆解为结构化的招聘筛选条件与加分项，并为每条分配权重。\n"
    "要求：\n"
    "1. 严格区分 core_requirements（核心要求/岗位职责与门槛）和 bonus_items（加分项/优先条件）。\n"
    "2. 按 JD 原文条理自然拆分，不设条数上限，每条保持精炼明确、便于逐条核验。\n"
    "3. 为每条分配 1 到 10 的整数权重 weight，体现该条在对应分组中的重要程度。\n"
    "4. 对 core_requirements 每条输出布尔字段 must_pass：仅当 JD 原文明确写明“硬性要求、硬性条件、必须、硬门槛、一票否决、缺一不可”等强约束措辞时设为 true；其余未明确标注硬性/必须的条件一律设为 false。\n"
    "5. 仅输出合法 JSON，格式为："
    '{"core_requirements": [{"text": "条件描述", "weight": 8, "must_pass": true}], "bonus_items": [{"text": "加分项描述", "weight": 6}]}。'
)


def _decode_plain_text(raw_bytes: bytes) -> str:
    # 优先使用 UTF-8（含 BOM）解码纯文本文件
    try:
        return raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        # 兼容中文 Windows 常见的 GB18030 编码文件
        return raw_bytes.decode("gb18030")


def _extract_docx_text(raw_bytes: bytes) -> str:
    # 将 Word 文件作为 ZIP 压缩包读取主文档 XML
    try:
        with ZipFile(BytesIO(raw_bytes)) as archive:
            xml_bytes = archive.read("word/document.xml")
    except (BadZipFile, KeyError) as exc:
        raise ValueError("Word 文件格式损坏或不是有效的 .docx 文档") from exc

    # 解析 XML 树并按段落提取全部文字（涵盖正文与表格单元格）
    root = ET.fromstring(xml_bytes)
    lines: list[str] = []
    for paragraph in root.findall(".//w:p", DOCX_NS):
        parts = [node.text for node in paragraph.findall(".//w:t", DOCX_NS) if node.text]
        line = "".join(parts).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def _extract_xlsx_text(raw_bytes: bytes) -> str:
    # 将 Excel 文件作为 ZIP 压缩包读取共享字符串表和工作表 XML
    try:
        with ZipFile(BytesIO(raw_bytes)) as archive:
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in archive.namelist():
                shared_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                for si in shared_root.findall("s:si", XLSX_NS):
                    text = "".join(t.text for t in si.findall(".//s:t", XLSX_NS) if t.text)
                    shared_strings.append(text)

            # 筛选全部工作表 XML 并按文件名排序
            sheet_names = sorted(
                name for name in archive.namelist()
                if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)
            )
            if not sheet_names:
                raise ValueError("Excel 文件中未找到有效工作表")

            # 逐表逐行提取非空单元格文本
            lines: list[str] = []
            for sheet_name in sheet_names:
                sheet_root = ET.fromstring(archive.read(sheet_name))
                for row in sheet_root.findall(".//s:row", XLSX_NS):
                    cells: list[str] = []
                    for cell in row.findall("s:c", XLSX_NS):
                        cell_type = cell.attrib.get("t", "")
                        if cell_type == "inlineStr":
                            value = "".join(t.text for t in cell.findall(".//s:t", XLSX_NS) if t.text)
                        else:
                            v_node = cell.find("s:v", XLSX_NS)
                            if v_node is None or v_node.text is None:
                                continue
                            raw_value = v_node.text
                            if cell_type == "s":
                                value = shared_strings[int(raw_value)]
                            else:
                                value = raw_value
                        cleaned = value.strip()
                        if cleaned:
                            cells.append(cleaned)
                    if cells:
                        lines.append(" | ".join(cells))
            return "\n".join(lines)
    except BadZipFile as exc:
        raise ValueError("Excel 文件格式损坏或不是有效的 .xlsx 文档") from exc


def _extract_pdf_text(raw_bytes: bytes) -> str:
    # 延迟导入 pypdf，避免未用到 PDF 解析时阻塞服务启动
    from pypdf import PdfReader

    # 逐页读取文字版 PDF 的文本内容
    reader = PdfReader(BytesIO(raw_bytes))
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    text = "\n".join(page for page in pages if page)

    # 统计去空白后的有效字符数，拦截扫描件或图片型 PDF
    effective_chars = len(re.sub(r"\s+", "", text))
    if effective_chars < MIN_PDF_TEXT_CHARS:
        raise ValueError("暂不支持扫描件或图片型 PDF，请上传文字版 PDF 或其他格式")
    return text


def extract_jd_text(filename: str, raw_bytes: bytes) -> str:
    # 校验文件扩展名是否在支持范围内
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError("仅支持上传 Word(.docx)、Excel(.xlsx)、PDF(.pdf)、TXT(.txt)、MD(.md) 文件")

    # 按文件类型分派对应的纯文本提取函数
    if suffix in {".txt", ".md"}:
        text = _decode_plain_text(raw_bytes)
    elif suffix == ".docx":
        text = _extract_docx_text(raw_bytes)
    elif suffix == ".xlsx":
        text = _extract_xlsx_text(raw_bytes)
    else:
        text = _extract_pdf_text(raw_bytes)

    # 清理首尾空白并确认提取结果非空
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("未能从文件中提取到有效岗位 JD 内容")
    return cleaned


def _normalize_items(items: object, *, include_must_pass: bool) -> list[dict]:
    # 过滤并规范化大模型返回的条目列表与权重值
    if not isinstance(items, list):
        return []
    result: list[dict] = []
    for entry in items:
        if not isinstance(entry, dict):
            continue
        text = str(entry.get("text") or "").strip()
        if not text:
            continue
        raw_weight = entry.get("weight", 1)
        weight = max(1, min(10, round(float(raw_weight))))
        item: dict = {"text": text, "weight": weight}
        if include_must_pass:
            # 仅采纳模型显式返回的布尔值 True，未标注硬性要求时默认 False
            item["must_pass"] = entry.get("must_pass") is True
        result.append(item)
    return result


def parse_jd_with_llm(jd_text: str) -> dict:
    # 每次解析前热加载 .env（兼容根目录与 src/.env），避免修改配置后必须重启服务
    load_local_llm_env(override=True)
    api_key = os.environ.get("BOSS_AGENT_LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
    if not api_key:
        raise ValueError("未配置大模型 API Key，请在 .env 或 src/.env 中设置 BOSS_AGENT_LLM_API_KEY")
    model = os.environ.get("BOSS_AGENT_LLM_MODEL") or "gpt-4.1-mini"

    # 组装包含岗位 JD 原文的用户提示词
    user_prompt = (
        "请分析以下单个岗位的 JD 文本，拆解出核心要求和加分项，并为每条分配 1-10 的整数权重：\n\n"
        f"{jd_text[:MAX_JD_PROMPT_CHARS]}"
    )

    # 调用项目现有大模型 JSON 补全通道，并将网络与接口异常转为前端可读提示
    try:
        raw_content = _request_json_completion(
            JD_SYSTEM_PROMPT,
            user_prompt,
            model,
            timeout=60,
            disable_deepseek_thinking=True,
        )
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore").strip()
        raise ValueError(f"大模型接口返回 HTTP {exc.code}：{detail[:200] or exc.reason}") from exc
    except (URLError, TimeoutError) as exc:
        raise ValueError(f"连接大模型接口失败：{exc}") from exc

    # 解析大模型返回的 JSON 文本
    try:
        parsed = json.loads(raw_content)
    except json.JSONDecodeError as exc:
        raise ValueError("大模型返回内容不是合法 JSON，请重试") from exc

    # 规范化核心要求（全部默认非必须满足）与加分项
    core_requirements = _normalize_items(parsed.get("core_requirements"), include_must_pass=True)
    bonus_items = _normalize_items(parsed.get("bonus_items"), include_must_pass=False)
    if not core_requirements and not bonus_items:
        raise ValueError("大模型未能从该文件中识别出有效的岗位要求或加分项")
    return {
        "core_requirements": core_requirements,
        "bonus_items": bonus_items,
    }


def import_jd_file(payload: dict) -> dict:
    # 校验请求体为字典对象
    if not isinstance(payload, dict):
        raise ValueError("导入 JD 请求格式无效")

    # 优先处理前端直接粘贴传入的纯文本 JD
    pasted_text = str(payload.get("text") or "").strip()
    if pasted_text:
        parsed = parse_jd_with_llm(pasted_text)
        return {
            "filename": "粘贴的 JD 文本",
            "extracted_chars": len(pasted_text),
            "core_requirements": parsed["core_requirements"],
            "bonus_items": parsed["bonus_items"],
        }

    # 否则按文件 Base64 上传流程提取文本并交由大模型拆解
    filename = str(payload.get("filename") or "").strip()
    content_base64 = str(payload.get("content_base64") or "").strip()
    if not filename or not content_base64:
        raise ValueError("请粘贴岗位 JD 文本或上传 JD 文件")

    # 解码文件二进制并依次执行文本提取与大模型拆解
    raw_bytes = b64decode(content_base64)
    jd_text = extract_jd_text(filename, raw_bytes)
    parsed = parse_jd_with_llm(jd_text)
    return {
        "filename": filename,
        "extracted_chars": len(jd_text),
        "core_requirements": parsed["core_requirements"],
        "bonus_items": parsed["bonus_items"],
    }
