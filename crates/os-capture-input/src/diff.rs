use core_contracts::{LocalDiveError, NormalizedBBox, Result};
use serde::{Deserialize, Serialize};

use crate::traits::RawFrame;

pub const DEFAULT_GRID_COLS: u32 = 8;
pub const DEFAULT_GRID_ROWS: u32 = 8;
/// Default minimum fraction of dirty tiles required to emit a frame (2.5%).
pub const DEFAULT_CHANGE_THRESHOLD: f64 = 0.025;
/// Default per-tile mean RGB/luma delta (on 0..=255 scale) required to mark a tile dirty.
pub const DEFAULT_TILE_DELTA_THRESHOLD: f64 = 6.0;

/// Configuration for tile-based frame diffing.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct DiffConfig {
    pub grid_cols: u32,
    pub grid_rows: u32,
    /// Minimum ratio of dirty tiles `[0.0, 1.0]` required to mark a frame as changed.
    pub change_threshold: f64,
    /// Per-tile mean luma/RGB delta `[0.0, 255.0]` required to mark a tile as dirty.
    pub tile_delta_threshold: f64,
}

impl Default for DiffConfig {
    fn default() -> Self {
        Self {
            grid_cols: DEFAULT_GRID_COLS,
            grid_rows: DEFAULT_GRID_ROWS,
            change_threshold: DEFAULT_CHANGE_THRESHOLD,
            tile_delta_threshold: DEFAULT_TILE_DELTA_THRESHOLD,
        }
    }
}

impl DiffConfig {
    pub fn validate(&self) -> Result<()> {
        if self.grid_cols == 0 || self.grid_rows == 0 {
            return Err(LocalDiveError::SchemaValidationError(format!(
                "Diff grid dimensions must be > 0, got {}x{}",
                self.grid_cols, self.grid_rows
            )));
        }
        if !self.change_threshold.is_finite() || !(0.0..=1.0).contains(&self.change_threshold) {
            return Err(LocalDiveError::SchemaValidationError(format!(
                "change_threshold must be in [0.0, 1.0], got {}",
                self.change_threshold
            )));
        }
        if !self.tile_delta_threshold.is_finite()
            || !(0.0..=255.0).contains(&self.tile_delta_threshold)
        {
            return Err(LocalDiveError::SchemaValidationError(format!(
                "tile_delta_threshold must be in [0.0, 255.0], got {}",
                self.tile_delta_threshold
            )));
        }
        Ok(())
    }
}

/// Output of comparing a candidate frame against the last emitted reference frame.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct DiffResult {
    /// True when `changed_ratio >= change_threshold` (or on initial/resized frame).
    pub changed: bool,
    /// Fraction of evaluated tiles that exceeded `tile_delta_threshold`.
    pub changed_ratio: f64,
    /// `(col, row)` coordinates of tiles that changed.
    pub dirty_tiles: Vec<(u32, u32)>,
    /// Normalized bounding box enclosing all dirty tiles, if any.
    pub dirty_bbox: Option<NormalizedBBox>,
    /// True when the caller should emit this frame downstream (`changed || force_emit`).
    pub emitted: bool,
    /// True when emission was explicitly forced (e.g. PTT trigger).
    pub forced: bool,
}

#[derive(Debug, Clone)]
struct ReferenceFrame {
    display_id: String,
    width: u32,
    height: u32,
    stride: usize,
    rgba: Vec<u8>,
}

/// Stateful 8x8 (configurable) tile frame differ that suppresses idle frames.
///
/// The internal reference frame is updated only when a frame is emitted so slow,
/// incremental changes accumulate until they cross `change_threshold` instead
/// of being silently swallowed frame by frame.
#[derive(Debug, Clone)]
pub struct FrameDiffer {
    config: DiffConfig,
    previous: Option<ReferenceFrame>,
}

impl Default for FrameDiffer {
    fn default() -> Self {
        Self {
            config: DiffConfig::default(),
            previous: None,
        }
    }
}

impl FrameDiffer {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn with_config(config: DiffConfig) -> Result<Self> {
        config.validate()?;
        Ok(Self {
            config,
            previous: None,
        })
    }

