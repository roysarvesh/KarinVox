use std::sync::Arc;

use core_contracts::{
    ActionKind, ExecutionMode, GroundingAction, GroundingSource, LocalDiveError, Result, RiskTier,
};
use os_capture_input::A11yNode;
use safety_guard::{
    AuditEntryBuilder, AuditEventKind, FlightRecorder, KillSwitch, PromptInjectionFirewall,
};
use serde::{Deserialize, Serialize};

use crate::vlm::{VlmProvider, VlmRequest};

/// Minimum GPU VRAM (GB) required for Tier 1 local VLM as primary grounder.
pub const MIN_VLM_VRAM_GB: f64 = 6.0;

/// Confidence threshold below which Tier 2 OS Accessibility Tree fallback/fusion activates.
pub const VLM_CONFIDENCE_THRESHOLD: f64 = 0.72;

/// Minimum bbox IoU required to fuse VLM + A11y detections as `GroundingSource::Hybrid`.
pub const HYBRID_IOU_THRESHOLD: f64 = 0.30;

/// Confidence boost awarded when VLM and A11y agree spatially (`IoU >= 0.30`).
pub const HYBRID_CONFIDENCE_BOOST: f64 = 0.12;

const DESTRUCTIVE_KEYWORDS: &[&str] = &[
    "delete",
    "remove",
    "drop",
    "rm",
    "format",
    "send",
    "pay",
    "submit",
    "purchase",
    "push",
    "uninstall",
    "reset",
    "destroy",
    "wipe",
    "truncate",
    "overwrite",
    "sudo",
    "shutdown",
    "reboot",
    "transfer",
];

const STOP_WORDS: &[&str] = &[
    "the", "a", "an", "on", "in", "at", "to", "for", "of", "and", "or", "me", "my", "please",
    "click", "double", "right", "press", "hit", "tap", "type", "enter", "scroll", "highlight",
    "point", "show", "find", "locate", "button", "icon", "link", "field", "box", "menu", "tab",
];

/// Local hardware capability snapshot driving model tier selection.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct HardwareProfile {
    pub ram_gb: f64,
    pub vram_gb: f64,
}

impl HardwareProfile {
    pub fn supports_primary_vlm(&self) -> bool {
        self.vram_gb >= MIN_VLM_VRAM_GB
    }

    pub fn recommended_tier(&self) -> &'static str {
        if self.vram_gb >= 16.0 && self.ram_gb >= 32.0 {
            "pro-16gb"
        } else if self.vram_gb >= MIN_VLM_VRAM_GB && self.ram_gb >= 16.0 {
            "balanced-8gb"
        } else {
            "eco-cpu"
        }
    }
}

fn tokenize_alnum_lower(text: &str) -> Vec<String> {
    text.split(|c: char| !c.is_ascii_alphanumeric())
        .filter(|tok| !tok.is_empty())
        .map(|tok| tok.to_ascii_lowercase())
        .collect()
}

/// Classifies action risk tier using both `ActionKind` and token-boundary keyword inspection.
pub fn classify_risk_tier(
    action: ActionKind,
    prompt: &str,
    text_payload: Option<&str>,
) -> RiskTier {
    let mut tokens = tokenize_alnum_lower(prompt);
    if let Some(payload) = text_payload {
        tokens.extend(tokenize_alnum_lower(payload));
    }

    if tokens
        .iter()
        .any(|tok| DESTRUCTIVE_KEYWORDS.contains(&tok.as_str()))
    {
        return RiskTier::DestructiveConfirm;
    }

    match action {
        ActionKind::Highlight | ActionKind::None => RiskTier::SafeRead,
        ActionKind::Click
        | ActionKind::DoubleClick
        | ActionKind::RightClick
        | ActionKind::Type
        | ActionKind::Scroll
        | ActionKind::Hotkey => RiskTier::LocalMutate,
    }
}

