# KarinVox v1.5.0 — Native PyQt5 Desktop App

A 100% air-gapped, native **PyQt5** desktop command bar and click-through screen overlay inspired by `saadkamal/opensky` (NOT a browser product).

## Files

- `core_engine.py` — Self-contained offline desktop engine:
  - **First-run permissions store (`PermissionsManager`):** persists to `$KARINVOX_SETTINGS_PATH` or `~/.localdive/settings.json` (`microphone`, `desktop_app_control`, `screen_observation`, `auto_execute_voice`, `preferred_stt_model`). Auto-enables `ACT` via `apply_permissions_mode()` once `desktop_app_control` and `auto_execute_voice` are granted.
  - **Cross-OS app catalog & discovery (`AppRegistry`):** scans local `/usr/share/applications/*.desktop` + `~/.local/share/applications/*.desktop` and integrates `CrossOsAppCatalog` (`apps/native/app_catalog.py`) covering Linux (APT/Snap/Flatpak/`$PATH`), macOS, Windows, and web-app shortcuts (`youtube`, `gmail`, `github`, etc.).
  - **Compound multi-step commands & natural spoken verbs:** supports `open <app>`, `go to <site>`, `close <app>` (`DESTRUCTIVE_CONFIRM` gated with strict system-process blocklist), `search <query> [on <app>]`, `type <text>`, `scroll up|down [n]`, `click [x,y|target]`, `highlight <target>`, `label`, `stop`, and compound commands (`"open chrome and search weather"`, `"open youtube and search lofi"`, `"open terminal and close calculator"`). If **any** sub-step is destructive, the **entire** compound command requires `DESTRUCTIVE_CONFIRM`.
  - **Zero-lag offline STT (`OfflineSttEngine`):** prefers cached `tiny.en` (`local_files_only=True`, CPU `int8`), falls back to `base.en`, supports background `prewarm()`, and includes **silence-based VAD auto-stop** (`record_until_silence` — stops ~1.2s after trailing silence, max 10s).
  - **Screen capture:** `mss` with graceful headless fallback.
  - **Cross-OS launcher & X11 input injection:** detached `subprocess.Popen` (Linux), `open -a` (macOS), `os.startfile`/`cmd /c start` (Windows), `webbrowser.open` for web shortcuts, and `python-xlib` (`xtest`) — strictly gated by `POINT_ONLY`, `DESTRUCTIVE_CONFIRM`, and `KillSwitch`.
  - **Optional Ollama planner:** loopback-only (`http://127.0.0.1:11434`).
  - **P0 safety layer:** `PromptInjectionFirewall`, `KillSwitch` (`Double-Esc <= 400ms`), `PrivacyCurtain`, append-only `FlightRecorder` (`KARINVOX_AUDIT_PATH` or `~/.localdive/audit.jsonl`).
- `overlay_window.py` — Fullscreen transparent click-through **PyQt5** overlay drawing corner brackets, pulsing ring, dashed guide arrow, numbered labels, privacy curtain border, and color-coded Ghost Preview risk pill (only shown for explicit `highlight` / `label` requests — never blocks action execution with a yellow box!).
- `karinvox_app.py` — Production fixed-width (`640px`) floating command bar with zero horizontal expansion/scrolling, clean stale-text reset on voice recording (no transcript duplication), wrapped multiline transcript & response card, slim voice activity bar (shown only while listening), `Preview`/`Auto Act` toggle, `Privacy` toggle, `Permissions` dialog, background `tiny.en` pre-warm, auto-execute on speech end, system tray icon, and headless `--self-test`.

## Usage

```bash
# Run headless verification (zero $DISPLAY required)
QT_QPA_PLATFORM=offscreen python3 apps/native/karinvox_app.py --self-test

# Launch the native desktop app (requires X11 $DISPLAY)
python3 apps/native/karinvox_app.py
```

## Safety Invariants

- **Default mode:** `Preview` (`POINT_ONLY`) unless `desktop_app_control` permission is granted and `auto_execute_voice` is enabled.
- **`close <app>`:** Always classified as `DESTRUCTIVE_CONFIRM` and requires explicit user confirmation via native `QMessageBox`. Protected system processes (`systemd`, `Xorg`, `Xwayland`, `dbus`, `gnome-shell`, `karinvox`, etc.) can never be targeted.
- **Kill Switch (`Double-Esc <= 400ms`):** Immediately stops voice capture, clears the overlay, and blocks execution until reset.
- **100% Offline:** Strictly loopback (`127.0.0.1`) for optional Ollama and `local_files_only=True` for `faster-whisper`. Zero external URLs, CDNs, or telemetry.
