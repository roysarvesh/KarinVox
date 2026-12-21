use std::path::PathBuf;
use std::time::Duration;

use core_contracts::{LocalDiveError, Result};
use os_capture_input::AudioChunk;
use reqwest::redirect::Policy as RedirectPolicy;
use reqwest::Client;
use safety_guard::{AirGapGuard, PromptInjectionFirewall};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::process::Command;

/// Default loopback endpoint for a local `whisper.cpp` HTTP server.
pub const DEFAULT_WHISPER_CPP_ENDPOINT: &str = "http://127.0.0.1:8090/inference";

/// Default loopback endpoint for a local `faster-whisper` HTTP server.
pub const DEFAULT_FASTER_WHISPER_ENDPOINT: &str = "http://127.0.0.1:8091/transcribe";

/// Local-only Speech-to-Text runtime backends.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SttRuntime {
    WhisperCppLoopback,
    WhisperCppBinary {
        binary_path: PathBuf,
        model_path: PathBuf,
    },
    FasterWhisperLoopback,
}

/// Air-gap-validated configuration for push-to-talk local STT transcription.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LocalSttConfig {
    runtime: SttRuntime,
    endpoint: Option<String>,
    language: String,
    timeout_ms: u64,
}

impl LocalSttConfig {
    pub fn whisper_cpp_loopback(endpoint: impl Into<String>) -> Result<Self> {
        let endpoint = endpoint.into();
        AirGapGuard::validate_loopback_url(&endpoint)?;
        Ok(Self {
            runtime: SttRuntime::WhisperCppLoopback,
            endpoint: Some(endpoint),
            language: "en".to_string(),
            timeout_ms: 15_000,
        })
    }

    pub fn faster_whisper_loopback(endpoint: impl Into<String>) -> Result<Self> {
        let endpoint = endpoint.into();
        AirGapGuard::validate_loopback_url(&endpoint)?;
        Ok(Self {
            runtime: SttRuntime::FasterWhisperLoopback,
            endpoint: Some(endpoint),
            language: "en".to_string(),
            timeout_ms: 15_000,
        })
    }

    pub fn whisper_cpp_binary(binary_path: PathBuf, model_path: PathBuf) -> Result<Self> {
        if binary_path.as_os_str().is_empty() || model_path.as_os_str().is_empty() {
            return Err(LocalDiveError::SchemaValidationError(
                "whisper.cpp binary_path and model_path must be non-empty".into(),
            ));
        }
        Ok(Self {
            runtime: SttRuntime::WhisperCppBinary {
                binary_path,
                model_path,
            },
            endpoint: None,
            language: "en".to_string(),
            timeout_ms: 30_000,
        })
    }

    pub fn with_language(mut self, language: impl Into<String>) -> Self {
        self.language = language.into();
        self
    }

    pub fn with_timeout_ms(mut self, timeout_ms: u64) -> Self {
        self.timeout_ms = timeout_ms.max(250);
        self
    }

    pub fn runtime(&self) -> &SttRuntime {
        &self.runtime
    }

    pub fn endpoint(&self) -> Option<&str> {
        self.endpoint.as_deref()
    }
}

/// Transcription segment returned by a local STT engine.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct TranscriptSegment {
    pub text: String,
    pub confidence: f64,
    pub is_final: bool,
    pub timestamp_ms: u64,
}

/// Encodes an `os_capture_input::AudioChunk` into standard RIFF/WAVE PCM16 bytes.
pub fn encode_wav_pcm16(chunk: &AudioChunk) -> Vec<u8> {
    let data_bytes = (chunk.pcm_i16.len() * 2) as u32;
    let channels = chunk.channels.max(1);
    let sample_rate = chunk.sample_rate.max(8_000);
    let byte_rate = sample_rate * u32::from(channels) * 2;
    let block_align = channels * 2;

    let mut out = Vec::with_capacity(44 + data_bytes as usize);
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(36 + data_bytes).to_le_bytes());
    out.extend_from_slice(b"WAVE");
    out.extend_from_slice(b"fmt ");
    out.extend_from_slice(&16u32.to_le_bytes());
    out.extend_from_slice(&1u16.to_le_bytes()); // PCM
    out.extend_from_slice(&channels.to_le_bytes());
    out.extend_from_slice(&sample_rate.to_le_bytes());
    out.extend_from_slice(&byte_rate.to_le_bytes());
    out.extend_from_slice(&block_align.to_le_bytes());
    out.extend_from_slice(&16u16.to_le_bytes()); // bits per sample
    out.extend_from_slice(b"data");
    out.extend_from_slice(&data_bytes.to_le_bytes());
    for sample in &chunk.pcm_i16 {
        out.extend_from_slice(&sample.to_le_bytes());
    }
    out
}

/// Offline STT adapter supporting `whisper.cpp` (binary or loopback HTTP) and
/// `faster-whisper` (loopback HTTP). Zero cloud fallback.
pub struct LocalSttAdapter {
    config: LocalSttConfig,
    client: Client,
}

impl LocalSttAdapter {
    pub fn new(config: LocalSttConfig) -> Result<Self> {
        if let Some(ep) = &config.endpoint {
            AirGapGuard::validate_loopback_url(ep)?;
        }
        let client = Client::builder()
            .no_proxy()
            .redirect(RedirectPolicy::none())
            .timeout(Duration::from_millis(config.timeout_ms))
            .build()
            .map_err(|e| LocalDiveError::ModelUnavailable {
                runtime: "stt".to_string(),
                endpoint: config.endpoint.clone().unwrap_or_else(|| "local_binary".into()),
                remediation: format!("Failed to construct local STT loopback HTTP client: {e}"),
            })?;
        Ok(Self { config, client })
    }

