#!/usr/bin/env bash
# 开启严格模式，遇到未定义变量或管道失败时立即中止
set -euo pipefail

# 定义默认参数与 Conda 环境名称
ACTION="start"
ACTION_SET=0
DEMO=0
NO_OPEN=0
SETUP_ONLY=0
PORT=""
CONDA_ENV="${BOSS_CONDA_ENV:-YIRAN}"

# 输出命令行参数使用说明
usage() {
    cat <<'EOF'
用法:
  ./start-workbench.sh [start] [选项]
  ./start-workbench.sh stop [--demo] [--port <端口>]

命令:
  start           启动工作台（默认命令，可省略）
  stop            停止工作台

选项:
  --demo          选择离线演示模式（默认端口 8767）
  --no-open       启动后不自动打开浏览器
  --setup-only    仅检查并准备本机运行环境，不启动服务
  --port <端口>   指定监听端口（1-65535，默认连接模式 8766 / 演示模式 8767）
  -h, --help      显示帮助信息

环境变量:
  BOSS_CONDA_ENV  指定 Conda 环境名称（默认 YIRAN）
  BOSS_PYTHON     直接指定 Python 可执行文件路径
EOF
}

# 解析命令行参数
while [[ $# -gt 0 ]]; do
    case "$1" in
        start|stop)
            # 记录显式指定的操作，并拦截重复子命令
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
            # 仅执行环境检测与安装
            SETUP_ONLY=1
            shift
            ;;
        --port)
            # 校验并读取自定义端口号
            if [[ $# -lt 2 ]]; then
                echo "错误: --port 需要提供端口号" >&2
                exit 1
            fi
            PORT="$2"
            shift 2
            ;;
        -h|--help)
            # 打印帮助后正常退出
            usage
            exit 0
            ;;
        *)
            # 拦截无法识别的命令行参数
            echo "错误: 未知参数 $1" >&2
            usage >&2
            exit 1
            ;;
    esac
done

# 停止命令只接受模式与端口选项，避免忽略无意义的启动参数
if [[ "$ACTION" == "stop" && ( "$NO_OPEN" -eq 1 || "$SETUP_ONLY" -eq 1 ) ]]; then
    echo "错误: stop 命令不支持 --no-open 或 --setup-only" >&2
    usage >&2
    exit 1
fi

# 未指定端口时按运行模式分配默认端口
if [[ -z "$PORT" ]]; then
    if [[ "$DEMO" -eq 1 ]]; then
        PORT=8767
    else
        PORT=8766
    fi
fi

# 校验端口号必须为 1 至 65535 的纯整数
if ! [[ "$PORT" =~ ^[0-9]+$ ]] || (( PORT < 1 || PORT > 65535 )); then
    echo "错误: 端口必须是 1 到 65535 之间的整数，当前为: $PORT" >&2
    exit 1
fi

# 解析脚本所在的项目根目录与工作台服务端入口路径
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER="$SCRIPT_DIR/recruitment-workbench/server.py"
URL="http://127.0.0.1:$PORT"

# 按模式选择运行时目录，启停命令共用同一 PID 文件
if [[ "$DEMO" -eq 1 ]]; then
    RUNTIME_DIR="$SCRIPT_DIR/recruitment-workbench/.demo-runtime"
else
    RUNTIME_DIR="$SCRIPT_DIR/recruitment-workbench/.runtime"
fi
PID_FILE="$RUNTIME_DIR/launcher-$PORT.pid"

# 判断 PID 是否对应当前项目在目标端口上的工作台进程
is_expected_workbench_process() {
    local pid="$1"
    local process_command
    process_command="$(ps -p "$pid" -o command= 2>/dev/null || true)"
    [[ -n "$process_command" ]] \
        && [[ "$process_command" == *"$SERVER"* ]] \
        && [[ " $process_command " == *" --port $PORT "* ]]
}

# 根据 PID 文件安全停止工作台，必要时在等待超时后强制退出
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

# 停止命令无需执行环境检查与依赖安装
if [[ "$ACTION" == "stop" ]]; then
    stop_workbench
    exit $?
fi

# 将 Homebrew 常见目录补充到 PATH，避免非登录 Shell 找不到 brew 与 tesseract
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

