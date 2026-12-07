#!/usr/bin/env bash
# 开启严格模式，遇到错误、未定义变量或管道失败时立即中止
set -euo pipefail

# 定义默认操作与运行参数
ACTION="start"
ACTION_SET=0
DEMO=0
NO_OPEN=0
SETUP_ONLY=0
PORT=""
CONDA_ENV="${BOSS_CONDA_ENV:-}"

# 输出命令行参数说明
usage() {
    cat <<'EOF'
用法:
  ./start-workbench.sh [start] [选项]
  ./start-workbench.sh stop [--demo] [--port <端口>]

命令:
  start           启动工作台（默认命令，可省略）
  stop            停止工作台

选项:
  --demo          启动离线演示模式（默认端口 8767）
  --no-open       启动后不自动打开浏览器
  --setup-only    仅检查并准备本机运行环境，不启动服务
  --port <端口>   指定监听端口（1-65535，默认连接模式 8766 / 演示模式 8767）
  -h, --help      显示帮助信息

环境变量:
  BOSS_PYTHON     显式指定 Python 3.12+ 可执行文件路径（直接复用，不新建 .venv）
  BOSS_CONDA_ENV  显式指定 Conda 环境名称（直接复用，不新建 .venv）
EOF
}

# 解析命令行参数
while [[ $# -gt 0 ]]; do
    case "$1" in
        start|stop)
            # 拦截重复指定的启停子命令
            if [[ "$ACTION_SET" -eq 1 ]]; then
                echo "错误: 不能同时指定多个命令" >&2
                usage >&2
                exit 1
            fi
            ACTION="$1"
            ACTION_SET=1
            shift
            ;;
        --demo)
            # 启用离线演示模式
            DEMO=1
            shift
            ;;
        --no-open)
            # 禁用启动后自动拉起浏览器
            NO_OPEN=1
            shift
            ;;
        --setup-only)
            # 仅执行环境检测与自动补齐
            SETUP_ONLY=1
            shift
            ;;
        --port)
            # 校验并读取自定义监听端口
            if [[ $# -lt 2 ]]; then
                echo "错误: --port 需要提供端口号" >&2
                exit 1
            fi
            PORT="$2"
            shift 2
            ;;
        -h|--help)
            # 输出帮助信息后正常退出
            usage
            exit 0
            ;;
        *)
            # 拦截未知命令行参数
            echo "错误: 未知参数 $1" >&2
            usage >&2
            exit 1
            ;;
    esac
done

# 校验 stop 子命令不混用启动专用选项
if [[ "$ACTION" == "stop" && ( "$NO_OPEN" -eq 1 || "$SETUP_ONLY" -eq 1 ) ]]; then
    echo "错误: stop 命令不支持 --no-open 或 --setup-only" >&2
    usage >&2
    exit 1
fi

# 未显式指定端口时按运行模式分配默认端口
if [[ -z "$PORT" ]]; then
    if [[ "$DEMO" -eq 1 ]]; then
        PORT=8767
    else
        PORT=8766
    fi
fi

# 校验端口号为 1 至 65535 的合法整数
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
    echo "错误: 端口必须是 1 到 65535 之间的整数，当前为: $PORT" >&2
    exit 1
fi

# 解析项目根目录、服务端入口与本地访问地址
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER="$SCRIPT_DIR/recruitment-workbench/server.py"
VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
URL="http://127.0.0.1:$PORT"

# 按模式确定运行时目录与 PID 记录文件路径
if [[ "$DEMO" -eq 1 ]]; then
    RUNTIME_DIR="$SCRIPT_DIR/recruitment-workbench/.demo-runtime"
else
    RUNTIME_DIR="$SCRIPT_DIR/recruitment-workbench/.runtime"
fi
PID_FILE="$RUNTIME_DIR/launcher-$PORT.pid"

