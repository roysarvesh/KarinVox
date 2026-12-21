#!/usr/bin/env sh
# LocalDive Offline Setup & Integrity Verification Script (POSIX / macOS / Linux)
# Zero network downloads: inspects local runtimes, detects RAM/VRAM, recommends tier,
# and verifies offline model files against models/MANIFEST.sha256.json.

set -eu

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)"
MODELS_DIR="${LOCALDIVE_MODELS_DIR:-$REPO_ROOT/models}"
MANIFEST_PATH="${LOCALDIVE_MANIFEST:-$REPO_ROOT/models/MANIFEST.sha256.json}"
REQUESTED_TIER="${1:-auto}"

printf "=== LocalDive Offline Setup (Air-Gapped) ===\n"
printf "Repo root  : %s\n" "$REPO_ROOT"
printf "Models dir : %s\n" "$MODELS_DIR"
printf "Manifest   : %s\n\n" "$MANIFEST_PATH"

# 1. Check local-only inference binaries (no installs or network calls)
printf "[1/4] Checking local inference runtimes...\n"
check_bin() {
    label="$1"
    shift
    found=""
    for candidate in "$@"; do
        if command -v "$candidate" >/dev/null 2>&1; then
            found="$(command -v "$candidate")"
            break
        fi
    done
    if [ -n "$found" ]; then
        printf "  [OK]      %-14s -> %s\n" "$label" "$found"
    else
        printf "  [MISSING] %-14s (bring local binary offline; not found on PATH)\n" "$label"
    fi
}

check_bin "ollama" ollama
check_bin "llama.cpp" llama-server llama-cli
check_bin "whisper.cpp" whisper-server whisper-cli main
check_bin "piper" piper
check_bin "espeak-ng" espeak-ng

# 2. Detect system RAM (GB) and GPU VRAM (GB) locally
printf "\n[2/4] Detecting local hardware profile...\n"
RAM_GB=0
VRAM_GB=0
OS_NAME="$(uname -s)"

if [ "$OS_NAME" = "Darwin" ]; then
    MEM_BYTES="$(sysctl -n hw.memsize 2>/dev/null || printf '0')"
    RAM_GB="$((MEM_BYTES / 1073741824))"
    # Unified memory on Apple Silicon shares system RAM with GPU
    ARCH_NAME="$(uname -m)"
    if [ "$ARCH_NAME" = "arm64" ]; then
        VRAM_GB="$((RAM_GB * 3 / 4))"
    fi
elif [ "$OS_NAME" = "Linux" ] && [ -r /proc/meminfo ]; then
    MEM_KB="$(awk '/^MemTotal:/ {print $2}' /proc/meminfo 2>/dev/null || printf '0')"
    RAM_GB="$((MEM_KB / 1048576))"
    if command -v nvidia-smi >/dev/null 2>&1; then
        VRAM_MB="$(nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>/dev/null | head -n 1 | tr -d ' ' || printf '0')"
        case "$VRAM_MB" in
            ''|*[!0-9]*) VRAM_GB=0 ;;
            *) VRAM_GB="$((VRAM_MB / 1024))" ;;
        esac
    fi
fi

# 3. Recommend tier matching crates/local-inference/src/router.rs
if [ "$VRAM_GB" -ge 16 ] && [ "$RAM_GB" -ge 32 ]; then
    RECOMMENDED_TIER="pro-16gb"
elif [ "$VRAM_GB" -ge 6 ] && [ "$RAM_GB" -ge 16 ]; then
    RECOMMENDED_TIER="balanced-8gb"
else
    RECOMMENDED_TIER="eco-cpu"
fi

if [ "$REQUESTED_TIER" = "auto" ]; then
    TARGET_TIER="$RECOMMENDED_TIER"
else
    TARGET_TIER="$REQUESTED_TIER"
fi

printf "  System RAM       : %s GB\n" "$RAM_GB"
printf "  Detected VRAM    : %s GB\n" "$VRAM_GB"
printf "  Recommended tier : %s\n" "$RECOMMENDED_TIER"
printf "  Verifying tier   : %s\n" "$TARGET_TIER"

# 4. Verify offline model pack files against models/MANIFEST.sha256.json
printf "\n[3/4] Selecting SHA-256 verification tool...\n"
SHA_TOOL=""
if command -v sha256sum >/dev/null 2>&1; then
    SHA_TOOL="sha256sum"
elif command -v shasum >/dev/null 2>&1; then
    SHA_TOOL="shasum -a 256"
else
    printf "  [ERROR] Neither sha256sum nor shasum found.\n" >&2
    exit 1
fi
printf "  Using: %s\n" "$SHA_TOOL"

printf "\n[4/4] Verifying offline model pack files...\n"
if [ ! -f "$MANIFEST_PATH" ]; then
    printf "  [ERROR] Manifest not found: %s\n" "$MANIFEST_PATH" >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    printf "  [ERROR] python3 is required to parse JSON manifest %s.\n" "$MANIFEST_PATH" >&2
    exit 1
fi

python3 - "$MANIFEST_PATH" "$MODELS_DIR" "$TARGET_TIER" "$SHA_TOOL" <<'PYEOF'
import json
import pathlib
import subprocess
import sys

manifest_path = pathlib.Path(sys.argv[1])
models_dir = pathlib.Path(sys.argv[2])
target_tier = sys.argv[3]
sha_tool = sys.argv[4].split()

manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
pack = next((p for p in manifest.get("packs", []) if p.get("tier") == target_tier), None)
if pack is None:
    print(f"  [ERROR] Tier '{target_tier}' not found in {manifest_path}", file=sys.stderr)
    sys.exit(1)

verified = 0
missing = 0
mismatched = 0

for model in pack.get("models", []):
    fname = model["filename"]
    expected = model["sha256"].lower()
    target = models_dir / fname
    if not target.is_file():
        print(f"  [MISSING]  {fname} (expected sha256={expected[:16]}...)")
        missing += 1
        continue
    out = subprocess.check_output(sha_tool + [str(target)], text=True).strip()
    actual = out.split()[0].lower()
    if actual == expected:
        print(f"  [VERIFIED] {fname}")
        verified += 1
    else:
        print(f"  [MISMATCH] {fname}: expected={expected} actual={actual}", file=sys.stderr)
        mismatched += 1

print(f"\nSummary (tier={target_tier}): verified={verified}, missing={missing}, mismatched={mismatched}")
if mismatched > 0:
    print("FAIL: SHA-256 checksum mismatch detected. Do NOT load corrupted model files.", file=sys.stderr)
    sys.exit(2)
if missing > 0:
    print(f"INFO: Place offline model archives into {models_dir} and re-run this script.")
    print("      Zero network downloads performed.")
else:
    print("PASS: All model pack files verified offline.")
PYEOF

printf "\nLoopback defaults (no external traffic):\n"
printf "  Ollama      : http://127.0.0.1:11434\n"
printf "  llama.cpp   : http://127.0.0.1:8080\n"
printf "  whisper.cpp : http://127.0.0.1:8090\n"
printf "  Piper TTS   : local subprocess (or http://127.0.0.1:5002)\n"
