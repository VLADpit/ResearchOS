# Smoke test for the frozen backend sidecar (Task 07.5-E1 verification).
# Not part of CI: run manually after scripts/build_backend_sidecar.ps1.
$ErrorActionPreference = "Continue"

Get-Process -Name "researchos-backend" -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep 1

$RepoRoot = Split-Path -Parent $PSScriptRoot
$ExeDir = Join-Path $RepoRoot "frontend\src-tauri\sidecar\researchos-backend"
$Exe = Join-Path $ExeDir "researchos-backend.exe"
if (-not (Test-Path $Exe)) { throw "sidecar not built: $Exe" }

$Shutdown = Join-Path $env:TEMP "ros_smoke.shutdown"
Remove-Item $Shutdown -ErrorAction SilentlyContinue

$env:ROS_HOST = "127.0.0.1"
$env:ROS_PORT = "8790"
$env:ROS_API_TOKEN = "smoke-token"
$env:ROS_SHUTDOWN_FILE = $Shutdown
$env:DATABASE_URL = "postgresql+asyncpg://smoke:smoke@127.0.0.1:1/smoke"

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $Exe
$psi.WorkingDirectory = $ExeDir
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.UseShellExecute = $false
$process = [System.Diagnostics.Process]::Start($psi)

# Drain both pipes from the very start: the default pipe buffer is only ~4 KB,
# and an unhandled error logs a multi-KB traceback. If nobody reads the pipes
# while the process runs, the child blocks on its next log write and the whole
# event loop freezes (observed in Task 07.5-E2.1).
$stdoutTask = $process.StandardOutput.ReadToEndAsync()
$stderrTask = $process.StandardError.ReadToEndAsync()

$ready = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep 1
    try {
        $r = Invoke-WebRequest "http://127.0.0.1:8790/health" -UseBasicParsing -TimeoutSec 2
        if ($r.StatusCode -eq 200) { $ready = $true; break }
    } catch {}
}
Write-Host "health ready: $ready (pid $($process.Id))"

function Probe([string]$label, [hashtable]$headers) {
    try {
        $resp = Invoke-WebRequest "http://127.0.0.1:8790/api/v1/papers" -Headers $headers -UseBasicParsing -TimeoutSec 10
        Write-Host "${label}: $($resp.StatusCode)"
    } catch {
        $code = $null
        if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
        Write-Host "${label}: $code"
    }
}
Probe "no-token" @{}
Probe "wrong-token" @{ "X-ROS-Token" = "wrong" }
Probe "good-token" @{ "X-ROS-Token" = "smoke-token" }

# Graceful shutdown via the signal file.
New-Item -ItemType File -Path $Shutdown -Force | Out-Null
$exited = $false
for ($i = 0; $i -lt 25; $i++) {
    Start-Sleep 1
    if ($process.HasExited) { $exited = $true; break }
}
Write-Host "graceful shutdown via signal file: $exited (exit code $($process.ExitCode))"

if (-not $process.HasExited) {
    $process.Kill()
    Write-Host "forced kill fallback used"
}

# Dump captured backend output for inspection (should contain no token).
$stdout = $stdoutTask.Result
$stderr = $stderrTask.Result
$outFile = Join-Path $env:TEMP "ros_smoke_output.txt"
Set-Content -Path $outFile -Value "=== STDOUT ===`n$stdout`n=== STDERR ===`n$stderr" -Encoding utf8
Write-Host "backend output saved to $outFile"
if ($stdout.Contains("smoke-token") -or $stderr.Contains("smoke-token")) {
    Write-Host "TOKEN LEAK DETECTED IN OUTPUT"
} else {
    Write-Host "token not present in captured output"
}
Remove-Item $Shutdown -ErrorAction SilentlyContinue