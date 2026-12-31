@echo off
REM SpeakThread stop script: close llama-server + backend processes gracefully
REM NOTE: keep this file ASCII-only (no Chinese) to avoid cmd.exe encoding bugs
chcp 65001 >nul
cd /d "%~dp0"

REM Kill leftover server still listening on ports 8766 / 8080 (PowerShell method)
REM NOTE: $pid is a read-only PowerShell automatic variable; use $procId instead
powershell -NoProfile -Command "netstat -ano | Select-String ':8766.*LISTENING' | ForEach-Object { $procId = ($_.ToString() -split '\s+')[-1]; taskkill /f /pid $procId } | Out-Null" >nul 2>&1
powershell -NoProfile -Command "netstat -ano | Select-String ':8080.*LISTENING' | ForEach-Object { $procId = ($_.ToString() -split '\s+')[-1]; taskkill /f /pid $procId } | Out-Null" >nul 2>&1

echo [SpeakThread] Stopped. Ports 8766 / 8080 released.
echo [SpeakThread] Logs retained: llama-server.log / backend\server.out.log
