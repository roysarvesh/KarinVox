# LocalDive Operational Runbook

> **100% Offline · Zero Telemetry · Air-Gapped Ready · Cross-Platform**

---

## 1. Quick Start

### Offline Verification Suite (No Rust/Cargo Required)
```bash
# Node.js >= 18 (zero external dependencies)
node --test tests/test_coordinates.mjs tests/test_killswitch.mjs tests/test_pipeline_integration.mjs

# Python >= 3.10 (stdlib only)
python3 -m unittest discover -s tests -p "test_*.py" -v

# Static Air-Gap & Zero-Telemetry Audit
python3 scripts/airgap_audit.py
```

### Offline Standalone UI Preview
Open `apps/desktop/index.html` directly in a local browser (or serve locally on loopback):
```bash
python3 -m http.server 4173 --bind 127.0.0.1 --directory apps/desktop
# Then open http://127.0.0.1:4173
```
The UI automatically runs in deterministic offline preview mode when `__TAURI__` is not present.

### Desktop Build (Tauri v2, `<50MB` Shell)
Model weights are **strictly decoupled** from the installer binary.
```bash
# Check core Rust crates (append --offline when using a vendored cargo cache)
cargo check --workspace --exclude localdive-desktop
cargo test --workspace --exclude localdive-desktop

# Build desktop app bundle
cd apps/desktop
npx tauri build
```

---

## 2. OS Permissions

### macOS (13.0+)
Grant under **System Settings → Privacy & Security**:
- **Screen Recording** — required for `ScreenCaptureKit` / `CGDisplayStream` frame capture.
- **Accessibility** — required for `AXUIElement` Tier 2 grounding and global shortcuts (`Cmd+Shift+Space`, `Double-Esc`).
- **Input Monitoring** — required only when switching from `POINT_ONLY` to `ACT` mode (`CGEvent` injection).
- **Microphone** — optional, used strictly for local Push-to-Talk (`whisper.cpp` on loopback).

### Windows (10/11)
- **Per-Monitor DPI Awareness v2** — required so normalized `[0..1]` coordinates round-trip cleanly across `1.0`, `1.25`, `1.5`, `2.0`, and `3.0` HiDPI displays and negative-origin secondary monitors.
- **UIPI (User Interface Privilege Isolation)** — an unelevated LocalDive process cannot inspect or inject input into elevated (Administrator) windows; do not run elevated unless explicitly required.
- **UI Automation** — used locally for Tier 2 Accessibility tree fallback/fusion.
- **Microphone** — optional, local audio capture for `whisper.cpp` PTT.

### Linux (Wayland & X11)
- **Display Capture:**
  - **Wayland:** `PipeWire` via `XDG Desktop Portal` (`xdg-desktop-portal`).
  - **X11 Fallback:** Direct X11 capture when `DISPLAY` is active and Wayland is absent.
- **Input Injection (`ACT` mode only):**
  - Preferred on Wayland: **`libei`** via the XDG RemoteDesktop portal.
  - Fallback on Wayland: **`ydotool`** (requires `YDOTOOL_SOCKET` and user access to `/dev/uinput`).
  - Legacy X11: **`XTest`** extension.
- **Accessibility Tree (Tier 2 grounding):**
  - Enable **`AT-SPI2`** over D-Bus (`DBUS_SESSION_BUS_ADDRESS` or `AT_SPI_BUS_ADDRESS` set; ensure `NO_AT_BRIDGE` is not `1`).

---

## 3. Offline Model Pack Installation & SHA-256 Pinning

LocalDive never downloads models from the internet. Place offline model files into `models/` and verify digests against `models/MANIFEST.sha256.json`.

### Linux / macOS
```bash
./scripts/setup_offline.sh auto          # auto-detects RAM/VRAM tier
./scripts/setup_offline.sh balanced-8gb  # or eco-cpu | balanced-8gb | pro-16gb
```

### Windows PowerShell
```powershell
.\scripts\setup_offline.ps1 -Tier auto
.\scripts\setup_offline.ps1 -Tier balanced-8gb
```

### Hardware Tier Reference
| Tier | Min RAM | Min VRAM | VLM | STT | TTS |
|---|---:|---:|---|---|---|
| `eco-cpu` | 8 GB | 0 GB | `qwen2.5-vl-3b-q4` (`llama_cpp`) | `whisper-base.en` | `piper-en-lessac-low` |
| `balanced-8gb` | 16 GB | 6 GB | `qwen2.5-vl-7b-q4` (`ollama`) | `whisper-small.en` | `piper-en-lessac-medium` |
| `pro-16gb` | 32 GB | 16 GB | `qwen2.5-vl-7b-q8` (`ollama`) | `whisper-medium.en` | `piper-en-amy-medium` |

