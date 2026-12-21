//! Linux capture/input backend scaffold with Wayland/X11, input backend, and AT-SPI2 detection.
//!
//! Planned native integrations when built with `--features native-linux`:
//! - Screen: `PipeWire` via `XDG Desktop Portal` (Wayland) with `X11` fallback
//! - Audio: `PipeWire` / `PulseAudio` local microphone stream
//! - Input: `libei` (Wayland portal RemoteDesktop), `ydotool`, or `XTest` (X11)
//! - Accessibility: `AT-SPI2` over D-Bus session bus
//!
//! Environment probing is pure, deterministic, and performs zero network calls.

use std::env;
use std::sync::Arc;

use async_trait::async_trait;
use core_contracts::{DisplayInfo, LocalDiveError, Result};

use crate::traits::{
    A11yNode, AccessibilityProvider, AudioCapturer, AudioChunk, InputCommand, InputInjector,
    OsCaptureInputBundle, PermissionChecker, PermissionReport, RawFrame, ScreenCapturer,
};

const PLATFORM_NAME: &str = "linux";

/// Detected Linux graphical session type.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LinuxDisplayServer {
    Wayland,
    X11,
    Headless,
}

impl LinuxDisplayServer {
    pub fn detect() -> Self {
        let session_type = env::var("XDG_SESSION_TYPE")
            .unwrap_or_default()
            .to_lowercase();
        let has_wayland = env::var_os("WAYLAND_DISPLAY").is_some();
        let has_x11 = env::var_os("DISPLAY").is_some();

        if session_type == "wayland" || has_wayland {
            Self::Wayland
        } else if session_type == "x11" || has_x11 {
            Self::X11
        } else {
            Self::Headless
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::Wayland => "wayland",
            Self::X11 => "x11",
            Self::Headless => "headless",
        }
    }
}

/// Detected AT-SPI2 accessibility session status.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AtSpiStatus {
    Available,
    DisabledByEnv,
    MissingBus,
}

impl AtSpiStatus {
    pub fn detect() -> Self {
        if env::var("NO_AT_BRIDGE").ok().as_deref() == Some("1") {
            return Self::DisabledByEnv;
        }
        if env::var_os("AT_SPI_BUS_ADDRESS").is_some()
            || env::var_os("DBUS_SESSION_BUS_ADDRESS").is_some()
        {
            Self::Available
        } else {
            Self::MissingBus
        }
    }
}

/// Preferred input injection strategy based on active Linux session.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LinuxInputBackend {
    /// Preferred Wayland portal / `libei` emulated input session.
    LibEi,
    /// `ydotool` daemon fallback when `libei` is unavailable.
    Ydotool,
    /// Legacy `XTest` extension on X11 sessions.
    XTest,
    /// No graphical display session detected.
    Unavailable,
}

impl LinuxInputBackend {
    pub fn preferred_for(server: LinuxDisplayServer) -> Self {
        match server {
            LinuxDisplayServer::Wayland => {
                if env::var_os("YDOTOOL_SOCKET").is_some() {
                    Self::Ydotool
                } else {
                    Self::LibEi
                }
            }
            LinuxDisplayServer::X11 => Self::XTest,
            LinuxDisplayServer::Headless => Self::Unavailable,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::LibEi => "libei",
            Self::Ydotool => "ydotool",
            Self::XTest => "xtest",
            Self::Unavailable => "unavailable",
        }
    }
}

fn backend_unavailable(capability: &str, remediation: String) -> LocalDiveError {
    let feature_note = if cfg!(feature = "native-linux") {
        "Native Linux backend is not yet connected or authorized."
    } else {
        "Built without the `native-linux` feature flag."
    };
    LocalDiveError::PermissionDenied {
        platform: PLATFORM_NAME.into(),
        capability: capability.into(),
        remediation: format!("{feature_note} {remediation}"),
    }
}

