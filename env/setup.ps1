# SpeakThread environment bootstrap (first entry point on a NEW machine).
# Idempotent: second run only does a fast check. Windows x64 only.
# NOTE: keep this file ASCII-only! PowerShell 5.1 mis-parses BOM-less UTF-8
# Chinese comments as broken syntax (verified 2026-12-30 in rehearsal).

$ErrorActionPreference = "Stop"
# PS 5.1: the progress bar makes Invoke-WebRequest several times slower on big
# downloads (measured 10.9 MB: 4.3 s with progress vs 2.0 s without); silence it.
$ProgressPreference = "SilentlyContinue"
$ProjectRoot = Split-Path $PSScriptRoot -Parent
$EnvDir = Join-Path $ProjectRoot "env"
$RuntimeDir = Join-Path $ProjectRoot "runtime"
$PythonDir = Join-Path $RuntimeDir "python"
$PythonExe = Join-Path $PythonDir "python.exe"
$EnvStateFile = Join-Path $RuntimeDir "env_state.json"
$ManifestFile = Join-Path $EnvDir "manifest.json"
$RequirementsFile = Join-Path $EnvDir "requirements.lock.txt"

# Load manifest
$manifest = Get-Content $ManifestFile | ConvertFrom-Json

# ---------- helpers ----------
function Write-Step { param($msg) Write-Host "[SETUP] $msg" -ForegroundColor Cyan }
function Write-Ok { param($msg) Write-Host "  [OK] $msg" -ForegroundColor Green }
function Write-Warn { param($msg) Write-Host "  [WARN] $msg" -ForegroundColor Yellow }
function Write-Fail { param($msg) Write-Host "  [FAIL] $msg" -ForegroundColor Red }

