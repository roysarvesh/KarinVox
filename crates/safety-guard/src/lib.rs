pub mod airgap;
pub mod audit;
pub mod injection;
pub mod killswitch;

pub use airgap::{AirGapGuard, ALLOWED_LOOPBACK_HOSTS, ALLOWED_SCHEME};
pub use audit::{AuditEntry, AuditEntryBuilder, AuditEventKind, FlightRecorder, GENESIS_HASH};
pub use injection::{
    NonceEnvelope, PromptInjectionFirewall, SanitizationReport, UNTRUSTED_DATA_TAG,
};
pub use killswitch::{
    KillSwitch, KillSwitchEvent, KillSwitchReason, KillSwitchState,
    DEFAULT_DOUBLE_ESC_WINDOW_MS, DEFAULT_MOUSE_TAKEOVER_DELTA_PX, KILL_SWITCH_LATENCY_BUDGET_MS,
};
