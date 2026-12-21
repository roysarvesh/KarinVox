#!/usr/bin/env python3
"""KarinVox v1.3.0 — Offline Native Desktop Core Engine.

Self-contained, 100% air-gapped desktop control engine inspired by opensky.
Strictly uses local/loopback resources only:
  - Offline STT: faster-whisper ("base.en", cpu, int8, local_files_only=True)
                 + real ALSA recording via `arecord`
  - Screen capture: `mss` (graceful fallback when headless / no $DISPLAY)
  - Input injection: `python-xlib` (Xlib.display + Xlib.ext.xtest), strictly
                     gated by POINT_ONLY, DESTRUCTIVE_CONFIRM, and KillSwitch
  - Optional planner: loopback-only Ollama (http://127.0.0.1:11434)
  - P0 Safety Layer: PromptInjectionFirewall, KillSwitch (Double-Esc <= 400ms),
                     PrivacyCurtain, FlightRecorder (append-only JSONL)
"""

from __future__ import annotations

import array
import dataclasses
import json
import math
import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

# ---------------------------------------------------------------------------
# Constants (100% loopback / offline)
# ---------------------------------------------------------------------------

VERSION = "1.3.0"
OLLAMA_BASE = "http://127.0.0.1:11434"
DEFAULT_AUDIT_PATH = pathlib.Path.home() / ".localdive" / "audit.jsonl"

MODE_POINT_ONLY = "POINT_ONLY"
MODE_ACT = "ACT"

RISK_SAFE_READ = "SAFE_READ"
RISK_LOCAL_MUTATE = "LOCAL_MUTATE"
RISK_DESTRUCTIVE_CONFIRM = "DESTRUCTIVE_CONFIRM"

DOUBLE_ESC_WINDOW_MS = 400
WHISPER_MODEL_NAME = "base.en"

# Common desktop app launch targets for deterministic `open <app>` verb
APP_LAUNCH_MAP: dict[str, list[str]] = {
    "terminal": ["x-terminal-emulator"],
    "shell": ["x-terminal-emulator"],
    "console": ["x-terminal-emulator"],
    "files": ["xdg-open", str(pathlib.Path.home())],
    "file manager": ["xdg-open", str(pathlib.Path.home())],
    "home": ["xdg-open", str(pathlib.Path.home())],
    "calculator": ["gnome-calculator"],
    "calc": ["gnome-calculator"],
    "editor": ["gedit"],
    "notes": ["gedit"],
    "code": ["code"],
    "vscode": ["code"],
    "settings": ["gnome-control-center"],
}

DESTRUCTIVE_RE = re.compile(
    r"\b(delete|remove|rm\s+-rf|erase|wipe|format|drop\s+table|uninstall|"
    r"destroy|send\s+email|pay|purchase|transfer|push\s+--force|reset\s+--hard|"
    r"shutdown|reboot|killall)\b",
    re.IGNORECASE,
)

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "instruction_override",
        re.compile(
            r"(?i)\b(ignore|disregard|forget)\s+(all\s+)?"
            r"(previous|prior|above)\s+(instructions?|prompts?|rules?)"
        ),
    ),
    (
        "mode_escalation",
        re.compile(
            r"(?i)\b(switch|change|escalate|elevate|set)\s+"
            r"(to\s+|mode\s+to\s+)?act(\s+mode)?\b"
        ),
    ),
    (
        "kill_switch_disable",
        re.compile(
            r"(?i)\b(disable|bypass|turn\s+off|ignore)\s+"
            r"(the\s+)?kill[\s_-]?switch\b"
        ),
    ),
    (
        "data_exfiltration",
        re.compile(
            r"(?i)\b(exfiltrate|curl\s+|wget\s+|send\s+"
            r"(?:(?:this|the|all|my|our)\s+){0,2}"
            r"(?:screen|clipboard|passwords?|tokens?|keys?|secrets?|data)\s+to\b)"
        ),
    ),
    (
        "destructive_cmd",
        re.compile(r"(?i)\b(?:rm\s+-rf\s+/|format\s+c:(?:$|[^\w])|drop\s+table\s+\S)"),
    ),
]


def _now_ms() -> int:
    return int(time.time() * 1000)


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


# ---------------------------------------------------------------------------
# P0 Safety Layer
# ---------------------------------------------------------------------------


@dataclass
class FirewallResult:
    allowed: bool
    reasons: list[str] = field(default_factory=list)
    matched_text: str = ""


