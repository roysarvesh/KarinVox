#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod commands;
mod hotkeys;

use commands::AppState;
use tauri::Manager;

fn main() {
    tauri::Builder::default()
        .manage(AppState::new())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .setup(|app| {
            // Enforce click-through transparency on the fullscreen overlay window.
            if let Some(overlay) = app.get_webview_window("overlay") {
                let _ = overlay.set_ignore_cursor_events(true);
                let _ = overlay.set_always_on_top(true);
            }

            if let Some(bar) = app.get_webview_window("command-bar") {
                let _ = bar.set_always_on_top(true);
            }

            // Register global command-bar toggle and atomic Double-Esc kill switch.
            let handle = app.handle().clone();
            if let Err(err) = hotkeys::register_hotkeys(&handle) {
                eprintln!("LocalDive warning: global shortcut registration skipped: {err}");
            }

            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::get_system_status,
            commands::list_displays,
            commands::set_execution_mode,
            commands::submit_prompt,
            commands::toggle_ptt,
            commands::confirm_pending_action,
            commands::trigger_kill_switch,
            commands::verify_local_models,
            commands::update_privacy_curtain,
        ])
        .run(tauri::generate_context!())
        .expect("error while running LocalDive Tauri application");
}
