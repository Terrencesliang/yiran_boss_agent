@echo off
chcp 65001 >nul
setlocal
rem 已切换控制台代码页为 UTF-8，确保中文提示正常显示

rem 输出启动标题，便于非技术用户查看执行进度
echo ========================================
echo   Boss 招聘工作台一键启动 (Windows)
echo ========================================
echo.

rem 绕过默认执行策略调用主 PowerShell 脚本并透传全部参数
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Start-Workbench.ps1" %*
set "EXIT_CODE=%ERRORLEVEL%"

echo.
if not "%EXIT_CODE%"=="0" (
    echo 启动未完成（退出码: %EXIT_CODE%），请查看上方提示信息。
    pause
    exit /b %EXIT_CODE%
)

rem 正常完成后提示后台运行状态，避免窗口瞬间关闭
echo 服务已在后台运行，关闭本窗口不会停止工作台。
echo 如需停止服务，请运行: Start-Workbench.cmd -Stop
pause
exit /b 0
