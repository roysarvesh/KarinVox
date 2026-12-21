# KarinVox (formerly LocalDive / KairnVox)

**Version:** `v1.6.0` · **License:** MIT OR Apache-2.0 · **Status:** 100% Offline · Zero Telemetry · Air-Gapped Ready

KarinVox is a cross-platform, offline-first desktop AI screen-and-voice agent built for **macOS** (`arm64`, `x86_64`), **Windows** (`x64`, `arm64`), and **Linux** (`x86_64`, `aarch64` on X11 and Wayland). All vision grounding, reasoning, speech-to-text (STT), and text-to-speech (TTS) route strictly to local loopback runtimes on `http://127.0.0.1` (`Ollama`, `llama.cpp`, `whisper.cpp`, `faster-whisper`, `Piper`, or `espeak-ng`).

---

## Demo Video & Launch Kit
- **Demo Video (`1080p`, `66s`, synced voiceover + captions):** [assets/demo/karinvox_demo_v16.mp4](assets/demo/karinvox_demo_v16.mp4)
- **Subtitles (`.srt`):** [assets/demo/karinvox_demo_v16.srt](assets/demo/karinvox_demo_v16.srt)
- **Timecoded Script:** [assets/demo/demo_script.md](assets/demo/demo_script.md)
- **X Launch Post & Article:** [assets/demo/x_article.md](assets/demo/x_article.md)

---

## Core Safety & Standout Features

### P0 — Safety Invariants
- **Ghost Preview & Risk-Tiered Confirmation:** Defaults to `POINT_ONLY` (highlight rings, corner brackets, guide arrows). Switching to `ACT` renders Ghost Preview trajectories with risk tiers (`SAFE_READ`, `LOCAL_MUTATE`, `DESTRUCTIVE_CONFIRM`) and requires explicit confirmation for destructive actions.
- **Sub-50ms Kill Switch & Human Takeover Reflex:** Global `Double-Esc` (within `400ms`) or physical user mouse movement (`> 12px` Euclidean delta) trips an atomic abort signal, cancels input injection, and clears overlays. Requires explicit user reset before resuming.
- **Privacy Curtain (Pre-Inference Redaction):** Masks password fields (via OS Accessibility roles) and sensitive windows (e.g., `1Password`, `Bitwarden`, `Keychain`, `KeePass`) with solid black pixels *before* frames reach even local `127.0.0.1` models.
- **Local Prompt-Injection Firewall:** Isolates untrusted OCR/A11y text inside randomized UUIDv4 nonce envelopes (`<UNTRUSTED_SCREEN_DATA nonce="...">`), strips/flags 9 adversarial pattern families, and structurally blocks screen content from elevating `ExecutionMode` from `POINT_ONLY` to `ACT`.

### P1 — Core Differentiation
- **Two-Tier Hybrid Grounding:** Routes to local VLM (`Ollama` / `llama.cpp`) on capable GPUs, automatically falls back to OS Accessibility trees (`AXUIElement` / `UIAutomation` / `AT-SPI2`) on low-VRAM/CPU machines, and fuses overlapping detections (`IoU >= 0.30`) when VLM confidence `< 0.72`.
- **Smart 8×8 Tile Frame-Diffing:** Emits screen frames only when pixel delta meets threshold (`>= 2.5%`) or on forced PTT triggers.
- **Offline Model Pack Manifest & Hardware Advisor:** Decouples heavy model weights (`eco-cpu`, `balanced-8gb`, `pro-16gb`) verified with SHA-256 checksums so base installers stay `< 50MB`.
- **One-Click Command Reset (`New` / `Ctrl+N`):** Clears the current command, transcript, and overlay in one click so you can immediately issue a follow-up command on the active app or switch to a new app.
- **Zero-Lag Voice Pipeline:** Non-blocking `select()`/`os.read()` audio capture with `parecord` fallback (`<150ms` stop latency), `0.75s` trailing-silence VAD auto-stop, and pre-warmed `faster-whisper` `tiny.en` (`beam_size=1`, `local_files_only=True`).
- **Local-Only Session Flight Recorder:** Append-only, SHA-256 hash-chained audit log at `~/.localdive/audit.jsonl` with zero telemetry.

---

## Architecture

