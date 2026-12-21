# LocalDive Architecture & Locked Contracts

> **100% Offline · Zero Telemetry · Air-Gapped Ready · Cross-Platform (macOS, Windows, Linux X11/Wayland)**

## 1. Mission & Non-Negotiable Invariants
1. **Air-Gapped by Construction:** Every inference endpoint (Ollama, `llama.cpp`, `whisper.cpp`, Piper TTS) is validated against the loopback allowlist (`127.0.0.1`, `::1`, `localhost`). Any non-loopback URL triggers `LocalDiveError::AirGapViolation`.
2. **Default-Safe (`POINT_ONLY`):** All commands default to highlight/guide mode. Switching to `ACT` enforces Ghost Preview rendering and explicit human confirmation for `DESTRUCTIVE_CONFIRM` actions.
3. **Sub-50ms Kill Switch + Human Takeover Reflex:** Global `Double-Esc` (two presses within `400ms`) OR physical user mouse movement (`> 12px` Euclidean delta) atomically cancels active input injection and clears overlay rendering in `< 50ms`.
4. **Pre-Inference Privacy Curtain:** Password inputs (via OS Accessibility role) and user-redacted regions are painted solid black before leaving the capture crate — even toward local `127.0.0.1` models.
5. **No Prompt Escalation:** Untrusted OCR/A11y text is isolated inside randomized nonce envelopes (`<UNTRUSTED_SCREEN_DATA nonce="...">`) and structurally barred from mutating `ExecutionMode`.

## 2. Monorepo Boundaries (Zero-Conflict Ownership)
| Path | Owner | Responsibility |
|---|---|---|
| `crates/core-contracts/`, `packages/contracts/` | Chief Architect | Shared Rust structs, JSON Schemas, TS/MJS coordinate math, `LocalDiveError` |
| `crates/os-capture-input/` | `OS-Capture-Input-Engineer` | `ScreenCapturer`, `AudioCapturer`, `InputInjector`, `PermissionChecker`, `AccessibilityProvider`, frame-diff, Privacy Curtain, platform backends, CI mocks |
| `apps/desktop/` | `Overlay-UI-Engineer` | Tauri v2 backend (hotkeys, IPC, transparent overlay) + 100% offline frontend (command bar, Ghost Preview canvas, PTT, Setup Wizard) |
| `crates/safety-guard/`, `crates/local-inference/`, `models/` | `Local-Inference-Pipeline-Engineer` | Air-gap guard, prompt-injection firewall, kill switch, audit recorder, VLM/A11y router, STT, TTS, SHA-256 model manifest |
| `tests/`, `scripts/`, `.github/workflows/`, `RUNBOOK.md` | `QA-Security-Release-Engineer` | Executable Node/Python test suites, air-gap static scanner, offline setup scripts, 6-target CI/release matrix |

## 3. Coordinate Normalization Specification
Every monitor is represented by `DisplayInfo`:
```json
{
  "id": "display-0",
  "origin_x": 0,
  "origin_y": 0,
  "physical_width": 2560,
  "physical_height": 1440,
  "scale_factor": 2.0,
  "is_primary": true
}
```
- **Logical dimensions:** `logical_w = physical_width / scale_factor`, `logical_h = physical_height / scale_factor`.
- **Normalized → OS Physical Pixels:**
  - `phys_x = round(origin_x + clamp(nx, 0, 1) * physical_width)`
  - `phys_y = round(origin_y + clamp(ny, 0, 1) * physical_height)`
- **Normalized → Overlay CSS Logical Pixels (per-display overlay canvas):**
  - `css_x = (clamp(nx, 0, 1) * physical_width) / scale_factor`
  - `css_y = (clamp(ny, 0, 1) * physical_height) / scale_factor`
- **OS Physical → Normalized:**
  - `nx = (phys_x - origin_x) / physical_width`
  - `ny = (phys_y - origin_y) / physical_height`
- **Round-Trip Invariant:** `|physical_to_norm(norm_to_physical(nx, ny)) - (nx, ny)| <= 1 / physical_dim` across negative origins (`origin_x = -1920`) and HiDPI factors (`1.0`, `1.25`, `1.5`, `2.0`, `3.0`).

## 4. Two-Tier Hybrid Grounding Flow
```text
ScreenCapturer (8x8 tile diff >= 2.5% OR PTT trigger)
  -> Privacy Curtain (black-box password & sensitive rects)
  -> AccessibilityProvider (A11y nodes + role metadata)
  -> SafetyGuard::PromptInjectionFirewall (nonce envelope)
  -> LocalInference::Router
       ├─ Tier 1: Local VLM (Ollama / llama.cpp on 127.0.0.1)
       ├─ Tier 2: OS A11y Tree matcher (auto-fallback if VRAM low or confidence < 0.72)
       └─ Fusion: hybrid boost when VLM bbox overlaps A11y node
  -> GroundingAction (clamped [0..1], risk-tiered)
  -> Policy Gate:
       ├─ POINT_ONLY -> downgrade to `highlight` + Ghost Preview
       ├─ ACT + DESTRUCTIVE_CONFIRM -> require explicit confirmation
       └─ KillSwitch atomic check before every OS InputInjector call
  -> FlightRecorder (~/.localdive/audit.jsonl)
```

## 5. Locked Tauri v2 IPC Surface
- **Commands:** `get_system_status`, `list_displays`, `set_execution_mode`, `submit_prompt`, `toggle_ptt`, `confirm_pending_action`, `trigger_kill_switch`, `verify_local_models`, `update_privacy_curtain`.
- **Events:** `overlay:render_action`, `overlay:clear`, `killswitch:triggered`, `ptt:transcript`, `pipeline:status`, `audit:entry`.

## 6. Local Verification Strategy
Because this build environment is air-gapped Linux without `rustc`/`cargo`, invariants are dual-implemented:
- Full idiomatic Rust workspace + Tauri v2 desktop app targeting the 6-arch GitHub Actions matrix.
- Zero-dependency Node.js (`>=18`) and Python (`>=3.10`) test suites validating coordinate math, kill-switch `<50ms` latency, JSON Schema conformance, prompt-injection defense, air-gap URL enforcement, end-to-end pipeline flow, and static repository air-gap auditing.