# FIX-R4-15 (v0.7.12): pip output is streamed live line by line and appended to
# runtime\pi_install.log. Before, `pip install ... 2>&1 | Out-String | Write-Host`
# printed NOTHING until pip finished (2GB of wheels looked like a frozen window).
# Under Windows PowerShell 5.1 stderr lines of a native command arrive as
# ErrorRecord objects when merged with 2>&1; EAP=Continue keeps them non-fatal and
# ToString() gives plain text (no red NativeCommandError blocks, no cmd quoting bugs).
$PipLogFile = Join-Path $RuntimeDir "pi_install.log"
function Invoke-NativeStream {
    param([string]$Exe, [string[]]$ExeArgs, [string]$LogFile, [string]$Label)
    if (-not (Test-Path $RuntimeDir)) { New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    Add-Content -LiteralPath $LogFile -Value ("==== " + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + "  " + $Label) -Encoding UTF8
    & $Exe @ExeArgs 2>&1 | ForEach-Object {
        # ErrorRecord.ToString() appends a "System.Management.Automation.RemoteException" tail
        # under PS 5.1; Exception.Message is the clean stderr line
        if ($_ -is [System.Management.Automation.ErrorRecord] -and $_.Exception -and $_.Exception.Message) { $_.Exception.Message }
        else { "$_" }
    } | Tee-Object -FilePath $LogFile -Append | ForEach-Object { Write-Host "    $_" }
    $code = $LASTEXITCODE
    $ErrorActionPreference = $prev
    return $code
}
function Invoke-PipStream {
    param([string[]]$PipArgs)
    return Invoke-NativeStream $PythonExe (@("-m", "pip") + $PipArgs) $PipLogFile ("pip " + ($PipArgs -join " "))
}

function Test-IsWinX64 {
    $isWin64 = [Environment]::Is64BitOperatingSystem
    $isProcess64 = [Environment]::Is64BitProcess
    if (-not $isWin64) {
        Write-Fail "Only Windows x64 is supported. Current OS: $([Environment]::OSVersion.VersionString)"
        exit 1
    }
    Write-Ok "Windows x64 detected"
}

# ---------- step 1: architecture ----------
Write-Step "Step 1/7: Check Windows architecture"
Test-IsWinX64

# ---------- step 2: python ----------
Write-Step "Step 2/7: Check Python 3.13"

if (Test-Path $PythonExe) {
    $ErrorActionPreference = "Continue"
    $pyVersion = & $PythonExe --version 2>$null
    $ErrorActionPreference = "Stop"
    Write-Ok "Python exists: $pyVersion"
    $expectedVersion = $manifest.python.version
    if ($pyVersion -notlike "*$expectedVersion*") {
        Write-Warn "Python version mismatch (expected $expectedVersion, got $pyVersion)"
    }
} else {
    Write-Warn "Python not found, downloading..."
    # runtime/ may not exist on a fresh machine; create it (zip goes there)
    if (-not (Test-Path $RuntimeDir)) { New-Item -ItemType Directory -Path $RuntimeDir -Force | Out-Null }
    $urlsToTry = @($manifest.python.url_huawei, $manifest.python.url_official)
    $downloaded = $false

    foreach ($url in $urlsToTry) {
        Write-Step "  Trying: $url"
        try {
            $zipPath = Join-Path $RuntimeDir "python-embed.zip"
            # Invoke-WebRequest verified working; System.Net.WebClient fails
            # on this machine with "exception during WebClient request".
            Invoke-WebRequest -UseBasicParsing -TimeoutSec 120 -Uri $url -OutFile $zipPath
            $downloaded = $true
            Write-Ok "Downloaded from $url ($([int]((Get-Item $zipPath).Length / 1MB)) MB)"
            break
        } catch {
            Write-Warn "  Failed: $($_.Exception.Message)"
        }
    }

    if (-not $downloaded) {
        Write-Fail "Could not download Python embeddable package"
        exit 1
    }

    # Extract
    Write-Step "  Extracting..."
    Expand-Archive -Path $zipPath -DestinationPath $PythonDir -Force
    Remove-Item $zipPath -Force
    Write-Ok "Python extracted to $PythonDir"

    # Bootstrap pip (embeddable zip needs get-pip.py)
    # FIX-R4-15 (v0.7.12): try mirrors in order, 30 s timeout each; if all fail print
    # step-by-step manual guidance (EN) instead of a cryptic "deps failed" error later.
    # FIX (zero-start, 2027-01-01): a mirror can serve an OLD get-pip.py that downloads
    # fine but crashes on Python 3.13 (verified: aliyun copy fails with
    # "ModuleNotFoundError: No module named 'distutils'"). Each URL is therefore
    # downloaded AND executed; the first one that really installs pip wins, a failed
    # run falls through to the next mirror.
    Write-Step "  Installing pip..."
    $getPipUrls = @()
    if ($manifest.python.get_pip_urls) { $getPipUrls = @($manifest.python.get_pip_urls) }
    if ($getPipUrls.Count -eq 0) { $getPipUrls = @("https://bootstrap.pypa.io/get-pip.py") }
    $getPipPath = Join-Path $RuntimeDir "get-pip.py"
    $gotGetPip = $false
    $pipReady = $false
    foreach ($gurl in $getPipUrls) {
        Write-Host "    trying: $gurl"
        try {
            if (Test-Path $getPipPath) { Remove-Item $getPipPath -Force -ErrorAction SilentlyContinue }
            Invoke-WebRequest -UseBasicParsing -TimeoutSec 30 -Uri $gurl -OutFile $getPipPath
        } catch {
            Write-Warn "    download failed: $($_.Exception.Message)"
            continue
        }
        if (-not ((Test-Path $getPipPath) -and ((Get-Item $getPipPath).Length -gt 1000))) {
            Write-Warn "    downloaded file looks empty/too small, trying next mirror"
            continue
        }
        $gotGetPip = $true
        $gpExit = Invoke-NativeStream $PythonExe @($getPipPath, "-i", $manifest.pip_mirror, "--no-warn-script-location") $PipLogFile "get-pip.py"
        if ($gpExit -eq 0) { $pipReady = $true; break }
        Write-Warn "    get-pip.py from this mirror failed (exit $gpExit), trying next mirror"
    }
    if ($pipReady) {
        Remove-Item $getPipPath -Force -ErrorAction SilentlyContinue
        Write-Ok "pip installed"
    } elseif (-not $gotGetPip) {
        Write-Warn "  Could not download get-pip.py from any mirror."
        Write-Warn "  Manual steps:"
        Write-Warn "    1) download get-pip.py in a browser: https://bootstrap.pypa.io/get-pip.py"
        Write-Warn "    2) save it as: $getPipPath"
        Write-Warn "    3) run: `"$PythonExe`" `"$getPipPath`" -i $($manifest.pip_mirror) --no-warn-script-location"
        Write-Warn "    4) run env\setup.ps1 again (or double-click start.bat)"
        Write-Warn "  Continuing; dependency install below will fail without pip."
    } else {
        Write-Warn "  get-pip.py downloaded but pip bootstrap failed on every mirror."
        Write-Warn "  Continuing anyway; if deps fail, run get-pip.py manually"
    }
}

# Enable "import site" in python3XX._pth (fresh embeddable has it commented):
# without it Lib\site-packages is NOT on sys.path and pip-installed
# packages cannot be imported. start.bat does the same fix; this makes
# setup.ps1 self-sufficient.
# NOTE: python313._pth's extension is "._pth", so -Filter "*.pth" does NOT
# match it (verified 2026-12-30). Match by name instead.
$pthFile = Get-ChildItem $PythonDir -File | Where-Object { $_.Name -like '*._pth' } | Select-Object -First 1
if ($pthFile) {
    (Get-Content $pthFile.FullName) -replace '^#import site', 'import site' | Set-Content $pthFile.FullName -Encoding ascii
    Write-Ok "._pth site import enabled"
}

# ---------- step 3: dependencies ----------
Write-Step "Step 3/7: Check dependencies"

# Probe core packages via env/probe_pkgs.py (one python process; it swallows
# Tracebacks internally, avoiding the PS 5.1 "native command stderr becomes
# an error record" trap). stdout = JSON list of missing packages.
$ErrorActionPreference = "Continue"
$probeOut = & $PythonExe (Join-Path $EnvDir "probe_pkgs.py") 2>$null
$ErrorActionPreference = "Stop"
$missingPackages = @()
if ($LASTEXITCODE -ne 0 -or -not $probeOut) {
    Write-Warn "Probe failed (exit $LASTEXITCODE); assuming ALL packages missing"
    $missingPackages = @("faster_whisper", "piper_tts", "numpy", "onnxruntime", "av", "huggingface_hub")
} else {
    # NOTE: ConvertFrom-Json '[]' must be ASSIGNED first, then wrapped with
    # @(); wrapping the pipeline result directly yields one bogus
    # "System.Object[]" element (verified 2026-12-30).
    $parsed = ConvertFrom-Json $probeOut
    $missingPackages = @($parsed)
}

if ($missingPackages.Count -eq 0) {
    Write-Ok "All core packages installed"
} else {
    Write-Warn "Missing packages: $($missingPackages -join ', ')"
    Write-Step "  Installing from requirements.lock.txt (mirror: $($manifest.pip_mirror))..."
    Write-Host "  (live output below; full log: $PipLogFile)"
    # FIX-R4-15: stream pip output live (see Invoke-PipStream) instead of buffering via Out-String
    $pipExit = Invoke-PipStream @("install", "-r", $RequirementsFile, "-i", $manifest.pip_mirror, "--no-warn-script-location", "--disable-pip-version-check")
    if ($pipExit -ne 0) {
        Write-Fail "pip install failed (exit $pipExit)."
        Write-Fail "Tips: 1) check network / try another mirror in env\manifest.json (pip_mirror)"
        Write-Fail "      2) full log: $PipLogFile"
        Write-Fail "      3) fix the cause and run env\setup.ps1 again (already-downloaded wheels are cached)."
        exit 1
    }
    Write-Ok "Dependencies installed"
}

# ---------- step 4: CUDA ----------
Write-Step "Step 4/7: Check CUDA"

# Per-machine adaptation (2026-12-31): CUDA wheels are installed ONLY for
# NVIDIA GPUs with compute_cap >= 5.0 (Maxwell+); the cu12 wheels dropped
# support for older archs. compute_cap is queried explicitly (older drivers
# do not expose it in the name field); if unresolvable we still install
# (vast majority of cards are modern). Wheel versions are pinned in
# env\requirements.cuda.lock.txt (no longer in the base requirements lock,
# so GPU-less machines never download ~2GB of useless wheels).
# NOTE (PS 5.1 trap): "2>$null" on a native command that writes BOTH stdout
# and stderr swallows stdout too; use "2>&1 | Out-String" instead.
$hasNvidia = $false
$minCap = $null
$nvidiaSmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($nvidiaSmi) {
    $hasNvidia = $true
    $ErrorActionPreference = "Continue"
    $gpuInfo = & nvidia-smi "--query-gpu=name,compute_cap,memory.total" "--format=csv,noheader" 2>&1 | Out-String
    $ErrorActionPreference = "Stop"
    Write-Ok "NVIDIA GPU detected: $($gpuInfo.Trim())"
    $caps = @()
    foreach ($line in ($gpuInfo -split "`r?`n")) {
        if (-not $line.Trim()) { continue }
        $parts = $line.Split(",")
        if ($parts.Count -ge 2) {
            $cap = $parts[1].Trim()
            if ($cap -match '^[0-9]+\.[0-9]+$') { $caps += [double]$cap }
        }
    }
    if ($caps.Count -gt 0) {
        $minCap = $caps[0]
        foreach ($c in $caps) { if ($c -lt $minCap) { $minCap = $c } }
        Write-Ok "Minimum compute_cap across GPUs: $minCap"
    } else {
        Write-Warn "compute_cap unresolvable from nvidia-smi output; assuming modern GPU"
    }
} else {
    Write-Warn "No NVIDIA GPU detected (nvidia-smi not found), will use CPU"
}

$wheelTooOld = ($hasNvidia -and ($null -ne $minCap) -and ($minCap -lt 5.0))
$nvidiaDir = Join-Path $PythonDir "Lib\site-packages\nvidia"
if ($hasNvidia -and -not $wheelTooOld -and -not (Test-Path $nvidiaDir)) {
    Write-Step "  Installing nvidia CUDA wheels (pinned versions)..."
    $cudaLockFile = Join-Path $EnvDir "requirements.cuda.lock.txt"
    if (Test-Path $cudaLockFile) {
        # FIX-R4-15: stream live + log (CUDA wheels are ~2GB; Out-String made the window look frozen)
        Write-Host "  (live output below; full log: $PipLogFile)"
        $nvExit = Invoke-PipStream @("install", "-r", $cudaLockFile, "-i", $manifest.pip_mirror, "--no-warn-script-location", "--disable-pip-version-check")
        if ($nvExit -ne 0) {
            Write-Warn "Failed to install nvidia wheels (exit $nvExit), STT will fallback to CPU (see $PipLogFile)"
        } else {
            Write-Ok "NVIDIA CUDA wheels installed"
        }
    } else {
        Write-Warn "env\requirements.cuda.lock.txt not found; skipping CUDA wheels"
    }
} elseif ($hasNvidia -and $wheelTooOld) {
    Write-Warn "GPU compute_cap < 5.0 (min $minCap): cu12 wheels unsupported; skipping install, STT will run on CPU"
} elseif ($hasNvidia) {
    Write-Ok "NVIDIA CUDA wheels already installed"
}

# ---------- step 5: model files ----------
Write-Step "Step 5/7: Check model files"

# LLM model: detect only, never auto-download (2GB; user downloads in-app)
$llmDir = Join-Path $ProjectRoot $manifest.models.llm.dir
$llmFiles = $manifest.models.llm.files
$llmMissing = @()
foreach ($file in $llmFiles) {
    $filePath = Join-Path $llmDir $file
    if (-not (Test-Path $filePath)) {
        $llmMissing += $file
    }
}

if ($llmMissing.Count -eq 0) {
    Write-Ok "LLM model files present"
} else {
    Write-Warn "LLM model missing: $($llmMissing -join ', ')"
    Write-Warn "Download via in-app model library (not auto-downloaded by setup.ps1)"
}

# STT models: small, may auto-download on first use via hf-mirror
$sttDir = Join-Path $ProjectRoot $manifest.models.stt.dir
$sttModels = $manifest.models.stt.models
$sttMissing = @()
foreach ($model in $sttModels) {
    $modelDir = Join-Path $sttDir $model
    if (-not (Test-Path (Join-Path $modelDir "config.json"))) {
        $sttMissing += $model
    }
}

if ($sttMissing.Count -eq 0) {
    Write-Ok "STT model files present"
} else {
    Write-Warn "STT model missing: $($sttMissing -join ', ')"
    Write-Warn "NOT auto-downloaded by setup (v0.7.12): open the app -> Settings -> Models -> download Whisper Small (~480MB)"
    Write-Warn "Until then the microphone hint shows how to get it; voice input stays disabled."
}

# TTS voices: detect only, user downloads in-app
$ttsDir = Join-Path $ProjectRoot $manifest.models.tts.dir
$ttsVoices = $manifest.models.tts.voices
$ttsMissing = @()
foreach ($voice in $ttsVoices) {
    $voiceFile = Join-Path $ttsDir "$voice.onnx"
    if (-not (Test-Path $voiceFile)) {
        $ttsMissing += $voice
    }
}

if ($ttsMissing.Count -eq 0) {
    Write-Ok "TTS voice files present"
} else {
    Write-Warn "TTS voices missing: $($ttsMissing -join ', ')"
    Write-Warn "Download via in-app model library"
}

# ---------- step 6: llama.cpp ----------
Write-Step "Step 6/7: Check llama.cpp (llama-server.exe)"

# FIX (2026-12-31): previously NOTHING downloaded llama-server.exe, yet
# model_launcher.py / runtime_manager.py errors told users to "run
# env\setup.ps1" to install llama.cpp -- which it did not. Now
# env\setup_llamacpp.ps1 downloads release b8832 automatically (idempotent:
# existing llama.cpp\cpu|cuda\llama-server.exe is a fast no-op). Failure is
# a warning only: chat falls back to demo mode, setup continues.
$llamacppScript = Join-Path $EnvDir "setup_llamacpp.ps1"
$llamaInstalled = $false
$llamaError = ""
if (Test-Path $llamacppScript) {
    # FIX-R4-15: stream child output live + log to runtime\llamacpp_install.log (was Out-String = silent until the end)
    $llamacppLog = Join-Path $RuntimeDir "llamacpp_install.log"
    $lpExit = Invoke-NativeStream "powershell" @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $llamacppScript, "-ProjectRoot", $ProjectRoot) $llamacppLog "setup_llamacpp.ps1"
    if ($lpExit -eq 0) { $llamaInstalled = $true; Write-Ok "llama.cpp ready" }
    else {
        $llamaError = "setup_llamacpp.ps1 exit $lpExit (all mirrors failed or download error)"
        Write-Warn "llama.cpp install failed (exit $lpExit); chat will run in demo mode until llama.cpp\<variant>\llama-server.exe exists"
    }
} else {
    $llamaError = "env\setup_llamacpp.ps1 not found"
    Write-Warn "env\setup_llamacpp.ps1 not found; skipping llama.cpp install"
}
# Double check: installed flag must match a real executable on disk
if ($llamaInstalled -and -not ((Test-Path (Join-Path $ProjectRoot "llama.cpp\cuda\llama-server.exe")) -or (Test-Path (Join-Path $ProjectRoot "llama.cpp\cpu\llama-server.exe")))) {
    $llamaInstalled = $false
    $llamaError = "llama-server.exe missing after install"
}