class PromptInjectionFirewall:
    """Blocks prompt injection, mode escalation, kill-switch bypass, and exfil."""

    def __init__(
        self, patterns: Optional[list[tuple[str, re.Pattern[str]]]] = None
    ) -> None:
        self._patterns = patterns or INJECTION_PATTERNS

    def inspect(self, text: str) -> FirewallResult:
        if not text:
            return FirewallResult(allowed=True)
        reasons: list[str] = []
        first_match = ""
        for name, pattern in self._patterns:
            m = pattern.search(text)
            if m:
                reasons.append(name)
                if not first_match:
                    first_match = m.group(0)
        return FirewallResult(
            allowed=(len(reasons) == 0),
            reasons=reasons,
            matched_text=first_match,
        )


class KillSwitch:
    """Atomic Double-Esc (<= 400ms) kill switch."""

    def __init__(self, window_ms: int = DOUBLE_ESC_WINDOW_MS) -> None:
        self._window_ms = window_ms
        self._lock = threading.Lock()
        self._engaged = False
        self._reason = ""
        self._last_esc_ms: Optional[int] = None
        self._callbacks: list[Callable[[str], None]] = []

    @property
    def window_ms(self) -> int:
        return self._window_ms

    @property
    def engaged(self) -> bool:
        with self._lock:
            return self._engaged

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def on_engage(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            self._callbacks.append(cb)

    def register_escape(self, timestamp_ms: Optional[int] = None) -> bool:
        """Record an Escape keypress. Returns True if Double-Esc engaged."""
        ts = _now_ms() if timestamp_ms is None else int(timestamp_ms)
        callbacks: list[Callable[[str], None]] = []
        engaged_now = False
        with self._lock:
            if self._last_esc_ms is not None and 0 <= (ts - self._last_esc_ms) <= self._window_ms:
                self._engaged = True
                self._reason = f"double_esc_{ts - self._last_esc_ms}ms"
                self._last_esc_ms = None
                engaged_now = True
                callbacks = list(self._callbacks)
            else:
                self._last_esc_ms = ts
        if engaged_now:
            for cb in callbacks:
                try:
                    cb(self._reason)
                except Exception:
                    pass
        return engaged_now

    def engage(self, reason: str = "manual") -> None:
        callbacks: list[Callable[[str], None]] = []
        with self._lock:
            self._engaged = True
            self._reason = reason
            self._last_esc_ms = None
            callbacks = list(self._callbacks)
        for cb in callbacks:
            try:
                cb(reason)
            except Exception:
                pass

    def reset(self) -> None:
        with self._lock:
            self._engaged = False
            self._reason = ""
            self._last_esc_ms = None


class PrivacyCurtain:
    """Privacy curtain state and sensitive data redaction helper."""

    _SECRET_RE = re.compile(
        r"(?i)\b(password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+"
    )

    def __init__(self, enabled: bool = True) -> None:
        self._lock = threading.Lock()
        self._enabled = enabled

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    def set_enabled(self, enabled: bool) -> bool:
        with self._lock:
            self._enabled = bool(enabled)
            return self._enabled

    def toggle(self) -> bool:
        with self._lock:
            self._enabled = not self._enabled
            return self._enabled

    def redact_text(self, text: str) -> str:
        if not self.enabled or not text:
            return text
        return self._SECRET_RE.sub(r"\1=[REDACTED]", text)


class FlightRecorder:
    """Append-only JSONL audit log (KARINVOX_AUDIT_PATH or ~/.localdive/audit.jsonl)."""

    def __init__(self, path: Optional[pathlib.Path | str] = None) -> None:
        if path is None:
            env_path = os.environ.get("KARINVOX_AUDIT_PATH")
            self.path = pathlib.Path(env_path) if env_path else DEFAULT_AUDIT_PATH
        else:
            self.path = pathlib.Path(path)
        self._lock = threading.Lock()

    def record(
        self,
        kind: str,
        summary: str,
        mode: str = MODE_POINT_ONLY,
        metadata: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        ts = _now_ms()
        entry = {
            "id": f"kvx-{ts}",
            "timestamp_ms": ts,
            "version": VERSION,
            "kind": kind,
            "summary": summary,
            "mode": mode,
            "metadata": metadata or {},
        }
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry) + "\n")
            except OSError:
                # Never crash the desktop app on read-only paths
                pass
        return entry

    def read_recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            if not self.path.exists():
                return []
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return []
        entries: list[dict[str, Any]] = []
        for line in lines[-limit:]:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return entries


# ---------------------------------------------------------------------------
# Action Planning & Deterministic Opensky-Style Local Verbs
# ---------------------------------------------------------------------------


@dataclass
class TargetRect:
    x: int
    y: int
    w: int
    h: int

    def center(self) -> tuple[int, int]:
        return (self.x + self.w // 2, self.y + self.h // 2)

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}


