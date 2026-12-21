import test from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { enforceExecutionMode } from "../packages/contracts/ts/coordinates.mjs";

const SENSITIVE_KEYWORDS = [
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

function makeFrame(displayId, width, height, rgba = [120, 140, 160, 255]) {
  const buf = new Uint8Array(width * height * 4);
  for (let i = 0; i < buf.length; i += 4) {
    buf[i] = rgba[0];
    buf[i + 1] = rgba[1];
    buf[i + 2] = rgba[2];
    buf[i + 3] = rgba[3];
  }
  return { display_id: displayId, width, height, stride: width * 4, rgba: buf };
}

function paintTile(frame, tx, ty, cols, rows, rgba) {
  const x0 = Math.floor((tx * frame.width) / cols);
  const x1 = Math.floor(((tx + 1) * frame.width) / cols);
  const y0 = Math.floor((ty * frame.height) / rows);
  const y1 = Math.floor(((ty + 1) * frame.height) / rows);
  for (let y = y0; y < y1; y += 1) {
    for (let x = x0; x < x1; x += 1) {
      const idx = y * frame.stride + x * 4;
      frame.rgba[idx] = rgba[0];
      frame.rgba[idx + 1] = rgba[1];
      frame.rgba[idx + 2] = rgba[2];
      frame.rgba[idx + 3] = rgba[3];
    }
  }
}

function readPixel(frame, x, y) {
  const idx = y * frame.stride + x * 4;
  return [frame.rgba[idx], frame.rgba[idx + 1], frame.rgba[idx + 2], frame.rgba[idx + 3]];
}

// Mirrors crates/os-capture-input/src/diff.rs
class FrameDiffer {
  constructor(cols = 8, rows = 8, changeThreshold = 0.025, tileDeltaThreshold = 6.0) {
    this.cols = cols;
    this.rows = rows;
    this.changeThreshold = changeThreshold;
    this.tileDeltaThreshold = tileDeltaThreshold;
    this.prev = null;
  }

  diff(frame, forceEmit = false) {
    if (
      !this.prev ||
      this.prev.display_id !== frame.display_id ||
      this.prev.width !== frame.width ||
      this.prev.height !== frame.height
    ) {
      this.prev = { ...frame, rgba: new Uint8Array(frame.rgba) };
      return {
        changed: true,
        changed_ratio: 1.0,
        dirty_tiles: this.cols * this.rows,
        emitted: true,
        forced: forceEmit,
      };
    }

    let dirty = 0;
    let evaluated = 0;
    for (let ty = 0; ty < this.rows; ty += 1) {
      const y0 = Math.floor((ty * frame.height) / this.rows);
      const y1 = Math.floor(((ty + 1) * frame.height) / this.rows);
      if (y0 >= y1) continue;
      for (let tx = 0; tx < this.cols; tx += 1) {
        const x0 = Math.floor((tx * frame.width) / this.cols);
        const x1 = Math.floor(((tx + 1) * frame.width) / this.cols);
        if (x0 >= x1) continue;
        evaluated += 1;

        let sum = 0;
        let count = 0;
        for (let y = y0; y < y1; y += 1) {
          for (let x = x0; x < x1; x += 1) {
            const idx = y * frame.stride + x * 4;
            const dr = Math.abs(frame.rgba[idx] - this.prev.rgba[idx]);
            const dg = Math.abs(frame.rgba[idx + 1] - this.prev.rgba[idx + 1]);
            const db = Math.abs(frame.rgba[idx + 2] - this.prev.rgba[idx + 2]);
            const rgb = (dr + dg + db) / 3.0;
            const luma = 0.299 * dr + 0.587 * dg + 0.114 * db;
            sum += Math.max(rgb, luma);
            count += 1;
          }
        }
        if (count > 0 && sum / count >= this.tileDeltaThreshold) {
          dirty += 1;
        }
      }
    }

    const ratio = evaluated === 0 ? 0 : dirty / evaluated;
    const changed = ratio >= this.changeThreshold;
    const emitted = changed || forceEmit;
    if (emitted) {
      this.prev = { ...frame, rgba: new Uint8Array(frame.rgba) };
    }
    return { changed, changed_ratio: ratio, dirty_tiles: dirty, emitted, forced: forceEmit };
  }
}

// Mirrors crates/os-capture-input/src/privacy.rs
function applyPrivacyCurtain(frame, a11yNodes, activeWindowTitle = "") {
  const lower = String(activeWindowTitle || "").toLowerCase();
  const matchedKeyword = SENSITIVE_KEYWORDS.find((kw) => lower.includes(kw)) || null;
  if (matchedKeyword) {
    for (let i = 0; i < frame.rgba.length; i += 4) {
      frame.rgba[i] = 0;
      frame.rgba[i + 1] = 0;
      frame.rgba[i + 2] = 0;
      frame.rgba[i + 3] = 255;
    }
    return {
      redacted_regions: 1,
      masked_pixel_ratio: 1.0,
      window_blacked_out: true,
      matched_window_keyword: matchedKeyword,
    };
  }

  let redacted = 0;
  for (const node of a11yNodes) {
    if (!node.is_sensitive_password) continue;
    const x0 = Math.max(0, Math.floor(node.bbox.x * frame.width));
    const y0 = Math.max(0, Math.floor(node.bbox.y * frame.height));
    const x1 = Math.min(frame.width, Math.ceil((node.bbox.x + node.bbox.w) * frame.width));
    const y1 = Math.min(frame.height, Math.ceil((node.bbox.y + node.bbox.h) * frame.height));
    for (let y = y0; y < y1; y += 1) {
      for (let x = x0; x < x1; x += 1) {
        const idx = y * frame.stride + x * 4;
        frame.rgba[idx] = 0;
        frame.rgba[idx + 1] = 0;
        frame.rgba[idx + 2] = 0;
        frame.rgba[idx + 3] = 255;
      }
    }
    redacted += 1;
  }

  return {
    redacted_regions: redacted,
    window_blacked_out: false,
    matched_window_keyword: null,
  };
}

function iou(a, b) {
  const x1 = Math.max(a.x, b.x);
  const y1 = Math.max(a.y, b.y);
  const x2 = Math.min(a.x + a.w, b.x + b.w);
  const y2 = Math.min(a.y + a.h, b.y + b.h);
  const inter = Math.max(0, x2 - x1) * Math.max(0, y2 - y1);
  const union = a.w * a.h + b.w * b.h - inter;
  return union <= 0 ? 0 : inter / union;
}

function matchA11y(query, nodes, displayId) {
  const tokens = query.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  for (const node of nodes) {
    if (node.is_sensitive_password) continue;
    const nameLower = node.name.toLowerCase();
    if (tokens.some((t) => t.length > 2 && nameLower.includes(t))) {
      return {
        action: query.toLowerCase().includes("click") || query.toLowerCase().includes("delete") ? "click" : "highlight",
        target_bbox: { ...node.bbox },
        normalized_xy: { x: node.bbox.x + node.bbox.w / 2, y: node.bbox.y + node.bbox.h / 2 },
        display_id: displayId,
        confidence: 0.82,
        reasoning: `A11y match: ${node.name}`,
        risk_tier: query.toLowerCase().includes("delete") ? "DESTRUCTIVE_CONFIRM" : "LOCAL_MUTATE",
        grounding_source: "a11y_tree",
        requires_confirmation: query.toLowerCase().includes("delete"),
        text_payload: null,
      };
    }
  }
  return null;
}

// Mirrors crates/local-inference/src/router.rs
function routeHybrid({ prompt, displayId, vramGb, vlmResult, a11yNodes, mode }) {
  let candidate = null;
  if (vramGb >= 6.0 && vlmResult) {
    if (vlmResult.confidence < 0.72) {
      const a11y = matchA11y(prompt, a11yNodes, displayId);
      if (a11y && iou(vlmResult.target_bbox, a11y.target_bbox) >= 0.30) {
        candidate = {
          ...vlmResult,
          target_bbox: { ...a11y.target_bbox },
          normalized_xy: { ...a11y.normalized_xy },
          confidence: Math.min(1.0, Math.max(vlmResult.confidence, a11y.confidence) + 0.12),
          grounding_source: "hybrid",
          risk_tier:
            vlmResult.risk_tier === "DESTRUCTIVE_CONFIRM" || a11y.risk_tier === "DESTRUCTIVE_CONFIRM"
              ? "DESTRUCTIVE_CONFIRM"
              : vlmResult.risk_tier,
          requires_confirmation:
            vlmResult.requires_confirmation ||
            a11y.requires_confirmation ||
            a11y.risk_tier === "DESTRUCTIVE_CONFIRM",
          reasoning: `[HYBRID IoU=${iou(vlmResult.target_bbox, a11y.target_bbox).toFixed(2)}] ${vlmResult.reasoning}`,
        };
      } else {
        candidate = { ...vlmResult };
      }
    } else {
      candidate = { ...vlmResult };
    }
  }

  if (!candidate) {
    candidate = matchA11y(prompt, a11yNodes, displayId);
  }

  return enforceExecutionMode(candidate, mode);
}

class AuditLog {
  constructor() {
    this.prevHash = "0".repeat(64);
    this.entries = [];
  }

  append(kind, note) {
    const payload = JSON.stringify({ kind, note, prev_hash: this.prevHash });
    const entryHash = createHash("sha256").update(payload).digest("hex");
    const entry = { kind, note, prev_hash: this.prevHash, entry_hash: entryHash };
    this.prevHash = entryHash;
    this.entries.push(entry);
    return entry;
  }
}

test("8x8 tile frame-diff rejects identical frame, emits >= 2.5%, and honors force_emit PTT trigger", () => {
  const differ = new FrameDiffer(8, 8, 0.025, 6.0);
  const f1 = makeFrame("display-0", 64, 64, [40, 40, 40, 255]);
  assert.equal(differ.diff(f1, false).emitted, true);

  // Identical frame rejected
  const fSame = makeFrame("display-0", 64, 64, [40, 40, 40, 255]);
  const rSame = differ.diff(fSame, false);
  assert.equal(rSame.changed, false);
  assert.equal(rSame.emitted, false);

  // force_emit PTT trigger emits identical frame
  const rForce = differ.diff(fSame, true);
  assert.equal(rForce.changed, false);
  assert.equal(rForce.emitted, true);
  assert.equal(rForce.forced, true);

  // 1 tile / 64 = 1.5625% < 2.5% rejected
  const fOne = makeFrame("display-0", 64, 64, [40, 40, 40, 255]);
  paintTile(fOne, 0, 0, 8, 8, [255, 255, 255, 255]);
  const rOne = differ.diff(fOne, false);
  assert.equal(rOne.changed, false);
  assert.equal(rOne.emitted, false);

  // 2 tiles / 64 = 3.125% >= 2.5% emitted
  const fTwo = makeFrame("display-0", 64, 64, [40, 40, 40, 255]);
  paintTile(fTwo, 0, 0, 8, 8, [255, 255, 255, 255]);
  paintTile(fTwo, 3, 4, 8, 8, [255, 255, 255, 255]);
  const rTwo = differ.diff(fTwo, false);
  assert.equal(rTwo.changed, true);
  assert.equal(rTwo.emitted, true);
  assert.equal(rTwo.dirty_tiles, 2);
});

test("Privacy Curtain redacts is_sensitive_password rect and 1Password window title to [0,0,0,255]", () => {
  const frame = makeFrame("display-0", 100, 100, [200, 150, 100, 255]);
  const nodes = [
    {
      id: "pw",
      role: "password",
      name: "Master Password",
      bbox: { x: 0.1, y: 0.2, w: 0.3, h: 0.2 },
      is_sensitive_password: true,
    },
    {
      id: "btn",
      role: "button",
      name: "Save Changes",
      bbox: { x: 0.6, y: 0.6, w: 0.2, h: 0.1 },
      is_sensitive_password: false,
    },
  ];

  const report = applyPrivacyCurtain(frame, nodes, "Browser - Login");
  assert.equal(report.window_blacked_out, false);
  assert.equal(report.redacted_regions, 1);
  assert.deepEqual(readPixel(frame, 15, 25), [0, 0, 0, 255]);
  assert.deepEqual(readPixel(frame, 65, 65), [200, 150, 100, 255]);

  // Sensitive window title (1Password) blacks out entire frame
  const vaultFrame = makeFrame("display-0", 32, 24, [180, 90, 45, 255]);
  const vaultReport = applyPrivacyCurtain(vaultFrame, [], "1Password - Personal Vault");
  assert.equal(vaultReport.window_blacked_out, true);
  assert.equal(vaultReport.matched_window_keyword, "1password");
  for (let i = 0; i < vaultFrame.rgba.length; i += 4) {
    assert.deepEqual(
      [vaultFrame.rgba[i], vaultFrame.rgba[i + 1], vaultFrame.rgba[i + 2], vaultFrame.rgba[i + 3]],
      [0, 0, 0, 255]
    );
  }
});

test("Two-tier hybrid grounding: low VRAM falls back to A11y; low-confidence VLM fuses to hybrid", () => {
  const a11yNodes = [
    {
      id: "btn-delete",
      role: "button",
      name: "Delete Repository",
      bbox: { x: 0.40, y: 0.50, w: 0.20, h: 0.08 },
      is_sensitive_password: false,
    },
  ];

  // Low VRAM (< 6GB) -> falls back to Tier 2 A11y
  const lowVramAction = routeHybrid({
    prompt: "Click Delete Repository",
    displayId: "display-0",
    vramGb: 2.0,
    vlmResult: {
      action: "click",
      target_bbox: { x: 0.40, y: 0.50, w: 0.20, h: 0.08 },
      normalized_xy: { x: 0.50, y: 0.54 },
      display_id: "display-0",
      confidence: 0.92,
      reasoning: "VLM should not be used on low VRAM",
      risk_tier: "LOCAL_MUTATE",
      grounding_source: "vlm",
      requires_confirmation: false,
      text_payload: null,
    },
    a11yNodes,
    mode: "POINT_ONLY",
  });
  assert.equal(lowVramAction.grounding_source, "a11y_tree");
  assert.equal(lowVramAction.action, "highlight");
  assert.equal(lowVramAction.requires_confirmation, true);

  // Low-confidence VLM (< 0.72) overlapping A11y (IoU >= 0.30) -> fuses to hybrid
  const lowConfVlm = {
    action: "click",
    target_bbox: { x: 0.42, y: 0.50, w: 0.18, h: 0.08 },
    normalized_xy: { x: 0.51, y: 0.54 },
    display_id: "display-0",
    confidence: 0.58,
    reasoning: "Likely delete button",
    risk_tier: "LOCAL_MUTATE",
    grounding_source: "vlm",
    requires_confirmation: false,
    text_payload: null,
  };
  const fused = routeHybrid({
    prompt: "Click Delete Repository",
    displayId: "display-0",
    vramGb: 8.0,
    vlmResult: lowConfVlm,
    a11yNodes,
    mode: "ACT",
  });
  assert.equal(fused.grounding_source, "hybrid");
  assert.equal(fused.risk_tier, "DESTRUCTIVE_CONFIRM");
  assert.equal(fused.requires_confirmation, true);
  assert.ok(fused.confidence > 0.72);
});

test("End-to-end execution gate: POINT_ONLY Ghost Preview, DESTRUCTIVE_CONFIRM block, and mid-ACT kill switch abort", () => {
  const audit = new AuditLog();
  let injectedClicks = 0;
  let killSwitchEngaged = false;

  const execute = (action, mode, confirmed = false) => {
    const enforced = enforceExecutionMode(action, mode);
    if (killSwitchEngaged) {
      audit.append("kill_switch_triggered", "aborted before OS input injection");
      return { executed: false, reason: "killswitch" };
    }
    if (enforced.action === "highlight" || enforced.action === "none") {
      audit.append("grounding_proposed", "Ghost Preview rendered (zero OS input)");
      return { executed: false, reason: "point_only_preview", action: enforced };
    }
    if (enforced.requires_confirmation && !confirmed) {
      audit.append("confirmation_required", `Blocked ${enforced.risk_tier} awaiting confirmation`);
      return { executed: false, reason: "confirmation_required", action: enforced };
    }
    injectedClicks += 1;
    audit.append("action_executed", `Executed ${enforced.action}`);
    return { executed: true, action: enforced };
  };

  const baseClick = {
    action: "click",
    target_bbox: { x: 0.4, y: 0.5, w: 0.2, h: 0.08 },
    normalized_xy: { x: 0.5, y: 0.54 },
    display_id: "display-0",
    confidence: 0.91,
    reasoning: "Click target",
    risk_tier: "DESTRUCTIVE_CONFIRM",
    grounding_source: "hybrid",
    requires_confirmation: false,
    text_payload: null,
  };

  // 1. POINT_ONLY produces Ghost Preview (highlight, requires_confirmation: true)
  const preview = execute(baseClick, "POINT_ONLY", false);
  assert.equal(preview.executed, false);
  assert.equal(preview.action.action, "highlight");
  assert.equal(preview.action.requires_confirmation, true);
  assert.equal(injectedClicks, 0);

  // 2. ACT + DESTRUCTIVE_CONFIRM blocks without confirmation
  const blocked = execute(baseClick, "ACT", false);
  assert.equal(blocked.executed, false);
  assert.equal(blocked.reason, "confirmation_required");
  assert.equal(injectedClicks, 0);

  // 3. Kill switch engaged mid-ACT aborts immediately with 0 injected clicks and appends audit entry
  killSwitchEngaged = true;
  const aborted = execute(baseClick, "ACT", true);
  assert.equal(aborted.executed, false);
  assert.equal(aborted.reason, "killswitch");
  assert.equal(injectedClicks, 0);
  assert.equal(audit.entries.length, 3);
  assert.equal(audit.entries[2].kind, "kill_switch_triggered");
  assert.equal(audit.entries[2].prev_hash, audit.entries[1].entry_hash);
});