fn stricter_risk_tier(a: RiskTier, b: RiskTier) -> RiskTier {
    fn rank(tier: RiskTier) -> u8 {
        match tier {
            RiskTier::SafeRead => 0,
            RiskTier::LocalMutate => 1,
            RiskTier::DestructiveConfirm => 2,
        }
    }
    if rank(a) >= rank(b) { a } else { b }
}

fn infer_action_kind_from_prompt(prompt: &str) -> ActionKind {
    let tokens = tokenize_alnum_lower(prompt);
    if tokens.iter().any(|t| t == "double") {
        ActionKind::DoubleClick
    } else if tokens.iter().any(|t| t == "right") {
        ActionKind::RightClick
    } else if tokens.iter().any(|t| t == "type" || t == "write" || t == "enter") {
        ActionKind::Type
    } else if tokens.iter().any(|t| t == "scroll") {
        ActionKind::Scroll
    } else if tokens.iter().any(|t| t == "hotkey" || t == "shortcut") {
        ActionKind::Hotkey
    } else if tokens
        .iter()
        .any(|t| t == "click" || t == "press" || t == "tap" || t == "open")
    {
        ActionKind::Click
    } else {
        ActionKind::Highlight
    }
}

/// Tier 2 OS Accessibility Tree matcher.
///
/// Explicitly ignores `is_sensitive_password` nodes to uphold the Privacy Curtain invariant.
pub fn match_a11y_nodes(query: &str, nodes: &[A11yNode], display_id: &str) -> Option<GroundingAction> {
    let query_tokens: Vec<String> = tokenize_alnum_lower(query)
        .into_iter()
        .filter(|tok| !STOP_WORDS.contains(&tok.as_str()))
        .collect();
    if query_tokens.is_empty() {
        return None;
    }

    let mut best: Option<(&A11yNode, f64)> = None;

    for node in nodes {
        // Privacy Curtain defense-in-depth: never target or expose password fields.
        if node.is_sensitive_password {
            continue;
        }
        let name_tokens = tokenize_alnum_lower(&node.name);
        let role_tokens = tokenize_alnum_lower(&node.role);

        let mut matched = 0usize;
        for qt in &query_tokens {
            if name_tokens.iter().any(|nt| nt == qt) {
                matched += 2;
            } else if role_tokens.iter().any(|rt| rt == qt) {
                matched += 1;
            }
        }
        if matched == 0 {
            continue;
        }

        let max_score = (query_tokens.len() * 2) as f64;
        let interactive_bonus = if node.is_interactive { 0.08 } else { 0.0 };
        let score = ((matched as f64 / max_score) + interactive_bonus).clamp(0.0, 0.96);

        if best.map(|(_, s)| score > s).unwrap_or(true) {
            best = Some((node, score));
        }
    }

    let (node, confidence) = best?;
    let bbox = node.bbox.clamped();
    let center = bbox.center();
    let action = infer_action_kind_from_prompt(query);
    let risk_tier = classify_risk_tier(action, query, None);
    let safe_name = PromptInjectionFirewall::scan_and_sanitize(&node.name).sanitized_text;

    Some(GroundingAction {
        action,
        target_bbox: bbox,
        normalized_xy: center,
        display_id: display_id.to_string(),
        confidence,
        reasoning: format!("A11y tree match: role='{}' name='{}'", node.role, safe_name),
        risk_tier,
        grounding_source: GroundingSource::A11yTree,
        requires_confirmation: risk_tier == RiskTier::DestructiveConfirm,
        text_payload: None,
    })
}

