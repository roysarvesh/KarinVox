use serde::{Deserialize, Serialize};

use crate::error::{LocalDiveError, Result};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum ExecutionMode {
    PointOnly,
    Act,
}

impl Default for ExecutionMode {
    fn default() -> Self {
        Self::PointOnly
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ActionKind {
    Highlight,
    Click,
    DoubleClick,
    RightClick,
    Type,
    Scroll,
    Hotkey,
    None,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum RiskTier {
    SafeRead,
    LocalMutate,
    DestructiveConfirm,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum GroundingSource {
    Vlm,
    A11yTree,
    Hybrid,
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct NormalizedBBox {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

impl NormalizedBBox {
    pub fn clamped(self) -> Self {
        let x = self.x.clamp(0.0, 1.0);
        let y = self.y.clamp(0.0, 1.0);
        let w = self.w.clamp(0.0, 1.0 - x);
        let h = self.h.clamp(0.0, 1.0 - y);
        Self { x, y, w, h }
    }

    pub fn center(self) -> NormalizedPoint {
        let c = self.clamped();
        NormalizedPoint {
            x: (c.x + c.w * 0.5).clamp(0.0, 1.0),
            y: (c.y + c.h * 0.5).clamp(0.0, 1.0),
        }
    }

    pub fn iou(&self, other: &NormalizedBBox) -> f64 {
        let x1 = self.x.max(other.x);
        let y1 = self.y.max(other.y);
        let x2 = (self.x + self.w).min(other.x + other.w);
        let y2 = (self.y + self.h).min(other.y + other.h);
        let inter = (x2 - x1).max(0.0) * (y2 - y1).max(0.0);
        let union = (self.w * self.h) + (other.w * other.h) - inter;
        if union <= 0.0 {
            0.0
        } else {
            inter / union
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct NormalizedPoint {
    pub x: f64,
    pub y: f64,
}

impl NormalizedPoint {
    pub fn clamped(self) -> Self {
        Self {
            x: self.x.clamp(0.0, 1.0),
            y: self.y.clamp(0.0, 1.0),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct GroundingAction {
    pub action: ActionKind,
    pub target_bbox: NormalizedBBox,
    pub normalized_xy: NormalizedPoint,
    pub display_id: String,
    pub confidence: f64,
    pub reasoning: String,
    pub risk_tier: RiskTier,
    pub grounding_source: GroundingSource,
    pub requires_confirmation: bool,
    pub text_payload: Option<String>,
}

impl GroundingAction {
    pub fn validate(&self) -> Result<()> {
        if !(0.0..=1.0).contains(&self.confidence) || !self.confidence.is_finite() {
            return Err(LocalDiveError::SchemaValidationError(format!(
                "confidence must be in [0.0, 1.0], got {}",
                self.confidence
            )));
        }
        for (x, y) in [
            (self.target_bbox.x, self.target_bbox.y),
            (self.target_bbox.w, self.target_bbox.h),
            (self.normalized_xy.x, self.normalized_xy.y),
        ] {
            if !(0.0..=1.0).contains(&x) || !(0.0..=1.0).contains(&y) {
                return Err(LocalDiveError::CoordinateOutOfBounds { x, y });
            }
        }
        if self.display_id.trim().is_empty() {
            return Err(LocalDiveError::SchemaValidationError(
                "display_id cannot be empty".into(),
            ));
        }
        Ok(())
    }

    pub fn enforce_mode(&self, mode: ExecutionMode) -> Self {
        let mut next = self.clone();
        next.target_bbox = next.target_bbox.clamped();
        next.normalized_xy = next.normalized_xy.clamped();
        if mode == ExecutionMode::PointOnly
            && !matches!(next.action, ActionKind::Highlight | ActionKind::None)
        {
            next.action = ActionKind::Highlight;
            next.requires_confirmation = true;
            next.reasoning = format!("[POINT_ONLY Ghost Preview] {}", next.reasoning);
        } else if next.risk_tier == RiskTier::DestructiveConfirm {
            next.requires_confirmation = true;
        }
        next
    }
}
