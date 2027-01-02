# NEW-07 发布门禁一键脚本（v0.7.12 更新）
# 用法：在任意位置运行  powershell -File "<项目根>\tools\smoke_release.ps1"
# 任一步失败即中止并返回非零退出码；全绿才可发布。
#
# v0.7.12 变更（FIX-R4-15）：
#   - Step 改为 try/catch + $LASTEXITCODE + $global:LASTEXITCODE 复位：旧版只查 $LASTEXITCODE，
#     PowerShell 函数里 throw 出来的错误（如 node 找不到）不会计入失败；
#   - 第 2 步改成显式文件列表（tests\*.test.mjs + js\core\core.test.mjs）：旧版只扫 tests\，
#     core.test.mjs 从来没被门禁跑过；
#   - 第 5 步：没有 .git 目录（解压包/拷贝分发）时跳过并明确提示，不再误报失败；
#   - 新增第 6 步：tests\run_llm_replay.py（录制 LLM 回复离线回放，不依赖模型在跑，≤5 秒）。
#
# v0.7.13 变更（第 4 轮）：
#   - 新增 R6 回放步（run_llm_replay_r6.py，FIX-R6-02 后校验 4 条）；
#   - 新增真机质量探针步（tools\quality_probe.py --assert，FEAT-R6-01）：
#     服务器未启动时退出码 2 → WARN 跳过，不阻塞离线 CI；不达标 → 失败。

# R8（v0.7.15）变更（WP7-A，§9.1-A）：
#   - 新增 -Quick 快速模式（日常开发自检）；不带参数 = 完整模式（发布必须用完整模式）；
#   - 快速模式跳过：git 工作区干净检查、LLM 回放三步、真机质量探针；
#   - 新增门禁步骤：内容真值审计（content_truth_audit.py，WP1）、
#     E2E 可见性/移动/键盘（e2e_r8.py，后端未启动时 exit 2 → WARN 跳过）。
# PS 5.1 坑：$ErrorActionPreference=Stop 时原生进程写 stderr 会变成终止性 NativeCommandError，
# 且 2>$null / *>$null 重定向拦不住（pytest 未装、后端测试写服务日志都会误杀整个门禁）。
# 改用 Continue + Step 内显式捕获异常与退出码。
param([switch]$Quick = $false)
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = Join-Path $root 'runtime\python\python.exe'
if (-not (Test-Path $py)) { throw "缺少 $py —— runtime\python 不存在" }
$env:PYTHONIOENCODING = 'utf-8'

$failed = @()
function Step($name, $script) {
    Write-Host "`n=== $name ===" -ForegroundColor Cyan
    $ok = $true
    $why = ''
    try {
        & $script
        if ($LASTEXITCODE -ne 0) { $ok = $false; $why = "exit $LASTEXITCODE" }
    } catch {
        $ok = $false
        $why = $_.Exception.Message
    }
    $global:LASTEXITCODE = 0
    if ($ok) {
        Write-Host "  ✓ $name 通过" -ForegroundColor Green
    } else {
        $script:failed += $name
        Write-Host "  !! $name 失败（$why）" -ForegroundColor Red
    }
}

# 1) 后端单测 + API 契约（pytest 可用则用，否则退回 unittest 逐文件跑）
Step '后端测试（pytest / unittest）' {
    $hasPytest = $false
    try {
        & $py -m pytest --version *> $null
        $hasPytest = ($LASTEXITCODE -eq 0)
    } catch { }
    if ($hasPytest) {
        & $py -m pytest tests -q -p no:cacheprovider
    } else {
        Get-ChildItem tests -Filter 'test_*.py' | ForEach-Object {
            Write-Host "-- $($_.Name)"
            & $py (Join-Path 'tests' $_.Name)
            if ($LASTEXITCODE -ne 0) { throw "$($_.Name) FAILED" }
        }
    }
}

# 2) 前端纯函数单测（node --test；显式列出 tests\*.test.mjs + js\core\core.test.mjs）
Step '前端单测（node --test）' {
    $nodeCmd = if (Get-Command node -ErrorAction SilentlyContinue) { 'node' }
               elseif (Test-Path (Join-Path $root 'tools\node-v22.14.0-win-x64\node.exe')) { Join-Path $root 'tools\node-v22.14.0-win-x64\node.exe' }
               else { throw '找不到 node（PATH 或 tools\node-* 均无）' }
    $files = @()
    $files += Get-ChildItem tests -Filter '*.test.mjs' -ErrorAction SilentlyContinue | Select-Object -ExpandProperty FullName
    $core = Join-Path $root 'js\core\core.test.mjs'
    if (Test-Path $core) { $files += $core }
    if (-not $files -or $files.Count -eq 0) { throw '没有任何 *.test.mjs 用例文件' }
    Write-Host ("  用例文件：" + (($files | ForEach-Object { Split-Path $_ -Leaf }) -join ', '))
    & $nodeCmd --test $files
}

# 3) 数据质量门禁（词库/课程数据/术语表）
Step '数据质量（validate_content.py）' {
    & $py tools\validate_content.py
}

# 4) 语法 golden 回归（纯函数，不依赖 LLM 在线）
Step '语法 golden（run_grammar_golden.py）' {
    & $py tests\run_grammar_golden.py
}

