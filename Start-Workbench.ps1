param(
    [switch]$Stop,
    [switch]$Demo,
    [switch]$NoOpen,
    [switch]$SetupOnly,
    [ValidateRange(1, 65535)][int]$Port,
    [ValidateRange(1, 65535)][int]$DebugPort = 9445
)

# 启用严格错误中止模式
$ErrorActionPreference = 'Stop'

# 校验停止模式不混用启动专用参数
if ($Stop -and ($NoOpen -or $SetupOnly)) {
    Write-Host '错误: -Stop 不支持与 -NoOpen 或 -SetupOnly 同时使用。' -ForegroundColor Red
    exit 1
}

# 未指定端口时按运行模式分配默认端口
if (!$Port) {
    $Port = if ($Demo) { 8767 } else { 8766 }
}

# 解析项目根目录、虚拟环境、服务端入口与运行时目录
$url = "http://127.0.0.1:$Port"
$venvDir = Join-Path $PSScriptRoot '.venv'
$venvPython = Join-Path $venvDir 'Scripts\python.exe'
$server = Join-Path $PSScriptRoot 'recruitment-workbench\server.py'
$runtimeName = if ($Demo) { '.demo-runtime' } else { '.runtime' }
$runtime = Join-Path (Split-Path -Parent $server) $runtimeName
$pidFile = Join-Path $runtime "launcher-$Port.pid"

# 记录当前选定的 Python 路径及是否使用项目内 .venv
$script:PythonExe = $null
$script:UsingProjectVenv = $false

# 刷新当前进程的 PATH 环境变量，使刚安装的工具立即生效
function Update-ProcessPath {
    $machinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
    $segments = @()
    if ($machinePath) { $segments += $machinePath }
    if ($userPath) { $segments += $userPath }
    if ($segments.Count -gt 0) {
        $env:Path = $segments -join ';'
    }
}

# 校验指定 PID 是否归属当前项目在目标端口上的工作台进程
function Test-ExpectedWorkbenchProcess([int]$ProcessId) {
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction SilentlyContinue
    if (!$proc -or !$proc.CommandLine) {
        return $false
    }
    $cmdLine = [string]$proc.CommandLine
    return ($cmdLine.IndexOf($server, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) -and
           ($cmdLine -match "(^|\s)--port\s+$Port(\s|$)")
}

# 根据 PID 文件安全停止对应端口的工作台服务
function Stop-Workbench {
    if (!(Test-Path -LiteralPath $pidFile -PathType Leaf)) {
        Write-Host "工作台未运行: $url"
        return 0
    }

    $rawPid = (Get-Content -LiteralPath $pidFile -Raw).Trim()
    $workerPid = 0
    if (![int]::TryParse($rawPid, [ref]$workerPid)) {
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        Write-Host "已清理无效 PID 文件: $pidFile"
        return 0
    }

    $existingProcess = Get-Process -Id $workerPid -ErrorAction SilentlyContinue
    if (!$existingProcess) {
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        Write-Host "工作台已停止，已清理过期 PID 文件: $url"
        return 0
    }

    if (!(Test-ExpectedWorkbenchProcess $workerPid)) {
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        Write-Host "错误: PID $workerPid 不是当前工作台进程，已清理 PID 文件且未终止该进程。" -ForegroundColor Red
        return 1
    }

    Write-Host "正在停止工作台: $url (PID $workerPid)"
    Stop-Process -Id $workerPid -Force
    Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    Write-Host "工作台已停止: $url"
    return 0
}

# 停止模式下直接停服退出，跳过环境检测
if ($Stop) {
    exit (Stop-Workbench)
}

# 查询目标端口上是否已有运行中的本工作台服务
function Get-Workbench {
    try {
        $response = Invoke-RestMethod -Uri "$url/api/workspace" -TimeoutSec 2
        if ($response.PSObject.Properties['configured_parser'] -and
            $response.PSObject.Properties['demo']) {
            return $response
        }
    } catch {
        return $null
    }
}

# 输出访问地址并在允许时自动打开默认浏览器
function Open-Workbench {
    Write-Host "工作台已就绪: $url"
    if (!$NoOpen) {
        Start-Process $url
    }
}

# 通过 winget 静默安装缺失的 Windows 软件并刷新 PATH
function Install-App([string]$Id) {
    if (!(Get-Command winget.exe -ErrorAction SilentlyContinue)) {
        throw "未检测到 Windows 包管理器 (winget)，无法自动安装 $Id。"
    }
    & winget.exe install --id $Id --exact --source winget --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -ne 0) {
        throw "winget 安装 $Id 失败 (退出码: $LASTEXITCODE)。"
    }
    Update-ProcessPath
}

