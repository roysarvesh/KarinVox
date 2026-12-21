# KarinVox v1.3.0 — Native PyQt5 Desktop App

A 100% air-gapped, native **PyQt5** desktop command bar and click-through screen overlay inspired by `saadkamal/opensky` (NOT a browser product).

## Files

- `core_engine.py` — Self-contained offline desktop engine:
  - **Deterministic local verbs:** `open <app>`, `scroll up|down [n]`, `type <text>`, `click [x,y|target]`, `highlight <target>`, `label`, `quit`/`stop`
  - **Offline STT:** `arecord` mic capture with real RMS / peak dBFS & `voice_detected` + `faster-whisper` (`base.en`, `device="cpu"`, `compute_type="int8"`, `local_files_only=True`)
  - **Screen capture:** `mss` with graceful headless fallback
  - **X11 input injection:** `python-xlib` (`xtest`), strictly gated by `POINT_ONLY`, `DESTRUCTIVE_CONFIRM`, and `KillSwitch` (supports `dry_run=True` for tests)
  - **Optional Ollama planner:** loopback-only (`http://127.0.0.1:11434`)
  - **P0 safety layer:** `PromptInjectionFirewall`, `KillSwitch` (`Double-Esc <= 400ms`), `PrivacyCurtain`, append-only `FlightRecorder` (`KARINVOX_AUDIT_PATH` or `~/.localdive/audit.jsonl`)
- `overlay_window.py` — Fullscreen transparent click-through **PyQt5** overlay (`Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool | Qt.WA_TranslucentBackground | Qt.WA_TransparentForMouseEvents`) drawing corner brackets, pulsing ring, dashed guide arrow, numbered labels, privacy curtain border, and color-coded Ghost Preview risk pill (`SAFE_READ` emerald, `LOCAL_MUTATE` amber, `DESTRUCTIVE_CONFIRM` crimson).
- `karinvox_app.py` — Floating always-on-top draggable dark-glassmorphism Command Bar with Live Voice Test meter, `POINT_ONLY`/`ACT` toggle, `CURTAIN` toggle, `2×ESC` kill switch, native `DESTRUCTIVE_CONFIRM` modal (`QMessageBox`), system tray icon (`QSystemTrayIcon`), and headless `--self-test` mode.

## Usage

```bash
# Run headless verification (zero $DISPLAY required)
python3 apps/native/karinvox_app.py --self-test

# Launch the native desktop app (requires X11 $DISPLAY)
python3 apps/native/karinvox_app.py
```

## Shortcuts & Safety Invariants

- **Default mode:** `POINT_ONLY` (mutating verbs are downgraded to visual Ghost Preview highlights; no X11 input is injected).
- **`ACT` mode:** Enables `python-xlib` injection for non-destructive verbs only; destructive verbs (`delete`, `remove`, `rm -rf`, `format`, `transfer`, etc.) require explicit confirmation via native `QMessageBox` (`DESTRUCTIVE_CONFIRM`).
- **Kill Switch (`Double-Esc <= 400ms`):** Immediately engages kill switch, clears the overlay, and blocks all further execution until explicitly reset (`RESET KILL` button or tray menu).
- **Privacy Curtain:** Enabled by default; draws subtle emerald border and redacts secret patterns in audit logs.
- **Audit Log:** Append-only JSONL written to `$KARINVOX_AUDIT_PATH` or `~/.localdive/audit.jsonl`.
- **100% Offline:** Strictly loopback (`127.0.0.1`) for optional Ollama and `local_files_only=True` for `faster-whisper`. Zero external URLs, CDNs, or telemetry.
