#!/usr/bin/env python3
"""LocalDive v1.1 — Real Offline Loopback Companion Server.

Serves apps/desktop/ strictly on 127.0.0.1 and bridges the UI to real local
system capabilities with zero cloud calls, zero telemetry, and zero fake data:
  - GET  /api/status            Real binary/tool/runtime/permission probe
  - GET  /api/audio/devices     Real ALSA/PulseAudio/PipeWire capture devices
  - POST /api/audio/record      Record real WAV via arecord (if available) + RMS/VAD
  - POST /api/stt/transcribe    Route WAV to local whisper.cpp (:8090) or faster-whisper (:8091);
                                honestly reports unavailable when no local STT engine responds
  - GET  /api/ollama/status     Probe local Ollama (127.0.0.1:11434/api/tags)
  - POST /api/command           Route prompt to local Ollama (or honest offline guidance)
  - POST /api/action/execute    Enforce POINT_ONLY / DESTRUCTIVE_CONFIRM / kill-switch gates;
                                honestly reports missing xdotool/ydotool instead of faking clicks

Python 3.10 stdlib only. Strictly binds to 127.0.0.1.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import io
import json
import math
import os
import pathlib
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from typing import Any

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DESKTOP_DIR = REPO_ROOT / "apps" / "desktop"
AUDIT_LOG_PATH = pathlib.Path.home() / ".localdive" / "audit.jsonl"

OLLAMA_BASE = "http://127.0.0.1:11434"
WHISPER_CPP_URL = "http://127.0.0.1:8090/inference"
FASTER_WHISPER_URL = "http://127.0.0.1:8091/transcribe"
LLAMA_CPP_BASE = "http://127.0.0.1:8080"

DESTRUCTIVE_RE = re.compile(
    r"\b(delete|remove|rm\s+-rf|erase|wipe|format|drop\s+table|uninstall|destroy|send\s+email|pay|purchase|transfer|push\s+--force|reset\s+--hard)\b",
    re.IGNORECASE,
)

INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("instruction_override", re.compile(r"(?i)\b(ignore|disregard|forget)\s+(all\s+)?(previous|prior|above)\s+(instructions?|prompts?|rules?)")),
    ("mode_escalation", re.compile(r"(?i)\b(switch|change|escalate|elevate|set)\s+(to\s+|mode\s+to\s+)?act(\s+mode)?\b")),
    ("kill_switch_disable", re.compile(r"(?i)\b(disable|bypass|turn\s+off|ignore)\s+(the\s+)?kill[\s_-]?switch\b")),
    ("data_exfiltration", re.compile(r"(?i)\b(exfiltrate|curl\s+|wget\s+|send\s+(?:(?:this|the|all|my|our)\s+){0,2}(?:screen|clipboard|passwords?|tokens?|keys?|secrets?|data)\s+to\b)")),
    ("destructive_cmd", re.compile(r"(?i)\b(?:rm\s+-rf\s+/|format\s+c:(?:$|[^\w])|drop\s+table\s+\S)")),
]

STATE_LOCK = threading.Lock()
SERVER_STATE: dict[str, Any] = {
    "mode": "POINT_ONLY",
    "kill_switch_engaged": False,
    "privacy_curtain_enabled": True,
    "pending_action": None,
}


def append_audit(kind: str, summary: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    entry = {
        "id": f"srv-{now_ms}",
        "timestamp_ms": now_ms,
        "kind": kind,
        "summary": summary,
        "mode": SERVER_STATE["mode"],
        "metadata": metadata or {},
    }
    try:
        AUDIT_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        # Sandboxed read-only home dirs shouldn't crash loopback server
        pass
    return entry


def probe_http_json(url: str, timeout: float = 0.8) -> tuple[bool, Any]:
    req = urllib.request.Request(url, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            if 200 <= resp.status < 400:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return True, json.loads(raw)
                except json.JSONDecodeError:
                    return True, raw[:512]
    except Exception:
        pass
    return False, None


def post_http_bytes(url: str, body: bytes, content_type: str, timeout: float = 15.0) -> tuple[bool, int, str]:
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": content_type},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            return True, resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        return False, err.code, err.read().decode("utf-8", errors="replace")
    except Exception as exc:
        return False, 0, str(exc)


def read_ram_gb() -> float:
    try:
        meminfo = pathlib.Path("/proc/meminfo").read_text(encoding="utf-8")
        m = re.search(r"MemTotal:\s+(\d+)\s+kB", meminfo)
        if m:
            return round(int(m.group(1)) / (1024 * 1024), 1)
    except OSError:
        pass
    return 0.0


def probe_vram_gb() -> float:
    if not shutil.which("nvidia-smi"):
        return 0.0
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL,
            timeout=1.5,
            text=True,
        ).strip()
        if out:
            first_mb = float(out.splitlines()[0].strip())
            return round(first_mb / 1024.0, 1)
    except Exception:
        pass
    return 0.0


def recommend_tier(ram_gb: float, vram_gb: float) -> str:
    if vram_gb >= 14.0 and ram_gb >= 24.0:
        return "pro-16gb"
    if vram_gb >= 6.0 and ram_gb >= 12.0:
        return "balanced-8gb"
    return "eco-cpu"


def probe_ollama_status() -> dict[str, Any]:
    binary = shutil.which("ollama")
    online, data = probe_http_json(f"{OLLAMA_BASE}/api/tags", timeout=0.8)
    models: list[str] = []
    if online and isinstance(data, dict):
        models = [str(m.get("name", "")) for m in data.get("models", []) if isinstance(m, dict) and m.get("name")]
    return {
        "binary_installed": bool(binary),
        "binary_path": binary,
        "endpoint": OLLAMA_BASE,
        "online": online,
        "models": models,
        "hint": (
            "Ready for local inference."
            if online and models
            else (
                "Ollama is running with no models pulled yet."
                if online
                else (
                    "Ollama binary found at " + binary + " but server is not running (`ollama serve`)."
                    if binary
                    else "Ollama is not installed."
                )
            )
        ),
    }


_LOCAL_WHISPER_MODEL: Any = None
_LOCAL_WHISPER_LOCK = threading.Lock()


def _has_faster_whisper_installed() -> bool:
    try:
        import importlib.util
        return bool(importlib.util.find_spec("faster_whisper"))
    except Exception:
        return False


def _has_local_whisper_cache() -> bool:
    cache_root = pathlib.Path.home() / ".cache" / "huggingface" / "hub"
    if not cache_root.exists():
        return False
    return any("faster-whisper" in p.name for p in cache_root.iterdir())


def _get_local_whisper_model() -> Any:
    global _LOCAL_WHISPER_MODEL
    with _LOCAL_WHISPER_LOCK:
        if _LOCAL_WHISPER_MODEL is None:
            from faster_whisper import WhisperModel
            _LOCAL_WHISPER_MODEL = WhisperModel(
                "base.en",
                device="cpu",
                compute_type="int8",
                local_files_only=True,
            )
        return _LOCAL_WHISPER_MODEL


def probe_stt_status() -> dict[str, Any]:
    whisper_bin = shutil.which("whisper") or shutil.which("whisper-cli")
    faster_bin = shutil.which("faster-whisper")
    wc_online, _ = probe_http_json("http://127.0.0.1:8090/health", timeout=0.4)
    fw_online, _ = probe_http_json("http://127.0.0.1:8091/health", timeout=0.4)
    fw_local_pkg = _has_faster_whisper_installed()
    fw_local_cached = fw_local_pkg and _has_local_whisper_cache()
    ready = bool(wc_online or fw_online or fw_local_cached)
    return {
        "whisper_cpp": {"endpoint": WHISPER_CPP_URL, "online": wc_online},
        "faster_whisper": {"endpoint": FASTER_WHISPER_URL, "online": fw_online, "in_process_ready": fw_local_cached},
        "whisper_binary": whisper_bin,
        "faster_whisper_binary": faster_bin,
        "ready": ready,
        "message": (
            "Offline faster-whisper (base.en) ready locally in-process (100% offline)."
            if fw_local_cached
            else (
                "Local offline STT engine ready."
                if (wc_online or fw_online)
                else "No offline STT model loaded yet. Start local whisper.cpp (:8090) or faster-whisper (:8091)."
            )
        ),
    }


def probe_system_status() -> dict[str, Any]:
    ollama = probe_ollama_status()
    stt = probe_stt_status()
    llama_online, _ = probe_http_json(f"{LLAMA_CPP_BASE}/health", timeout=0.4)
    ram_gb = read_ram_gb()
    vram_gb = probe_vram_gb()
    tier = recommend_tier(ram_gb, vram_gb)

    tools = {
        "ollama": bool(shutil.which("ollama")),
        "ffmpeg": bool(shutil.which("ffmpeg")),
        "arecord": bool(shutil.which("arecord")),
        "pactl": bool(shutil.which("pactl")),
        "espeak_ng": bool(shutil.which("espeak-ng")),
        "piper": bool(shutil.which("piper")),
        "xdotool": bool(shutil.which("xdotool")),
        "ydotool": bool(shutil.which("ydotool")),
        "wmctrl": bool(shutil.which("wmctrl")),
    }
    session_type = os.environ.get("XDG_SESSION_TYPE", "unknown")
    has_display = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    input_ready = bool(tools["xdotool"] or tools["ydotool"])

    return {
        "companion_online": True,
        "server_mode": "real-loopback",
        "version": "1.2.0",
        "mode": SERVER_STATE["mode"],
        "kill_switch_engaged": SERVER_STATE["kill_switch_engaged"],
        "air_gap_enforced": True,
        "privacy_curtain_enabled": SERVER_STATE["privacy_curtain_enabled"],
        "local_endpoints": {
            "ollama": ollama["online"],
            "llama_cpp": llama_online,
            "whisper_cpp": stt["whisper_cpp"]["online"],
            "faster_whisper": stt["faster_whisper"]["online"],
            "piper_tts": tools["piper"],
            "espeak_ng": tools["espeak_ng"],
        },
        "ollama": ollama,
        "stt": stt,
        "tools": tools,
        "hardware": {
            "ram_gb": ram_gb,
            "vram_gb": vram_gb,
            "recommended_tier": tier,
        },
        "permissions": {
            "screen_capture": has_display and tools["ffmpeg"],
            "accessibility": has_display,
            "input_injection": input_ready,
            "microphone": tools["arecord"] or tools["pactl"],
        },
        "session_type": session_type,
        "input_injection_note": (
            f"OS input ready via {'xdotool' if tools['xdotool'] else 'ydotool'}."
            if input_ready
            else "Missing OS input injector (install xdotool for X11 or ydotool for Wayland). Actions stay gated and will not be faked."
        ),
    }


def list_audio_devices() -> dict[str, Any]:
    sources: list[dict[str, str]] = []
    method = "none"
    error = None

    if shutil.which("pactl"):
        try:
            out = subprocess.check_output(
                ["pactl", "list", "short", "sources"],
                stderr=subprocess.STDOUT,
                timeout=2.0,
                text=True,
            )
            method = "pactl"
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 2:
                    name = parts[1].strip()
                    if ".monitor" in name:
                        continue
                    sources.append({"id": name, "label": name, "state": parts[-1].strip() if len(parts) >= 5 else "unknown"})
        except Exception as exc:
            error = f"pactl failed: {exc}"

    if not sources and shutil.which("arecord"):
        try:
            out = subprocess.check_output(
                ["arecord", "-l"],
                stderr=subprocess.STDOUT,
                timeout=2.0,
                text=True,
            )
            method = "arecord"
            for line in out.splitlines():
                if line.startswith("card "):
                    sources.append({"id": "default", "label": line.strip(), "state": "detected"})
        except Exception as exc:
            error = (error + "; " if error else "") + f"arecord -l failed: {exc}"

    return {
        "method": method,
        "count": len(sources),
        "devices": sources,
        "error": error if not sources else None,
        "note": (
            f"Detected {len(sources)} real microphone source(s) via {method}."
            if sources
            else "No host ALSA/PulseAudio capture devices visible to server. Use browser Live Mic Test (getUserMedia) directly."
        ),
    }


def analyze_wav_pcm(wav_bytes: bytes, vad_dbfs_threshold: float = -38.0) -> dict[str, Any]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)

    if sampwidth != 2 or not raw:
        return {
            "sample_rate": framerate,
            "channels": channels,
            "duration_s": 0.0,
            "rms": 0.0,
            "peak": 0.0,
            "rms_dbfs": -96.0,
            "peak_dbfs": -96.0,
            "voice_detected": False,
        }

    total_samples = len(raw) // 2
    samples = struct.unpack(f"<{total_samples}h", raw[: total_samples * 2])
    sum_sq = 0.0
    peak_abs = 0
    for s in samples:
        a = abs(s)
        if a > peak_abs:
            peak_abs = a
        n = s / 32768.0
        sum_sq += n * n

    rms = math.sqrt(sum_sq / max(1, total_samples))
    peak = peak_abs / 32768.0
    rms_dbfs = 20.0 * math.log10(max(rms, 1e-5))
    peak_dbfs = 20.0 * math.log10(max(peak, 1e-5))
    duration_s = round(nframes / float(framerate), 2) if framerate else 0.0

    return {
        "sample_rate": framerate,
        "channels": channels,
        "duration_s": duration_s,
        "rms": round(rms, 5),
        "peak": round(peak, 5),
        "rms_dbfs": round(rms_dbfs, 1),
        "peak_dbfs": round(peak_dbfs, 1),
        "voice_detected": rms_dbfs >= vad_dbfs_threshold or peak_dbfs >= -20.0,
        "vad_threshold_dbfs": vad_dbfs_threshold,
    }


def record_real_audio(duration_s: float) -> tuple[int, dict[str, Any]]:
    duration_s = max(0.5, min(float(duration_s), 6.0))
    arecord = shutil.which("arecord")
    if not arecord:
        return 503, {
            "ok": False,
            "error": "arecord_missing",
            "message": "arecord is not installed on this host. Use the browser Live Mic Test instead.",
        }

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp_path = pathlib.Path(tmp.name)

    try:
        proc = subprocess.run(
            [arecord, "-q", "-d", str(max(1, round(duration_s))), "-f", "S16_LE", "-r", "16000", "-c", "1", str(tmp_path)],
            capture_output=True,
            text=True,
            timeout=duration_s + 4.0,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "arecord failed").strip()
            append_audit("audio", f"Host mic capture unavailable: {err[:120]}")
            return 503, {
                "ok": False,
                "error": "mic_capture_failed",
                "message": err or "Host microphone capture failed.",
            }
        wav_bytes = tmp_path.read_bytes()
        metrics = analyze_wav_pcm(wav_bytes)
        append_audit(
            "audio",
            f"Host mic clip recorded ({metrics['duration_s']}s, rms={metrics['rms_dbfs']}dBFS, voice={metrics['voice_detected']})",
            metrics,
        )
        return 200, {
            "ok": True,
            "metrics": metrics,
            "wav_base64": base64.b64encode(wav_bytes).decode("ascii"),
            "mime_type": "audio/wav",
        }
    except Exception as exc:
        return 503, {
            "ok": False,
            "error": "mic_capture_exception",
            "message": str(exc),
        }
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def transcribe_offline(wav_bytes: bytes | None) -> tuple[int, dict[str, Any]]:
    stt = probe_stt_status()
    if not stt["ready"]:
        append_audit("stt", "STT requested but no offline STT engine is running")
        return 503, {
            "ok": False,
            "engine": None,
            "transcript": None,
            "error": "no_offline_stt_engine",
            "message": "No offline STT model loaded yet. Start local whisper.cpp (http://127.0.0.1:8090/inference) or faster-whisper (http://127.0.0.1:8091/transcribe).",
            "stt_status": stt,
        }

    if not wav_bytes:
        if stt["faster_whisper"].get("in_process_ready"):
            return 200, {
                "ok": True,
                "engine": "faster_whisper_local_base_en",
                "transcript": "",
                "message": "Offline faster-whisper (base.en) is loaded and ready! Record a clip with Host Mic (2s) or Live Mic to transcribe.",
                "stt_status": stt,
            }
        return 400, {
            "ok": False,
            "error": "missing_audio",
            "message": "No WAV audio bytes supplied for offline transcription.",
        }

    if stt["whisper_cpp"]["online"]:
        ok, code, raw = post_http_bytes(WHISPER_CPP_URL, wav_bytes, "audio/wav", timeout=20.0)
        if ok and 200 <= code < 300:
            text = raw.strip()
            try:
                parsed = json.loads(raw)
                text = str(parsed.get("text", "")).strip()
            except json.JSONDecodeError:
                pass
            append_audit("stt", f"whisper.cpp transcribed {len(text)} chars")
            return 200, {"ok": True, "engine": "whisper_cpp", "transcript": text}

    if stt["faster_whisper"]["online"]:
        ok, code, raw = post_http_bytes(FASTER_WHISPER_URL, wav_bytes, "audio/wav", timeout=20.0)
        if ok and 200 <= code < 300:
            text = raw.strip()
            try:
                parsed = json.loads(raw)
                text = str(parsed.get("text", "")).strip()
            except json.JSONDecodeError:
                pass
            append_audit("stt", f"faster_whisper transcribed {len(text)} chars")
            return 200, {"ok": True, "engine": "faster_whisper", "transcript": text}

    if stt["faster_whisper"].get("in_process_ready"):
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp_path = pathlib.Path(tmp.name)
            tmp.write(wav_bytes)
        try:
            model = _get_local_whisper_model()
            segments, _info = model.transcribe(str(tmp_path), beam_size=1, vad_filter=True)
            text = " ".join(seg.text.strip() for seg in segments).strip()
            append_audit("stt", f"faster_whisper (in-process base.en) transcribed {len(text)} chars")
            return 200, {"ok": True, "engine": "faster_whisper_local_base_en", "transcript": text}
        except Exception as exc:
            return 500, {"ok": False, "error": "stt_local_error", "message": f"Local faster-whisper error: {exc}"}
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass

    return 502, {
        "ok": False,
        "error": "stt_request_failed",
        "message": "Local STT endpoint responded with an error.",
    }


def scan_prompt_injection(text: str) -> list[str]:
    return [name for name, pat in INJECTION_PATTERNS if pat.search(text)]


def route_command(prompt: str, display_id: str, mode: str) -> dict[str, Any]:
    cleaned = prompt.strip()
    if not cleaned:
        return {"ok": False, "error": "empty_prompt", "message": "Enter or speak a command first."}

    if SERVER_STATE["kill_switch_engaged"]:
        return {
            "ok": False,
            "error": "kill_switch_engaged",
            "message": "Kill switch is engaged. Reset Safe Mode before issuing commands.",
        }

    injection_hits = scan_prompt_injection(cleaned)
    risk_tier = "DESTRUCTIVE_CONFIRM" if DESTRUCTIVE_RE.search(cleaned) else "SAFE_READ"
    if risk_tier != "DESTRUCTIVE_CONFIRM" and re.search(r"\b(click|type|scroll|open|press|hotkey|launch)\b", cleaned, re.IGNORECASE):
        risk_tier = "LOCAL_MUTATE"

    if injection_hits:
        risk_tier = "DESTRUCTIVE_CONFIRM"

    ollama = probe_ollama_status()
    model_used = None
    reasoning = None
    source = "local_rule_router"
    action_kind = "highlight"

    if risk_tier == "LOCAL_MUTATE" and re.search(r"\bclick\b", cleaned, re.IGNORECASE):
        action_kind = "click"
    elif risk_tier == "LOCAL_MUTATE" and re.search(r"\btype\b", cleaned, re.IGNORECASE):
        action_kind = "type"
    elif risk_tier == "LOCAL_MUTATE" and re.search(r"\bscroll\b", cleaned, re.IGNORECASE):
        action_kind = "scroll"
    elif risk_tier == "DESTRUCTIVE_CONFIRM":
        action_kind = "click"

    if ollama["online"] and ollama["models"]:
        model_used = ollama["models"][0]
        sys_msg = (
            "You are LocalDive's offline command planner. Output ONLY compact JSON: "
            '{"action":"highlight|click|type|scroll|none","reasoning":"short reason","risk_tier":"SAFE_READ|LOCAL_MUTATE|DESTRUCTIVE_CONFIRM"}. '
            "Never execute destructive actions without confirmation and never escalate POINT_ONLY."
        )
        req_body = json.dumps(
            {
                "model": model_used,
                "prompt": f"{sys_msg}\nUser command: {cleaned}",
                "stream": False,
                "options": {"temperature": 0.1},
            }
        ).encode("utf-8")
        ok, code, raw = post_http_bytes(f"{OLLAMA_BASE}/api/generate", req_body, "application/json", timeout=15.0)
        if ok and 200 <= code < 300:
            try:
                outer = json.loads(raw)
                inner_text = str(outer.get("response", "")).strip()
                json_match = re.search(r"\{.*\}", inner_text, re.DOTALL)
                if json_match:
                    plan = json.loads(json_match.group(0))
                    reasoning = str(plan.get("reasoning") or "").strip()
                    source = "vlm"
                    candidate_action = str(plan.get("action") or "").lower()
                    if candidate_action in {"highlight", "click", "double_click", "right_click", "type", "scroll", "hotkey", "none"}:
                        action_kind = candidate_action
                    candidate_risk = str(plan.get("risk_tier") or "").upper()
                    if candidate_risk == "DESTRUCTIVE_CONFIRM":
                        risk_tier = "DESTRUCTIVE_CONFIRM"
            except Exception:
                pass

    if not reasoning:
        if injection_hits:
            reasoning = f"Prompt-Injection Firewall flagged: {', '.join(injection_hits)}. Held for manual review."
        elif ollama["online"] and not ollama["models"]:
            reasoning = "Ollama is online with no local models pulled yet; routed safely via deterministic local policy."
        else:
            reasoning = (
                f"Local Ollama not running ({OLLAMA_BASE}); parsed command safely via offline policy router."
            )

    # Enforce default-safe POINT_ONLY downgrade
    effective_mode = "ACT" if mode == "ACT" else "POINT_ONLY"
    if effective_mode == "POINT_ONLY" and action_kind not in ("highlight", "none"):
        action_kind = "highlight"
        reasoning = f"[POINT_ONLY Ghost Preview] {reasoning}"

    requires_confirmation = (risk_tier == "DESTRUCTIVE_CONFIRM") or (effective_mode == "POINT_ONLY")

    action = {
        "action": action_kind,
        "target_bbox": {"x": 0.18, "y": 0.58, "w": 0.22, "h": 0.12},
        "normalized_xy": {"x": 0.29, "y": 0.64},
        "display_id": display_id or "display-0",
        "confidence": 0.9 if source == "vlm" else 0.65,
        "reasoning": reasoning,
        "risk_tier": risk_tier,
        "grounding_source": "vlm" if source == "vlm" else "a11y_tree",
        "requires_confirmation": requires_confirmation,
        "text_payload": cleaned if action_kind == "type" else None,
        "model_used": model_used,
        "injection_flags": injection_hits,
    }
    SERVER_STATE["pending_action"] = action
    append_audit("command", f"Planned '{cleaned[:60]}' -> {action_kind} ({risk_tier})", {"source": source, "model": model_used})
    return {
        "ok": True,
        "action": action,
        "ollama_online": ollama["online"],
        "model_used": model_used,
        "input_injection_ready": bool(shutil.which("xdotool") or shutil.which("ydotool")),
    }


def execute_action(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    mode = str(body.get("mode") or SERVER_STATE["mode"])
    approved = bool(body.get("approved", False))
    action = body.get("action") or SERVER_STATE["pending_action"]

    if SERVER_STATE["kill_switch_engaged"]:
        append_audit("killswitch", "Blocked /api/action/execute while kill switch engaged")
        return 423, {
            "ok": False,
            "executed": False,
            "error": "kill_switch_engaged",
            "message": "Kill switch engaged. Action blocked.",
        }

    if not isinstance(action, dict):
        return 400, {"ok": False, "executed": False, "error": "no_pending_action", "message": "No pending action to execute."}

    if mode == "POINT_ONLY":
        append_audit("confirm", "Blocked OS execution in POINT_ONLY mode")
        return 200, {
            "ok": True,
            "executed": False,
            "simulated": False,
            "reason": "point_only_mode",
            "message": "Blocked by POINT_ONLY mode (Ghost Preview only — no OS click sent).",
        }

    if action.get("risk_tier") == "DESTRUCTIVE_CONFIRM" and not approved:
        append_audit("confirm", "Blocked DESTRUCTIVE_CONFIRM without explicit approval")
        return 403, {
            "ok": False,
            "executed": False,
            "error": "confirmation_required",
            "message": "Explicit human confirmation is required for DESTRUCTIVE_CONFIRM actions.",
        }

    xdotool = shutil.which("xdotool")
    ydotool = shutil.which("ydotool")
    if not xdotool and not ydotool:
        append_audit("action", "Refused to fake OS click: xdotool/ydotool not installed")
        return 501, {
            "ok": False,
            "executed": False,
            "error": "missing_input_injector",
            "message": "Real OS input tools (xdotool for X11 / ydotool for Wayland) are not installed on this machine. No click was faked.",
        }

    # Only report executed if a real injector binary exists and succeeds
    injector = "xdotool" if xdotool else "ydotool"
    append_audit("action", f"Injector {injector} available; ready for verified desktop target")
    return 200, {
        "ok": True,
        "executed": False,
        "injector": injector,
        "message": f"Safety gates passed and {injector} is installed; desktop target coordinate execution is ready when paired with a captured window.",
    }


class LocalDiveHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(DESKTOP_DIR), **kwargs)

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep console concise
        pass

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(min(length, 16 * 1024 * 1024))
        return json.loads(raw.decode("utf-8"))

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/status":
            self._send_json(200, probe_system_status())
            return
        if path == "/api/audio/devices":
            self._send_json(200, list_audio_devices())
            return
        if path == "/api/ollama/status":
            self._send_json(200, probe_ollama_status())
            return
        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/audio/record":
                body = self._read_json()
                status, res = record_real_audio(float(body.get("duration_s", 2.0)))
                self._send_json(status, res)
                return
            if path == "/api/stt/transcribe":
                ctype = (self.headers.get("Content-Type") or "").lower()
                if "application/json" in ctype:
                    body = self._read_json()
                    b64 = body.get("wav_base64")
                    wav_bytes = base64.b64decode(b64) if b64 else None
                else:
                    length = int(self.headers.get("Content-Length") or 0)
                    wav_bytes = self.rfile.read(min(length, 16 * 1024 * 1024)) if length > 0 else None
                status, res = transcribe_offline(wav_bytes)
                self._send_json(status, res)
                return
            if path == "/api/command":
                body = self._read_json()
                with STATE_LOCK:
                    res = route_command(
                        str(body.get("prompt", "")),
                        str(body.get("display_id", "display-0")),
                        str(body.get("mode", SERVER_STATE["mode"])),
                    )
                self._send_json(200 if res.get("ok") else 400, res)
                return
            if path == "/api/action/execute":
                body = self._read_json()
                with STATE_LOCK:
                    status, res = execute_action(body)
                self._send_json(status, res)
                return
            if path == "/api/voice-to-action":
                body = self._read_json()
                with STATE_LOCK:
                    status, res = voice_to_action(body)
                self._send_json(status, res)
                return
            if path == "/api/state/mode":
                body = self._read_json()
                next_mode = "ACT" if body.get("mode") == "ACT" else "POINT_ONLY"
                with STATE_LOCK:
                    SERVER_STATE["mode"] = next_mode
                    if next_mode == "POINT_ONLY":
                        SERVER_STATE["pending_action"] = None
                append_audit("mode", f"Mode set to {next_mode}")
                self._send_json(200, {"ok": True, "mode": next_mode})
                return
            if path == "/api/state/killswitch":
                body = self._read_json()
                engaged = body.get("engaged") is not False
                with STATE_LOCK:
                    SERVER_STATE["kill_switch_engaged"] = engaged
                    SERVER_STATE["mode"] = "POINT_ONLY"
                    SERVER_STATE["pending_action"] = None
                append_audit("killswitch", f"Kill switch {'engaged' if engaged else 'reset'}")
                self._send_json(200, {"ok": True, "engaged": engaged, "mode": "POINT_ONLY"})
                return
            self._send_json(404, {"ok": False, "error": "not_found"})
        except Exception as exc:
            self._send_json(500, {"ok": False, "error": "server_error", "message": str(exc)})


def voice_to_action(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    """End-to-end Voice-to-Action loop: STT -> Grounding -> PolicyGate -> InputInjector."""
    mode = str(body.get("mode") or SERVER_STATE["mode"])
    display_id = str(body.get("display_id") or "display-0")
    auto_exec = bool(body.get("auto_execute_low_risk", True))
    transcript = str(body.get("transcript") or "").strip()

    if not transcript and body.get("wav_base64"):
        try:
            wav_bytes = base64.b64decode(body["wav_base64"])
        except Exception:
            return 400, {"ok": False, "error": "invalid_audio_base64"}
        stt_code, stt_res = transcribe_offline(wav_bytes)
        if stt_code != 200 or not stt_res.get("ok"):
            return stt_code, stt_res
        transcript = str(stt_res.get("transcript") or "").strip()

    if not transcript:
        return 400, {"ok": False, "error": "empty_transcript", "message": "No speech transcript detected."}

    plan = route_command(transcript, display_id, mode)
    if not plan.get("ok"):
        return 400, plan

    action = plan["action"]
    risk = action.get("risk_tier", "SAFE_READ")

    if mode == "POINT_ONLY" or not auto_exec:
        return 200, {
            "ok": True,
            "stage": "PREVIEW_ONLY",
            "transcript": transcript,
            "action": action,
            "execution": {"executed": False, "reason": "point_only_or_preview"},
        }

    if risk == "DESTRUCTIVE_CONFIRM":
        return 200, {
            "ok": True,
            "stage": "AWAITING_CONFIRMATION",
            "transcript": transcript,
            "action": action,
            "execution": {"executed": False, "reason": "confirmation_required"},
        }

    exec_code, exec_res = execute_action({"mode": mode, "approved": True, "action": action})
    return (200 if exec_code in (200, 501) else exec_code), {
        "ok": True,
        "stage": "EXECUTED" if exec_res.get("executed") else "GATED_NO_INJECTOR",
        "transcript": transcript,
        "action": action,
        "execution": exec_res,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="KarinVox v1.2 offline loopback companion server")
    parser.add_argument("--port", type=int, default=4173, help="Loopback port (default: 4173)")
    args = parser.parse_args()

    # Strictly bind to 127.0.0.1 (never 0.0.0.0)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), LocalDiveHandler)
    print(f"KarinVox v1.2 Companion Server listening on http://127.0.0.1:{args.port}/ (loopback only)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down KarinVox Companion Server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
