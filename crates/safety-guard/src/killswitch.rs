use std::fmt;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Instant;

use core_contracts::{LocalDiveError, Result};
use parking_lot::Mutex;
use serde::{Deserialize, Serialize};

/// Default window for global Double-Esc emergency halt (ms).
pub const DEFAULT_DOUBLE_ESC_WINDOW_MS: u64 = 400;

/// Default physical cursor Euclidean delta (px) triggering the Human Takeover Reflex.
pub const DEFAULT_MOUSE_TAKEOVER_DELTA_PX: f64 = 12.0;

/// Maximum allowable latency budget for kill switch engagement (ms).
pub const KILL_SWITCH_LATENCY_BUDGET_MS: f64 = 50.0;

/// Reason the kill switch was engaged.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum KillSwitchReason {
    DoubleEscape,
    HumanTakeoverMouse,
    ManualTrigger,
    EmergencyApi,
}

impl fmt::Display for KillSwitchReason {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::DoubleEscape => write!(f, "double_escape"),
            Self::HumanTakeoverMouse => write!(f, "human_takeover_mouse"),
            Self::ManualTrigger => write!(f, "manual_trigger"),
            Self::EmergencyApi => write!(f, "emergency_api"),
        }
    }
}

/// Emitted immediately when the kill switch transitions from disarmed to engaged.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct KillSwitchEvent {
    pub reason: KillSwitchReason,
    pub triggered_at_ms: u64,
    pub trigger_latency_ms: f64,
    pub detail: String,
}

/// Protected mutable metadata accompanying the atomic kill switch flag.
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct KillSwitchState {
    pub last_esc_ms: Option<u64>,
    pub last_agent_cursor: Option<(i32, i32)>,
    pub agent_active: bool,
    pub trigger_reason: Option<KillSwitchReason>,
    pub trigger_detail: Option<String>,
    pub trigger_latency_ms: Option<f64>,
    pub triggered_at_ms: Option<u64>,
}

/// Atomic, sub-50ms Kill Switch and Human Takeover Reflex.
///
/// The hot path (`is_engaged` / `check_or_err` when clear) executes a single
/// lock-free `AtomicBool::load(Ordering::SeqCst)`.
pub struct KillSwitch {
    engaged: AtomicBool,
    state: Mutex<KillSwitchState>,
    double_esc_window_ms: u64,
    mouse_takeover_delta_px: f64,
}

impl Default for KillSwitch {
    fn default() -> Self {
        Self::new()
    }
}

impl KillSwitch {
    pub fn new() -> Self {
        Self::with_thresholds(
            DEFAULT_DOUBLE_ESC_WINDOW_MS,
            DEFAULT_MOUSE_TAKEOVER_DELTA_PX,
        )
    }

    pub fn with_thresholds(double_esc_window_ms: u64, mouse_takeover_delta_px: f64) -> Self {
        Self {
            engaged: AtomicBool::new(false),
            state: Mutex::new(KillSwitchState::default()),
            double_esc_window_ms,
            mouse_takeover_delta_px,
        }
    }

    pub fn double_esc_window_ms(&self) -> u64 {
        self.double_esc_window_ms
    }

    pub fn mouse_takeover_delta_px(&self) -> f64 {
        self.mouse_takeover_delta_px
    }

    /// Marks whether the agent is actively driving input/inference.
    pub fn set_agent_active(&self, active: bool) {
        let mut guard = self.state.lock();
        guard.agent_active = active;
        if !active {
            guard.last_agent_cursor = None;
        }
    }

    /// Updates the last expected physical cursor coordinates produced by the agent.
    pub fn set_agent_cursor(&self, cursor: Option<(i32, i32)>) {
        let mut guard = self.state.lock();
        guard.last_agent_cursor = cursor;
    }

