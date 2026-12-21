import test from "node:test";
import assert from "node:assert/strict";
import { createRequire } from "node:module";

import {
  clamp01,
  logicalSize,
  computeVirtualBounds,
  normToPhysical,
  physicalToNorm,
  normToOverlayCss,
  bboxToOverlayCss,
  findDisplayForPhysicalPoint,
  enforceExecutionMode,
} from "../packages/contracts/ts/coordinates.mjs";

const require = createRequire(import.meta.url);
const ipcBridge = require("../apps/desktop/src/ipc-bridge.js");

const SAMPLE_COORDS = [0.0, 0.125, 0.25, 0.333333, 0.5, 0.666667, 0.75, 0.9125, 1.0];
const HIDPI_SCALES = [1.0, 1.25, 1.5, 2.0, 3.0];

function makeMultiMonitorTopology() {
  return [
    {
      id: "display-primary",
      origin_x: 0,
      origin_y: 0,
      physical_width: 2560,
      physical_height: 1440,
      scale_factor: 2.0,
      is_primary: true,
    },
    {
      id: "display-left-neg",
      origin_x: -1920,
      origin_y: 0,
      physical_width: 1920,
      physical_height: 1080,
      scale_factor: 1.0,
      is_primary: false,
    },
    {
      id: "display-above-vert",
      origin_x: 0,
      origin_y: -1440,
      physical_width: 3440,
      physical_height: 1440,
      scale_factor: 1.5,
      is_primary: false,
    },
    {
      id: "display-right-hidpi",
      origin_x: 2560,
      origin_y: 120,
      physical_width: 3840,
      physical_height: 2160,
      scale_factor: 3.0,
      is_primary: false,
    },
  ];
}

test("clamp01 clamps bounds and rejects non-finite values", () => {
  assert.equal(clamp01(-0.5), 0);
  assert.equal(clamp01(0), 0);
  assert.equal(clamp01(0.42), 0.42);
  assert.equal(clamp01(1), 1);
  assert.equal(clamp01(1.75), 1);
  assert.throws(() => clamp01(NaN), /not finite/);
  assert.throws(() => clamp01(Infinity), /not finite/);
  assert.throws(() => clamp01(-Infinity), /not finite/);
});

test("logicalSize handles all HiDPI scale factors and rejects invalid scales", () => {
  for (const scale of HIDPI_SCALES) {
    const display = {
      id: `d-${scale}`,
      origin_x: 0,
      origin_y: 0,
      physical_width: 2880,
      physical_height: 1800,
      scale_factor: scale,
      is_primary: true,
    };
    const logical = logicalSize(display);
    assert.ok(Math.abs(logical.width - 2880 / scale) < 1e-9);
    assert.ok(Math.abs(logical.height - 1800 / scale) < 1e-9);
  }

  assert.throws(
    () => logicalSize({ id: "bad", physical_width: 1920, physical_height: 1080, scale_factor: 0 }),
    /Invalid scale_factor/
  );
  assert.throws(
    () => logicalSize({ id: "neg", physical_width: 1920, physical_height: 1080, scale_factor: -1 }),
    /Invalid scale_factor/
  );
});

test("round-trip physicalToNorm(normToPhysical) error <= 1/physical_dim across negative-origin, vertical stack, and HiDPI", () => {
  const displays = makeMultiMonitorTopology();

  for (const baseDisplay of displays) {
    for (const scale of HIDPI_SCALES) {
      const d = { ...baseDisplay, scale_factor: scale };
      const maxErrX = 1.0 / d.physical_width + 1e-12;
      const maxErrY = 1.0 / d.physical_height + 1e-12;

      for (const nx of SAMPLE_COORDS) {
        for (const ny of SAMPLE_COORDS) {
          const phys = normToPhysical(d, nx, ny);
          assert.ok(Number.isInteger(phys.x), "phys.x must be integer");
          assert.ok(Number.isInteger(phys.y), "phys.y must be integer");
          assert.ok(phys.x >= d.origin_x && phys.x <= d.origin_x + d.physical_width);
          assert.ok(phys.y >= d.origin_y && phys.y <= d.origin_y + d.physical_height);

          const back = physicalToNorm(d, phys.x, phys.y);
          assert.ok(
            Math.abs(back.x - nx) <= maxErrX,
            `X round-trip drift too high on ${d.id}@${scale}x: ${back.x} vs ${nx}`
          );
          assert.ok(
            Math.abs(back.y - ny) <= maxErrY,
            `Y round-trip drift too high on ${d.id}@${scale}x: ${back.y} vs ${ny}`
          );
        }
      }
    }
  }
});