# ---------- step 7: write env state ----------
Write-Step "Step 7/7: Write environment state"

# $pyVersion may be unset if we came through the fresh-install branch
$ErrorActionPreference = "Continue"
$pyVersion = & $PythonExe --version 2>$null
$ErrorActionPreference = "Stop"

# Variant must reflect what setup_llamacpp.ps1 ACTUALLY installed (it picks
# cuda-13.1 for compute_cap >= 7.5, cuda-12.4 for [5.0, 7.5), cpu otherwise)
# -- not a guess from $hasNvidia + wheel dir. Check the real executables.
$llamaVariant = $null
if (Test-Path (Join-Path $ProjectRoot "llama.cpp\cuda\llama-server.exe")) { $llamaVariant = "cuda" }
elseif (Test-Path (Join-Path $ProjectRoot "llama.cpp\cpu\llama-server.exe")) { $llamaVariant = "cpu" }

$envState = @{
    timestamp          = (Get-Date -Format "yyyy-MM-dd HH:mm:ss")
    platform           = "win-x64"
    python_version     = "$pyVersion"
    python_path        = $PythonExe
    has_nvidia_gpu     = $hasNvidia
    cuda_ready         = ($hasNvidia -and (Test-Path $nvidiaDir))
    llama_cpp_variant  = $llamaVariant
    llama_cpp_installed = $llamaInstalled
    missing_llm_models = $llmMissing
    missing_stt_models = $sttMissing
    missing_tts_voices = $ttsMissing
    llama_cpp_install_error = $llamaError
}

# Write UTF-8 WITHOUT BOM (PS 5.1 Set-Content -Encoding UTF8 writes a BOM, which
# breaks Python json.load). Use .NET WriteAllText with a no-BOM UTF8 encoding.
$json = $envState | ConvertTo-Json -Depth 3
[System.IO.File]::WriteAllText($EnvStateFile, $json, (New-Object System.Text.UTF8Encoding($false)))
Write-Ok "Environment state written to $EnvStateFile"

# ---------- done ----------
Write-Host ""
if ($llamaInstalled) {
    Write-Host "========================================" -ForegroundColor Green
    Write-Host "  Environment setup complete!" -ForegroundColor Green
    Write-Host "========================================" -ForegroundColor Green
    Write-Host ""
    Write-Host "Next step: run .\start.bat to launch SpeakThread" -ForegroundColor Cyan
    exit 0
} else {
    Write-Host "========================================" -ForegroundColor Red
    Write-Fail "Setup finished with a problem: llama.cpp (llama-server.exe) was NOT installed."
    Write-Fail "Chat will run in DEMO MODE. See the messages above for the manual fix, then re-run env\setup.ps1."
    exit 1
}