```text
ScreenCapturer (8x8 tile diff >= 2.5% OR PTT trigger)
  -> Privacy Curtain (black-box password & sensitive windows)
  -> AccessibilityProvider (A11y nodes + role metadata)
  -> SafetyGuard::PromptInjectionFirewall (nonce envelope + mode lock)
  -> LocalInference::Router (127.0.0.1 only)
       ├─ Tier 1: Local VLM (Ollama :11434 / llama.cpp :8080)
       ├─ Tier 2: OS A11y Tree matcher (low-VRAM / unavailable fallback)
       └─ Fusion: hybrid boost when VLM bbox overlaps A11y node (IoU >= 0.30)
  -> GroundingAction (clamped [0..1], risk-tiered)
  -> Policy Gate (POINT_ONLY Ghost Preview / DESTRUCTIVE_CONFIRM / KillSwitch)
  -> FlightRecorder (~/.localdive/audit.jsonl)
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for locked coordinate normalization math, JSON schemas, error types, and Tauri v2 IPC contracts.

---

## Monorepo Layout

| Path | Description | Docs |
|---|---|---|
| `crates/core-contracts/` | Shared Rust structs, coordinate/HiDPI math, `LocalDiveError`, IPC types | [crates/README.md](crates/README.md) |
| `crates/os-capture-input/` | Capture, audio, input, permission, and A11y traits; macOS/Windows/Linux backends; 8×8 diff; Privacy Curtain; CI mocks | [crates/README.md](crates/README.md) |
| `crates/safety-guard/` | Loopback `AirGapGuard`, `PromptInjectionFirewall`, atomic `KillSwitch`, hash-chained `FlightRecorder` | [crates/README.md](crates/README.md) |
| `crates/local-inference/` | Loopback VLM (`Ollama`/`llama.cpp`), STT (`whisper.cpp`/`faster-whisper`), TTS (`Piper`/`espeak-ng`), hybrid router | [crates/README.md](crates/README.md) |
| `apps/desktop/` | Tauri v2 shell + 100% offline zero-CDN floating command bar, overlay canvas, Setup Wizard, Flight Recorder | [apps/desktop/README.md](apps/desktop/README.md) |
| `packages/contracts/` | JSON Schemas (`grounding-action`, `display-topology`, `ipc-events`, `model-manifest`), TS types, `coordinates.mjs` | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| `models/` | Decoupled offline model pack manifest (`MANIFEST.sha256.json`) | [models/README.md](models/README.md) |
| `tests/` | Zero-dependency Node.js (`node:test`) and Python (`unittest`) verification suites | — |
| `scripts/` | Static air-gap scanner (`airgap_audit.py`) and offline setup scripts (`setup_offline.sh`, `setup_offline.ps1`) | [RUNBOOK.md](RUNBOOK.md) |
| `.github/workflows/` | Offline CI + 6-target multi-arch release matrix (`SHA256SUMS.txt`) | — |

---

## Quick Start & Verification

### 1. Launch KarinVox Native Desktop App (Zero Browser Required — `v1.3.0`)
Inspired by Opensky (`saadkamal/opensky`), **KarinVox** ships as a real native **PyQt5** floating desktop app with a transparent click-through overlay, system tray icon, local deterministic verbs (`open`, `scroll`, `type`, `click`, `highlight`, `label`, `stop`), offline `faster-whisper` (`base.en`, `local_files_only=True`) voice-to-action, `mss` screen capture, `python-xlib` X11 injection, and optional local `Ollama` (`127.0.0.1:11434`):

```bash
./scripts/launch_karinvox.sh
```

Headless verification (no display required):
```bash
python3 apps/native/karinvox_app.py --self-test
```

Desktop menu entry: [packaging/karinvox.desktop](packaging/karinvox.desktop). Full native guide: [apps/native/README.md](apps/native/README.md).

### Cross-OS Supported Applications (`264` Curated + Live OS Discovery)
- **Linux / Ubuntu (`97` curated + live APT, Snap, Flatpak & `$PATH` discovery — *Verified Live*):** Chrome, Firefox, Brave, VS Code, WhatsApp (`whatsapp-linux-app` / `whatsie` / `zapzap`), Telegram, Slack, Discord, Zoom, LibreOffice, Files/Nautilus, Terminal, Calculator, OBS, VLC, Spotify, Blender, GIMP, etc.
- **Windows (`72` curated + Start Menu, Registry `App Paths` & `Get-StartApps` — *Open Beta, syntax/mock-tested on Linux*):** Edge, Chrome, Firefox, WhatsApp, Teams, Outlook, Word, Excel, PowerPoint, VS Code, Notepad, File Explorer, Windows Terminal, PowerShell, Calculator, Task Manager, Settings, etc.
- **macOS (`69` curated + `/Applications`, `/System/Applications` & `~/Applications` — *Open Beta, syntax/mock-tested on Linux*):** Safari, Chrome, Arc, WhatsApp, Messages, FaceTime, Notes, Reminders, Finder, Terminal, iTerm2, Xcode, VS Code, Slack, Spotify, etc.
- **Web Shortcuts (`26` bare-hostname shortcuts):** YouTube, Gmail, GitHub, Google Drive/Docs/Sheets/Maps, ChatGPT, Claude, Gemini, WhatsApp Web (`"open whatsapp web"`), etc. *(Installed native desktop apps always take priority over web shortcuts—e.g. `"open whatsapp"` launches the installed native WhatsApp app.)*

### 1b. Optional Loopback Companion Server (Legacy Browser Preview)
Starts the real loopback server on `http://127.0.0.1:4173/` with live microphone detection (`arecord` / `getUserMedia`), real RMS/peak dBFS + VAD meter, clip playback, in-process offline `faster-whisper` (`tiny.en`/`base.en`, `local_files_only=True`), and local `Ollama` routing (zero cloud calls, zero fake transcripts). `scripts/localdive_server.py` is kept as a compatibility alias.

