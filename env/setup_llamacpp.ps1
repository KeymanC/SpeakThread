# SpeakThread: auto-download llama.cpp Windows binaries (llama-server.exe).
# Called by env/setup.ps1 (step 6/7). Idempotent per-variant: if the target
# variant already has llama-server.exe, this is a fast no-op for it (unless -Force).
# NOTE: keep this file ASCII-only! PowerShell 5.1 mis-parses BOM-less UTF-8
# Chinese comments as broken syntax (same constraint as setup.ps1).
#
# Source: GitHub release b8832 (https://github.com/ggml-org/llama.cpp).
# Per-GPU CUDA selection (verified against the release asset list, 2026-12-31):
#   - CUDA 13.1 package kernels: compute capability >= 7.5 (Volta+)
#   - CUDA 12.4 package kernels: compute capability >= 5.0 (Maxwell+)
#   - nvidia-smi "compute_cap" is queried explicitly because older drivers
#     (< 470) do not support it in the name field; then derived from the
#     GPU name as a fallback.
#   - No NVIDIA GPU / compute_cap unresolvable -> CPU build (15 MB).
# Extracted into <ProjectRoot>\llama.cpp\<variant> where variant is
# "cuda" (any CUDA flavour; runtime_manager picks cuda over cpu automatically)
# or "cpu" (matches tools/model_launcher.py and backend/runtime_manager.py).
#
# Test hooks (set env vars before invoking; used by sandbox tests only):
#   $env:LLAMACPP_FORCE_ASSET   - exact asset name to download
#   $env:LLAMACPP_FORCE_DIR     - install target dir name (e.g. "cuda", "cpu")
#   $env:LLAMACPP_FORCE_MIN_CAP - pretend a single GPU with this compute_cap
#                                 (skips nvidia-smi detection)
#   $env:LLAMACPP_DRY_RUN       - print the chosen asset/variant, then exit
#                                 before downloading (branch-testing hook)

param(
    [string]$ProjectRoot = "",
    [string]$MirrorPrefix = "",
    [switch]$Force,
    [bool]$AllowCpuFallback = $true
)

$ErrorActionPreference = "Stop"
# PS 5.1: the progress bar makes Invoke-WebRequest several times slower on the
# ~150 MB llama.cpp zip; silence it so the download runs at full speed.
$ProgressPreference = "SilentlyContinue"
if (-not $ProjectRoot) { $ProjectRoot = Split-Path $PSScriptRoot -Parent }

$LlamaDir   = Join-Path $ProjectRoot "llama.cpp"
$RuntimeDir = Join-Path $ProjectRoot "runtime"
$Tag        = "b8832"
$Repo       = "ggml-org/llama.cpp"
$Zip131     = "llama-$Tag-bin-win-cuda-13.1-x64.zip"
$Zip124     = "llama-$Tag-bin-win-cuda-12.4-x64.zip"
$ZipCpu     = "llama-$Tag-bin-win-cpu-x64.zip"

# Download URL prefix, optional GitHub proxy (leave "" for direct).
# FIX-R3-04: -MirrorPrefix param or $env:LLAMACPP_MIRRORS (";"-separated) are
# tried first; built-in mirrors + direct GitHub are always appended as fallback.
if (-not $MirrorPrefix -and $env:LLAMACPP_MIRRORS) { $MirrorPrefix = "" }

