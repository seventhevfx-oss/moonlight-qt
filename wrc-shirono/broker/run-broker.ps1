# WRC SHIRONO broker - start script for Windows (PowerShell).
# First run: creates a Python environment, installs packages, and creates .env from .env.example.
# Run with:  powershell -ExecutionPolicy Bypass -File run-broker.ps1
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

if (Get-Command py -ErrorAction SilentlyContinue) { $pyExe = 'py'; $pyArgs = @('-3') }
elseif (Get-Command python -ErrorAction SilentlyContinue) { $pyExe = 'python'; $pyArgs = @() }
else { throw 'Python 3.10 or newer is required. Install it from https://www.python.org/downloads/ (tick "Add python.exe to PATH").' }

if (-not (Test-Path .venv)) {
  Write-Host 'Creating Python environment...'
  & $pyExe @pyArgs -m venv .venv
  if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment' }
  if (Test-Path .\wheels) {
    # Offline package: install from the bundled wheels\ folder, no internet needed
    Write-Host 'Installing packages from the bundled wheels folder (offline)...'
    & .\.venv\Scripts\python.exe -m pip install --quiet --no-index --find-links .\wheels -r requirements-offline.txt
  } else {
    & .\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt
  }
  if ($LASTEXITCODE -ne 0) {
    Remove-Item -Recurse -Force .venv
    throw 'Could not install the Python packages. If this server cannot reach pypi.org, use the offline package (with the wheels folder) and Python 3.13 64-bit.'
  }
}

if (-not (Test-Path .env)) {
  Copy-Item .env.example .env
  $key = (& .\.venv\Scripts\python.exe -m shirono_broker.keygen).Trim()
  (Get-Content .env) -replace '^SHIRONO_SECRET_KEY=.*', "SHIRONO_SECRET_KEY=$key" | Set-Content .env
  Write-Host 'Created .env with a new secret key. Fill in the sign-in (SSO) settings in .env, then run this script again.'
  exit 0
}

# Load .env into this process (KEY=VALUE lines; # starts a comment)
foreach ($line in Get-Content .env) {
  if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
    [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2].Trim(), 'Process')
  }
}
$port = if ($env:SHIRONO_PORT) { $env:SHIRONO_PORT } else { '8080' }
$uvArgs = @('shirono_broker.main:app', '--host', '0.0.0.0', '--port', $port, '--proxy-headers')
# HTTPS directly from the broker: set both paths in .env (PEM files)
if ($env:SHIRONO_SSL_CERTFILE -and $env:SHIRONO_SSL_KEYFILE) {
  foreach ($f in $env:SHIRONO_SSL_CERTFILE, $env:SHIRONO_SSL_KEYFILE) {
    if (-not (Test-Path $f)) { throw "Certificate file not found: $f" }
  }
  $uvArgs += @('--ssl-certfile', $env:SHIRONO_SSL_CERTFILE, '--ssl-keyfile', $env:SHIRONO_SSL_KEYFILE)
  Write-Host "WRC SHIRONO broker starting on https://0.0.0.0:$port ..."
} else {
  Write-Host "WRC SHIRONO broker starting on http://0.0.0.0:$port (no HTTPS certificate set) ..."
}
& .\.venv\Scripts\uvicorn.exe @uvArgs
