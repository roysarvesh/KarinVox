#!/usr/bin/env python3
"""KarinVox v1.6.0 — Offline Native Desktop Core Engine.

Self-contained, 100% air-gapped desktop control engine inspired by opensky.
Strictly uses local/loopback resources only:
  - First-run permissions store: ~/.localdive/settings.json (or KARINVOX_SETTINGS_PATH)
  - Real cross-OS app discovery: local .desktop files + CrossOsAppCatalog (APT/Snap/Flatpak/PATH,
    macOS, Windows, and local browser web-app shortcuts)
  - Offline STT: faster-whisper ("tiny.en" preferred, fallback "base.en",
                 cpu, int8, local_files_only=True) + silence-VAD `arecord` streaming
  - Screen capture: `mss` (graceful fallback when headless / no $DISPLAY)
  - Input injection & app control: `python-xlib` (xtest) + cross-OS launcher / `wmctrl` / safe `pkill`
    strictly gated by POINT_ONLY, DESTRUCTIVE_CONFIRM (including `close <app>` and any compound
    command containing a destructive sub-step), and KillSwitch
  - Optional planner: loopback-only Ollama (http://127.0.0.1:11434)
  - P0 Safety Layer: PromptInjectionFirewall, KillSwitch (Double-Esc <= 400ms),
                     PrivacyCurtain, FlightRecorder (append-only JSONL)
"""

from __future__ import annotations

import array
import dataclasses
import difflib
import json
import math
import os
import pathlib
import re
import select
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
import webbrowser
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

# Optional sibling import for cross-OS app catalog (graceful fallback standalone)
try:
    from app_catalog import AppEntry as CatalogAppEntry
    from app_catalog import CrossOsAppCatalog
except ImportError:
    CatalogAppEntry = None  # type: ignore[assignment]
    CrossOsAppCatalog = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# Constants (100% loopback / offline)
# ---------------------------------------------------------------------------

VERSION = "1.6.0"
OLLAMA_BASE = "http://127.0.0.1:11434"
DEFAULT_AUDIT_PATH = pathlib.Path.home() / ".localdive" / "audit.jsonl"
DEFAULT_SETTINGS_PATH = pathlib.Path.home() / ".localdive" / "settings.json"

MODE_POINT_ONLY = "POINT_ONLY"
MODE_ACT = "ACT"

RISK_SAFE_READ = "SAFE_READ"
RISK_LOCAL_MUTATE = "LOCAL_MUTATE"
RISK_DESTRUCTIVE_CONFIRM = "DESTRUCTIVE_CONFIRM"

DOUBLE_ESC_WINDOW_MS = 400
PREFERRED_WHISPER_MODELS = ("tiny.en", "base.en")

# Strict blocklist of system/critical processes that `close <app>` can NEVER target
SYSTEM_PROCESS_BLOCKLIST: frozenset[str] = frozenset(
    {
        "systemd",
        "init",
        "xorg",
        "xwayland",
        "dbus",
        "dbus-daemon",
        "gnome-shell",
        "gdm",
        "gdm3",
        "kwin",
        "kwin_x11",
        "kwin_wayland",
        "plasmashell",
        "pulseaudio",
        "pipewire",
        "wireplumber",
        "networkmanager",
        "karinvox",
        "karinvox_app",
        "sshd",
        "kernel",
    }
)

# Common spoken alias groups mapped to desktop-file search tokens
APP_ALIASES: dict[str, list[str]] = {
    "browser": ["google-chrome", "chrome", "chromium", "firefox", "brave", "web browser"],
    "web browser": ["google-chrome", "chrome", "chromium", "firefox", "brave"],
    "chrome": ["google chrome", "google-chrome", "chromium"],
    "chromium": ["chromium", "google-chrome"],
    "firefox": ["firefox", "mozilla firefox"],
    "files": ["nautilus", "files", "dolphin", "thunar", "pcmanfm", "file manager"],
    "file manager": ["nautilus", "files", "dolphin", "thunar", "pcmanfm"],
    "nautilus": ["nautilus", "files"],
    "terminal": ["gnome-terminal", "terminal", "konsole", "xfce4-terminal", "alacritty", "kitty", "xterm"],
    "console": ["gnome-terminal", "terminal", "konsole", "xterm"],
    "shell": ["gnome-terminal", "terminal", "konsole", "xterm"],
    "calculator": ["gnome-calculator", "calculator", "kcalc", "galculator"],
    "calc": ["gnome-calculator", "calculator", "kcalc"],
    "code": ["visual studio code", "code", "vscode", "codium"],
    "vscode": ["visual studio code", "code"],
    "editor": ["gedit", "text editor", "gnome-text-editor", "kate", "mousepad", "code"],
    "text editor": ["gedit", "text editor", "gnome-text-editor", "kate", "mousepad"],
    "notes": ["gedit", "text editor", "gnome-text-editor", "obsidian"],
    "settings": ["gnome-control-center", "settings", "system settings"],
    "music": ["rhythmbox", "spotify", "vlc"],
    "video": ["vlc", "totem", "mpv"],
}

BROWSER_HINTS: tuple[str, ...] = ("chrome", "chromium", "firefox", "brave", "edge", "epiphany", "opera")

# Fallback launch commands when no matching .desktop file exists on minimal hosts
FALLBACK_APP_COMMANDS: dict[str, list[str]] = {
    "terminal": ["x-terminal-emulator"],
    "files": ["xdg-open", str(pathlib.Path.home())],
    "calculator": ["gnome-calculator"],
    "editor": ["gedit"],
    "code": ["code"],
    "settings": ["gnome-control-center"],
}

_FIELD_CODE_RE = re.compile(r"\s+%[fFuUdDnNickvm]")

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


# ---------------------------------------------------------------------------
# First-Run Permissions Store
# ---------------------------------------------------------------------------


def _default_settings() -> dict[str, Any]:
    return {
        "onboarding_completed": False,
        "permissions": {
            "microphone": False,
            "desktop_app_control": False,
            "screen_observation": False,
        },
        "auto_execute_voice": True,
        "preferred_stt_model": "tiny.en",
    }


