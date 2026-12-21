use std::fs::{self, File, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};

use chrono::Utc;
use core_contracts::{
    ActionKind, ExecutionMode, GroundingSource, LocalDiveError, Result, RiskTier,
};
use parking_lot::Mutex;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use uuid::Uuid;

/// Initial `prev_hash` for the first entry in a fresh audit chain.
pub const GENESIS_HASH: &str =
    "0000000000000000000000000000000000000000000000000000000000000000";

/// Classification of local-only audit events recorded in `~/.localdive/audit.jsonl`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AuditEventKind {
    GroundingProposed,
    ActionExecuted,
    ActionBlocked,
    ConfirmationRequired,
    ConfirmationGranted,
    KillSwitchTriggered,
    KillSwitchReset,
    ModeChanged,
    AirGapViolation,
    PromptInjectionBlocked,
    SttTranscript,
    TtsSpoken,
    ModelVerification,
}

/// Tamper-evident append-only audit log entry.
///
/// Contains zero cloud telemetry identifiers or raw screen pixel payloads.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AuditEntry {
    pub id: String,
    pub timestamp_ms: u64,
    pub kind: AuditEventKind,
    pub execution_mode: ExecutionMode,
    pub risk_tier: Option<RiskTier>,
    pub action: Option<ActionKind>,
    pub grounding_source: Option<GroundingSource>,
    pub redacted_regions: usize,
    pub kill_switch_reason: Option<String>,
    pub note: String,
    pub prev_hash: String,
    pub entry_hash: String,
}

/// Builder payload prior to hash-chain sealing.
#[derive(Debug, Clone)]
pub struct AuditEntryBuilder {
    pub kind: AuditEventKind,
    pub execution_mode: ExecutionMode,
    pub risk_tier: Option<RiskTier>,
    pub action: Option<ActionKind>,
    pub grounding_source: Option<GroundingSource>,
    pub redacted_regions: usize,
    pub kill_switch_reason: Option<String>,
    pub note: String,
    pub timestamp_ms: Option<u64>,
}

impl AuditEntryBuilder {
    pub fn new(kind: AuditEventKind, execution_mode: ExecutionMode, note: impl Into<String>) -> Self {
        Self {
            kind,
            execution_mode,
            risk_tier: None,
            action: None,
            grounding_source: None,
            redacted_regions: 0,
            kill_switch_reason: None,
            note: note.into(),
            timestamp_ms: None,
        }
    }

    pub fn risk_tier(mut self, tier: RiskTier) -> Self {
        self.risk_tier = Some(tier);
        self
    }

    pub fn action(mut self, action: ActionKind) -> Self {
        self.action = Some(action);
        self
    }

    pub fn grounding_source(mut self, source: GroundingSource) -> Self {
        self.grounding_source = Some(source);
        self
    }

    pub fn redacted_regions(mut self, count: usize) -> Self {
        self.redacted_regions = count;
        self
    }

    pub fn kill_switch_reason(mut self, reason: impl Into<String>) -> Self {
        self.kill_switch_reason = Some(reason.into());
        self
    }

    pub fn timestamp_ms(mut self, timestamp_ms: u64) -> Self {
        self.timestamp_ms = Some(timestamp_ms);
        self
    }
}

#[derive(Serialize)]
struct HashableAuditPayload<'a> {
    id: &'a str,
    timestamp_ms: u64,
    kind: AuditEventKind,
    execution_mode: ExecutionMode,
    risk_tier: Option<RiskTier>,
    action: Option<ActionKind>,
    grounding_source: Option<GroundingSource>,
    redacted_regions: usize,
    kill_switch_reason: &'a Option<String>,
    note: &'a str,
    prev_hash: &'a str,
}

fn compute_entry_hash(entry: &AuditEntry) -> Result<String> {
    let payload = HashableAuditPayload {
        id: &entry.id,
        timestamp_ms: entry.timestamp_ms,
        kind: entry.kind,
        execution_mode: entry.execution_mode,
        risk_tier: entry.risk_tier,
        action: entry.action,
        grounding_source: entry.grounding_source,
        redacted_regions: entry.redacted_regions,
        kill_switch_reason: &entry.kill_switch_reason,
        note: &entry.note,
        prev_hash: &entry.prev_hash,
    };
    let canonical = serde_json::to_vec(&payload)
        .map_err(|e| LocalDiveError::SchemaValidationError(format!("audit hash serialize: {e}")))?;
    let mut hasher = Sha256::new();
    hasher.update(&canonical);
    Ok(hex::encode(hasher.finalize()))
}

