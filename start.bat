@echo off
REM SpeakThread one-click launcher: portable Python + backend + browser
REM NOTE: keep this file ASCII-only (no Chinese) to avoid cmd.exe encoding bugs
chcp 65001 >nul
cd /d "%~dp0"

REM 0) bootstrap (new machine): if portable runtime is missing, run env\setup.ps1
REM    to auto-download Python 3.13 + install deps (Tsinghua mirror, CUDA via nvidia wheels).
REM    Idempotent: on a healthy machine this check is skipped instantly.
if not exist "runtime\python\python.exe" (
  echo [SpeakThread] Portable runtime not found - running environment setup...
  powershell -NoProfile -ExecutionPolicy Bypass -File "env\setup.ps1"
  REM FIX-R4-15 - v0.7.12: stop here if setup failed. Before, a failed setup - no network /
  REM mirror down / disk full - fell through to the next lines and died with cryptic
  REM "can't open python313._pth" / "python.exe not found" errors instead of the real reason.
  if errorlevel 1 (
    echo.
    echo [SpeakThread] Environment setup FAILED. See the messages above and env\setup.log
    echo [SpeakThread] ^(or runtime\pi_install.log^) for details, fix the problem, then run start.bat again.
    pause
    exit /b 1
  )
)

REM 1) enable "import site" in python313._pth if it is commented out
powershell -NoProfile -Command "(Get-Content 'runtime\python\python313._pth') -replace '^#import site','import site' | Set-Content 'runtime\python\python313._pth' -Encoding ascii"

REM 2) kill any leftover server still listening on ports 8766 / 8080 (via PowerShell, reliable)
REM    NOTE: $pid is a read-only PowerShell automatic variable; use $procId instead
powershell -NoProfile -Command "netstat -ano | Select-String ':8766.*LISTENING' | ForEach-Object { $procId = ($_.ToString() -split '\s+')[-1]; taskkill /f /pid $procId } | Out-Null" >nul 2>&1
powershell -NoProfile -Command "netstat -ano | Select-String ':8080.*LISTENING' | ForEach-Object { $procId = ($_.ToString() -split '\s+')[-1]; taskkill /f /pid $procId } | Out-Null" >nul 2>&1

REM 3) start llama-server via the ONE unified launcher (FIX-M05 / M-16):
REM    tools\model_launcher.py reads data\model_config.json; if the configured
REM    model is unusable it falls back to the BEST installed usable local LLM
REM    (same recommendation rule as the UI: largest installed, 7B over 3B) and
REM    REWRITES the config; if nothing is installed it skips starting and tells
REM    the user to download a model from the in-app Model Library. It appends
REM    logs to logs\llama-server.log and writes data\runtime\llama.pid.
REM    It shares the exact same spawn logic with the in-app hot-switch
REM    (backend/runtime_manager.py), so there is no second copy of args.
runtime\python\python.exe tools\model_launcher.py
if errorlevel 1 (
  echo [SpeakThread] WARNING: llama-server not started ^(model missing or incomplete^).
  echo [SpeakThread] LLM chat will fall back to demo replies.
  echo [SpeakThread] Download it from the in-app Model Library, or from:
  echo [SpeakThread]   https://hf-mirror.com/Qwen/Qwen2.5-3B-Instruct-GGUF
  echo.
)

REM 5) start backend on port 8766, hidden window
REM    (-u = unbuffered: without it, prints stay in Python's buffer when
REM    redirected to a file and the log looks empty)
powershell -NoProfile -Command "Start-Process -WindowStyle Hidden -FilePath 'cmd.exe' -ArgumentList '/c','runtime\python\python.exe -u backend\server.py --port 8766 > backend\server.out.log 2>&1'"

REM 6) wait until /api/health answers (up to ~10s per round, 2 rounds: relaunch
REM    once if the first backend died - same redirect-race as step 4), then open browser
powershell -NoProfile -Command "$up = $false; for ($try = 0; $try -lt 2 -and -not $up; $try++) { if ($try -gt 0) { Start-Process -WindowStyle Hidden -FilePath 'cmd.exe' -ArgumentList '/c','runtime\python\python.exe -u backend\server.py --port 8766 > backend\server.out.log 2>&1' }; for ($i = 0; $i -lt 20; $i++) { try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 1 'http://127.0.0.1:8766/api/health' | Out-Null; $up = $true; break } catch { Start-Sleep -Milliseconds 500 } }; if (-not $up) { Write-Host '[SpeakThread] WARNING: backend not up yet' } else { Write-Host '[SpeakThread] Backend ready' } }"
start "" "http://127.0.0.1:8766/index.html"
echo [SpeakThread] Backend: http://127.0.0.1:8766/  (log: backend\server.out.log)
echo [SpeakThread] llama-server log: logs\llama-server.log
echo [SpeakThread] Manual stop: stop.bat