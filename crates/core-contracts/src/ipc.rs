use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::grounding::ExecutionMode;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum IpcEventName {
    #[serde(rename = "overlay:render_action")]
    OverlayRenderAction,
    #[serde(rename = "overlay:clear")]
    OverlayClear,
    #[serde(rename = "killswitch:triggered")]
    KillSwitchTriggered,
    #[serde(rename = "ptt:transcript")]
    PttTranscript,
    #[serde(rename = "pipeline:status")]
    PipelineStatus,
    #[serde(rename = "audit:entry")]
    AuditEntry,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct IpcEventEnvelope {
    pub event: IpcEventName,
    pub timestamp_ms: u64,
    pub payload: Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LocalEndpointsStatus {
    pub ollama: bool,
    pub llama_cpp: bool,
    pub whisper_cpp: bool,
    pub piper_tts: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HardwareStatus {
    pub ram_gb: f64,
    pub vram_gb: f64,
    pub recommended_tier: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PermissionsStatus {
    pub screen_capture: bool,
    pub accessibility: bool,
    pub input_injection: bool,
    pub microphone: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SystemStatus {
    pub mode: ExecutionMode,
    pub kill_switch_engaged: bool,
    pub air_gap_enforced: bool,
    pub privacy_curtain_enabled: bool,
    pub local_endpoints: LocalEndpointsStatus,
    pub hardware: HardwareStatus,
    pub permissions: PermissionsStatus,
}
