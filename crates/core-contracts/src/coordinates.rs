use serde::{Deserialize, Serialize};

use crate::error::{LocalDiveError, Result};
use crate::grounding::NormalizedBBox;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DisplayInfo {
    pub id: String,
    pub origin_x: i32,
    pub origin_y: i32,
    pub physical_width: u32,
    pub physical_height: u32,
    pub scale_factor: f64,
    pub is_primary: bool,
}

impl DisplayInfo {
    pub fn logical_size(&self) -> Result<(f64, f64)> {
        if self.scale_factor <= 0.0 || !self.scale_factor.is_finite() {
            return Err(LocalDiveError::SchemaValidationError(format!(
                "Invalid scale_factor {} for display {}",
                self.scale_factor, self.id
            )));
        }
        Ok((
            self.physical_width as f64 / self.scale_factor,
            self.physical_height as f64 / self.scale_factor,
        ))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct VirtualBounds {
    pub min_x: i32,
    pub min_y: i32,
    pub max_x: i32,
    pub max_y: i32,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DisplayTopology {
    pub displays: Vec<DisplayInfo>,
    pub virtual_bounds: VirtualBounds,
}

pub fn compute_virtual_bounds(displays: &[DisplayInfo]) -> Result<VirtualBounds> {
    if displays.is_empty() {
        return Err(LocalDiveError::SchemaValidationError(
            "Display list must be non-empty".into(),
        ));
    }
    let mut min_x = i32::MAX;
    let mut min_y = i32::MAX;
    let mut max_x = i32::MIN;
    let mut max_y = i32::MIN;

    for d in displays {
        min_x = min_x.min(d.origin_x);
        min_y = min_y.min(d.origin_y);
        max_x = max_x.max(d.origin_x + d.physical_width as i32);
        max_y = max_y.max(d.origin_y + d.physical_height as i32);
    }

    Ok(VirtualBounds {
        min_x,
        min_y,
        max_x,
        max_y,
    })
}

pub fn norm_to_physical(display: &DisplayInfo, nx: f64, ny: f64) -> (i32, i32) {
    let cx = nx.clamp(0.0, 1.0);
    let cy = ny.clamp(0.0, 1.0);
    let px = (display.origin_x as f64 + cx * display.physical_width as f64).round() as i32;
    let py = (display.origin_y as f64 + cy * display.physical_height as f64).round() as i32;
    (px, py)
}

pub fn physical_to_norm(display: &DisplayInfo, phys_x: i32, phys_y: i32) -> (f64, f64) {
    let nx = ((phys_x - display.origin_x) as f64 / display.physical_width as f64).clamp(0.0, 1.0);
    let ny = ((phys_y - display.origin_y) as f64 / display.physical_height as f64).clamp(0.0, 1.0);
    (nx, ny)
}

pub fn norm_to_overlay_css(display: &DisplayInfo, nx: f64, ny: f64) -> (f64, f64) {
    let cx = nx.clamp(0.0, 1.0);
    let cy = ny.clamp(0.0, 1.0);
    let css_x = (cx * display.physical_width as f64) / display.scale_factor;
    let css_y = (cy * display.physical_height as f64) / display.scale_factor;
    (css_x, css_y)
}

pub fn bbox_to_overlay_css(display: &DisplayInfo, bbox: &NormalizedBBox) -> (f64, f64, f64, f64) {
    let (x, y) = norm_to_overlay_css(display, bbox.x, bbox.y);
    let w = (bbox.w.clamp(0.0, 1.0) * display.physical_width as f64) / display.scale_factor;
    let h = (bbox.h.clamp(0.0, 1.0) * display.physical_height as f64) / display.scale_factor;
    (x, y, w, h)
}

pub fn find_display_for_physical_point(
    displays: &[DisplayInfo],
    phys_x: i32,
    phys_y: i32,
) -> Option<&DisplayInfo> {
    displays.iter().find(|d| {
        phys_x >= d.origin_x
            && phys_x < d.origin_x + d.physical_width as i32
            && phys_y >= d.origin_y
            && phys_y < d.origin_y + d.physical_height as i32
    })
}
