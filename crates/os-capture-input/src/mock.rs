use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;

use async_trait::async_trait;
use core_contracts::{DisplayInfo, LocalDiveError, Result};
use parking_lot::Mutex;

use crate::traits::{
    A11yNode, AccessibilityProvider, AudioCapturer, AudioChunk, InputCommand, InputInjector,
    OsCaptureInputBundle, PermissionChecker, PermissionReport, RawFrame, ScreenCapturer,
};

/// Deterministic headless screen capturer with injectable per-display frame queues.
pub struct MockScreenCapturer {
    displays: Vec<DisplayInfo>,
    frames: Mutex<HashMap<String, VecDeque<RawFrame>>>,
    static_frames: Mutex<HashMap<String, RawFrame>>,
    capture_count: AtomicU64,
}

impl MockScreenCapturer {
    pub fn new(displays: Vec<DisplayInfo>) -> Self {
        Self {
            displays,
            frames: Mutex::new(HashMap::new()),
            static_frames: Mutex::new(HashMap::new()),
            capture_count: AtomicU64::new(0),
        }
    }

    /// Creates a mock capturer with a single 1920x1080 primary display (`display-0`).
    pub fn with_default_display() -> Self {
        Self::new(vec![DisplayInfo {
            id: "display-0".into(),
            origin_x: 0,
            origin_y: 0,
            physical_width: 1920,
            physical_height: 1080,
            scale_factor: 1.0,
            is_primary: true,
        }])
    }

    /// Helper for building a tightly packed solid-color RGBA8 test frame.
    pub fn solid_frame(
        display_id: impl Into<String>,
        width: u32,
        height: u32,
        rgba: [u8; 4],
        timestamp_ms: u64,
        sequence: u64,
    ) -> RawFrame {
        let stride = width as usize * 4;
        let mut buf = vec![0u8; stride * height as usize];
        for px in buf.chunks_exact_mut(4) {
            px.copy_from_slice(&rgba);
        }
        RawFrame {
            display_id: display_id.into(),
            width,
            height,
            stride,
            rgba: buf,
            timestamp_ms,
            sequence,
        }
    }

    /// Enqueues a frame to be returned on the next `capture_frame` call for `frame.display_id`.
    pub fn push_frame(&self, frame: RawFrame) {
        self.frames
            .lock()
            .entry(frame.display_id.clone())
            .or_default()
            .push_back(frame);
    }

    /// Sets a repeating fallback frame returned when the display's FIFO queue is empty.
    pub fn set_static_frame(&self, frame: RawFrame) {
        self.static_frames
            .lock()
            .insert(frame.display_id.clone(), frame);
    }

    pub fn capture_count(&self) -> u64 {
        self.capture_count.load(Ordering::Relaxed)
    }
}

#[async_trait]
impl ScreenCapturer for MockScreenCapturer {
    async fn list_displays(&self) -> Result<Vec<DisplayInfo>> {
        Ok(self.displays.clone())
    }

    async fn capture_frame(&self, display_id: &str) -> Result<RawFrame> {
        if !self.displays.iter().any(|d| d.id == display_id) {
            return Err(LocalDiveError::CaptureError(format!(
                "Unknown mock display_id '{display_id}'"
            )));
        }

        let next = self
            .frames
            .lock()
            .get_mut(display_id)
            .and_then(VecDeque::pop_front)
            .or_else(|| self.static_frames.lock().get(display_id).cloned());

        match next {
            Some(frame) => {
                frame.validate()?;
                self.capture_count.fetch_add(1, Ordering::Relaxed);
                Ok(frame)
            }
            None => Err(LocalDiveError::CaptureError(format!(
                "No mock frame available for display '{display_id}'"
            ))),
        }
    }
}

/// Deterministic headless microphone capturer backed by an in-memory FIFO queue.
pub struct MockAudioCapturer {
    running: AtomicBool,
    chunks: Mutex<VecDeque<AudioChunk>>,
}

impl Default for MockAudioCapturer {
    fn default() -> Self {
        Self::new()
    }
}

impl MockAudioCapturer {
    pub fn new() -> Self {
        Self {
            running: AtomicBool::new(false),
            chunks: Mutex::new(VecDeque::new()),
        }
    }

    pub fn push_chunk(&self, chunk: AudioChunk) {
        self.chunks.lock().push_back(chunk);
    }

    pub fn is_running(&self) -> bool {
        self.running.load(Ordering::Acquire)
    }
}

#[async_trait]
impl AudioCapturer for MockAudioCapturer {
    async fn start(&self) -> Result<()> {
        self.running.store(true, Ordering::Release);
        Ok(())
    }

