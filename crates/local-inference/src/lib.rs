pub mod router;
pub mod stt;
pub mod tts;
pub mod vlm;

use std::fs::File;
use std::io::Read;
use std::path::Path;

use core_contracts::{LocalDiveError, Result};
use sha2::{Digest, Sha256};

pub use router::{
    classify_risk_tier, fuse_actions, match_a11y_nodes, HardwareProfile, HybridGroundingRouter,
    HYBRID_CONFIDENCE_BOOST, HYBRID_IOU_THRESHOLD, MIN_VLM_VRAM_GB, VLM_CONFIDENCE_THRESHOLD,
};
pub use stt::{
    encode_wav_pcm16, LocalSttAdapter, LocalSttConfig, SttRuntime, TranscriptSegment,
    DEFAULT_FASTER_WHISPER_ENDPOINT, DEFAULT_WHISPER_CPP_ENDPOINT,
};
pub use tts::{
    sanitize_tts_text, LocalTtsAdapter, LocalTtsConfig, TtsRuntime, DEFAULT_MAX_TTS_CHARS,
};
pub use vlm::{
    LocalVlmAdapter, LocalVlmConfig, VlmProvider, VlmRequest, VlmRuntime,
    DEFAULT_LLAMA_CPP_ENDPOINT, DEFAULT_OLLAMA_ENDPOINT,
};

/// Computes and verifies a local model file's SHA-256 digest against `expected_hex`.
pub fn verify_file_sha256(path: &Path, expected_hex: &str) -> Result<String> {
    let mut file = File::open(path).map_err(|e| LocalDiveError::ModelUnavailable {
        runtime: "manifest".to_string(),
        endpoint: path.display().to_string(),
        remediation: format!("Ensure local model file exists and is readable: {e}"),
    })?;

    let mut hasher = Sha256::new();
    let mut buf = [0u8; 64 * 1024];
    loop {
        let n = file.read(&mut buf).map_err(|e| LocalDiveError::ModelUnavailable {
            runtime: "manifest".to_string(),
            endpoint: path.display().to_string(),
            remediation: format!("Failed reading local model file: {e}"),
        })?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }

    let actual = hex::encode(hasher.finalize());
    let expected = expected_hex.trim().to_ascii_lowercase();
    if actual != expected {
        return Err(LocalDiveError::ChecksumMismatch {
            file: path.display().to_string(),
            expected,
            actual,
        });
    }
    Ok(actual)
}
