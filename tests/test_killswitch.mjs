import test from "node:test";
import assert from "node:assert/strict";
import { performance } from "node:perf_hooks";

const DEFAULT_DOUBLE_ESC_WINDOW_MS = 400;
const DEFAULT_MOUSE_TAKEOVER_DELTA_PX = 12.0;
const LATENCY_BUDGET_MS = 50.0;

/**
 * Headless JS mirror of crates/safety-guard/src/killswitch.rs.
 */
class KillSwitch {
  constructor(
    doubleEscWindowMs = DEFAULT_DOUBLE_ESC_WINDOW_MS,
    mouseTakeoverDeltaPx = DEFAULT_MOUSE_TAKEOVER_DELTA_PX
  ) {
    this.doubleEscWindowMs = doubleEscWindowMs;
    this.mouseTakeoverDeltaPx = mouseTakeoverDeltaPx;
    this.reset();
  }

  reset() {
    this.engaged = false;
    this.lastEscMs = null;
    this.lastAgentCursor = null;
    this.agentActive = false;
    this.triggerReason = null;
    this.triggerLatencyMs = null;
    this.triggeredAtMs = null;
  }

  setAgentActive(active) {
    this.agentActive = Boolean(active);
    if (!this.agentActive) {
      this.lastAgentCursor = null;
    }
  }

  onEscapePress(nowMs) {
    const started = performance.now();
    if (this.lastEscMs !== null) {
      const delta = nowMs - this.lastEscMs;
      if (delta >= 0 && delta <= this.doubleEscWindowMs) {
        return this._engage("double_escape", `Double-Esc (${delta}ms <= ${this.doubleEscWindowMs}ms)`, nowMs, started);
      }
    }
    this.lastEscMs = nowMs;
    return null;
  }

  onPhysicalMouseMove(cursorX, cursorY, agentTarget, nowMs) {
    const started = performance.now();
    if (this.engaged) return null;
    if (!this.agentActive && !agentTarget) return null;

    const ref = agentTarget || this.lastAgentCursor;
    if (!ref) {
      this.lastAgentCursor = [cursorX, cursorY];
      return null;
    }

    const dx = cursorX - ref[0];
    const dy = cursorY - ref[1];
    const dist = Math.hypot(dx, dy);

    if (dist > this.mouseTakeoverDeltaPx) {
      return this._engage(
        "human_takeover_mouse",
        `Mouse takeover (${dist.toFixed(2)}px > ${this.mouseTakeoverDeltaPx}px)`,
        nowMs,
        started
      );
    }
    return null;
  }

  engage(reason, detail, nowMs) {
    const started = performance.now();
    return this._engage(reason, detail, nowMs, started);
  }

  _engage(reason, detail, nowMs, started) {
    const wasEngaged = this.engaged;
    this.engaged = true;
    const latencyMs = performance.now() - started;
    this.agentActive = false;
    this.lastEscMs = null;
    if (wasEngaged) return null;

    this.triggerReason = reason;
    this.triggerLatencyMs = latencyMs;
    this.triggeredAtMs = nowMs;
    return { reason, detail, triggered_at_ms: nowMs, trigger_latency_ms: latencyMs };
  }

  checkOrThrow() {
    if (this.engaged) {
      throw new Error(`KillSwitchEngaged (${this.triggerReason}) in ${this.triggerLatencyMs.toFixed(3)}ms`);
    }
  }
}

test("Double-Esc within <= 400ms triggers abort; > 400ms does not", () => {
  const ks = new KillSwitch();

  // Outside window: 401ms gap must NOT trigger
  assert.equal(ks.onEscapePress(1000), null);
  assert.equal(ks.onEscapePress(1401), null);
  assert.equal(ks.engaged, false);
  assert.doesNotThrow(() => ks.checkOrThrow());

  // Non-monotonic timestamp must not trigger
  assert.equal(ks.onEscapePress(1300), null);
  assert.equal(ks.engaged, false);

  // Exact boundary: 400ms MUST trigger
  const boundaryEvt = ks.onEscapePress(1700);
  assert.ok(boundaryEvt, "400ms exact gap must engage kill switch");
  assert.equal(boundaryEvt.reason, "double_escape");
  assert.equal(ks.engaged, true);
  assert.throws(() => ks.checkOrThrow(), /KillSwitchEngaged/);

  // Faster tap (180ms) after explicit reset
  ks.reset();
  assert.equal(ks.onEscapePress(5000), null);
  const fastEvt = ks.onEscapePress(5180);
  assert.ok(fastEvt);
  assert.equal(fastEvt.reason, "double_escape");
  assert.equal(ks.engaged, true);
});