# 校验给定解释器是否为可用的 Python 3.12+
function Test-Python312Plus([string]$Executable) {
    if (!$Executable -or ($Executable -like '*\WindowsApps\*')) {
        return $false
    }
    if (!(Get-Command $Executable -ErrorAction SilentlyContinue)) {
        return $false
    }
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    & $Executable -c "import sys; sys.exit(sys.version_info < (3, 12))" 2>$null
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $previousPreference
    return $ok
}

# 查找本机已安装的 Python 3.12+ 基础解释器
function Find-Python {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python313\python.exe')
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe')
        (Join-Path $env:ProgramFiles 'Python313\python.exe')
        (Join-Path $env:ProgramFiles 'Python312\python.exe')
        'python.exe'
    )
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        $selected = & py.exe -3 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0 -and $selected) {
            $candidates = @($selected.Trim()) + $candidates
        }
    }
    $ErrorActionPreference = $previousPreference

    foreach ($candidate in $candidates) {
        if (Test-Python312Plus $candidate) {
            return $candidate
        }
    }
    return $null
}

# 在无 winget 环境下直接下载官方 Python 3.12 安装包并静默安装
function Install-PythonDirect {
    $arch = if ([Environment]::Is64BitOperatingSystem) { 'amd64' } else { 'win32' }
    $installerName = if ($arch -eq 'amd64') { 'python-3.12.10-amd64.exe' } else { 'python-3.12.10.exe' }
    $installerUrl = "https://www.python.org/ftp/python/3.12.10/$installerName"
    $installerPath = Join-Path $env:TEMP "boss-agent-$installerName"

    # 若缓存目录已有安装包则直接复用，不重复下载
    if (!(Test-Path -LiteralPath $installerPath -PathType Leaf) -or (Get-Item -LiteralPath $installerPath).Length -eq 0) {
        Write-Host "正在下载 Python 3.12 官方安装包..."
        $tempPath = "$installerPath.download"
        Invoke-WebRequest -UseBasicParsing -Uri $installerUrl -OutFile $tempPath -TimeoutSec 180
        Move-Item -LiteralPath $tempPath -Destination $installerPath -Force
    }

    Write-Host "正在静默安装 Python 3.12，请稍候..."
    $proc = Start-Process -FilePath $installerPath `
        -ArgumentList '/quiet', 'InstallAllUsers=0', 'PrependPath=1', 'Include_pip=1', 'Include_test=0' `
        -Wait -PassThru
    if ($proc.ExitCode -ne 0) {
        throw "Python 3.12 安装包退出异常 (退出码: $($proc.ExitCode))。"
    }
    Update-ProcessPath
}

# 优先复用已有 Python 3.12+ 环境，缺失时自动安装并创建项目 .venv
function Ensure-PythonEnvironment {
    # 1. 显式指定 BOSS_PYTHON 时直接复用，不新建 .venv
    if ($env:BOSS_PYTHON) {
        if (Test-Python312Plus $env:BOSS_PYTHON) {
            $script:PythonExe = $env:BOSS_PYTHON
            $script:UsingProjectVenv = $false
            Write-Host "复用指定的 Python 环境: $script:PythonExe"
            return
        }
        throw "BOSS_PYTHON 不可执行或版本低于 3.12: $env:BOSS_PYTHON"
    }

    # 2. 优先复用项目已有 .venv，绝不重复新建
    if ((Test-Path -LiteralPath $venvPython -PathType Leaf) -and (Test-Python312Plus $venvPython)) {
        $script:PythonExe = $venvPython
        $script:UsingProjectVenv = $true
        Write-Host "复用项目已有虚拟环境: $script:PythonExe"
        return
    }

    # 3. 探测本机 Python 3.12+，缺失时优先 winget 安装，无 winget 时直链静默安装
    $basePython = Find-Python
    if (!$basePython) {
        Write-Host '未检测到 Python 3.12+，正在自动安装...'
        if (Get-Command winget.exe -ErrorAction SilentlyContinue) {
            try {
                Install-App 'Python.Python.3.12'
            } catch {
                Write-Warning ("winget 安装 Python 失败，尝试官方直链安装: " + $_.Exception.Message)
                Install-PythonDirect
            }
        } else {
            Install-PythonDirect
        }
        $basePython = Find-Python
        if (!$basePython) {
            throw 'Python 3.12 安装已完成，但仍未能定位可执行文件，请重新打开脚本重试。'
        }
    }

    Write-Host "正在使用本机 Python 创建项目虚拟环境 (.venv): $basePython"
    & $basePython -m venv $venvDir
    if ($LASTEXITCODE -ne 0) {
        throw '创建项目 Python 虚拟环境 (.venv) 失败。'
    }
    $script:PythonExe = $venvPython
    $script:UsingProjectVenv = $true
}