struct RecorderState {
    last_hash: String,
}

/// Local-only append-only JSONL flight recorder with SHA-256 hash chaining.
///
/// Default path: `~/.localdive/audit.jsonl`. Never transmits data over any network.
pub struct FlightRecorder {
    path: PathBuf,
    state: Mutex<RecorderState>,
}

impl FlightRecorder {
    /// Returns the default local audit log path (`~/.localdive/audit.jsonl`).
    pub fn default_path() -> PathBuf {
        dirs::home_dir()
            .unwrap_or_else(|| PathBuf::from("."))
            .join(".localdive")
            .join("audit.jsonl")
    }

    /// Opens the flight recorder at the default `~/.localdive/audit.jsonl` path.
    pub fn open_default() -> Result<Self> {
        Self::open(Self::default_path())
    }

    /// Opens (or creates) an append-only JSONL flight recorder at `path`, resuming
    /// the SHA-256 hash chain from the last existing line if present.
    pub fn open(path: impl Into<PathBuf>) -> Result<Self> {
        let path = path.into();
        if let Some(parent) = path.parent() {
            if !parent.as_os_str().is_empty() {
                fs::create_dir_all(parent).map_err(|e| {
                    LocalDiveError::SchemaValidationError(format!(
                        "failed to create audit directory {}: {e}",
                        parent.display()
                    ))
                })?;
            }
        }

        let last_hash = read_last_entry_hash(&path)?;
        Ok(Self {
            path,
            state: Mutex::new(RecorderState { last_hash }),
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    /// Seals and appends a new tamper-evident audit entry to the JSONL log.
    pub fn record(&self, builder: AuditEntryBuilder) -> Result<AuditEntry> {
        let mut guard = self.state.lock();
        let timestamp_ms = builder
            .timestamp_ms
            .unwrap_or_else(|| Utc::now().timestamp_millis().max(0) as u64);

        let mut entry = AuditEntry {
            id: Uuid::new_v4().to_string(),
            timestamp_ms,
            kind: builder.kind,
            execution_mode: builder.execution_mode,
            risk_tier: builder.risk_tier,
            action: builder.action,
            grounding_source: builder.grounding_source,
            redacted_regions: builder.redacted_regions,
            kill_switch_reason: builder.kill_switch_reason,
            note: builder.note,
            prev_hash: guard.last_hash.clone(),
            entry_hash: String::new(),
        };
        entry.entry_hash = compute_entry_hash(&entry)?;

        let mut line = serde_json::to_string(&entry).map_err(|e| {
            LocalDiveError::SchemaValidationError(format!("failed to serialize audit entry: {e}"))
        })?;
        line.push('\n');

        let mut file = OpenOptions::new()
            .create(true)
            .append(true)
            .open(&self.path)
            .map_err(|e| {
                LocalDiveError::SchemaValidationError(format!(
                    "failed to open audit log {}: {e}",
                    self.path.display()
                ))
            })?;
        file.write_all(line.as_bytes()).map_err(|e| {
            LocalDiveError::SchemaValidationError(format!("failed to append audit entry: {e}"))
        })?;
        file.flush().map_err(|e| {
            LocalDiveError::SchemaValidationError(format!("failed to flush audit log: {e}"))
        })?;

        guard.last_hash = entry.entry_hash.clone();
        Ok(entry)
    }

    /// Verifies the entire SHA-256 hash chain stored at `self.path`.
    /// Returns the number of verified entries or `LocalDiveError::ChecksumMismatch`.
    pub fn verify_chain(&self) -> Result<usize> {
        if !self.path.exists() {
            return Ok(0);
        }

        let file = File::open(&self.path).map_err(|e| {
            LocalDiveError::SchemaValidationError(format!(
                "failed to read audit log {}: {e}",
                self.path.display()
            ))
        })?;
        let reader = BufReader::new(file);

        let mut expected_prev = GENESIS_HASH.to_string();
        let mut count = 0usize;

        for (idx, line_res) in reader.lines().enumerate() {
            let line = line_res.map_err(|e| {
                LocalDiveError::SchemaValidationError(format!(
                    "failed to read audit line {}: {e}",
                    idx + 1
                ))
            })?;
            if line.trim().is_empty() {
                continue;
            }
            let entry: AuditEntry = serde_json::from_str(&line).map_err(|e| {
                LocalDiveError::SchemaValidationError(format!(
                    "corrupt audit JSON at line {}: {e}",
                    idx + 1
                ))
            })?;

            if entry.prev_hash != expected_prev {
                return Err(LocalDiveError::ChecksumMismatch {
                    file: format!("{}#line={}", self.path.display(), idx + 1),
                    expected: expected_prev,
                    actual: entry.prev_hash,
                });
            }

            let recomputed = compute_entry_hash(&entry)?;
            if entry.entry_hash != recomputed {
                return Err(LocalDiveError::ChecksumMismatch {
                    file: format!("{}#line={}", self.path.display(), idx + 1),
                    expected: recomputed,
                    actual: entry.entry_hash,
                });
            }

            expected_prev = entry.entry_hash;
            count += 1;
        }

        Ok(count)
    }
}

fn read_last_entry_hash(path: &Path) -> Result<String> {
    if !path.exists() {
        return Ok(GENESIS_HASH.to_string());
    }
    let file = File::open(path).map_err(|e| {
        LocalDiveError::SchemaValidationError(format!(
            "failed to open existing audit log {}: {e}",
            path.display()
        ))
    })?;
    let reader = BufReader::new(file);
    let mut last_line = None;
    for line_res in reader.lines() {
        let line = line_res.map_err(|e| {
            LocalDiveError::SchemaValidationError(format!("failed to scan audit log: {e}"))
        })?;
        if !line.trim().is_empty() {
            last_line = Some(line);
        }
    }
    match last_line {
        Some(line) => {
            let entry: AuditEntry = serde_json::from_str(&line).map_err(|e| {
                LocalDiveError::SchemaValidationError(format!(
                    "failed to parse tail audit entry: {e}"
                ))
            })?;
            Ok(entry.entry_hash)
        }
        None => Ok(GENESIS_HASH.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_audit_path(tag: &str) -> PathBuf {
        std::env::temp_dir().join(format!("localdive_audit_{tag}_{}.jsonl", Uuid::new_v4()))
    }

    #[test]
    fn appends_chained_entries_and_resumes_across_reopen() {
        let path = temp_audit_path("chain");
        let rec = FlightRecorder::open(&path).expect("open recorder");

        let e1 = rec
            .record(
                AuditEntryBuilder::new(
                    AuditEventKind::GroundingProposed,
                    ExecutionMode::PointOnly,
                    "highlight save button",
                )
                .risk_tier(RiskTier::SafeRead)
                .action(ActionKind::Highlight)
                .grounding_source(GroundingSource::Vlm)
                .redacted_regions(1),
            )
            .expect("record e1");
        assert_eq!(e1.prev_hash, GENESIS_HASH);
        assert_eq!(e1.entry_hash.len(), 64);

        drop(rec);

        let rec2 = FlightRecorder::open(&path).expect("reopen recorder");
        let e2 = rec2
            .record(
                AuditEntryBuilder::new(
                    AuditEventKind::KillSwitchTriggered,
                    ExecutionMode::Act,
                    "double escape halt",
                )
                .kill_switch_reason("double_escape"),
            )
            .expect("record e2");
        assert_eq!(e2.prev_hash, e1.entry_hash);

        let verified = rec2.verify_chain().expect("chain must verify");
        assert_eq!(verified, 2);

        let _ = fs::remove_file(&path);
    }

    #[test]
    fn detects_tampered_log_line() {
        let path = temp_audit_path("tamper");
        let rec = FlightRecorder::open(&path).expect("open recorder");
        rec.record(AuditEntryBuilder::new(
            AuditEventKind::ActionBlocked,
            ExecutionMode::PointOnly,
            "blocked click in point-only mode",
        ))
        .expect("record entry");

        let original = fs::read_to_string(&path).expect("read audit log");
        let tampered = original.replace("blocked click", "allowed click");
        fs::write(&path, tampered).expect("write tampered audit log");

        let err = rec
            .verify_chain()
            .expect_err("tampered audit chain must fail verification");
        assert!(matches!(err, LocalDiveError::ChecksumMismatch { .. }));

        let _ = fs::remove_file(&path);
    }
}
