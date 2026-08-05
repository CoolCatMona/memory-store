param(
    [string]$Vault,
    [string]$HostName = "127.0.0.1",
    [int]$Port = 8765,
    [string]$LogFile,
    [switch]$Foreground,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

function Show-Usage {
    Write-Host "Start the Memory Store localhost HTTP MCP server for one vault."
    Write-Host ""
    Write-Host "Usage:"
    Write-Host "  .\scripts\start-vault-mcp.ps1 -Vault <vault-path>"
    Write-Host ""
    Write-Host "Optional:"
    Write-Host "  Set MEMORY_VAULT in your shell or repo .env, then run without -Vault."
    Write-Host "  Use -Port to select another localhost port."
    Write-Host "  Use -LogFile to select another operational log path."
    Write-Host "  Use -Foreground when you want the server to stay attached to this terminal."
    Write-Host "  This helper does not enable a non-loopback bind."
}

function Import-LocalEnv {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path)) {
        return
    }

    foreach ($line in Get-Content -LiteralPath $Path) {
        $trimmed = $line.Trim()
        if ($trimmed.Length -eq 0 -or $trimmed.StartsWith("#")) {
            continue
        }

        $parts = $trimmed.Split("=", 2)
        if ($parts.Count -ne 2) {
            continue
        }

        $name = $parts[0].Trim()
        $value = $parts[1].Trim().Trim('"').Trim("'")
        if ($name -and -not [Environment]::GetEnvironmentVariable($name, "Process")) {
            [Environment]::SetEnvironmentVariable($name, $value, "Process")
        }
    }
}

function Test-McpEndpoint {
    param(
        [string]$Endpoint
    )

    $body = @{
        jsonrpc = "2.0"
        id = 1
        method = "initialize"
        params = @{
            protocolVersion = "2025-11-25"
            capabilities = @{}
            clientInfo = @{
                name = "start-vault-mcp"
                version = "1.0"
            }
        }
    } | ConvertTo-Json -Depth 8

    try {
        $response = Invoke-WebRequest `
            -Uri $Endpoint `
            -Method Post `
            -ContentType "application/json" `
            -Headers @{ Accept = "application/json, text/event-stream" } `
            -Body $body `
            -UseBasicParsing `
            -TimeoutSec 5
        return $response.StatusCode -eq 200 -and $response.Content.Contains('"result"')
    }
    catch {
        return $false
    }
}

function Quote-Arg {
    param([string]$Value)
    return '"' + ($Value -replace '"', '\"') + '"'
}

if ($Help) {
    Show-Usage
    exit 0
}

$repoRoot = Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")
Import-LocalEnv -Path (Join-Path $repoRoot ".env")

if (-not $Vault) {
    $Vault = [Environment]::GetEnvironmentVariable("MEMORY_VAULT", "Process")
}

if (-not $Vault) {
    Show-Usage
    throw "Pass -Vault or set MEMORY_VAULT in your shell or repo .env."
}

if (-not (Test-Path -LiteralPath $Vault)) {
    throw "Vault path does not exist: $Vault"
}

$vaultPath = (Resolve-Path -LiteralPath $Vault).Path
if (-not $LogFile) {
    $LogFile = Join-Path $vaultPath ".generated\mcp.log"
}
$logDir = Split-Path -Parent $LogFile
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

$venvMem = Join-Path $repoRoot ".venv\Scripts\mem.exe"
if (Test-Path -LiteralPath $venvMem) {
    $mem = (Resolve-Path -LiteralPath $venvMem).Path
}
else {
    $command = Get-Command mem -ErrorAction Stop
    $mem = $command.Source
}

$endpoint = "http://${HostName}:${Port}/mcp"
if (Test-McpEndpoint -Endpoint $endpoint) {
    Write-Host "MCP server is already running at $endpoint"
    exit 0
}

$listener = Get-NetTCPConnection -LocalAddress $HostName -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    throw "Port $Port is already in use by process $($listener.OwningProcess), but it did not answer as an MCP server."
}

$serverArgs = @(
    "mcp",
    "serve",
    "--vault",
    $vaultPath,
    "--transport",
    "http",
    "--host",
    $HostName,
    "--port",
    [string]$Port,
    "--log-file",
    $LogFile
)

if ($Foreground) {
    & $mem @serverArgs
    exit $LASTEXITCODE
}

$argumentString = ($serverArgs | ForEach-Object { Quote-Arg $_ }) -join " "
$process = Start-Process `
    -FilePath $mem `
    -ArgumentList $argumentString `
    -WorkingDirectory $repoRoot `
    -WindowStyle Hidden `
    -PassThru

$deadline = (Get-Date).AddSeconds(15)
while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 500
    if ($process.HasExited) {
        throw "MCP server process exited early with code $($process.ExitCode). Check $LogFile."
    }
    if (Test-McpEndpoint -Endpoint $endpoint) {
        $owner = Get-NetTCPConnection -LocalAddress $HostName -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
            Select-Object -First 1 -ExpandProperty OwningProcess
        Write-Host "MCP server started at $endpoint"
        Write-Host "Vault: $vaultPath"
        Write-Host "Wrapper PID: $($process.Id)"
        if ($owner) {
            Write-Host "Listening PID: $owner"
        }
        Write-Host "Log: $LogFile"
        exit 0
    }
}

throw "MCP server did not answer at $endpoint within 15 seconds. Check $LogFile."