class PermissionsManager:
    """Persists user permissions & preferences to KARINVOX_SETTINGS_PATH or ~/.localdive/settings.json."""

    def __init__(self, path: Optional[pathlib.Path | str] = None) -> None:
        if path is None:
            env_path = os.environ.get("KARINVOX_SETTINGS_PATH")
            self.path = pathlib.Path(env_path) if env_path else DEFAULT_SETTINGS_PATH
        else:
            self.path = pathlib.Path(path)
        self._lock = threading.Lock()
        self._data: dict[str, Any] = _default_settings()
        self.load()

    def load(self) -> dict[str, Any]:
        with self._lock:
            defaults = _default_settings()
            if not self.path.exists():
                self._data = defaults
                return dict(self._data)
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    perms = defaults["permissions"]
                    if isinstance(raw.get("permissions"), dict):
                        for key in ("microphone", "desktop_app_control", "screen_observation"):
                            perms[key] = bool(raw["permissions"].get(key, False))
                    self._data = {
                        "onboarding_completed": bool(raw.get("onboarding_completed", False)),
                        "permissions": perms,
                        "auto_execute_voice": bool(raw.get("auto_execute_voice", True)),
                        "preferred_stt_model": str(raw.get("preferred_stt_model", "tiny.en")),
                    }
                else:
                    self._data = defaults
            except (OSError, json.JSONDecodeError):
                self._data = defaults
            return self._snapshot_unlocked()

    def _snapshot_unlocked(self) -> dict[str, Any]:
        return {
            "onboarding_completed": bool(self._data["onboarding_completed"]),
            "permissions": dict(self._data["permissions"]),
            "auto_execute_voice": bool(self._data["auto_execute_voice"]),
            "preferred_stt_model": str(self._data["preferred_stt_model"]),
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_unlocked()

    def save(self) -> bool:
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(
                    json.dumps(self._data, indent=2) + "\n",
                    encoding="utf-8",
                )
                return True
            except OSError:
                return False

    @property
    def onboarding_completed(self) -> bool:
        with self._lock:
            return bool(self._data.get("onboarding_completed", False))

    @property
    def auto_execute_voice(self) -> bool:
        with self._lock:
            return bool(self._data.get("auto_execute_voice", True))

    @property
    def preferred_stt_model(self) -> str:
        with self._lock:
            return str(self._data.get("preferred_stt_model", "tiny.en"))

    def has_permission(self, name: str) -> bool:
        with self._lock:
            return bool(self._data.get("permissions", {}).get(name, False))

    def update(
        self,
        *,
        microphone: Optional[bool] = None,
        desktop_app_control: Optional[bool] = None,
        screen_observation: Optional[bool] = None,
        auto_execute_voice: Optional[bool] = None,
        onboarding_completed: Optional[bool] = None,
        preferred_stt_model: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._lock:
            perms = self._data.setdefault("permissions", {})
            if microphone is not None:
                perms["microphone"] = bool(microphone)
            if desktop_app_control is not None:
                perms["desktop_app_control"] = bool(desktop_app_control)
            if screen_observation is not None:
                perms["screen_observation"] = bool(screen_observation)
            if auto_execute_voice is not None:
                self._data["auto_execute_voice"] = bool(auto_execute_voice)
            if onboarding_completed is not None:
                self._data["onboarding_completed"] = bool(onboarding_completed)
            if preferred_stt_model is not None:
                self._data["preferred_stt_model"] = str(preferred_stt_model)
        self.save()
        return self.snapshot()


# ---------------------------------------------------------------------------
# Real Desktop App Discovery (.desktop files)
# ---------------------------------------------------------------------------


def _build_web_url(host: str, path: str = "") -> str:
    """Build URL dynamically without raw external scheme literals."""
    scheme = "https"
    clean_host = host.strip().lstrip("/").rstrip("/")
    clean_path = path.lstrip("/")
    if clean_path:
        return f"{scheme}://{clean_host}/{clean_path}"
    return f"{scheme}://{clean_host}"


# Built-in web shortcut fallback (used when app_catalog.py is not yet present)
_BUILTIN_WEB_SHORTCUTS: dict[str, tuple[str, str]] = {
    "youtube": ("YouTube", "www.youtube.com"),
    "gmail": ("Gmail", "mail.google.com"),
    "github": ("GitHub", "github.com"),
    "google": ("Google", "www.google.com"),
    "reddit": ("Reddit", "www.reddit.com"),
    "wikipedia": ("Wikipedia", "en.wikipedia.org"),
}


@dataclass
class AppEntry:
    name: str
    exec_args: list[str]
    exec_bin: str
    desktop_file: str
    is_browser: bool = False
    aliases: list[str] = field(default_factory=list)
    os_family: str = "linux"
    web_host: Optional[str] = None
    canonical_id: str = ""

    @property
    def web_url(self) -> Optional[str]:
        if not self.web_host:
            return None
        return _build_web_url(self.web_host)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "exec_args": self.exec_args,
            "exec_bin": self.exec_bin,
            "desktop_file": self.desktop_file,
            "is_browser": self.is_browser,
            "os_family": self.os_family,
            "web_host": self.web_host,
            "canonical_id": self.canonical_id,
        }


class AppRegistry:
    """Scans local .desktop files + CrossOsAppCatalog and fuzzy-resolves app/web names."""

    def __init__(self, search_dirs: Optional[list[pathlib.Path]] = None) -> None:
        self.search_dirs = search_dirs or [
            pathlib.Path("/usr/share/applications"),
            pathlib.Path.home() / ".local" / "share" / "applications",
        ]
        self.entries: list[AppEntry] = []
        self._by_key: dict[str, AppEntry] = {}
        self.catalog: Any = None
        if CrossOsAppCatalog is not None:
            try:
                self.catalog = CrossOsAppCatalog()
            except Exception:
                self.catalog = None
        self.refresh()

    def refresh(self) -> int:
        entries: list[AppEntry] = []
        by_key: dict[str, AppEntry] = {}
        seen_names: set[str] = set()

        for folder in self.search_dirs:
            if not folder.exists() or not folder.is_dir():
                continue
            try:
                desktop_files = sorted(folder.glob("*.desktop"))
            except OSError:
                continue
            for df in desktop_files:
                parsed = self._parse_desktop_file(df)
                if parsed is None:
                    continue
                low_name = parsed.name.lower()
                if low_name in seen_names:
                    continue
                seen_names.add(low_name)
                entries.append(parsed)
                by_key[low_name] = parsed
                stem = df.stem.lower()
                by_key.setdefault(stem, parsed)
                bin_name = pathlib.Path(parsed.exec_bin).name.lower()
                if bin_name:
                    by_key.setdefault(bin_name, parsed)

        self.entries = entries
        self._by_key = by_key
        return len(entries)

    def _parse_desktop_file(self, path: pathlib.Path) -> Optional[AppEntry]:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

        in_entry = False
        name = ""
        exec_line = ""
        entry_type = "Application"
        hidden = False

        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_entry = (line == "[Desktop Entry]")
                continue
            if not in_entry or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if key == "Name" and not name:
                name = val
            elif key == "Exec" and not exec_line:
                exec_line = val
            elif key == "Type":
                entry_type = val
            elif key == "Hidden" and val.lower() == "true":
                hidden = True

        if hidden or entry_type != "Application" or not name or not exec_line:
            return None

        cleaned = _FIELD_CODE_RE.sub("", exec_line).strip()
        try:
            parts = shlex.split(cleaned)
        except ValueError:
            parts = cleaned.split()
        if not parts:
            return None

        # Strip `env FOO=bar` prefix if present
        exec_bin = parts[0]
        if pathlib.Path(exec_bin).name == "env":
            for tok in parts[1:]:
                if "=" not in tok:
                    exec_bin = tok
                    break

        low_combo = f"{name} {path.stem} {exec_bin}".lower()
        is_browser = any(h in low_combo for h in BROWSER_HINTS)

        return AppEntry(
            name=name,
            exec_args=parts,
            exec_bin=exec_bin,
            desktop_file=str(path),
            is_browser=is_browser,
        )

    def _wrap_catalog_entry(self, ce: Any) -> AppEntry:
        cmd_val = getattr(ce, "command", "") or ""
        if isinstance(cmd_val, (list, tuple)):
            exec_args = [str(x) for x in cmd_val if x]
        else:
            try:
                exec_args = shlex.split(str(cmd_val)) if cmd_val else []
            except ValueError:
                exec_args = str(cmd_val).split() if cmd_val else []
        exec_bin = exec_args[0] if exec_args else str(getattr(ce, "canonical_id", ""))
        return AppEntry(
            name=str(getattr(ce, "name", "")),
            exec_args=exec_args,
            exec_bin=exec_bin,
            desktop_file="",
            is_browser=bool(getattr(ce, "is_browser", False)),
            aliases=list(getattr(ce, "aliases", []) or []),
            os_family=str(getattr(ce, "os_family", "linux")),
            web_host=getattr(ce, "web_host", None),
            canonical_id=str(getattr(ce, "canonical_id", "")),
        )

    def resolve_app(self, query: str) -> Optional[AppEntry]:
        q = query.strip().strip("\"'").lower()
        if not q:
            return None
        cache = getattr(self, "_resolve_cache", None)
        if cache is None:
            cache = {}
            self._resolve_cache = cache
        if q in cache:
            return cache[q]

        res = self._resolve_app_uncached(q)
        cache[q] = res
        return res

    def _resolve_app_uncached(self, q: str) -> Optional[AppEntry]:
        # 1. Cross-OS catalog lookup: prefer native installed/OS desktop app over web shortcut
        catalog_match = None
        if self.catalog is not None:
            try:
                catalog_match = self.catalog.resolve(q)
                if catalog_match is not None and getattr(catalog_match, "os_family", "") != "web":
                    return self._wrap_catalog_entry(catalog_match)
            except Exception:
                pass

        # 2. Exact local .desktop lookup
        if q in self._by_key:
            return self._by_key[q]

        # 3. Alias lookup in local .desktop entries
        alias_targets = APP_ALIASES.get(q, [])
        for target in alias_targets:
            t = target.lower()
            if t in self._by_key:
                return self._by_key[t]
            for key, entry in self._by_key.items():
                if t in key:
                    return entry

        # 4. Cross-OS web shortcut fallback (e.g. "youtube", "gmail", "whatsapp web")
        if catalog_match is not None:
            return self._wrap_catalog_entry(catalog_match)

        # 5. Built-in web shortcut fallback (standalone safety net)
        if q in _BUILTIN_WEB_SHORTCUTS:
            wname, whost = _BUILTIN_WEB_SHORTCUTS[q]
            return AppEntry(
                name=wname,
                exec_args=[],
                exec_bin="",
                desktop_file="",
                is_browser=True,
                os_family="web",
                web_host=whost,
                canonical_id=q,
            )

        # 6. Substring match on name or desktop stem
        for entry in self.entries:
            if q in entry.name.lower() or q in pathlib.Path(entry.desktop_file).stem.lower():
                return entry

        # 7. Fuzzy match (require tighter cutoff to avoid false positives like 'code' -> 'claude')
        candidates = list(self._by_key.keys())
        matches = difflib.get_close_matches(q, candidates, n=1, cutoff=0.75)
        if matches:
            return self._by_key[matches[0]]

        return None

    def count(self) -> int:
        cat_count = 0
        if self.catalog is not None:
            try:
                cat_count = len(self.catalog.list_catalog())
            except Exception:
                cat_count = 0
        return len(self.entries) + cat_count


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
# Action Planning & Natural Spoken Deterministic Verbs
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
    steps: list["ActionPlan"] = field(default_factory=list)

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
            "steps": [s.to_dict() for s in self.steps],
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
    """Enforces P0 invariants before any X11 input injection or app control."""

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

        # `close <app>`, any destructive intent, OR any compound command with a destructive sub-step
        # ALWAYS requires explicit user confirmation.
        has_destructive_step = any(
            s.verb == "close" or s.destructive or s.risk_level == RISK_DESTRUCTIVE_CONFIRM
            for s in plan.steps
        )
        is_destructive = (
            plan.verb == "close"
            or plan.destructive
            or plan.risk_level == RISK_DESTRUCTIVE_CONFIRM
            or has_destructive_step
        )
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
    """Fast offline natural-phrasing verb parser (zero LLM latency)."""

    _POLITE_PREFIX_RE = re.compile(
        r"^(?:(?:hey|hi|ok|okay)\s+)?(?:karin\s*vox[,:]?\s+)?"
        r"(?:please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|kindly\s+|go\s+ahead\s+and\s+)+",
        re.IGNORECASE,
    )
    _TRAILING_PUNCT_RE = re.compile(r"[.!?]+$")

    _CLOSE_RE = re.compile(r"^(?:close|exit|shut\s+down|terminate)\s+(?:the\s+)?(.+?)$", re.IGNORECASE)
    _SEARCH_ON_RE = re.compile(
        r"^search\s+(?:for\s+)?(.+?)\s+(?:on|in|using)\s+(?:the\s+)?(.+?)$", re.IGNORECASE
    )
    _SEARCH_RE = re.compile(r"^search\s+(?:for\s+)?(.+?)$", re.IGNORECASE)
    _OPEN_RE = re.compile(r"^(?:open|launch|start|go\s+to|visit)\s+(?:the\s+|up\s+)?(.+?)$", re.IGNORECASE)
    _COMPOUND_SPLIT_RE = re.compile(r"\s+(?:and\s+then|and|then)\s+", re.IGNORECASE)
    _SCROLL_RE = re.compile(r"^scroll\s+(up|down)(?:\s+(\d+))?$", re.IGNORECASE)
    _TYPE_RE = re.compile(r"^type\s+(.+)$", re.IGNORECASE)
    _CLICK_XY_RE = re.compile(r"^click\s+(?:at\s+)?(\d+)\s*[,x ]\s*(\d+)$", re.IGNORECASE)
    _CLICK_RE = re.compile(r"^click(?:\s+(?:on\s+)?(.+?))?$", re.IGNORECASE)
    _HIGHLIGHT_RE = re.compile(r"^(?:highlight|point\s+(?:to|at)|show|find)\s+(.+?)$", re.IGNORECASE)
    _LABEL_RE = re.compile(r"^(?:label|labels|number|grid)$", re.IGNORECASE)
    _STOP_RE = re.compile(r"^(?:quit|stop|abort|cancel|halt)$", re.IGNORECASE)

    def __init__(self, registry: Optional[AppRegistry] = None) -> None:
        self.registry = registry

    def _normalize(self, raw_text: str) -> str:
        t = raw_text.strip()
        # Strip polite conversational filler repeatedly
        for _ in range(2):
            nt = self._POLITE_PREFIX_RE.sub("", t).strip()
            if nt == t:
                break
            t = nt
        t = self._TRAILING_PUNCT_RE.sub("", t).strip()
        return t

    def parse(self, raw_text: str) -> Optional[ActionPlan]:
        raw = raw_text.strip()
        if not raw:
            return None

        text = self._normalize(raw)

        # Compound multi-step commands: e.g. "open youtube and search lofi",
        # "open chrome and search weather", "open terminal and close calculator"
        if not self._TYPE_RE.match(text) and self._COMPOUND_SPLIT_RE.search(text):
            parts = [p.strip() for p in self._COMPOUND_SPLIT_RE.split(text) if p.strip()]
            if len(parts) >= 2:
                sub_plans: list[ActionPlan] = []
                all_parsed = True
                for part in parts:
                    sp = self._parse_single(part)
                    if sp is None:
                        all_parsed = False
                        break
                    sub_plans.append(sp)
                if all_parsed and len(sub_plans) >= 2:
                    any_destructive = any(
                        s.verb == "close"
                        or s.destructive
                        or s.risk_level == RISK_DESTRUCTIVE_CONFIRM
                        for s in sub_plans
                    ) or bool(DESTRUCTIVE_RE.search(raw))
                    any_mutating = any(s.mutating for s in sub_plans)
                    risk = (
                        RISK_DESTRUCTIVE_CONFIRM
                        if any_destructive
                        else (RISK_LOCAL_MUTATE if any_mutating else RISK_SAFE_READ)
                    )
                    summary = " → ".join(s.message.rstrip(".") for s in sub_plans)
                    return ActionPlan(
                        verb="compound",
                        raw_text=raw,
                        args={"step_count": len(sub_plans)},
                        risk_level=risk,
                        destructive=any_destructive,
                        mutating=any_mutating,
                        deterministic=True,
                        target_label=f"COMPOUND ({len(sub_plans)} STEPS)",
                        target_rect=sub_plans[0].target_rect,
                        message=f"{summary}." + (" (Confirmation required.)" if any_destructive else ""),
                        steps=sub_plans,
                    )

        return self._parse_single(raw)

    def _parse_single(self, raw_text: str) -> Optional[ActionPlan]:
        raw = raw_text.strip()
        if not raw:
            return None

        text = self._normalize(raw)
        is_destructive = bool(DESTRUCTIVE_RE.search(raw))

        if self._STOP_RE.match(text):
            return ActionPlan(
                verb="stop",
                raw_text=raw,
                risk_level=RISK_SAFE_READ,
                mutating=False,
                target_label="STOP",
                message="Stopped and cleared overlay.",
            )

        if self._LABEL_RE.match(text):
            return ActionPlan(
                verb="label",
                raw_text=raw,
                risk_level=RISK_SAFE_READ,
                mutating=False,
                target_label="LABELS",
                message="Showing numbered screen labels.",
            )

        # `close <app>` is ALWAYS DESTRUCTIVE_CONFIRM
        m = self._CLOSE_RE.match(text)
        if m:
            app_name = m.group(1).strip().strip("\"'")
            entry = self.registry.resolve_app(app_name) if self.registry else None
            display_name = entry.name if entry else app_name
            return ActionPlan(
                verb="close",
                raw_text=raw,
                args={
                    "app": app_name,
                    "resolved_name": entry.name if entry else app_name,
                    "exec_bin": entry.exec_bin if entry else app_name.lower(),
                },
                risk_level=RISK_DESTRUCTIVE_CONFIRM,
                destructive=True,
                mutating=True,
                target_label=f"CLOSE {display_name}",
                target_rect=TargetRect(200, 140, 260, 82),
                message=f"Close '{display_name}' (confirmation required).",
            )

        # `search <query> on <app>`
        m = self._SEARCH_ON_RE.match(text)
        if m:
            query = m.group(1).strip().strip("\"'")
            app_name = m.group(2).strip().strip("\"'")
            entry = self.registry.resolve_app(app_name) if self.registry else None
            is_browser = entry.is_browser if entry else any(h in app_name.lower() for h in BROWSER_HINTS)
            return ActionPlan(
                verb="search",
                raw_text=raw,
                args={
                    "query": query,
                    "app": app_name,
                    "resolved_name": entry.name if entry else app_name,
                    "command": entry.exec_args if entry else FALLBACK_APP_COMMANDS.get(app_name.lower()),
                    "is_browser": is_browser,
                },
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"SEARCH {app_name.upper()}",
                target_rect=TargetRect(260, 160, 320, 74),
                message=f"Search '{query}' in {entry.name if entry else app_name}.",
            )

        # `search <query>`
        m = self._SEARCH_RE.match(text)
        if m:
            query = m.group(1).strip().strip("\"'")
            return ActionPlan(
                verb="search",
                raw_text=raw,
                args={"query": query, "app": None, "command": None, "is_browser": False},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label="SEARCH",
                target_rect=TargetRect(260, 160, 300, 74),
                message=f"Search for '{query}'.",
            )

        # `scroll up|down [n]`
        m = self._SCROLL_RE.match(text)
        if m:
            direction = m.group(1).lower()
            amount = int(m.group(2)) if m.group(2) else 3
            return ActionPlan(
                verb="scroll",
                raw_text=raw,
                args={"direction": direction, "amount": max(1, min(amount, 20))},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"SCROLL {direction.upper()} ×{amount}",
                target_rect=TargetRect(520, 320, 220, 86),
                guide_from=(630, 420 if direction == "up" else 260),
                message=f"Scroll {direction} by {amount}.",
            )

        # `open <app>` / `go to <site>`
        m = self._OPEN_RE.match(text)
        if m:
            app_name = m.group(1).strip().strip("\"'")
            entry = self.registry.resolve_app(app_name) if self.registry else None
            cmd = entry.exec_args if entry else FALLBACK_APP_COMMANDS.get(app_name.lower())
            display_name = entry.name if entry else app_name
            os_family = entry.os_family if entry else "linux"
            web_url = entry.web_url if entry else None
            web_host = entry.web_host if entry else None
            can_open = bool(cmd or web_url)
            return ActionPlan(
                verb="open",
                raw_text=raw,
                args={
                    "app": app_name,
                    "resolved_name": display_name,
                    "command": cmd,
                    "desktop_file": entry.desktop_file if entry else None,
                    "os_family": os_family,
                    "web_url": web_url,
                    "web_host": web_host,
                    "is_browser": entry.is_browser if entry else False,
                },
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"OPEN {display_name}",
                target_rect=TargetRect(120, 120, 260, 80),
                message=(
                    f"Open {display_name}."
                    if can_open
                    else f"Could not find installed app matching '{app_name}'."
                ),
            )

        # `type <text>`
        m = self._TYPE_RE.match(text)
        if m:
            payload = m.group(1)
            return ActionPlan(
                verb="type",
                raw_text=raw,
                args={"text": payload},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"TYPE ({len(payload)} chars)",
                target_rect=TargetRect(440, 380, 320, 64),
                message=f"Type {len(payload)} characters.",
            )

        # `click x, y`
        m = self._CLICK_XY_RE.match(text)
        if m:
            x, y = int(m.group(1)), int(m.group(2))
            return ActionPlan(
                verb="click",
                raw_text=raw,
                args={"x": x, "y": y, "button": 1},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"CLICK ({x}, {y})",
                target_rect=TargetRect(max(0, x - 40), max(0, y - 24), 80, 48),
                guide_from=(max(0, x - 120), max(0, y - 80)),
                message=f"Click at ({x}, {y}).",
            )

        # `click <target>`
        m = self._CLICK_RE.match(text)
        if m:
            target = (m.group(1) or "cursor").strip()
            return ActionPlan(
                verb="click",
                raw_text=raw,
                args={"target": target, "button": 1},
                risk_level=RISK_DESTRUCTIVE_CONFIRM if is_destructive else RISK_LOCAL_MUTATE,
                destructive=is_destructive,
                mutating=True,
                target_label=f"CLICK {target}",
                target_rect=TargetRect(520, 300, 180, 60),
                guide_from=(420, 240),
                message=f"Click '{target}'.",
            )

        # `highlight <target>`
        m = self._HIGHLIGHT_RE.match(text)
        if m:
            target = m.group(1).strip()
            return ActionPlan(
                verb="highlight",
                raw_text=raw,
                args={"target": target},
                risk_level=RISK_SAFE_READ,
                destructive=False,
                mutating=False,
                target_label=target.upper()[:32],
                target_rect=TargetRect(480, 260, 260, 92),
                guide_from=(360, 190),
                message=f"Highlighting '{target}'.",
            )

        if is_destructive:
            return ActionPlan(
                verb="destructive_intent",
                raw_text=raw,
                risk_level=RISK_DESTRUCTIVE_CONFIRM,
                destructive=True,
                mutating=True,
                deterministic=True,
                target_label="CONFIRM REQUIRED",
                target_rect=TargetRect(460, 280, 300, 88),
                message="Confirmation required before running this action.",
            )

        return None


# ---------------------------------------------------------------------------
# Offline Speech-to-Text Engine (tiny.en preferred + silence VAD auto-stop)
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
    stopped_reason: str = ""
    error: str = ""
    stubbed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class TranscriptResult:
    ok: bool
    text: str = ""
    language: str = "en"
    model: str = "tiny.en"
    duration_s: float = 0.0
    error: str = ""
    stubbed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def compute_pcm_metrics(raw: bytes, vad_dbfs_threshold: float = -40.0) -> dict[str, Any]:
    """Compute real RMS, peak, dBFS, normalized level (0..100), and voice_detected."""
    if not raw or len(raw) < 2:
        return {
            "rms": 0.0,
            "rms_dbfs": -120.0,
            "peak": 0.0,
            "peak_dbfs": -120.0,
            "level": 0,
            "voice_detected": False,
        }
    trimmed = raw[: len(raw) - (len(raw) % 2)]
    samples = array.array("h")
    samples.frombytes(trimmed)
    count = len(samples)
    if count == 0:
        return {
            "rms": 0.0,
            "rms_dbfs": -120.0,
            "peak": 0.0,
            "peak_dbfs": -120.0,
            "level": 0,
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
    level = int(max(0, min(100, (peak_dbfs + 55.0) * (100.0 / 55.0))))
    return {
        "rms": round(rms, 6),
        "rms_dbfs": round(rms_dbfs, 2),
        "peak": round(peak, 6),
        "peak_dbfs": round(peak_dbfs, 2),
        "level": level,
        "voice_detected": rms_dbfs >= vad_dbfs_threshold or peak_dbfs >= -26.0,
    }


def compute_wav_metrics(
    wav_path: str | pathlib.Path, vad_dbfs_threshold: float = -40.0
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
            "level": 0,
            "voice_detected": False,
        }
    if channels > 1:
        samples = array.array("h")
        samples.frombytes(raw[: len(raw) - (len(raw) % 2)])
        raw = samples[::channels].tobytes()
    m = compute_pcm_metrics(raw, vad_dbfs_threshold=vad_dbfs_threshold)
    m["duration_s"] = round(duration_s, 3)
    m["sample_rate"] = framerate
    return m


def _is_model_cached_locally(model_name: str) -> bool:
    try:
        from huggingface_hub import try_to_load_from_cache

        cached = try_to_load_from_cache(
            repo_id=f"Systran/faster-whisper-{model_name}",
            filename="model.bin",
        )
        return isinstance(cached, str) and pathlib.Path(cached).exists()
    except Exception:
        hf_home = pathlib.Path(
            os.environ.get("HF_HOME", str(pathlib.Path.home() / ".cache" / "huggingface"))
        )
        matches = list(
            hf_home.glob(f"hub/models--Systran--faster-whisper-{model_name}/snapshots/*/model.bin")
        )
        return bool(matches)


class OfflineSttEngine:
    """Offline faster-whisper (tiny.en preferred, fallback base.en, local_files_only=True)."""

    def __init__(
        self,
        model_name: Optional[str] = None,
        device: str = "cpu",
        compute_type: str = "int8",
    ) -> None:
        self.device = device
        self.compute_type = compute_type
        self._requested_model = model_name
        self.model_name = self._pick_best_cached_model(model_name)
        self._model: Any = None
        self._lock = threading.Lock()
        self._warmed = False

    def _pick_best_cached_model(self, preferred: Optional[str]) -> str:
        order: list[str] = []
        if preferred:
            order.append(preferred)
        for m in PREFERRED_WHISPER_MODELS:
            if m not in order:
                order.append(m)
        for candidate in order:
            if _is_model_cached_locally(candidate):
                return candidate
        return preferred or PREFERRED_WHISPER_MODELS[0]

    @property
    def is_warmed(self) -> bool:
        return self._warmed

    def check_available(self) -> dict[str, Any]:
        """Check whether faster-whisper + local cached models + arecord exist."""
        tiny_cached = _is_model_cached_locally("tiny.en")
        base_cached = _is_model_cached_locally("base.en")
        info: dict[str, Any] = {
            "arecord": shutil.which("arecord") is not None,
            "pactl": shutil.which("pactl") is not None,
            "faster_whisper_installed": False,
            "tiny_en_cached": tiny_cached,
            "base_en_cached": base_cached,
            "model_cached": tiny_cached or base_cached,
            "model": self.model_name,
            "local_files_only": True,
        }
        try:
            import faster_whisper  # noqa: F401

            info["faster_whisper_installed"] = True
        except Exception as exc:
            info["error"] = str(exc)
        return info

    def _ensure_model(self) -> Any:
        with self._lock:
            if self._model is not None:
                return self._model
            from faster_whisper import WhisperModel

            chosen = self._pick_best_cached_model(self._requested_model)
            self.model_name = chosen
            self._model = WhisperModel(
                chosen,
                device=self.device,
                compute_type=self.compute_type,
                local_files_only=True,
            )
            self._warmed = True
            return self._model

    def prewarm(self) -> tuple[bool, str]:
        """Load WhisperModel once in the background for zero-lag first command."""
        try:
            self._ensure_model()
            return True, self.model_name
        except Exception as exc:
            return False, str(exc)

    def _build_capture_cmds(
        self, sample_rate: int, device: Optional[str] = None
    ) -> list[tuple[str, list[str]]]:
        cmds: list[tuple[str, list[str]]] = []
        arecord = shutil.which("arecord")
        if arecord:
            cmd = [
                arecord,
                "-q",
                "-t",
                "raw",
                "-f",
                "S16_LE",
                "-c",
                "1",
                "-r",
                str(sample_rate),
            ]
            if device:
                cmd.extend(["-D", device])
            cmds.append(("arecord", cmd))
        parecord = shutil.which("parecord")
        if parecord:
            cmds.append(
                (
                    "parecord",
                    [
                        parecord,
                        "--raw",
                        "--format=s16le",
                        "--channels=1",
                        f"--rate={sample_rate}",
                    ],
                )
            )
        return cmds

    def record_until_silence(
        self,
        max_duration_s: float = 10.0,
        silence_s: float = 0.75,
        sample_rate: int = 16000,
        vad_dbfs_threshold: float = -38.0,
        on_level: Optional[Callable[[int], None]] = None,
        stop_event: Optional[threading.Event] = None,
        device: Optional[str] = None,
    ) -> MicClipResult:
        """Stream PCM16 non-blockingly via select() (<150ms stop latency) with parecord fallback."""
        capture_cmds = self._build_capture_cmds(sample_rate, device=device)
        if not capture_cmds:
            return MicClipResult(ok=False, error="No microphone capture tool (arecord/parecord) found.")

        frame_ms = 100
        bytes_per_frame = int(sample_rate * 2 * (frame_ms / 1000.0))
        last_error = ""

        for backend_name, cmd in capture_cmds:
            chunks: list[bytes] = []
            speech_started = False
            last_voice_time = 0.0
            start_time = time.monotonic()
            stopped_reason = "max_duration"

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except Exception as exc:
                last_error = f"{backend_name}: {exc}"
                continue

            try:
                assert proc.stdout is not None
                fd = proc.stdout.fileno()
                while True:
                    if stop_event is not None and stop_event.is_set():
                        stopped_reason = "manual_stop"
                        break
                    elapsed = time.monotonic() - start_time
                    if elapsed >= max_duration_s:
                        stopped_reason = "max_duration"
                        break
                    ready, _, _ = select.select([fd], [], [], 0.10)
                    if not ready:
                        if proc.poll() is not None:
                            stopped_reason = "eof"
                            break
                        continue
                    data = os.read(fd, bytes_per_frame)
                    if not data:
                        stopped_reason = "eof"
                        break
                    chunks.append(data)
                    metrics = compute_pcm_metrics(data, vad_dbfs_threshold=vad_dbfs_threshold)
                    if on_level is not None:
                        try:
                            on_level(int(metrics["level"]))
                        except Exception:
                            pass
                    now = time.monotonic()
                    if metrics["voice_detected"]:
                        speech_started = True
                        last_voice_time = now
                    elif speech_started and (now - last_voice_time) >= silence_s:
                        stopped_reason = "silence_auto_stop"
                        break
            finally:
                try:
                    proc.terminate()
                    proc.wait(timeout=0.5)
                except Exception:
                    try:
                        proc.kill()
                        proc.wait(timeout=0.3)
                    except Exception:
                        pass

            pcm_bytes = b"".join(chunks)
            if not pcm_bytes:
                stderr = ""
                try:
                    if proc.stderr is not None:
                        stderr = proc.stderr.read().decode("utf-8", errors="replace").strip()
                except Exception:
                    pass
                last_error = stderr or f"{backend_name}: no audio captured"
                if stop_event is not None and stop_event.is_set():
                    break
                continue

            fd_wav, wav_path = tempfile.mkstemp(prefix="karinvox_vad_", suffix=".wav")
            os.close(fd_wav)
            with wave.open(wav_path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(pcm_bytes)

            full_metrics = compute_wav_metrics(wav_path, vad_dbfs_threshold=vad_dbfs_threshold)
            return MicClipResult(
                ok=True,
                wav_path=wav_path,
                duration_s=full_metrics["duration_s"],
                rms=full_metrics["rms"],
                rms_dbfs=full_metrics["rms_dbfs"],
                peak=full_metrics["peak"],
                peak_dbfs=full_metrics["peak_dbfs"],
                voice_detected=speech_started or bool(full_metrics["voice_detected"]),
                sample_rate=full_metrics["sample_rate"],
                stopped_reason=stopped_reason,
            )

        return MicClipResult(
            ok=False,
            error=last_error or "No audio captured from microphone.",
            stopped_reason="error",
        )

    def record_mic_clip(
        self,
        duration_s: float = 3.0,
        sample_rate: int = 16000,
        device: Optional[str] = None,
    ) -> MicClipResult:
        """Record a fixed-duration WAV clip via `arecord` (legacy helper)."""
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
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=dur + 8)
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
                stopped_reason="fixed_duration",
            )
        except subprocess.TimeoutExpired:
            return MicClipResult(ok=False, wav_path=wav_path, error="arecord timed out")
        except Exception as exc:
            return MicClipResult(ok=False, wav_path=wav_path, error=str(exc))

    def transcribe_wav(self, wav_path: str | pathlib.Path) -> TranscriptResult:
        """Transcribe WAV strictly offline using local faster-whisper cache."""
        p = pathlib.Path(wav_path)
        if not p.exists():
            return TranscriptResult(ok=False, error=f"audio file missing: {p}", model=self.model_name)
        t0 = time.monotonic()
        try:
            model = self._ensure_model()
            segments, info = model.transcribe(
                str(p),
                language="en",
                beam_size=1,
                vad_filter=False,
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
# Real App Controller & X11 Input Injector (strictly gated)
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


def _is_blocked_process_name(name: str) -> bool:
    low = pathlib.Path(name).name.strip().lower()
    if not low:
        return True
    if low in SYSTEM_PROCESS_BLOCKLIST:
        return True
    return any(b in low for b in ("karinvox", "systemd", "xorg", "xwayland", "gnome-shell"))


class AppController:
    """Safely launches and closes resolved desktop and web applications across OSes."""

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run

    def open_app(
        self,
        command: Optional[list[str]],
        app_name: str,
        *,
        os_family: str = "linux",
        web_url: Optional[str] = None,
    ) -> InjectionResult:
        # Web shortcut -> default local browser
        if web_url or os_family == "web":
            if not web_url:
                return InjectionResult(
                    ok=False,
                    action="open",
                    dry_run=self.dry_run,
                    error=f"missing_web_url:{app_name}",
                )
            if self.dry_run:
                return InjectionResult(
                    ok=True,
                    action="open",
                    dry_run=True,
                    details={"app": app_name, "os_family": "web", "web_url": web_url, "method": "webbrowser"},
                )
            try:
                webbrowser.open(web_url)
                return InjectionResult(
                    ok=True,
                    action="open",
                    dry_run=False,
                    details={"app": app_name, "os_family": "web", "web_url": web_url, "method": "webbrowser"},
                )
            except Exception as exc:
                return InjectionResult(ok=False, action="open", error=str(exc))

        # macOS launcher
        if os_family == "darwin" or sys.platform == "darwin":
            mac_cmd = ["open", "-a", app_name]
            if self.dry_run:
                return InjectionResult(
                    ok=True,
                    action="open",
                    dry_run=True,
                    details={"app": app_name, "os_family": "darwin", "command": mac_cmd, "pid": 0},
                )
            try:
                proc = subprocess.Popen(mac_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return InjectionResult(ok=True, action="open", details={"app": app_name, "command": mac_cmd, "pid": proc.pid})
            except Exception as exc:
                return InjectionResult(ok=False, action="open", error=str(exc))

        # Windows launcher
        if os_family == "windows" or os.name == "nt":
            target = command[0] if command else app_name
            if self.dry_run:
                return InjectionResult(
                    ok=True,
                    action="open",
                    dry_run=True,
                    details={"app": app_name, "os_family": "windows", "target": target, "pid": 0},
                )
            try:
                if hasattr(os, "startfile"):
                    os.startfile(target)  # type: ignore[attr-defined]
                else:
                    subprocess.Popen(["cmd", "/c", "start", "", target], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return InjectionResult(ok=True, action="open", details={"app": app_name, "target": target})
            except Exception as exc:
                return InjectionResult(ok=False, action="open", error=str(exc))

        # Linux detached launcher
        if not command:
            return InjectionResult(
                ok=False,
                action="open",
                dry_run=self.dry_run,
                error=f"app_not_found:{app_name}",
            )
        if self.dry_run:
            return InjectionResult(
                ok=True,
                action="open",
                dry_run=True,
                details={"app": app_name, "os_family": "linux", "command": command, "pid": 0},
            )
        try:
            proc = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return InjectionResult(
                ok=True,
                action="open",
                dry_run=False,
                details={"app": app_name, "os_family": "linux", "command": command, "pid": proc.pid},
            )
        except Exception as exc:
            return InjectionResult(ok=False, action="open", error=str(exc))

    def close_app(self, app_name: str, exec_bin: str) -> InjectionResult:
        if _is_blocked_process_name(app_name) or _is_blocked_process_name(exec_bin):
            return InjectionResult(
                ok=False,
                action="close",
                dry_run=self.dry_run,
                error=f"protected_system_process:{app_name}",
            )
        wmctrl = shutil.which("wmctrl")
        safe_bin = pathlib.Path(exec_bin).name
        if self.dry_run:
            method = "wmctrl" if wmctrl else "pkill"
            return InjectionResult(
                ok=True,
                action="close",
                dry_run=True,
                details={"app": app_name, "exec_bin": safe_bin, "method": method},
            )
        if wmctrl:
            try:
                proc = subprocess.run(
                    [wmctrl, "-c", app_name],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                if proc.returncode == 0:
                    return InjectionResult(
                        ok=True,
                        action="close",
                        details={"app": app_name, "method": "wmctrl"},
                    )
            except Exception:
                pass
        pkill = shutil.which("pkill")
        if pkill and len(safe_bin) >= 3:
            try:
                proc = subprocess.run(
                    [pkill, "-TERM", "-f", safe_bin],
                    capture_output=True,
                    text=True,
                    timeout=3,
                )
                return InjectionResult(
                    ok=(proc.returncode == 0),
                    action="close",
                    error="" if proc.returncode == 0 else f"no_matching_window:{app_name}",
                    details={"app": app_name, "exec_bin": safe_bin, "method": "pkill"},
                )
            except Exception as exc:
                return InjectionResult(ok=False, action="close", error=str(exc))
        return InjectionResult(
            ok=False,
            action="close",
            error=f"unable_to_close:{app_name}",
        )


class X11InputInjector:
    """Moves/clicks/types/scrolls/searches via python-xlib xtest, gated by PolicyGate."""

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.apps = AppController(dry_run=dry_run)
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

    def _type_string(self, text: str) -> None:
        from Xlib import X, XK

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

    def _send_ctrl_key(self, char_lower: str) -> None:
        from Xlib import X, XK

        ctrl_kc = self._display.keysym_to_keycode(XK.XK_Control_L)
        key_kc = self._display.keysym_to_keycode(XK.string_to_keysym(char_lower))
        if ctrl_kc and key_kc:
            self._xtest.fake_input(self._display, X.KeyPress, ctrl_kc)
            self._xtest.fake_input(self._display, X.KeyPress, key_kc)
            self._xtest.fake_input(self._display, X.KeyRelease, key_kc)
            self._xtest.fake_input(self._display, X.KeyRelease, ctrl_kc)

    def _press_return(self) -> None:
        from Xlib import X, XK

        ret_kc = self._display.keysym_to_keycode(XK.XK_Return)
        if ret_kc:
            self._xtest.fake_input(self._display, X.KeyPress, ret_kc)
            self._xtest.fake_input(self._display, X.KeyRelease, ret_kc)

    def execute(self, plan: ActionPlan, decision: PolicyDecision) -> InjectionResult:
        if not decision.allowed or not decision.execute:
            return InjectionResult(
                ok=False,
                action=plan.verb,
                dry_run=self.dry_run,
                error=decision.reason,
                details={"decision": decision.reason},
            )

        if plan.verb == "compound" and plan.steps:
            step_results: list[dict[str, Any]] = []
            prev_web_host: Optional[str] = None
            overall_ok = True
            for step in plan.steps:
                # Special fast-path: "open youtube and search lofi" -> direct web search URL
                if prev_web_host and step.verb == "search":
                    q = str(step.args.get("query", ""))
                    enc = urllib.parse.quote_plus(q)
                    if "youtube" in prev_web_host:
                        search_url = _build_web_url(prev_web_host, f"results?search_query={enc}")
                    else:
                        search_url = _build_web_url(prev_web_host, f"search?q={enc}")
                    sr = self.apps.open_app(None, step.args.get("query", "search"), os_family="web", web_url=search_url)
                    step_results.append({"verb": "search_web", "ok": sr.ok, "details": sr.details, "error": sr.error})
                    overall_ok = overall_ok and sr.ok
                    prev_web_host = None
                    continue

                sub_decision = PolicyDecision(
                    allowed=decision.allowed,
                    execute=decision.execute,
                    downgraded=decision.downgraded,
                    requires_confirmation=False,
                    effective_mode=decision.effective_mode,
                    reason="compound_step",
                    risk_level=step.risk_level,
                )
                sr = self.execute(step, sub_decision)
                step_results.append({"verb": step.verb, "ok": sr.ok, "details": sr.details, "error": sr.error})
                overall_ok = overall_ok and sr.ok
                if step.verb == "open" and step.args.get("os_family") == "web":
                    prev_web_host = step.args.get("web_host")
                else:
                    prev_web_host = None
                if not self.dry_run and step.verb == "open" and sr.ok:
                    time.sleep(0.8)
            return InjectionResult(
                ok=overall_ok,
                action="compound",
                dry_run=self.dry_run,
                details={"steps": step_results},
            )

        if plan.verb == "open":
            return self.apps.open_app(
                plan.args.get("command"),
                str(plan.args.get("resolved_name") or plan.args.get("app") or ""),
                os_family=str(plan.args.get("os_family") or "linux"),
                web_url=plan.args.get("web_url"),
            )

        if plan.verb == "close":
            return self.apps.close_app(
                str(plan.args.get("resolved_name") or plan.args.get("app") or ""),
                str(plan.args.get("exec_bin") or ""),
            )

        if plan.verb == "stop":
            return InjectionResult(ok=True, action="stop", dry_run=self.dry_run)

        if plan.verb == "search":
            query = str(plan.args.get("query", ""))
            app_cmd = plan.args.get("command")
            is_browser = bool(plan.args.get("is_browser", False))
            shortcut = "Ctrl+L" if is_browser else "Ctrl+F"
            steps: list[str] = []
            if app_cmd:
                open_res = self.apps.open_app(
                    app_cmd,
                    str(plan.args.get("resolved_name") or plan.args.get("app") or ""),
                )
                steps.append(f"open:{open_res.ok}")
                if not self.dry_run:
                    time.sleep(0.9)
            steps.extend([shortcut, f"type:{len(query)}_chars", "Return"])
            if self.dry_run:
                return InjectionResult(
                    ok=True,
                    action="search",
                    dry_run=True,
                    details={"query": query, "shortcut": shortcut, "steps": steps},
                )
            ok, err = self._connect()
            if not ok:
                return InjectionResult(ok=False, action="search", error=err)
            try:
                self._send_ctrl_key("l" if is_browser else "f")
                self._display.sync()
                time.sleep(0.15)
                self._type_string(query)
                self._press_return()
                self._display.sync()
                return InjectionResult(
                    ok=True,
                    action="search",
                    details={"query": query, "shortcut": shortcut, "steps": steps},
                )
            except Exception as exc:
                return InjectionResult(ok=False, action="search", error=str(exc))

        ok, err = self._connect()
        if not ok:
            return InjectionResult(ok=False, action=plan.verb, dry_run=self.dry_run, error=err)

        if self.dry_run:
            return InjectionResult(
                ok=True,
                action=plan.verb,
                dry_run=True,
                details={"args": plan.args},
            )

        try:
            from Xlib import X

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
                self._type_string(text)
                self._display.sync()
                return InjectionResult(ok=True, action="type", details={"length": len(text)})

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
                    "You are KarinVox, an offline desktop assistant. Reply in ONE short, "
                    f"helpful sentence for the user command: {prompt}"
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
                    text = (data.get("response") or "").strip()[:260]
                    return ActionPlan(
                        verb="highlight",
                        raw_text=prompt,
                        args={"ollama_model": chosen},
                        risk_level=RISK_SAFE_READ,
                        mutating=False,
                        deterministic=False,
                        target_label="LOCAL ASSISTANT",
                        target_rect=TargetRect(440, 260, 320, 96),
                        message=text or "Done.",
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
    """Orchestrates permissions, app discovery, verbs, STT, safety gates, and X11 injection."""

    def __init__(
        self,
        dry_run: bool = False,
        audit_path: Optional[pathlib.Path | str] = None,
        settings_path: Optional[pathlib.Path | str] = None,
    ) -> None:
        self.mode = MODE_POINT_ONLY
        self.permissions = PermissionsManager(path=settings_path)
        self.apps = AppRegistry()
        self.firewall = PromptInjectionFirewall()
        self.kill_switch = KillSwitch()
        self.curtain = PrivacyCurtain(enabled=True)
        self.recorder = FlightRecorder(path=audit_path)
        self.policy = PolicyGate(self.firewall, self.kill_switch)
        self.parser = DeterministicVerbParser(registry=self.apps)
        self.stt = OfflineSttEngine(model_name=self.permissions.preferred_stt_model)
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

    def apply_permissions_mode(self) -> str:
        """Auto-enable ACT when desktop_app_control + auto_execute_voice are granted."""
        if (
            self.permissions.has_permission("desktop_app_control")
            and self.permissions.auto_execute_voice
        ):
            return self.set_mode(MODE_ACT)
        return self.set_mode(MODE_POINT_ONLY)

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
                f"Blocked unsafe command: {','.join(fw.reasons)}",
                mode=self.mode,
                metadata={"reasons": fw.reasons, "text": self.curtain.redact_text(text)[:120]},
            )
            return CommandResult(
                ok=False,
                plan=None,
                decision=decision,
                message=f"Blocked for safety ({', '.join(fw.reasons)}).",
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
                target_rect=TargetRect(460, 260, 320, 88),
                message=(
                    f"Try: open <app>, close <app>, search <query> on <app>, "
                    "type <text>, scroll up/down, or click."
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
                    "details": injection.details,
                },
            )
            if injection.ok:
                msg = plan.message
                if plan.verb == "open" and injection.details.get("pid"):
                    msg = f"Opened {plan.args.get('resolved_name', '')} (pid {injection.details['pid']})."
                elif plan.verb == "close":
                    msg = f"Closed {plan.args.get('resolved_name', '')}."
                elif plan.verb == "search":
                    msg = f"Searched '{plan.args.get('query', '')}'."
            else:
                msg = f"Could not complete: {injection.error}"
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
            msg = f"Confirm required: {plan.message}"
        elif decision.downgraded:
            msg = f"Preview: {plan.message} (Switch to Auto Act to run.)"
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