fn capture_remediation(server: LinuxDisplayServer) -> String {
    match server {
        LinuxDisplayServer::Wayland => {
            "Wayland session detected: install and enable xdg-desktop-portal + PipeWire and approve the ScreenCast portal prompt."
                .into()
        }
        LinuxDisplayServer::X11 => {
            "X11 session detected: enable native X11 capture fallback or migrate to PipeWire/XDG Desktop Portal."
                .into()
        }
        LinuxDisplayServer::Headless => {
            "No WAYLAND_DISPLAY or DISPLAY detected: run inside a graphical session or use mock drivers for headless CI."
                .into()
        }
    }
}

fn input_remediation(backend: LinuxInputBackend) -> String {
    match backend {
        LinuxInputBackend::LibEi => {
            "Authorize the XDG RemoteDesktop portal (libei) or start ydotoold with YDOTOOL_SOCKET configured."
                .into()
        }
        LinuxInputBackend::Ydotool => {
            "Ensure ydotoold is running and the current user has access to YDOTOOL_SOCKET / /dev/uinput."
                .into()
        }
        LinuxInputBackend::XTest => {
            "Ensure the X11 server exposes the XTest extension and build with `--features native-linux`."
                .into()
        }
        LinuxInputBackend::Unavailable => {
            "No display server available for input injection; use MockInputInjector in headless CI."
                .into()
        }
    }
}

fn a11y_remediation(status: AtSpiStatus) -> String {
    match status {
        AtSpiStatus::Available => {
            "AT-SPI2 D-Bus session bus detected; build with `--features native-linux` to enable tree snapshots."
                .into()
        }
        AtSpiStatus::DisabledByEnv => {
            "NO_AT_BRIDGE=1 is set; unset it to allow AT-SPI2 accessibility grounding and password-field redaction."
                .into()
        }
        AtSpiStatus::MissingBus => {
            "No AT_SPI_BUS_ADDRESS or DBUS_SESSION_BUS_ADDRESS found; install and start at-spi2-core."
                .into()
        }
    }
}

/// Linux `PipeWire` / `XDG Desktop Portal` (Wayland) + `X11` fallback screen capturer.
#[derive(Debug)]
pub struct LinuxScreenCapturer {
    display_server: LinuxDisplayServer,
}

impl Default for LinuxScreenCapturer {
    fn default() -> Self {
        Self::new()
    }
}

impl LinuxScreenCapturer {
    pub fn new() -> Self {
        Self {
            display_server: LinuxDisplayServer::detect(),
        }
    }

    pub fn display_server(&self) -> LinuxDisplayServer {
        self.display_server
    }
}

#[async_trait]
impl ScreenCapturer for LinuxScreenCapturer {
    async fn list_displays(&self) -> Result<Vec<DisplayInfo>> {
        Err(backend_unavailable(
            &format!("screen_capture ({})", self.display_server.as_str()),
            capture_remediation(self.display_server),
        ))
    }

    async fn capture_frame(&self, _display_id: &str) -> Result<RawFrame> {
        Err(backend_unavailable(
            &format!("screen_capture ({})", self.display_server.as_str()),
            capture_remediation(self.display_server),
        ))
    }
}

/// Linux `PipeWire` / `PulseAudio` microphone capturer.
#[derive(Debug, Default)]
pub struct LinuxAudioCapturer;

#[async_trait]
impl AudioCapturer for LinuxAudioCapturer {
    async fn start(&self) -> Result<()> {
        Err(backend_unavailable(
            "microphone (PipeWire/PulseAudio)",
            "Ensure PipeWire or PulseAudio is running and build with `--features native-linux`."
                .into(),
        ))
    }

    async fn read_chunk(&self) -> Result<Option<AudioChunk>> {
        Err(backend_unavailable(
            "microphone (PipeWire/PulseAudio)",
            "Ensure PipeWire or PulseAudio is running and build with `--features native-linux`."
                .into(),
        ))
    }

    async fn stop(&self) -> Result<()> {
        Ok(())
    }
}

