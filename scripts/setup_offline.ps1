# LocalDive Offline Setup & Integrity Verification Script (Windows PowerShell)
# Zero network downloads: inspects local runtimes, detects RAM/VRAM, recommends tier,
# and verifies offline model files against models\MANIFEST.sha256.json using Get-FileHash.

[CmdletBinding()]
param(
    [ValidateSet("auto", "eco-cpu", "balanced-8gb", "pro-16gb")]
    [string]$Tier = "auto",
    [string]$ModelsDir = "",
    [string]$ManifestPath = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Resolve-Path (Join-Path $ScriptDir "..")
if ([string]::IsNullOrWhiteSpace($ModelsDir)) {
    $ModelsDir = Join-Path $RepoRoot "models"
}
if ([string]::IsNullOrWhiteSpace($ManifestPath)) {
    $ManifestPath = Join-Path $RepoRoot "models\MANIFEST.sha256.json"
}

Write-Host "=== LocalDive Offline Setup (Air-Gapped) ==="
Write-Host "Repo root  : $RepoRoot"
Write-Host "Models dir : $ModelsDir"
Write-Host "Manifest   : $ManifestPath"
Write-Host ""

# 1. Check local-only inference binaries (no installs or network calls)
Write-Host "[1/4] Checking local inference runtimes..."
function Test-LocalBinary {
    param([string]$Label, [string[]]$Candidates)
    foreach ($name in $Candidates) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($null -ne $cmd) {
            Write-Host ("  [OK]      {0,-14} -> {1}" -f $Label, $cmd.Source)
            return
        }
    }
    Write-Host ("  [MISSING] {0,-14} (bring local binary offline; not found on PATH)" -f $Label)
}

Test-LocalBinary -Label "ollama" -Candidates @("ollama.exe", "ollama")
Test-LocalBinary -Label "llama.cpp" -Candidates @("llama-server.exe", "llama-cli.exe", "llama-server")
Test-LocalBinary -Label "whisper.cpp" -Candidates @("whisper-server.exe", "whisper-cli.exe", "main.exe")
Test-LocalBinary -Label "piper" -Candidates @("piper.exe", "piper")
Test-LocalBinary -Label "espeak-ng" -Candidates @("espeak-ng.exe", "espeak-ng")

# 2. Detect RAM and GPU VRAM locally
Write-Host ""
Write-Host "[2/4] Detecting local hardware profile..."
$RamGb = 0
$VramGb = 0

try {
    $cs = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop
    $RamGb = [math]::Floor($cs.TotalPhysicalMemory / 1GB)
} catch {
    $RamGb = 0
}

try {
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        $vramMbRaw = & nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1
        if ($vramMbRaw -match '^\s*(\d+)\s*$') {
            $VramGb = [math]::Floor([int]$Matches[1] / 1024)
        }
    } else {
        $gpus = Get-CimInstance -ClassName Win32_VideoController -ErrorAction SilentlyContinue
        foreach ($gpu in $gpus) {
            if ($gpu.AdapterRAM -gt 0) {
                $gb = [math]::Floor($gpu.AdapterRAM / 1GB)
                if ($gb -gt $VramGb) { $VramGb = $gb }
            }
        }
    }
} catch {
    $VramGb = 0
}

# 3. Recommend tier matching crates/local-inference/src/router.rs
if ($VramGb -ge 16 -and $RamGb -ge 32) {
    $RecommendedTier = "pro-16gb"
} elseif ($VramGb -ge 6 -and $RamGb -ge 16) {
    $RecommendedTier = "balanced-8gb"
} else {
    $RecommendedTier = "eco-cpu"
}

$TargetTier = if ($Tier -eq "auto") { $RecommendedTier } else { $Tier }

Write-Host "  System RAM       : $RamGb GB"
Write-Host "  Detected VRAM    : $VramGb GB"
Write-Host "  Recommended tier : $RecommendedTier"
Write-Host "  Verifying tier   : $TargetTier"

# 4. Verify offline model pack files against models\MANIFEST.sha256.json
Write-Host ""
Write-Host "[3/4] Loading manifest..."
if (-not (Test-Path -Path $ManifestPath -PathType Leaf)) {
    Write-Error "Manifest not found: $ManifestPath"
    exit 1
}

$Manifest = Get-Content -Path $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$Pack = $Manifest.packs | Where-Object { $_.tier -eq $TargetTier } | Select-Object -First 1
if ($null -eq $Pack) {
    Write-Error "Tier '$TargetTier' not found in $ManifestPath"
    exit 1
}

Write-Host ""
Write-Host "[4/4] Verifying offline model pack files with Get-FileHash -Algorithm SHA256..."
$Verified = 0
$Missing = 0
$Mismatched = 0

foreach ($Model in $Pack.models) {
    $FilePath = Join-Path $ModelsDir $Model.filename
    $Expected = $Model.sha256.ToLowerInvariant()
    if (-not (Test-Path -Path $FilePath -PathType Leaf)) {
        Write-Host ("  [MISSING]  {0} (expected sha256={1}...)" -f $Model.filename, $Expected.Substring(0, 16))
        $Missing++
        continue
    }

    $HashObj = Get-FileHash -Path $FilePath -Algorithm SHA256
    $Actual = $HashObj.Hash.ToLowerInvariant()
    if ($Actual -eq $Expected) {
        Write-Host ("  [VERIFIED] {0}" -f $Model.filename)
        $Verified++
    } else {
        Write-Host ("  [MISMATCH] {0}: expected={1} actual={2}" -f $Model.filename, $Expected, $Actual) -ForegroundColor Red
        $Mismatched++
    }
}

Write-Host ""
Write-Host "Summary (tier=$TargetTier): verified=$Verified, missing=$Missing, mismatched=$Mismatched"
if ($Mismatched -gt 0) {
    Write-Error "FAIL: SHA-256 checksum mismatch detected. Do NOT load corrupted model files."
    exit 2
}
if ($Missing -gt 0) {
    Write-Host "INFO: Place offline model archives into $ModelsDir and re-run this script."
    Write-Host "      Zero network downloads performed."
} else {
    Write-Host "PASS: All model pack files verified offline."
}

Write-Host ""
Write-Host "Loopback defaults (no external traffic):"
Write-Host "  Ollama      : http://127.0.0.1:11434"
Write-Host "  llama.cpp   : http://127.0.0.1:8080"
Write-Host "  whisper.cpp : http://127.0.0.1:8090"
Write-Host "  Piper TTS   : local subprocess (or http://127.0.0.1:5002)"
