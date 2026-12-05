param(
    [string]$OutputDirectory = (Join-Path $PSScriptRoot "certs")
)
$ErrorActionPreference = "Stop"

$opensslCommand = Get-Command openssl -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$openssl = if ($opensslCommand) { [string]$opensslCommand.Source } else { $null }
$candidates = @()
if ($env:ProgramFiles) {
    $candidates += Join-Path $env:ProgramFiles "Git\usr\bin\openssl.exe"
    $candidates += Join-Path $env:ProgramFiles "OpenSSL-Win64\bin\openssl.exe"
}
if (-not $openssl) {
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) { $openssl = $candidate; break }
    }
}
if (-not $openssl) { throw "OpenSSL was not found. Install Git for Windows or OpenSSL, then retry." }

New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$certificate = Join-Path $OutputDirectory "tls.crt"
$privateKey = Join-Path $OutputDirectory "tls.key"
& $openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 30 `
    -keyout $privateKey -out $certificate -subj "/CN=localhost" `
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
if ($LASTEXITCODE -ne 0) { throw "OpenSSL failed to create the development certificate." }
Write-Host "Created a 30-day self-signed development certificate: $certificate"
Write-Host "Keep the private key local and use a trusted certificate for deployed environments."