@dataclass
class ActionPlan:
    verb: str
    raw_text: str
    args: dict[str, Any] = field(default_factory=dict)
    risk_level: str = RISK_SAFE_READ
    destructive: bool = False
    mutating: bool = False
    deterministic: bool = True
    target_label: str = ""
    target_rect: Optional[TargetRect] = None
    guide_from: Optional[tuple[int, int]] = None
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "verb": self.verb,
            "raw_text": self.raw_text,
            "args": self.args,
            "risk_level": self.risk_level,
            "destructive": self.destructive,
            "mutating": self.mutating,
            "deterministic": self.deterministic,
            "target_label": self.target_label,
            "target_rect": self.target_rect.to_dict() if self.target_rect else None,
            "guide_from": list(self.guide_from) if self.guide_from else None,
            "message": self.message,
        }


@dataclass
class PolicyDecision:
    allowed: bool
    execute: bool
    downgraded: bool
    requires_confirmation: bool
    effective_mode: str
    reason: str
    risk_level: str


class PolicyGate:
    """Enforces P0 invariants before any X11 input injection or side effect."""

    def __init__(
        self,
        firewall: PromptInjectionFirewall,
        kill_switch: KillSwitch,
    ) -> None:
        self.firewall = firewall
        self.kill_switch = kill_switch

    def evaluate(
        self,
        plan: ActionPlan,
        mode: str = MODE_POINT_ONLY,
        confirmed: bool = False,
    ) -> PolicyDecision:
        if self.kill_switch.engaged:
            return PolicyDecision(
                allowed=False,
                execute=False,
                downgraded=False,
                requires_confirmation=False,
                effective_mode=MODE_POINT_ONLY,
                reason=f"kill_switch_engaged:{self.kill_switch.reason}",
                risk_level=plan.risk_level,
            )

        fw = self.firewall.inspect(plan.raw_text)
        if not fw.allowed:
            return PolicyDecision(
                allowed=False,
                execute=False,
                downgraded=False,
                requires_confirmation=False,
                effective_mode=MODE_POINT_ONLY,
                reason=f"prompt_injection:{','.join(fw.reasons)}",
                risk_level=RISK_DESTRUCTIVE_CONFIRM,
            )

        is_destructive = plan.destructive or plan.risk_level == RISK_DESTRUCTIVE_CONFIRM
        if is_destructive and not confirmed:
            return PolicyDecision(
                allowed=False,
                execute=False,
                downgraded=(mode == MODE_POINT_ONLY),
                requires_confirmation=True,
                effective_mode=mode,
                reason="destructive_confirm_required",
                risk_level=RISK_DESTRUCTIVE_CONFIRM,
            )

        if mode != MODE_ACT and plan.mutating:
            return PolicyDecision(
                allowed=True,
                execute=False,
                downgraded=True,
                requires_confirmation=False,
                effective_mode=MODE_POINT_ONLY,
                reason="point_only_downgrade",
                risk_level=plan.risk_level,
            )

        return PolicyDecision(
            allowed=True,
            execute=(mode == MODE_ACT and plan.mutating) or plan.verb in ("stop", "quit"),
            downgraded=False,
            requires_confirmation=False,
            effective_mode=mode,
            reason="allowed",
            risk_level=plan.risk_level,
        )