# 校验核心运行时依赖模块是否已全部安装
function Test-PythonDependenciesReady {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    & $script:PythonExe -c "import sys; from importlib.util import find_spec; sys.exit(0 if all(find_spec(m) is not None for m in ('websocket', 'pypdf', 'boss_agent')) else 1)" 2>$null
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $previousPreference
    return $ok
}

# 按 pyproject.toml 指纹复用或增量安装项目 Python 依赖，支持国内镜像源兜底
function Ensure-PythonDependencies {
    $pyprojectPath = Join-Path $PSScriptRoot 'pyproject.toml'
    $currentHash = (Get-FileHash -LiteralPath $pyprojectPath -Algorithm SHA256).Hash.ToLowerInvariant()

    if ($script:UsingProjectVenv) {
        $stampFile = Join-Path $venvDir '.boss-deps.sha256'
    } else {
        New-Item -Path $runtime -ItemType Directory -Force | Out-Null
        $envBytes = [System.Text.Encoding]::UTF8.GetBytes($script:PythonExe.ToLowerInvariant())
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try {
            $envKey = -join ($sha.ComputeHash($envBytes) | ForEach-Object { $_.ToString('x2') })
        } finally {
            $sha.Dispose()
        }
        $stampFile = Join-Path $runtime ".boss-deps-$envKey.sha256"
    }

    # 指纹一致且核心依赖完整时直接复用，跳过安装
    if ((Test-Path -LiteralPath $stampFile -PathType Leaf) -and
        ((Get-Content -LiteralPath $stampFile -Raw).Trim() -eq $currentHash) -and
        (Test-PythonDependenciesReady)) {
        Write-Host 'Python 依赖已就绪，直接复用。'
        return
    }

    # 锁文件指纹变了但核心依赖其实已完整（例如 venv 缺 pip 元数据）时，直接复用并刷新指纹，避免无谓的 pip 安装失败
    if (Test-PythonDependenciesReady) {
        try { Set-Content -LiteralPath $stampFile -Value $currentHash -Encoding ASCII -NoNewline } catch {}
        Write-Host 'Python 核心依赖已就绪，跳过安装。'
        return
    }

    Write-Host '正在安装或更新项目 Python 依赖...'
    Push-Location -LiteralPath $PSScriptRoot
    try {
        & $script:PythonExe -m pip --version 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) {
            & $script:PythonExe -m ensurepip --upgrade
            if ($LASTEXITCODE -ne 0) {
                throw '初始化项目环境 pip 失败。'
            }
        }

        # 优先使用默认源可编辑安装，失败后自动切换清华 PyPI 镜像源重试
        & $script:PythonExe -m pip install -e $PSScriptRoot
        if ($LASTEXITCODE -ne 0) {
            Write-Host '默认 PyPI 源安装失败，正在切换国内镜像源重试...'
            & $script:PythonExe -m pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -e $PSScriptRoot
            if ($LASTEXITCODE -ne 0) {
                throw '安装项目 Python 依赖失败，请检查网络连接后重试。'
            }
        }
    } finally {
        Pop-Location
    }

    if (!(Test-PythonDependenciesReady)) {
        throw '项目依赖安装后仍缺少必要模块 (websocket / pypdf / boss_agent)。'
    }
    Set-Content -LiteralPath $stampFile -Value $currentHash -Encoding Ascii
}

# 查找本机已安装的 Google Chrome 可执行文件
function Find-Chrome {
    foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA)) {
        if ($base) {
            $path = Join-Path $base 'Google\Chrome\Application\chrome.exe'
            if (Test-Path -LiteralPath $path -PathType Leaf) {
                return $path
            }
        }
    }
    return $null
}

# 查找本机已安装的 Tesseract 可执行文件
function Find-Tesseract {
    if ($env:BOSS_TESSERACT_EXE -and (Test-Path -LiteralPath $env:BOSS_TESSERACT_EXE -PathType Leaf)) {
        return $env:BOSS_TESSERACT_EXE
    }
    $command = Get-Command tesseract.exe -ErrorAction SilentlyContinue
    if ($command) {
        return $command.Source
    }
    foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA)) {
        if ($base) {
            $path = Join-Path $base 'Tesseract-OCR\tesseract.exe'
            if (Test-Path -LiteralPath $path -PathType Leaf) {
                return $path
            }
        }
    }
    $legacyPath = 'D:\tesseract-ocr\tesseract.exe'
    if (Test-Path -LiteralPath $legacyPath -PathType Leaf) {
        return $legacyPath
    }
    return $null
}

