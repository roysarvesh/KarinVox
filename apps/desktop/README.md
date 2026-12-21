# LocalDive Desktop App (Tauri v2)

A lightweight (`< 50MB`), 100% offline, zero-CDN desktop shell combining:
- **`command-bar` window:** Frameless, transparent, always-on-top floating bar with mode toggle (`POINT_ONLY` default, `ACT` with confirmation banner), Push-to-Talk waveform indicator, Privacy Curtain toggle, Setup Wizard trigger, and Flight Recorder drawer.
- **`overlay` window:** Fullscreen transparent click-through canvas (`ignoreCursorEvents: true`) scaled by `devicePixelRatio` for bounding boxes, pulsing highlight rings, curved guide arrows, and **Ghost Preview** risk badges.

## Content Security Policy
`index.html` and `src-tauri/tauri.conf.json` restrict `connect-src` strictly to loopback (`http://127.0.0.1:*`, `http://localhost:*`, `http://[::1]:*`) and load zero external scripts, fonts, or stylesheets.

## Locked IPC Surface
- **Commands:** `get_system_status`, `list_displays`, `set_execution_mode`, `submit_prompt`, `toggle_ptt`, `confirm_pending_action`, `trigger_kill_switch`, `verify_local_models`, `update_privacy_curtain`
- **Events:** `overlay:render_action`, `overlay:clear`, `killswitch:triggered`, `ptt:transcript`, `pipeline:status`, `audit:entry`

## Shortcuts
- `Cmd/Ctrl + Shift + Space` — toggle floating command bar
- `Double-Esc` (`<= 400ms`) — engage instant kill switch & clear overlay

## Syntax Check
```bash
node --check apps/desktop/src/main.js
node --check apps/desktop/src/ipc-bridge.js
```

## Standalone Preview
When opened outside Tauri, `src/ipc-bridge.js` falls back to a deterministic offline demo runtime exposing the exact same 9 commands, 6 events, and hardened loopback validator.
