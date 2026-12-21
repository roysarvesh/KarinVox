/**
 * LocalDive Desktop Overlay & Command Bar Controller.
 * Consumes window.LocalDiveIPC (Tauri v2 or deterministic offline fallback).
 * Zero external requests, zero telemetry, 100% offline.
 */
(function () {
  "use strict";

  const ipc = window.LocalDiveIPC;
  if (!ipc) {
    console.error("LocalDiveIPC missing — check script load order.");
    return;
  }

  const RISK_THEME = Object.freeze({
    SAFE_READ: {
      stroke: "#10b981",
      glow: "rgba(16, 185, 129, 0.36)",
      fill: "rgba(16, 185, 129, 0.11)",
      badgeClass: "risk-safe",
      cardClass: "risk-safe-card",
      label: "SAFE_READ",
    },
    LOCAL_MUTATE: {
      stroke: "#f59e0b",
      glow: "rgba(245, 158, 11, 0.38)",
      fill: "rgba(245, 158, 11, 0.12)",
      badgeClass: "risk-mutate",
      cardClass: "risk-mutate-card",
      label: "LOCAL_MUTATE",
    },
    DESTRUCTIVE_CONFIRM: {
      stroke: "#ef4444",
      glow: "rgba(239, 68, 68, 0.48)",
      fill: "rgba(239, 68, 68, 0.16)",
      badgeClass: "risk-destructive",
      cardClass: "risk-destructive-card",
      label: "DESTRUCTIVE_CONFIRM",
    },
  });

  const DOUBLE_ESC_WINDOW_MS = 400;
  const MAX_AUDIT_ENTRIES = 250;

  // Determine window role when opened in dual-window Tauri mode
  const params = new URLSearchParams(window.location.search);
  const windowRole = params.get("window") || "auto";
  document.body.dataset.window = windowRole;
  document.body.dataset.standalone = ipc.isTauri ? "false" : "true";

  // Application state
  const state = {
    mode: "POINT_ONLY",
    killSwitchEngaged: false,
    privacyCurtainEnabled: true,
    pttActive: false,
    barVisible: true,
    displays: [],
    virtualBounds: null,
    selectedDisplayId: "display-0",
    activeAction: null,
    systemStatus: null,
    auditEntries: [],
    activeFilter: "all",
    promptHistory: [],
    historyIndex: -1,
    lastEscMs: 0,
    rafId: null,
    animStartMs: 0,
    reducedMotion:
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  const els = {
    canvas: $("overlay-canvas"),
    ghostCard: $("ghost-card"),
    ghostRiskBadge: $("ghost-risk-badge"),
    ghostSourceBadge: $("ghost-source-badge"),
    ghostConfidence: $("ghost-confidence"),
    ghostActionKind: $("ghost-action-kind"),
    ghostReasoning: $("ghost-reasoning"),
    ghostPayloadRow: $("ghost-payload-row"),
    ghostPayloadText: $("ghost-payload-text"),
    ghostCoordNorm: $("ghost-coord-norm"),
    ghostCoordPhys: $("ghost-coord-phys"),
    ghostCoordDisplay: $("ghost-coord-display"),
    ghostConfirmRow: $("ghost-confirm-row"),
    ghostConfirmBtn: $("ghost-confirm-btn"),
    ghostCancelBtn: $("ghost-cancel-btn"),

    killswitchBanner: $("killswitch-banner"),
    killswitchMeta: $("killswitch-meta"),
    killswitchResetBtn: $("killswitch-reset-btn"),

    collapsedPill: $("collapsed-pill"),
    commandBarShell: $("command-bar-shell"),
    commandBar: $("command-bar"),
    dragHandle: $("cmd-drag-handle"),

    airgapBadge: $("airgap-badge"),
    runtimeBadge: $("runtime-badge"),
    displaySelect: $("display-select"),

    privacyBtn: $("privacy-btn"),
    privacyLabel: $("privacy-label"),
    recorderBtn: $("recorder-btn"),
    recorderCount: $("recorder-count"),
    wizardBtn: $("wizard-btn"),
    killswitchBtn: $("killswitch-btn"),

    modePointBtn: $("mode-point-btn"),
    modeActBtn: $("mode-act-btn"),
    promptForm: $("prompt-form"),
    promptInput: $("prompt-input"),
    promptClearBtn: $("prompt-clear-btn"),
    pttBtn: $("ptt-btn"),
    pttTranscript: $("ptt-transcript"),
    pttTranscriptText: $("ptt-transcript-text"),
    actWarningBanner: $("act-warning-banner"),

    pipelineDot: $("pipeline-dot"),
    pipelineStage: $("pipeline-stage"),
    pipelineMsg: $("pipeline-msg"),

    recorderDrawer: $("flight-recorder"),
    recorderCloseBtn: $("recorder-close-btn"),
    recorderList: $("recorder-list"),
    recorderExportBtn: $("recorder-export-btn"),
    recorderClearBtn: $("recorder-clear-btn"),

    wizardBackdrop: $("setup-wizard-backdrop"),
    wizard: $("setup-wizard"),
    wizardCloseBtn: $("wizard-close-btn"),
    wizardDoneBtn: $("wizard-done-btn"),
    refreshStatusBtn: $("refresh-status-btn"),
    verifyModelsBtn: $("verify-models-btn"),
    verifySummary: $("verify-summary"),
    modelTableBody: $("model-table-body"),
    endpointList: $("endpoint-list"),
    permStatusList: $("perm-status-list"),
    hwTierBadge: $("hw-tier-badge"),
    hwRam: $("hw-ram"),
    hwVram: $("hw-vram"),
    topologyCanvas: $("topology-canvas"),
    displayDetailList: $("display-detail-list"),
    virtualBoundsBadge: $("virtual-bounds-badge"),
  };

  const ctx = els.canvas ? els.canvas.getContext("2d") : null;

  function formatTime(tsMs) {
    const d = new Date(tsMs || Date.now());
    return d.toLocaleTimeString([], {
      hour12: false,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function activeDisplay() {
    return (
      state.displays.find((d) => d.id === state.selectedDisplayId) ||
      state.displays[0] || {
        id: "display-0",
        origin_x: 0,
        origin_y: 0,
        physical_width: Math.round(window.innerWidth * (window.devicePixelRatio || 1)),
        physical_height: Math.round(window.innerHeight * (window.devicePixelRatio || 1)),
        scale_factor: window.devicePixelRatio || 1,
        is_primary: true,
      }
    );
  }

  // ───────────────────────── Pipeline & Mode UI ─────────────────────────
  function setPipelineStatus(stage, message) {
    const upper = String(stage || "IDLE").toUpperCase();
    els.pipelineStage.textContent = upper;
    els.pipelineMsg.textContent = message || "";
    els.pipelineDot.className = "pipe-dot";
    if (upper === "ABORTED" || upper === "ERROR") {
      els.pipelineDot.classList.add("error");
    } else if (upper === "PREVIEW_READY") {
      els.pipelineDot.classList.add("warn");
    } else if (upper === "CAPTURING" || upper === "CURTAIN_REDACTED" || upper === "GROUNDING" || upper === "EXECUTING") {
      els.pipelineDot.classList.add("busy");
    } else {
      els.pipelineDot.classList.add("idle");
    }
  }

  function applyModeUI(mode) {
    state.mode = mode === "ACT" ? "ACT" : "POINT_ONLY";
    document.body.dataset.mode = state.mode;
    const isAct = state.mode === "ACT";
    els.modePointBtn.classList.toggle("active", !isAct);
    els.modePointBtn.setAttribute("aria-checked", String(!isAct));
    els.modeActBtn.classList.toggle("active", isAct);
    els.modeActBtn.setAttribute("aria-checked", String(isAct));
    els.actWarningBanner.classList.toggle("hidden", !isAct);
  }

  function applyPrivacyUI(enabled) {
    state.privacyCurtainEnabled = Boolean(enabled);
    els.privacyBtn.setAttribute("aria-pressed", String(state.privacyCurtainEnabled));
    els.privacyBtn.classList.toggle("active-emerald", state.privacyCurtainEnabled);
    els.privacyLabel.textContent = state.privacyCurtainEnabled ? "CURTAIN" : "PAUSED";
  }

  function applyKillSwitchUI(engaged, reason, latencyMs) {
    state.killSwitchEngaged = Boolean(engaged);
    if (state.killSwitchEngaged) {
      els.killswitchMeta.textContent = `${reason || "double_esc"} · cleared in ${
        latencyMs !== undefined ? latencyMs : "<5"
      }ms`;
      els.killswitchBanner.classList.remove("hidden");
      applyModeUI("POINT_ONLY");
      state.pttActive = false;
      els.pttBtn.classList.remove("listening");
      els.pttBtn.setAttribute("aria-pressed", "false");
      els.pttTranscript.classList.add("hidden");
    } else {
      els.killswitchBanner.classList.add("hidden");
    }
  }

  function toggleCommandBarVisibility(forceVisible) {
    if (windowRole === "overlay") return;
    const next = typeof forceVisible === "boolean" ? forceVisible : !state.barVisible;
    state.barVisible = next;
    els.commandBarShell.classList.toggle("hidden", !next);
    els.collapsedPill.classList.toggle("hidden", next);
    if (next) {
      els.promptInput.focus();
    }
  }

  // ───────────────────────── Displays ─────────────────────────
  function renderDisplayOptions() {
    els.displaySelect.textContent = "";
    for (const d of state.displays) {
      const opt = document.createElement("option");
      opt.value = d.id;
      const star = d.is_primary ? " ★" : "";
      opt.textContent = `${d.id}${star} (${d.physical_width}×${d.physical_height} @${d.scale_factor}x)`;
      if (d.id === state.selectedDisplayId) opt.selected = true;
      els.displaySelect.appendChild(opt);
    }
    renderTopologyWizard();
  }

  function renderTopologyWizard() {
    if (!els.topologyCanvas || state.displays.length === 0) return;
    const bounds = state.virtualBounds || ipc.coords.computeVirtualBounds(state.displays);
    const totalW = Math.max(1, bounds.max_x - bounds.min_x);
    const totalH = Math.max(1, bounds.max_y - bounds.min_y);
    els.virtualBoundsBadge.textContent = `bounds: [${bounds.min_x},${bounds.min_y}] → [${bounds.max_x},${bounds.max_y}]`;

    els.topologyCanvas.textContent = "";
    els.displayDetailList.textContent = "";

    const pad = 16;
    const boxW = Math.max(240, els.topologyCanvas.clientWidth || 680) - pad * 2;
    const boxH = 150 - pad * 2;
    const scale = Math.min(boxW / totalW, boxH / totalH);
    const offsetX = pad + (boxW - totalW * scale) * 0.5;
    const offsetY = pad + (boxH - totalH * scale) * 0.5;

    for (const d of state.displays) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "topo-display" + (d.id === state.selectedDisplayId ? " selected" : "");
      btn.style.left = `${offsetX + (d.origin_x - bounds.min_x) * scale}px`;
      btn.style.top = `${offsetY + (d.origin_y - bounds.min_y) * scale}px`;
      btn.style.width = `${Math.max(44, d.physical_width * scale)}px`;
      btn.style.height = `${Math.max(32, d.physical_height * scale)}px`;

      const label = document.createElement("strong");
      label.textContent = d.id + (d.is_primary ? " ★" : "");
      const sub = document.createElement("span");
      sub.textContent = `${d.physical_width}×${d.physical_height}`;
      btn.append(label, sub);

      btn.addEventListener("click", () => {
        state.selectedDisplayId = d.id;
        els.displaySelect.value = d.id;
        renderTopologyWizard();
      });
      els.topologyCanvas.appendChild(btn);

      const logical = ipc.coords.logicalSize(d);
      const li = document.createElement("li");
      li.className = "endpoint-row";
      const meta = document.createElement("div");
      meta.className = "endpoint-meta";
      const t = document.createElement("strong");
      t.textContent = `${d.id}${d.is_primary ? " (Primary)" : ""}`;
      const desc = document.createElement("span");
      desc.className = "mono";
      desc.textContent = `origin (${d.origin_x}, ${d.origin_y}) · phys ${d.physical_width}×${d.physical_height} · logical ${Math.round(logical.width)}×${Math.round(logical.height)} · ${d.scale_factor}x HiDPI`;
      meta.append(t, desc);
      li.appendChild(meta);
      els.displayDetailList.appendChild(li);
    }
  }

  // ───────────────────────── HiDPI Overlay Canvas ─────────────────────────
  function resizeCanvas() {
    if (!els.canvas || !ctx) return;
    const dpr = Math.max(1, window.devicePixelRatio || 1);
    const w = window.innerWidth;
    const h = window.innerHeight;
    els.canvas.width = Math.round(w * dpr);
    els.canvas.height = Math.round(h * dpr);
    els.canvas.style.width = `${w}px`;
    els.canvas.style.height = `${h}px`;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    if (state.activeAction) {
      drawOverlayFrame(performance.now());
    }
  }

  function mapNormalizedToViewport(action) {
    const d = state.displays.find((item) => item.id === action.display_id) || activeDisplay();
    const logical = ipc.coords.logicalSize(d);
    const cssPt = ipc.coords.normToOverlayCss(d, action.normalized_xy.x, action.normalized_xy.y);
    const cssBox = ipc.coords.bboxToOverlayCss(d, action.target_bbox);

    // Scale smoothly from display logical dims to current canvas viewport dims
    const sx = window.innerWidth / Math.max(1, logical.width);
    const sy = window.innerHeight / Math.max(1, logical.height);

    return {
      display: d,
      pt: { x: cssPt.x * sx, y: cssPt.y * sy },
      box: {
        x: cssBox.x * sx,
        y: cssBox.y * sy,
        w: Math.max(24, cssBox.width * sx),
        h: Math.max(20, cssBox.height * sy),
      },
      physPt: ipc.coords.normToPhysical(d, action.normalized_xy.x, action.normalized_xy.y),
    };
  }

  function drawRoundedRect(context, x, y, w, h, r) {
    const radius = Math.min(r, w / 2, h / 2);
    context.beginPath();
    context.moveTo(x + radius, y);
    context.lineTo(x + w - radius, y);
    context.quadraticCurveTo(x + w, y, x + w, y + radius);
    context.lineTo(x + w, y + h - radius);
    context.quadraticCurveTo(x + w, y + h, x + w - radius, y + h);
    context.lineTo(x + radius, y + h);
    context.quadraticCurveTo(x, y + h, x, y + h - radius);
    context.lineTo(x, y + radius);
    context.quadraticCurveTo(x, y, x + radius, y);
    context.closePath();
  }

  function drawCornerBrackets(context, x, y, w, h, color) {
    const len = Math.min(18, Math.min(w, h) * 0.35);
    context.save();
    context.strokeStyle = color;
    context.lineWidth = 3;
    context.lineCap = "round";
    context.beginPath();
    // TL
    context.moveTo(x, y + len);
    context.lineTo(x, y);
    context.lineTo(x + len, y);
    // TR
    context.moveTo(x + w - len, y);
    context.lineTo(x + w, y);
    context.lineTo(x + w, y + len);
    // BR
    context.moveTo(x + w, y + h - len);
    context.lineTo(x + w, y + h);
    context.lineTo(x + w - len, y + h);
    // BL
    context.moveTo(x + len, y + h);
    context.lineTo(x, y + h);
    context.lineTo(x, y + h - len);
    context.stroke();
    context.restore();
  }

  function drawOverlayFrame(nowMs) {
    if (!ctx) return;
    const w = window.innerWidth;
    const h = window.innerHeight;
    ctx.clearRect(0, 0, w, h);

    const action = state.activeAction;
    if (!action) return;

    const theme = RISK_THEME[action.risk_tier] || RISK_THEME.SAFE_READ;
    const mapped = mapNormalizedToViewport(action);
    const { pt, box } = mapped;
    const elapsed = state.reducedMotion ? 0 : (nowMs - state.animStartMs) / 1000;
    const pulse = 0.5 + 0.5 * Math.sin(elapsed * 4.2);

    // Subtle dim cutout vignette for destructive confirmation
    if (action.risk_tier === "DESTRUCTIVE_CONFIRM") {
      ctx.save();
      ctx.fillStyle = "rgba(8, 2, 4, 0.32)";
      ctx.fillRect(0, 0, w, h);
      ctx.clearRect(box.x - 6, box.y - 6, box.w + 12, box.h + 12);
      ctx.restore();
    }

    // Target bounding box with soft glow
    ctx.save();
    drawRoundedRect(ctx, box.x, box.y, box.w, box.h, 10);
    ctx.fillStyle = theme.fill;
    ctx.fill();
    ctx.shadowColor = theme.glow;
    ctx.shadowBlur = 18 + pulse * 12;
    ctx.strokeStyle = theme.stroke;
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.restore();

    drawCornerBrackets(ctx, box.x - 3, box.y - 3, box.w + 6, box.h + 6, theme.stroke);

    // Guide arrow origin: bottom-center of command bar (or top-center fallback)
    let startX = w * 0.5;
    let startY = 120;
    if (windowRole !== "overlay" && els.commandBarShell && !els.commandBarShell.classList.contains("hidden")) {
      const rect = els.commandBarShell.getBoundingClientRect();
      startX = rect.left + rect.width * 0.5;
      startY = rect.bottom + 4;
    }

    const ctrlX = (startX + pt.x) * 0.5 + (pt.x > startX ? -48 : 48);
    const ctrlY = Math.min(startY, pt.y) + Math.abs(pt.y - startY) * 0.25;

    // Animated curved guide arrow / Ghost Preview trajectory
    const isGhost = action.requires_confirmation || String(action.reasoning || "").includes("[POINT_ONLY Ghost Preview]");
    ctx.save();
    ctx.strokeStyle = theme.stroke;
    ctx.globalAlpha = 0.88;
    ctx.lineWidth = isGhost ? 2.4 : 2;
    ctx.setLineDash(isGhost ? [8, 6] : [5, 5]);
    ctx.lineDashOffset = state.reducedMotion ? 0 : -elapsed * 32;
    ctx.beginPath();
    ctx.moveTo(startX, startY);
    ctx.quadraticCurveTo(ctrlX, ctrlY, pt.x, pt.y);
    ctx.stroke();
    ctx.restore();

    // Arrowhead aligned with curve tangent at t = 1
    const tx = pt.x - ctrlX;
    const ty = pt.y - ctrlY;
    const angle = Math.atan2(ty, tx);
    const headLen = 11;
    ctx.save();
    ctx.translate(pt.x, pt.y);
    ctx.rotate(angle);
    ctx.fillStyle = theme.stroke;
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(-headLen, -5.5);
    ctx.lineTo(-headLen * 0.72, 0);
    ctx.lineTo(-headLen, 5.5);
    ctx.closePath();
    ctx.fill();
    ctx.restore();

    // Pulsing concentric highlight ring at normalized_xy
    const ringRadius = 14 + pulse * 14;
    ctx.save();
    ctx.strokeStyle = theme.stroke;
    ctx.lineWidth = 2;
    ctx.globalAlpha = 0.82 - pulse * 0.48;
    ctx.beginPath();
    ctx.arc(pt.x, pt.y, ringRadius, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();

    // Solid reticle dot
    ctx.save();
    ctx.fillStyle = theme.stroke;
    ctx.shadowColor = theme.glow;
    ctx.shadowBlur = 12;
    ctx.beginPath();
    ctx.arc(pt.x, pt.y, 5, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#f8fafc";
    ctx.beginPath();
    ctx.arc(pt.x, pt.y, 2, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();

    // Floating risk/label pill right above target bbox
    const pillLabel = `${isGhost ? "GHOST · " : ""}${action.action.toUpperCase()} · ${theme.label}`;
    ctx.save();
    ctx.font = '700 10.5px ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace';
    const textW = ctx.measureText(pillLabel).width;
    const pillW = textW + 16;
    const pillH = 22;
    const pillX = Math.max(10, Math.min(w - pillW - 10, box.x));
    const pillY = box.y > 36 ? box.y - pillH - 8 : box.y + box.h + 8;
    drawRoundedRect(ctx, pillX, pillY, pillW, pillH, 11);
    ctx.fillStyle = "rgba(8, 12, 22, 0.92)";
    ctx.fill();
    ctx.strokeStyle = theme.stroke;
    ctx.lineWidth = 1.25;
    ctx.stroke();
    ctx.fillStyle = "#f8fafc";
    ctx.fillText(pillLabel, pillX + 8, pillY + 14.5);
    ctx.restore();

    if (!state.reducedMotion && state.activeAction) {
      state.rafId = window.requestAnimationFrame(drawOverlayFrame);
    }
  }

  function startOverlayAnimation() {
    if (state.rafId) {
      window.cancelAnimationFrame(state.rafId);
      state.rafId = null;
    }
    state.animStartMs = performance.now();
    drawOverlayFrame(state.animStartMs);
  }

  function clearOverlayUI() {
    state.activeAction = null;
    if (state.rafId) {
      window.cancelAnimationFrame(state.rafId);
      state.rafId = null;
    }
    if (ctx) {
      ctx.clearRect(0, 0, window.innerWidth, window.innerHeight);
    }
    els.ghostCard.classList.add("hidden");
  }

  function positionGhostCard(box) {
    const cardW = Math.min(370, window.innerWidth - 32);
    const cardH = els.ghostCard.offsetHeight || 190;
    let left = box.x + box.w + 18;
    let top = box.y;

    if (left + cardW > window.innerWidth - 16) {
      left = Math.max(16, box.x - cardW - 18);
    }
    if (left < 16 || left + cardW > window.innerWidth - 16) {
      left = Math.max(16, Math.min(window.innerWidth - cardW - 16, box.x));
      top = box.y + box.h + 18;
    }
    if (top + cardH > window.innerHeight - 16) {
      top = Math.max(16, window.innerHeight - cardH - 16);
    }
    if (top < 16) top = 16;

    els.ghostCard.style.left = `${left}px`;
    els.ghostCard.style.top = `${top}px`;
  }

  function renderAction(action) {
    if (!action || typeof action !== "object") return;
    state.activeAction = action;
    const theme = RISK_THEME[action.risk_tier] || RISK_THEME.SAFE_READ;
    const mapped = mapNormalizedToViewport(action);

    els.ghostCard.className = `ghost-card ${theme.cardClass}`;
    els.ghostRiskBadge.className = `risk-badge ${theme.badgeClass}`;
    els.ghostRiskBadge.textContent = theme.label;
    els.ghostSourceBadge.textContent = action.grounding_source || "hybrid";
    els.ghostConfidence.textContent = `${Math.round((action.confidence || 0) * 100)}%`;
    els.ghostActionKind.textContent = String(action.action || "highlight").toUpperCase();
    els.ghostReasoning.textContent = action.reasoning || "";

    if (action.text_payload) {
      els.ghostPayloadRow.classList.remove("hidden");
      els.ghostPayloadText.textContent = action.text_payload;
    } else {
      els.ghostPayloadRow.classList.add("hidden");
      els.ghostPayloadText.textContent = "";
    }

    els.ghostCoordNorm.textContent = `norm (${action.normalized_xy.x.toFixed(3)}, ${action.normalized_xy.y.toFixed(3)})`;
    els.ghostCoordPhys.textContent = `phys (${mapped.physPt.x}, ${mapped.physPt.y})`;
    els.ghostCoordDisplay.textContent = action.display_id;

    const needsConfirm = Boolean(action.requires_confirmation || action.risk_tier === "DESTRUCTIVE_CONFIRM");
    els.ghostConfirmBtn.classList.toggle("btn-confirm-danger", action.risk_tier === "DESTRUCTIVE_CONFIRM");
    els.ghostConfirmBtn.textContent =
      action.risk_tier === "DESTRUCTIVE_CONFIRM"
        ? "Confirm Destructive Action"
        : needsConfirm
          ? "Acknowledge Preview"
          : "Execute / Dismiss";

    els.ghostCard.classList.remove("hidden");
    positionGhostCard(mapped.box);
    startOverlayAnimation();
  }

  // ───────────────────────── Flight Recorder ─────────────────────────
  function addAuditEntry(entry) {
    const normalized = {
      id: entry.id || `evt-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`,
      category: String(entry.category || "pipeline").toLowerCase(),
      summary: String(entry.summary || entry.message || "Event recorded"),
      timestamp_ms: entry.timestamp_ms || Date.now(),
      mode: entry.mode || state.mode,
      details: entry.details || {},
    };
    state.auditEntries.unshift(normalized);
    if (state.auditEntries.length > MAX_AUDIT_ENTRIES) {
      state.auditEntries.pop();
    }
    els.recorderCount.textContent = String(state.auditEntries.length);
    renderAuditList();
  }

  function renderAuditList() {
    const filter = state.activeFilter;
    const filtered = state.auditEntries.filter((e) => filter === "all" || e.category === filter);
    els.recorderList.textContent = "";

    if (filtered.length === 0) {
      const empty = document.createElement("li");
      empty.className = "recorder-empty";
      empty.textContent =
        filter === "all"
          ? "No events recorded yet. Submit a prompt or toggle a control."
          : `No "${filter}" events recorded yet.`;
      els.recorderList.appendChild(empty);
      return;
    }

    for (const item of filtered) {
      const li = document.createElement("li");
      li.className = `recorder-item cat-${item.category}`;

      const head = document.createElement("div");
      head.className = "recorder-item-head";

      const cat = document.createElement("span");
      cat.className = "recorder-item-cat";
      cat.textContent = `${item.category} · ${item.mode}`;

      const time = document.createElement("span");
      time.className = "recorder-item-time";
      time.textContent = formatTime(item.timestamp_ms);

      head.append(cat, time);

      const msg = document.createElement("div");
      msg.className = "recorder-item-msg";
      msg.textContent = item.summary;

      li.append(head, msg);
      els.recorderList.appendChild(li);
    }
  }

  function exportAuditJsonl() {
    const content = state.auditEntries
      .slice()
      .reverse()
      .map((item) => JSON.stringify(item))
      .join("\n");
    const blob = new Blob([content + "\n"], { type: "application/x-ndjson" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "localdive-session-audit.jsonl";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  // ───────────────────────── Setup Wizard ─────────────────────────
  function renderSystemStatus(status) {
    if (!status) return;
    state.systemStatus = status;
    applyModeUI(status.mode);
    applyPrivacyUI(status.privacy_curtain_enabled);
    if (status.kill_switch_engaged) {
      applyKillSwitchUI(true, "active", 0);
    }

    // Air-gap badge
    els.airgapBadge.className = status.air_gap_enforced
      ? "status-pill pill-emerald"
      : "status-pill pill-slate";
    els.airgapBadge.lastChild.textContent = status.air_gap_enforced ? " AIR-GAPPED" : " CHECK AIR-GAP";

    // Hardware advisor
    const hw = status.hardware || { ram_gb: 0, vram_gb: 0, recommended_tier: "eco-cpu" };
    els.hwRam.textContent = `${hw.ram_gb} GB`;
    els.hwVram.textContent = `${hw.vram_gb} GB`;
    els.hwTierBadge.textContent = hw.recommended_tier;
    document.querySelectorAll("#tier-cards .tier-card").forEach((card) => {
      card.classList.toggle("active", card.dataset.tier === hw.recommended_tier);
    });

    // Local loopback endpoints
    els.endpointList.textContent = "";
    const endpoints = status.local_endpoints || {};
    for (const ep of ipc.LOOPBACK_ENDPOINTS) {
      const online = Boolean(endpoints[ep.key]);
      const li = document.createElement("li");
      li.className = "endpoint-row";

      const meta = document.createElement("div");
      meta.className = "endpoint-meta";
      const name = document.createElement("strong");
      name.textContent = ep.label;
      const urlSpan = document.createElement("span");
      urlSpan.className = "mono";
      urlSpan.textContent = ep.url;
      meta.append(name, urlSpan);

      const badge = document.createElement("span");
      badge.className = `status-pill ${online ? "pill-emerald" : "pill-slate"}`;
      badge.textContent = online ? "ONLINE" : "OFFLINE";

      li.append(meta, badge);
      els.endpointList.appendChild(li);
    }

    // Permissions
    els.permStatusList.textContent = "";
    const perms = status.permissions || {};
    const permDefs = [
      ["screen_capture", "Screen Capture", "Required for local VLM screenshots & frame-diff"],
      ["accessibility", "Accessibility Tree", "Required for Tier 2 grounding & Privacy Curtain"],
      ["input_injection", "Input Injection", "Used only in ACT mode with kill switch active"],
      ["microphone", "Microphone (Optional)", "Local Push-to-Talk via whisper.cpp"],
    ];
    for (const [key, label, hint] of permDefs) {
      const granted = Boolean(perms[key]);
      const li = document.createElement("li");
      li.className = "perm-row";
      const meta = document.createElement("div");
      meta.className = "endpoint-meta";
      const title = document.createElement("strong");
      title.textContent = label;
      const sub = document.createElement("span");
      sub.textContent = hint;
      meta.append(title, sub);
      const badge = document.createElement("span");
      badge.className = `status-pill ${granted ? "pill-emerald" : "pill-slate"}`;
      badge.textContent = granted ? "GRANTED" : "CHECK OS";
      li.append(meta, badge);
      els.permStatusList.appendChild(li);
    }
  }

  function openWizard() {
    els.wizardBackdrop.classList.remove("hidden");
    els.wizardBackdrop.setAttribute("aria-hidden", "false");
    renderTopologyWizard();
    els.wizardCloseBtn.focus();
  }

  function closeWizard() {
    els.wizardBackdrop.classList.add("hidden");
    els.wizardBackdrop.setAttribute("aria-hidden", "true");
    els.wizardBtn.focus();
  }

  function toggleRecorder(forceOpen) {
    const isHidden = els.recorderDrawer.classList.contains("hidden");
    const nextOpen = typeof forceOpen === "boolean" ? forceOpen : isHidden;
    els.recorderDrawer.classList.toggle("hidden", !nextOpen);
    els.recorderDrawer.setAttribute("aria-hidden", String(!nextOpen));
    els.recorderBtn.setAttribute("aria-expanded", String(nextOpen));
  }

  async function runModelVerification() {
    els.verifyModelsBtn.disabled = true;
    els.verifySummary.textContent = "Computing SHA-256 digests locally…";
    try {
      const report = await ipc.verifyLocalModels();
      const models = Array.isArray(report.models) ? report.models : [];
      els.modelTableBody.textContent = "";
      if (models.length === 0) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 4;
        td.className = "muted";
        td.textContent = "No model manifest entries found.";
        tr.appendChild(td);
        els.modelTableBody.appendChild(tr);
      } else {
        for (const m of models) {
          const tr = document.createElement("tr");
          const tdName = document.createElement("td");
          tdName.className = "mono";
          tdName.textContent = m.name || m.id;
          const tdRole = document.createElement("td");
          tdRole.textContent = m.role || "Local Model";
          const tdHash = document.createElement("td");
          tdHash.className = "mono muted";
          const digest = String(m.expected_sha256 || "");
          tdHash.textContent = digest ? `${digest.slice(0, 12)}…${digest.slice(-8)}` : "n/a";
          const tdStatus = document.createElement("td");
          const pill = document.createElement("span");
          const st = String(m.status || "PENDING").toUpperCase();
          pill.className = `status-pill ${
            st === "VERIFIED"
              ? "pill-emerald"
              : st === "MISMATCH"
                ? "risk-destructive"
                : "pill-slate"
          }`;
          pill.textContent = st;
          tdStatus.appendChild(pill);
          tr.append(tdName, tdRole, tdHash, tdStatus);
          els.modelTableBody.appendChild(tr);
        }
      }
      els.verifySummary.textContent = `${report.verified_count ?? 0}/${report.total_count ?? models.length} local model files verified · Zero remote downloads.`;
    } catch (err) {
      els.verifySummary.textContent = `Verification error: ${err.message || err}`;
    } finally {
      els.verifyModelsBtn.disabled = false;
    }
  }

  // ───────────────────────── Draggable Command Bar ─────────────────────────
  function initDrag() {
    let dragging = false;
    let startX = 0;
    let startY = 0;
    let origLeft = 0;
    let origTop = 0;

    els.dragHandle.addEventListener("pointerdown", (e) => {
      if (e.target.closest("button, select, input")) return;
      dragging = true;
      const rect = els.commandBarShell.getBoundingClientRect();
      startX = e.clientX;
      startY = e.clientY;
      origLeft = rect.left;
      origTop = rect.top;
      els.commandBarShell.classList.add("is-dragged");
      els.commandBarShell.style.left = `${origLeft}px`;
      els.commandBarShell.style.top = `${origTop}px`;
      els.dragHandle.setPointerCapture(e.pointerId);
    });

    els.dragHandle.addEventListener("pointermove", (e) => {
      if (!dragging) return;
      const maxLeft = Math.max(8, window.innerWidth - els.commandBarShell.offsetWidth - 8);
      const maxTop = Math.max(8, window.innerHeight - els.commandBarShell.offsetHeight - 8);
      const nextLeft = Math.max(8, Math.min(maxLeft, origLeft + (e.clientX - startX)));
      const nextTop = Math.max(8, Math.min(maxTop, origTop + (e.clientY - startY)));
      els.commandBarShell.style.left = `${nextLeft}px`;
      els.commandBarShell.style.top = `${nextTop}px`;
      if (state.activeAction && !state.reducedMotion) {
        drawOverlayFrame(performance.now());
      }
    });

    const stopDrag = () => {
      dragging = false;
    };
    els.dragHandle.addEventListener("pointerup", stopDrag);
    els.dragHandle.addEventListener("pointercancel", stopDrag);
  }

  // ───────────────────────── Event Wiring ─────────────────────────
  async function handleSubmitPrompt(text) {
    const prompt = String(text || "").trim();
    if (!prompt) return;
    if (state.promptHistory[0] !== prompt) {
      state.promptHistory.unshift(prompt);
      if (state.promptHistory.length > 30) state.promptHistory.pop();
    }
    state.historyIndex = -1;

    try {
      const action = await ipc.submitPrompt(prompt, state.selectedDisplayId);
      // In Tauri dual-window mode, overlay:render_action drives rendering.
      // In standalone single-window fallback, event listener already fires.
      if (action && !state.activeAction && windowRole !== "command-bar") {
        renderAction(action);
      }
    } catch (err) {
      setPipelineStatus("ERROR", err.message || String(err));
      addAuditEntry({
        category: "pipeline",
        summary: `Blocked: ${err.message || err}`,
      });
    }
  }

  async function fireKillSwitch(reason) {
    const t0 = performance.now();
    clearOverlayUI();
    try {
      const res = await ipc.triggerKillSwitch(reason || "double_esc", true);
      applyKillSwitchUI(true, reason || "double_esc", res && res.latency_ms);
    } catch (_err) {
      applyKillSwitchUI(true, reason || "double_esc", +(performance.now() - t0).toFixed(2));
    }
  }

  function wireControls() {
    els.modePointBtn.addEventListener("click", async () => {
      const res = await ipc.setExecutionMode("POINT_ONLY", false);
      applyModeUI(res.mode || "POINT_ONLY");
    });

    els.modeActBtn.addEventListener("click", async () => {
      if (state.killSwitchEngaged) {
        setPipelineStatus("ABORTED", "Reset kill switch before switching to ACT mode.");
        return;
      }
      const res = await ipc.setExecutionMode("ACT", false);
      applyModeUI(res.mode || "ACT");
    });

    els.promptForm.addEventListener("submit", (e) => {
      e.preventDefault();
      handleSubmitPrompt(els.promptInput.value);
    });

    els.promptInput.addEventListener("input", () => {
      els.promptClearBtn.classList.toggle("hidden", !els.promptInput.value);
    });

    els.promptInput.addEventListener("keydown", (e) => {
      if (e.key === "ArrowUp" && state.promptHistory.length > 0) {
        e.preventDefault();
        state.historyIndex = Math.min(state.promptHistory.length - 1, state.historyIndex + 1);
        els.promptInput.value = state.promptHistory[state.historyIndex];
      } else if (e.key === "ArrowDown") {
        e.preventDefault();
        state.historyIndex = Math.max(-1, state.historyIndex - 1);
        els.promptInput.value = state.historyIndex >= 0 ? state.promptHistory[state.historyIndex] : "";
      }
      els.promptClearBtn.classList.toggle("hidden", !els.promptInput.value);
    });

    els.promptClearBtn.addEventListener("click", () => {
      els.promptInput.value = "";
      els.promptClearBtn.classList.add("hidden");
      els.promptInput.focus();
    });

    document.querySelectorAll(".quick-chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        const prompt = chip.dataset.prompt || "";
        els.promptInput.value = prompt;
        els.promptClearBtn.classList.remove("hidden");
        handleSubmitPrompt(prompt);
      });
    });

    els.pttBtn.addEventListener("click", async () => {
      try {
        const res = await ipc.togglePtt(!state.pttActive);
        state.pttActive = Boolean(res.active);
        els.pttBtn.classList.toggle("listening", state.pttActive);
        els.pttBtn.setAttribute("aria-pressed", String(state.pttActive));
        if (!state.pttActive) {
          els.pttTranscript.classList.add("hidden");
        }
      } catch (err) {
        setPipelineStatus("ERROR", `PTT error: ${err.message || err}`);
      }
    });

    els.privacyBtn.addEventListener("click", async () => {
      const res = await ipc.updatePrivacyCurtain(!state.privacyCurtainEnabled);
      applyPrivacyUI(res.privacy_curtain_enabled);
    });

    els.displaySelect.addEventListener("change", () => {
      state.selectedDisplayId = els.displaySelect.value;
      renderTopologyWizard();
    });

    els.ghostConfirmBtn.addEventListener("click", async () => {
      try {
        await ipc.confirmPendingAction(true);
      } catch (err) {
        setPipelineStatus("ERROR", err.message || String(err));
      }
    });

    els.ghostCancelBtn.addEventListener("click", async () => {
      await ipc.confirmPendingAction(false);
    });

    els.killswitchBtn.addEventListener("click", () => fireKillSwitch("manual_button"));

    els.killswitchResetBtn.addEventListener("click", async () => {
      await ipc.triggerKillSwitch("user_reset", false);
      applyKillSwitchUI(false);
      applyModeUI("POINT_ONLY");
    });

    els.collapsedPill.addEventListener("click", () => toggleCommandBarVisibility(true));

    // Flight Recorder
    els.recorderBtn.addEventListener("click", () => toggleRecorder());
    els.recorderCloseBtn.addEventListener("click", () => toggleRecorder(false));
    els.recorderExportBtn.addEventListener("click", exportAuditJsonl);
    els.recorderClearBtn.addEventListener("click", () => {
      state.auditEntries = [];
      els.recorderCount.textContent = "0";
      renderAuditList();
    });
    document.querySelectorAll(".filter-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.activeFilter = btn.dataset.filter || "all";
        document.querySelectorAll(".filter-chip").forEach((b) => {
          b.classList.toggle("active", b === btn);
        });
        renderAuditList();
      });
    });

    // Setup Wizard
    els.wizardBtn.addEventListener("click", openWizard);
    els.wizardCloseBtn.addEventListener("click", closeWizard);
    els.wizardDoneBtn.addEventListener("click", closeWizard);
    els.wizardBackdrop.addEventListener("click", (e) => {
      if (e.target === els.wizardBackdrop) closeWizard();
    });
    els.refreshStatusBtn.addEventListener("click", async () => {
      const status = await ipc.getSystemStatus();
      renderSystemStatus(status);
    });
    els.verifyModelsBtn.addEventListener("click", runModelVerification);

    document.querySelectorAll(".wizard-tab").forEach((tab) => {
      tab.addEventListener("click", () => {
        const target = tab.dataset.tab;
        document.querySelectorAll(".wizard-tab").forEach((t) => {
          const isActive = t === tab;
          t.classList.toggle("active", isActive);
          t.setAttribute("aria-selected", String(isActive));
        });
        document.querySelectorAll(".wizard-panel").forEach((panel) => {
          panel.classList.toggle("hidden", panel.dataset.panel !== target);
        });
        if (target === "displays") {
          renderTopologyWizard();
        }
      });
    });

    // Global UI Keyboard Shortcuts
    window.addEventListener("keydown", (e) => {
      // Cmd/Ctrl + Shift + Space -> toggle floating command bar
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.code === "Space") {
        e.preventDefault();
        toggleCommandBarVisibility();
        return;
      }

      // Double-Esc within 400ms ALWAYS triggers atomic kill switch
      if (e.key === "Escape") {
        const now = performance.now();
        if (now - state.lastEscMs <= DOUBLE_ESC_WINDOW_MS) {
          state.lastEscMs = 0;
          e.preventDefault();
          fireKillSwitch("double_esc");
          return;
        }
        state.lastEscMs = now;

        // Single Esc gracefully closes open modal/drawer
        if (!els.wizardBackdrop.classList.contains("hidden")) {
          closeWizard();
        } else if (!els.recorderDrawer.classList.contains("hidden")) {
          toggleRecorder(false);
        }
      }
    });

    window.addEventListener("resize", () => {
      resizeCanvas();
      if (!els.wizardBackdrop.classList.contains("hidden")) {
        renderTopologyWizard();
      }
    });

    initDrag();
  }

  async function subscribeLockedEvents() {
    await ipc.listen("overlay:render_action", (payload) => {
      renderAction(payload);
    });

    await ipc.listen("overlay:clear", () => {
      clearOverlayUI();
    });

    await ipc.listen("killswitch:triggered", (payload) => {
      clearOverlayUI();
      applyKillSwitchUI(true, payload.reason || "double_esc", payload.latency_ms);
    });

    await ipc.listen("ptt:transcript", (payload) => {
      const active = Boolean(payload.active);
      state.pttActive = active;
      els.pttBtn.classList.toggle("listening", active);
      els.pttBtn.setAttribute("aria-pressed", String(active));

      if (payload.text) {
        els.pttTranscript.classList.remove("hidden");
        els.pttTranscriptText.textContent = payload.text;
        if (!payload.partial) {
          els.promptInput.value = payload.text;
          els.promptClearBtn.classList.remove("hidden");
        }
      } else if (!active) {
        els.pttTranscript.classList.add("hidden");
      }
    });

    await ipc.listen("pipeline:status", (payload) => {
      setPipelineStatus(payload.stage, payload.message);
    });

    await ipc.listen("audit:entry", (payload) => {
      addAuditEntry(payload);
    });
  }

  function initVoiceSelfTest() {
    const toggleBtn = $("voice-test-btn");
    const panel = $("voice-test-panel");
    const liveBtn = $("vt-live-btn");
    const hostBtn = $("vt-host-btn");
    const sttBtn = $("vt-stt-btn");
    const badge = $("vt-vad-badge");
    const dbReadout = $("vt-db-readout");
    const meterFill = $("vt-meter-fill");
    const meterTrack = meterFill ? meterFill.parentElement : null;
    const msgEl = $("vt-status-msg");
    const audioEl = $("vt-clip-audio");
    const devNote = $("vt-device-note");
    const wizardMicBtn = $("wizard-mic-test-btn");
    const wizardDevicesEl = $("wizard-audio-devices");

    if (!panel || typeof window.LocalDiveVoiceTester !== "function") return;

    const tester = new window.LocalDiveVoiceTester((ev) => {
      if (typeof ev.levelPct === "number" && meterFill) {
        meterFill.style.width = `${ev.levelPct}%`;
        if (meterTrack) meterTrack.setAttribute("aria-valuenow", String(ev.levelPct));
      }
      if (dbReadout && typeof ev.peakDbfs === "number") {
        dbReadout.textContent = `Peak: ${ev.peakDbfs <= -95 ? "--" : ev.peakDbfs.toFixed(1)} dBFS`;
      }
      if (badge) {
        badge.textContent = ev.status === "VOICE_DETECTED" ? "Voice Detected!" : (ev.status || "IDLE");
        badge.className =
          ev.status === "VOICE_DETECTED"
            ? "status-pill pill-emerald mono"
            : ev.status === "ERROR"
              ? "status-pill pill-danger mono"
              : "chip chip-muted mono";
      }
      if (msgEl && ev.message) msgEl.textContent = ev.message;
      if (liveBtn) liveBtn.textContent = ev.active ? "Stop Mic Test" : "Start Live Mic";
      if (audioEl && ev.clipUrl) {
        audioEl.src = ev.clipUrl;
        audioEl.classList.remove("hidden");
      }
    });

    async function refreshDevices() {
      const res = await tester.fetchAudioDevices();
      const summary = res && res.note ? res.note : "No host audio devices probed.";
      if (devNote) devNote.textContent = summary;
      if (wizardDevicesEl) wizardDevicesEl.textContent = summary;
    }

    function openPanel() {
      panel.classList.remove("hidden");
      if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "true");
      refreshDevices();
    }

    if (toggleBtn) {
      toggleBtn.addEventListener("click", () => {
        const isHidden = panel.classList.contains("hidden");
        if (isHidden) {
          openPanel();
        } else {
          tester.stopLiveTest();
          panel.classList.add("hidden");
          toggleBtn.setAttribute("aria-expanded", "false");
        }
      });
    }

    if (wizardMicBtn) {
      wizardMicBtn.addEventListener("click", () => {
        const wizClose = $("wizard-close-btn");
        if (wizClose) wizClose.click();
        openPanel();
      });
    }

    if (liveBtn) {
      liveBtn.addEventListener("click", () => {
        if (tester.active) {
          tester.stopLiveTest();
        } else {
          tester.startLiveTest();
        }
      });
    }

    if (hostBtn) {
      hostBtn.addEventListener("click", () => {
        tester.runHostMicTest(2);
      });
    }

    if (sttBtn) {
      sttBtn.addEventListener("click", async () => {
        const res = await tester.checkOfflineStt();
        if (msgEl) {
          msgEl.textContent =
            res && res.transcript
              ? `Offline STT (${res.engine}): "${res.transcript}"`
              : (res && res.message) || "No offline STT model loaded yet.";
        }
        addAuditEntry({
          category: "pipeline",
          summary: res && res.ok ? `STT ok (${res.engine})` : "STT check: no offline engine loaded",
        });
      });
    }

    refreshDevices();
  }

  async function bootstrap() {
    els.runtimeBadge.textContent = ipc.isTauri ? "TAURI DESKTOP" : "OFFLINE PREVIEW";
    els.runtimeBadge.className = ipc.isTauri
      ? "status-pill pill-emerald"
      : "status-pill pill-slate";

    resizeCanvas();
    wireControls();
    await subscribeLockedEvents();

    try {
      const topology = await ipc.listDisplays();
      if (topology && Array.isArray(topology.displays)) {
        state.displays = topology.displays;
        state.virtualBounds = topology.virtual_bounds || null;
        const primary = state.displays.find((d) => d.is_primary) || state.displays[0];
        if (primary) state.selectedDisplayId = primary.id;
        renderDisplayOptions();
      }

      const status = await ipc.getSystemStatus();
      renderSystemStatus(status);
      if (status && status.companion_online) {
        els.runtimeBadge.textContent = "LIVE LOOPBACK";
        els.runtimeBadge.className = "status-pill pill-emerald";
      }
      initVoiceSelfTest();
    } catch (err) {
      setPipelineStatus("ERROR", `Init error: ${err.message || err}`);
    }

    addAuditEntry({
      category: "pipeline",
      summary: `KairnVox UI initialized (${ipc.isTauri ? "Tauri v2" : "Offline Loopback"}) · POINT_ONLY default`,
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootstrap);
  } else {
    bootstrap();
  }
})();
