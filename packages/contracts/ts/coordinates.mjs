/**
 * Reference Coordinate Normalization & HiDPI Math for LocalDive.
 * Strictly mirrors crates/core-contracts/src/coordinates.rs.
 */

export function clamp01(v) {
  if (!Number.isFinite(v)) {
    throw new Error(`Coordinate value is not finite: ${v}`);
  }
  if (v < 0) return 0;
  if (v > 1) return 1;
  return v;
}

export function logicalSize(display) {
  if (!display || display.scale_factor <= 0) {
    throw new Error(`Invalid scale_factor for display ${display?.id}`);
  }
  return {
    width: display.physical_width / display.scale_factor,
    height: display.physical_height / display.scale_factor,
  };
}

export function computeVirtualBounds(displays) {
  if (!Array.isArray(displays) || displays.length === 0) {
    throw new Error("Display list must be non-empty");
  }
  let min_x = Infinity;
  let min_y = Infinity;
  let max_x = -Infinity;
  let max_y = -Infinity;
  for (const d of displays) {
    if (d.origin_x < min_x) min_x = d.origin_x;
    if (d.origin_y < min_y) min_y = d.origin_y;
    const right = d.origin_x + d.physical_width;
    const bottom = d.origin_y + d.physical_height;
    if (right > max_x) max_x = right;
    if (bottom > max_y) max_y = bottom;
  }
  return { min_x, min_y, max_x, max_y };
}

export function normToPhysical(display, nx, ny) {
  const cx = clamp01(nx);
  const cy = clamp01(ny);
  return {
    x: Math.round(display.origin_x + cx * display.physical_width),
    y: Math.round(display.origin_y + cy * display.physical_height),
  };
}

export function physicalToNorm(display, physX, physY) {
  return {
    x: clamp01((physX - display.origin_x) / display.physical_width),
    y: clamp01((physY - display.origin_y) / display.physical_height),
  };
}

export function normToOverlayCss(display, nx, ny) {
  const cx = clamp01(nx);
  const cy = clamp01(ny);
  return {
    x: (cx * display.physical_width) / display.scale_factor,
    y: (cy * display.physical_height) / display.scale_factor,
  };
}

export function bboxToOverlayCss(display, bbox) {
  const topLeft = normToOverlayCss(display, bbox.x, bbox.y);
  const width = (clamp01(bbox.w) * display.physical_width) / display.scale_factor;
  const height = (clamp01(bbox.h) * display.physical_height) / display.scale_factor;
  return { x: topLeft.x, y: topLeft.y, width, height };
}

export function findDisplayForPhysicalPoint(displays, physX, physY) {
  for (const d of displays) {
    if (
      physX >= d.origin_x &&
      physX < d.origin_x + d.physical_width &&
      physY >= d.origin_y &&
      physY < d.origin_y + d.physical_height
    ) {
      return d;
    }
  }
  return null;
}

export function enforceExecutionMode(action, mode) {
  if (mode === "POINT_ONLY" && action.action !== "highlight" && action.action !== "none") {
    return {
      ...action,
      action: "highlight",
      requires_confirmation: true,
      reasoning: `[POINT_ONLY Ghost Preview] ${action.reasoning}`,
    };
  }
  if (action.risk_tier === "DESTRUCTIVE_CONFIRM") {
    return { ...action, requires_confirmation: true };
  }
  return { ...action };
}
