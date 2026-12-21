use std::sync::Arc;

use async_trait::async_trait;
use core_contracts::{
    norm_to_physical, DisplayInfo, LocalDiveError, NormalizedBBox, NormalizedPoint, Result,
};
use serde::{Deserialize, Serialize};

/// Raw RGBA8 screen frame captured from a single display.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct RawFrame {
    pub display_id: String,
    pub width: u32,
    pub height: u32,
    /// Bytes per row. Must be at least `width * 4` for tightly or padded RGBA8 buffers.
    pub stride: usize,
    /// Raw pixel data in RGBA8 byte order.
    pub rgba: Vec<u8>,
    pub timestamp_ms: u64,
    pub sequence: u64,
}

impl RawFrame {
    /// Validates frame dimensions, stride, and backing buffer length without panicking.
    pub fn validate(&self) -> Result<()> {
        if self.display_id.trim().is_empty() {
            return Err(LocalDiveError::SchemaValidationError(
                "RawFrame.display_id cannot be empty".into(),
            ));
        }
        if self.width == 0 || self.height == 0 {
            return Err(LocalDiveError::CaptureError(format!(
                "Invalid zero frame dimensions {}x{} for display {}",
                self.width, self.height, self.display_id
            )));
        }
        let min_stride = (self.width as usize)
            .checked_mul(4)
            .ok_or_else(|| LocalDiveError::CaptureError("Frame row stride overflow".into()))?;
        if self.stride < min_stride {
            return Err(LocalDiveError::CaptureError(format!(
                "Frame stride {} is smaller than minimum RGBA8 row size {}",
                self.stride, min_stride
            )));
        }
        let required_len = self
            .stride
            .checked_mul(self.height as usize)
            .ok_or_else(|| LocalDiveError::CaptureError("Frame buffer size overflow".into()))?;
        if self.rgba.len() < required_len {
            return Err(LocalDiveError::CaptureError(format!(
                "Frame RGBA buffer length {} is smaller than required {}",
                self.rgba.len(),
                required_len
            )));
        }
        Ok(())
    }

    /// Reads the RGBA pixel at `(x, y)` if in bounds.
    pub fn pixel(&self, x: u32, y: u32) -> Option<[u8; 4]> {
        if x >= self.width || y >= self.height {
            return None;
        }
        let row_offset = (y as usize).checked_mul(self.stride)?;
        let col_offset = (x as usize).checked_mul(4)?;
        let idx = row_offset.checked_add(col_offset)?;
        let slice = self.rgba.get(idx..idx.checked_add(4)?)?;
        Some([slice[0], slice[1], slice[2], slice[3]])
    }
}

/// Linear PCM 16-bit signed audio chunk captured from the local microphone.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AudioChunk {
    pub sample_rate: u32,
    pub channels: u16,
    pub pcm_i16: Vec<i16>,
    pub timestamp_ms: u64,
}

impl AudioChunk {
    /// Returns the chunk duration in milliseconds, or `0.0` if metadata is invalid.
    pub fn duration_ms(&self) -> f64 {
        if self.sample_rate == 0 || self.channels == 0 {
            return 0.0;
        }
        let frames = self.pcm_i16.len() as f64 / self.channels as f64;
        (frames * 1000.0) / self.sample_rate as f64
    }
}

/// Normalized accessibility tree node used for hybrid grounding and Privacy Curtain masking.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct A11yNode {
    pub id: String,
    pub role: String,
    pub name: String,
    pub value_preview: Option<String>,
    pub bbox: NormalizedBBox,
    pub is_sensitive_password: bool,
    pub is_interactive: bool,
}

/// OS permission status snapshot with actionable user-facing remediation hints.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PermissionReport {
    pub screen_capture: bool,
    pub accessibility: bool,
    pub input_injection: bool,
    pub microphone: bool,
    pub remediation_hints: Vec<String>,
}

impl PermissionReport {
    pub fn all_granted(&self) -> bool {
        self.screen_capture && self.accessibility && self.input_injection && self.microphone
    }

    pub fn can_observe(&self) -> bool {
        self.screen_capture
    }

    pub fn can_act(&self) -> bool {
        self.screen_capture && self.input_injection
    }
}

/// Pointer button identifier for synthetic click commands.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MouseButton {
    Left,
    Right,
    Middle,
}

/// Low-level OS input command expressed in virtual physical desktop coordinates.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum InputCommand {
    MoveTo { x: i32, y: i32 },
    Click { button: MouseButton, x: i32, y: i32 },
    DoubleClick { x: i32, y: i32 },
    TypeText { text: String },
    Scroll { dx: i32, dy: i32 },
    Hotkey { keys: Vec<String> },
}

impl InputCommand {
    /// Converts a normalized `[0, 1]` point on `display` into a physical `MoveTo` command.
    pub fn from_normalized_move(display: &DisplayInfo, point: NormalizedPoint) -> Self {
        let clamped = point.clamped();
        let (x, y) = norm_to_physical(display, clamped.x, clamped.y);
        Self::MoveTo { x, y }
    }

    /// Converts a normalized `[0, 1]` point on `display` into a physical `Click` command.
    pub fn from_normalized_click(
        display: &DisplayInfo,
        button: MouseButton,
        point: NormalizedPoint,
    ) -> Self {
        let clamped = point.clamped();
        let (x, y) = norm_to_physical(display, clamped.x, clamped.y);
        Self::Click { button, x, y }
    }

    /// Converts a normalized `[0, 1]` point on `display` into a physical `DoubleClick` command.
    pub fn from_normalized_double_click(display: &DisplayInfo, point: NormalizedPoint) -> Self {
        let clamped = point.clamped();
        let (x, y) = norm_to_physical(display, clamped.x, clamped.y);
        Self::DoubleClick { x, y }
    }
}

/// Enumerates physical displays and captures RGBA8 frames.
#[async_trait]
pub trait ScreenCapturer: Send + Sync {
    async fn list_displays(&self) -> Result<Vec<DisplayInfo>>;
    async fn capture_frame(&self, display_id: &str) -> Result<RawFrame>;
}

/// Captures local microphone PCM audio chunks for push-to-talk transcription.
#[async_trait]
pub trait AudioCapturer: Send + Sync {
    async fn start(&self) -> Result<()>;
    async fn read_chunk(&self) -> Result<Option<AudioChunk>>;
    async fn stop(&self) -> Result<()>;
}

/// Injects pointer and keyboard actions in virtual physical desktop coordinates.
#[async_trait]
pub trait InputInjector: Send + Sync {
    async fn execute(&self, cmd: InputCommand) -> Result<()>;
}

/// Probes OS-level capture, accessibility, input injection, and microphone permissions.
#[async_trait]
pub trait PermissionChecker: Send + Sync {
    async fn check(&self) -> Result<PermissionReport>;
}

/// Reads structured UI accessibility nodes and active window title for hybrid grounding and privacy masking.
#[async_trait]
pub trait AccessibilityProvider: Send + Sync {
    async fn snapshot(&self, display_id: &str) -> Result<Vec<A11yNode>>;
    async fn active_window_title(&self) -> Result<Option<String>>;
}

/// Container holding all OS capture, input, permission, and accessibility drivers.
#[derive(Clone)]
pub struct OsCaptureInputBundle {
    pub screen: Arc<dyn ScreenCapturer>,
    pub audio: Arc<dyn AudioCapturer>,
    pub input: Arc<dyn InputInjector>,
    pub permissions: Arc<dyn PermissionChecker>,
    pub accessibility: Arc<dyn AccessibilityProvider>,
}
