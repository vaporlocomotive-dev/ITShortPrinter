#Requires -Version 5.1
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path -LiteralPath (Join-Path $ScriptDir "..")).ProviderPath
Set-Location -LiteralPath $RepoRoot

$Python = Join-Path $RepoRoot ".\venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $Python)) {
    $AltPython = Join-Path $RepoRoot ".\.venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $AltPython) {
        $Python = $AltPython
    }
    else {
        [Console]::Error.WriteLine("Python venv not found: $Python. Run scripts/setup_local_windows.ps1 first.")
        exit 1
    }
}

if (-not $env:SHORTS_JOB_VISIBILITY) {
    $env:SHORTS_JOB_VISIBILITY = "unlisted"
}

$LogDir = Join-Path $RepoRoot ".mp\two_hour_job\logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$Timestamp = Get-Date -Format "yyyyMMdd-HHmmss-fff"
$LogPath = Join-Path $LogDir "two_hour_short_job_${Timestamp}_${PID}.log"

Write-Host "ITShortPrinter two-hour Shorts job starting"
Write-Host "Repo: $RepoRoot"
Write-Host "Visibility: $env:SHORTS_JOB_VISIBILITY"
Write-Host "Log: $LogPath"

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
}
catch {
}

$previousErrorActionPreference = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$logWriter = [System.IO.StreamWriter]::new($LogPath, $false, $utf8NoBom)
$logWriter.AutoFlush = $true
$global:LASTEXITCODE = 0
$jobExit = $null
try {
    & $Python "scripts\run_two_hour_short_job.py" *>&1 | ForEach-Object {
        $line = "$_"
        Write-Host $line
        $logWriter.WriteLine($line)
    }
    $jobExit = $LASTEXITCODE
}
finally {
    $logWriter.Dispose()
    $ErrorActionPreference = $previousErrorActionPreference
}
if ($null -eq $jobExit) {
    if ($null -eq $LASTEXITCODE -or $LASTEXITCODE -eq 0) {
        exit 1
    }
    exit $LASTEXITCODE
}
exit $jobExit