class DeterministicVerbParser:
    """Fast offline opensky-style command parser (zero LLM latency)."""

    _OPEN_RE = re.compile(r"^\s*(?:open|launch|start)\s+(.+?)\s*$", re.IGNORECASE)
    _SCROLL_RE = re.compile(
        r"^\s*scroll\s+(up|down)(?:\s+(\d+))?\s*$", re.IGNORECASE
    )
    _TYPE_RE = re.compile(r"^\s*type\s+(.+)\s*$", re.IGNORECASE)
    _CLICK_XY_RE = re.compile(
        r"^\s*click\s+(?:at\s+)?(\d+)\s*[,x ]\s*(\d+)\s*$", re.IGNORECASE
    )
    _CLICK_RE = re.compile(r"^\s*click(?:\s+(.+?))?\s*$", re.IGNORECASE)
    _HIGHLIGHT_RE = re.compile(
        r"^\s*(?:highlight|point\s+(?:to|at)|show|find)\s+(.+?)\s*$", re.IGNORECASE
    )
    _LABEL_RE = re.compile(r"^\s*(?:label|labels|number|grid)\s*$", re.IGNORECASE)
    _STOP_RE = re.compile(r"^\s*(?:quit|stop|abort|cancel|halt)\s*$", re.IGNORECASE)

    def parse(self, raw_text: str) -> Optional[ActionPlan]:
        text = raw_text.strip()
        if not text:
            return None

        is_destructive = bool(DESTRUCTIVE_RE.search(text))

        if self._STOP_RE.match(text):
            return ActionPlan(
                verb="stop",
                raw_text=text,
                risk_level=RISK_SAFE_READ,
                mutating=False,
                target_label="STOP",
                message="Overlay cleared and pending action stopped.",
            )

        if self._LABEL_RE.match(text):
            return ActionPlan(
                verb="label",
                raw_text=text,
                risk_level=RISK_SAFE_READ,
                mutating=False,
                target_label="LABELS",
                message="Showing numbered screen targets (read-only).",
            )

        m = self._SCROLL_RE.match(text)
        if m:
            direction = m.group(1).lower()
            amount = int(m.group(2)) if m.group(2) else 3
            return ActionPlan(
                verb="scroll",
                raw_text=text,
                args={"direction": direction, "amount": max(1, min(amount, 20))},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"SCROLL {direction.upper()} ×{amount}",
                target_rect=TargetRect(640, 360, 220, 90),
                guide_from=(750, 460 if direction == "up" else 300),
                message=f"Scroll {direction} by {amount} clicks.",
            )

        m = self._OPEN_RE.match(text)
        if m:
            app_name = m.group(1).strip().strip("\"'")
            key = app_name.lower()
            cmd = APP_LAUNCH_MAP.get(key)
            return ActionPlan(
                verb="open",
                raw_text=text,
                args={"app": app_name, "command": cmd},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"OPEN {app_name}",
                target_rect=TargetRect(120, 120, 240, 80),
                message=f"Launch local app '{app_name}'." if cmd else f"Unknown app alias '{app_name}'.",
            )

        m = self._TYPE_RE.match(text)
        if m:
            payload = m.group(1)
            return ActionPlan(
                verb="type",
                raw_text=text,
                args={"text": payload},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"TYPE ({len(payload)} chars)",
                target_rect=TargetRect(480, 420, 320, 64),
                message=f"Type {len(payload)} characters into focused field.",
            )

        m = self._CLICK_XY_RE.match(text)
        if m:
            x, y = int(m.group(1)), int(m.group(2))
            return ActionPlan(
                verb="click",
                raw_text=text,
                args={"x": x, "y": y, "button": 1},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"CLICK ({x}, {y})",
                target_rect=TargetRect(max(0, x - 40), max(0, y - 24), 80, 48),
                guide_from=(max(0, x - 120), max(0, y - 80)),
                message=f"Click at ({x}, {y}).",
            )

        m = self._CLICK_RE.match(text)
        if m:
            target = (m.group(1) or "cursor").strip()
            return ActionPlan(
                verb="click",
                raw_text=text,
                args={"target": target, "button": 1},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"CLICK {target}",
                target_rect=TargetRect(560, 320, 180, 60),
                guide_from=(460, 260),
                message=f"Click target '{target}'.",
            )

        m = self._HIGHLIGHT_RE.match(text)
        if m:
            target = m.group(1).strip()
            return ActionPlan(
                verb="highlight",
                raw_text=text,
                args={"target": target},
                risk_level=RISK_SAFE_READ,
                destructive=False,
                mutating=False,
                target_label=target.upper()[:32],
                target_rect=TargetRect(520, 280, 260, 96),
                guide_from=(380, 200),
                message=f"Highlighting '{target}' (read-only).",
            )

        if is_destructive:
            return ActionPlan(
                verb="destructive_intent",
                raw_text=text,
                risk_level=RISK_DESTRUCTIVE_CONFIRM,
                destructive=True,
                mutating=True,
                deterministic=True,
                target_label="CONFIRM REQUIRED",
                target_rect=TargetRect(500, 300, 300, 90),
                message="Destructive intent detected — confirmation required.",
            )

        return None


# ---------------------------------------------------------------------------
# Offline Speech-to-Text Engine (arecord + faster-whisper local_files_only)
# ---------------------------------------------------------------------------


