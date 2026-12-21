#!/usr/bin/env sh
# KarinVox v1.5.0 — Linux Installer (Ubuntu / Debian / Fedora / Arch)
# Installs user-space Python dependencies, pre-caches local faster-whisper tiny.en,
# and registers ~/.local/bin/karinvox and ~/.local/share/applications/karinvox.desktop.
# Zero telemetry. No raw external URLs.

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)"
LAUNCH_SCRIPT="$REPO_ROOT/scripts/launch_karinvox.sh"
BIN_DIR="${XDG_BIN_HOME:-$HOME/.local/bin}"
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
WRAPPER_PATH="$BIN_DIR/karinvox"
DESKTOP_PATH="$APPS_DIR/karinvox.desktop"

SKIP_PIP=0
SKIP_MODEL=0

for arg in "$@"; do
    case "$arg" in
        --skip-pip) SKIP_PIP=1 ;;
        --skip-model) SKIP_MODEL=1 ;;
        -h|--help)
            printf "Usage: %s [--skip-pip] [--skip-model]\n" "$0"
            printf "  --skip-pip    Skip pip3 user dependency installation\n"
            printf "  --skip-model  Skip faster-whisper tiny.en local cache step\n"
            exit 0
            ;;
        *)
            printf "ERROR: Unknown option: %s\n" "$arg" >&2
            exit 1
            ;;
    esac
done

printf "=== KarinVox v1.5.0 Linux Installer ===\n"
printf "Repo root : %s\n" "$REPO_ROOT"

if [ ! -f "$LAUNCH_SCRIPT" ]; then
    printf "ERROR: Missing launcher script: %s\n" "$LAUNCH_SCRIPT" >&2
    exit 1
fi

# 1. Detect Linux distribution family (Ubuntu / Debian / Fedora / Arch)
DISTRO_FAMILY="unknown"
DISTRO_NAME="Linux"
if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    DISTRO_NAME="${PRETTY_NAME:-${NAME:-Linux}}"
    id_low="$(printf "%s" "${ID:-}" | tr '[:upper:]' '[:lower:]')"
    like_low="$(printf "%s" "${ID_LIKE:-}" | tr '[:upper:]' '[:lower:]')"
    case "$id_low $like_low" in
        *ubuntu*) DISTRO_FAMILY="ubuntu" ;;
        *debian*) DISTRO_FAMILY="debian" ;;
        *fedora*|*rhel*|*centos*) DISTRO_FAMILY="fedora" ;;
        *arch*|*manjaro*|*endeavouros*) DISTRO_FAMILY="arch" ;;
        *) DISTRO_FAMILY="unknown" ;;
    esac
fi
printf "Distro    : %s (family: %s)\n" "$DISTRO_NAME" "$DISTRO_FAMILY"

# 2. Check Python 3
if ! command -v python3 >/dev/null 2>&1; then
    printf "ERROR: python3 is required.\n" >&2
    case "$DISTRO_FAMILY" in
        ubuntu|debian) printf "Hint: sudo apt install python3 python3-pip python3-pyqt5\n" >&2 ;;
        fedora)        printf "Hint: sudo dnf install python3 python3-pip python3-qt5\n" >&2 ;;
        arch)          printf "Hint: sudo pacman -S python python-pip python-pyqt5\n" >&2 ;;
        *)             printf "Hint: install python3 and pip3 with your distribution package manager.\n" >&2 ;;
    esac
    exit 1
fi
printf "Python    : %s\n" "$(command -v python3)"

# 3. Install Python user dependencies if missing
REQUIRED_SPECS="PyQt5 faster-whisper mss python-xlib Pillow"
MISSING_SPECS=""

check_py_module() {
    mod_name="$1"
    python3 -c "import ${mod_name}" >/dev/null 2>&1
}

if ! check_py_module "PyQt5"; then MISSING_SPECS="$MISSING_SPECS PyQt5"; fi
if ! check_py_module "faster_whisper"; then MISSING_SPECS="$MISSING_SPECS faster-whisper"; fi
if ! check_py_module "mss"; then MISSING_SPECS="$MISSING_SPECS mss"; fi
if ! check_py_module "Xlib"; then MISSING_SPECS="$MISSING_SPECS python-xlib"; fi
if ! check_py_module "PIL"; then MISSING_SPECS="$MISSING_SPECS Pillow"; fi

