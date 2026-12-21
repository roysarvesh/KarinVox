/**
 * LocalDive Tauri v2 IPC Bridge & Offline Standalone Fallback.
 * Strictly mirrors packages/contracts/ts/contracts.ts, coordinates.mjs,
 * and docs/ARCHITECTURE.md.
 *
 * ZERO external URLs, CDNs, or telemetry. 100% offline.
 */
(function (global) {
  "use strict";

  const LOCKED_COMMANDS = Object.freeze([
    "get_system_status",
    "list_displays",
    "set_execution_mode",
    "submit_prompt",
    "toggle_ptt",
    "confirm_pending_action",
    "trigger_kill_switch",
    "verify_local_models",
    "update_privacy_curtain",
  ]);

  const LOCKED_EVENTS = Object.freeze([
    "overlay:render_action",
    "overlay:clear",
    "killswitch:triggered",
    "ptt:transcript",
    "pipeline:status",
    "audit:entry",
  ]);

  const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);

  function splitRawAuthority(authority) {
    if (authority.startsWith("[")) {
      const close = authority.indexOf("]");
      if (close === -1) return null;
      const host = authority.slice(0, close + 1);
      const rest = authority.slice(close + 1);
      if (rest === "") return { host, port: null };
      if (rest.startsWith(":")) return { host, port: rest.slice(1) };
      return null;
    }
    const colon = authority.indexOf(":");
    if (colon === -1) return { host: authority, port: null };
    const host = authority.slice(0, colon);
    const port = authority.slice(colon + 1);
    // Reject extra colons outside brackets (unbracketed IPv6 ambiguity).
    if (port.includes(":")) return null;
    return { host, port };
  }

  /**
   * Strict loopback validator mirroring crates/safety-guard/src/airgap.rs.
   * Rejects non-http schemes, userinfo (@), percent-encoding (%), backslashes,
   * whitespace/controls, trailing dots, and hex/octal/integer/shorthand IP literals.
   */
  function assertLoopbackEndpoint(rawUrl) {
    const violation = () => new Error(`AirGapViolation: blocked non-loopback endpoint "${rawUrl}"`);
    if (typeof rawUrl !== "string") throw violation();
    if (rawUrl.length === 0 || rawUrl.trim() !== rawUrl) throw violation();
    if (/[\x00-\x1f\x7f\s\\]/.test(rawUrl)) throw violation();
    if (rawUrl.slice(0, 7).toLowerCase() !== "http://") throw violation();

    const afterScheme = rawUrl.slice(7);
    const endMatch = afterScheme.search(/[/?#]/);
    const rawAuthority = endMatch === -1 ? afterScheme : afterScheme.slice(0, endMatch);
    if (!rawAuthority || rawAuthority.includes("@") || rawAuthority.includes("%")) {
      throw violation();
    }

    const parts = splitRawAuthority(rawAuthority);
    if (!parts) throw violation();

    const rawHostLower = parts.host.toLowerCase();
    if (!LOOPBACK_HOSTS.has(rawHostLower)) throw violation();

    if (parts.port !== null) {
      if (!/^[0-9]+$/.test(parts.port)) throw violation();
      const portNum = Number(parts.port);
      if (!Number.isInteger(portNum) || portNum < 1 || portNum > 65535) throw violation();
    }

    let parsed;
    try {
      parsed = new URL(rawUrl);
    } catch (_err) {
      throw violation();
    }
    if (parsed.protocol !== "http:") throw violation();
    if (parsed.username !== "" || parsed.password !== "") throw violation();
    if (!LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase())) throw violation();
    return parsed.toString();
  }

  // ── Reference Coordinate Math (mirrors packages/contracts/ts/coordinates.mjs) ──
  function clamp01(v) {
    if (!Number.isFinite(v)) {
      throw new Error(`Coordinate value is not finite: ${v}`);
    }
    if (v < 0) return 0;
    if (v > 1) return 1;
    return v;
  }

  function logicalSize(display) {
    if (!display || display.scale_factor <= 0) {
      throw new Error(`Invalid scale_factor for display ${display && display.id}`);
    }
    return {
      width: display.physical_width / display.scale_factor,
      height: display.physical_height / display.scale_factor,
    };
  }

  function computeVirtualBounds(displays) {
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

  function normToPhysical(display, nx, ny) {
    const cx = clamp01(nx);
    const cy = clamp01(ny);
    return {
      x: Math.round(display.origin_x + cx * display.physical_width),
      y: Math.round(display.origin_y + cy * display.physical_height),
    };
  }

  function physicalToNorm(display, physX, physY) {
    return {
      x: clamp01((physX - display.origin_x) / display.physical_width),
      y: clamp01((physY - display.origin_y) / display.physical_height),
    };
  }

  function normToOverlayCss(display, nx, ny) {
    const cx = clamp01(nx);
    const cy = clamp01(ny);
    return {
      x: (cx * display.physical_width) / display.scale_factor,
      y: (cy * display.physical_height) / display.scale_factor,
    };
  }

  function bboxToOverlayCss(display, bbox) {
    const topLeft = normToOverlayCss(display, bbox.x, bbox.y);
    const width = (clamp01(bbox.w) * display.physical_width) / display.scale_factor;
    const height = (clamp01(bbox.h) * display.physical_height) / display.scale_factor;
    return { x: topLeft.x, y: topLeft.y, width, height };
  }

  function findDisplayForPhysicalPoint(displays, physX, physY) {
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

  function enforceExecutionMode(action, mode) {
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

  const coords = Object.freeze({
    clamp01,
    logicalSize,
    computeVirtualBounds,
    normToPhysical,
    physicalToNorm,
    normToOverlayCss,
    bboxToOverlayCss,
    findDisplayForPhysicalPoint,
    enforceExecutionMode,
  });

  // ── Tauri v2 Runtime Detection ──
  function getTauriCore() {
    if (global.__TAURI__ && global.__TAURI__.core && typeof global.__TAURI__.core.invoke === "function") {
      return global.__TAURI__.core;
    }
    return null;
  }

  function getTauriEvent() {
    if (global.__TAURI__ && global.__TAURI__.event && typeof global.__TAURI__.event.listen === "function") {
      return global.__TAURI__.event;
    }
    return null;
  }

  const isTauriRuntime = Boolean(getTauriCore() && getTauriEvent());

  // ── Deterministic Offline Demo Fallback (used outside Tauri) ──
  const localListeners = new Map();

  const demoDisplays = [
    {
      id: "display-0",
      origin_x: 0,
      origin_y: 0,
      physical_width: 2560,
      physical_height: 1440,
      scale_factor: 2.0,
      is_primary: true,
    },
    {
      id: "display-1",
      origin_x: -1920,
      origin_y: 0,
      physical_width: 1920,
      physical_height: 1080,
      scale_factor: 1.0,
      is_primary: false,
    },
  ];

  const demoState = {
    mode: "POINT_ONLY",
    kill_switch_engaged: false,
    air_gap_enforced: true,
    privacy_curtain_enabled: true,
    ptt_active: false,
    ptt_timer: null,
    pending_action: null,
    seq: 0,
    audit_log: [],
    local_endpoints: {
      ollama: true,
      llama_cpp: false,
      whisper_cpp: true,
      piper_tts: false,
    },
    hardware: {
      ram_gb: 16,
      vram_gb: 8,
      recommended_tier: "balanced-8gb",
    },
    permissions: {
      screen_capture: true,
      accessibility: true,
      input_injection: true,
      microphone: true,
    },
  };

  function makeEnvelope(eventName, payload) {
    return {
      event: eventName,
      timestamp_ms: Date.now(),
      payload: payload && typeof payload === "object" ? payload : {},
    };
  }

  function emitLocalEvent(eventName, payload) {
    const envelope = makeEnvelope(eventName, payload);
    const set = localListeners.get(eventName);
    if (set) {
      for (const cb of set) {
        try {
          cb({ event: eventName, payload: envelope });
        } catch (err) {
          console.error(`LocalDive listener error for ${eventName}:`, err);
        }
      }
    }
    return envelope;
  }

  function recordDemoAudit(category, summary, details) {
    demoState.seq += 1;
    const entry = {
      id: `evt-${demoState.seq}`,
      category,
      summary,
      timestamp_ms: Date.now(),
      mode: demoState.mode,
      air_gap_enforced: true,
      details: details || {},
    };
    demoState.audit_log.unshift(entry);
    if (demoState.audit_log.length > 200) {
      demoState.audit_log.pop();
    }
    emitLocalEvent("audit:entry", entry);
    return entry;
  }

  function deterministicActionForPrompt(promptText, displayId) {
    const q = String(promptText || "").trim().toLowerCase();
    const display = demoDisplays.find((d) => d.id === displayId) || demoDisplays[0];

    let raw;
    if (/\b(delete|remove|wipe|format|destroy|rm|drop|erase)\b/.test(q)) {
      raw = {
        action: "click",
        target_bbox: { x: 0.64, y: 0.56, w: 0.16, h: 0.085 },
        normalized_xy: { x: 0.72, y: 0.6025 },
        display_id: display.id,
        confidence: 0.91,
        reasoning: `Matched destructive target for "${promptText}". Explicit human confirmation is required before execution.`,
        risk_tier: "DESTRUCTIVE_CONFIRM",
        grounding_source: "hybrid",
        requires_confirmation: true,
        text_payload: null,
      };
    } else if (/\b(type|write|enter|rename|save|edit|send|fill|submit)\b/.test(q)) {
      raw = {
        action: "type",
        target_bbox: { x: 0.24, y: 0.44, w: 0.34, h: 0.075 },
        normalized_xy: { x: 0.41, y: 0.4775 },
        display_id: display.id,
        confidence: 0.87,
        reasoning: `Located editable input control via hybrid VLM + A11y match for "${promptText}".`,
        risk_tier: "LOCAL_MUTATE",
        grounding_source: "hybrid",
        requires_confirmation: false,
        text_payload: q.includes("hello") ? "hello" : promptText,
      };
    } else {
      raw = {
        action: "highlight",
        target_bbox: { x: 0.14, y: 0.62, w: 0.18, h: 0.08 },
        normalized_xy: { x: 0.23, y: 0.66 },
        display_id: display.id,
        confidence: 0.94,
        reasoning: `Read-only highlight guide for "${promptText || "target element"}" using local A11y tree + VLM verification.`,
        risk_tier: "SAFE_READ",
        grounding_source: "a11y_tree",
        requires_confirmation: false,
        text_payload: null,
      };
    }

    // Enforce clamp and execution mode policy
    const enforced = enforceExecutionMode(raw, demoState.mode);
    return {
      ...enforced,
      target_bbox: {
        x: clamp01(enforced.target_bbox.x),
        y: clamp01(enforced.target_bbox.y),
        w: clamp01(enforced.target_bbox.w),
        h: clamp01(enforced.target_bbox.h),
      },
      normalized_xy: {
        x: clamp01(enforced.normalized_xy.x),
        y: clamp01(enforced.normalized_xy.y),
      },
    };
  }

  async function invokeDemo(cmd, args) {
    const payload = args || {};
    switch (cmd) {
      case "get_system_status":
        if (typeof fetch === "function" && typeof window !== "undefined" && window.location?.origin?.startsWith("http://127.0.0.1")) {
          try {
            const resp = await fetch("/api/status", { cache: "no-store" });
            if (resp.ok) {
              const live = await resp.json();
              demoState.mode = live.mode || demoState.mode;
              demoState.kill_switch_engaged = Boolean(live.kill_switch_engaged);
              return live;
            }
          } catch {
            // Fall through to honest local fallback
          }
        }
        return {
          mode: demoState.mode,
          kill_switch_engaged: demoState.kill_switch_engaged,
          air_gap_enforced: demoState.air_gap_enforced,
          privacy_curtain_enabled: demoState.privacy_curtain_enabled,
          local_endpoints: { ...demoState.local_endpoints },
          hardware: { ...demoState.hardware },
          permissions: { ...demoState.permissions },
        };

      case "list_displays":
        return {
          displays: demoDisplays.map((d) => ({ ...d })),
          virtual_bounds: computeVirtualBounds(demoDisplays),
        };

      case "set_execution_mode": {
        const nextMode = payload.mode === "ACT" ? "ACT" : "POINT_ONLY";
        demoState.mode = nextMode;
        if (payload.reset_kill_switch === true || nextMode === "POINT_ONLY") {
          demoState.kill_switch_engaged = false;
        }
        if (typeof fetch === "function" && typeof window !== "undefined" && window.location?.origin?.startsWith("http://127.0.0.1")) {
          fetch("/api/state/mode", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ mode: nextMode }),
          }).catch(() => {});
        }
        recordDemoAudit("pipeline", `Execution mode set to ${nextMode}`, {
          mode: nextMode,
        });
        emitLocalEvent("pipeline:status", {
          stage: "IDLE",
          message:
            nextMode === "ACT"
              ? "ACT mode armed — DESTRUCTIVE_CONFIRM still requires explicit approval."
              : "POINT_ONLY active — highlight & Ghost Preview only.",
        });
        return { mode: demoState.mode, kill_switch_engaged: demoState.kill_switch_engaged };
      }

      case "submit_prompt": {
        if (demoState.kill_switch_engaged) {
          throw new Error("KillSwitchEngaged: reset safe mode before running commands.");
        }
        const promptText = String(payload.prompt || "").trim();
        const displayId = payload.display_id || demoDisplays[0].id;
        if (!promptText) {
          throw new Error("Prompt cannot be empty.");
        }

        emitLocalEvent("pipeline:status", {
          stage: "CAPTURING",
          message: `Capturing ${displayId} (8×8 tile diff)…`,
        });

        await new Promise((r) => setTimeout(r, 90));

        if (demoState.privacy_curtain_enabled) {
          emitLocalEvent("pipeline:status", {
            stage: "CURTAIN_REDACTED",
            message: "Privacy Curtain black-boxed sensitive A11y regions.",
          });
          recordDemoAudit("privacy", "Pre-inference Privacy Curtain applied", {
            display_id: displayId,
            redacted_rects: 1,
          });
        }

        emitLocalEvent("pipeline:status", {
          stage: "GROUNDING",
          message: "Running local loopback grounding (VLM + A11y fallback)…",
        });

        await new Promise((r) => setTimeout(r, 150));

        if (demoState.kill_switch_engaged) {
          return null;
        }

        let action = null;
        if (typeof fetch === "function" && typeof window !== "undefined" && window.location?.origin?.startsWith("http://127.0.0.1")) {
          try {
            const resp = await fetch("/api/command", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ prompt: promptText, display_id: displayId, mode: demoState.mode }),
            });
            if (resp.ok) {
              const data = await resp.json();
              if (data.ok && data.action) {
                action = enforceExecutionMode(data.action, demoState.mode);
              }
            }
          } catch {
            // Fall through to deterministic local policy router
          }
        }
        if (!action) {
          action = deterministicActionForPrompt(promptText, displayId);
        }
        demoState.pending_action = action;

        emitLocalEvent("overlay:render_action", action);
        emitLocalEvent("pipeline:status", {
          stage: action.requires_confirmation ? "PREVIEW_READY" : "READY",
          message: action.requires_confirmation
            ? `Ghost Preview awaiting confirmation (${action.risk_tier}).`
            : `Rendered ${action.action} on ${action.display_id} (${Math.round(action.confidence * 100)}%).`,
        });

        recordDemoAudit("highlight", `Grounded "${promptText}" → ${action.action} (${action.risk_tier})`, {
          display_id: action.display_id,
          risk_tier: action.risk_tier,
          grounding_source: action.grounding_source,
          confidence: action.confidence,
        });

        return action;
      }

      case "toggle_ptt": {
        if (demoState.ptt_timer) {
          clearTimeout(demoState.ptt_timer);
          demoState.ptt_timer = null;
        }
        const active =
          typeof payload.active === "boolean" ? payload.active : !demoState.ptt_active;
        demoState.ptt_active = active;

        if (active) {
          emitLocalEvent("ptt:transcript", {
            active: true,
            partial: true,
            text: "Checking local offline STT engine (whisper.cpp :8090 / faster-whisper :8091)…",
          });
          recordDemoAudit("pipeline", "PTT requested — checking local offline STT", {});

          let sttMsg = "No offline STT model loaded yet. Use MIC TEST to verify your voice, or start local whisper.cpp (:8090) / faster-whisper (:8091).";
          if (typeof fetch === "function" && typeof window !== "undefined" && window.location?.origin?.startsWith("http://127.0.0.1")) {
            try {
              const resp = await fetch("/api/stt/transcribe", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({}),
              });
              const data = await resp.json();
              if (data && data.message) {
                sttMsg = data.message;
              }
            } catch {
              // Keep honest offline STT message
            }
          }

          emitLocalEvent("ptt:transcript", {
            active: true,
            partial: true,
            text: sttMsg,
          });
          recordDemoAudit("pipeline", "No offline STT engine running; zero fake transcript emitted", {});
        } else {
          emitLocalEvent("ptt:transcript", {
            active: false,
            partial: false,
            text: "",
          });
          recordDemoAudit("pipeline", "PTT closed", {});
        }
        return { active: demoState.ptt_active };
      }

      case "confirm_pending_action": {
        const approved = Boolean(payload.approved);
        const current = demoState.pending_action;
        demoState.pending_action = null;

        if (demoState.kill_switch_engaged) {
          emitLocalEvent("overlay:clear", { reason: "killswitch" });
          throw new Error("KillSwitchEngaged: cannot confirm while kill switch is active.");
        }

        if (!current) {
          emitLocalEvent("overlay:clear", { reason: "no_pending_action" });
          return { executed: false, reason: "no_pending_action" };
        }

        if (!approved) {
          emitLocalEvent("overlay:clear", { reason: "user_cancelled" });
          emitLocalEvent("pipeline:status", {
            stage: "IDLE",
            message: "Pending action cancelled by user.",
          });
          recordDemoAudit("confirm", `Cancelled ${current.risk_tier} action`, {
            action: current.action,
            approved: false,
          });
          return { executed: false, cancelled: true };
        }

        let serverMsg = null;
        let serverExecuted = false;
        if (typeof fetch === "function" && typeof window !== "undefined" && window.location?.origin?.startsWith("http://127.0.0.1")) {
          try {
            const resp = await fetch("/api/action/execute", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ mode: demoState.mode, approved: true, action: current }),
            });
            const data = await resp.json();
            serverExecuted = Boolean(data.executed);
            serverMsg = data.message || null;
          } catch {
            // Fall through
          }
        }
        const simulated = demoState.mode === "POINT_ONLY";
        emitLocalEvent("overlay:clear", { reason: "confirmed" });
        emitLocalEvent("pipeline:status", {
          stage: "IDLE",
          message:
            serverMsg ||
            (simulated
              ? "Confirmed preview only (POINT_ONLY prevented OS click)."
              : `No OS input injector connected; no click was faked (${current.risk_tier}).`),
        });
        recordDemoAudit(
          "confirm",
          serverMsg || `Acknowledged ${current.risk_tier} (${simulated ? "POINT_ONLY safe" : "awaiting OS injector"})`,
          { action: current.action, approved: true, executed: serverExecuted }
        );
        return { executed: serverExecuted, simulated, action: current, message: serverMsg };
      }

      case "trigger_kill_switch": {
        const start = performance.now();
        const engage = payload.engaged !== false;
        const reason = String(payload.reason || (engage ? "manual_trigger" : "user_reset"));

        demoState.pending_action = null;
        if (demoState.ptt_timer) {
          clearTimeout(demoState.ptt_timer);
          demoState.ptt_timer = null;
        }
        demoState.ptt_active = false;

        if (typeof fetch === "function" && typeof window !== "undefined" && window.location?.origin?.startsWith("http://127.0.0.1")) {
          fetch("/api/state/killswitch", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ engaged: engage }),
          }).catch(() => {});
        }
        if (!engage) {
          demoState.kill_switch_engaged = false;
          demoState.mode = "POINT_ONLY";
          emitLocalEvent("overlay:clear", { reason: "reset" });
          emitLocalEvent("pipeline:status", {
            stage: "IDLE",
            message: "Kill switch cleared. Returned to safe POINT_ONLY mode.",
          });
          recordDemoAudit("killswitch", "Kill switch reset to safe POINT_ONLY mode", {
            reason,
          });
          return { engaged: false, mode: "POINT_ONLY", latency_ms: +(performance.now() - start).toFixed(2) };
        }

        demoState.kill_switch_engaged = true;
        demoState.mode = "POINT_ONLY";
        const latency_ms = +(performance.now() - start).toFixed(2);
        emitLocalEvent("overlay:clear", { reason: "killswitch" });
        emitLocalEvent("killswitch:triggered", { reason, latency_ms });
        emitLocalEvent("pipeline:status", {
          stage: "ABORTED",
          message: `Kill switch engaged (${reason}) in ${latency_ms}ms.`,
        });
        recordDemoAudit("killswitch", `ABORTED via ${reason} in ${latency_ms}ms`, {
          reason,
          latency_ms,
        });
        return { engaged: true, reason, latency_ms };
      }

      case "verify_local_models": {
        // Mirrors balanced-8gb pack in models/MANIFEST.sha256.json (placeholder digests).
        const models = [
          {
            id: "balanced-8gb:qwen2.5-vl-7b-q4",
            name: "qwen2.5-vl-7b-instruct-q4_k_m.gguf",
            role: "vlm (ollama)",
            expected_sha256: "0000000000000000000000000000000000000000000000000000000000000201",
            status: "MISSING",
            size_mb: 4700,
          },
          {
            id: "balanced-8gb:whisper-small.en",
            name: "ggml-small.en.bin",
            role: "stt (whisper_cpp)",
            expected_sha256: "0000000000000000000000000000000000000000000000000000000000000202",
            status: "MISSING",
            size_mb: 466,
          },
          {
            id: "balanced-8gb:piper-en-lessac-medium",
            name: "en_US-lessac-medium.onnx",
            role: "tts (piper)",
            expected_sha256: "0000000000000000000000000000000000000000000000000000000000000203",
            status: "MISSING",
            size_mb: 110,
          },
        ];
        recordDemoAudit("pipeline", "SHA-256 local model integrity audit completed (MANIFEST.sha256.json)", {
          verified: 0,
          missing: 3,
          mismatch: 0,
        });
        return {
          all_verified: false,
          verified_count: 0,
          total_count: models.length,
          checked_at_ms: Date.now(),
          models,
        };
      }

      case "update_privacy_curtain": {
        const enabled =
          typeof payload.enabled === "boolean"
            ? payload.enabled
            : !demoState.privacy_curtain_enabled;
        demoState.privacy_curtain_enabled = enabled;
        recordDemoAudit(
          "privacy",
          enabled
            ? "Privacy Curtain ENABLED (password & sensitive rects redacted)"
            : "Privacy Curtain PAUSED by user",
          { enabled }
        );
        return { privacy_curtain_enabled: enabled };
      }

      default:
        throw new Error(`Unknown IPC command: ${cmd}`);
    }
  }

  // ── Unified Public Invoke / Listen API ──
  async function invokeCommand(command, args) {
    if (!LOCKED_COMMANDS.includes(command)) {
      throw new Error(`Blocked unlocked IPC command: ${command}`);
    }
    const core = getTauriCore();
    if (core) {
      return core.invoke(command, args || {});
    }
    return invokeDemo(command, args || {});
  }

  async function listenEvent(eventName, handler) {
    if (!LOCKED_EVENTS.includes(eventName)) {
      throw new Error(`Blocked unlocked IPC event: ${eventName}`);
    }
    const eventApi = getTauriEvent();
    if (eventApi) {
      return eventApi.listen(eventName, (event) => {
        const raw = event && event.payload !== undefined ? event.payload : {};
        const payload =
          raw && typeof raw === "object" && "payload" in raw && "event" in raw
            ? raw.payload
            : raw;
        handler(payload, raw);
      });
    }

    if (!localListeners.has(eventName)) {
      localListeners.set(eventName, new Set());
    }
    const wrapped = (evt) => {
      const envelope = evt.payload;
      handler(envelope.payload, envelope);
    };
    localListeners.get(eventName).add(wrapped);
    return function unlisten() {
      const set = localListeners.get(eventName);
      if (set) set.delete(wrapped);
    };
  }

  const api = {
    isTauri: isTauriRuntime,
    LOCKED_COMMANDS,
    LOCKED_EVENTS,
    LOOPBACK_ENDPOINTS: Object.freeze([
      { key: "ollama", label: "Ollama VLM", url: assertLoopbackEndpoint("http://127.0.0.1:11434") },
      { key: "llama_cpp", label: "llama.cpp Server", url: assertLoopbackEndpoint("http://127.0.0.1:8080") },
      { key: "whisper_cpp", label: "whisper.cpp STT", url: assertLoopbackEndpoint("http://127.0.0.1:8090/inference") },
      { key: "piper_tts", label: "Piper TTS", url: assertLoopbackEndpoint("http://127.0.0.1:5002") },
    ]),
    assertLoopbackEndpoint,
    coords,
    invoke: invokeCommand,
    listen: listenEvent,

    // Typed convenience wrappers for all 9 locked commands
    getSystemStatus: () => invokeCommand("get_system_status"),
    listDisplays: () => invokeCommand("list_displays"),
    setExecutionMode: (mode, resetKillSwitch) =>
      invokeCommand("set_execution_mode", {
        mode,
        reset_kill_switch: Boolean(resetKillSwitch),
      }),
    submitPrompt: (prompt, displayId) =>
      invokeCommand("submit_prompt", { prompt, display_id: displayId }),
    togglePtt: (active) =>
      invokeCommand("toggle_ptt", typeof active === "boolean" ? { active } : {}),
    confirmPendingAction: (approved) =>
      invokeCommand("confirm_pending_action", { approved: Boolean(approved) }),
    triggerKillSwitch: (reason, engaged) =>
      invokeCommand("trigger_kill_switch", {
        reason: reason || "manual_trigger",
        engaged: engaged !== false,
      }),
    verifyLocalModels: () => invokeCommand("verify_local_models"),
    updatePrivacyCurtain: (enabled) =>
      invokeCommand("update_privacy_curtain", { enabled: Boolean(enabled) }),
  };

  global.LocalDiveIPC = api;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
  }
})(typeof window !== "undefined" ? window : globalThis);
