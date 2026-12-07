#!/usr/bin/env bash
# 定位项目根目录，适配访达双击启动时的工作目录差异
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# 输出启动标题，方便非技术用户查看当前进度
echo "========================================"
echo "  Boss 招聘工作台一键启动 (macOS)"
echo "========================================"
echo ""

# 调用主启动脚本完成环境检测、依赖复用与服务拉起
"$SCRIPT_DIR/start-workbench.sh" "$@"
EXIT_CODE=$?

# 根据执行结果输出明确提示并保持窗口不闪退
echo ""
if [[ "$EXIT_CODE" -ne 0 ]]; then
    echo "启动未完成（退出码: $EXIT_CODE），请查看上方提示信息。"
else
    echo "服务已在后台运行，关闭本窗口不会停止工作台。"
    echo "如需停止服务，请在终端运行: ./start-workbench.sh stop"
fi
read -r -p "按回车键关闭窗口..." _
exit "$EXIT_CODE"