# 4.5) 内容真值审计（R8 WP1，§9.1-A：加入发布门禁）
Step '内容真值审计（content_truth_audit.py）' {
    & $py tools\content_truth_audit.py
}

# 4.7) 路由鉴权审计（R9 WP2，P0-2 防再漏：私有前缀 × 路由全集交叉核对）
Step '路由鉴权审计（api_auth_audit.py）' {
    & $py tools\api_auth_audit.py
}

# 4.8) 版本一致性（R10 WP5，§6.4：version.py / index.html chip / README 当前版本 单一来源核对）
Step '版本一致性（check_version_consistency.py）' {
    & $py tools\check_version_consistency.py
}

# 4.9) 发布声明审计（v0.7.20，审计 E1/E2/A8：README 更新条目 ↔ RELEASE_CLAIMS.md 台账逐条对应；
#      verified 条目证据文件存在且含测试名；pending 写明去向。退出码非 0 即失败）
Step '发布声明审计（claim_audit.py）' {
    & $py tools\claim_audit.py
}

# 4.6) E2E 可见性/移动/键盘（R8 WP7）：后端未启动（exit 2）→ WARN 跳过，不阻塞离线自检
Write-Host "`n=== E2E R8（e2e_r8.py） ===" -ForegroundColor Cyan
$e2eExit = 0
try {
    & $py tools\e2e_r8.py
    $e2eExit = $LASTEXITCODE
} catch {
    $e2eExit = 1
}
$global:LASTEXITCODE = 0
if ($e2eExit -eq 2) {
    Write-Host '  ⚠ 后端未启动或 Chrome 不可用——跳过 E2E（WARN，不计失败）。' -ForegroundColor Yellow
} elseif ($e2eExit -eq 0) {
    Write-Host '  ✓ E2E R8 通过' -ForegroundColor Green
} else {
    $failed += 'E2E R8'
    Write-Host "  !! E2E R8 失败（exit $e2eExit）" -ForegroundColor Red
}

# 5) 工作区必须干净（防止「改完没提交」；没有 .git 的分发副本自动跳过；快速模式跳过）
Step '工作区干净检查' {
    if ($Quick) { Write-Host '  快速模式——跳过。'; return }
    if (-not (Test-Path (Join-Path $root '.git'))) {
        Write-Host '  未检测到 .git 目录（解压包/拷贝分发场景）——跳过本步。'
        return
    }
    $st = git status --porcelain
    if ($LASTEXITCODE -ne 0) { throw 'git status 执行失败（git 不可用？）' }
    if ($st) {
        Write-Host $st
        throw 'working tree not clean — commit before release'
    }
    Write-Host 'working tree clean'
}

# 6) LLM 回放回归（录制回复 + monkeypatch，不依赖本地模型在跑；v0.7.12 新增；快速模式跳过）
Step 'LLM 回放（run_llm_replay.py）' {
    if ($Quick) { Write-Host '  快速模式——跳过。'; return }
    & $py tests\run_llm_replay.py
}

# 7) R5 回放（v0.7.12 新增）：纠错二段核验 / 查词退化 / 翻译闸门的 11 条录制回放
Step 'R5 回放（run_llm_replay_r5.py）' {
    if ($Quick) { Write-Host '  快速模式——跳过。'; return }
    & $py tests\run_llm_replay_r5.py
}

# 8) R6 回放（v0.7.13 新增，FIX-R6-02）：后校验拒错改 / verified 语义 / why 净化 4 条录制回放
Step 'R6 回放（run_llm_replay_r6.py）' {
    if ($Quick) { Write-Host '  快速模式——跳过。'; return }
    & $py tests\run_llm_replay_r6.py
}

# 9) 真机质量探针（FEAT-R6-01，v0.7.13 新增）：需要 llama-server 已加载 3B + 后端在跑。
#    未启动（退出码 2）→ 打印 WARN 跳过，不阻塞离线 CI；--assert 不达标（退出码 1）→ 失败。
#    快速模式跳过。
Write-Host "`n=== 真机质量探针（quality_probe.py --assert） ===" -ForegroundColor Cyan
if ($Quick) {
    Write-Host '  快速模式——跳过。' -ForegroundColor Yellow
} else {
$probeExit = 2
try {
    & $py tools\quality_probe.py --assert --limit 0
    $probeExit = $LASTEXITCODE
} catch {
    $probeExit = 1
}
$global:LASTEXITCODE = 0
if ($probeExit -eq 2) {
    Write-Host '  ⚠ 服务器未启动（8766/8080 不可达）——跳过质量探针（WARN，不计失败）。' -ForegroundColor Yellow
} elseif ($probeExit -eq 0) {
    Write-Host '  ✓ 真机质量探针 通过' -ForegroundColor Green
} else {
    $failed += '真机质量探针'
    Write-Host "  !! 真机质量探针 失败（exit $probeExit）" -ForegroundColor Red
}
}

Write-Host "`n================ 门禁结果 ================" -ForegroundColor $(if ($failed.Count) { 'Red' } else { 'Green' })
if ($failed.Count) {
    Write-Host "失败步骤：$($failed -join ', ')" -ForegroundColor Red
    exit 1
}
Write-Host '全部通过 ✓ 可以发布' -ForegroundColor Green
exit 0

# —— 浏览器冒烟（可选，装好 playwright 后启用）——
# & $py -m playwright install chromium
# & $py -m pytest tests\e2e -q