# 校验 PID 是否归属当前项目目标端口的工作台进程
is_expected_workbench_process() {
    local pid="$1"
    local process_command
    process_command="$(ps -p "$pid" -o command= 2>/dev/null || true)"
    [[ -n "$process_command" ]] \
        && [[ "$process_command" == *"$SERVER"* ]] \
        && [[ " $process_command " == *" --port $PORT "* ]]
}

# 按 PID 文件安全停止工作台，超时后强制终止
stop_workbench() {
    if [[ ! -f "$PID_FILE" ]]; then
        echo "工作台未运行: $URL"
        return 0
    fi

    local worker_pid
    worker_pid="$(<"$PID_FILE")"
    if ! [[ "$worker_pid" =~ ^[0-9]+$ ]]; then
        rm -f "$PID_FILE"
        echo "已清理无效 PID 文件: $PID_FILE"
        return 0
    fi

    if ! kill -0 "$worker_pid" 2>/dev/null; then
        rm -f "$PID_FILE"
        echo "工作台已停止，已清理过期 PID 文件: $URL"
        return 0
    fi

    if ! is_expected_workbench_process "$worker_pid"; then
        rm -f "$PID_FILE"
        echo "错误: PID $worker_pid 不是当前工作台进程，已清理 PID 文件且未终止该进程。" >&2
        return 1
    fi

    echo "正在停止工作台: $URL (PID $worker_pid)"
    kill "$worker_pid"

    local deadline
    deadline=$(( $(date +%s) + 5 ))
    while kill -0 "$worker_pid" 2>/dev/null && (( $(date +%s) < deadline )); do
        sleep 0.2
    done

    if kill -0 "$worker_pid" 2>/dev/null; then
        echo "工作台未在 5 秒内退出，正在强制停止..."
        kill -KILL "$worker_pid" 2>/dev/null || true
    fi

    rm -f "$PID_FILE"
    echo "工作台已停止: $URL"
}

# 停止命令直接执行并退出，跳过环境检测
if [[ "$ACTION" == "stop" ]]; then
    stop_workbench
    exit $?
fi

# 将 Homebrew 与用户本地可执行目录补充到 PATH，适配访达双击的非登录 Shell
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"

# 校验指定解释器是否为可用的 Python 3.12+
is_python_312_plus() {
    local candidate="$1"
    [[ -x "$candidate" ]] \
        && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null
}

