use core_contracts::{NormalizedBBox, Result};
use serde::{Deserialize, Serialize};

use crate::traits::{A11yNode, RawFrame};

/// Default window-title substrings that trigger full-frame blackout before a frame leaves capture.
pub const DEFAULT_SENSITIVE_WINDOW_KEYWORDS: &[&str] = &[
    "1password",
    "bitwarden",
    "keychain",
    "keepass",
    "lastpass",
    "dashlane",
    "proton pass",
    "enpass",
    "vaultwarden",
];

/// Summary of pixels redacted by [`PrivacyCurtain::apply`].
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RedactionReport {
    /// Number of non-empty regions masked (or `1` for full-window blackout).
    pub redacted_regions: usize,
    /// Ratio of unique pixels masked to total frame pixels `[0.0, 1.0]`.
    pub masked_pixel_ratio: f64,
    /// True when the active window title matched a sensitive keyword and the entire frame was blacked out.
    pub window_blacked_out: bool,
    /// The matched sensitive keyword, when `window_blacked_out` is true.
    pub matched_window_keyword: Option<String>,
}

/// P0 Safety Invariant: paints solid opaque black `[0, 0, 0, 255]` over password fields,
/// user-defined privacy zones, and sensitive windows *before* frames leave the capture layer.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PrivacyCurtain {
    custom_zones: Vec<NormalizedBBox>,
    sensitive_window_keywords: Vec<String>,
}

impl Default for PrivacyCurtain {
    fn default() -> Self {
        Self::new()
    }
}

impl PrivacyCurtain {
    pub fn new() -> Self {
        Self {
            custom_zones: Vec::new(),
            sensitive_window_keywords: DEFAULT_SENSITIVE_WINDOW_KEYWORDS
                .iter()
                .map(|s| (*s).to_string())
                .collect(),
        }
    }

    pub fn with_zones_and_keywords(zones: Vec<NormalizedBBox>, keywords: Vec<String>) -> Self {
        let mut curtain = Self {
            custom_zones: zones.into_iter().map(|z| z.clamped()).collect(),
            sensitive_window_keywords: Vec::new(),
        };
        for kw in keywords {
            curtain.add_sensitive_window_keyword(kw);
        }
        curtain
    }

    pub fn add_zone(&mut self, zone: NormalizedBBox) {
        self.custom_zones.push(zone.clamped());
    }

    pub fn clear_zones(&mut self) {
        self.custom_zones.clear();
    }

    pub fn zones(&self) -> &[NormalizedBBox] {
        &self.custom_zones
    }

    pub fn add_sensitive_window_keyword(&mut self, keyword: impl Into<String>) {
        let normalized = keyword.into().trim().to_lowercase();
        if !normalized.is_empty() && !self.sensitive_window_keywords.contains(&normalized) {
            self.sensitive_window_keywords.push(normalized);
        }
    }

    pub fn sensitive_window_keywords(&self) -> &[String] {
        &self.sensitive_window_keywords
    }

    /// Returns the first configured sensitive keyword matched by `window_title` (case-insensitive).
    pub fn match_sensitive_window(&self, window_title: &str) -> Option<&str> {
        let lower = window_title.to_lowercase();
        self.sensitive_window_keywords
            .iter()
            .map(String::as_str)
            .find(|kw| lower.contains(kw))
    }

