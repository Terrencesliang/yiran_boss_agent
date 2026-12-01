param(
    [switch]$Demo,
    [switch]$NoOpen,
    [switch]$SetupOnly,
    [ValidateRange(1, 65535)][int]$Port
)

$ErrorActionPreference = 'Stop'
if (!$Port) { $Port = if ($Demo) { 8767 } else { 8766 } }
$url = "http://127.0.0.1:$Port"
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$server = Join-Path $PSScriptRoot 'recruitment-workbench\server.py'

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

function Open-Workbench {
    Write-Host "Workbench ready at $url"
    if (!$NoOpen) { Start-Process $url }
}

function Install-App([string]$Id) {
    if (!(Get-Command winget.exe -ErrorAction SilentlyContinue)) {
        throw "Windows Package Manager (winget) is required to install $Id. Install App Installer, then rerun."
    }
    & winget.exe install --id $Id --exact --source winget --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -ne 0) { throw "winget could not install $Id (exit $LASTEXITCODE)." }
}

function Find-Python {
    $ErrorActionPreference = 'SilentlyContinue'
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe')
        (Join-Path $env:ProgramFiles 'Python312\python.exe')
        'python.exe'
    )
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        $selected = & py.exe -3 -c "import sys; print(sys.executable)" 2>$null
        if ($LASTEXITCODE -eq 0) { $candidates = @($selected) + $candidates }
    }
    foreach ($candidate in $candidates) {
        if ((Get-Command $candidate -ErrorAction SilentlyContinue) -and
            ($candidate -notlike '*\WindowsApps\*')) {
            & $candidate -c "import sys; sys.exit(sys.version_info < (3, 12))" 2>$null
            if ($LASTEXITCODE -eq 0) { return $candidate }
        }
    }
}

function Find-Chrome {
    foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA)) {
        if ($base) {
            $path = Join-Path $base 'Google\Chrome\Application\chrome.exe'
            if (Test-Path -LiteralPath $path -PathType Leaf) { return $path }
        }
    }
}

function Find-Tesseract {
    $command = Get-Command tesseract.exe -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA)) {
        if ($base) {
            $path = Join-Path $base 'Tesseract-OCR\tesseract.exe'
            if (Test-Path -LiteralPath $path -PathType Leaf) { return $path }
        }
    }
    $legacyPath = 'D:\tesseract-ocr\tesseract.exe'
    if (Test-Path -LiteralPath $legacyPath -PathType Leaf) { return $legacyPath }
}

function Get-OcrLanguages([string]$Executable, [string]$DataDirectory) {
    $ErrorActionPreference = 'SilentlyContinue'
    if ($DataDirectory) { & $Executable --list-langs --tessdata-dir $DataDirectory 2>$null }
    else { & $Executable --list-langs 2>$null }
}

function Initialize-Ocr {
    $ocr = Find-Tesseract
    if (!$ocr) {
        Install-App 'tesseract-ocr.tesseract'
        $ocr = Find-Tesseract
        if (!$ocr) { throw 'Tesseract installed but its executable could not be located.' }
    }
    $env:BOSS_TESSERACT_EXE = $ocr
    $languages = @(Get-OcrLanguages $ocr)
    if ('chi_sim' -in $languages -and 'eng' -in $languages) { return }

    $data = Join-Path $PSScriptRoot '.venv\tessdata'
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    foreach ($language in @('chi_sim', 'eng')) {
        $path = Join-Path $data "$language.traineddata"
        if (!(Test-Path -LiteralPath $path -PathType Leaf) -or (Get-Item -LiteralPath $path).Length -eq 0) {
            $temporary = "$path.download"
            Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/$language.traineddata" `
                -OutFile $temporary -TimeoutSec 90
            Move-Item -LiteralPath $temporary -Destination $path -Force
        }
    }
    $languages = @(Get-OcrLanguages $ocr $data)
    if ('chi_sim' -notin $languages -or 'eng' -notin $languages) { throw 'OCR language packs could not be loaded.' }
    $env:TESSDATA_PREFIX = $data
}

