pub mod diff;
pub mod mock;
pub mod platform;
pub mod privacy;
pub mod traits;

pub use diff::{
    DiffConfig, DiffResult, FrameDiffer, DEFAULT_CHANGE_THRESHOLD, DEFAULT_GRID_COLS,
    DEFAULT_GRID_ROWS, DEFAULT_TILE_DELTA_THRESHOLD,
};
pub use mock::{
    create_mock_bundle, MockAccessibilityProvider, MockAudioCapturer, MockInputInjector,
    MockPermissionChecker, MockScreenCapturer,
};
pub use platform::create_default_bundle;
pub use privacy::{PrivacyCurtain, RedactionReport, DEFAULT_SENSITIVE_WINDOW_KEYWORDS};
pub use traits::{
    A11yNode, AccessibilityProvider, AudioCapturer, AudioChunk, InputCommand, InputInjector,
    MouseButton, OsCaptureInputBundle, PermissionChecker, PermissionReport, RawFrame,
    ScreenCapturer,
};