    /// Processes a global `Escape` key press timestamped at `now_ms`.
    /// Triggers the kill switch if two `Esc` presses arrive within `double_esc_window_ms`.
    pub fn on_escape_press(&self, now_ms: u64) -> Option<KillSwitchEvent> {
        let started = Instant::now();
        let mut guard = self.state.lock();

        if let Some(prev_ms) = guard.last_esc_ms {
            if now_ms >= prev_ms && now_ms - prev_ms <= self.double_esc_window_ms {
                let delta_ms = now_ms - prev_ms;
                let detail = format!(
                    "Double-Esc detected ({delta_ms}ms <= {}ms)",
                    self.double_esc_window_ms
                );
                return self.engage_locked(
                    &mut guard,
                    KillSwitchReason::DoubleEscape,
                    detail,
                    now_ms,
                    started,
                );
            }
        }

        guard.last_esc_ms = Some(now_ms);
        None
    }

    /// Evaluates physical mouse movement for the Human Takeover Reflex.
    ///
    /// While `agent_target` is provided or `agent_active` is true, if the Euclidean
    /// delta from the reference cursor exceeds `mouse_takeover_delta_px` (default `12.0` px),
    /// the kill switch engages atomically.
    pub fn on_physical_mouse_move(
        &self,
        cursor_x: i32,
        cursor_y: i32,
        agent_target: Option<(i32, i32)>,
        now_ms: u64,
    ) -> Option<KillSwitchEvent> {
        let started = Instant::now();
        if self.engaged.load(Ordering::SeqCst) {
            return None;
        }

        let mut guard = self.state.lock();
        if self.engaged.load(Ordering::SeqCst) {
            return None;
        }

        let active = guard.agent_active || agent_target.is_some();
        if !active {
            return None;
        }

        let reference = agent_target.or(guard.last_agent_cursor);
        match reference {
            Some((ref_x, ref_y)) => {
                let dx = (cursor_x - ref_x) as f64;
                let dy = (cursor_y - ref_y) as f64;
                let delta_px = dx.hypot(dy);

                if delta_px > self.mouse_takeover_delta_px {
                    let detail = format!(
                        "Physical mouse takeover ({delta_px:.2}px > {:.2}px from ({ref_x},{ref_y}) to ({cursor_x},{cursor_y}))",
                        self.mouse_takeover_delta_px
                    );
                    self.engage_locked(
                        &mut guard,
                        KillSwitchReason::HumanTakeoverMouse,
                        detail,
                        now_ms,
                        started,
                    )
                } else {
                    None
                }
            }
            None => {
                guard.last_agent_cursor = Some((cursor_x, cursor_y));
                None
            }
        }
    }

    /// Manually engages the kill switch (e.g., from UI button or emergency IPC command).
    pub fn engage(
        &self,
        reason: KillSwitchReason,
        detail: impl Into<String>,
        now_ms: u64,
    ) -> Option<KillSwitchEvent> {
        let started = Instant::now();
        let mut guard = self.state.lock();
        self.engage_locked(&mut guard, reason, detail.into(), now_ms, started)
    }

    fn engage_locked(
        &self,
        guard: &mut KillSwitchState,
        reason: KillSwitchReason,
        detail: String,
        now_ms: u64,
        started: Instant,
    ) -> Option<KillSwitchEvent> {
        // Engage atomic flag first so all concurrent threads abort immediately.
        let was_engaged = self.engaged.swap(true, Ordering::SeqCst);
        let latency_ms = started.elapsed().as_secs_f64() * 1000.0;

        guard.agent_active = false;
        guard.last_esc_ms = None;

        if was_engaged {
            return None;
        }

        guard.trigger_reason = Some(reason);
        guard.trigger_detail = Some(detail.clone());
        guard.trigger_latency_ms = Some(latency_ms);
        guard.triggered_at_ms = Some(now_ms);

        Some(KillSwitchEvent {
            reason,
            triggered_at_ms: now_ms,
            trigger_latency_ms: latency_ms,
            detail,
        })
    }

