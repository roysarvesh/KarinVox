use thiserror::Error;

pub type Result<T> = std::result::Result<T, LocalDiveError>;

#[derive(Debug, Error, Clone, serde::Serialize, serde::Deserialize)]
#[serde(tag = "code", content = "details")]
pub enum LocalDiveError {
    #[error("Permission denied on {platform} for {capability}: {remediation}")]
    PermissionDenied {
        platform: String,
        capability: String,
        remediation: String,
    },

    #[error("Air-gap violation blocked outbound request to {attempted_url}")]
    AirGapViolation { attempted_url: String },

    #[error("Kill switch engaged ({reason}) in {latency_ms:.2}ms")]
    KillSwitchEngaged { reason: String, latency_ms: f64 },

    #[error("Prompt injection blocked (pattern={pattern}): {snippet}")]
    PromptInjectionBlocked { pattern: String, snippet: String },

    #[error("Local model runtime '{runtime}' unavailable at {endpoint}: {remediation}")]
    ModelUnavailable {
        runtime: String,
        endpoint: String,
        remediation: String,
    },

    #[error("SHA-256 checksum mismatch for {file}: expected {expected}, got {actual}")]
    ChecksumMismatch {
        file: String,
        expected: String,
        actual: String,
    },

    #[error("Coordinate out of normalized bounds [0, 1]: ({x}, {y})")]
    CoordinateOutOfBounds { x: f64, y: f64 },

    #[error("Screen/audio capture error: {0}")]
    CaptureError(String),

    #[error("Input injection error: {0}")]
    InputError(String),

    #[error("Schema validation error: {0}")]
    SchemaValidationError(String),
}
