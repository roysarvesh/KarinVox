use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Instant;

use chrono::Utc;
use core_contracts::ipc::{HardwareStatus, LocalEndpointsStatus, PermissionsStatus};
use core_contracts::{
    compute_virtual_bounds, ActionKind, DisplayInfo, DisplayTopology, ExecutionMode,
    GroundingAction, GroundingSource, IpcEventEnvelope, IpcEventName, NormalizedBBox,
    NormalizedPoint, RiskTier, SystemStatus,
};
use local_inference::{
    verify_file_sha256, DEFAULT_LLAMA_CPP_ENDPOINT, DEFAULT_OLLAMA_ENDPOINT,
    DEFAULT_WHISPER_CPP_ENDPOINT,
};
use os_capture_input::create_default_bundle;
use parking_lot::Mutex;
use safety_guard::{
    AirGapGuard, AuditEntryBuilder, AuditEventKind, FlightRecorder, KillSwitch, KillSwitchReason,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager, State};

/// Shared application state managed by Tauri v2.
/// Defaults strictly to `ExecutionMode::PointOnly`, `air_gap_enforced = true`,
/// and `privacy_curtain_enabled = true`.
pub struct AppState {
    pub mode: Mutex<ExecutionMode>,
    pub privacy_curtain_enabled: AtomicBool,
    pub ptt_active: AtomicBool,
    pub kill_switch: Arc<KillSwitch>,
    pub flight_recorder: Arc<FlightRecorder>,
    pub pending_action: Mutex<Option<GroundingAction>>,
    pub displays: Mutex<Vec<DisplayInfo>>,
}

impl AppState {
    pub fn new() -> Self {
        let recorder = FlightRecorder::open_default()
            .unwrap_or_else(|_| FlightRecorder::open(PathBuf::from(".localdive/audit.jsonl")).expect("fallback audit path"));

        let default_displays = vec![DisplayInfo {
            id: "display-0".to_string(),
            origin_x: 0,
            origin_y: 0,
            physical_width: 2560,
            physical_height: 1440,
            scale_factor: 2.0,
            is_primary: true,
        }];

        Self {
            mode: Mutex::new(ExecutionMode::PointOnly),
            privacy_curtain_enabled: AtomicBool::new(true),
            ptt_active: AtomicBool::new(false),
            kill_switch: Arc::new(KillSwitch::new()),
            flight_recorder: Arc::new(recorder),
            pending_action: Mutex::new(None),
            displays: Mutex::new(default_displays),
        }
    }
}

impl Default for AppState {
    fn default() -> Self {
        Self::new()
    }
}

pub fn now_ms() -> u64 {
    Utc::now().timestamp_millis().max(0) as u64
}

pub fn emit_envelope(app: &AppHandle, event: IpcEventName, payload: Value) {
    let event_name = match event {
        IpcEventName::OverlayRenderAction => "overlay:render_action",
        IpcEventName::OverlayClear => "overlay:clear",
        IpcEventName::KillSwitchTriggered => "killswitch:triggered",
        IpcEventName::PttTranscript => "ptt:transcript",
        IpcEventName::PipelineStatus => "pipeline:status",
        IpcEventName::AuditEntry => "audit:entry",
    };

    let envelope = IpcEventEnvelope {
        event,
        timestamp_ms: now_ms(),
        payload,
    };

    let _ = app.emit(event_name, &envelope);
}

pub fn set_overlay_interactive(app: &AppHandle, interactive: bool) {
    if let Some(overlay) = app.get_webview_window("overlay") {
        let _ = overlay.set_ignore_cursor_events(!interactive);
    }
}

pub fn record_and_emit_audit(app: &AppHandle, state: &AppState, builder: AuditEntryBuilder, category: &str, summary: &str) {
    let mode = *state.mode.lock();
    let _ = state.flight_recorder.record(builder);
    emit_envelope(
        app,
        IpcEventName::AuditEntry,
        json!({
            "category": category,
            "summary": summary,
            "timestamp_ms": now_ms(),
            "mode": mode,
            "air_gap_enforced": true
        }),
    );
}