# 查找本机 Homebrew 可执行文件
find_brew() {
    if command -v brew >/dev/null 2>&1; then
        command -v brew
        return 0
    fi
    local candidate
    for candidate in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [[ -x "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# 在常见 Conda 根目录中查找显式指定环境的 Python 3.12+
find_conda_python() {
    local env_name="$1"
    local candidates=(
        "/opt/miniconda3/envs/$env_name/bin/python"
        "$HOME/miniconda3/envs/$env_name/bin/python"
        "/opt/anaconda3/envs/$env_name/bin/python"
        "$HOME/anaconda3/envs/$env_name/bin/python"
    )
    if command -v conda >/dev/null 2>&1; then
        local conda_base
        conda_base="$(conda info --base 2>/dev/null || true)"
        if [[ -n "$conda_base" ]]; then
            candidates+=("$conda_base/envs/$env_name/bin/python")
        fi
    fi
    local candidate
    for candidate in "${candidates[@]}"; do
        if is_python_312_plus "$candidate"; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# 探测本机已有的基础 Python 3.12+ 解释器，用于首次创建 .venv
find_system_python() {
    local candidates=()
    local cmd_name
    for cmd_name in python3.13 python3.12 python3; do
        if command -v "$cmd_name" >/dev/null 2>&1; then
            candidates+=("$(command -v "$cmd_name")")
        fi
    done
    candidates+=(
        "/opt/homebrew/opt/python@3.13/bin/python3.13"
        "/opt/homebrew/opt/python@3.12/bin/python3.12"
        "/opt/homebrew/bin/python3.13"
        "/opt/homebrew/bin/python3.12"
        "/opt/homebrew/bin/python3"
        "/usr/local/bin/python3.13"
        "/usr/local/bin/python3.12"
        "/usr/local/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3"
        "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"
    )
    local candidate
    for candidate in "${candidates[@]}"; do
        if is_python_312_plus "$candidate"; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# 优先复用已有 Python 环境，缺失时自动安装 Python 3.12 并创建项目 .venv
ensure_python_environment() {
    # 1. 显式指定 BOSS_PYTHON 时直接复用
    if [[ -n "${BOSS_PYTHON:-}" ]]; then
        if is_python_312_plus "$BOSS_PYTHON"; then
            PYTHON="$BOSS_PYTHON"
            USING_PROJECT_VENV=0
            echo "复用指定的 Python 环境: $PYTHON"
            return 0
        fi
        echo "错误: BOSS_PYTHON 不可执行或版本低于 3.12: $BOSS_PYTHON" >&2
        exit 1
    fi

    # 2. 显式指定 BOSS_CONDA_ENV 时直接复用该 Conda 环境
    if [[ -n "$CONDA_ENV" ]]; then
        local conda_py
        conda_py="$(find_conda_python "$CONDA_ENV" || true)"
        if [[ -n "$conda_py" ]]; then
            PYTHON="$conda_py"
            USING_PROJECT_VENV=0
            echo "复用 Conda 环境 ($CONDA_ENV): $PYTHON"
            return 0
        fi
        echo "错误: 未找到 Conda 环境 '$CONDA_ENV' 中的 Python 3.12+ 解释器。" >&2
        exit 1
    fi

    # 3. 优先复用项目目录下已就绪的 .venv，不重复新建
    if is_python_312_plus "$VENV_PYTHON"; then
        PYTHON="$VENV_PYTHON"
        USING_PROJECT_VENV=1
        echo "复用项目已有虚拟环境: $PYTHON"
        return 0
    fi

    # 4. 本机已有 Python 3.12+ 时直接创建项目 .venv
    local base_python
    base_python="$(find_system_python || true)"
    if [[ -n "$base_python" ]]; then
        echo "正在使用本机 Python 创建项目虚拟环境 (.venv): $base_python"
        "$base_python" -m venv "$VENV_DIR"
        PYTHON="$VENV_PYTHON"
        USING_PROJECT_VENV=1
        return 0
    fi

    # 5. 无可用 Python 3.12+ 时优先尝试通过 Homebrew 安装
    local brew_bin
    brew_bin="$(find_brew || true)"
    if [[ -n "$brew_bin" ]]; then
        echo "未检测到 Python 3.12+，正在通过 Homebrew 自动安装 python@3.12..."
        "$brew_bin" install python@3.12
        base_python="$(find_system_python || true)"
        if [[ -n "$base_python" ]]; then
            "$base_python" -m venv "$VENV_DIR"
            PYTHON="$VENV_PYTHON"
            USING_PROJECT_VENV=1
            return 0
        fi
    fi

    # 6. 既无 Python 3.12+ 又无 Homebrew 时，自动安装 uv 下载独立版 Python 3.12 并创建 .venv
    local uv_bin
    uv_bin="$(command -v uv || true)"
    if [[ -z "$uv_bin" ]]; then
        echo "未检测到 Python 3.12+，正在自动下载独立 Python 管理工具 uv..."
        curl -LsSf https://astral.sh/uv/install.sh | sh
        export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
        uv_bin="$(command -v uv || true)"
    fi
    if [[ -z "$uv_bin" ]]; then
        echo "错误: 自动准备 Python 3.12 失败，请安装 Python 3.12+ 后重试。" >&2
        exit 1
    fi
    echo "正在通过 uv 自动下载 Python 3.12 并创建项目虚拟环境 (.venv)..."
    "$uv_bin" venv --python 3.12 --seed "$VENV_DIR"
    PYTHON="$VENV_PYTHON"
    USING_PROJECT_VENV=1
}

# 计算依赖配置文件指纹，用于判断是否需要重新安装 Python 依赖
compute_deps_fingerprint() {
    shasum -a 256 "$SCRIPT_DIR/pyproject.toml" | awk '{print $1}'
}

# 校验核心 Python 运行时依赖是否已全部就绪
python_dependencies_ready() {
    "$PYTHON" -c '
import sys
from importlib.util import find_spec
required = ("websocket", "pypdf", "boss_agent")
sys.exit(0 if all(find_spec(name) is not None for name in required) else 1)
' 2>/dev/null
}

# 按指纹与模块完整性复用或增量安装项目依赖，支持国内镜像源兜底
ensure_python_dependencies() {
    local current_hash
    current_hash="$(compute_deps_fingerprint)"
    local stamp_file
    if [[ "$USING_PROJECT_VENV" -eq 1 ]]; then
        stamp_file="$VENV_DIR/.boss-deps.sha256"
    else
        mkdir -p "$RUNTIME_DIR"
        local env_key
        env_key="$(printf '%s' "$PYTHON" | shasum -a 256 | awk '{print $1}')"
        stamp_file="$RUNTIME_DIR/.boss-deps-$env_key.sha256"
    fi

    # 指纹一致且核心依赖完整时直接复用，跳过安装
    if [[ -f "$stamp_file" ]] \
        && [[ "$(<"$stamp_file")" == "$current_hash" ]] \
        && python_dependencies_ready; then
        echo "Python 依赖已就绪，直接复用。"
        return 0
    fi

    echo "正在安装或更新项目 Python 依赖..."
    if ! "$PYTHON" -m pip --version >/dev/null 2>&1; then
        "$PYTHON" -m ensurepip --upgrade
    fi

    # 优先使用默认源安装，失败后自动回退清华 PyPI 镜像源
    if ! "$PYTHON" -m pip install -e "$SCRIPT_DIR"; then
        echo "默认 PyPI 源安装失败，正在切换国内镜像源重试..."
        "$PYTHON" -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -e "$SCRIPT_DIR"
    fi

    # 再次核验依赖完整性并写入指纹，供下次启动直接复用
    if ! python_dependencies_ready; then
        echo "错误: 项目依赖安装后仍缺少必要模块 (websocket / pypdf / boss_agent)。" >&2
        exit 1
    fi
    printf '%s\n' "$current_hash" >"$stamp_file"
}

# 检查本机是否已安装 Google Chrome
find_chrome() {
    local candidate
    for candidate in \
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
        "$HOME/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"; do
        if [[ -x "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# 优先复用已有 Chrome，缺失时自动通过 Homebrew 或官方 DMG 安装
ensure_chrome() {
    if find_chrome >/dev/null 2>&1; then
        echo "Chrome 已就绪，直接复用。"
        return 0
    fi

    local brew_bin
    brew_bin="$(find_brew || true)"
    if [[ -n "$brew_bin" ]]; then
        echo "未检测到 Google Chrome，正在通过 Homebrew 自动安装..."
        if "$brew_bin" install --cask google-chrome && find_chrome >/dev/null 2>&1; then
            echo "Chrome 自动安装完成。"
            return 0
        fi
    fi

    # 无 Homebrew 或 brew 安装失败时，直接下载官方通用 DMG 并安装到应用程序目录
    echo "正在下载 Google Chrome 官方安装包..."
    local dmg_path="/tmp/boss-agent-googlechrome.dmg"
    if [[ ! -s "$dmg_path" ]]; then
        local dmg_tmp="${dmg_path}.download"
        curl -fL --retry 2 --connect-timeout 15 \
            "https://dl.google.com/chrome/mac/universal/stable/GGRO/googlechrome.dmg" \
            -o "$dmg_tmp"
        mv -f "$dmg_tmp" "$dmg_path"
    fi

    local mount_point="/tmp/boss-agent-chrome-mount"
    mkdir -p "$mount_point"
    hdiutil attach -nobrowse -quiet -mountpoint "$mount_point" "$dmg_path"

    # 优先装入系统 Applications，无写权限时装入用户 Applications（无需管理员密码）
    local target_dir="/Applications"
    if [[ ! -w "$target_dir" ]]; then
        target_dir="$HOME/Applications"
        mkdir -p "$target_dir"
    fi
    echo "正在安装 Google Chrome 到 $target_dir ..."
    cp -R "$mount_point/Google Chrome.app" "$target_dir/"
    hdiutil detach -quiet "$mount_point" || true
    rmdir "$mount_point" 2>/dev/null || true

    if find_chrome >/dev/null 2>&1; then
        echo "Chrome 自动安装完成。"
        return 0
    fi
    return 1
}

# 查找本机 Tesseract 可执行文件
find_tesseract() {
    if [[ -n "${BOSS_TESSERACT_EXE:-}" && -x "${BOSS_TESSERACT_EXE}" ]]; then
        echo "$BOSS_TESSERACT_EXE"
        return 0
    fi
    if command -v tesseract >/dev/null 2>&1; then
        command -v tesseract
        return 0
    fi
    local candidate
    for candidate in /opt/homebrew/bin/tesseract /usr/local/bin/tesseract; do
        if [[ -x "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# 校验指定目录或默认目录是否同时存在中英文 OCR 语言包
has_required_ocr_langs() {
    local ocr_bin="$1"
    local data_dir="${2:-}"
    local langs
    if [[ -n "$data_dir" ]]; then
        langs="$("$ocr_bin" --list-langs --tessdata-dir "$data_dir" 2>/dev/null || true)"
    else
        langs="$("$ocr_bin" --list-langs 2>/dev/null || true)"
    fi
    grep -qx 'chi_sim' <<<"$langs" && grep -qx 'eng' <<<"$langs"
}

# 下载单个 OCR 语言包文件，支持主源与国内镜像兜底并复用已下载文件
download_ocr_language_file() {
    local language="$1"
    local target_path="$2"
    if [[ -s "$target_path" ]]; then
        return 0
    fi
    local temp_path="${target_path}.download"
    local urls=(
        "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/${language}.traineddata"
        "https://gh-proxy.com/https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/${language}.traineddata"
    )
    local url
    for url in "${urls[@]}"; do
        if curl -fL --retry 2 --connect-timeout 15 --max-time 90 "$url" -o "$temp_path" 2>/dev/null; then
            mv -f "$temp_path" "$target_path"
            return 0
        fi
    done
    rm -f "$temp_path"
    return 1
}

# 优先复用本机 Tesseract 与中英文语言包，缺失时自动补齐
initialize_ocr() {
    local ocr_bin
    ocr_bin="$(find_tesseract || true)"
    if [[ -z "$ocr_bin" ]]; then
        local brew_bin
        brew_bin="$(find_brew || true)"
        if [[ -z "$brew_bin" ]]; then
            echo "未检测到 Tesseract 且未安装 Homebrew，跳过自动安装（可先安装 Homebrew 后执行 brew install tesseract tesseract-lang）。" >&2
            return 1
        fi
        echo "正在通过 Homebrew 安装 tesseract 与 tesseract-lang..."
        "$brew_bin" install tesseract tesseract-lang
        ocr_bin="$(find_tesseract || true)"
        if [[ -z "$ocr_bin" ]]; then
            echo "Tesseract 安装完成，但未能定位可执行文件。" >&2
            return 1
        fi
    fi

    # 导出给后端子进程，确保在线简历画布识别命中本机 Tesseract
    export BOSS_TESSERACT_EXE="$ocr_bin"

    # 系统默认语言包完整时直接复用
    if has_required_ocr_langs "$ocr_bin"; then
        return 0
    fi

    # 检查项目本地缓存语言包目录，已下载过则直接复用
    local local_tessdata="$VENV_DIR/tessdata"
    if [[ -d "$local_tessdata" ]] && has_required_ocr_langs "$ocr_bin" "$local_tessdata"; then
        export TESSDATA_PREFIX="$local_tessdata"
        return 0
    fi

    # 优先使用 Homebrew 补齐语言包，否则下载到项目本地缓存目录
    local brew_bin
    brew_bin="$(find_brew || true)"
    if [[ -n "$brew_bin" ]]; then
        echo "检测到缺少中文 OCR 语言包，正在通过 Homebrew 补装 tesseract-lang..."
        "$brew_bin" install tesseract-lang || true
        if has_required_ocr_langs "$ocr_bin"; then
            return 0
        fi
    fi

    mkdir -p "$local_tessdata"
    echo "正在下载 OCR 中英文语言包到本地缓存..."
    download_ocr_language_file "chi_sim" "$local_tessdata/chi_sim.traineddata"
    download_ocr_language_file "eng" "$local_tessdata/eng.traineddata"
    if has_required_ocr_langs "$ocr_bin" "$local_tessdata"; then
        export TESSDATA_PREFIX="$local_tessdata"
        return 0
    fi
    return 1
}

# 查询目标端口上是否已有运行中的本工作台实例，并输出其 demo 状态
get_workbench_demo_mode() {
    local response
    response="$(curl --silent --show-error --fail --noproxy '*' --max-time 2 "$URL/api/workspace" 2>/dev/null || true)"
    if [[ -z "$response" ]]; then
        return 1
    fi
    "$PYTHON" - "$response" <<'PY'
import json
import sys

# 解析健康接口响应并确认归属当前工作台服务
data = json.loads(sys.argv[1])
if "configured_parser" in data and "demo" in data:
    print("1" if data["demo"] else "0")
else:
    sys.exit(1)
PY
}

# 输出访问地址并在允许时自动打开默认浏览器
open_workbench() {
    echo "工作台已就绪: $URL"
    if [[ "$NO_OPEN" -eq 0 ]]; then
        open "$URL"
    fi
}

# 检测 .env 中缺失的大模型配置字段
get_missing_model_fields() {
    "$PYTHON" - "$SCRIPT_DIR" <<'PY'
import os
import sys
from pathlib import Path

# 载入本地 .env 并核查模型名与密钥是否就绪
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "src"))
from boss_agent.job_agent import load_local_llm_env

load_local_llm_env(root / ".env", override=True)
missing = []
if not os.environ.get("BOSS_AGENT_LLM_MODEL", "").strip():
    missing.append("BOSS_AGENT_LLM_MODEL")
if not any(os.environ.get(key, "").strip() for key in ("BOSS_AGENT_LLM_API_KEY", "OPENAI_API_KEY")):
    missing.append("BOSS_AGENT_LLM_API_KEY")
if missing:
    print(", ".join(missing))
PY
}

# 校验或交互式引导填写 .env 大模型配置，已配置时直接复用
ensure_model_configuration() {
    local missing
    missing="$(get_missing_model_fields)"
    if [[ -z "$missing" ]]; then
        echo "模型配置已就绪，直接复用。"
        return 0
    fi

    # 交互终端下提供一步式中文引导，回车可直接跳过
    if [[ -t 0 ]]; then
        echo ""
        echo "检测到尚未配置 AI 模型参数（缺少: $missing）。"
        echo "可直接在此输入完成配置，或直接按回车跳过（稍后可在项目 .env 文件中补充）。"
        local input_base_url input_model input_api_key
        read -r -p "接口地址 BOSS_AGENT_LLM_BASE_URL (可回车留空): " input_base_url
        read -r -p "模型名称 BOSS_AGENT_LLM_MODEL (例如 gpt-4o-mini，回车跳过): " input_model
        if [[ -n "$input_model" ]]; then
            read -r -s -p "接口密钥 BOSS_AGENT_LLM_API_KEY (输入时不显示字符): " input_api_key
            echo ""
            if [[ -n "$input_api_key" ]]; then
                local env_file="$SCRIPT_DIR/.env"
                {
                    if [[ -n "$input_base_url" ]]; then
                        printf 'BOSS_AGENT_LLM_BASE_URL=%s\n' "$input_base_url"
                    fi
                    printf 'BOSS_AGENT_LLM_MODEL=%s\n' "$input_model"
                    printf 'BOSS_AGENT_LLM_API_KEY=%s\n' "$input_api_key"
                } >>"$env_file"
                echo "已写入配置到: $env_file"
                if [[ -z "$(get_missing_model_fields)" ]]; then
                    echo "模型配置已就绪。"
                    return 0
                fi
            fi
        fi
    fi

    echo "警告: 尚未配置 $missing，AI 解析与筛选功能需先在 $SCRIPT_DIR/.env 中补全后再使用。" >&2
    return 1
}

# 第一步：准备或复用 Python 3.12+ 运行环境
ensure_python_environment

# 第二步：非仅初始化模式下，优先检查目标端口是否已有同模式工作台在运行并直接复用
if [[ "$SETUP_ONLY" -eq 0 ]]; then
    EXISTING_DEMO="$(get_workbench_demo_mode || true)"
    if [[ -n "$EXISTING_DEMO" ]]; then
        if [[ "$EXISTING_DEMO" != "$DEMO" ]]; then
            echo "错误: 端口 $PORT 已被其他模式的工作台占用，请先停止或通过 --port 指定其他端口。" >&2
            exit 1
        fi
        echo "检测到工作台已在运行，直接复用现有服务。"
        open_workbench
        exit 0
    fi

    # 检测端口是否被其他非工作台进程占用
    if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
        echo "错误: 端口 $PORT 已被其他进程占用，请通过 --port 指定其他端口。" >&2
        exit 1
    fi
fi

# 第三步：按指纹复用或安装项目 Python 依赖，并验证服务端入口可正常加载
ensure_python_dependencies
"$PYTHON" "$SERVER" --help >/dev/null

# 第四步：连接模式下检查并按需补齐 Chrome、OCR 与大模型配置
ENVIRONMENT_COMPLETE=1
if [[ "$DEMO" -eq 0 ]]; then
    if ! ensure_chrome; then
        ENVIRONMENT_COMPLETE=0
        echo "警告: Chrome 自动安装未完成，请手动安装 Google Chrome 后再使用连接模式。" >&2
    fi

    if initialize_ocr; then
        echo "OCR 已就绪 (chi_sim, eng): $BOSS_TESSERACT_EXE"
    else
        ENVIRONMENT_COMPLETE=0
        echo "警告: OCR 环境未就绪，在线简历画布识别可能受限。" >&2
    fi

    if ! ensure_model_configuration; then
        ENVIRONMENT_COMPLETE=0
    fi
fi

# 仅执行环境初始化检查时在此结束
if [[ "$SETUP_ONLY" -eq 1 ]]; then
    if [[ "$ENVIRONMENT_COMPLETE" -ne 1 ]]; then
        exit 1
    fi
    echo "环境检查完成，全部依赖已就绪。"
    exit 0
fi

# 按运行模式设置服务端启动参数
if [[ "$DEMO" -eq 1 ]]; then
    MODE_FLAG="--demo"
else
    MODE_FLAG="--model-only"
fi

# 创建运行时目录并确定错误日志路径
mkdir -p "$RUNTIME_DIR"
LOG_FILE="$RUNTIME_DIR/launcher-$PORT.stderr.log"

# 在后台启动工作台服务端并记录 PID
(
    cd "$SCRIPT_DIR"
    nohup "$PYTHON" "$SERVER" --port "$PORT" "$MODE_FLAG" </dev/null >/dev/null 2>"$LOG_FILE" &
    echo $! >"$PID_FILE"
)
WORKER_PID="$(<"$PID_FILE")"

# 轮询等待服务端在 20 秒内就绪
DEADLINE=$(( $(date +%s) + 20 ))
while (( $(date +%s) < DEADLINE )); do
    if ! kill -0 "$WORKER_PID" 2>/dev/null; then
        break
    fi
    STARTED_DEMO="$(get_workbench_demo_mode || true)"
    if [[ -n "$STARTED_DEMO" && "$STARTED_DEMO" == "$DEMO" ]]; then
        open_workbench
        exit 0
    fi
    sleep 0.3
done

# 超时或异常退出时引导查看错误日志
echo "错误: 工作台启动失败，请查看日志: $LOG_FILE" >&2
exit 1