### Default Loopback Endpoints
- **Ollama VLM:** `http://127.0.0.1:11434/api/generate`
- **llama.cpp VLM:** `http://127.0.0.1:8080/v1/chat/completions`
- **whisper.cpp STT:** `http://127.0.0.1:8090/inference`
- **faster-whisper STT:** `http://127.0.0.1:8091/transcribe`
- **Piper TTS:** local subprocess (`piper`) or loopback `http://127.0.0.1:5002`

Any non-loopback URL, `https://`, userinfo (`@`), trailing dot (`localhost.`), wildcard (`0.0.0.0`, `[::]`), or hex/decimal/octal IP obfuscation is rejected with `LocalDiveError::AirGapViolation`.

---

## 4. Safety Controls

- **Default Mode (`POINT_ONLY`):** Every session starts in `POINT_ONLY`. Non-`highlight`/`none` actions (`click`, `type`, etc.) are automatically downgraded to `highlight` with `requires_confirmation: true`.
- **Ghost Preview:** Proposed bounding boxes render on the transparent click-through overlay canvas with risk badges (`SAFE_READ`, `LOCAL_MUTATE`, `DESTRUCTIVE_CONFIRM`).
- **Destructive Gate:** Even in `ACT` mode, any `DESTRUCTIVE_CONFIRM` action requires explicit human confirmation via the Ghost Preview card before OS input injection.
- **Atomic Kill Switch (`<50ms`):**
  - **`Double-Esc`** (two `Escape` presses within `400ms`), OR
  - **Human Takeover Reflex** (physical cursor movement `> 12px` Euclidean delta while the agent is active), OR
  - Manual **`2×ESC`** button / `trigger_kill_switch` IPC command.
  - Engagement immediately cancels pending actions, drops back to `POINT_ONLY`, clears the overlay, and requires an **explicit reset** before resuming.
- **Pre-Inference Privacy Curtain:** Password fields (`is_sensitive_password`) and sensitive windows (`1Password`, `Bitwarden`, `Keychain`, `KeePass`, `LastPass`, `Dashlane`, `Proton Pass`, `Enpass`, `Vaultwarden`) are painted opaque black `[0, 0, 0, 255]` before frames leave the capture layer.
- **Flight Recorder (Local Audit Log):** Tamper-evident, SHA-256 hash-chained JSONL log stored locally at:
  ```text
  ~/.localdive/audit.jsonl
  ```
  Contains zero cloud telemetry identifiers and zero raw screenshot pixels.

---

## 5. Troubleshooting

| Symptom | Cause | Resolution |
|---|---|---|
| `LocalDiveError::AirGapViolation` | Non-loopback scheme/host or obfuscated IP | Configure `http://127.0.0.1:<port>`, `http://localhost:<port>`, or `http://[::1]:<port>` only. |
| `verify_local_models` reports `MISSING` / `MISMATCH` | Absent or modified local model weights (note: repo manifest currently contains placeholder digests pending offline pack build) | Place verified offline archives in `models/`, pin real digests in `models/MANIFEST.sha256.json`, and re-run `scripts/setup_offline.sh` or `.ps1`. |
| `KillSwitchEngaged` after `Double-Esc` | Emergency halt engaged | Click **Reset Safe Mode** (explicit reset required) before issuing new prompts. |
| Linux A11y grounding returns no nodes | `AT-SPI2` bus unavailable or `NO_AT_BRIDGE=1` | Unset `NO_AT_BRIDGE`, verify `DBUS_SESSION_BUS_ADDRESS` is set, and ensure `at-spi2-core` is running. |
| Linux Wayland click injection skipped | Neither `libei` portal nor `ydotool` active | Grant RemoteDesktop portal permission or start `ydotoold` and export `YDOTOOL_SOCKET`. |
| Overlay misaligned on multi-monitor / HiDPI | Outdated display scale factor or negative origin | Refresh displays via `list_displays`, verify Per-Monitor DPI Awareness v2 (Windows), and confirm `DisplayInfo.scale_factor`. |
| `scripts/airgap_audit.py` exits `1` | Unauthorized external URL, cloud AI host, or telemetry SDK introduced | Remove the offending URL/dependency immediately. Do not widen the allowlist without explicit security review. |