    /// Lock-free check of whether the kill switch is currently engaged.
    #[inline]
    pub fn is_engaged(&self) -> bool {
        self.engaged.load(Ordering::SeqCst)
    }

    /// Returns `Ok(())` if clear, or `LocalDiveError::KillSwitchEngaged` if halted.
    pub fn check_or_err(&self) -> Result<()> {
        if !self.engaged.load(Ordering::SeqCst) {
            return Ok(());
        }
        let guard = self.state.lock();
        let reason = guard
            .trigger_reason
            .map(|r| r.to_string())
            .unwrap_or_else(|| "engaged".to_string());
        let latency_ms = guard.trigger_latency_ms.unwrap_or(0.0);
        Err(LocalDiveError::KillSwitchEngaged { reason, latency_ms })
    }

    /// Explicit user reset only. Clears engaged state and transient tracking metadata.
    pub fn reset(&self) {
        let mut guard = self.state.lock();
        *guard = KillSwitchState::default();
        self.engaged.store(false, Ordering::SeqCst);
    }

    /// Returns a cloned snapshot of the current kill switch state for diagnostics/UI.
    pub fn snapshot(&self) -> KillSwitchState {
        self.state.lock().clone()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn double_esc_within_window_triggers_under_50ms() {
        let ks = KillSwitch::new();
        assert!(ks.on_escape_press(1_000).is_none());
        assert!(!ks.is_engaged());

        let event = ks
            .on_escape_press(1_350)
            .expect("second Esc within 400ms must engage kill switch");
        assert_eq!(event.reason, KillSwitchReason::DoubleEscape);
        assert!(event.trigger_latency_ms < KILL_SWITCH_LATENCY_BUDGET_MS);
        assert!(ks.is_engaged());
        assert!(matches!(
            ks.check_or_err(),
            Err(LocalDiveError::KillSwitchEngaged { .. })
        ));
    }

    #[test]
    fn double_esc_outside_window_does_not_trigger() {
        let ks = KillSwitch::new();
        assert!(ks.on_escape_press(1_000).is_none());
        assert!(ks.on_escape_press(1_401).is_none());
        assert!(!ks.is_engaged());
        assert!(ks.check_or_err().is_ok());
    }

    #[test]
    fn double_esc_non_monotonic_timestamp_does_not_underflow() {
        let ks = KillSwitch::new();
        assert!(ks.on_escape_press(2_000).is_none());
        assert!(ks.on_escape_press(1_900).is_none());
        assert!(!ks.is_engaged());
    }

    #[test]
    fn mouse_takeover_reflex_triggers_above_threshold() {
        let ks = KillSwitch::new();
        ks.set_agent_active(true);

        // Exactly 12.0 px should NOT trigger.
        assert!(ks
            .on_physical_mouse_move(112, 100, Some((100, 100)), 500)
            .is_none());
        assert!(!ks.is_engaged());

        // > 12.0 px (13 px) MUST trigger.
        let event = ks
            .on_physical_mouse_move(113, 100, Some((100, 100)), 505)
            .expect("delta > 12px must trigger takeover reflex");
        assert_eq!(event.reason, KillSwitchReason::HumanTakeoverMouse);
        assert!(event.trigger_latency_ms < KILL_SWITCH_LATENCY_BUDGET_MS);
        assert!(ks.is_engaged());
    }

    #[test]
    fn mouse_move_when_idle_does_not_trigger() {
        let ks = KillSwitch::new();
        assert!(ks.on_physical_mouse_move(500, 500, None, 100).is_none());
        assert!(!ks.is_engaged());
    }

    #[test]
    fn explicit_reset_disarms_kill_switch() {
        let ks = KillSwitch::new();
        assert!(ks
            .engage(KillSwitchReason::ManualTrigger, "user clicked halt", 42)
            .is_some());
        assert!(ks.is_engaged());

        ks.reset();
        assert!(!ks.is_engaged());
        assert!(ks.check_or_err().is_ok());
        assert!(ks.snapshot().trigger_reason.is_none());
    }
}
