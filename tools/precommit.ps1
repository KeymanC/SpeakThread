# tools/precommit.ps1 — 提交前一键检查（M4 FIX-16 第 6 条，docs/round2/05-M4）
# 内容：① node --check 全部 js/**/*.js 语法  ② node --test core/* 单测
#       ③ python tools/verify_data.py（教学数据可信度校验，离线）
#       ④ python tools/verify_p1p2.py  ⑤ python tools/verify_round2.py
#       ⑥ python tests/run_grammar_golden.py（评审BUG-03 纠错 golden set，离线）
# FIX-08（2026-12-30，v0.7.12 修复版，原 v0.9.0）：④⑤ 不再依赖 8766 上的开发后端——
#   脚本自己起隔离后端（临时端口 8877 + 临时数据目录 tools\.precommit-data），
#   用 ST_BASE_URL / ST_UID / ST_TOKEN / ST_DATA_DIR 把回归脚本指过去，跑完自动收掉。
#   真实 data/ 目录不再被 precommit 写入（此前 verify 脚本直接 POST /api/progress 污染用户数据）。
# node 解析顺序：系统 PATH 的 node → 便携版 tools\nodejs_tmp_x\node-v22.15.0-… 或 tools\node-v22.14.0-…（FIX-R2-21）
# 用法：在任意位置执行  powershell -ExecutionPolicy Bypass -File tools\precommit.ps1

# 约定（AGENTS.md）：$ErrorActionPreference 用 Continue + $LASTEXITCODE 判定失败；
# Stop 模式下原生进程 stderr 会变成终止性错误且重定向拦不住。
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
# node 探测顺序（FIX-R2-21）：系统 PATH → 两个便携版目录名都试（本机是 node-v22.14.0，旧脚本只试 22.15.0 会误报）
$candidates = @('tools\nodejs_tmp_x\node-v22.15.0-win-x64\node.exe', 'tools\node-v22.14.0-win-x64\node.exe') | ForEach-Object { Join-Path $root $_ }
if (Get-Command node -ErrorAction SilentlyContinue) { $node = 'node' }
else {
  foreach ($c in $candidates) { if (Test-Path $c) { $node = $c; break } }
  if (-not $node) { throw '未找到 node：请安装 Node.js，或把便携版解压到 tools\ 下的 node 目录' }
}

Write-Host '== 1/6  node --check 全部 js ==' -ForegroundColor Cyan
$jsFiles = Get-ChildItem (Join-Path $root 'js') -Recurse -Filter '*.js' |
  Where-Object { $_.FullName -notmatch 'node_modules' }
foreach ($f in $jsFiles) {
  & $node --check $f.FullName
  if ($LASTEXITCODE -ne 0) { throw "node --check 失败：$($f.FullName)" }
}
Write-Host ("   {0} 个 js 文件语法通过" -f $jsFiles.Count) -ForegroundColor Green

Write-Host '== 2/6  node --test core/* 单测 ==' -ForegroundColor Cyan
# 注意：node --test 的目录参数在部分版本会被当 CJS 入口，故显式枚举测试文件
$testFiles = Get-ChildItem (Join-Path $root 'js') -Recurse -Include '*.test.mjs','*.test.js','*.test.cjs' |
  Where-Object { $_.FullName -notmatch 'node_modules' }
if (-not $testFiles) { throw '未找到单测文件（js/**/*.test.mjs）' }
& $node --test $testFiles.FullName
if ($LASTEXITCODE -ne 0) { throw 'core/* 单测失败' }

$py = Join-Path $root 'runtime\python\python.exe'
if (-not (Test-Path $py)) { $py = 'python' }

Write-Host '== 3/6  教学数据校验 verify_data.py ==' -ForegroundColor Cyan
& $py (Join-Path $root 'tools\verify_data.py')
if ($LASTEXITCODE -ne 0) { throw 'verify_data.py 失败' }

# ---- FIX-08：隔离后端（临时 8877 + 临时数据目录），④⑤ 指过去跑 ----
$isoPort = 8877
$tmpData = Join-Path $root 'tools\.precommit-data'
$isoToken = 'precommit-local-token'
if (Test-Path $tmpData) { Remove-Item -Recurse -Force $tmpData }
& $py (Join-Path $root 'tools\seed_testdata.py') $tmpData --token $isoToken
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $tmpData)) { throw '隔离数据目录准备失败（seed_testdata.py）' }

$env:SPEAKTHREAD_DATA_DIR = $tmpData     # 后端数据目录 → 临时目录（真实 data/ 只读都不碰）
$env:ST_BASE_URL = "http://127.0.0.1:$isoPort"
$env:ST_UID = 'u_default'
$env:ST_TOKEN = $isoToken
$env:ST_DATA_DIR = $tmpData

$serverProc = Start-Process -FilePath $py -ArgumentList '-u', 'backend\server.py', '--port', $isoPort, '--host', '127.0.0.1' `
  -WorkingDirectory $root -PassThru -WindowStyle Hidden
# 等 /api/health 就绪（预热在后台线程跑，端口绑定后 1~2s 内即可响应；给 60s 余量）
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
  try {
    $h = Invoke-WebRequest -Uri "http://127.0.0.1:$isoPort/api/health" -UseBasicParsing -TimeoutSec 3
    if ($h.StatusCode -eq 200) { $ready = $true; break }
  } catch { Start-Sleep -Milliseconds 1000 }
}
if (-not $ready) {
  if ($serverProc) { Stop-Process -Id $serverProc.Id -Force -ErrorAction SilentlyContinue }
  throw "隔离后端（端口 $isoPort）60s 内未就绪，检查 tools\.precommit-data 与 runtime\models"
}
Write-Host "   隔离后端已就绪：http://127.0.0.1:$isoPort（数据目录 $tmpData）" -ForegroundColor Green

try {
  Write-Host '== 4/6  verify_p1p2.py（隔离后端）==' -ForegroundColor Cyan
  & $py (Join-Path $root 'tools\verify_p1p2.py')
  if ($LASTEXITCODE -ne 0) { throw 'verify_p1p2.py 失败' }

  Write-Host '== 5/6  verify_round2.py（隔离后端）==' -ForegroundColor Cyan
  & $py (Join-Path $root 'tools\verify_round2.py')
  if ($LASTEXITCODE -ne 0) { throw 'verify_round2.py 失败' }
}
finally {
  # 无论成败都收掉隔离后端 + 清理临时数据目录（不留测试残留）
  if ($serverProc -and -not $serverProc.HasExited) {
    Stop-Process -Id $serverProc.Id -Force -ErrorAction SilentlyContinue
  }
  Remove-Item -Recurse -Force $tmpData -ErrorAction SilentlyContinue
  Remove-Item Env:SPEAKTHREAD_DATA_DIR, Env:ST_BASE_URL, Env:ST_UID, Env:ST_TOKEN, Env:ST_DATA_DIR -ErrorAction SilentlyContinue
}

Write-Host '== 6/6  语法纠错 golden set（评审BUG-03）==' -ForegroundColor Cyan
& $py (Join-Path $root 'tests\run_grammar_golden.py')
if ($LASTEXITCODE -ne 0) { throw 'grammar golden set 失败' }

Write-Host 'precommit：全部通过 ✅' -ForegroundColor Green