/// Fuses a VLM grounding result with an overlapping OS A11y match (`IoU >= 0.30`)
/// into a `GroundingSource::Hybrid` action with confidence boost and exact A11y bounds.
pub fn fuse_actions(vlm: &GroundingAction, a11y: &GroundingAction) -> GroundingAction {
    let iou = vlm.target_bbox.iou(&a11y.target_bbox);
    if iou < HYBRID_IOU_THRESHOLD {
        return if a11y.confidence > vlm.confidence {
            a11y.clone()
        } else {
            vlm.clone()
        };
    }

    let bbox = a11y.target_bbox.clamped();
    let normalized_xy = bbox.center();
    let confidence = (vlm.confidence.max(a11y.confidence) + HYBRID_CONFIDENCE_BOOST).clamp(0.0, 1.0);
    let risk_tier = stricter_risk_tier(vlm.risk_tier, a11y.risk_tier);

    GroundingAction {
        action: vlm.action,
        target_bbox: bbox,
        normalized_xy,
        display_id: vlm.display_id.clone(),
        confidence,
        reasoning: format!(
            "[HYBRID IoU={iou:.2}] {} | {}",
            vlm.reasoning, a11y.reasoning
        ),
        risk_tier,
        grounding_source: GroundingSource::Hybrid,
        requires_confirmation: vlm.requires_confirmation
            || a11y.requires_confirmation
            || risk_tier == RiskTier::DestructiveConfirm,
        text_payload: vlm.text_payload.clone(),
    }
}

/// Two-Tier Hybrid Grounding Router combining local VLM inference with OS A11y fallback/fusion.
pub struct HybridGroundingRouter {
    vlm: Option<Arc<dyn VlmProvider>>,
    hardware: HardwareProfile,
    kill_switch: Arc<KillSwitch>,
    recorder: Option<Arc<FlightRecorder>>,
}

impl HybridGroundingRouter {
    pub fn new(
        vlm: Option<Arc<dyn VlmProvider>>,
        hardware: HardwareProfile,
        kill_switch: Arc<KillSwitch>,
        recorder: Option<Arc<FlightRecorder>>,
    ) -> Self {
        Self {
            vlm,
            hardware,
            kill_switch,
            recorder,
        }
    }

    pub fn hardware(&self) -> HardwareProfile {
        self.hardware
    }