    /// Transcribes a PCM16 audio chunk locally with air-gap verification.
    pub async fn transcribe_chunk(&self, chunk: &AudioChunk) -> Result<TranscriptSegment> {
        let wav_bytes = encode_wav_pcm16(chunk);
        match &self.config.runtime {
            SttRuntime::WhisperCppLoopback | SttRuntime::FasterWhisperLoopback => {
                let endpoint = self.config.endpoint.as_deref().ok_or_else(|| {
                    LocalDiveError::SchemaValidationError("loopback STT endpoint missing".into())
                })?;
                AirGapGuard::validate_loopback_url(endpoint)?;

                let runtime_label = match self.config.runtime {
                    SttRuntime::WhisperCppLoopback => "whisper_cpp",
                    SttRuntime::FasterWhisperLoopback => "faster_whisper",
                    SttRuntime::WhisperCppBinary { .. } => unreachable!(),
                };

                let resp = self
                    .client
                    .post(endpoint)
                    .header("content-type", "audio/wav")
                    .header("x-localdive-language", &self.config.language)
                    .body(wav_bytes)
                    .send()
                    .await
                    .map_err(|e| LocalDiveError::ModelUnavailable {
                        runtime: runtime_label.to_string(),
                        endpoint: endpoint.to_string(),
                        remediation: format!("Start local {runtime_label} server on loopback: {e}"),
                    })?;

                if !resp.status().is_success() {
                    return Err(LocalDiveError::ModelUnavailable {
                        runtime: runtime_label.to_string(),
                        endpoint: endpoint.to_string(),
                        remediation: format!("{runtime_label} returned HTTP {}", resp.status()),
                    });
                }

                let json: Value = resp.json().await.map_err(|e| {
                    LocalDiveError::SchemaValidationError(format!("invalid STT JSON: {e}"))
                })?;
                let raw_text = json
                    .get("text")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .trim();
                let sanitized = PromptInjectionFirewall::scan_and_sanitize(raw_text);
                let confidence = json
                    .get("confidence")
                    .and_then(Value::as_f64)
                    .filter(|v| v.is_finite())
                    .unwrap_or(0.85)
                    .clamp(0.0, 1.0);

                Ok(TranscriptSegment {
                    text: sanitized.sanitized_text,
                    confidence,
                    is_final: json.get("is_final").and_then(Value::as_bool).unwrap_or(true),
                    timestamp_ms: chunk.timestamp_ms,
                })
            }
            SttRuntime::WhisperCppBinary {
                binary_path,
                model_path,
            } => {
                let tmp_path = std::env::temp_dir().join(format!(
                    "localdive_ptt_{}_{}.wav",
                    std::process::id(),
                    chunk.timestamp_ms
                ));
                tokio::fs::write(&tmp_path, &wav_bytes)
                    .await
                    .map_err(|e| LocalDiveError::CaptureError(format!("write temp wav: {e}")))?;

                let output = Command::new(binary_path)
                    .arg("-m")
                    .arg(model_path)
                    .arg("-f")
                    .arg(&tmp_path)
                    .arg("-l")
                    .arg(&self.config.language)
                    .arg("--no-timestamps")
                    .output()
                    .await;

                let _ = tokio::fs::remove_file(&tmp_path).await;

                let output = output.map_err(|e| LocalDiveError::ModelUnavailable {
                    runtime: "whisper_cpp".to_string(),
                    endpoint: binary_path.display().to_string(),
                    remediation: format!("Ensure local whisper.cpp binary is executable: {e}"),
                })?;

                if !output.status.success() {
                    let stderr = String::from_utf8_lossy(&output.stderr);
                    return Err(LocalDiveError::ModelUnavailable {
                        runtime: "whisper_cpp".to_string(),
                        endpoint: binary_path.display().to_string(),
                        remediation: format!("whisper.cpp exited with {}: {}", output.status, stderr.trim()),
                    });
                }

                let raw_text = String::from_utf8_lossy(&output.stdout).trim().to_string();
                let sanitized = PromptInjectionFirewall::scan_and_sanitize(&raw_text);
                Ok(TranscriptSegment {
                    text: sanitized.sanitized_text,
                    confidence: 0.85,
                    is_final: true,
                    timestamp_ms: chunk.timestamp_ms,
                })
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_non_loopback_stt_endpoint() {
        let err = LocalSttConfig::whisper_cpp_loopback("http://blocked.example.invalid/inference")
            .expect_err("non-loopback STT URL must be blocked");
        assert!(matches!(err, LocalDiveError::AirGapViolation { .. }));
    }

    #[test]
    fn encodes_valid_riff_wav_header() {
        let chunk = AudioChunk {
            sample_rate: 16_000,
            channels: 1,
            pcm_i16: vec![0, 1000, -1000, 0],
            timestamp_ms: 42,
        };
        let wav = encode_wav_pcm16(&chunk);
        assert_eq!(&wav[0..4], b"RIFF");
        assert_eq!(&wav[8..12], b"WAVE");
        assert_eq!(wav.len(), 44 + 8);
    }
}