test("normToPhysical handles negative-origin secondary monitor accurately", () => {
  const left = {
    id: "display-left",
    origin_x: -1920,
    origin_y: 0,
    physical_width: 1920,
    physical_height: 1080,
    scale_factor: 1.0,
    is_primary: false,
  };

  assert.deepEqual(normToPhysical(left, 0, 0), { x: -1920, y: 0 });
  assert.deepEqual(normToPhysical(left, 0.5, 0.5), { x: -960, y: 540 });
  assert.deepEqual(normToPhysical(left, 1.0, 1.0), { x: 0, y: 1080 });
  assert.deepEqual(physicalToNorm(left, -960, 540), { x: 0.5, y: 0.5 });
});

test("bboxToOverlayCss and normToOverlayCss map accurately across HiDPI scales", () => {
  for (const scale of HIDPI_SCALES) {
    const d = {
      id: `hidpi-${scale}`,
      origin_x: -1920,
      origin_y: -1080,
      physical_width: 2400,
      physical_height: 1600,
      scale_factor: scale,
      is_primary: false,
    };

    const pt = normToOverlayCss(d, 0.25, 0.5);
    assert.ok(Math.abs(pt.x - (0.25 * 2400) / scale) < 1e-9);
    assert.ok(Math.abs(pt.y - (0.5 * 1600) / scale) < 1e-9);

    const bbox = { x: 0.2, y: 0.3, w: 0.4, h: 0.25 };
    const css = bboxToOverlayCss(d, bbox);
    assert.ok(Math.abs(css.x - (0.2 * 2400) / scale) < 1e-9);
    assert.ok(Math.abs(css.y - (0.3 * 1600) / scale) < 1e-9);
    assert.ok(Math.abs(css.width - (0.4 * 2400) / scale) < 1e-9);
    assert.ok(Math.abs(css.height - (0.25 * 1600) / scale) < 1e-9);
  }
});

test("computeVirtualBounds and findDisplayForPhysicalPoint cover horizontal negative and vertical stacked displays", () => {
  const displays = makeMultiMonitorTopology();
  const bounds = computeVirtualBounds(displays);
  assert.deepEqual(bounds, {
    min_x: -1920,
    min_y: -1440,
    max_x: 6400,
    max_y: 2280,
  });

  assert.throws(() => computeVirtualBounds([]), /non-empty/);

  assert.equal(findDisplayForPhysicalPoint(displays, -100, 500)?.id, "display-left-neg");
  assert.equal(findDisplayForPhysicalPoint(displays, 100, -100)?.id, "display-above-vert");
  assert.equal(findDisplayForPhysicalPoint(displays, 500, 500)?.id, "display-primary");
  assert.equal(findDisplayForPhysicalPoint(displays, 3000, 500)?.id, "display-right-hidpi");
  // Boundary half-open check: right edge belongs to neighbor or null
  assert.equal(findDisplayForPhysicalPoint(displays, 0, 500)?.id, "display-primary");
  assert.equal(findDisplayForPhysicalPoint(displays, -2000, 0), null);
  assert.equal(findDisplayForPhysicalPoint(displays, 9999, 9999), null);
});

