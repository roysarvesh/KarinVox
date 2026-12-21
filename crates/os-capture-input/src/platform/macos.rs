//! macOS capture/input backend scaffold.
//!
//! Planned native integrations when built with `--features native-macos`:
//! - Screen: `ScreenCaptureKit` (`SCShareableContent` / `SCStream`)
//! - Audio: `CoreAudio` (AVAudioEngine / AudioUnit input tap)
//! - Input: `CGEvent` (`CGEventCreateMouseEvent` / `CGEventCreateKeyboardEvent`)
//! - Accessibility: `AXUIElement` (`AXUIElementCreateSystemWide`)
//! - Permissions: Screen Recording (`CGPreflightScreenCaptureAccess`) and
//!   Accessibility (`AXIsProcessTrustedWithOptions`)
//!
//! All methods return honest, structured [`LocalDiveError::PermissionDenied`] errors
//! until native bindings are compiled and the user grants OS permissions.

use std::sync::Arc;

use async_trait::async_trait;
use core_contracts::{DisplayInfo, LocalDiveError, Result};

use crate::traits::{
    A11yNode, AccessibilityProvider, AudioCapturer, AudioChunk, InputCommand, InputInjector,
    OsCaptureInputBundle, PermissionChecker, PermissionReport, RawFrame, ScreenCapturer,
};

const PLATFORM_NAME: &str = "macos";
const SCREEN_RECORDING_HINT: &str =
    "Grant Screen Recording in System Settings -> Privacy & Security -> Screen Recording, then restart LocalDive.";
const ACCESSIBILITY_HINT: &str =
    "Grant Accessibility in System Settings -> Privacy & Security -> Accessibility to enable AXUIElement grounding and CGEvent input injection.";
const MICROPHONE_HINT: &str =
    "Grant Microphone access in System Settings -> Privacy & Security -> Microphone for push-to-talk audio capture.";

fn backend_unavailable(capability: &str, hint: &str) -> LocalDiveError {
    let feature_note = if cfg!(feature = "native-macos") {
        "Native macOS permission/API binding is not yet granted or initialized."
    } else {
        "Built without the `native-macos` feature flag."
    };
    LocalDiveError::PermissionDenied {
        platform: PLATFORM_NAME.into(),
        capability: capability.into(),
        remediation: format!("{feature_note} {hint}"),
    }
}

/// macOS `ScreenCaptureKit` screen capturer.
#[derive(Debug, Default)]
pub struct MacOsScreenCapturer;

#[async_trait]
impl ScreenCapturer for MacOsScreenCapturer {
    async fn list_displays(&self) -> Result<Vec<DisplayInfo>> {
        Err(backend_unavailable(
            "screen_capture (ScreenCaptureKit)",
            SCREEN_RECORDING_HINT,
        ))
    }

    async fn capture_frame(&self, _display_id: &str) -> Result<RawFrame> {
        Err(backend_unavailable(
            "screen_capture (ScreenCaptureKit)",
            SCREEN_RECORDING_HINT,
        ))
    }
}

/// macOS `CoreAudio` microphone capturer.
#[derive(Debug, Default)]
pub struct MacOsAudioCapturer;

#[async_trait]
impl AudioCapturer for MacOsAudioCapturer {
    async fn start(&self) -> Result<()> {
        Err(backend_unavailable("microphone (CoreAudio)", MICROPHONE_HINT))
    }

    async fn read_chunk(&self) -> Result<Option<AudioChunk>> {
        Err(backend_unavailable("microphone (CoreAudio)", MICROPHONE_HINT))
    }

    async fn stop(&self) -> Result<()> {
        Ok(())
    }
}

/// macOS `CGEvent` input injector (requires Accessibility permission).
#[derive(Debug, Default)]
pub struct MacOsInputInjector;

#[async_trait]
impl InputInjector for MacOsInputInjector {
    async fn execute(&self, _cmd: InputCommand) -> Result<()> {
        Err(backend_unavailable(
            "input_injection (CGEvent)",
            ACCESSIBILITY_HINT,
        ))
    }
}

/// macOS TCC Screen Recording, Accessibility, and Microphone permission checker.
#[derive(Debug, Default)]
pub struct MacOsPermissionChecker;

#[async_trait]
impl PermissionChecker for MacOsPermissionChecker {
    async fn check(&self) -> Result<PermissionReport> {
        tracing::debug!(
            native_enabled = cfg!(feature = "native-macos"),
            "Checking macOS capture, accessibility, and microphone permissions"
        );
        Ok(PermissionReport {
            screen_capture: false,
            accessibility: false,
            input_injection: false,
            microphone: false,
            remediation_hints: vec![
                SCREEN_RECORDING_HINT.into(),
                ACCESSIBILITY_HINT.into(),
                MICROPHONE_HINT.into(),
            ],
        })
    }
}

/// macOS `AXUIElement` accessibility tree provider.
#[derive(Debug, Default)]
pub struct MacOsAccessibilityProvider;

#[async_trait]
impl AccessibilityProvider for MacOsAccessibilityProvider {
    async fn snapshot(&self, _display_id: &str) -> Result<Vec<A11yNode>> {
        Err(backend_unavailable(
            "accessibility (AXUIElement)",
            ACCESSIBILITY_HINT,
        ))
    }

    async fn active_window_title(&self) -> Result<Option<String>> {
        Err(backend_unavailable(
            "accessibility (AXUIElement)",
            ACCESSIBILITY_HINT,
        ))
    }
}

pub fn create_bundle() -> OsCaptureInputBundle {
    OsCaptureInputBundle {
        screen: Arc::new(MacOsScreenCapturer),
        audio: Arc::new(MacOsAudioCapturer),
        input: Arc::new(MacOsInputInjector),
        permissions: Arc::new(MacOsPermissionChecker),
        accessibility: Arc::new(MacOsAccessibilityProvider),
    }
}