    pub fn with_threshold(change_threshold: f64) -> Result<Self> {
        Self::with_config(DiffConfig {
            change_threshold,
            ..DiffConfig::default()
        })
    }

    pub fn config(&self) -> &DiffConfig {
        &self.config
    }

    /// Clears the stored reference frame so the next frame always emits.
    pub fn reset(&mut self) {
        self.previous = None;
    }

    /// Compares `frame` against the last emitted reference frame using tile mean RGB/luma deltas.
    ///
    /// Emits when `changed_ratio >= config.change_threshold` OR `force_emit == true`.
    pub fn diff(&mut self, frame: &RawFrame, force_emit: bool) -> Result<DiffResult> {
        frame.validate()?;

        let dimension_changed = match &self.previous {
            Some(prev) => {
                prev.display_id != frame.display_id
                    || prev.width != frame.width
                    || prev.height != frame.height
            }
            None => true,
        };

        if dimension_changed {
            let mut dirty_tiles =
                Vec::with_capacity((self.config.grid_cols * self.config.grid_rows) as usize);
            for ty in 0..self.config.grid_rows {
                for tx in 0..self.config.grid_cols {
                    dirty_tiles.push((tx, ty));
                }
            }
            self.store_reference(frame);
            return Ok(DiffResult {
                changed: true,
                changed_ratio: 1.0,
                dirty_tiles,
                dirty_bbox: Some(NormalizedBBox {
                    x: 0.0,
                    y: 0.0,
                    w: 1.0,
                    h: 1.0,
                }),
                emitted: true,
                forced: force_emit,
            });
        }

        let prev = self
            .previous
            .as_ref()
            .expect("previous frame checked above");
        let cols = self.config.grid_cols;
        let rows = self.config.grid_rows;

        let mut dirty_tiles = Vec::new();
        let mut evaluated_tiles: u64 = 0;

        let mut min_px = frame.width;
        let mut min_py = frame.height;
        let mut max_px: u32 = 0;
        let mut max_py: u32 = 0;

        for ty in 0..rows {
            let y0 = (ty as u64 * frame.height as u64 / rows as u64) as u32;
            let y1 = ((ty as u64 + 1) * frame.height as u64 / rows as u64) as u32;
            if y0 >= y1 {
                continue;
            }
            for tx in 0..cols {
                let x0 = (tx as u64 * frame.width as u64 / cols as u64) as u32;
                let x1 = ((tx as u64 + 1) * frame.width as u64 / cols as u64) as u32;
                if x0 >= x1 {
                    continue;
                }
                evaluated_tiles += 1;

                let mean_delta = compute_tile_mean_delta(prev, frame, x0, y0, x1, y1);
                if mean_delta >= self.config.tile_delta_threshold {
                    dirty_tiles.push((tx, ty));
                    min_px = min_px.min(x0);
                    min_py = min_py.min(y0);
                    max_px = max_px.max(x1);
                    max_py = max_py.max(y1);
                }
            }
        }

        let changed_ratio = if evaluated_tiles == 0 {
            0.0
        } else {
            (dirty_tiles.len() as f64 / evaluated_tiles as f64).clamp(0.0, 1.0)
        };

        let dirty_bbox = if dirty_tiles.is_empty() {
            None
        } else {
            let w_f = frame.width as f64;
            let h_f = frame.height as f64;
            Some(
                NormalizedBBox {
                    x: min_px as f64 / w_f,
                    y: min_py as f64 / h_f,
                    w: (max_px - min_px) as f64 / w_f,
                    h: (max_py - min_py) as f64 / h_f,
                }
                .clamped(),
            )
        };

        let changed = changed_ratio >= self.config.change_threshold;
        let emitted = changed || force_emit;

        if emitted {
            self.store_reference(frame);
        }

        Ok(DiffResult {
            changed,
            changed_ratio,
            dirty_tiles,
            dirty_bbox,
            emitted,
            forced: force_emit,
        })
    }