/// Linux input injector supporting `libei`, `ydotool`, and `XTest` backends.
#[derive(Debug)]
pub struct LinuxInputInjector {
    backend: LinuxInputBackend,
}

impl Default for LinuxInputInjector {
    fn default() -> Self {
        Self::new()
    }
}

impl LinuxInputInjector {
    pub fn new() -> Self {
        let server = LinuxDisplayServer::detect();
        Self {
            backend: LinuxInputBackend::preferred_for(server),
        }
    }

    pub fn backend(&self) -> LinuxInputBackend {
        self.backend
    }
}

#[async_trait]
impl InputInjector for LinuxInputInjector {
    async fn execute(&self, _cmd: InputCommand) -> Result<()> {
        Err(backend_unavailable(
            &format!("input_injection ({})", self.backend.as_str()),
            input_remediation(self.backend),
        ))
    }
}

/// Linux session permission & subsystem detector (Wayland/X11, libei/ydotool/XTest, AT-SPI2).
#[derive(Debug)]
pub struct LinuxPermissionChecker {
    display_server: LinuxDisplayServer,
    input_backend: LinuxInputBackend,
    at_spi: AtSpiStatus,
}

impl Default for LinuxPermissionChecker {
    fn default() -> Self {
        Self::new()
    }
}

impl LinuxPermissionChecker {
    pub fn new() -> Self {
        let display_server = LinuxDisplayServer::detect();
        let input_backend = LinuxInputBackend::preferred_for(display_server);
        let at_spi = AtSpiStatus::detect();
        Self {
            display_server,
            input_backend,
            at_spi,
        }
    }
}

#[async_trait]
impl PermissionChecker for LinuxPermissionChecker {
    async fn check(&self) -> Result<PermissionReport> {
        tracing::debug!(
            display_server = self.display_server.as_str(),
            input_backend = self.input_backend.as_str(),
            at_spi = ?self.at_spi,
            native_enabled = cfg!(feature = "native-linux"),
            "Checking Linux capture, input, and AT-SPI2 session capabilities"
        );
        Ok(PermissionReport {
            screen_capture: false,
            accessibility: false,
            input_injection: false,
            microphone: false,
            remediation_hints: vec![
                capture_remediation(self.display_server),
                input_remediation(self.input_backend),
                a11y_remediation(self.at_spi),
                "Ensure PipeWire or PulseAudio is running for local microphone capture.".into(),
            ],
        })
    }
}

/// Linux `AT-SPI2` accessibility tree provider.
#[derive(Debug)]
pub struct LinuxAccessibilityProvider {
    at_spi: AtSpiStatus,
}

impl Default for LinuxAccessibilityProvider {
    fn default() -> Self {
        Self::new()
    }
}

impl LinuxAccessibilityProvider {
    pub fn new() -> Self {
        Self {
            at_spi: AtSpiStatus::detect(),
        }
    }

    pub fn status(&self) -> AtSpiStatus {
        self.at_spi
    }
}

#[async_trait]
impl AccessibilityProvider for LinuxAccessibilityProvider {
    async fn snapshot(&self, _display_id: &str) -> Result<Vec<A11yNode>> {
        Err(backend_unavailable(
            "accessibility (AT-SPI2)",
            a11y_remediation(self.at_spi),
        ))
    }

    async fn active_window_title(&self) -> Result<Option<String>> {
        Err(backend_unavailable(
            "accessibility (AT-SPI2)",
            a11y_remediation(self.at_spi),
        ))
    }
}

pub fn create_bundle() -> OsCaptureInputBundle {
    OsCaptureInputBundle {
        screen: Arc::new(LinuxScreenCapturer::new()),
        audio: Arc::new(LinuxAudioCapturer),
        input: Arc::new(LinuxInputInjector::new()),
        permissions: Arc::new(LinuxPermissionChecker::new()),
        accessibility: Arc::new(LinuxAccessibilityProvider::new()),
    }
}
