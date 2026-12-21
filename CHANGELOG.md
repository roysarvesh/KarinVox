# Changelog

All notable changes to **LocalDive** are documented in this file.

## [1.6.0] - 2026-12-21

### Fixed
- **Responsive `Speak` / Record Audio (`apps/native/core_engine.py`):** Replaced blocking `proc.stdout.read()` in `record_until_silence` with non-blocking `select.select(..., 0.10)` + `os.read()` and added `parecord` fallback so starting/stopping never stalls (`< 150ms` interrupt latency).

### Added
- **`New` / Command Reset (`apps/native/karinvox_app.py`, `Ctrl+N`):** One-click reset clearing the current command, transcript, output, and overlay so follow-up commands on the active or a new app start cleanly.
- **Latency Optimization:** Reduced trailing silence VAD to `0.75s` and set `beam_size=1, vad_filter=False` on already-VAD-trimmed clips.
- **Sequential Cross-OS E2E Suite (`tests/test_sequential_e2e_v16.py`):** Tests multi-turn sequential workflows, `<1ms` local verb parsing, `<150ms` stalled-mic interrupt, and cross-OS execution across Linux, Windows, and macOS.

## [1.5.0] - 2026-12-21

### Added
- **Cross-OS App Catalog & Dynamic Discovery (`apps/native/app_catalog.py`):** 96 curated Linux/Ubuntu apps (live APT + Snap + Flatpak + `$PATH` discovery), 72 Windows apps (Start Menu + Registry + `Get-StartApps`), 69 macOS apps (`/Applications` + Utilities + `~/Applications`), and 26 bare-hostname web shortcuts with Whisper-resilient fuzzy/phonetic matching (including exact tie-break fix for `"code"` → Visual Studio Code).
- **Compound Multi-Step Commands (`apps/native/core_engine.py`):** Supports `"open chrome and search weather"`, `"open youtube and search lofi"`, `"open <app> and type <text>"`, `"go to <site>"`, and cross-OS `open` / `close` dispatch. Enforces `DESTRUCTIVE_CONFIRM` on the entire compound command if any sub-step is destructive.
- **Cross-OS Turnkey Installers & Packaging:** Added `installers/install_linux.sh`, `installers/install_macos.sh`, `installers/install_windows.ps1`, `packaging/karinvox.spec`, and `tests/test_app_catalog_and_v15.py`.

### Changed
- **Zero Yellow Box While Acting (`apps/native/karinvox_app.py`):** Cleared the overlay immediately during `open`, `close`, `search`, `type`, `scroll`, `click`, and compound execution (highlight overlay now appears only on explicit `highlight` / `label` commands).
- **Clean Recording Reset:** Starting voice capture clears stale `overlay`, `prompt_input`, and `output_card` and disables `Run`; finishing displays the spoken transcript once inside `transcript_view` (no duplication into `prompt_input`) and auto-executes.
- **Auto Act After Permission Grant:** Automatically switches to `ACT` mode when `desktop_app_control` and `auto_execute_voice` are both granted (keeping `POINT_ONLY` default prior to onboarding and preserving all P0 safety gates).

## [1.4.0] - 2026-12-21

### Changed
- **Production Native UI (`apps/native/karinvox_app.py`):** Locked window width strictly to `640px` with multiline word-wrapped transcript/response card (`ScrollBarAlwaysOff` horizontally) so long spoken sentences never stretch the window off-screen. Removed testing/debug clutter (`LIVE VOICE`, `-- dBFS`, `vadIdle`).
- **Zero-Lag Offline STT (`apps/native/core_engine.py`):** Switched default STT model to lightweight `faster-whisper` `tiny.en` (`local_files_only=True`, pre-warmed in background `QThread` at launch) with ~1.2s trailing silence VAD auto-stop that immediately executes commands once speech finishes.

### Added
- **First-Run Permission Onboarding (`PermissionsDialog` & `PermissionsManager`):** Prompts on first launch for Microphone, Desktop App Control, and Screen Observation, persisted to `~/.localdive/settings.json`.
- **Real Desktop App Discovery & Control (`AppRegistry` & `AppController`):** Scans installed `.desktop` applications and executes real `open <app>`, `close <app>` (gated by `DESTRUCTIVE_CONFIRM`), `search <query> [on <app>]`, `type`, and `scroll`.
- **Automated Layout & Action Proofs:** Expanded `--self-test` and `tests/test_native_app.py` to assert `width_px <= 640` on a ~500-char transcript in PyQt5 offscreen mode plus `.desktop` app discovery and real action verb gating.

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
