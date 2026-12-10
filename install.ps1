<#
.SYNOPSIS
    Sets up Dexter-1 0.8B in this folder: upstream sources, a Python environment, the weights, the launcher.

.DESCRIPTION
    Everything lands inside this folder (repo\, env\, hf\). Nothing is installed system-wide.
    It is safe to run again: finished steps are quick the second time.

    Needs: 64-bit Windows 10 or 11, git, uv (https://docs.astral.sh/uv/), an NVIDIA GPU with a current driver.
    Downloads about 9 GB: PyTorch with CUDA, and the 4.4 GB weights.

.PARAMETER TorchIndex
    The PyTorch wheel index. The default is the CUDA 12.8 build. Pass https://download.pytorch.org/whl/cpu to run
    without a GPU (slow: this model wants a step every 133 ms).

.PARAMETER SkipModel
    Does not download the weights.

.PARAMETER RegisterClaude
    Also adds the MCP server to Claude Code for this Windows user (claude mcp add --scope user).

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File install.ps1 -RegisterClaude
#>
param(
    [string]$TorchIndex = "https://download.pytorch.org/whl/cu128",
    [switch]$SkipModel,
    [switch]$RegisterClaude
)

$ErrorActionPreference = "Stop"

$Upstream = "https://github.com/Steelman-Labs/dexter"
# v0.1.0. The Windows port patches names inside these sources, so it is tied to one commit.
$UpstreamCommit = "92e4d53e40e5eaf059d5b615927f03422083dc7c"
$Model = "SteelmanLabs/Dexter-1-0.8B"
$Torch = "torch==2.10.0", "torchvision==0.25.0"

$Root = $PSScriptRoot
$Repo = Join-Path $Root "repo"
$Env = Join-Path $Root "env"
$Python = Join-Path $Env "Scripts\python.exe"
$Launcher = Join-Path $Root "dexter.exe"

function Write-Step([string]$Text) {
    Write-Host ""
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Invoke-Checked([string]$What, [scriptblock]$Command) {
    & $Command
    if ($LASTEXITCODE -ne 0) { throw "$What failed with exit code $LASTEXITCODE" }
}

function Test-Tool([string]$Name) {
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

Write-Step "Checking what is needed"
if (-not [Environment]::Is64BitOperatingSystem) { throw "64-bit Windows is required" }
if (-not (Test-Tool "git")) { throw "git is not on PATH. Install it: winget install Git.Git" }
if (-not (Test-Tool "uv")) { throw "uv is not on PATH. Install it: winget install astral-sh.uv   (then open a new terminal)" }
if ($TorchIndex -notmatch "/cpu$" -and -not (Test-Tool "nvidia-smi")) {
    Write-Warning "nvidia-smi was not found. Without an NVIDIA GPU and driver the server will not start on cuda:0."
}

Write-Step "Upstream sources at $($UpstreamCommit.Substring(0, 7))"
if (-not (Test-Path (Join-Path $Repo ".git"))) {
    Invoke-Checked "git init" { git init --quiet $Repo }
    Invoke-Checked "git remote add" { git -C $Repo remote add origin $Upstream }
}
$Head = ""
try { $Head = (git -C $Repo rev-parse --verify --quiet HEAD) } catch { $Head = "" }
if ($Head -ne $UpstreamCommit) {
    Invoke-Checked "git fetch" { git -C $Repo fetch --quiet --depth 1 origin $UpstreamCommit }
    Invoke-Checked "git checkout" { git -C $Repo -c advice.detachedHead=false checkout --quiet FETCH_HEAD }
}

Write-Step "Python environment in env\"
$env:UV_PROJECT_ENVIRONMENT = $Env
$env:UV_LINK_MODE = "copy"
Invoke-Checked "uv sync" { uv sync --frozen --no-dev --project (Join-Path $Repo "server") }

Write-Step "PyTorch from $TorchIndex"
Invoke-Checked "installing PyTorch" {
    uv pip install --python $Python @Torch --index-url $TorchIndex --reinstall-package torch --reinstall-package torchvision
}

Write-Step "Upstream client and MCP packages"
Invoke-Checked "installing the client packages" {
    uv pip install --python $Python -e "$(Join-Path $Repo 'interfaces')[mac]" -e (Join-Path $Repo "client_mac") -e (Join-Path $Repo "mcp")
}
# Puts win\ on the import path of this environment, which is how dexter_win is found.
$SitePackages = Join-Path $Env "Lib\site-packages"
[IO.File]::WriteAllText((Join-Path $SitePackages "dexter_win.pth"), (Join-Path $Root "win") + "`n", (New-Object Text.UTF8Encoding($false)))

if (-not $SkipModel) {
    Write-Step "Weights of $Model into hf\ (4.4 GB the first time)"
    $env:HF_HOME = Join-Path $Root "hf"
    $env:HF_HUB_DISABLE_TELEMETRY = "1"
    $env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
    Remove-Item Env:HF_HUB_OFFLINE -ErrorAction SilentlyContinue
    Invoke-Checked "downloading the weights" { & (Join-Path $Env "Scripts\hf.exe") download $Model }
}

Write-Step "Launcher"
if (Test-Path $Launcher) {
    Write-Host "dexter.exe is here. To rebuild it from launcher\dexter.asm run launcher\build.cmd (needs Visual Studio's MASM)."
} else {
    Invoke-Checked "building the launcher" { cmd /c (Join-Path $Root "launcher\build.cmd") }
}

Write-Step "Checking the install"
Invoke-Checked "the PyTorch check" {
    & $Python -I -c "import torch, dexter_win; print('torch', torch.__version__, '| CUDA', torch.cuda.is_available(), '|', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'no GPU')"
}
Invoke-Checked "the launcher check" { & $Launcher serve --help | Out-Null }
Write-Host "dexter.exe starts."

$Add = "claude mcp add --scope user dexter -- `"$Launcher`" mcp"
if ($RegisterClaude) {
    Write-Step "Claude Code"
    if (-not (Test-Tool "claude")) { throw "claude is not on PATH. Add the server yourself: $Add" }
    Invoke-Checked "claude mcp add" { claude mcp add --scope user dexter -- $Launcher mcp }
}

Write-Host ""
Write-Host "Done." -ForegroundColor Green
if (-not $RegisterClaude) {
    Write-Host "Connect it to Claude Code:"
    Write-Host "    $Add"
}
Write-Host "Or run the model server by itself:"
Write-Host "    `"$Launcher`" serve"