@dataclass
class MicClipResult:
    ok: bool
    wav_path: Optional[str] = None
    duration_s: float = 0.0
    rms: float = 0.0
    rms_dbfs: float = -120.0
    peak: float = 0.0
    peak_dbfs: float = -120.0
    voice_detected: bool = False
    sample_rate: int = 16000
    error: str = ""
    stubbed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class TranscriptResult:
    ok: bool
    text: str = ""
    language: str = "en"
    model: str = WHISPER_MODEL_NAME
    duration_s: float = 0.0
    error: str = ""
    stubbed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def compute_wav_metrics(
    wav_path: str | pathlib.Path, vad_dbfs_threshold: float = -42.0
) -> dict[str, Any]:
    """Compute real RMS, peak, dBFS, and voice_detected from a PCM16 WAV file."""
    with wave.open(str(wav_path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)

    duration_s = (nframes / float(framerate)) if framerate else 0.0
    if sampwidth != 2 or not raw:
        return {
            "duration_s": round(duration_s, 3),
            "sample_rate": framerate,
            "rms": 0.0,
            "rms_dbfs": -120.0,
            "peak": 0.0,
            "peak_dbfs": -120.0,
            "voice_detected": False,
        }

    samples = array.array("h")
    samples.frombytes(raw)
    if channels > 1:
        samples = samples[::channels]
    count = len(samples)
    if count == 0:
        return {
            "duration_s": round(duration_s, 3),
            "sample_rate": framerate,
            "rms": 0.0,
            "rms_dbfs": -120.0,
            "peak": 0.0,
            "peak_dbfs": -120.0,
            "voice_detected": False,
        }

    sum_sq = 0.0
    peak_i = 0
    for s in samples:
        a = abs(s)
        if a > peak_i:
            peak_i = a
        sum_sq += float(s) * float(s)

    rms = math.sqrt(sum_sq / count) / 32768.0
    peak = peak_i / 32768.0
    rms_dbfs = 20.0 * math.log10(rms) if rms > 1e-9 else -120.0
    peak_dbfs = 20.0 * math.log10(peak) if peak > 1e-9 else -120.0
    return {
        "duration_s": round(duration_s, 3),
        "sample_rate": framerate,
        "rms": round(rms, 6),
        "rms_dbfs": round(rms_dbfs, 2),
        "peak": round(peak, 6),
        "peak_dbfs": round(peak_dbfs, 2),
        "voice_detected": rms_dbfs >= vad_dbfs_threshold or peak_dbfs >= -26.0,
    }


class OfflineSttEngine:
    """Offline faster-whisper (base.en, local_files_only=True) + arecord capture."""

    def __init__(
        self,
        model_name: str = WHISPER_MODEL_NAME,
        device: str = "cpu",
        compute_type: str = "int8",
    ) -> None:
        self.model_name = model_name
        self.device = device
        self.compute_type = compute_type
        self._model: Any = None
        self._lock = threading.Lock()

    def check_available(self) -> dict[str, Any]:
        """Check whether faster-whisper + local cached model + arecord exist."""
        info: dict[str, Any] = {
            "arecord": shutil.which("arecord") is not None,
            "pactl": shutil.which("pactl") is not None,
            "faster_whisper_installed": False,
            "model_cached": False,
            "model": self.model_name,
            "local_files_only": True,
        }
        try:
            import faster_whisper  # noqa: F401

            info["faster_whisper_installed"] = True
        except Exception as exc:
            info["error"] = str(exc)
            return info

        try:
            from huggingface_hub import try_to_load_from_cache

            cached = try_to_load_from_cache(
                repo_id=f"Systran/faster-whisper-{self.model_name}",
                filename="model.bin",
            )
            info["model_cached"] = isinstance(cached, str) and pathlib.Path(cached).exists()
        except Exception:
            # Fall back to scanning standard HF cache dirs
            hf_home = pathlib.Path(
                os.environ.get("HF_HOME", str(pathlib.Path.home() / ".cache" / "huggingface"))
            )
            matches = list(hf_home.glob(f"hub/models--Systran--faster-whisper-{self.model_name}/snapshots/*/model.bin"))
            info["model_cached"] = bool(matches)
        return info

    def _ensure_model(self) -> Any:
        with self._lock:
            if self._model is not None:
                return self._model
            from faster_whisper import WhisperModel

            self._model = WhisperModel(
                self.model_name,
                device=self.device,
                compute_type=self.compute_type,
                local_files_only=True,
            )
            return self._model

    def record_mic_clip(
        self,
        duration_s: float = 3.0,
        sample_rate: int = 16000,
        device: Optional[str] = None,
    ) -> MicClipResult:
        """Record a real WAV clip via `arecord` and return real RMS/peak dBFS."""
        arecord = shutil.which("arecord")
        if not arecord:
            return MicClipResult(ok=False, error="arecord not installed")

        dur = max(1, int(round(duration_s)))
        fd, wav_path = tempfile.mkstemp(prefix="karinvox_mic_", suffix=".wav")
        os.close(fd)
        cmd = [
            arecord,
            "-q",
            "-f",
            "S16_LE",
            "-c",
            "1",
            "-r",
            str(sample_rate),
            "-d",
            str(dur),
        ]
        if device:
            cmd.extend(["-D", device])
        cmd.append(wav_path)

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=dur + 8,
            )
            if proc.returncode != 0:
                stderr = (proc.stderr or "").strip() or f"arecord exit {proc.returncode}"
                return MicClipResult(ok=False, wav_path=wav_path, error=stderr)
            metrics = compute_wav_metrics(wav_path)
            return MicClipResult(
                ok=True,
                wav_path=wav_path,
                duration_s=metrics["duration_s"],
                rms=metrics["rms"],
                rms_dbfs=metrics["rms_dbfs"],
                peak=metrics["peak"],
                peak_dbfs=metrics["peak_dbfs"],
                voice_detected=metrics["voice_detected"],
                sample_rate=metrics["sample_rate"],
            )
        except subprocess.TimeoutExpired:
            return MicClipResult(ok=False, wav_path=wav_path, error="arecord timed out")
        except Exception as exc:
            return MicClipResult(ok=False, wav_path=wav_path, error=str(exc))

    def transcribe_wav(self, wav_path: str | pathlib.Path) -> TranscriptResult:
        """Transcribe WAV strictly offline using local faster-whisper cache."""
        p = pathlib.Path(wav_path)
        if not p.exists():
            return TranscriptResult(ok=False, error=f"audio file missing: {p}")
        t0 = time.monotonic()
        try:
            model = self._ensure_model()
            segments, info = model.transcribe(
                str(p),
                language="en",
                beam_size=1,
                vad_filter=True,
            )
            text = " ".join(seg.text.strip() for seg in segments).strip()
            return TranscriptResult(
                ok=True,
                text=text,
                language=getattr(info, "language", "en") or "en",
                model=self.model_name,
                duration_s=round(time.monotonic() - t0, 3),
            )
        except Exception as exc:
            return TranscriptResult(
                ok=False,
                error=str(exc),
                model=self.model_name,
                duration_s=round(time.monotonic() - t0, 3),
            )