# 查询 Tesseract 可用语言列表
function Get-OcrLanguages([string]$Executable, [string]$DataDirectory) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'SilentlyContinue'
    if ($DataDirectory) {
        $result = & $Executable --list-langs --tessdata-dir $DataDirectory 2>$null
    } else {
        $result = & $Executable --list-langs 2>$null
    }
    $ErrorActionPreference = $previousPreference
    return @($result)
}

# 下载单个 OCR 语言包，支持主源与国内镜像兜底并复用已有文件
function Get-OcrLanguageFile([string]$Language, [string]$TargetPath) {
    if ((Test-Path -LiteralPath $TargetPath -PathType Leaf) -and (Get-Item -LiteralPath $TargetPath).Length -gt 0) {
        return
    }
    $tempPath = "$TargetPath.download"
    $urls = @(
        "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/$Language.traineddata"
        "https://gh-proxy.com/https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/$Language.traineddata"
    )
    foreach ($downloadUrl in $urls) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $downloadUrl -OutFile $tempPath -TimeoutSec 90
            Move-Item -LiteralPath $tempPath -Destination $TargetPath -Force
            return
        } catch {
            Remove-Item -LiteralPath $tempPath -Force -ErrorAction SilentlyContinue
        }
    }
    throw "下载 OCR 语言包 $Language.traineddata 失败。"
}

# 优先复用本机 Tesseract 与中英文语言包，缺失时自动补齐
function Initialize-Ocr {
    $ocr = Find-Tesseract
    if (!$ocr) {
        Write-Host '未检测到 Tesseract OCR，正在自动安装...'
        Install-App 'tesseract-ocr.tesseract'
        $ocr = Find-Tesseract
        if (!$ocr) {
            throw 'Tesseract 已安装，但未能定位其可执行文件。'
        }
    }
    $env:BOSS_TESSERACT_EXE = $ocr

    # 系统默认语言包完整时直接复用
    $languages = Get-OcrLanguages $ocr
    if ('chi_sim' -in $languages -and 'eng' -in $languages) {
        return
    }

    # 检查项目本地缓存语言包目录，已就绪则直接复用，缺失再增量下载
    $data = Join-Path $venvDir 'tessdata'
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    foreach ($language in @('chi_sim', 'eng')) {
        $path = Join-Path $data "$language.traineddata"
        Get-OcrLanguageFile $language $path
    }
    $languages = Get-OcrLanguages $ocr $data
    if ('chi_sim' -notin $languages -or 'eng' -notin $languages) {
        throw 'OCR 中英文语言包未能正常加载。'
    }
    $env:TESSDATA_PREFIX = $data
}

# 检测 .env 中缺失的大模型配置字段
function Get-MissingModelFields {
    $probe = @'
import os, sys
from pathlib import Path

root = Path(sys.argv[1])
sys.path.insert(0, str(root / "src"))
from boss_agent.job_agent import load_local_llm_env

load_local_llm_env(root / ".env", override=True)
if not os.environ.get("BOSS_AGENT_LLM_MODEL", "").strip():
    print("BOSS_AGENT_LLM_MODEL")
if not any(os.environ.get(key, "").strip() for key in ("BOSS_AGENT_LLM_API_KEY", "OPENAI_API_KEY")):
    print("BOSS_AGENT_LLM_API_KEY")
'@
    $missing = @($probe | & $script:PythonExe - $PSScriptRoot)
    if ($LASTEXITCODE -ne 0) {
        throw '读取模型配置失败。'
    }
    return @($missing | Where-Object { $_ -and $_.Trim() })
}

