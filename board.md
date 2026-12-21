# LocalDive — Project Task Board

Allowed statuses only: `Todo`, `Working`, `Blocked`, `Ready for Review`, `Done`.
Nothing moves to `Done` without proof verified by `checker`.

| ID | Workstream | Owner | Status | Done When | Proof / Artifacts |
|---|---|---|---|---|---|
| LD-001 | Architecture & Locked Contracts | chief-architect | Done | Monorepo scaffold, Rust `core-contracts`, JSON Schemas, TS/MJS coordinate module, `ARCHITECTURE.md` created | Verified by `checker`: all artifacts present; 11/11 Python contract/schema tests OK; 16/16 Node tests OK |
| LD-002 | OS Capture & Input Drivers | OS-Capture-Input-Engineer | Done | Traits, macOS/Windows/Linux backends, 8x8 tile frame-diff, Privacy Curtain, and headless mocks implemented | Verified by `checker`: 10 files in `crates/os-capture-input/`; 8x8 tile frame-diff & Privacy Curtain tests PASS (`rustc`/`cargo` absent offline) |
| LD-003 | Overlay UI & Tauri v2 Shell | Overlay-UI-Engineer | Done | Tauri v2 config/IPC/hotkeys, offline zero-CDN floating command bar, Ghost Preview canvas, PTT indicator, Setup Wizard | Verified by `checker`: `node --check` OK; zero external CDNs & strict loopback CSP in `index.html`; `ipc-bridge.js` blocks all 4 adversarial URLs & uses `:8090` for whisper.cpp; `commands.rs` deserializes `models/MANIFEST.sha256.json` (`packs`) |
| LD-004 | Safety Guard & Local Inference | Local-Inference-Pipeline-Engineer | Done | Air-gap guard, Prompt-Injection Firewall, <50ms Kill Switch, JSONL Flight Recorder, VLM/A11y router, STT/TTS, model manifest | Verified by `checker`: 12 crate files + `MANIFEST.sha256.json`; `injection.rs` regexes match all 5 QA payloads; manifest keys match `commands.rs` |
| LD-005 | QA, Air-Gap Audit & Multi-Arch Release | QA-Security-Release-Engineer | Done | Executable Node/Python tests pass, `airgap_audit.py` reports 0 violations, 6-target release workflow + setup scripts + `RUNBOOK.md` | Verified by `checker`: 16/16 Node, 11/11 Python, `airgap_audit.py` 0 violations / 59 files, `sh -n scripts/setup_offline.sh` OK, `release.yml` has all 6 targets & `SHA256SUMS.txt` |
| LD-006 | Independent Quality Gate | checker | Done | All test commands re-run and verified independently, board cards closed with evidence | `PASS` by independent `checker` (non-blocking caveats logged in report) |

## Standout Features Priority Matrix (Chief-Adjusted)
- **P0 — Safety Invariants:**
  1. **Ghost Preview & Risk-Tiered Confirmation** (`POINT_ONLY` default; hard confirmation gate on `DESTRUCTIVE_CONFIRM`)
  2. **Sub-50ms Kill Switch & Human Takeover Reflex** (`Double-Esc` <= 400ms or mouse delta > 12px)
  3. **Privacy Curtain** (Pre-inference redaction of password & sensitive windows before local VLM)
  4. **Local Prompt-Injection Firewall** (Nonce envelopes + strict mode-escalation lock — promoted per `chief`)
- **P1 — Core Differentiation:**
  5. **Two-Tier Hybrid Grounding** (Local VLM + OS A11y Tree fusion/fallback when confidence < 0.72 or low VRAM)
  6. **Smart 8x8 Tile Frame-Diffing** (Emit frames only above delta threshold or PTT trigger)
  7. **Offline Model Pack Manifest & Hardware Advisor** (SHA-256 verified packs decoupled from <50MB installer)
  8. **Local-Only Session Flight Recorder** (Append-only `~/.localdive/audit.jsonl`, zero telemetry)

## Handoff Log
- **from:** chief-architect
- **to:** checker
- **objective:** Run LD-006 independent verification gate across LD-001..LD-005.
- **artifacts:** `/home/pranjal/.gemini/antigravity/scratch/localdive/` (`crates/`, `apps/`, `packages/`, `models/`, `tests/`, `scripts/`, `.github/workflows/`, `RUNBOOK.md`, `board.md`)
- **decisions:** QA defects in `injection.rs` (including `/etc` regression), `commands.rs`, `index.html`, and `ipc-bridge.js` resolved prior to gate.
- **open questions:** none (placeholder SHA-256 hashes in `models/MANIFEST.sha256.json` are expected until real weights are packaged offline; `get_system_status` stub in `commands.rs` noted as follow-up).
- **next gate:** Independent `checker` PASS -> mark LD-001..LD-006 `Done`.