```bash
python3 scripts/karinvox_server.py --port 4173
```

Optional local offline Python packages for STT, screen capture, and X11 input:
```bash
pip3 install --user faster-whisper mss python-xlib
```

### 2. Run the Zero-Dependency Verification Suite
Requires Node.js `>= 18` and Python `>= 3.10` (no internet or `npm install` needed):

```bash
npm run verify
```

Or run each check directly:
```bash
node --test tests/test_coordinates.mjs tests/test_killswitch.mjs tests/test_pipeline_integration.mjs
python3 -m unittest discover -s tests -p "test_*.py" -v
python3 scripts/airgap_audit.py
```

### 2. Inspect Hardware & Verify Offline Model Packs
- **macOS / Linux:**
  ```bash
  ./scripts/setup_offline.sh auto
  ```
- **Windows (PowerShell):**
  ```powershell
  .\scripts\setup_offline.ps1 -Pack auto
  ```

### 3. Build Desktop App (CI / Local Rust + Tauri v2)
```bash
cargo check --workspace
cargo test --workspace --exclude localdive-desktop
```

See [RUNBOOK.md](RUNBOOK.md) for OS permission setup (macOS Screen Recording/Accessibility, Windows DPI/UIPI, Linux Wayland PipeWire/XDG Portal & X11 fallback), offline model pack installation, and troubleshooting.

---

## Multi-Arch Release Matrix (`.github/workflows/release.yml`)

| Platform | Target Triple | Artifact Formats |
|---|---|---|
| macOS (Apple Silicon) | `aarch64-apple-darwin` | `.dmg` / `.app` |
| macOS (Intel) | `x86_64-apple-darwin` | `.dmg` / `.app` |
| Windows (x64) | `x86_64-pc-windows-msvc` | `.msi` / `.exe` |
| Windows (ARM64) | `aarch64-pc-windows-msvc` | `.msi` / `.exe` |
| Linux (x64) | `x86_64-unknown-linux-gnu` | `.AppImage` / `.deb` |
| Linux (ARM64) | `aarch64-unknown-linux-gnu` | `.AppImage` / `.deb` |

All release artifacts ship with `SHA256SUMS.txt` and keep base installers lightweight (`< 50MB`, model weights decoupled).

---

## v1.0.0 Status & Notes
- All Node (`16/16`), Python (`11/11`), and static air-gap audit (`0 violations`) checks pass locally.
- Rust/Tauri v2 crates are structured for the 6-arch GitHub Actions matrix (`cargo` compilation runs in CI / developer machines with Rust installed).
- `models/MANIFEST.sha256.json` ships with placeholder SHA-256 digests tagged `-placeholder-pin-on-offline-build`; replace them with real archive hashes during offline pack creation.
- `get_system_status` in `apps/desktop/src-tauri/src/commands.rs` uses a baseline hardware/endpoint status struct until live native probes are wired in a compiled Tauri host.

---

## License
Dual-licensed under **MIT OR Apache-2.0**.