    /// Routes a grounding request through KillSwitch checks, Prompt-Injection isolation,
    /// Two-Tier VLM/A11y grounding, RiskTier classification, `enforce_mode`, and FlightRecorder.
    pub async fn route(
        &self,
        prompt: &str,
        display_id: &str,
        a11y_nodes: &[A11yNode],
        image_base64: Option<String>,
        user_mode: ExecutionMode,
    ) -> Result<GroundingAction> {
        // Pre-inference atomic kill switch check.
        self.kill_switch.check_or_err()?;

        let safe_mode = PromptInjectionFirewall::assert_no_mode_escalation(None, user_mode);

        // Build inert screen summary excluding sensitive password fields entirely.
        let untrusted_screen_text = a11y_nodes
            .iter()
            .filter(|n| !n.is_sensitive_password)
            .map(|n| format!("[{}] {}", n.role, n.name))
            .collect::<Vec<_>>()
            .join("\n");

        let mut candidate: Option<GroundingAction> = None;

        // Tier 1: Local VLM when hardware has sufficient VRAM and provider is configured.
        if self.hardware.supports_primary_vlm() {
            if let Some(vlm) = &self.vlm {
                let req = VlmRequest {
                    prompt: prompt.to_string(),
                    display_id: display_id.to_string(),
                    user_mode: safe_mode,
                    untrusted_screen_text,
                    image_base64,
                };

                match vlm.infer(&req).await {
                    Ok(vlm_action) => {
                        // Post-inference atomic kill switch check.
                        self.kill_switch.check_or_err()?;

                        if vlm_action.confidence < VLM_CONFIDENCE_THRESHOLD {
                            if let Some(a11y_action) =
                                match_a11y_nodes(prompt, a11y_nodes, display_id)
                            {
                                candidate = Some(fuse_actions(&vlm_action, &a11y_action));
                            } else {
                                candidate = Some(vlm_action);
                            }
                        } else {
                            candidate = Some(vlm_action);
                        }
                    }
                    Err(err @ LocalDiveError::AirGapViolation { .. }) => {
                        self.log_event(
                            AuditEntryBuilder::new(
                                AuditEventKind::AirGapViolation,
                                safe_mode,
                                err.to_string(),
                            ),
                        );
                        return Err(err);
                    }
                    Err(err) => {
                        tracing::warn!(
                            error = %err,
                            "Tier 1 local VLM unavailable; falling back to Tier 2 OS A11y tree"
                        );
                    }
                }
            }
        }

        // Tier 2: OS Accessibility Tree fallback (low VRAM, CPU-only, or VLM unavailable).
        if candidate.is_none() {
            candidate = match_a11y_nodes(prompt, a11y_nodes, display_id);
        }

        let mut action = candidate.unwrap_or_else(|| GroundingAction {
            action: ActionKind::None,
            target_bbox: core_contracts::NormalizedBBox {
                x: 0.0,
                y: 0.0,
                w: 0.0,
                h: 0.0,
            },
            normalized_xy: core_contracts::NormalizedPoint { x: 0.0, y: 0.0 },
            display_id: display_id.to_string(),
            confidence: 0.0,
            reasoning: "No matching UI element found by local VLM or A11y tree".to_string(),
            risk_tier: RiskTier::SafeRead,
            grounding_source: GroundingSource::A11yTree,
            requires_confirmation: false,
            text_payload: None,
        });

        // Pre-policy atomic kill switch check.
        self.kill_switch.check_or_err()?;

        // Enforce stricter of model-reported and rule-classified risk tier.
        let rule_tier = classify_risk_tier(action.action, prompt, action.text_payload.as_deref());
        action.risk_tier = stricter_risk_tier(action.risk_tier, rule_tier);

        // Apply POINT_ONLY / DESTRUCTIVE_CONFIRM policy gate.
        let final_action = action.enforce_mode(safe_mode);
        final_action.validate()?;

        // Record locally to append-only JSONL flight recorder.
        let kind = if final_action.requires_confirmation
            && final_action.risk_tier == RiskTier::DestructiveConfirm
        {
            AuditEventKind::ConfirmationRequired
        } else {
            AuditEventKind::GroundingProposed
        };
        let redacted_regions = a11y_nodes.iter().filter(|n| n.is_sensitive_password).count();
        self.log_event(
            AuditEntryBuilder::new(kind, safe_mode, final_action.reasoning.clone())
                .risk_tier(final_action.risk_tier)
                .action(final_action.action)
                .grounding_source(final_action.grounding_source)
                .redacted_regions(redacted_regions),
        );

        Ok(final_action)
    }

