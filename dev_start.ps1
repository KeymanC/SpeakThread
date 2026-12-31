# Dev launcher for Windows PowerShell 5.1 (no pwsh, no -NoWindow).
# Starts llama-server + backend in hidden windows, waits for /api/health,
# then probes the API endpoints and prints a short report.
#
# Usage:  powershell -NoProfile -ExecutionPolicy Bypass -File dev_start.ps1
# Stop:   double-click stop.bat  (or run: powershell -File dev_stop.ps1)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

function Stop-Port([int]$Port) {
  $lines = netstat -ano | Select-String ":$Port\s.*LISTENING"
  foreach ($line in $lines) {
    $procId = ($line.ToString() -split '\s+')[-1]
    if ($procId -and $procId -ne '0') {
      taskkill /f /pid $procId 2>&1 | Out-Null
    }
  }
}

function Start-Hidden([string]$Title, [string]$Cmd) {
  # 5.1 has no -NoWindow. -WindowStyle Hidden + a cmd wrapper is the portable way.
  Start-Process -FilePath 'cmd.exe' -ArgumentList '/c', $Cmd -WindowStyle Hidden
}

Write-Host '[1/4] freeing ports 8766 / 8080 ...'
Stop-Port 8766
Stop-Port 8080

Write-Host '[2/4] starting llama-server (8080) via unified launcher ...'
# FIX-M05（M-16）：start.bat / dev_start.ps1 / 应用内热切换三路统一走同一套
# spawn 逻辑——tools\model_launcher.py 读 data\model_config.json、模型不可用时
# 回落 3B 并改写配置、日志追加 logs\llama-server.log、写 data\runtime\llama.pid。
$exe = $null
if ((Test-Path 'llama.cpp\cuda\llama-server.exe') -or (Test-Path 'llama.cpp\cpu\llama-server.exe')) { $exe = 'llama.cpp' }
if ($exe) {
  & runtime\python\python.exe tools\model_launcher.py 2>&1 | ForEach-Object { Write-Host ("      " + $_) }
  if ($LASTEXITCODE -ne 0) { Write-Host '      WARNING: llama-server not started - LLM falls back to demo replies.' }
} else {
  Write-Host '      llama-server.exe not found, skipping LLM.'
}

Write-Host '[3/4] starting backend (8766) ...'
Start-Hidden 'SpeakThread Server' 'runtime\python\python.exe -u backend\server.py --port 8766 > backend\server.out.log 2>&1'

Write-Host '[4/4] waiting for /api/health ...'
$ready = $false
for ($i = 0; $i -lt 40; $i++) {
  try {
    # -UseBasicParsing is REQUIRED on 5.1, otherwise it tries to load the IE engine
    # and throws "Windows PowerShell 处于非交互模式。朗读和提示功能不可用。"
    $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8766/api/health'
    if ($r.StatusCode -eq 200) { $ready = $true; break }
  } catch { Start-Sleep -Milliseconds 500 }
}
if (-not $ready) {
  Write-Host '  backend not ready. Check backend\server.out.log'
  exit 1
}
Write-Host '  backend ready.'

Write-Host ''
Write-Host '--- endpoint probe (PASS / WARMING / SKIP / FAIL) ---'

# FIX-08: probe with the default user's token (progress/models are private routes),
# and classify llama-server "not ready yet" as WARMING instead of a fake FAIL.
$token = ''
foreach ($reg in @('data\users.json', 'data\users\users.json')) {
  if (Test-Path $reg) {
    try {
      $j = Get-Content $reg -Raw | ConvertFrom-Json
      $u = $j.users | Where-Object { $_.id -eq 'u_default' } | Select-Object -First 1
      if (-not $u) { $u = $j.users | Select-Object -First 1 }
      if ($u) { $token = $u.token; break }
    } catch { }
  }
}
if ($token) { Write-Host ("  (using default-user token for private probes)") }
else { Write-Host '  WARNING: no user token found; private probes will report 401' }

function Probe([string]$Name, [string]$Url, [bool]$NeedsToken) {
  $headers = @{}
  if ($NeedsToken -and $token) { $headers['X-User-Token'] = $token }
  try {
    $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 -Headers $headers $Url
    Write-Host ("  {0,-16} PASS  {1}  ({2} bytes)" -f $Name, $r.StatusCode, $r.Content.Length)
    return 'PASS'
  } catch {
    $code = $null
    if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
    Write-Host ("  {0,-16} FAIL  {1}" -f $Name, ($(if ($code) { $code } else { $_.Exception.Message })))
    return 'FAIL'
  }
}

$public = @(
  @{ n = 'health';        u = 'http://127.0.0.1:8766/api/health';        t = $false },
  @{ n = 'models';        u = 'http://127.0.0.1:8766/api/models';        t = $false },
  @{ n = 'models/status'; u = 'http://127.0.0.1:8766/api/models/status'; t = $false },
  @{ n = 'progress';      u = 'http://127.0.0.1:8766/api/progress';      t = $true  },
  @{ n = 'courses';       u = 'http://127.0.0.1:8766/data/courses.json'; t = $false },
  @{ n = 'vocab';         u = 'http://127.0.0.1:8766/data/vocab.json';   t = $false }
)
$states = @()
foreach ($e in $public) { $states += Probe $e.n $e.u $e.t }

# llama-server: poll /health up to 60s; 503/loading/warming => WARMING, not FAIL.
if (-not $exe) {
  Write-Host ("  {0,-16} SKIP   llama-server not installed" -f 'llm (8080)')
  $states += 'SKIP'
} else {
  $llmState = 'FAIL'
  for ($i = 0; $i -lt 120; $i++) {  # 120 x 0.5s = 60s
    try {
      $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 'http://127.0.0.1:8080/health'
      if ($r.StatusCode -eq 200) {
        Write-Host ("  {0,-16} PASS  200  ({1} bytes)" -f 'llm (8080)', $r.Content.Length)
        $llmState = 'PASS'; break
      }
      $llmState = 'WARMING'
    } catch {
      $code = $null
      if ($_.Exception.Response) { $code = [int]$_.Exception.Response.StatusCode }
      if ($code -eq 503) { $llmState = 'WARMING' }
    }
    Start-Sleep -Milliseconds 500
  }
  if ($llmState -eq 'WARMING') {
    Write-Host '  llm (8080)     WARMING  (still loading model after 60s; will serve once ready)'
  } elseif ($llmState -eq 'FAIL') {
    Write-Host '  llm (8080)     FAIL  (not listening; check llama-server.log)'
  }
  $states += $llmState
}

$fail = ($states | Where-Object { $_ -eq 'FAIL' }).Count
Write-Host ''
if ($fail -gt 0) { Write-Host ("Result: {0} FAIL -> exit 1" -f $fail); exit 1 }
Write-Host 'Result: no FAIL (WARMING/SKIP are acceptable at cold start).'
Write-Host ''
Write-Host 'Open: http://127.0.0.1:8766/index.html'