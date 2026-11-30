# Phase audit gate. Fails fast on the first failed check.
# Usage: pwsh scripts/audit.ps1 [-SkipSecurity]
param([switch]$SkipSecurity)

# Native tools may write warnings to stderr; gate on exit codes, not stderr.
$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PWD
if (Test-Path (Join-Path $PWD 'app')) { $root = $PWD }
Set-Location $root

function Invoke-Check([string]$Name, [scriptblock]$Command) {
    Write-Host "`n=== $Name ===" -ForegroundColor Cyan
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "AUDIT FAILED: $Name (exit $LASTEXITCODE)"
    }
}

$env:APP_ENV = 'dev'
if (-not $env:SECRET_KEY) {
    $env:SECRET_KEY = 'test-secret-key-do-not-use-in-prod-32chars'
}
if (-not $env:RAZORPAY_WEBHOOK_SECRET) {
    $env:RAZORPAY_WEBHOOK_SECRET = 'whsec_test'
}

Invoke-Check 'pytest (full suite)' { python -m pytest -q }
Invoke-Check 'pytest (coverage)' { python -m pytest -q --cov=app --cov-report=term-missing }

if (-not $SkipSecurity) {
    Invoke-Check 'ruff' { python -m ruff check app tests scripts }
    Invoke-Check 'bandit (medium+)' { python -m bandit -q -ll -r app -x app/templates }
    Invoke-Check 'detect-secrets' {
        $files = @(git ls-files --cached --others --exclude-standard | Where-Object { $_ -ne '.secrets.baseline' })
        python -m detect_secrets scan --no-verify --baseline .secrets.baseline @files
    }
    Invoke-Check 'pip-audit' { python -m pip_audit -r requirements.txt }
}

Write-Host "`nAUDIT PASSED" -ForegroundColor Green