    /// Mutates `frame` in place, painting solid opaque black RGBA pixels `[0, 0, 0, 255]`
    /// over:
    /// 1. The entire frame if `active_window_title` matches a sensitive window keyword.
    /// 2. Any `A11yNode` with `is_sensitive_password == true`.
    /// 3. Any user-configured privacy zone.
    pub fn apply(
        &self,
        frame: &mut RawFrame,
        a11y_nodes: &[A11yNode],
        active_window_title: Option<&str>,
    ) -> Result<RedactionReport> {
        frame.validate()?;

        if let Some(title) = active_window_title {
            if let Some(keyword) = self.match_sensitive_window(title) {
                paint_full_frame_black(frame);
                return Ok(RedactionReport {
                    redacted_regions: 1,
                    masked_pixel_ratio: 1.0,
                    window_blacked_out: true,
                    matched_window_keyword: Some(keyword.to_string()),
                });
            }
        }

        let mut pixel_rects = Vec::new();
        for node in a11y_nodes {
            if node.is_sensitive_password {
                if let Some(rect) = bbox_to_pixel_rect(node.bbox, frame.width, frame.height) {
                    pixel_rects.push(rect);
                }
            }
        }
        for zone in &self.custom_zones {
            if let Some(rect) = bbox_to_pixel_rect(*zone, frame.width, frame.height) {
                pixel_rects.push(rect);
            }
        }

        if pixel_rects.is_empty() {
            return Ok(RedactionReport {
                redacted_regions: 0,
                masked_pixel_ratio: 0.0,
                window_blacked_out: false,
                matched_window_keyword: None,
            });
        }

        let total_pixels = frame.width as u64 * frame.height as u64;
        let masked_pixels = if pixel_rects.len() == 1 {
            let (x0, y0, x1, y1) = pixel_rects[0];
            paint_rect_black(frame, x0, y0, x1, y1);
            (x1 - x0) as u64 * (y1 - y0) as u64
        } else {
            // Track unique masked pixels with a compact bitset so overlapping regions are not double-counted.
            let words = ((total_pixels as usize) + 63) / 64;
            let mut bitset = vec![0u64; words];
            let mut unique_count: u64 = 0;
            let width = frame.width as usize;

            for &(x0, y0, x1, y1) in &pixel_rects {
                for y in y0..y1 {
                    let row_byte = y as usize * frame.stride;
                    let row_px = y as usize * width;
                    for x in x0..x1 {
                        let px_idx = row_px + x as usize;
                        let word_idx = px_idx / 64;
                        let bit = 1u64 << (px_idx % 64);
                        if (bitset[word_idx] & bit) == 0 {
                            bitset[word_idx] |= bit;
                            unique_count += 1;
                        }
                        let byte_idx = row_byte + x as usize * 4;
                        frame.rgba[byte_idx] = 0;
                        frame.rgba[byte_idx + 1] = 0;
                        frame.rgba[byte_idx + 2] = 0;
                        frame.rgba[byte_idx + 3] = 255;
                    }
                }
            }
            unique_count
        };

        let masked_pixel_ratio = (masked_pixels as f64 / total_pixels as f64).clamp(0.0, 1.0);
        Ok(RedactionReport {
            redacted_regions: pixel_rects.len(),
            masked_pixel_ratio,
            window_blacked_out: false,
            matched_window_keyword: None,
        })
    }
}

/// Converts a normalized bbox into fail-closed pixel coordinates `[x0, x1) x [y0, y1)`
/// using `floor` on start edges and `ceil` on end edges to avoid leaking sub-pixel borders.
fn bbox_to_pixel_rect(
    bbox: NormalizedBBox,
    width: u32,
    height: u32,
) -> Option<(u32, u32, u32, u32)> {
    let clamped = bbox.clamped();
    if clamped.w <= 0.0 || clamped.h <= 0.0 {
        return None;
    }
    let wf = width as f64;
    let hf = height as f64;
    // Guard against IEEE-754 representation drift (e.g., `0.1 + 0.3 = 0.40000000000000002`)
    // while still rounding genuine sub-pixel borders outward (fail-closed).
    const FP_EDGE_EPS: f64 = 1e-12;
    let x0 = (clamped.x * wf + FP_EDGE_EPS).floor().clamp(0.0, wf) as u32;
    let y0 = (clamped.y * hf + FP_EDGE_EPS).floor().clamp(0.0, hf) as u32;
    let x1 = ((clamped.x + clamped.w) * wf - FP_EDGE_EPS)
        .ceil()
        .clamp(0.0, wf) as u32;
    let y1 = ((clamped.y + clamped.h) * hf - FP_EDGE_EPS)
        .ceil()
        .clamp(0.0, hf) as u32;
    if x0 >= x1 || y0 >= y1 {
        None
    } else {
        Some((x0, y0, x1, y1))
    }
}

fn paint_rect_black(frame: &mut RawFrame, x0: u32, y0: u32, x1: u32, y1: u32) {
    for y in y0..y1 {
        let row_byte = y as usize * frame.stride;
        for x in x0..x1 {
            let idx = row_byte + x as usize * 4;
            frame.rgba[idx] = 0;
            frame.rgba[idx + 1] = 0;
            frame.rgba[idx + 2] = 0;
            frame.rgba[idx + 3] = 255;
        }
    }
}