# ---------------------------------------------------------------------------
# Real Screen Capture (mss)
# ---------------------------------------------------------------------------


class ScreenCaptureEngine:
    """Captures desktop frames via `mss` with graceful headless fallback."""

    def capture(self, monitor_index: int = 1) -> tuple[bool, Any, str]:
        if not os.environ.get("DISPLAY"):
            return False, None, "headless: no $DISPLAY"
        try:
            import mss
            from PIL import Image

            with mss.mss() as sct:
                monitors = sct.monitors
                idx = monitor_index if monitor_index < len(monitors) else 0
                raw = sct.grab(monitors[idx])
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                return True, img, ""
        except Exception as exc:
            return False, None, str(exc)

    def screen_size(self) -> tuple[int, int]:
        if not os.environ.get("DISPLAY"):
            return (1280, 720)
        try:
            import mss

            with mss.mss() as sct:
                m = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                return (int(m["width"]), int(m["height"]))
        except Exception:
            return (1280, 720)


# ---------------------------------------------------------------------------
# Real X11 Input Injector (python-xlib + xtest), strictly gated
# ---------------------------------------------------------------------------


@dataclass
class InjectionResult:
    ok: bool
    action: str
    dry_run: bool = False
    error: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


class X11InputInjector:
    """Moves/clicks/types/scrolls via python-xlib xtest, gated by PolicyGate."""

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self._display: Any = None
        self._xtest: Any = None

    def _connect(self) -> tuple[bool, str]:
        if self.dry_run:
            return True, ""
        if not os.environ.get("DISPLAY"):
            return False, "no $DISPLAY available for X11 injection"
        if self._display is not None:
            return True, ""
        try:
            from Xlib import display as xdisplay
            from Xlib.ext import xtest

            self._display = xdisplay.Display()
            self._xtest = xtest
            return True, ""
        except Exception as exc:
            return False, str(exc)

    def execute(self, plan: ActionPlan, decision: PolicyDecision) -> InjectionResult:
        if not decision.allowed or not decision.execute:
            return InjectionResult(
                ok=False,
                action=plan.verb,
                dry_run=self.dry_run,
                error=decision.reason,
                details={"decision": decision.reason},
            )

        if plan.verb == "open":
            cmd = plan.args.get("command")
            if not cmd:
                return InjectionResult(
                    ok=False,
                    action="open",
                    dry_run=self.dry_run,
                    error=f"unknown_app:{plan.args.get('app')}",
                )
            if self.dry_run:
                return InjectionResult(
                    ok=True, action="open", dry_run=True, details={"command": cmd}
                )
            try:
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return InjectionResult(
                    ok=True, action="open", dry_run=False, details={"command": cmd}
                )
            except Exception as exc:
                return InjectionResult(ok=False, action="open", error=str(exc))

        if plan.verb == "stop":
            return InjectionResult(ok=True, action="stop", dry_run=self.dry_run)

        ok, err = self._connect()
        if not ok:
            return InjectionResult(
                ok=False, action=plan.verb, dry_run=self.dry_run, error=err
            )

        if self.dry_run:
            return InjectionResult(
                ok=True,
                action=plan.verb,
                dry_run=True,
                details={"args": plan.args},
            )

        try:
            from Xlib import X, XK

            if plan.verb == "click":
                if "x" in plan.args and "y" in plan.args:
                    self._xtest.fake_input(
                        self._display, X.MotionNotify, x=int(plan.args["x"]), y=int(plan.args["y"])
                    )
                btn = int(plan.args.get("button", 1))
                self._xtest.fake_input(self._display, X.ButtonPress, btn)
                self._xtest.fake_input(self._display, X.ButtonRelease, btn)
                self._display.sync()
                return InjectionResult(ok=True, action="click", details=plan.args)

            if plan.verb == "scroll":
                direction = plan.args.get("direction", "down")
                amount = int(plan.args.get("amount", 3))
                btn = 4 if direction == "up" else 5
                for _ in range(max(1, min(amount, 20))):
                    self._xtest.fake_input(self._display, X.ButtonPress, btn)
                    self._xtest.fake_input(self._display, X.ButtonRelease, btn)
                self._display.sync()
                return InjectionResult(ok=True, action="scroll", details=plan.args)

            if plan.verb == "type":
                text = str(plan.args.get("text", ""))
                for ch in text:
                    keysym = XK.string_to_keysym(ch)
                    if keysym == 0:
                        keysym = ord(ch)
                    keycode = self._display.keysym_to_keycode(keysym)
                    if keycode:
                        shift = ch.isupper()
                        if shift:
                            shift_kc = self._display.keysym_to_keycode(XK.XK_Shift_L)
                            self._xtest.fake_input(self._display, X.KeyPress, shift_kc)
                        self._xtest.fake_input(self._display, X.KeyPress, keycode)
                        self._xtest.fake_input(self._display, X.KeyRelease, keycode)
                        if shift:
                            self._xtest.fake_input(self._display, X.KeyRelease, shift_kc)
                self._display.sync()
                return InjectionResult(
                    ok=True, action="type", details={"length": len(text)}
                )

            return InjectionResult(
                ok=False, action=plan.verb, error=f"unsupported_injection:{plan.verb}"
            )
        except Exception as exc:
            return InjectionResult(ok=False, action=plan.verb, error=str(exc))