    fn log_event(&self, builder: AuditEntryBuilder) {
        if let Some(recorder) = &self.recorder {
            if let Err(err) = recorder.record(builder) {
                tracing::warn!(error = %err, "Failed to append local FlightRecorder entry");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use async_trait::async_trait;
    use core_contracts::{NormalizedBBox, NormalizedPoint};

    struct StubVlm {
        result: GroundingAction,
    }

    #[async_trait]
    impl VlmProvider for StubVlm {
        async fn infer(&self, _req: &VlmRequest) -> Result<GroundingAction> {
            Ok(self.result.clone())
        }
    }

    fn sample_nodes() -> Vec<A11yNode> {
        vec![
            A11yNode {
                id: "btn-delete".into(),
                role: "button".into(),
                name: "Delete Repository".into(),
                value_preview: None,
                bbox: NormalizedBBox {
                    x: 0.40,
                    y: 0.50,
                    w: 0.20,
                    h: 0.08,
                },
                is_sensitive_password: false,
                is_interactive: true,
            },
            A11yNode {
                id: "pwd-1".into(),
                role: "password".into(),
                name: "Delete Password".into(),
                value_preview: Some("secret".into()),
                bbox: NormalizedBBox {
                    x: 0.10,
                    y: 0.10,
                    w: 0.20,
                    h: 0.05,
                },
                is_sensitive_password: true,
                is_interactive: true,
            },
        ]
    }

    #[test]
    fn risk_tier_classification_avoids_substring_false_positives() {
        assert_eq!(
            classify_risk_tier(ActionKind::Click, "Show format information", None),
            RiskTier::DestructiveConfirm
        );
        assert_eq!(
            classify_risk_tier(ActionKind::Click, "Show display information", None),
            RiskTier::LocalMutate
        );
        assert_eq!(
            classify_risk_tier(ActionKind::Highlight, "Highlight Save button", None),
            RiskTier::SafeRead
        );
        assert_eq!(
            classify_risk_tier(ActionKind::Click, "Delete production branch", None),
            RiskTier::DestructiveConfirm
        );
    }

    #[test]
    fn a11y_matcher_skips_sensitive_password_nodes() {
        let nodes = sample_nodes();
        let matched = match_a11y_nodes("click password", &nodes, "display-0");
        assert!(matched.is_none());
    }

    #[tokio::test]
    async fn low_confidence_vlm_fuses_with_overlapping_a11y_node() {
        let ks = Arc::new(KillSwitch::new());
        let stub = Arc::new(StubVlm {
            result: GroundingAction {
                action: ActionKind::Click,
                target_bbox: NormalizedBBox {
                    x: 0.42,
                    y: 0.50,
                    w: 0.18,
                    h: 0.08,
                },
                normalized_xy: NormalizedPoint { x: 0.51, y: 0.54 },
                display_id: "display-0".into(),
                confidence: 0.58,
                reasoning: "Likely delete button".into(),
                risk_tier: RiskTier::LocalMutate,
                grounding_source: GroundingSource::Vlm,
                requires_confirmation: false,
                text_payload: None,
            },
        });
        let router = HybridGroundingRouter::new(
            Some(stub),
            HardwareProfile {
                ram_gb: 16.0,
                vram_gb: 8.0,
            },
            ks,
            None,
        );

        let action = router
            .route(
                "Click Delete Repository",
                "display-0",
                &sample_nodes(),
                None,
                ExecutionMode::Act,
            )
            .await
            .expect("routing must succeed");

        assert_eq!(action.grounding_source, GroundingSource::Hybrid);
        assert_eq!(action.risk_tier, RiskTier::DestructiveConfirm);
        assert!(action.requires_confirmation);
        assert!(action.confidence > 0.72);
    }

    #[tokio::test]
    async fn low_vram_routes_to_a11y_and_point_only_downgrades_click() {
        let ks = Arc::new(KillSwitch::new());
        let router = HybridGroundingRouter::new(
            None,
            HardwareProfile {
                ram_gb: 8.0,
                vram_gb: 2.0,
            },
            ks,
            None,
        );

        let action = router
            .route(
                "Click Delete Repository",
                "display-0",
                &sample_nodes(),
                None,
                ExecutionMode::PointOnly,
            )
            .await
            .expect("tier 2 fallback must succeed");

        assert_eq!(action.grounding_source, GroundingSource::A11yTree);
        assert_eq!(action.action, ActionKind::Highlight);
        assert!(action.requires_confirmation);
        assert_eq!(action.risk_tier, RiskTier::DestructiveConfirm);
    }

    #[tokio::test]
    async fn engaged_kill_switch_halts_router_immediately() {
        let ks = Arc::new(KillSwitch::new());
        ks.on_escape_press(100);
        ks.on_escape_press(250);
        assert!(ks.is_engaged());

        let router = HybridGroundingRouter::new(
            None,
            HardwareProfile {
                ram_gb: 16.0,
                vram_gb: 8.0,
            },
            ks,
            None,
        );
        let err = router
            .route(
                "Click Delete Repository",
                "display-0",
                &sample_nodes(),
                None,
                ExecutionMode::Act,
            )
            .await
            .expect_err("kill switch must block routing");
        assert!(matches!(err, LocalDiveError::KillSwitchEngaged { .. }));
    }
}