function Get-MirrorCandidates {
    $cands = @()
    if ($MirrorPrefix) { $cands += $MirrorPrefix }
    if ($env:LLAMACPP_MIRRORS) {
        $cands += ($env:LLAMACPP_MIRRORS -split ';' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    }
    $cands += @("https://ghfast.top/", "https://gh-proxy.com/", "https://ghproxy.net/", "")
    return @($cands | Select-Object -Unique)
}

function Download-Asset {
    param([string]$assetName, [string]$outFile)
    $base = "https://github.com/$Repo/releases/download/$Tag/$assetName"
    $errors = @()
    # curl.exe ships with Windows 10 1803+ / Windows 11 (System32\curl.exe).
    # Why prefer it over Invoke-WebRequest on PS 5.1 (measured 2027-01-01 on the
    # ~147 MB cuda zip): IWR crawls (57 KB/s, buffers the whole body) while curl
    # streams to disk at 0.75-27 MB/s, and curl has a stall guard: if speed stays
    # below --speed-limit for --speed-time seconds it aborts (exit 28) and the
    # loop moves on to the next mirror instead of hanging on a flaky proxy.
    $hasCurl = [bool](Get-Command curl.exe -ErrorAction SilentlyContinue)
    foreach ($p in (Get-MirrorCandidates)) {
        $u = if ($p) { "$p$base" } else { $base }
        Write-Step "Downloading: $u"
        try {
            if (Test-Path $outFile) { Remove-Item $outFile -Force -ErrorAction SilentlyContinue }
            if ($hasCurl) {
                $prevEap = $ErrorActionPreference
                $ErrorActionPreference = "Continue"
                # --connect-timeout 20 : TCP + TLS handshake
                # --max-time 600       : hard cap per mirror (a "black hole" proxy that
                #                        accepts the connection but never answers)
                # --speed-limit/-time  : abort when the body trickles below 20 KB/s for 45 s
                # (stderr is discarded on purpose: PS 5.1 wraps native stderr into a
                #  localized ErrorRecord that garbles redirected log files)
                & curl.exe -L --fail --silent --show-error --connect-timeout 20 --max-time 600 --speed-limit 20000 --speed-time 45 -o $outFile $u 2>$null
                $curlExit = $LASTEXITCODE
                $ErrorActionPreference = $prevEap
                if ($curlExit -ne 0) {
                    $errors += "$u  -> curl exit $curlExit"
                    Write-Warn "  download failed (curl exit $curlExit) - trying next source"
                    continue
                }
            } else {
                Invoke-WebRequest -UseBasicParsing -TimeoutSec 900 -Uri $u -OutFile $outFile
            }
            if ((Test-Path $outFile) -and ((Get-Item $outFile).Length -gt 1MB)) {
                $via = if ($p) { $p } else { "direct github" }
                Write-Ok "Downloaded $assetName ($([int]((Get-Item $outFile).Length / 1MB)) MB) via $via"
                return $true
            }
            $errors += "$u  -> downloaded file too small (probably an error page)"
        } catch {
            $errors += "$u  -> $($_.Exception.Message)"
        }
    }
    Write-Warn "All download sources failed for $assetName :"
    foreach ($e in $errors) { Write-Warn "  - $e" }
    return $false
}

function Write-Step { param($msg) Write-Host "[llamacpp] $msg" -ForegroundColor Cyan }
function Write-Ok   { param($msg) Write-Host "  [OK] $msg" -ForegroundColor Green }
function Write-Warn { param($msg) Write-Host "  [WARN] $msg" -ForegroundColor Yellow }
function Write-Fail { param($msg) Write-Host "  [FAIL] $msg" -ForegroundColor Red; exit 1 }

# ---------- detect GPUs (one nvidia-smi call, per-GPU rows) ----------
# NOTE: capture via Out-String; "2>$null" on a native command that writes
# both streams would swallow stdout on PS 5.1 (verified 2026-12-31).
$gpus = @()
$nvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($nvidiaSmi) {
    $ErrorActionPreference = "Continue"
    $raw = & nvidia-smi "--query-gpu=name,compute_cap,memory.total" "--format=csv,noheader" 2>&1 | Out-String
    $ErrorActionPreference = "Stop"
    if ($LASTEXITCODE -eq 0) {
        foreach ($line in ($raw -split "`r?`n")) {
            if ($line.Trim()) { $gpus += $line }
        }
    }
}

if ($gpus.Count -eq 0) {
    Write-Warn "No NVIDIA GPU detected (or nvidia-smi unavailable); using CPU build"
} else {
    foreach ($line in $gpus) { Write-Ok "NVIDIA GPU: $line" }
}

# ---------- pick asset + variant ----------
# compute_cap resolution: trusted field first, then GPU-name heuristics,
# then per-card fallback to CPU. All cards >= 7.5 -> 13.1; any card in
# [5.0, 7.5) -> 12.4; mixed -> 12.4 (broadest coverage).
function Get-ComputeCap { param($line)
    $parts = $line.Split(",")
    if ($parts.Count -lt 3) { return $null }
    $cap = $parts[1].Trim()
    if ($cap -match '^[0-9]+\.[0-9]+$') { return [double]$cap }
    # Older drivers: no compute_cap column (value is "N/A" or shifted).
    # Heuristic from GPU name family:
    $name = $parts[0].Trim()
    # Blackwell (RTX 50xx): 12.0 ; Ada (RTX 40xx/4xxx): 8.9 ; Ampere (RTX 30xx/A/Tesla A): 8.x
    if ($name -match '(?i)RTX\s*5\d{3}|GeForce\s*5\d{3}|B[12]\d\dG?|GB\d\d') { return 12.0 }
    if ($name -match '(?i)RTX\s*4\d{3}|GeForce\s*4\d{3}|L4\b|L40|A10G') { return 8.9 }
    if ($name -match '(?i)RTX\s*3\d{3}|GeForce\s*3\d{3}|A100|A\d\dG?|Tesla\s*A\d\d') { return 8.0 }
    if ($name -match '(?i)V100|Tesla\s*V\d\d') { return 7.0 }
    return $null
}

$caps = @()
if ($env:LLAMACPP_FORCE_MIN_CAP) {
    # Sandbox hook: pretend a single GPU with this compute_cap value.
    $caps += [double]$env:LLAMACPP_FORCE_MIN_CAP
} else {
    foreach ($line in $gpus) {
        $c = Get-ComputeCap $line
        if ($null -ne $c) { $caps += $c }
    }
}

$asset  = $null
$variant = $null
$why    = ""

if ($env:LLAMACPP_FORCE_ASSET) {
    $asset = $env:LLAMACPP_FORCE_ASSET
    $variant = if ($env:LLAMACPP_FORCE_DIR) { $env:LLAMACPP_FORCE_DIR } else { "cuda" }
    $why = "forced via LLAMACPP_FORCE_ASSET"
} elseif ($caps.Count -eq 0) {
    if ($gpus.Count -eq 0) {
        $asset = $ZipCpu; $variant = "cpu"; $why = "no NVIDIA GPU"
    } else {
        Write-Warn "compute_cap could not be resolved for $($gpus.Count) GPU(s); using CPU build (safe default)"
        $asset = $ZipCpu; $variant = "cpu"; $why = "compute_cap unresolved"
    }
} else {
    # CUDA 13.1 needs every card >= 7.5; else 12.4 (cards >= 5.0)
    # (Math.Min has no single-arg overload in PS 5.1 - reduce manually)
    $min = $caps[0]
    foreach ($c in $caps) { if ($c -lt $min) { $min = $c } }
    if ($min -ge 7.5) {
        $asset = $Zip131; $variant = "cuda"; $why = "all GPUs compute_cap >= 7.5 (min $min)"
    } elseif ($min -ge 5.0) {
        $asset = $Zip124; $variant = "cuda"; $why = "some GPU compute_cap < 7.5 (min $min); using CUDA 12.4"
    } else {
        Write-Warn "GPU compute_cap < 5.0 unsupported by these packages (min $min); using CPU build"
        $asset = $ZipCpu; $variant = "cpu"; $why = "compute_cap < 5.0"
    }
}
Write-Step "Chosen: $asset -> llama.cpp\$variant  ($why)"

# Sandbox hook: report the decision and stop before any download.
if ($env:LLAMACPP_DRY_RUN) {
    Write-Step "DRY-RUN: exiting before download (LLAMACPP_DRY_RUN set)"
    exit 0
}
$targetDir = Join-Path $LlamaDir $variant

# ---------- idempotency check (per-variant) ----------
$serverExe = Join-Path $targetDir "llama-server.exe"
if ((Test-Path $serverExe) -and -not $Force) {
    Write-Step "llama.cpp/$variant already installed - nothing to do"
    Write-Ok $serverExe
    exit 0
}

if (-not (Test-Path $RuntimeDir)) { New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null }

# ---------- download (mirror candidates -> direct GitHub, FIX-R3-04) ----------
# NOTE: Expand-Archive only accepts a ".zip" extension (verified
# 2026-12-31), so keep the asset's own name as the temp file.
$tmpZip = Join-Path $RuntimeDir $asset
$ok = Download-Asset -assetName $asset -outFile $tmpZip
if ((-not $ok) -and $variant -ne "cpu" -and $AllowCpuFallback) {
    Write-Warn "CUDA package unavailable on every source; falling back to the CPU build (~20 MB)..."
    $asset = $ZipCpu
    $variant = "cpu"
    $targetDir = Join-Path $LlamaDir $variant
    $serverExe = Join-Path $targetDir "llama-server.exe"
    if ((Test-Path $serverExe) -and -not $Force) {
        Write-Step "llama.cpp/cpu already installed - nothing to do"
        Write-Ok $serverExe
        exit 0
    }
    $tmpZip = Join-Path $RuntimeDir $asset
    $ok = Download-Asset -assetName $asset -outFile $tmpZip
}
if (-not $ok) {
    Write-Warn "llama.cpp was NOT installed (Chat will run in DEMO MODE). Manual fix:"
    Write-Warn "  1) Download: https://github.com/$Repo/releases/download/$Tag/$asset"
    Write-Warn "  2) Unzip and copy llama-server.exe (+ *.dll) to: $(Join-Path $ProjectRoot 'llama.cpp\cuda')"
    Write-Warn "  3) Re-run: env\setup.ps1"
    exit 1
}
Write-Ok "Downloaded $asset ($([int]((Get-Item $tmpZip).Length / 1MB)) MB)"

# ---------- extract and place ----------
# Release zip layout: one top folder (e.g. llama-b8832-bin-win-cuda-13.1-x64\)
# containing llama-server.exe + ggml-*.dll. We locate the folder that holds
# llama-server.exe and mirror it into <ProjectRoot>\llama.cpp\<variant>.
Write-Step "Extracting..."
$extractDir = Join-Path $RuntimeDir "llamacpp_extract"
if (Test-Path $extractDir) { Remove-Item $extractDir -Recurse -Force }
New-Item -ItemType Directory -Path $extractDir | Out-Null
Expand-Archive -Path $tmpZip -DestinationPath $extractDir -Force
Remove-Item $tmpZip -Force

$serverInZip = Get-ChildItem $extractDir -Recurse -Filter "llama-server.exe" | Select-Object -First 1
if (-not $serverInZip) { Write-Fail "llama-server.exe not found inside the archive" }
$srcDir = $serverInZip.Directory.FullName

if (Test-Path $targetDir) { Remove-Item $targetDir -Recurse -Force }
New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
Copy-Item "$srcDir\*" $targetDir -Recurse -Force
Remove-Item $extractDir -Recurse -Force

# ---------- verify ----------
if (-not (Test-Path $serverExe)) { Write-Fail "copy failed: $serverExe missing" }
# NOTE: PS 5.1 quirk (verified 2026-12-31): for a native command that writes
# to BOTH stdout and stderr, "2>$null" swallows the stdout too (LEN=0).
# Use 2>&1 and just regex the version line out of the combined output.
$ErrorActionPreference = "Continue"
$verOut = & $serverExe --version 2>&1 | Out-String
$ErrorActionPreference = "Stop"
if ($verOut -match "version:\s*(\d+)") {
    Write-Ok "llama.cpp installed: $variant, $($Matches[0]) -> $targetDir"
} else {
    Write-Ok "llama.cpp installed: $variant -> $targetDir (version probe inconclusive)"
}
exit 0