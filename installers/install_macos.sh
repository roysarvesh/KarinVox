#!/usr/bin/env sh
# KarinVox v1.5.0 — macOS Installer
# Checks Python 3, installs user dependencies, pre-caches local faster-whisper tiny.en,
# and builds the /Applications/KarinVox.app bundle skeleton.
# Zero telemetry. No raw external URLs.

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)"
APP_ENTRY="$REPO_ROOT/apps/native/karinvox_app.py"
APP_BUNDLE="${KARINVOX_APP_DIR:-/Applications/KarinVox.app}"
SKIP_PIP=0
SKIP_MODEL=0

for arg in "$@"; do
    case "$arg" in
        --skip-pip) SKIP_PIP=1 ;;
        --skip-model) SKIP_MODEL=1 ;;
        -h|--help)
            printf "Usage: %s [--skip-pip] [--skip-model]\n" "$0"
            printf "  Env: KARINVOX_APP_DIR=/path/to/KarinVox.app (default: /Applications/KarinVox.app)\n"
            exit 0
            ;;
        *)
            printf "ERROR: Unknown option: %s\n" "$arg" >&2
            exit 1
            ;;
    esac
done

printf "=== KarinVox v1.5.0 macOS Installer ===\n"
printf "Repo root  : %s\n" "$REPO_ROOT"
printf "App bundle : %s\n" "$APP_BUNDLE"

if [ "$(uname -s)" != "Darwin" ]; then
    printf "WARNING: Current OS is %s (not macOS). Runtime execution is unverified here.\n" "$(uname -s)" >&2
fi

if [ ! -f "$APP_ENTRY" ]; then
    printf "ERROR: Missing native app entrypoint: %s\n" "$APP_ENTRY" >&2
    exit 1
fi

# 1. Check Python 3
if ! command -v python3 >/dev/null 2>&1; then
    printf "ERROR: python3 is required. Install Python 3.10+ (e.g., via Homebrew: brew install python).\n" >&2
    exit 1
fi
PYTHON_BIN="$(command -v python3)"
printf "Python     : %s\n" "$PYTHON_BIN"

# 2. Install user dependencies if missing
REQUIRED_SPECS="PyQt5 faster-whisper mss Pillow"
MISSING_SPECS=""

check_py_module() {
    mod_name="$1"
    "$PYTHON_BIN" -c "import ${mod_name}" >/dev/null 2>&1
}

if ! check_py_module "PyQt5"; then MISSING_SPECS="$MISSING_SPECS PyQt5"; fi
if ! check_py_module "faster_whisper"; then MISSING_SPECS="$MISSING_SPECS faster-whisper"; fi
if ! check_py_module "mss"; then MISSING_SPECS="$MISSING_SPECS mss"; fi
if ! check_py_module "PIL"; then MISSING_SPECS="$MISSING_SPECS Pillow"; fi

if [ -n "$MISSING_SPECS" ]; then
    printf "\n[1/3] Missing Python packages:%s\n" "$MISSING_SPECS"
    if [ "$SKIP_PIP" -eq 1 ]; then
        printf "  [--skip-pip] Skipping installation. Required: %s\n" "$REQUIRED_SPECS"
    elif "$PYTHON_BIN" -m pip --version >/dev/null 2>&1; then
        # shellcheck disable=SC2086
        "$PYTHON_BIN" -m pip install --user $MISSING_SPECS || {
            printf "  WARNING: pip install failed (offline environment?). Install missing wheels locally.\n" >&2
        }
    else
        printf "  WARNING: pip not found. Install missing packages manually:%s\n" "$MISSING_SPECS" >&2
    fi
else
    printf "\n[1/3] All required Python packages are already installed.\n"
fi

# 3. Pre-cache offline faster-whisper tiny.en model locally
printf "\n[2/3] Checking offline faster-whisper tiny.en model cache...\n"
if [ "$SKIP_MODEL" -eq 1 ]; then
    printf "  [--skip-model] Skipping model cache check.\n"
elif check_py_module "faster_whisper"; then
    if "$PYTHON_BIN" -c "from faster_whisper import WhisperModel; WhisperModel('tiny.en', device='cpu', compute_type='int8', local_files_only=True)" >/dev/null 2>&1; then
        printf "  [OK] faster-whisper tiny.en is already cached locally.\n"
    else
        if "$PYTHON_BIN" -c "from faster_whisper import WhisperModel; WhisperModel('tiny.en', device='cpu', compute_type='int8')" >/dev/null 2>&1; then
            printf "  [OK] faster-whisper tiny.en cached locally for offline use.\n"
        else
            printf "  WARNING: Could not pre-cache tiny.en (offline environment or missing weights).\n" >&2
        fi
    fi
else
    printf "  [SKIP] faster-whisper not installed; cannot pre-cache tiny.en.\n"
fi

# 4. Build KarinVox.app bundle skeleton
printf "\n[3/3] Creating app bundle at %s...\n" "$APP_BUNDLE"
CONTENTS_DIR="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"
BUNDLE_EXEC="$MACOS_DIR/KarinVox"
PLIST_PATH="$CONTENTS_DIR/Info.plist"

if ! mkdir -p "$MACOS_DIR" "$RESOURCES_DIR" 2>/dev/null; then
    printf "ERROR: Cannot write to %s. Try KARINVOX_APP_DIR=\"$HOME/Applications/KarinVox.app\" or run with appropriate permissions.\n" "$APP_BUNDLE" >&2
    exit 1
fi

cat > "$PLIST_PATH" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>KarinVox</string>
    <key>CFBundleDisplayName</key>
    <string>KarinVox</string>
    <key>CFBundleIdentifier</key>
    <string>local.karinvox.desktop</string>
    <key>CFBundleVersion</key>
    <string>1.5.0</string>
    <key>CFBundleShortVersionString</key>
    <string>1.5.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>KarinVox</string>
    <key>LSMinimumSystemVersion</key>
    <string>12.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSMicrophoneUsageDescription</key>
    <string>KarinVox uses your microphone locally for offline voice commands. Audio never leaves this device.</string>
    <key>NSScreenCaptureUsageDescription</key>
    <string>KarinVox reads screen pixels locally to draw guidance overlays and ground commands offline.</string>
</dict>
</plist>
EOF

cat > "$BUNDLE_EXEC" <<EOF
#!/usr/bin/env sh
# KarinVox.app macOS bundle launcher
set -eu
PY_BIN="$PYTHON_BIN"
if [ ! -x "\$PY_BIN" ]; then
    PY_BIN="\$(command -v python3)"
fi
exec "\$PY_BIN" "$APP_ENTRY" "\$@"
EOF
chmod +x "$BUNDLE_EXEC"

printf "  [OK] Info.plist : %s\n" "$PLIST_PATH"
printf "  [OK] Launcher   : %s\n" "$BUNDLE_EXEC"

printf "\n=== Required macOS Permissions ===\n"
printf "Before full desktop control, grant permissions in System Settings -> Privacy & Security:\n"
printf "  1. Accessibility    -> Allow KarinVox (or Terminal/Python) for input automation\n"
printf "  2. Screen Recording -> Allow KarinVox (or Terminal/Python) for local screen capture\n"
printf "  3. Microphone       -> Allow KarinVox (or Terminal/Python) for offline voice commands\n"
printf "\nNote: Launch KarinVox from /Applications (or KARINVOX_APP_DIR) after granting permissions.\n"
