use std::sync::atomic::Ordering;

use core_contracts::{ExecutionMode, IpcEventName};
use safety_guard::{AuditEntryBuilder, AuditEventKind};
use serde_json::json;
use tauri::{AppHandle, Manager};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

use crate::commands::{
    emit_envelope, now_ms, record_and_emit_audit, set_overlay_interactive, AppState,
};

/// Registers LocalDive global hotkeys:
/// - `Cmd/Ctrl + Shift + Space`: toggle floating command bar visibility
/// - `Escape` (double press within `400ms`): atomic kill switch + clear overlay
pub fn register_hotkeys(app: &AppHandle) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let toggle_shortcut = Shortcut::new(Some(Modifiers::SUPER | Modifiers::SHIFT), Code::Space);
    #[cfg(not(target_os = "macos"))]
    let toggle_shortcut = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::Space);

    let esc_shortcut = Shortcut::new(None, Code::Escape);

    let toggle_for_cb = toggle_shortcut;
    let esc_for_cb = esc_shortcut;

    app.global_shortcut()
        .on_shortcut(toggle_shortcut, move |app, shortcut, event| {
            if event.state == ShortcutState::Pressed && shortcut == &toggle_for_cb {
                toggle_command_bar(app);
            }
        })
        .map_err(|e| format!("Failed to register toggle hotkey: {e}"))?;

    app.global_shortcut()
        .on_shortcut(esc_shortcut, move |app, shortcut, event| {
            if event.state == ShortcutState::Pressed && shortcut == &esc_for_cb {
                handle_escape_press(app);
            }
        })
        .map_err(|e| format!("Failed to register Escape kill-switch listener: {e}"))?;

    Ok(())
}

fn toggle_command_bar(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("command-bar") {
        let is_visible = win.is_visible().unwrap_or(false);
        if is_visible {
            let _ = win.hide();
        } else {
            let _ = win.show();
            let _ = win.set_focus();
        }
    }
}

/// Evaluates atomic Double-Esc (400ms window) using `safety_guard::KillSwitch`.
/// Immediately clears pending actions, reverts mode to `POINT_ONLY`, clears overlay,
/// and emits `killswitch:triggered` + `overlay:clear`.
pub fn handle_escape_press(app: &AppHandle) {
    let state = app.state::<AppState>();
    if let Some(ks_event) = state.kill_switch.on_escape_press(now_ms()) {
        *state.pending_action.lock() = None;
        *state.mode.lock() = ExecutionMode::PointOnly;
        state.ptt_active.store(false, Ordering::SeqCst);
        set_overlay_interactive(app, false);

        emit_envelope(app, IpcEventName::OverlayClear, json!({ "reason": "double_esc" }));
        emit_envelope(
            app,
            IpcEventName::KillSwitchTriggered,
            json!({
                "reason": "double_esc",
                "latency_ms": ks_event.trigger_latency_ms
            }),
        );
        emit_envelope(
            app,
            IpcEventName::PipelineStatus,
            json!({
                "stage": "ABORTED",
                "message": format!("Double-Esc kill switch engaged in {:.2}ms", ks_event.trigger_latency_ms)
            }),
        );

        record_and_emit_audit(
            app,
            &state,
            AuditEntryBuilder::new(
                AuditEventKind::KillSwitchTriggered,
                ExecutionMode::PointOnly,
                format!("Double-Esc engaged in {:.2}ms", ks_event.trigger_latency_ms),
            ),
            "killswitch",
            &format!("ABORTED via double_esc in {:.2}ms", ks_event.trigger_latency_ms),
        );
    }
}