    fn store_reference(&mut self, frame: &RawFrame) {
        self.previous = Some(ReferenceFrame {
            display_id: frame.display_id.clone(),
            width: frame.width,
            height: frame.height,
            stride: frame.stride,
            rgba: frame.rgba.clone(),
        });
    }
}

/// Computes the mean per-pixel delta within `[x0..x1, y0..y1)`.
///
/// Uses `max(luma_delta, mean_rgb_delta)` so both brightness changes and pure
/// equal-luminance hue changes (e.g. red to blue indicators) are detected.
fn compute_tile_mean_delta(
    prev: &ReferenceFrame,
    curr: &RawFrame,
    x0: u32,
    y0: u32,
    x1: u32,
    y1: u32,
) -> f64 {
    let mut sum_delta = 0.0_f64;
    let mut count: u64 = 0;

    for y in y0..y1 {
        let prev_row = y as usize * prev.stride;
        let curr_row = y as usize * curr.stride;
        for x in x0..x1 {
            let col = x as usize * 4;
            let pi = prev_row + col;
            let ci = curr_row + col;

            let dr = (curr.rgba[ci] as f64 - prev.rgba[pi] as f64).abs();
            let dg = (curr.rgba[ci + 1] as f64 - prev.rgba[pi + 1] as f64).abs();
            let db = (curr.rgba[ci + 2] as f64 - prev.rgba[pi + 2] as f64).abs();

            let rgb_delta = (dr + dg + db) / 3.0;
            let luma_delta = 0.299 * dr + 0.587 * dg + 0.114 * db;
            sum_delta += luma_delta.max(rgb_delta);
            count += 1;
        }
    }

    if count == 0 {
        0.0
    } else {
        sum_delta / count as f64
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_frame(display_id: &str, width: u32, height: u32, rgba: [u8; 4], seq: u64) -> RawFrame {
        let stride = width as usize * 4;
        let mut buf = vec![0u8; stride * height as usize];
        for px in buf.chunks_exact_mut(4) {
            px.copy_from_slice(&rgba);
        }
        RawFrame {
            display_id: display_id.to_string(),
            width,
            height,
            stride,
            rgba: buf,
            timestamp_ms: seq * 16,
            sequence: seq,
        }
    }

    fn paint_tile(frame: &mut RawFrame, tile_x: u32, tile_y: u32, cols: u32, rows: u32, rgba: [u8; 4]) {
        let x0 = tile_x * frame.width / cols;
        let x1 = (tile_x + 1) * frame.width / cols;
        let y0 = tile_y * frame.height / rows;
        let y1 = (tile_y + 1) * frame.height / rows;
        for y in y0..y1 {
            for x in x0..x1 {
                let idx = y as usize * frame.stride + x as usize * 4;
                frame.rgba[idx..idx + 4].copy_from_slice(&rgba);
            }
        }
    }

    #[test]
    fn first_frame_always_emits_full_dirty_bbox() {
        let mut differ = FrameDiffer::new();
        let f1 = make_frame("d0", 64, 64, [20, 20, 20, 255], 1);
        let res = differ.diff(&f1, false).unwrap();

        assert!(res.changed);
        assert!(res.emitted);
        assert!(!res.forced);
        assert_eq!(res.changed_ratio, 1.0);
        assert_eq!(res.dirty_tiles.len(), 64);
        assert_eq!(
            res.dirty_bbox,
            Some(NormalizedBBox {
                x: 0.0,
                y: 0.0,
                w: 1.0,
                h: 1.0
            })
        );
    }

    #[test]
    fn suppresses_identical_and_below_threshold_frames() {
        let mut differ = FrameDiffer::new();
        let base = make_frame("d0", 64, 64, [100, 100, 100, 255], 1);
        assert!(differ.diff(&base, false).unwrap().emitted);

        // Identical frame
        let same = make_frame("d0", 64, 64, [100, 100, 100, 255], 2);
        let r_same = differ.diff(&same, false).unwrap();
        assert!(!r_same.changed);
        assert!(!r_same.emitted);
        assert_eq!(r_same.changed_ratio, 0.0);
        assert!(r_same.dirty_tiles.is_empty());
        assert!(r_same.dirty_bbox.is_none());

        // 1 out of 64 tiles changed = 1.5625% < 2.5% threshold
        let mut one_tile = base.clone();
        one_tile.sequence = 3;
        paint_tile(&mut one_tile, 2, 3, 8, 8, [220, 220, 220, 255]);
        let r_one = differ.diff(&one_tile, false).unwrap();
        assert!(!r_one.changed);
        assert!(!r_one.emitted);
        assert_eq!(r_one.dirty_tiles, vec![(2, 3)]);
        assert!((r_one.changed_ratio - (1.0 / 64.0)).abs() < 1e-9);
    }

    #[test]
    fn emits_when_dirty_ratio_meets_or_exceeds_threshold() {
        let mut differ = FrameDiffer::new();
        let base = make_frame("d0", 64, 64, [40, 40, 40, 255], 1);
        assert!(differ.diff(&base, false).unwrap().emitted);

        // 2 out of 64 tiles changed = 3.125% >= 2.5% threshold
        let mut two_tiles = base.clone();
        two_tiles.sequence = 2;
        paint_tile(&mut two_tiles, 1, 2, 8, 8, [255, 255, 255, 255]);
        paint_tile(&mut two_tiles, 2, 3, 8, 8, [255, 255, 255, 255]);

        let res = differ.diff(&two_tiles, false).unwrap();
        assert!(res.changed);
        assert!(res.emitted);
        assert!(!res.forced);
        assert_eq!(res.dirty_tiles, vec![(1, 2), (2, 3)]);
        assert!((res.changed_ratio - (2.0 / 64.0)).abs() < 1e-9);
        assert_eq!(
            res.dirty_bbox,
            Some(NormalizedBBox {
                x: 0.125,
                y: 0.25,
                w: 0.25,
                h: 0.25
            })
        );
    }

    #[test]
    fn force_emit_overrides_threshold_for_ptt_trigger() {
        let mut differ = FrameDiffer::new();
        let base = make_frame("d0", 64, 64, [50, 50, 50, 255], 1);
        assert!(differ.diff(&base, false).unwrap().emitted);

        let same = make_frame("d0", 64, 64, [50, 50, 50, 255], 2);
        let res = differ.diff(&same, true).unwrap();
        assert!(!res.changed);
        assert!(res.emitted);
        assert!(res.forced);
        assert_eq!(res.changed_ratio, 0.0);
    }

    #[test]
    fn suppressed_changes_accumulate_against_last_emitted_reference() {
        let mut differ = FrameDiffer::new();
        let base = make_frame("d0", 64, 64, [10, 10, 10, 255], 1);
        assert!(differ.diff(&base, false).unwrap().emitted);

        let mut step1 = base.clone();
        paint_tile(&mut step1, 0, 0, 8, 8, [200, 200, 200, 255]);
        assert!(!differ.diff(&step1, false).unwrap().emitted);

        // Changing a second tile in step2 must still see step1's tile as dirty
        let mut step2 = step1.clone();
        paint_tile(&mut step2, 7, 7, 8, 8, [200, 200, 200, 255]);
        let res = differ.diff(&step2, false).unwrap();
        assert!(res.changed);
        assert!(res.emitted);
        assert_eq!(res.dirty_tiles.len(), 2);
    }

    #[test]
    fn detects_pure_hue_change_and_rejects_invalid_config() {
        let mut differ = FrameDiffer::new();
        let red = make_frame("d0", 64, 64, [120, 0, 0, 255], 1);
        assert!(differ.diff(&red, false).unwrap().emitted);

        let blue = make_frame("d0", 64, 64, [0, 0, 120, 255], 2);
        let res = differ.diff(&blue, false).unwrap();
        assert!(res.changed);
        assert!(res.emitted);

        assert!(FrameDiffer::with_threshold(1.5).is_err());
        assert!(FrameDiffer::with_config(DiffConfig {
            grid_cols: 0,
            ..DiffConfig::default()
        })
        .is_err());
    }
}
