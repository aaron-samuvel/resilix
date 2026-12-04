# Create a virtualenv and install pinned dependencies (Windows PowerShell).
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
$py = if ($env:PYTHON) { $env:PYTHON } else { "python" }
& $py -c "import sys; assert sys.version_info >= (3, 12), 'Python 3.12+ required'"
if (-not (Test-Path .venv)) { & $py -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install -q --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -q -r requirements-dev.txt -r requirements-eval.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
Write-Host "ok: run .\scripts\run.ps1 then open http://127.0.0.1:7100/dashboard"
