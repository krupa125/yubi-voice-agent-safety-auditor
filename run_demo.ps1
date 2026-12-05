param(
    [string]$InputFile = "sample_calls.jsonl",
    [string]$OutputFile = "audit-report.jsonl"
)
$ErrorActionPreference = "Stop"

$dockerCommand = Get-Command docker -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$dockerCli = if ($dockerCommand) { [string]$dockerCommand.Source } else { $null }
$candidatePaths = @()
if ($env:LOCALAPPDATA) {
    $candidatePaths += Join-Path $env:LOCALAPPDATA "Programs\DockerDesktop\resources\bin\docker.exe"
}
if ($env:USERPROFILE) {
    $candidatePaths += Join-Path $env:USERPROFILE "AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe"
}
if ($env:ProgramFiles) {
    $candidatePaths += Join-Path $env:ProgramFiles "Docker\Docker\resources\bin\docker.exe"
}
if (-not $dockerCli) {
    foreach ($candidate in $candidatePaths) {
        if (Test-Path -LiteralPath $candidate) { $dockerCli = [string]$candidate; break }
    }
}

if ($dockerCli) {
    $dockerBin = Split-Path -Parent $dockerCli
    $originalPath = $env:Path
    try {
        if (($env:Path -split ';') -notcontains $dockerBin) { $env:Path = "$dockerBin;$env:Path" }
        & $dockerCli info --format '{{.ServerVersion}}' *> $null
        $engineExitCode = $LASTEXITCODE
    }
    finally {
        $env:Path = $originalPath
    }
    if ($engineExitCode -ne 0) {
        Write-Host "Docker CLI was found, but Docker Engine is not reachable; running with local Python. Start Docker Desktop to use the container path."
        $dockerCli = $null
    }
}

if ($dockerCli) {
    $dockerBin = Split-Path -Parent $dockerCli
    $originalPath = $env:Path
    try {
        if (($env:Path -split ';') -notcontains $dockerBin) { $env:Path = "$dockerBin;$env:Path" }
        Write-Host "Using Docker CLI: $dockerCli"
        & $dockerCli build -t yubi-voice-auditor .
        $buildExitCode = $LASTEXITCODE
        if ($buildExitCode -eq 0) {
            & $dockerCli run --rm -v "${PWD}:/app" yubi-voice-auditor $InputFile --output "/app/$OutputFile"
            $runExitCode = $LASTEXITCODE
            if ($runExitCode -eq 0) {
                & $dockerCli run --rm -v "${PWD}:/app" --entrypoint python yubi-voice-auditor evaluate.py --output /app/evaluation_results.json --summary
                $evaluationExitCode = $LASTEXITCODE
            }
            if ($evaluationExitCode -eq 0) {
                & $dockerCli run --rm -v "${PWD}:/app" --entrypoint python yubi-voice-auditor -m src.transaction_gate --database /app/demo-transaction-state.sqlite3 --self-test
                $gateExitCode = $LASTEXITCODE
            }
        }
    }
    finally {
        $env:Path = $originalPath
    }
    if ($buildExitCode -ne 0) { exit $buildExitCode }
    if ($runExitCode -ne 0) { exit $runExitCode }
    if ($evaluationExitCode -ne 0) { exit $evaluationExitCode }
    if ($gateExitCode -ne 0) { exit $gateExitCode }
    Write-Host "Completed sample audit, labeled evaluation, and idempotency self-check."
    exit 0
}

Write-Host "Docker is unavailable; running with the local Python interpreter."
& python auditor.py "$InputFile" --output "$OutputFile"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& python evaluate.py --output evaluation_results.json --summary
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
& python -m src.transaction_gate --database demo-transaction-state.sqlite3 --self-test
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Completed sample audit, labeled evaluation, and idempotency self-check."
exit 0