# 校验或交互式引导填写 .env 模型配置，已配置时直接复用
function Ensure-ModelConfiguration {
    $missing = Get-MissingModelFields
    if ($missing.Count -eq 0) {
        Write-Host '模型配置已就绪，直接复用。'
        return $true
    }

    # 交互式终端下提供一步式中文配置引导，直接回车可跳过
    if ([Environment]::UserInteractive -and ![Console]::IsInputRedirected) {
        Write-Host ''
        Write-Host ('检测到尚未配置 AI 模型参数（缺少: ' + ($missing -join ', ') + '）。')
        Write-Host '可直接在此输入完成配置，或直接按回车跳过（稍后可在项目 .env 文件中补充）。'
        $inputBaseUrl = (Read-Host '接口地址 BOSS_AGENT_LLM_BASE_URL (可回车留空)').Trim()
        $inputModel = (Read-Host '模型名称 BOSS_AGENT_LLM_MODEL (例如 gpt-4o-mini，回车跳过)').Trim()
        if ($inputModel) {
            $secureKey = Read-Host '接口密钥 BOSS_AGENT_LLM_API_KEY (输入时不显示字符)' -AsSecureString
            $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
            try {
                $inputApiKey = ([System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)).Trim()
            } finally {
                [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
            }
            if ($inputApiKey) {
                $envFile = Join-Path $PSScriptRoot '.env'
                $lines = @()
                if ($inputBaseUrl) { $lines += "BOSS_AGENT_LLM_BASE_URL=$inputBaseUrl" }
                $lines += "BOSS_AGENT_LLM_MODEL=$inputModel"
                $lines += "BOSS_AGENT_LLM_API_KEY=$inputApiKey"
                Add-Content -LiteralPath $envFile -Value $lines -Encoding UTF8
                Write-Host "已写入配置到: $envFile"
                if ((Get-MissingModelFields).Count -eq 0) {
                    Write-Host '模型配置已就绪。'
                    return $true
                }
            }
        }
    }

    Write-Warning ('尚未配置 ' + ($missing -join ', ') + "，AI 解析与筛选功能需先在 $PSScriptRoot\.env 中补全后再使用。")
    return $false
}

try {
    # 第一步：非仅初始化模式下，优先检测目标端口是否已有同模式工作台在运行并直接复用
    $existing = Get-Workbench
    if ($existing -and !$SetupOnly) {
        if ([bool]$existing.demo -ne [bool]$Demo) {
            throw "端口 $Port 已被其他模式的工作台占用，请先停止或通过 -Port 指定其他端口。"
        }
        Write-Host '检测到工作台已在运行，直接复用现有服务。'
        Open-Workbench
        exit 0
    }

    if (!$SetupOnly -and (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) {
        throw "端口 $Port 已被其他进程占用，请通过 -Port 指定其他端口。"
    }

    # 第二步：准备或复用 Python 3.12+ 运行环境
    Ensure-PythonEnvironment

    # 第三步：按指纹复用或安装项目 Python 依赖，并校验服务端脚本可正常导入
    Ensure-PythonDependencies
    & $script:PythonExe $server --help | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw '工作台服务端无法正常导入运行依赖。'
    }

    # 第四步：连接模式下检测并按需补齐 Chrome、OCR 与大模型配置
    $environmentComplete = $true
    if (!$Demo) {
        try {
            if (Find-Chrome) {
                Write-Host 'Chrome 已就绪，直接复用。'
            } else {
                Write-Host '未检测到 Google Chrome，正在自动安装...'
                Install-App 'Google.Chrome'
                if (!(Find-Chrome)) {
                    throw 'Chrome 安装完成但未能定位其可执行文件。'
                }
                Write-Host 'Chrome 自动安装完成。'
            }
        } catch {
            $environmentComplete = $false
            Write-Warning ('Chrome 环境检查: ' + $_.Exception.Message)
        }

        try {
            Initialize-Ocr
            Write-Host "OCR 已就绪 (chi_sim, eng): $env:BOSS_TESSERACT_EXE"
        } catch {
            $environmentComplete = $false
            Write-Warning ('OCR 环境检查: ' + $_.Exception.Message)
        }

        if (!(Ensure-ModelConfiguration)) {
            $environmentComplete = $false
        }
    }

    # 仅执行环境初始化检查时在此结束
    if ($SetupOnly) {
        if (!$environmentComplete) {
            exit 1
        }
        Write-Host '环境检查完成，全部依赖已就绪。'
        exit 0
    }

    # 创建运行时目录，并在后台启动工作台服务端记录 PID 与错误日志
    New-Item -Path $runtime -ItemType Directory -Force | Out-Null
    $log = Join-Path $runtime "launcher-$Port.stderr.log"
    $mode = if ($Demo) { '--demo' } else { '--model-only' }
    $worker = Start-Process -FilePath $script:PythonExe -ArgumentList @("`"$server`"", '--port', $Port, '--debug-port', $DebugPort, $mode) `
        -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardError $log -PassThru
    Set-Content -LiteralPath $pidFile -Value $worker.Id -Encoding Ascii

    # 轮询等待服务端在 20 秒内启动就绪
    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    while ([DateTime]::UtcNow -lt $deadline -and !$worker.HasExited) {
        $status = Get-Workbench
        if ($status -and [bool]$status.demo -eq [bool]$Demo) {
            Open-Workbench
            exit 0
        }
        Start-Sleep -Milliseconds 300
    }
    throw "工作台启动失败，请查看日志: $log"
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