    async fn read_chunk(&self) -> Result<Option<AudioChunk>> {
        if !self.running.load(Ordering::Acquire) {
            return Err(LocalDiveError::CaptureError(
                "MockAudioCapturer is not started".into(),
            ));
        }
        Ok(self.chunks.lock().pop_front())
    }

    async fn stop(&self) -> Result<()> {
        self.running.store(false, Ordering::Release);
        Ok(())
    }
}

/// Deterministic headless input injector that tracks cursor position and logs all commands.
pub struct MockInputInjector {
    cursor_pos: Mutex<(i32, i32)>,
    commands: Mutex<Vec<InputCommand>>,
    typed_text: Mutex<String>,
}

impl Default for MockInputInjector {
    fn default() -> Self {
        Self::new()
    }
}

impl MockInputInjector {
    pub fn new() -> Self {
        Self::with_initial_cursor(0, 0)
    }

    pub fn with_initial_cursor(x: i32, y: i32) -> Self {
        Self {
            cursor_pos: Mutex::new((x, y)),
            commands: Mutex::new(Vec::new()),
            typed_text: Mutex::new(String::new()),
        }
    }

    pub fn cursor_position(&self) -> (i32, i32) {
        *self.cursor_pos.lock()
    }

    pub fn recorded_commands(&self) -> Vec<InputCommand> {
        self.commands.lock().clone()
    }

    pub fn typed_text(&self) -> String {
        self.typed_text.lock().clone()
    }

    pub fn clear(&self) {
        self.commands.lock().clear();
        self.typed_text.lock().clear();
    }
}

#[async_trait]
impl InputInjector for MockInputInjector {
    async fn execute(&self, cmd: InputCommand) -> Result<()> {
        match &cmd {
            InputCommand::MoveTo { x, y }
            | InputCommand::Click { x, y, .. }
            | InputCommand::DoubleClick { x, y } => {
                *self.cursor_pos.lock() = (*x, *y);
            }
            InputCommand::TypeText { text } => {
                self.typed_text.lock().push_str(text);
            }
            InputCommand::Scroll { .. } | InputCommand::Hotkey { .. } => {}
        }
        self.commands.lock().push(cmd);
        Ok(())
    }
}

/// Deterministic permission checker returning a configurable [`PermissionReport`].
pub struct MockPermissionChecker {
    report: Mutex<PermissionReport>,
}

impl MockPermissionChecker {
    pub fn new(report: PermissionReport) -> Self {
        Self {
            report: Mutex::new(report),
        }
    }

    pub fn all_granted() -> Self {
        Self::new(PermissionReport {
            screen_capture: true,
            accessibility: true,
            input_injection: true,
            microphone: true,
            remediation_hints: Vec::new(),
        })
    }

    pub fn all_denied(hint: impl Into<String>) -> Self {
        Self::new(PermissionReport {
            screen_capture: false,
            accessibility: false,
            input_injection: false,
            microphone: false,
            remediation_hints: vec![hint.into()],
        })
    }

    pub fn set_report(&self, report: PermissionReport) {
        *self.report.lock() = report;
    }
}

#[async_trait]
impl PermissionChecker for MockPermissionChecker {
    async fn check(&self) -> Result<PermissionReport> {
        Ok(self.report.lock().clone())
    }
}

/// Deterministic accessibility provider returning preloaded per-display UI trees.
pub struct MockAccessibilityProvider {
    nodes_by_display: Mutex<HashMap<String, Vec<A11yNode>>>,
    active_window_title: Mutex<Option<String>>,
}

impl Default for MockAccessibilityProvider {
    fn default() -> Self {
        Self::new()
    }
}

impl MockAccessibilityProvider {
    pub fn new() -> Self {
        Self {
            nodes_by_display: Mutex::new(HashMap::new()),
            active_window_title: Mutex::new(None),
        }
    }

    pub fn set_nodes(&self, display_id: impl Into<String>, nodes: Vec<A11yNode>) {
        self.nodes_by_display
            .lock()
            .insert(display_id.into(), nodes);
    }

    pub fn set_active_window_title(&self, title: Option<String>) {
        *self.active_window_title.lock() = title;
    }
}

#[async_trait]
impl AccessibilityProvider for MockAccessibilityProvider {
    async fn snapshot(&self, display_id: &str) -> Result<Vec<A11yNode>> {
        Ok(self
            .nodes_by_display
            .lock()
            .get(display_id)
            .cloned()
            .unwrap_or_default())
    }

    async fn active_window_title(&self) -> Result<Option<String>> {
        Ok(self.active_window_title.lock().clone())
    }
}