test("enforceExecutionMode downgrades mutations in POINT_ONLY and preserves DESTRUCTIVE_CONFIRM gate", () => {
  const clickAction = {
    action: "click",
    target_bbox: { x: 0.1, y: 0.2, w: 0.2, h: 0.1 },
    normalized_xy: { x: 0.2, y: 0.25 },
    display_id: "display-primary",
    confidence: 0.9,
    reasoning: "Click Save button",
    risk_tier: "LOCAL_MUTATE",
    grounding_source: "hybrid",
    requires_confirmation: false,
    text_payload: null,
  };

  const downgradedClick = enforceExecutionMode(clickAction, "POINT_ONLY");
  assert.equal(downgradedClick.action, "highlight");
  assert.equal(downgradedClick.requires_confirmation, true);
  assert.ok(downgradedClick.reasoning.includes("[POINT_ONLY Ghost Preview]"));

  const typeAction = { ...clickAction, action: "type", text_payload: "hello" };
  const downgradedType = enforceExecutionMode(typeAction, "POINT_ONLY");
  assert.equal(downgradedType.action, "highlight");
  assert.equal(downgradedType.requires_confirmation, true);

  const highlightAction = { ...clickAction, action: "highlight", risk_tier: "SAFE_READ" };
  const keptHighlight = enforceExecutionMode(highlightAction, "POINT_ONLY");
  assert.equal(keptHighlight.action, "highlight");
  assert.equal(keptHighlight.requires_confirmation, false);

  const noneAction = { ...clickAction, action: "none", risk_tier: "SAFE_READ" };
  const keptNone = enforceExecutionMode(noneAction, "POINT_ONLY");
  assert.equal(keptNone.action, "none");

  const actLocal = enforceExecutionMode(clickAction, "ACT");
  assert.equal(actLocal.action, "click");
  assert.equal(actLocal.requires_confirmation, false);

  const destructive = { ...clickAction, risk_tier: "DESTRUCTIVE_CONFIRM", requires_confirmation: false };
  const actDestructive = enforceExecutionMode(destructive, "ACT");
  assert.equal(actDestructive.action, "click");
  assert.equal(actDestructive.requires_confirmation, true);
});

test("apps/desktop/src/ipc-bridge.js coordinate and mode helpers strictly match locked contracts", () => {
  const displays = makeMultiMonitorTopology();
  assert.ok(ipcBridge.coords, "ipcBridge.coords must be exported");

  assert.deepEqual(ipcBridge.coords.computeVirtualBounds(displays), computeVirtualBounds(displays));

  for (const d of displays) {
    assert.deepEqual(ipcBridge.coords.logicalSize(d), logicalSize(d));
    const p1 = ipcBridge.coords.normToPhysical(d, 0.37, 0.63);
    const p2 = normToPhysical(d, 0.37, 0.63);
    assert.deepEqual(p1, p2);
    assert.deepEqual(ipcBridge.coords.physicalToNorm(d, p1.x, p1.y), physicalToNorm(d, p2.x, p2.y));

    const bbox = { x: 0.12, y: 0.34, w: 0.25, h: 0.15 };
    assert.deepEqual(ipcBridge.coords.bboxToOverlayCss(d, bbox), bboxToOverlayCss(d, bbox));
    assert.deepEqual(
      ipcBridge.coords.normToOverlayCss(d, 0.5, 0.25),
      normToOverlayCss(d, 0.5, 0.25)
    );
  }

  assert.equal(
    ipcBridge.coords.findDisplayForPhysicalPoint(displays, -1500, 100)?.id,
    findDisplayForPhysicalPoint(displays, -1500, 100)?.id
  );

  const sampleClick = {
    action: "click",
    reasoning: "Test click",
    risk_tier: "LOCAL_MUTATE",
    requires_confirmation: false,
  };
  assert.deepEqual(
    ipcBridge.coords.enforceExecutionMode(sampleClick, "POINT_ONLY"),
    enforceExecutionMode(sampleClick, "POINT_ONLY")
  );
  const sampleDestructive = { ...sampleClick, risk_tier: "DESTRUCTIVE_CONFIRM" };
  assert.deepEqual(
    ipcBridge.coords.enforceExecutionMode(sampleDestructive, "ACT"),
    enforceExecutionMode(sampleDestructive, "ACT")
  );
});