if [ -n "$MISSING_SPECS" ]; then
    printf "\n[1/4] Missing Python packages:%s\n" "$MISSING_SPECS"
    if [ "$SKIP_PIP" -eq 1 ]; then
        printf "  [--skip-pip] Skipping installation. Required: %s\n" "$REQUIRED_SPECS"
    elif python3 -m pip --version >/dev/null 2>&1; then
        printf "  Installing user-space packages via pip...\n"
        # shellcheck disable=SC2086
        python3 -m pip install --user $MISSING_SPECS || {
            printf "  WARNING: pip install failed (are you offline?).\n" >&2
            printf "  Install wheels locally or re-run when packages are available.\n" >&2
        }
    else
        printf "  WARNING: pip3 not found. Install missing packages manually:%s\n" "$MISSING_SPECS" >&2
    fi
else
    printf "\n[1/4] All required Python packages are already installed.\n"
fi

# 4. Pre-cache offline faster-whisper tiny.en model locally
printf "\n[2/4] Checking offline faster-whisper tiny.en model cache...\n"
if [ "$SKIP_MODEL" -eq 1 ]; then
    printf "  [--skip-model] Skipping model cache check.\n"
elif check_py_module "faster_whisper"; then
    if python3 -c "from faster_whisper import WhisperModel; WhisperModel('tiny.en', device='cpu', compute_type='int8', local_files_only=True)" >/dev/null 2>&1; then
        printf "  [OK] faster-whisper tiny.en is already cached locally.\n"
    else
        printf "  tiny.en not yet cached locally; attempting local cache warm-up...\n"
        if python3 -c "from faster_whisper import WhisperModel; WhisperModel('tiny.en', device='cpu', compute_type='int8')" >/dev/null 2>&1; then
            printf "  [OK] faster-whisper tiny.en cached locally for offline use.\n"
        else
            printf "  WARNING: Could not pre-cache tiny.en (offline environment or missing weights).\n" >&2
            printf "  Place the local tiny.en CTranslate2 weights in your user cache before running offline.\n" >&2
        fi
    fi
else
    printf "  [SKIP] faster-whisper not installed; cannot pre-cache tiny.en.\n"
fi

# 5. Install ~/.local/bin/karinvox wrapper script
printf "\n[3/4] Installing launcher wrapper and desktop entry...\n"
mkdir -p "$BIN_DIR" "$APPS_DIR"
chmod +x "$LAUNCH_SCRIPT"

cat > "$WRAPPER_PATH" <<EOF
#!/usr/bin/env sh
# KarinVox user-space wrapper
exec "$LAUNCH_SCRIPT" "\$@"
EOF
chmod +x "$WRAPPER_PATH"
printf "  [OK] Wrapper installed : %s\n" "$WRAPPER_PATH"

cat > "$DESKTOP_PATH" <<EOF
[Desktop Entry]
Type=Application
Name=KarinVox
GenericName=Offline AI Screen & Voice Agent
Comment=100% offline, zero-telemetry native desktop screen-and-voice assistant
Exec=$LAUNCH_SCRIPT
Terminal=false
Categories=Utility;Accessibility;
Keywords=voice;ai;offline;assistant;desktop;
StartupNotify=false
EOF
printf "  [OK] Desktop entry     : %s\n" "$DESKTOP_PATH"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
fi

# 6. Optional X11/Wayland automation tool check
printf "\n[4/4] Checking optional desktop automation utilities...\n"
MISSING_TOOLS=0
if ! command -v xdotool >/dev/null 2>&1; then
    printf "  [OPTIONAL] xdotool not found (recommended for X11 window focus/input fallback).\n"
    MISSING_TOOLS=1
else
    printf "  [OK] xdotool available : %s\n" "$(command -v xdotool)"
fi
if ! command -v ydotool >/dev/null 2>&1; then
    printf "  [OPTIONAL] ydotool not found (recommended for Wayland synthetic input).\n"
    MISSING_TOOLS=1
else
    printf "  [OK] ydotool available : %s\n" "$(command -v ydotool)"
fi
if [ "$MISSING_TOOLS" -eq 1 ]; then
    case "$DISTRO_FAMILY" in
        ubuntu|debian) printf "  Note: optional install -> sudo apt install xdotool ydotool\n" ;;
        fedora)        printf "  Note: optional install -> sudo dnf install xdotool ydotool\n" ;;
        arch)          printf "  Note: optional install -> sudo pacman -S xdotool ydotool\n" ;;
        *)             printf "  Note: install xdotool (X11) or ydotool (Wayland) if needed for your session.\n" ;;
    esac
fi

printf "\nDone! Run 'karinvox' (ensure %s is on PATH) or launch KarinVox from your app menu.\n" "$BIN_DIR"