/// Constructs a complete bundle of deterministic mock drivers for headless CI tests.
pub fn create_mock_bundle() -> OsCaptureInputBundle {
    OsCaptureInputBundle {
        screen: Arc::new(MockScreenCapturer::with_default_display()),
        audio: Arc::new(MockAudioCapturer::new()),
        input: Arc::new(MockInputInjector::new()),
        permissions: Arc::new(MockPermissionChecker::all_granted()),
        accessibility: Arc::new(MockAccessibilityProvider::new()),
    }
}

#[cfg(test)]
mod tests {
    use core_contracts::{NormalizedBBox, NormalizedPoint};

    use super::*;
    use crate::traits::MouseButton;

    #[tokio::test]
    async fn mock_screen_capturer_drains_queue_then_uses_static_fallback() {
        let screen = MockScreenCapturer::with_default_display();
        let f1 = MockScreenCapturer::solid_frame("display-0", 8, 8, [10, 20, 30, 255], 10, 1);
        let fallback = MockScreenCapturer::solid_frame("display-0", 8, 8, [40, 50, 60, 255], 20, 2);
        screen.push_frame(f1.clone());
        screen.set_static_frame(fallback.clone());

        assert_eq!(screen.list_displays().await.unwrap().len(), 1);
        assert_eq!(screen.capture_frame("display-0").await.unwrap(), f1);
        assert_eq!(screen.capture_frame("display-0").await.unwrap(), fallback);
        assert_eq!(screen.capture_count(), 2);
        assert!(screen.capture_frame("missing").await.is_err());
    }

    #[tokio::test]
    async fn mock_input_injector_tracks_cursor_and_records_commands() {
        let display = DisplayInfo {
            id: "display-1".into(),
            origin_x: 1920,
            origin_y: 0,
            physical_width: 2560,
            physical_height: 1440,
            scale_factor: 2.0,
            is_primary: false,
        };
        let injector = MockInputInjector::new();

        let move_cmd =
            InputCommand::from_normalized_move(&display, NormalizedPoint { x: 0.5, y: 0.25 });
        let click_cmd = InputCommand::from_normalized_click(
            &display,
            MouseButton::Left,
            NormalizedPoint { x: 0.5, y: 0.5 },
        );
        injector.execute(move_cmd.clone()).await.unwrap();
        assert_eq!(injector.cursor_position(), (3200, 360));

        injector.execute(click_cmd.clone()).await.unwrap();
        assert_eq!(injector.cursor_position(), (3200, 720));

        let type_cmd = InputCommand::TypeText {
            text: "hello localdive".into(),
        };
        let scroll_cmd = InputCommand::Scroll { dx: 0, dy: -120 };
        let hotkey_cmd = InputCommand::Hotkey {
            keys: vec!["ctrl".into(), "k".into()],
        };
        injector.execute(type_cmd.clone()).await.unwrap();
        injector.execute(scroll_cmd.clone()).await.unwrap();
        injector.execute(hotkey_cmd.clone()).await.unwrap();

        assert_eq!(injector.typed_text(), "hello localdive");
        assert_eq!(
            injector.recorded_commands(),
            vec![move_cmd, click_cmd, type_cmd, scroll_cmd, hotkey_cmd]
        );
    }

    #[tokio::test]
    async fn mock_audio_permissions_and_a11y_behave_deterministically() {
        let audio = MockAudioCapturer::new();
        assert!(audio.read_chunk().await.is_err());

        audio.start().await.unwrap();
        assert!(audio.is_running());
        audio.push_chunk(AudioChunk {
            sample_rate: 16_000,
            channels: 1,
            pcm_i16: vec![0; 320],
            timestamp_ms: 42,
        });
        let chunk = audio.read_chunk().await.unwrap().unwrap();
        assert!((chunk.duration_ms() - 20.0).abs() < 1e-6);
        assert!(audio.read_chunk().await.unwrap().is_none());
        audio.stop().await.unwrap();
        assert!(!audio.is_running());

        let perms = MockPermissionChecker::all_denied("Grant Screen Recording");
        let report = perms.check().await.unwrap();
        assert!(!report.all_granted());
        assert!(!report.can_observe());
        assert!(!report.can_act());
        assert_eq!(report.remediation_hints.len(), 1);

        let a11y = MockAccessibilityProvider::new();
        a11y.set_active_window_title(Some("Terminal".into()));
        a11y.set_nodes(
            "display-0",
            vec![A11yNode {
                id: "n1".into(),
                role: "button".into(),
                name: "Run".into(),
                value_preview: None,
                bbox: NormalizedBBox {
                    x: 0.1,
                    y: 0.1,
                    w: 0.1,
                    h: 0.05,
                },
                is_sensitive_password: false,
                is_interactive: true,
            }],
        );
        assert_eq!(
            a11y.active_window_title().await.unwrap().as_deref(),
            Some("Terminal")
        );
        assert_eq!(a11y.snapshot("display-0").await.unwrap().len(), 1);
    }
}
