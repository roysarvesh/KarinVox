# KarinVox v1.5.0 — Windows 10/11 PowerShell Installer
# Checks Python 3, installs user dependencies, pre-caches local faster-whisper tiny.en,
# and creates Start Menu + Desktop shortcuts launching apps\native\karinvox_app.py via pythonw.exe.
# Zero telemetry. No raw external URLs.

[CmdletBinding()]
param(
    [switch]$SkipPip,
    [switch]$SkipModelCache
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path (Join-Path $ScriptDir "..")).Path
$AppEntry = Join-Path $RepoRoot "apps\native\karinvox_app.py"

Write-Host "=== KarinVox v1.5.0 Windows Installer ==="
Write-Host "Repo root : $RepoRoot"

if (-not (Test-Path -Path $AppEntry -PathType Leaf)) {
    Write-Error "Missing native app entrypoint: $AppEntry"
    exit 1
}

# 1. Locate Python 3 and pythonw.exe (windowless launch, no console flash)
$PythonCmd = Get-Command "python.exe" -ErrorAction SilentlyContinue
if ($null -eq $PythonCmd) {
    $PythonCmd = Get-Command "python" -ErrorAction SilentlyContinue
}
if ($null -eq $PythonCmd) {
    $PyLauncher = Get-Command "py.exe" -ErrorAction SilentlyContinue
    if ($null -ne $PyLauncher) {
        $ResolvedExe = (& $PyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null).Trim()
        if ($ResolvedExe -and (Test-Path -Path $ResolvedExe -PathType Leaf)) {
            $PythonExe = $ResolvedExe
        }
    }
} else {
    $PythonExe = $PythonCmd.Source
}

if ([string]::IsNullOrWhiteSpace($PythonExe)) {
    Write-Error "Python 3.10+ is required. Install Python 3 from your approved local package source and re-run."
    exit 1
}

$PythonDir = Split-Path -Parent $PythonExe
$PythonwExe = Join-Path $PythonDir "pythonw.exe"
if (-not (Test-Path -Path $PythonwExe -PathType Leaf)) {
    Write-Warning "pythonw.exe not found next to $PythonExe; shortcuts will fall back to python.exe."
    $PythonwExe = $PythonExe
}

Write-Host "Python    : $PythonExe"
Write-Host "Windowed  : $PythonwExe"

# 2. Check and install missing Python user dependencies
function Test-PyModule {
    param([string]$ModuleName)
    & $PythonExe -c "import $ModuleName" 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

$DepMap = @(
    @{ Module = "PyQt5"; Package = "PyQt5" },
    @{ Module = "faster_whisper"; Package = "faster-whisper" },
    @{ Module = "mss"; Package = "mss" },
    @{ Module = "PIL"; Package = "Pillow" },
    @{ Module = "pyautogui"; Package = "pyautogui" }
)

$MissingPackages = @()
foreach ($dep in $DepMap) {
    if (-not (Test-PyModule -ModuleName $dep.Module)) {
        $MissingPackages += $dep.Package
    }
}

Write-Host ""
if ($MissingPackages.Count -gt 0) {
    Write-Host ("[1/3] Missing Python packages: {0}" -f ($MissingPackages -join ", "))
    if ($SkipPip) {
        Write-Host "  [-SkipPip] Skipping installation."
    } else {
        try {
            & $PythonExe -m pip install --user @MissingPackages
        } catch {
            Write-Warning "pip install failed (offline environment?). Install missing wheels locally and re-run."
        }
    }
} else {
    Write-Host "[1/3] All required Python packages are already installed."
}

# 3. Pre-cache offline faster-whisper tiny.en model locally
Write-Host ""
Write-Host "[2/3] Checking offline faster-whisper tiny.en model cache..."
if ($SkipModelCache) {
    Write-Host "  [-SkipModelCache] Skipping model cache check."
} elseif (Test-PyModule -ModuleName "faster_whisper") {
    & $PythonExe -c "from faster_whisper import WhisperModel; WhisperModel('tiny.en', device='cpu', compute_type='int8', local_files_only=True)" 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  [OK] faster-whisper tiny.en is already cached locally."
    } else {
        & $PythonExe -c "from faster_whisper import WhisperModel; WhisperModel('tiny.en', device='cpu', compute_type='int8')" 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            Write-Host "  [OK] faster-whisper tiny.en cached locally for offline use."
        } else {
            Write-Warning "Could not pre-cache tiny.en (offline environment or missing weights)."
        }
    }
} else {
    Write-Host "  [SKIP] faster-whisper not installed; cannot pre-cache tiny.en."
}

# 4. Create Start Menu and Desktop shortcuts (pythonw.exe => no console flash)
Write-Host ""
Write-Host "[3/3] Creating Start Menu and Desktop shortcuts..."

$StartMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
$DesktopDir = [Environment]::GetFolderPath("Desktop")
$ShortcutTargets = @(
    @{ Name = "Start Menu"; Path = (Join-Path $StartMenuDir "KarinVox.lnk") },
    @{ Name = "Desktop"; Path = (Join-Path $DesktopDir "KarinVox.lnk") }
)

$Shell = New-Object -ComObject WScript.Shell
foreach ($target in $ShortcutTargets) {
    $parentDir = Split-Path -Parent $target.Path
    if (-not (Test-Path -Path $parentDir)) {
        New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
    }
    $sc = $Shell.CreateShortcut($target.Path)
    $sc.TargetPath = $PythonwExe
    $sc.Arguments = ('"{0}"' -f $AppEntry)
    $sc.WorkingDirectory = $RepoRoot
    $sc.Description = "KarinVox offline zero-telemetry desktop voice and screen assistant"
    $sc.WindowStyle = 1
    $sc.Save()
    Write-Host ("  [OK] {0,-10} : {1}" -f $target.Name, $target.Path)
}

Write-Host ""
Write-Host "=== Windows Privacy Note ==="
Write-Host "Ensure Microphone access is enabled for Desktop Apps under:"
Write-Host "  Settings -> Privacy & security -> Microphone"
Write-Host "Done! Launch KarinVox from the Desktop or Start Menu shortcut."