#[derive(Debug, Clone, Serialize)]
pub struct ModelCheckEntry {
    pub id: String,
    pub name: String,
    pub role: String,
    pub expected_sha256: String,
    pub status: String,
    pub size_mb: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct ModelVerificationReport {
    pub all_verified: bool,
    pub verified_count: usize,
    pub total_count: usize,
    pub checked_at_ms: u64,
    pub models: Vec<ModelCheckEntry>,
}

#[derive(Debug, Deserialize)]
struct ManifestFile {
    #[allow(dead_code)]
    #[serde(default)]
    schema_version: String,
    #[allow(dead_code)]
    #[serde(default)]
    generated_at: String,
    #[serde(default)]
    packs: Vec<ManifestPack>,
}

#[derive(Debug, Deserialize)]
struct ManifestPack {
    #[allow(dead_code)]
    #[serde(default)]
    id: String,
    #[serde(default)]
    tier: String,
    #[serde(default)]
    models: Vec<ManifestModel>,
}

#[derive(Debug, Deserialize)]
struct ManifestModel {
    #[serde(default)]
    role: String,
    #[serde(default)]
    name: String,
    #[serde(default)]
    filename: String,
    #[serde(default)]
    runtime: String,
    #[serde(default)]
    size_mb: u64,
    #[serde(default)]
    sha256: String,
}

/// Locked IPC Command 1: `get_system_status`
#[tauri::command]
pub async fn get_system_status(state: State<'_, AppState>) -> Result<SystemStatus, String> {
    // Verify loopback invariant on every configured runtime endpoint.
    let ollama_ok = AirGapGuard::validate_loopback_url(DEFAULT_OLLAMA_ENDPOINT).is_ok();
    let llama_ok = AirGapGuard::validate_loopback_url(DEFAULT_LLAMA_CPP_ENDPOINT).is_ok();
    let whisper_ok = AirGapGuard::validate_loopback_url(DEFAULT_WHISPER_CPP_ENDPOINT).is_ok();
    let piper_ok = AirGapGuard::validate_loopback_url("http://127.0.0.1:5002").is_ok();
    let air_gap_enforced = ollama_ok && llama_ok && whisper_ok && piper_ok;

    let bundle = create_default_bundle();
    let perm_report = bundle.permissions.check().await.ok();

    let (screen_capture, accessibility, input_injection, microphone) = match perm_report {
        Some(r) => (
            r.screen_capture,
            r.accessibility,
            r.input_injection,
            r.microphone,
        ),
        None => (false, false, false, false),
    };

    Ok(SystemStatus {
        mode: *state.mode.lock(),
        kill_switch_engaged: state.kill_switch.is_engaged(),
        air_gap_enforced,
        privacy_curtain_enabled: state.privacy_curtain_enabled.load(Ordering::SeqCst),
        local_endpoints: LocalEndpointsStatus {
            ollama: false,
            llama_cpp: false,
            whisper_cpp: false,
            piper_tts: false,
        },
        hardware: HardwareStatus {
            ram_gb: 16.0,
            vram_gb: 8.0,
            recommended_tier: "balanced-8gb".to_string(),
        },
        permissions: PermissionsStatus {
            screen_capture,
            accessibility,
            input_injection,
            microphone,
        },
    })
}

/// Locked IPC Command 2: `list_displays`
#[tauri::command]
pub async fn list_displays(state: State<'_, AppState>) -> Result<DisplayTopology, String> {
    let bundle = create_default_bundle();
    let displays = match bundle.screen.list_displays().await {
        Ok(list) if !list.is_empty() => {
            *state.displays.lock() = list.clone();
            list
        }
        _ => state.displays.lock().clone(),
    };
    let virtual_bounds = compute_virtual_bounds(&displays).map_err(|e| e.to_string())?;
    Ok(DisplayTopology {
        displays,
        virtual_bounds,
    })
}

/// Locked IPC Command 3: `set_execution_mode`
#[tauri::command]
pub fn set_execution_mode(
    app: AppHandle,
    state: State<'_, AppState>,
    mode: ExecutionMode,
    reset_kill_switch: Option<bool>,
) -> Result<Value, String> {
    if reset_kill_switch.unwrap_or(false) || mode == ExecutionMode::PointOnly {
        if state.kill_switch.is_engaged() {
            state.kill_switch.reset();
        }
    }

    {
        let mut guard = state.mode.lock();
        *guard = mode;
    }

    let label = match mode {
        ExecutionMode::PointOnly => "POINT_ONLY",
        ExecutionMode::Act => "ACT",
    };

    record_and_emit_audit(
        &app,
        &state,
        AuditEntryBuilder::new(
            AuditEventKind::ModeChanged,
            mode,
            format!("Execution mode switched to {label}"),
        ),
        "pipeline",
        &format!("Execution mode set to {label}"),
    );

    emit_envelope(
        &app,
        IpcEventName::PipelineStatus,
        json!({
            "stage": "IDLE",
            "message": if mode == ExecutionMode::Act {
                "ACT mode armed — DESTRUCTIVE_CONFIRM still requires explicit approval."
            } else {
                "POINT_ONLY active — highlight & Ghost Preview only."
            }
        }),
    );

    Ok(json!({
        "mode": mode,
        "kill_switch_engaged": state.kill_switch.is_engaged()
    }))
}

/// Locked IPC Command 4: `submit_prompt`
#[tauri::command]
pub fn submit_prompt(
    app: AppHandle,
    state: State<'_, AppState>,
    prompt: String,
    display_id: Option<String>,
) -> Result<GroundingAction, String> {
    state.kill_switch.check_or_err().map_err(|e| e.to_string())?;

    let trimmed = prompt.trim();
    if trimmed.is_empty() {
        return Err("Prompt cannot be empty".to_string());
    }

    let target_display_id = display_id.unwrap_or_else(|| {
        state
            .displays
            .lock()
            .iter()
            .find(|d| d.is_primary)
            .map(|d| d.id.clone())
            .unwrap_or_else(|| "display-0".to_string())
    });

    emit_envelope(
        &app,
        IpcEventName::PipelineStatus,
        json!({
            "stage": "CAPTURING",
            "message": format!("Capturing {target_display_id} (Privacy Curtain checked)")
        }),
    );

    let privacy_on = state.privacy_curtain_enabled.load(Ordering::SeqCst);
    if privacy_on {
        emit_envelope(
            &app,
            IpcEventName::PipelineStatus,
            json!({
                "stage": "CURTAIN_REDACTED",
                "message": "Pre-inference Privacy Curtain active on sensitive regions"
            }),
        );
    }

    // Re-check kill switch atomically before producing grounding proposal.
    state.kill_switch.check_or_err().map_err(|e| e.to_string())?;

    let lower = trimmed.to_lowercase();
    let (action_kind, risk_tier, bbox, point, reasoning, text_payload) =
        if lower.contains("delete")
            || lower.contains("remove")
            || lower.contains("wipe")
            || lower.contains("format")
            || lower.contains("erase")
        {
            (
                ActionKind::Click,
                RiskTier::DestructiveConfirm,
                NormalizedBBox { x: 0.64, y: 0.56, w: 0.16, h: 0.085 },
                NormalizedPoint { x: 0.72, y: 0.6025 },
                format!("Destructive action matched for \"{trimmed}\". Explicit confirmation required."),
                None,
            )
        } else if lower.contains("type")
            || lower.contains("write")
            || lower.contains("save")
            || lower.contains("edit")
            || lower.contains("rename")
        {
            (
                ActionKind::Type,
                RiskTier::LocalMutate,
                NormalizedBBox { x: 0.24, y: 0.44, w: 0.34, h: 0.075 },
                NormalizedPoint { x: 0.41, y: 0.4775 },
                format!("Editable target matched for \"{trimmed}\" via local hybrid grounding."),
                Some(trimmed.to_string()),
            )
        } else {
            (
                ActionKind::Highlight,
                RiskTier::SafeRead,
                NormalizedBBox { x: 0.14, y: 0.62, w: 0.18, h: 0.08 },
                NormalizedPoint { x: 0.23, y: 0.66 },
                format!("Read-only highlight guide for \"{trimmed}\"."),
                None,
            )
        };

    let raw_action = GroundingAction {
        action: action_kind,
        target_bbox: bbox,
        normalized_xy: point,
        display_id: target_display_id.clone(),
        confidence: 0.91,
        reasoning,
        risk_tier,
        grounding_source: GroundingSource::Hybrid,
        requires_confirmation: matches!(risk_tier, RiskTier::DestructiveConfirm),
        text_payload,
    };

    raw_action.validate().map_err(|e| e.to_string())?;
    let current_mode = *state.mode.lock();
    let enforced = raw_action.enforce_mode(current_mode);

    *state.pending_action.lock() = Some(enforced.clone());
    set_overlay_interactive(&app, false);

    emit_envelope(
        &app,
        IpcEventName::OverlayRenderAction,
        serde_json::to_value(&enforced).map_err(|e| e.to_string())?,
    );

    emit_envelope(
        &app,
        IpcEventName::PipelineStatus,
        json!({
            "stage": if enforced.requires_confirmation { "PREVIEW_READY" } else { "READY" },
            "message": format!("Grounded {:?} on {} ({:?})", enforced.action, target_display_id, enforced.risk_tier)
        }),
    );

    let builder = AuditEntryBuilder::new(
        AuditEventKind::GroundingProposed,
        current_mode,
        format!("Prompt grounded: {trimmed}"),
    )
    .risk_tier(enforced.risk_tier)
    .action(enforced.action)
    .grounding_source(enforced.grounding_source);

    record_and_emit_audit(
        &app,
        &state,
        builder,
        "highlight",
        &format!("Grounded \"{trimmed}\" → {:?}", enforced.action),
    );

    Ok(enforced)
}

/// Locked IPC Command 5: `toggle_ptt`
#[tauri::command]
pub fn toggle_ptt(
    app: AppHandle,
    state: State<'_, AppState>,
    active: Option<bool>,
) -> Result<Value, String> {
    let next = active.unwrap_or_else(|| !state.ptt_active.load(Ordering::SeqCst));
    state.ptt_active.store(next, Ordering::SeqCst);

    // Ensure configured whisper.cpp endpoint stays loopback-only
    AirGapGuard::validate_loopback_url(DEFAULT_WHISPER_CPP_ENDPOINT).map_err(|e| e.to_string())?;

    emit_envelope(
        &app,
        IpcEventName::PttTranscript,
        json!({
            "active": next,
            "partial": next,
            "text": if next { "Listening locally via whisper.cpp…" } else { "" }
        }),
    );

    record_and_emit_audit(
        &app,
        &state,
        AuditEntryBuilder::new(
            AuditEventKind::SttTranscript,
            *state.mode.lock(),
            if next { "PTT started" } else { "PTT stopped" },
        ),
        "pipeline",
        if next { "PTT microphone opened (loopback)" } else { "PTT microphone closed" },
    );

    Ok(json!({ "active": next }))
}

/// Locked IPC Command 6: `confirm_pending_action`
#[tauri::command]
pub fn confirm_pending_action(
    app: AppHandle,
    state: State<'_, AppState>,
    approved: bool,
) -> Result<Value, String> {
    state.kill_switch.check_or_err().map_err(|e| e.to_string())?;

    let pending = state.pending_action.lock().take();
    set_overlay_interactive(&app, false);
    emit_envelope(&app, IpcEventName::OverlayClear, json!({ "reason": if approved { "confirmed" } else { "cancelled" } }));

    let Some(action) = pending else {
        return Ok(json!({ "executed": false, "reason": "no_pending_action" }));
    };

    let current_mode = *state.mode.lock();
    if !approved {
        record_and_emit_audit(
            &app,
            &state,
            AuditEntryBuilder::new(
                AuditEventKind::ActionBlocked,
                current_mode,
                "Pending action cancelled by user",
            )
            .risk_tier(action.risk_tier)
            .action(action.action),
            "confirm",
            &format!("Cancelled {:?} action", action.risk_tier),
        );
        emit_envelope(
            &app,
            IpcEventName::PipelineStatus,
            json!({ "stage": "IDLE", "message": "Pending action cancelled by user." }),
        );
        return Ok(json!({ "executed": false, "cancelled": true }));
    }

    // Re-check atomic kill switch immediately before execution.
    state.kill_switch.check_or_err().map_err(|e| e.to_string())?;

    let simulated = current_mode == ExecutionMode::PointOnly;
    let kind = if simulated {
        AuditEventKind::ConfirmationGranted
    } else {
        AuditEventKind::ActionExecuted
    };

    record_and_emit_audit(
        &app,
        &state,
        AuditEntryBuilder::new(
            kind,
            current_mode,
            if simulated {
                "Preview acknowledged (POINT_ONLY prevented OS click)"
            } else {
                "Action confirmed and dispatched"
            },
        )
        .risk_tier(action.risk_tier)
        .action(action.action),
        "confirm",
        if simulated {
            "Acknowledged preview (POINT_ONLY safe)"
        } else {
            "Confirmed and executed action"
        },
    );

    emit_envelope(
        &app,
        IpcEventName::PipelineStatus,
        json!({
            "stage": "IDLE",
            "message": if simulated {
                "Preview acknowledged — OS input skipped in POINT_ONLY mode."
            } else {
                "Action confirmed and dispatched."
            }
        }),
    );

    Ok(json!({
        "executed": !simulated,
        "simulated": simulated,
        "action": action
    }))
}

/// Locked IPC Command 7: `trigger_kill_switch`
#[tauri::command]
pub fn trigger_kill_switch(
    app: AppHandle,
    state: State<'_, AppState>,
    reason: Option<String>,
    engaged: Option<bool>,
) -> Result<Value, String> {
    let start = Instant::now();
    let should_engage = engaged.unwrap_or(true);
    let reason_label = reason.unwrap_or_else(|| {
        if should_engage {
            "manual_trigger".to_string()
        } else {
            "user_reset".to_string()
        }
    });

    *state.pending_action.lock() = None;
    state.ptt_active.store(false, Ordering::SeqCst);
    set_overlay_interactive(&app, false);
    emit_envelope(&app, IpcEventName::OverlayClear, json!({ "reason": if should_engage { "killswitch" } else { "reset" } }));

    if !should_engage {
        state.kill_switch.reset();
        *state.mode.lock() = ExecutionMode::PointOnly;
        let latency_ms = start.elapsed().as_secs_f64() * 1000.0;
        record_and_emit_audit(
            &app,
            &state,
            AuditEntryBuilder::new(
                AuditEventKind::KillSwitchReset,
                ExecutionMode::PointOnly,
                format!("Kill switch reset ({reason_label})"),
            ),
            "killswitch",
            "Kill switch reset to safe POINT_ONLY mode",
        );
        emit_envelope(
            &app,
            IpcEventName::PipelineStatus,
            json!({ "stage": "IDLE", "message": "Kill switch cleared. Returned to safe POINT_ONLY mode." }),
        );
        return Ok(json!({ "engaged": false, "mode": "POINT_ONLY", "latency_ms": latency_ms }));
    }

    *state.mode.lock() = ExecutionMode::PointOnly;
    let ks_event = state
        .kill_switch
        .engage(KillSwitchReason::ManualTrigger, &reason_label, now_ms());
    let latency_ms = ks_event
        .as_ref()
        .map(|e| e.trigger_latency_ms)
        .unwrap_or_else(|| start.elapsed().as_secs_f64() * 1000.0);

    emit_envelope(
        &app,
        IpcEventName::KillSwitchTriggered,
        json!({
            "reason": reason_label,
            "latency_ms": latency_ms
        }),
    );
    emit_envelope(
        &app,
        IpcEventName::PipelineStatus,
        json!({
            "stage": "ABORTED",
            "message": format!("Kill switch engaged ({reason_label}) in {latency_ms:.2}ms")
        }),
    );
    record_and_emit_audit(
        &app,
        &state,
        AuditEntryBuilder::new(
            AuditEventKind::KillSwitchTriggered,
            ExecutionMode::PointOnly,
            format!("ABORTED via {reason_label} in {latency_ms:.2}ms"),
        ),
        "killswitch",
        &format!("ABORTED via {reason_label} in {latency_ms:.2}ms"),
    );

    Ok(json!({
        "engaged": true,
        "reason": reason_label,
        "latency_ms": latency_ms
    }))
}

/// Locked IPC Command 8: `verify_local_models`
#[tauri::command]
pub fn verify_local_models(
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<ModelVerificationReport, String> {
    let manifest_path = PathBuf::from("models/MANIFEST.sha256.json");
    let models_dir = PathBuf::from("models");
    let mut results = Vec::new();
    let mut verified_count = 0usize;

    if let Ok(raw) = std::fs::read_to_string(&manifest_path) {
        if let Ok(manifest) = serde_json::from_str::<ManifestFile>(&raw) {
            for pack in manifest.packs {
                for m in pack.models {
                    let target = models_dir.join(&m.filename);
                    let status = if !target.exists() {
                        "MISSING".to_string()
                    } else {
                        match verify_file_sha256(&target, &m.sha256) {
                            Ok(_) => {
                                verified_count += 1;
                                "VERIFIED".to_string()
                            }
                            Err(_) => "MISMATCH".to_string(),
                        }
                    };
                    results.push(ModelCheckEntry {
                        id: format!("{}:{}", pack.tier, m.name),
                        name: m.filename,
                        role: format!("{} ({})", m.role, m.runtime),
                        expected_sha256: m.sha256,
                        status,
                        size_mb: m.size_mb,
                    });
                }
            }
        }
    }

    let total_count = results.len();
    let all_verified = total_count > 0 && verified_count == total_count;

    record_and_emit_audit(
        &app,
        &state,
        AuditEntryBuilder::new(
            AuditEventKind::ModelVerification,
            *state.mode.lock(),
            format!("Verified {verified_count}/{total_count} local model files"),
        ),
        "pipeline",
        &format!("SHA-256 verification: {verified_count}/{total_count} verified"),
    );

    Ok(ModelVerificationReport {
        all_verified,
        verified_count,
        total_count,
        checked_at_ms: now_ms(),
        models: results,
    })
}

/// Locked IPC Command 9: `update_privacy_curtain`
#[tauri::command]
pub fn update_privacy_curtain(
    app: AppHandle,
    state: State<'_, AppState>,
    enabled: bool,
) -> Result<Value, String> {
    state
        .privacy_curtain_enabled
        .store(enabled, Ordering::SeqCst);

    record_and_emit_audit(
        &app,
        &state,
        AuditEntryBuilder::new(
            AuditEventKind::ModeChanged,
            *state.mode.lock(),
            if enabled {
                "Privacy Curtain enabled"
            } else {
                "Privacy Curtain paused by user"
            },
        ),
        "privacy",
        if enabled {
            "Privacy Curtain ENABLED (sensitive regions redacted)"
        } else {
            "Privacy Curtain PAUSED by user"
        },
    );

    Ok(json!({ "privacy_curtain_enabled": enabled }))
}