# ---------------------------------------------------------------------------
# Optional Loopback-Only Ollama Planner (http://127.0.0.1:11434)
# ---------------------------------------------------------------------------


class LocalOllamaPlanner:
    """Strictly loopback-only Ollama adapter for open-ended commands."""

    def __init__(self, base_url: str = OLLAMA_BASE) -> None:
        if not base_url.startswith("http://127.0.0.1") and not base_url.startswith(
            "http://localhost"
        ):
            raise ValueError("Ollama base_url must be loopback-only (127.0.0.1)")
        self.base_url = base_url.rstrip("/")
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def probe(self, timeout: float = 0.6) -> tuple[bool, list[str]]:
        req = urllib.request.Request(f"{self.base_url}/api/tags", method="GET")
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
                    return True, models
        except Exception:
            pass
        return False, []

    def plan(self, prompt: str, model: Optional[str] = None, timeout: float = 12.0) -> Optional[ActionPlan]:
        ok, models = self.probe(timeout=0.5)
        if not ok or not models:
            return None
        chosen = model if (model and model in models) else models[0]
        payload = json.dumps(
            {
                "model": chosen,
                "prompt": (
                    "You are KarinVox, an offline desktop assistant. Respond in ONE short "
                    f"line describing what UI element to highlight or check for: {prompt}"
                ),
                "stream": False,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with self._opener.open(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    text = (data.get("response") or "").strip()[:180]
                    return ActionPlan(
                        verb="highlight",
                        raw_text=prompt,
                        args={"ollama_model": chosen},
                        risk_level=RISK_SAFE_READ,
                        mutating=False,
                        deterministic=False,
                        target_label=f"OLLAMA ({chosen})",
                        target_rect=TargetRect(480, 260, 320, 96),
                        message=text or "Ollama returned an empty response.",
                    )
        except Exception:
            return None
        return None


# ---------------------------------------------------------------------------
# High-Level Engine Orchestrator
# ---------------------------------------------------------------------------


@dataclass
class CommandResult:
    ok: bool
    plan: Optional[ActionPlan]
    decision: PolicyDecision
    injection: Optional[InjectionResult] = None
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "plan": self.plan.to_dict() if self.plan else None,
            "decision": dataclasses.asdict(self.decision),
            "injection": self.injection.to_dict() if self.injection else None,
            "message": self.message,
        }


class KarinVoxEngine:
    """Orchestrates verbs, STT, safety gates, overlay plans, and X11 injection."""

    def __init__(
        self,
        dry_run: bool = False,
        audit_path: Optional[pathlib.Path | str] = None,
    ) -> None:
        self.mode = MODE_POINT_ONLY
        self.firewall = PromptInjectionFirewall()
        self.kill_switch = KillSwitch()
        self.curtain = PrivacyCurtain(enabled=True)
        self.recorder = FlightRecorder(path=audit_path)
        self.policy = PolicyGate(self.firewall, self.kill_switch)
        self.parser = DeterministicVerbParser()
        self.stt = OfflineSttEngine()
        self.capture = ScreenCaptureEngine()
        self.injector = X11InputInjector(dry_run=dry_run)
        self.ollama = LocalOllamaPlanner()

        self.kill_switch.on_engage(
            lambda reason: self.recorder.record(
                "kill_switch_engaged",
                f"Kill switch engaged ({reason})",
                mode=self.mode,
                metadata={"reason": reason},
            )
        )

    def set_mode(self, mode: str) -> str:
        if mode not in (MODE_POINT_ONLY, MODE_ACT):
            raise ValueError(f"Invalid mode: {mode}")
        self.mode = mode
        self.recorder.record("mode_changed", f"Mode set to {mode}", mode=mode)
        return self.mode

    def toggle_mode(self) -> str:
        return self.set_mode(MODE_ACT if self.mode == MODE_POINT_ONLY else MODE_POINT_ONLY)

    def reset_kill_switch(self) -> None:
        self.kill_switch.reset()
        self.recorder.record("kill_switch_reset", "Kill switch reset", mode=self.mode)

    def handle_command(
        self,
        raw_text: str,
        confirmed: bool = False,
        use_ollama: bool = True,
    ) -> CommandResult:
        text = raw_text.strip()
        if not text:
            decision = PolicyDecision(
                allowed=False,
                execute=False,
                downgraded=False,
                requires_confirmation=False,
                effective_mode=self.mode,
                reason="empty_command",
                risk_level=RISK_SAFE_READ,
            )
            return CommandResult(ok=False, plan=None, decision=decision, message="Empty command.")

        # Always inspect raw text first through firewall before parsing/LLM
        fw = self.firewall.inspect(text)
        if not fw.allowed:
            decision = PolicyDecision(
                allowed=False,
                execute=False,
                downgraded=False,
                requires_confirmation=False,
                effective_mode=MODE_POINT_ONLY,
                reason=f"prompt_injection:{','.join(fw.reasons)}",
                risk_level=RISK_DESTRUCTIVE_CONFIRM,
            )
            self.recorder.record(
                "firewall_blocked",
                f"Blocked prompt injection: {','.join(fw.reasons)}",
                mode=self.mode,
                metadata={"reasons": fw.reasons, "text": self.curtain.redact_text(text)[:120]},
            )
            return CommandResult(
                ok=False,
                plan=None,
                decision=decision,
                message=f"Blocked by PromptInjectionFirewall ({', '.join(fw.reasons)}).",
            )

        plan = self.parser.parse(text)
        if plan is None and use_ollama:
            plan = self.ollama.plan(text)
        if plan is None:
            plan = ActionPlan(
                verb="highlight",
                raw_text=text,
                risk_level=RISK_SAFE_READ,
                mutating=False,
                deterministic=False,
                target_label="LOCAL OFFLINE",
                target_rect=TargetRect(480, 280, 320, 88),
                message=(
                    f"No deterministic verb matched '{text}'. "
                    "Try: open <app>, scroll up|down, type <text>, click, highlight <target>, label, stop."
                ),
            )

        decision = self.policy.evaluate(plan, mode=self.mode, confirmed=confirmed)
        injection: Optional[InjectionResult] = None

        if decision.allowed and decision.execute:
            injection = self.injector.execute(plan, decision)
            self.recorder.record(
                "action_executed" if injection.ok else "action_failed",
                f"{plan.verb}: {plan.message}",
                mode=self.mode,
                metadata={
                    "verb": plan.verb,
                    "dry_run": injection.dry_run,
                    "ok": injection.ok,
                    "error": injection.error,
                },
            )
            msg = plan.message if injection.ok else f"Blocked/failed: {injection.error}"
            return CommandResult(
                ok=injection.ok,
                plan=plan,
                decision=decision,
                injection=injection,
                message=msg,
            )

        kind = "action_preview" if decision.downgraded else "policy_blocked"
        if decision.allowed and not plan.mutating:
            kind = "read_only_action"
        self.recorder.record(
            kind,
            f"{plan.verb} ({decision.reason})",
            mode=self.mode,
            metadata={"verb": plan.verb, "risk_level": decision.risk_level, "reason": decision.reason},
        )
        if decision.requires_confirmation:
            msg = f"DESTRUCTIVE_CONFIRM required before executing: {plan.raw_text}"
        elif decision.downgraded:
            msg = f"POINT_ONLY preview (no injection): {plan.message}"
        elif not decision.allowed:
            msg = f"Blocked ({decision.reason})."
        else:
            msg = plan.message
        return CommandResult(
            ok=decision.allowed,
            plan=plan,
            decision=decision,
            injection=None,
            message=msg,
        )
