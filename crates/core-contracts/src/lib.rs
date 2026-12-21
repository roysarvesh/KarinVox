pub mod coordinates;
pub mod error;
pub mod grounding;
pub mod ipc;

pub use coordinates::{
    bbox_to_overlay_css, compute_virtual_bounds, find_display_for_physical_point,
    norm_to_overlay_css, norm_to_physical, physical_to_norm, DisplayInfo, DisplayTopology,
    VirtualBounds,
};
pub use error::{LocalDiveError, Result};
pub use grounding::{
    ActionKind, ExecutionMode, GroundingAction, GroundingSource, NormalizedBBox, NormalizedPoint,
    RiskTier,
};
pub use ipc::{IpcEventEnvelope, IpcEventName, SystemStatus};
