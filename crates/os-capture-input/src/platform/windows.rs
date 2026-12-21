//! Windows capture/input backend scaffold.
//!
//! Planned native integrations when built with `--features native-windows`:
//! - Screen: `Windows.Graphics.Capture` (DXGI swap-chain / Direct3D11 staging textures)
//! - Audio: `WASAPI` shared-mode loopback/microphone capture
//! - Input: `SendInput` with per-monitor DPI awareness v2 and UIPI elevation checks
//! - Accessibility: `UIAutomation` (`IUIAutomation` tree walk)
//!
//! Under Windows User Interface Privilege Isolation (UIPI), a non-elevated process
//! cannot synthesize input into an elevated (Administrator) foreground window.

use std::sync::Arc;

use async_trait::async_trait;
use core_contracts::{DisplayInfo, LocalDiveError, Result};

use crate::traits::{
    A11yNode, AccessibilityProvider, AudioCapturer, AudioChunk, InputCommand, InputInjector,
    OsCaptureInputBundle, PermissionChecker, PermissionReport, RawFrame, ScreenCapturer,
};

const PLATFORM_NAME: &str = "windows";
const CAPTURE_HINT: &str =
    "Ensure Windows.Graphics.Capture is supported (Windows 10 1903+) and build with `--features native-windows`.";
const INPUT_DPI_UIPI_HINT: &str =
    "Enable Per-Monitor DPI Awareness v2 in the application manifest. Note: UIPI blocks SendInput into elevated windows unless integrity levels match.";
const MICROPHONE_HINT: &str =
    "Enable Microphone access in Settings -> Privacy & security -> Microphone for desktop apps.";
const UIA_HINT: &str =
    "Ensure UIAutomation COM runtime is initialized on an MTA/STA worker thread.";

/// Process elevation metadata captured during Windows UIPI checks.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct WindowsInputContext {
    pub dpi_aware_v2: bool,
    pub process_elevated: bool,
}

impl Default for WindowsInputContext {
    fn default() -> Self {
        Self {
            dpi_aware_v2: false,
            process_elevated: false,
        }
    }
}

fn backend_unavailable(capability: &str, hint: &str) -> LocalDiveError {
    let feature_note = if cfg!(feature = "native-windows") {
        "Native Windows API binding is not yet initialized or lacks required privilege."
    } else {
        "Built without the `native-windows` feature flag."
    };
    LocalDiveError::PermissionDenied {
        platform: PLATFORM_NAME.into(),
        capability: capability.into(),
        remediation: format!("{feature_note} {hint}"),
    }
}

/// Windows `Windows.Graphics.Capture` (DXGI) screen capturer.
#[derive(Debug, Default)]
pub struct WindowsScreenCapturer;

#[async_trait]
impl ScreenCapturer for WindowsScreenCapturer {
    async fn list_displays(&self) -> Result<Vec<DisplayInfo>> {
        Err(backend_unavailable(
            "screen_capture (Windows.Graphics.Capture / DXGI)",
            CAPTURE_HINT,
        ))
    }

    async fn capture_frame(&self, _display_id: &str) -> Result<RawFrame> {
        Err(backend_unavailable(
            "screen_capture (Windows.Graphics.Capture / DXGI)",
            CAPTURE_HINT,
        ))
    }
}

/// Windows `WASAPI` microphone capturer.
#[derive(Debug, Default)]
pub struct WindowsAudioCapturer;

#[async_trait]
impl AudioCapturer for WindowsAudioCapturer {
    async fn start(&self) -> Result<()> {
        Err(backend_unavailable("microphone (WASAPI)", MICROPHONE_HINT))
    }

    async fn read_chunk(&self) -> Result<Option<AudioChunk>> {
        Err(backend_unavailable("microphone (WASAPI)", MICROPHONE_HINT))
    }

    async fn stop(&self) -> Result<()> {
        Ok(())
    }
}

/// Windows `SendInput` injector carrying DPI-awareness and UIPI elevation metadata.
#[derive(Debug, Default)]
pub struct WindowsInputInjector {
    context: WindowsInputContext,
}

impl WindowsInputInjector {
    pub fn new(context: WindowsInputContext) -> Self {
        Self { context }
    }

    pub fn context(&self) -> WindowsInputContext {
        self.context
    }
}

#[async_trait]
impl InputInjector for WindowsInputInjector {
    async fn execute(&self, _cmd: InputCommand) -> Result<()> {
        tracing::debug!(
            dpi_aware_v2 = self.context.dpi_aware_v2,
            process_elevated = self.context.process_elevated,
            "Windows SendInput execution requested"
        );
        Err(backend_unavailable(
            "input_injection (SendInput / UIPI)",
            INPUT_DPI_UIPI_HINT,
        ))
    }
}

/// Windows permission, DPI-awareness, and UIPI elevation checker.
#[derive(Debug, Default)]
pub struct WindowsPermissionChecker;

#[async_trait]
impl PermissionChecker for WindowsPermissionChecker {
    async fn check(&self) -> Result<PermissionReport> {
        tracing::debug!(
            native_enabled = cfg!(feature = "native-windows"),
            "Checking Windows capture, DPI/UIPI, UIAutomation, and WASAPI microphone status"
        );
        Ok(PermissionReport {
            screen_capture: false,
            accessibility: false,
            input_injection: false,
            microphone: false,
            remediation_hints: vec![
                CAPTURE_HINT.into(),
                INPUT_DPI_UIPI_HINT.into(),
                UIA_HINT.into(),
                MICROPHONE_HINT.into(),
            ],
        })
    }
}

/// Windows `UIAutomation` accessibility tree provider.
#[derive(Debug, Default)]
pub struct WindowsAccessibilityProvider;

#[async_trait]
impl AccessibilityProvider for WindowsAccessibilityProvider {
    async fn snapshot(&self, _display_id: &str) -> Result<Vec<A11yNode>> {
        Err(backend_unavailable(
            "accessibility (UIAutomation)",
            UIA_HINT,
        ))
    }

    async fn active_window_title(&self) -> Result<Option<String>> {
        Err(backend_unavailable(
            "accessibility (UIAutomation)",
            UIA_HINT,
        ))
    }
}

pub fn create_bundle() -> OsCaptureInputBundle {
    OsCaptureInputBundle {
        screen: Arc::new(WindowsScreenCapturer),
        audio: Arc::new(WindowsAudioCapturer),
        input: Arc::new(WindowsInputInjector::default()),
        permissions: Arc::new(WindowsPermissionChecker),
        accessibility: Arc::new(WindowsAccessibilityProvider),
    }
}