function Test-ModelConfiguration {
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
    print("BOSS_AGENT_LLM_API_KEY (or OPENAI_API_KEY)")
'@
    $missing = @($probe | & $python - $PSScriptRoot)
    if ($LASTEXITCODE -ne 0) { throw 'Could not read model configuration.' }
    if ($missing.Count) {
        Write-Warning ("Set " + ($missing -join ', ') + " in the repository .env before using AI workflows.")
        return $false
    }
    return $true
}

try {
    $existing = Get-Workbench
    if ($existing -and !$SetupOnly) {
        if ([bool]$existing.demo -ne [bool]$Demo) { throw "Port $Port is in use by a different workbench mode." }
        Open-Workbench
        exit 0
    }

    if (!$SetupOnly -and (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)) {
        throw "Port $Port is already in use. Select another port with -Port."
    }

    $environmentReady = $false
    if (Test-Path -LiteralPath $python) {
        & $python -c "import sys; sys.exit(sys.version_info < (3, 12))"
        $environmentReady = $LASTEXITCODE -eq 0
    }
    if (!$environmentReady) {
        $basePython = Find-Python
        if (!$basePython) {
            Install-App 'Python.Python.3.12'
            $basePython = Find-Python
            if (!$basePython) { throw 'Python installation finished, but Python 3.12+ could not be located.' }
        }
        & $basePython -m venv (Join-Path $PSScriptRoot '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Could not create the project Python environment.' }
    }

    Push-Location -LiteralPath $PSScriptRoot
    try {
        & $python -c "import sys; from importlib.util import find_spec; sys.exit(find_spec('websocket') is None)"
        if ($LASTEXITCODE -ne 0) {
            & $python -m ensurepip --upgrade
            if ($LASTEXITCODE -ne 0) { throw 'Could not prepare pip in the project environment.' }
            & $python -m pip install .
            if ($LASTEXITCODE -ne 0) { throw 'Could not install the project dependencies.' }
        }
        & $python $server --help | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'The workbench cannot import its runtime dependencies.' }
    } finally {
        Pop-Location
    }

    $environmentComplete = $true
    if (!$Demo) {
        try {
            if (!(Find-Chrome)) { Install-App 'Google.Chrome' }
            if (!(Find-Chrome)) { throw 'Chrome installed but its executable could not be located.' }
            Write-Host 'Chrome ready.'
        } catch {
            $environmentComplete = $false
            Write-Warning ("Chrome setup: " + $_.Exception.Message)
        }
        try {
            Initialize-Ocr
            Write-Host 'OCR ready (chi_sim, eng).'
        } catch {
            $environmentComplete = $false
            Write-Warning ("OCR setup: " + $_.Exception.Message)
        }
        if (!(Test-ModelConfiguration)) { $environmentComplete = $false }
        else { Write-Host 'Model configuration found.' }
    }
    if ($SetupOnly) {
        if (!$environmentComplete) { exit 1 }
        Write-Host 'Environment setup complete.'
        exit 0
    }

    $runtimeName = if ($Demo) { '.demo-runtime' } else { '.runtime' }
    $runtime = Join-Path (Split-Path -Parent $server) $runtimeName
    New-Item -Path $runtime -ItemType Directory -Force | Out-Null
    $log = Join-Path $runtime "launcher-$Port.stderr.log"
    $mode = if ($Demo) { '--demo' } else { '--model-only' }
    $worker = Start-Process -FilePath $python -ArgumentList @("`"$server`"", '--port', $Port, $mode) `
        -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -RedirectStandardError $log -PassThru
    $deadline = [DateTime]::UtcNow.AddSeconds(20)
    while ([DateTime]::UtcNow -lt $deadline -and !$worker.HasExited) {
        $status = Get-Workbench
        if ($status -and [bool]$status.demo -eq [bool]$Demo) {
            Open-Workbench
            exit 0
        }
        Start-Sleep -Milliseconds 300
    }
    throw "Workbench did not start. See $log"
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