test("Human Takeover Reflex triggers on Euclidean mouse movement > 12px and ignores <= 12px", () => {
  const ks = new KillSwitch();
  ks.setAgentActive(true);

  // Idle / exact boundary 12.0px horizontally
  assert.equal(ks.onPhysicalMouseMove(112, 200, [100, 200], 10), null);
  assert.equal(ks.engaged, false);

  // Diagonal 3-4-5 triangle scaled by 2.4 -> sqrt(7.2^2 + 9.6^2) = 12.0px
  assert.equal(ks.onPhysicalMouseMove(107.2, 209.6, [100, 200], 20), null);
  assert.equal(ks.engaged, false);

  // Diagonal 9, 10 -> sqrt(181) = 13.45px > 12px MUST trigger
  const evt = ks.onPhysicalMouseMove(109, 210, [100, 200], 30);
  assert.ok(evt, "Euclidean distance > 12px must trigger takeover");
  assert.equal(evt.reason, "human_takeover_mouse");
  assert.equal(ks.engaged, true);
  assert.equal(ks.agentActive, false);

  // Movement when agent is idle must not trigger
  ks.reset();
  assert.equal(ks.onPhysicalMouseMove(900, 900, null, 40), null);
  assert.equal(ks.engaged, false);
});

test("Kill switch abort latency p99 is strictly < 50ms across 100 iterations", () => {
  const ks = new KillSwitch();
  const samples = [];

  for (let i = 0; i < 100; i += 1) {
    ks.reset();
    ks.setAgentActive(true);
    const t0 = performance.now();
    const evt =
      i % 2 === 0
        ? (ks.onEscapePress(1000 + i * 1000), ks.onEscapePress(1120 + i * 1000))
        : ks.onPhysicalMouseMove(130, 120, [100, 100], 1000 + i * 1000);
    const elapsedMs = performance.now() - t0;

    assert.ok(evt, `iteration ${i} must trigger abort`);
    assert.equal(ks.engaged, true);
    samples.push(elapsedMs);
  }

  samples.sort((a, b) => a - b);
  const p99Index = Math.min(samples.length - 1, Math.ceil(samples.length * 0.99) - 1);
  const p99 = samples[p99Index];
  const max = samples[samples.length - 1];

  assert.ok(
    p99 < LATENCY_BUDGET_MS,
    `Kill switch p99 latency ${p99.toFixed(4)}ms exceeded budget ${LATENCY_BUDGET_MS}ms`
  );
  assert.ok(
    max < LATENCY_BUDGET_MS,
    `Kill switch max latency ${max.toFixed(4)}ms exceeded budget ${LATENCY_BUDGET_MS}ms`
  );
});

test("Explicit reset is strictly required before resuming actions", () => {
  const ks = new KillSwitch();
  ks.engage("manual_trigger", "operator emergency halt", 100);
  assert.equal(ks.engaged, true);

  // Subsequent events or checks cannot clear the kill switch
  assert.equal(ks.onEscapePress(200), null);
  assert.equal(ks.onEscapePress(9000), null);
  assert.equal(ks.onPhysicalMouseMove(0, 0, [500, 500], 9500), null);
  assert.equal(ks.engaged, true);
  assert.throws(() => ks.checkOrThrow(), /KillSwitchEngaged/);

  // Duplicate engage returns null while staying engaged
  assert.equal(ks.engage("emergency_api", "duplicate", 9600), null);
  assert.equal(ks.engaged, true);

  // Explicit reset unlocks
  ks.reset();
  assert.equal(ks.engaged, false);
  assert.equal(ks.triggerReason, null);
  assert.doesNotThrow(() => ks.checkOrThrow());
});