# 查找 Homebrew 可执行文件
find_brew() {
    # 优先使用 PATH 中的 brew
    if command -v brew >/dev/null 2>&1; then
        command -v brew
        return 0
    fi
    # 按芯片架构检查常见安装目录
    local candidate
    for candidate in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [[ -x "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# 定位 Conda 目标环境中的 Python 3.12+ 解释器
find_python() {
    # 若显式指定 BOSS_PYTHON 则优先使用
    if [[ -n "${BOSS_PYTHON:-}" && -x "${BOSS_PYTHON}" ]]; then
        echo "$BOSS_PYTHON"
        return 0
    fi

    # 依次检查常见 Miniconda / Anaconda 目录下的目标环境
    local candidates=(
        "/opt/miniconda3/envs/$CONDA_ENV/bin/python"
        "$HOME/miniconda3/envs/$CONDA_ENV/bin/python"
        "/opt/anaconda3/envs/$CONDA_ENV/bin/python"
        "$HOME/anaconda3/envs/$CONDA_ENV/bin/python"
    )

    # 若 PATH 中存在 conda，则补充其动态解析出的根目录
    if command -v conda >/dev/null 2>&1; then
        local conda_base
        conda_base="$(conda info --base 2>/dev/null || true)"
        if [[ -n "$conda_base" ]]; then
            candidates+=("$conda_base/envs/$CONDA_ENV/bin/python")
        fi
    fi

    # 返回首个可执行且满足 Python 3.12+ 版本要求的解释器
    local candidate
    for candidate in "${candidates[@]}"; do
        if [[ -x "$candidate" ]]; then
            if "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null; then
                echo "$candidate"
                return 0
            fi
        fi
    done
    return 1
}

# 检查本机 Chrome 浏览器是否已安装
find_chrome() {
    # 检查系统级与当前用户级 Applications 目录下的 Chrome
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

# 定位本机 Tesseract 可执行文件
find_tesseract() {
    # 优先使用环境变量指定的路径
    if [[ -n "${BOSS_TESSERACT_EXE:-}" && -x "${BOSS_TESSERACT_EXE}" ]]; then
        echo "$BOSS_TESSERACT_EXE"
        return 0
    fi
    # 其次使用 PATH 中的 tesseract
    if command -v tesseract >/dev/null 2>&1; then
        command -v tesseract
        return 0
    fi
    # 最后检查 Homebrew 默认路径
    local candidate
    for candidate in /opt/homebrew/bin/tesseract /usr/local/bin/tesseract; do
        if [[ -x "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

# 校验 Tesseract 是否同时具备中文简体与英文语言包
has_required_ocr_langs() {
    local ocr_bin="$1"
    local langs
    langs="$("$ocr_bin" --list-langs 2>/dev/null || true)"
    grep -qx 'chi_sim' <<<"$langs" && grep -qx 'eng' <<<"$langs"
}

# 准备 Tesseract 与中英文语言包，缺失时通过 Homebrew 自动安装
initialize_ocr() {
    local ocr_bin
    ocr_bin="$(find_tesseract || true)"
    if [[ -z "$ocr_bin" ]]; then
        local brew_bin
        brew_bin="$(find_brew || true)"
        if [[ -z "$brew_bin" ]]; then
            echo "未检测到 Tesseract，且未安装 Homebrew，无法自动安装 OCR 依赖。" >&2
            return 1
        fi
        echo "正在通过 Homebrew 安装 tesseract 与 tesseract-lang..."
        "$brew_bin" install tesseract tesseract-lang
        ocr_bin="$(find_tesseract || true)"
        if [[ -z "$ocr_bin" ]]; then
            echo "Tesseract 安装完成，但未能定位其可执行文件。" >&2
            return 1
        fi
    fi

    # 若已安装 tesseract 但缺少 chi_sim 或 eng 语言包，则补装 tesseract-lang
    if ! has_required_ocr_langs "$ocr_bin"; then
        local brew_bin
        brew_bin="$(find_brew || true)"
        if [[ -z "$brew_bin" ]]; then
            echo "Tesseract 缺少 chi_sim/eng 语言包，且未检测到 Homebrew。" >&2
            return 1
        fi
        echo "检测到缺少中文 OCR 语言包，正在通过 Homebrew 安装 tesseract-lang..."
        "$brew_bin" install tesseract-lang
        if ! has_required_ocr_langs "$ocr_bin"; then
            echo "OCR 语言包安装后仍无法加载 chi_sim 与 eng。" >&2
            return 1
        fi
    fi

    # 导出给后端子进程，确保 Canvas 简历识别稳定命中本机 Tesseract
    export BOSS_TESSERACT_EXE="$ocr_bin"
}

# 查询目标端口上是否已有运行中的工作台实例，并输出其 demo 布尔状态
get_workbench_demo_mode() {
    local response
    response="$(curl --silent --show-error --fail --noproxy '*' --max-time 2 "$URL/api/workspace" 2>/dev/null || true)"
    if [[ -z "$response" ]]; then
        return 1
    fi
    "$PYTHON" - "$response" <<'PY'
import json
import sys

# 解析工作台健康接口响应并校验是否为本项目的服务端
data = json.loads(sys.argv[1])
if "configured_parser" in data and "demo" in data:
    print("1" if data["demo"] else "0")
else:
    sys.exit(1)
PY
}

# 打开或提示工作台访问地址
open_workbench() {
    echo "工作台已就绪: $URL"
    if [[ "$NO_OPEN" -eq 0 ]]; then
        open "$URL"
    fi
}

# 校验本地 .env 中的 AI 模型配置是否完整
test_model_configuration() {
    local missing
    missing="$("$PYTHON" - "$SCRIPT_DIR" <<'PY'
import os
import sys
from pathlib import Path

# 载入项目本地环境变量并检查模型与密钥是否已配置
root = Path(sys.argv[1])
sys.path.insert(0, str(root / "src"))
from boss_agent.job_agent import load_local_llm_env

load_local_llm_env(root / ".env", override=True)
missing = []
if not os.environ.get("BOSS_AGENT_LLM_MODEL", "").strip():
    missing.append("BOSS_AGENT_LLM_MODEL")
if not any(os.environ.get(key, "").strip() for key in ("BOSS_AGENT_LLM_API_KEY", "OPENAI_API_KEY")):
    missing.append("BOSS_AGENT_LLM_API_KEY (或 OPENAI_API_KEY)")
if missing:
    print(", ".join(missing))
PY
)"
    if [[ -n "$missing" ]]; then
        echo "警告: 请先在项目 .env 或 src/.env 中配置 $missing。" >&2
        return 1
    fi
    return 0
}

# 定位目标 Conda 环境的 Python 解释器
PYTHON="$(find_python || true)"
if [[ -z "$PYTHON" ]]; then
    echo "错误: 未找到 Conda 环境 '$CONDA_ENV' 下的 Python 3.12+ 解释器。" >&2
    echo "请确认 Conda 环境存在，或通过 BOSS_PYTHON 指定 Python 路径。" >&2
    exit 1
fi
echo "使用 Python 环境: $PYTHON"

# 非仅初始化模式下，优先检查目标端口是否已有工作台运行
if [[ "$SETUP_ONLY" -eq 0 ]]; then
    EXISTING_DEMO="$(get_workbench_demo_mode || true)"
    if [[ -n "$EXISTING_DEMO" ]]; then
        if [[ "$EXISTING_DEMO" != "$DEMO" ]]; then
            echo "错误: 端口 $PORT 已被其他模式的工作台占用。" >&2
            exit 1
        fi
        open_workbench
        exit 0
    fi

    # 检测端口是否被其他非工作台进程占用
    if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
        echo "错误: 端口 $PORT 已被其他进程占用，请通过 --port 指定其他端口。" >&2
        exit 1
    fi
fi

# 校验项目 Python 依赖并按需安装
if ! "$PYTHON" -c "import sys; from importlib.util import find_spec; sys.exit(find_spec('websocket') is None)"; then
    echo "正在向环境 $CONDA_ENV 安装项目依赖..."
    "$PYTHON" -m pip install -e "$SCRIPT_DIR"
fi

# 验证工作台服务端脚本可正常导入运行依赖
"$PYTHON" "$SERVER" --help >/dev/null

# 连接模式下检查 Chrome、OCR 与大模型配置
ENVIRONMENT_COMPLETE=1
if [[ "$DEMO" -eq 0 ]]; then
    if find_chrome >/dev/null 2>&1; then
        echo "Chrome 已就绪。"
    else
        ENVIRONMENT_COMPLETE=0
        echo "警告: 未检测到 Google Chrome，请先安装 Google Chrome 后再使用连接模式。" >&2
    fi

    if initialize_ocr; then
        echo "OCR 已就绪 (chi_sim, eng): $BOSS_TESSERACT_EXE"
    else
        ENVIRONMENT_COMPLETE=0
        echo "警告: OCR 环境未就绪，在线简历画布识别将无法正常工作。" >&2
    fi

    if test_model_configuration; then
        echo "模型配置已就绪。"
    else
        ENVIRONMENT_COMPLETE=0
    fi
fi

# 仅执行环境初始化检查时在此结束
if [[ "$SETUP_ONLY" -eq 1 ]]; then
    if [[ "$ENVIRONMENT_COMPLETE" -ne 1 ]]; then
        exit 1
    fi
    echo "环境检查完成。"
    exit 0
fi

# 按模式选择启动参数
if [[ "$DEMO" -eq 1 ]]; then
    MODE_FLAG="--demo"
else
    MODE_FLAG="--model-only"
fi

# 创建运行时目录并确定错误日志路径
mkdir -p "$RUNTIME_DIR"
LOG_FILE="$RUNTIME_DIR/launcher-$PORT.stderr.log"

# 在后台启动工作台服务端并将标准错误写入启动日志
(
    cd "$SCRIPT_DIR"
    nohup "$PYTHON" "$SERVER" --port "$PORT" "$MODE_FLAG" </dev/null >/dev/null 2>"$LOG_FILE" &
    echo $! >"$PID_FILE"
)
WORKER_PID="$(cat "$PID_FILE")"

# 轮询等待服务端在 20 秒内启动完成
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

# 超时或进程异常退出时提示查看日志
echo "错误: 工作台启动失败，请查看日志: $LOG_FILE" >&2
exit 1
