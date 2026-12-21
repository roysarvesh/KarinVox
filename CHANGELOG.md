# Changelog

All notable changes to **LocalDive** are documented in this file.

## [1.3.0] - 2026-12-21

### Added
- **Native PyQt5 Desktop App (`apps/native/`):** Zero-browser floating always-on-top Command Bar (`karinvox_app.py`), fullscreen transparent click-through overlay (`overlay_window.py`), system tray icon (`QSystemTrayIcon`), native `DESTRUCTIVE_CONFIRM` modal (`QMessageBox`), and headless `--self-test` mode.
- **Core Native Engine (`apps/native/core_engine.py`):** Opensky-style deterministic local verbs (`open`, `scroll`, `type`, `click`, `highlight`, `label`, `stop`), offline `faster-whisper` (`base.en`, `local_files_only=True`) + `arecord` RMS/peak dBFS & VAD, `mss` screen capture, gated `python-xlib` X11 injection, loopback-only `LocalOllamaPlanner`, `PromptInjectionFirewall`, `Double-Esc <= 400ms` `KillSwitch`, `PrivacyCurtain`, and `FlightRecorder`.
- **Launcher & Packaging:** Added `scripts/launch_karinvox.sh`, `packaging/karinvox.desktop`, `apps/native/README.md`, and `tests/test_native_app.py`.

## [1.2.0] - 2026-12-21

### Changed
- **Rebranded to KarinVox** (formerly LocalDive / KairnVox) with backward-compatibility notes in `MIGRATION.md`.
- Updated default lightweight offline model pack recommendation to `Qwen3-VL-2B-Instruct` (Q4) + `whisper` `tiny.en`/`base.en` + `espeak-ng`/Piper.

### Added
- **Voice-to-Action Pipeline (`scripts/karinvox_server.py`):** Full `PTT/VAD Audio -> Offline STT -> Screen+A11y Grounding -> PolicyGate -> InputInjector` loopback endpoint (`POST /api/voice-to-action`) with configurable `auto_execute_low_risk` and strict `DESTRUCTIVE_CONFIRM` / `POINT_ONLY` / `KillSwitch` enforcement.
- **Compatibility Alias:** `scripts/localdive_server.py` now delegates directly to `scripts/karinvox_server.py`.
- **Git LFS & Manifest Generator:** Added `.gitattributes` (LFS rules + size budget for weights) and `scripts/generate_manifest.py` to generate real SHA-256 checksums for `models/MANIFEST.sha256.json` during release packaging.
- **Voice-to-Action Integration Tests:** Added `tests/test_voice_to_action.py` covering end-to-end policy gating, prompt-injection blocking, and offline manifest generation.

## [1.1.0] - 2026-12-21

### Changed
- **Rebranded to KairnVox** (formerly LocalDive) across desktop UI (`apps/desktop/index.html`, `src/main.js`, `src-tauri/tauri.conf.json`), server banner, and READMEs.

### Added
- **Real Offline Loopback Companion Server (`scripts/localdive_server.py`):** Serves `apps/desktop/` strictly on `http://127.0.0.1:4173/` with `/api/status`, `/api/audio/devices`, `/api/audio/record` (`arecord` + RMS/peak dBFS/VAD), `/api/stt/transcribe` (in-process offline `faster-whisper` `base.en` with `local_files_only=True`, plus `whisper.cpp` `:8090` and `faster-whisper` `:8091` support), `/api/ollama/status`, `/api/command`, and `/api/action/execute` safety gates.
- **Interactive Live Voice & Mic Self-Test (`apps/desktop/src/voice-tester.js`):** Real browser `getUserMedia` + Web Audio `AnalyserNode` live dB bar, Peak dBFS readout, `Voice Detected!` badge, `<audio>` clip playback, `Host Mic (2s)`, and `Check Offline STT` inside both the Command Bar (`MIC`) and Setup Wizard.

### Fixed
- Removed the simulated hardcoded `"Highlight the Settings button"` PTT transcript fallback from `apps/desktop/src/ipc-bridge.js`.
- Fixed Kill-Switch alert banner occlusion by moving `#killswitch-banner` out of `#overlay-layer`'s stacking context to top-level `body` positioned cleanly at the bottom.
- Fixed Command Bar header wrapping so all controls (`display-0`, `CURTAIN`, `LOG`, `SETUP`, `MIC`, `2×ESC`) stay on a single row.

## [1.0.0] - 2026-12-21

### Added
- **Locked Contracts (`core-contracts`, `packages/contracts`):** `GroundingAction`, `DisplayTopology`, `IpcEventEnvelope`, `ModelManifest` JSON Schemas, TypeScript types, `coordinates.mjs`, and `LocalDiveError`.
- **OS Capture & Input (`crates/os-capture-input`):** Cross-platform traits (`ScreenCapturer`, `AudioCapturer`, `InputInjector`, `PermissionChecker`, `AccessibilityProvider`), macOS/Windows/Linux platform modules, Smart 8×8 Tile Frame-Diffing, pre-inference Privacy Curtain redaction, and deterministic headless CI mocks.
- **Safety Guard (`crates/safety-guard`):** Strict loopback-only `AirGapGuard`, P0 `PromptInjectionFirewall` (UUIDv4 nonce envelopes, 9 adversarial pattern families, mode-escalation lock), atomic `<50ms` `KillSwitch` (`Double-Esc` ≤ 400ms + mouse takeover > 12px), and SHA-256 hash-chained `FlightRecorder`.
- **Local Inference (`crates/local-inference`):** Loopback VLM adapters (`Ollama` `:11434`, `llama.cpp` `:8080`), STT (`whisper.cpp` `:8090`, `faster-whisper` `:8091`), offline TTS (`Piper`, `espeak-ng`), and Two-Tier VLM + A11y hybrid router.
- **Desktop Overlay UI (`apps/desktop`):** Tauri v2 dual-window shell (`command-bar` + click-through `overlay`), zero-CDN offline CSP UI, Ghost Preview risk badges, PTT waveform indicator, Privacy Curtain toggle, Offline First-Run Setup Wizard, and local Flight Recorder drawer.
- **QA, Air-Gap & Release Packaging:** Zero-dependency Node (`16/16`) and Python (`11/11`) test suites, `scripts/airgap_audit.py` (`0 violations`), offline setup scripts (`setup_offline.sh`, `setup_offline.ps1`), GitHub Actions CI + 6-target release workflow (`SHA256SUMS.txt`), and `RUNBOOK.md`.
- **Documentation:** Root `README.md`, `CHANGELOG.md`, `.gitignore`, `crates/README.md`, `apps/desktop/README.md`, and `models/README.md`.

### Security
- Hardened `data_exfiltration` and `destructive_command_injection` regexes in `crates/safety-guard/src/injection.rs` to catch quantified exfiltration phrases and `rm -rf /`, `rm -rf /etc`, `rm -rf / --no-preserve-root`, and `format c:`.
- Hardened JS `assertLoopbackEndpoint` in `apps/desktop/src/ipc-bridge.js` to enforce `http://` only and block `@` userinfo, percent-encoding, trailing dots, and hex/octal/integer IP literals.
- Aligned `models/MANIFEST.sha256.json` (`packs` schema) and `whisper.cpp` loopback port (`:8090`) across backend and frontend.
