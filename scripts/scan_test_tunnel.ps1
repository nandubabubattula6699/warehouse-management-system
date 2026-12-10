<#
Temporary HTTPS access to THIS PC's Warehouse OS for /scan-test on phones and tablets (Cloudflare quick tunnel).

  LOCAL DATABASE ONLY: the app gets DATABASE_URL from .env only if it points to this PC (localhost / 127.0.0.1);
  every other database variable (PRODUCTION_DATABASE_URL, DATABASE_PUBLIC_URL, POSTGRES_URL) is removed from the
  app's environment. Anything else stops the script before anything starts.
  The app listens on 127.0.0.1 only; the tunnel is the only way in. The app still needs a login (admin for /scan-test).
  Nothing keeps running: the app and the tunnel run inside a Windows job object that is closed when this script ends
  (Ctrl+C, closing the window, or an error), which ends both processes.

Usage (from the project folder, in PowerShell):
  powershell -ExecutionPolicy Bypass -File scripts\scan_test_tunnel.ps1 -CheckOnly   # checks only, starts nothing
  powershell -ExecutionPolicy Bypass -File scripts\scan_test_tunnel.ps1              # start; Ctrl+C to stop
Needs cloudflared.exe (on PATH or -Cloudflared <path>). Prints no passwords or keys.
#>
param(
    [switch]$CheckOnly,
    [int]$Port = 8000,
    [string]$Cloudflared = "cloudflared"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Stop-With($msg) { Write-Host "STOP: $msg" -ForegroundColor Red; exit 1 }

# ---------------------------------------------------------------- local database only
$envFile = Join-Path $root ".env"
if (-not (Test-Path $envFile)) { Stop-With ".env not found in $root" }
$dbUrl = $null
foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*DATABASE_URL\s*=\s*(.+?)\s*$') { $dbUrl = $Matches[1].Trim('"').Trim("'") }
}
if (-not $dbUrl) { Stop-With "DATABASE_URL is not set in .env" }
try { $uri = [System.Uri]$dbUrl } catch { Stop-With "DATABASE_URL in .env is not a valid URL" }
if ($uri.Host -notin @("localhost", "127.0.0.1", "::1")) {
    Stop-With "DATABASE_URL in .env points to '$($uri.Host)', not this PC. Only a local database is allowed."
}
Write-Host "Database: $($uri.Host):$($uri.Port)$($uri.AbsolutePath) (local)"

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { Stop-With "Python not found at $py" }
$cf = Get-Command $Cloudflared -ErrorAction SilentlyContinue
if (-not $cf) { Stop-With "cloudflared not found ('$Cloudflared'). Install it first, or pass -Cloudflared <path to cloudflared.exe>." }
Write-Host "cloudflared: $($cf.Source)"
Write-Host "App: http://127.0.0.1:$Port (this PC only; reachable from outside only through the tunnel)"
if ($CheckOnly) { Write-Host "Checks passed. Nothing was started (-CheckOnly)." -ForegroundColor Green; exit 0 }

# ---------------------------------------------------------------- job object: children end with this script
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class ScanTestJob {
    [StructLayout(LayoutKind.Sequential)] struct BASIC { public long a; public long b; public uint LimitFlags;
        public UIntPtr c; public UIntPtr d; public uint e; public UIntPtr f; public uint g; public uint h; }
    [StructLayout(LayoutKind.Sequential)] struct IO { public ulong a, b, c, d, e, f; }
    [StructLayout(LayoutKind.Sequential)] struct EXT { public BASIC Basic; public IO Io; public UIntPtr p1, p2, p3, p4; }
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateJobObject(IntPtr a, string n);
    [DllImport("kernel32.dll")] static extern bool SetInformationJobObject(IntPtr j, int c, ref EXT i, uint l);
    [DllImport("kernel32.dll")] static extern bool AssignProcessToJobObject(IntPtr j, IntPtr p);
    public static IntPtr Create() {
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        EXT info = new EXT(); info.Basic.LimitFlags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (!SetInformationJobObject(job, 9, ref info, (uint)Marshal.SizeOf(typeof(EXT))))
            throw new Exception("could not set up the job object");
        return job;
    }
    public static void Add(IntPtr job, IntPtr process) {
        if (!AssignProcessToJobObject(job, process)) throw new Exception("could not add the process to the job object");
    }
}
"@
$job = [ScanTestJob]::Create()
# This PowerShell process joins too, so everything it starts (and their children) is in the job and ends with it.
[ScanTestJob]::Add($job, (Get-Process -Id $PID).Handle)

# The app's environment: the local database only.
foreach ($v in "PRODUCTION_DATABASE_URL", "DATABASE_PUBLIC_URL", "POSTGRES_URL") { Remove-Item "Env:$v" -ErrorAction SilentlyContinue }
$env:DATABASE_URL = $dbUrl

$app = $null; $tunnel = $null
try {
    $app = Start-Process -FilePath $py -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$Port" `
        -NoNewWindow -PassThru
    Start-Sleep -Seconds 4
    if ($app.HasExited) { Stop-With "the app did not start (see the messages above)" }
    Write-Host "Starting the tunnel. Open the https://....trycloudflare.com address it prints, then /scan-test." -ForegroundColor Cyan
    Write-Host "Press Ctrl+C (or close this window) to stop both." -ForegroundColor Cyan
    $tunnel = Start-Process -FilePath $cf.Source -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:$Port" `
        -NoNewWindow -PassThru
    while (-not $app.HasExited -and -not $tunnel.HasExited) { Start-Sleep -Seconds 1 }
} finally {
    foreach ($p in @($tunnel, $app)) { if ($p -and -not $p.HasExited) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } }
    Write-Host "Stopped: app and tunnel." -ForegroundColor Yellow
}