fn paint_full_frame_black(frame: &mut RawFrame) {
    let row_bytes = frame.width as usize * 4;
    for y in 0..frame.height as usize {
        let start = y * frame.stride;
        let row = &mut frame.rgba[start..start + row_bytes];
        for px in row.chunks_exact_mut(4) {
            px[0] = 0;
            px[1] = 0;
            px[2] = 0;
            px[3] = 255;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bright_frame(width: u32, height: u32) -> RawFrame {
        let stride = width as usize * 4;
        let mut rgba = vec![0u8; stride * height as usize];
        for px in rgba.chunks_exact_mut(4) {
            px.copy_from_slice(&[240, 120, 60, 200]);
        }
        RawFrame {
            display_id: "display-0".into(),
            width,
            height,
            stride,
            rgba,
            timestamp_ms: 100,
            sequence: 1,
        }
    }

    fn password_node(id: &str, bbox: NormalizedBBox) -> A11yNode {
        A11yNode {
            id: id.into(),
            role: "text_field".into(),
            name: "Password".into(),
            value_preview: None,
            bbox,
            is_sensitive_password: true,
            is_interactive: true,
        }
    }

    #[test]
    fn masks_password_a11y_rect_with_solid_opaque_black() {
        let curtain = PrivacyCurtain::new();
        let mut frame = bright_frame(100, 100);
        let nodes = vec![
            password_node(
                "pw-1",
                NormalizedBBox {
                    x: 0.1,
                    y: 0.2,
                    w: 0.3,
                    h: 0.2,
                },
            ),
            A11yNode {
                id: "btn-1".into(),
                role: "button".into(),
                name: "Submit".into(),
                value_preview: None,
                bbox: NormalizedBBox {
                    x: 0.6,
                    y: 0.6,
                    w: 0.2,
                    h: 0.1,
                },
                is_sensitive_password: false,
                is_interactive: true,
            },
        ];

        let report = curtain.apply(&mut frame, &nodes, Some("Sign In - Browser")).unwrap();
        assert_eq!(report.redacted_regions, 1);
        assert!(!report.window_blacked_out);
        assert!(report.matched_window_keyword.is_none());
        assert!((report.masked_pixel_ratio - 0.06).abs() < 1e-9);

        // Verify password pixels are solid opaque black [0, 0, 0, 255]
        for y in 20..40 {
            for x in 10..40 {
                assert_eq!(frame.pixel(x, y), Some([0, 0, 0, 255]));
            }
        }
        // Verify non-sensitive button remains untouched
        assert_eq!(frame.pixel(65, 65), Some([240, 120, 60, 200]));
    }

    #[test]
    fn masks_overlapping_password_and_custom_zones_without_double_counting() {
        let mut curtain = PrivacyCurtain::new();
        curtain.add_zone(NormalizedBBox {
            x: 0.2,
            y: 0.2,
            w: 0.3,
            h: 0.2,
        });
        let mut frame = bright_frame(100, 100);
        let nodes = vec![password_node(
            "pw-1",
            NormalizedBBox {
                x: 0.1,
                y: 0.2,
                w: 0.3,
                h: 0.2,
            },
        )];

        let report = curtain.apply(&mut frame, &nodes, None).unwrap();
        assert_eq!(report.redacted_regions, 2);
        // Union spans x=[10..50), y=[20..40) => 40 * 20 = 800 pixels / 10000 = 0.08
        assert!((report.masked_pixel_ratio - 0.08).abs() < 1e-9);
        assert_eq!(frame.pixel(10, 20), Some([0, 0, 0, 255]));
        assert_eq!(frame.pixel(49, 39), Some([0, 0, 0, 255]));
        assert_eq!(frame.pixel(50, 39), Some([240, 120, 60, 200]));
    }

    #[test]
    fn blacks_out_entire_frame_for_sensitive_password_manager_windows() {
        let curtain = PrivacyCurtain::new();
        for title in [
            "1Password - Personal Vault",
            "Bitwarden Desktop",
            "Keychain Access",
            "KeePassXC - secrets.kdbx",
        ] {
            let mut frame = bright_frame(32, 24);
            let report = curtain.apply(&mut frame, &[], Some(title)).unwrap();
            assert!(report.window_blacked_out);
            assert!(report.matched_window_keyword.is_some());
            assert_eq!(report.redacted_regions, 1);
            assert_eq!(report.masked_pixel_ratio, 1.0);
            for px in frame.rgba.chunks_exact(4) {
                assert_eq!(px, &[0, 0, 0, 255]);
            }
        }
    }

    #[test]
    fn leaves_frame_unchanged_when_nothing_sensitive_is_present() {
        let curtain = PrivacyCurtain::new();
        let mut frame = bright_frame(16, 16);
        let report = curtain.apply(&mut frame, &[], Some("Editor - main.rs")).unwrap();
        assert_eq!(report.redacted_regions, 0);
        assert_eq!(report.masked_pixel_ratio, 0.0);
        assert!(!report.window_blacked_out);
        assert_eq!(frame.pixel(0, 0), Some([240, 120, 60, 200]));
    }
}
