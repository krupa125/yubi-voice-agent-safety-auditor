param(
    [int]$Calls = 100000,
    [int]$Runs = 5
)
$ErrorActionPreference = "Stop"
if ($Calls -lt 1) { throw "Calls must be positive." }
if ($Runs -lt 1) { throw "Runs must be positive." }

$tag = "$(Get-Date -Format 'yyyyMMdd-HHmmss')-$([guid]::NewGuid().ToString('N').Substring(0, 8))"
$inputName = "container-benchmark-input-$tag.jsonl"
$outputName = "container-benchmark-report-$tag.jsonl"
$summaryName = "container-benchmark-results-$tag.json"
$inputPath = Join-Path $PWD $inputName
$outputPath = Join-Path $PWD $outputName
$summaryPath = Join-Path $PWD $summaryName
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
if (-not $dockerCli) { throw "Docker CLI not found. Start Docker Desktop and check its install path." }
$dockerBin = Split-Path -Parent $dockerCli
$originalPath = $env:Path

try {
    if (($env:Path -split ';') -notcontains $dockerBin) { $env:Path = "$dockerBin;$env:Path" }
    $engineInfo = (& $dockerCli info --format '{{.ServerVersion}}' 2>&1 | Out-String).Trim()
    $engineExitCode = $LASTEXITCODE
}
finally {
    $env:Path = $originalPath
}
if ($engineExitCode -ne 0) {
    throw "Docker CLI is installed but the Docker Engine is unreachable. Start Docker Desktop and wait for its engine to show Running. Details: $engineInfo"
}

$timer = [System.Diagnostics.Stopwatch]::StartNew()
try {
    if (($env:Path -split ';') -notcontains $dockerBin) { $env:Path = "$dockerBin;$env:Path" }
    & $dockerCli build -t yubi-voice-auditor .
    $buildExitCode = $LASTEXITCODE
}
finally {
    $env:Path = $originalPath
}
if ($buildExitCode -ne 0) { exit $buildExitCode }
$timer.Stop()
$buildSeconds = [Math]::Round($timer.Elapsed.TotalSeconds, 3)

& python generate_benchmark_data.py --calls $Calls --output $inputPath
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
$inputBytes = (Get-Item -LiteralPath $inputPath).Length
$runSamples = @()
for ($runIndex = 1; $runIndex -le $Runs; $runIndex++) {
    $timer.Restart()
    try {
        if (($env:Path -split ';') -notcontains $dockerBin) { $env:Path = "$dockerBin;$env:Path" }
        & $dockerCli run --rm -v "${PWD}:/app" yubi-voice-auditor $inputName --output "/app/$outputName"
        $runExitCode = $LASTEXITCODE
    }
    finally {
        $env:Path = $originalPath
    }
    if ($runExitCode -ne 0) { exit $runExitCode }
    $timer.Stop()
    $runSamples += [Math]::Round($timer.Elapsed.TotalSeconds, 3)
    Write-Host "Container run $runIndex/$($Runs): $($runSamples[-1]) seconds"
}

$sortedRunSamples = @($runSamples | Sort-Object)
$middle = [int][Math]::Floor($Runs / 2)
if ($Runs % 2 -eq 1) {
    $runMedian = [double]$sortedRunSamples[$middle]
}
else {
    $runMedian = ([double]$sortedRunSamples[$middle - 1] + [double]$sortedRunSamples[$middle]) / 2
}
$runMean = ($runSamples | Measure-Object -Average).Average
$runVariance = 0.0
if ($Runs -gt 1) {
    foreach ($sample in $runSamples) { $runVariance += [Math]::Pow($sample - $runMean, 2) }
    $runVariance /= ($Runs - 1)
}
$runStdev = [Math]::Sqrt($runVariance)
$throughputSamples = @($runSamples | ForEach-Object { [Math]::Round($Calls / $_, 2) })
$sortedThroughput = @($throughputSamples | Sort-Object)
if ($Runs % 2 -eq 1) {
    $throughputMedian = [double]$sortedThroughput[$middle]
}
else {
    $throughputMedian = ([double]$sortedThroughput[$middle - 1] + [double]$sortedThroughput[$middle]) / 2
}

$counts = @{ pass = 0; violation = 0; inconclusive = 0 }
$reportCount = 0
foreach ($line in [System.IO.File]::ReadLines($outputPath)) {
    $result = $line | ConvertFrom-Json
    if ($counts.ContainsKey($result.status)) { $counts[$result.status]++ }
    $reportCount++
}
if ($reportCount -ne $Calls) {
    throw "Expected $Calls report rows but found $reportCount."
}
$originalPath = $env:Path
try {
    if (($env:Path -split ';') -notcontains $dockerBin) { $env:Path = "$dockerBin;$env:Path" }
    $dockerVersion = (& $dockerCli --version 2>&1 | Out-String).Trim()
}
finally {
    $env:Path = $originalPath
}
$pythonVersion = (& python --version 2>&1 | Out-String).Trim()
$summary = [ordered]@{
    calls = $Calls
    runs = $Runs
    reports = $reportCount
    statuses = $counts
    input_bytes = $inputBytes
    docker_build_seconds = $buildSeconds
    container_run_seconds_median = [Math]::Round($runMedian, 3)
    container_run_seconds_sample_stdev = [Math]::Round($runStdev, 3)
    container_run_seconds_samples = $runSamples
    end_to_end_container_calls_per_second_median = [Math]::Round($throughputMedian, 2)
    end_to_end_container_calls_per_second_samples = $throughputSamples
    docker_cli = $dockerCli
    docker_image = "yubi-voice-auditor"
    docker_version = $dockerVersion
    python_version = $pythonVersion
    os = [System.Runtime.InteropServices.RuntimeInformation]::OSDescription
    machine = $env:COMPUTERNAME
    processor = $env:PROCESSOR_IDENTIFIER
    powershell = $PSVersionTable.PSVersion.ToString()
    scope = "Includes container startup, JSONL parsing, auditing, and writing report to a bind-mounted project folder; excludes image build and PowerShell validation of report rows."
    input_file = $inputName
    report_file = $outputName
}
$summary | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 $summaryPath
$summary | ConvertTo-Json -Depth 5
Write-Host "Benchmark summary: $summaryPath"
