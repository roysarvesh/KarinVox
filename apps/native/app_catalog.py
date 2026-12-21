"""Cross-OS Application Catalog and Discovery Engine for KarinVox v1.5.0.

Provides curated application catalogs for Linux/Ubuntu, Windows, macOS, and
web-app shortcuts (stored strictly as bare hostnames), combined with live
multi-source discovery and Whisper-resilient phonetic/fuzzy resolution.
"""

from __future__ import annotations

import difflib
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


_LEADING_ARTICLES = ("the", "my", "a", "an")
_DESKTOP_FIELD_CODE_RE = re.compile(r"%[fFuUdDnNickvm]")
_PUNCT_KEEP_APOSTROPHE_RE = re.compile(r"['\u2019\u2018`]")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

_BROWSER_KEYWORDS = (
    "chrome",
    "firefox",
    "brave",
    "edge",
    "chromium",
    "vivaldi",
    "opera",
    "safari",
    "arc browser",
    "tor browser",
    "librewolf",
    "waterfox",
    "epiphany",
    "falkon",
    "orion",
    "webbrowser",
    "web browser",
)

_BROWSER_EXCLUDES = (
    "settings",
    "remote desktop",
    "devtools",
    "update",
    "crash",
    "installer",
)

_OS_ALIASES = {
    "linux": "linux",
    "ubuntu": "linux",
    "debian": "linux",
    "fedora": "linux",
    "arch": "linux",
    "posix": "linux",
    "windows": "windows",
    "win": "windows",
    "win32": "windows",
    "win64": "windows",
    "nt": "windows",
    "macos": "macos",
    "mac": "macos",
    "darwin": "macos",
    "osx": "macos",
    "os x": "macos",
    "web": "web",
}


@dataclass(frozen=True)
class AppEntry:
    """Single launchable application or web-app shortcut entry."""

    name: str
    canonical_id: str
    os_family: str  # "linux" | "windows" | "macos" | "web"
    command: str
    aliases: tuple[str, ...]
    category: str
    is_browser: bool = False
    web_host: Optional[str] = None

    @property
    def web_url(self) -> Optional[str]:
        """Dynamically build full URL from bare hostname when explicitly requested."""
        if not self.web_host:
            return None
        scheme = "https"
        host = self.web_host.strip().lstrip("/")
        return f"{scheme}://{host}"


def _detect_os_family() -> str:
    plat = sys.platform.lower()
    if plat.startswith("win"):
        return "windows"
    if plat == "darwin":
        return "macos"
    sys_name = platform.system().lower()
    if "windows" in sys_name:
        return "windows"
    if "darwin" in sys_name or "mac" in sys_name:
        return "macos"
    return "linux"


def _normalize_os_family(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip().lower()
    return _OS_ALIASES.get(cleaned, cleaned)


def _normalize_text(text: str, strip_articles: bool = True) -> str:
    if not text:
        return ""
    s = text.strip().lower()
    s = _PUNCT_KEEP_APOSTROPHE_RE.sub("", s)
    s = _NON_ALNUM_RE.sub(" ", s)
    s = _MULTI_SPACE_RE.sub(" ", s).strip()
    if strip_articles and s:
        tokens = s.split()
        while len(tokens) > 1 and tokens[0] in _LEADING_ARTICLES:
            tokens.pop(0)
        if len(tokens) > 1 and tokens[-1] in ("application",):
            tokens.pop()
        s = " ".join(tokens)
    return s


def _compact_text(text: str) -> str:
    return _normalize_text(text).replace(" ", "")


def _slugify(text: str) -> str:
    s = _normalize_text(text, strip_articles=False)
    return s.replace(" ", "-") or "app"


def _extract_executable_token(command: str) -> Optional[str]:
    if not command:
        return None
    cmd = command.strip()
    if cmd.startswith(("ms-", "x-scheme-handler:")):
        return None
    try:
        parts = shlex.split(cmd, posix=True)
    except ValueError:
        parts = cmd.split()
    if not parts:
        return None
    # Skip leading env assignments or `env` wrapper
    idx = 0
    while idx < len(parts):
        tok = parts[idx]
        if tok == "env":
            idx += 1
            continue
        if "=" in tok and not tok.startswith(("/", ".")):
            idx += 1
            continue
        return tok
    return None


def _clean_desktop_exec(raw_exec: str) -> str:
    cleaned = _DESKTOP_FIELD_CODE_RE.sub("", raw_exec).strip()
    return _MULTI_SPACE_RE.sub(" ", cleaned)


def _infer_category(categories_raw: str, name: str, is_browser: bool) -> str:
    if is_browser:
        return "browser"
    cats = categories_raw.lower()
    lname = name.lower()
    if any(k in cats for k in ("development", "ide", "programming")) or any(
        k in lname for k in ("code", "pycharm", "intellij", "xcode", "studio")
    ):
        return "development"
    if "terminalemulator" in cats or "terminal" in lname:
        return "terminal"
    if "office" in cats or "wordprocessor" in cats or "spreadsheet" in cats:
        return "productivity"
    if any(k in cats for k in ("audio", "video", "multimedia", "music")):
        return "media"
    if "graphics" in cats or "photography" in cats:
        return "graphics"
    if "game" in cats:
        return "gaming"
    if any(k in cats for k in ("network", "chat", "email", "instantmessaging")):
        return "communication"
    if "security" in cats or "password" in lname:
        return "security"
    if "filemanager" in cats:
        return "system"
    if "settings" in cats or "system" in cats or "utility" in cats:
        return "utility"
    return "application"


def _looks_like_browser(name: str, categories_raw: str = "") -> bool:
    lname = name.lower()
    cats = categories_raw.lower()
    if any(ex in lname for ex in _BROWSER_EXCLUDES):
        return False
    if "webbrowser" in cats:
        return True
    return any(kw in lname for kw in _BROWSER_KEYWORDS)


def _dedupe_aliases(values: Iterable[str]) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for item in values:
        if not item:
            continue
        cleaned = item.strip().lower()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        out.append(cleaned)
    return tuple(out)


def _merge_app_entries(base: AppEntry, overlay: AppEntry) -> AppEntry:
    """Merge discovered entry command with curated metadata and aliases."""
    aliases = _dedupe_aliases(
        (
            *base.aliases,
            *overlay.aliases,
            base.name.lower(),
            overlay.name.lower(),
        )
    )
    return AppEntry(
        name=base.name,
        canonical_id=base.canonical_id,
        os_family=base.os_family,
        command=overlay.command or base.command,
        aliases=aliases,
        category=base.category if base.category != "application" else overlay.category,
        is_browser=base.is_browser or overlay.is_browser,
        web_host=base.web_host or overlay.web_host,
    )


def _build_linux_catalog() -> tuple[AppEntry, ...]:
    return (
        # Browsers
        AppEntry(
            name="Google Chrome",
            canonical_id="chrome",
            os_family="linux",
            command="google-chrome",
            aliases=(
                "chrome",
                "google chrome",
                "browser",
                "web browser",
                "internet browser",
                "g chrome",
                "krome",
            ),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Firefox",
            canonical_id="firefox",
            os_family="linux",
            command="firefox",
            aliases=("firefox", "fire fox", "mozilla", "mozilla firefox", "ff"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Brave",
            canonical_id="brave",
            os_family="linux",
            command="brave-browser",
            aliases=("brave", "brave browser"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Microsoft Edge",
            canonical_id="edge",
            os_family="linux",
            command="microsoft-edge",
            aliases=("edge", "microsoft edge", "ms edge", "msedge"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Chromium",
            canonical_id="chromium",
            os_family="linux",
            command="chromium-browser",
            aliases=("chromium", "chromium browser", "chromeium"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Vivaldi",
            canonical_id="vivaldi",
            os_family="linux",
            command="vivaldi",
            aliases=("vivaldi", "vivaldi browser"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Opera",
            canonical_id="opera",
            os_family="linux",
            command="opera",
            aliases=("opera", "opera browser"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Tor Browser",
            canonical_id="tor-browser",
            os_family="linux",
            command="torbrowser-launcher",
            aliases=("tor", "tor browser", "onion browser"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="LibreWolf",
            canonical_id="librewolf",
            os_family="linux",
            command="librewolf",
            aliases=("librewolf", "libre wolf"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="GNOME Web",
            canonical_id="epiphany",
            os_family="linux",
            command="epiphany",
            aliases=("epiphany", "gnome web", "web"),
            category="browser",
            is_browser=True,
        ),
        # Office & Docs
        AppEntry(
            name="LibreOffice Writer",
            canonical_id="libreoffice-writer",
            os_family="linux",
            command="libreoffice --writer",
            aliases=(
                "libreoffice writer",
                "libre office writer",
                "writer",
                "word processor",
                "libreoffice",
                "libre office",
                "docs editor",
            ),
            category="productivity",
        ),
        AppEntry(
            name="LibreOffice Calc",
            canonical_id="libreoffice-calc",
            os_family="linux",
            command="libreoffice --calc",
            aliases=(
                "libreoffice calc",
                "libre office calc",
                "spreadsheet",
                "libre calc",
                "excel alternative",
            ),
            category="productivity",
        ),
        AppEntry(
            name="LibreOffice Impress",
            canonical_id="libreoffice-impress",
            os_family="linux",
            command="libreoffice --impress",
            aliases=(
                "libreoffice impress",
                "libre office impress",
                "impress",
                "presentation",
                "slides app",
            ),
            category="productivity",
        ),
        AppEntry(
            name="LibreOffice Draw",
            canonical_id="libreoffice-draw",
            os_family="linux",
            command="libreoffice --draw",
            aliases=("libreoffice draw", "libre office draw", "draw"),
            category="productivity",
        ),
        AppEntry(
            name="Document Viewer",
            canonical_id="evince",
            os_family="linux",
            command="evince",
            aliases=("evince", "document viewer", "pdf viewer", "pdf reader", "docs viewer"),
            category="productivity",
        ),
        AppEntry(
            name="Okular",
            canonical_id="okular",
            os_family="linux",
            command="okular",
            aliases=("okular", "kde pdf viewer", "okular pdf"),
            category="productivity",
        ),
        AppEntry(
            name="Calibre",
            canonical_id="calibre",
            os_family="linux",
            command="calibre",
            aliases=("calibre", "ebook reader", "e book manager"),
            category="productivity",
        ),
        AppEntry(
            name="Obsidian",
            canonical_id="obsidian",
            os_family="linux",
            command="obsidian",
            aliases=("obsidian", "obsidian notes", "markdown notes"),
            category="productivity",
        ),
        AppEntry(
            name="Notion",
            canonical_id="notion",
            os_family="linux",
            command="notion-app",
            aliases=("notion", "notion app", "notion notes"),
            category="productivity",
        ),
        # Code Editors & IDEs
        AppEntry(
            name="Visual Studio Code",
            canonical_id="vscode",
            os_family="linux",
            command="code",
            aliases=(
                "vs code",
                "vscode",
                "visual studio code",
                "v s code",
                "code",
                "code editor",
                "vee ess code",
                "vs",
            ),
            category="development",
        ),
        AppEntry(
            name="Cursor",
            canonical_id="cursor",
            os_family="linux",
            command="cursor",
            aliases=("cursor", "cursor editor", "cursor ide", "cursor ai"),
            category="development",
        ),
        AppEntry(
            name="VSCodium",
            canonical_id="vscodium",
            os_family="linux",
            command="codium",
            aliases=("vscodium", "vs codium", "codium"),
            category="development",
        ),
        AppEntry(
            name="PyCharm",
            canonical_id="pycharm",
            os_family="linux",
            command="pycharm-community",
            aliases=("pycharm", "py charm", "python ide", "jetbrains pycharm"),
            category="development",
        ),
        AppEntry(
            name="IntelliJ IDEA",
            canonical_id="intellij",
            os_family="linux",
            command="intellij-idea-community",
            aliases=("intellij", "intellij idea", "intelli j", "idea", "java ide"),
            category="development",
        ),
        AppEntry(
            name="WebStorm",
            canonical_id="webstorm",
            os_family="linux",
            command="webstorm",
            aliases=("webstorm", "web storm"),
            category="development",
        ),
        AppEntry(
            name="Android Studio",
            canonical_id="android-studio",
            os_family="linux",
            command="android-studio",
            aliases=("android studio", "android ide"),
            category="development",
        ),
        AppEntry(
            name="Sublime Text",
            canonical_id="sublime-text",
            os_family="linux",
            command="subl",
            aliases=("sublime", "sublime text", "subl", "sub lime"),
            category="development",
        ),
        AppEntry(
            name="Zed",
            canonical_id="zed",
            os_family="linux",
            command="zed",
            aliases=("zed", "zed editor"),
            category="development",
        ),
        AppEntry(
            name="Vim",
            canonical_id="vim",
            os_family="linux",
            command="vim",
            aliases=("vim", "vi", "vim editor"),
            category="development",
        ),
        AppEntry(
            name="Neovim",
            canonical_id="neovim",
            os_family="linux",
            command="nvim",
            aliases=("neovim", "neo vim", "nvim"),
            category="development",
        ),
        AppEntry(
            name="Nano",
            canonical_id="nano",
            os_family="linux",
            command="nano",
            aliases=("nano", "nano editor", "gnu nano"),
            category="development",
        ),
        AppEntry(
            name="Emacs",
            canonical_id="emacs",
            os_family="linux",
            command="emacs",
            aliases=("emacs", "gnu emacs"),
            category="development",
        ),
        AppEntry(
            name="Gedit",
            canonical_id="gedit",
            os_family="linux",
            command="gedit",
            aliases=("gedit", "g edit", "text editor", "gnome gedit"),
            category="utility",
        ),
        AppEntry(
            name="GNOME Text Editor",
            canonical_id="gnome-text-editor",
            os_family="linux",
            command="gnome-text-editor",
            aliases=("gnome text editor", "ubuntu text editor", "plain text editor"),
            category="utility",
        ),
        AppEntry(
            name="Kate",
            canonical_id="kate",
            os_family="linux",
            command="kate",
            aliases=("kate", "kate editor", "kde text editor"),
            category="development",
        ),
        AppEntry(
            name="Geany",
            canonical_id="geany",
            os_family="linux",
            command="geany",
            aliases=("geany", "geany ide"),
            category="development",
        ),
        # Terminals
        AppEntry(
            name="Terminal",
            canonical_id="terminal",
            os_family="linux",
            command="gnome-terminal",
            aliases=(
                "terminal",
                "gnome terminal",
                "terminal window",
                "bash",
                "shell",
                "command line",
                "console",
                "cli",
            ),
            category="terminal",
        ),
        AppEntry(
            name="Tilix",
            canonical_id="tilix",
            os_family="linux",
            command="tilix",
            aliases=("tilix", "tilix terminal"),
            category="terminal",
        ),
        AppEntry(
            name="Alacritty",
            canonical_id="alacritty",
            os_family="linux",
            command="alacritty",
            aliases=("alacritty", "alacritty terminal"),
            category="terminal",
        ),
        AppEntry(
            name="Kitty",
            canonical_id="kitty",
            os_family="linux",
            command="kitty",
            aliases=("kitty", "kitty terminal"),
            category="terminal",
        ),
        AppEntry(
            name="WezTerm",
            canonical_id="wezterm",
            os_family="linux",
            command="wezterm",
            aliases=("wezterm", "wez term", "wez terminal"),
            category="terminal",
        ),
        AppEntry(
            name="Konsole",
            canonical_id="konsole",
            os_family="linux",
            command="konsole",
            aliases=("konsole", "kde terminal"),
            category="terminal",
        ),
        AppEntry(
            name="Xfce Terminal",
            canonical_id="xfce4-terminal",
            os_family="linux",
            command="xfce4-terminal",
            aliases=("xfce terminal", "xfce4 terminal"),
            category="terminal",
        ),
        AppEntry(
            name="Terminator",
            canonical_id="terminator",
            os_family="linux",
            command="terminator",
            aliases=("terminator", "terminator terminal"),
            category="terminal",
        ),
        # File Managers & System Tools
        AppEntry(
            name="Files",
            canonical_id="nautilus",
            os_family="linux",
            command="nautilus",
            aliases=(
                "files",
                "nautilus",
                "file manager",
                "file explorer",
                "my computer",
                "folders",
                "gnome files",
                "explorer",
            ),
            category="system",
        ),
        AppEntry(
            name="Dolphin",
            canonical_id="dolphin",
            os_family="linux",
            command="dolphin",
            aliases=("dolphin", "kde file manager", "dolphin files"),
            category="system",
        ),
        AppEntry(
            name="Thunar",
            canonical_id="thunar",
            os_family="linux",
            command="thunar",
            aliases=("thunar", "xfce file manager"),
            category="system",
        ),
        AppEntry(
            name="Nemo",
            canonical_id="nemo",
            os_family="linux",
            command="nemo",
            aliases=("nemo", "nemo file manager"),
            category="system",
        ),
        AppEntry(
            name="Calculator",
            canonical_id="calculator",
            os_family="linux",
            command="gnome-calculator",
            aliases=("calc", "calculator", "gnome calculator", "cal", "math"),
            category="utility",
        ),
        AppEntry(
            name="System Monitor",
            canonical_id="system-monitor",
            os_family="linux",
            command="gnome-system-monitor",
            aliases=(
                "system monitor",
                "task manager",
                "process monitor",
                "activity monitor",
                "monitor",
            ),
            category="system",
        ),
        AppEntry(
            name="Settings",
            canonical_id="settings",
            os_family="linux",
            command="gnome-control-center",
            aliases=(
                "settings",
                "system settings",
                "control panel",
                "preferences",
                "gnome settings",
                "ubuntu settings",
            ),
            category="system",
        ),
        AppEntry(
            name="Disks",
            canonical_id="disks",
            os_family="linux",
            command="gnome-disks",
            aliases=("disks", "disk utility", "gnome disks", "drives", "partitions"),
            category="system",
        ),
        AppEntry(
            name="Disk Usage Analyzer",
            canonical_id="baobab",
            os_family="linux",
            command="baobab",
            aliases=("baobab", "disk usage", "disk usage analyzer", "storage analyzer"),
            category="system",
        ),
        AppEntry(
            name="Snap Store",
            canonical_id="snap-store",
            os_family="linux",
            command="snap-store",
            aliases=(
                "snap store",
                "ubuntu software",
                "software",
                "software center",
                "app store",
                "app center",
            ),
            category="system",
        ),
        AppEntry(
            name="Archive Manager",
            canonical_id="file-roller",
            os_family="linux",
            command="file-roller",
            aliases=("archive manager", "file roller", "zip", "unzip", "extractor"),
            category="utility",
        ),
        AppEntry(
            name="Screenshot",
            canonical_id="screenshot",
            os_family="linux",
            command="gnome-screenshot",
            aliases=("screenshot", "screen shot", "screen capture", "snipping tool"),
            category="utility",
        ),
        AppEntry(
            name="Flameshot",
            canonical_id="flameshot",
            os_family="linux",
            command="flameshot",
            aliases=("flameshot", "flame shot", "screenshot tool"),
            category="utility",
        ),
        AppEntry(
            name="GParted",
            canonical_id="gparted",
            os_family="linux",
            command="gparted",
            aliases=("gparted", "g parted", "partition editor"),
            category="system",
        ),
        AppEntry(
            name="GNOME Tweaks",
            canonical_id="gnome-tweaks",
            os_family="linux",
            command="gnome-tweaks",
            aliases=("tweaks", "gnome tweaks", "tweak tool"),
            category="system",
        ),
        AppEntry(
            name="htop",
            canonical_id="htop",
            os_family="linux",
            command="htop",
            aliases=("htop", "h top"),
            category="system",
        ),
        AppEntry(
            name="btop",
            canonical_id="btop",
            os_family="linux",
            command="btop",
            aliases=("btop", "b top"),
            category="system",
        ),
        # Graphics & Media
        AppEntry(
            name="Image Viewer",
            canonical_id="loupe",
            os_family="linux",
            command="loupe",
            aliases=("image viewer", "loupe", "eog", "eye of gnome", "photos", "picture viewer"),
            category="graphics",
        ),
        AppEntry(
            name="GIMP",
            canonical_id="gimp",
            os_family="linux",
            command="gimp",
            aliases=("gimp", "gnu image manipulation", "image editor", "photoshop alternative"),
            category="graphics",
        ),
        AppEntry(
            name="Inkscape",
            canonical_id="inkscape",
            os_family="linux",
            command="inkscape",
            aliases=("inkscape", "ink scape", "vector editor", "svg editor"),
            category="graphics",
        ),
        AppEntry(
            name="Blender",
            canonical_id="blender",
            os_family="linux",
            command="blender",
            aliases=("blender", "blender 3d", "3d modeling"),
            category="graphics",
        ),
        AppEntry(
            name="Krita",
            canonical_id="krita",
            os_family="linux",
            command="krita",
            aliases=("krita", "digital painting", "drawing app"),
            category="graphics",
        ),
        AppEntry(
            name="Audacity",
            canonical_id="audacity",
            os_family="linux",
            command="audacity",
            aliases=("audacity", "audio editor", "sound editor"),
            category="media",
        ),
        AppEntry(
            name="OBS Studio",
            canonical_id="obs",
            os_family="linux",
            command="obs",
            aliases=("obs", "obs studio", "screen recorder", "open broadcaster"),
            category="media",
        ),
        AppEntry(
            name="VLC",
            canonical_id="vlc",
            os_family="linux",
            command="vlc",
            aliases=("vlc", "vlc media player", "video player", "media player"),
            category="media",
        ),
        AppEntry(
            name="MPV",
            canonical_id="mpv",
            os_family="linux",
            command="mpv",
            aliases=("mpv", "mpv player"),
            category="media",
        ),
        AppEntry(
            name="Rhythmbox",
            canonical_id="rhythmbox",
            os_family="linux",
            command="rhythmbox",
            aliases=("rhythmbox", "rhythm box", "music player"),
            category="media",
        ),
        AppEntry(
            name="Spotify",
            canonical_id="spotify",
            os_family="linux",
            command="spotify",
            aliases=("spotify", "spot ify", "music", "spotify app"),
            category="media",
        ),
        AppEntry(
            name="Kdenlive",
            canonical_id="kdenlive",
            os_family="linux",
            command="kdenlive",
            aliases=("kdenlive", "kden live", "video editor"),
            category="media",
        ),
        AppEntry(
            name="HandBrake",
            canonical_id="handbrake",
            os_family="linux",
            command="ghb",
            aliases=("handbrake", "hand brake", "video converter"),
            category="media",
        ),
        # Communication & Email
        AppEntry(
            name="Discord",
            canonical_id="discord",
            os_family="linux",
            command="discord",
            aliases=("discord", "dis cord"),
            category="communication",
        ),
        AppEntry(
            name="Slack",
            canonical_id="slack",
            os_family="linux",
            command="slack",
            aliases=("slack", "slack app"),
            category="communication",
        ),
        AppEntry(
            name="Telegram",
            canonical_id="telegram",
            os_family="linux",
            command="telegram-desktop",
            aliases=("telegram", "tele gram", "telegram desktop"),
            category="communication",
        ),
        AppEntry(
            name="WhatsApp",
            canonical_id="whatsapp",
            os_family="linux",
            command="whatsapp-linux-app",
            aliases=(
                "whatsapp",
                "whats app",
                "what's app",
                "whatsapp linux app",
                "whatsapp-linux-app",
                "whatsapp-for-linux",
                "whatsie",
                "zapzap",
            ),
            category="communication",
        ),
        AppEntry(
            name="Signal",
            canonical_id="signal",
            os_family="linux",
            command="signal-desktop",
            aliases=("signal", "signal desktop", "signal messenger"),
            category="communication",
        ),
        AppEntry(
            name="Zoom",
            canonical_id="zoom",
            os_family="linux",
            command="zoom",
            aliases=("zoom", "zoom meeting", "zoom app"),
            category="communication",
        ),
        AppEntry(
            name="Microsoft Teams",
            canonical_id="teams",
            os_family="linux",
            command="teams-for-linux",
            aliases=("teams", "microsoft teams", "ms teams"),
            category="communication",
        ),
        AppEntry(
            name="Thunderbird",
            canonical_id="thunderbird",
            os_family="linux",
            command="thunderbird",
            aliases=("thunderbird", "thunder bird", "email", "mail client", "email client"),
            category="communication",
        ),
        AppEntry(
            name="Evolution",
            canonical_id="evolution",
            os_family="linux",
            command="evolution",
            aliases=("evolution", "evolution mail", "gnome mail"),
            category="communication",
        ),
        AppEntry(
            name="Geary",
            canonical_id="geary",
            os_family="linux",
            command="geary",
            aliases=("geary", "geary mail"),
            category="communication",
        ),
        # Dev Tools, Security, Network, Gaming
        AppEntry(
            name="Postman",
            canonical_id="postman",
            os_family="linux",
            command="postman",
            aliases=("postman", "post man", "api client"),
            category="development",
        ),
        AppEntry(
            name="Docker Desktop",
            canonical_id="docker-desktop",
            os_family="linux",
            command="docker-desktop",
            aliases=("docker", "docker desktop", "containers"),
            category="development",
        ),
        AppEntry(
            name="VirtualBox",
            canonical_id="virtualbox",
            os_family="linux",
            command="virtualbox",
            aliases=("virtualbox", "virtual box", "vbox", "vm"),
            category="development",
        ),
        AppEntry(
            name="DBeaver",
            canonical_id="dbeaver",
            os_family="linux",
            command="dbeaver-ce",
            aliases=("dbeaver", "d beaver", "database client"),
            category="development",
        ),
        AppEntry(
            name="KeePassXC",
            canonical_id="keepassxc",
            os_family="linux",
            command="keepassxc",
            aliases=("keepassxc", "keepass", "keypass", "password manager"),
            category="security",
        ),
        AppEntry(
            name="Bitwarden",
            canonical_id="bitwarden",
            os_family="linux",
            command="bitwarden",
            aliases=("bitwarden", "bit warden", "passwords"),
            category="security",
        ),
        AppEntry(
            name="Transmission",
            canonical_id="transmission",
            os_family="linux",
            command="transmission-gtk",
            aliases=("transmission", "torrent"),
            category="utility",
        ),
        AppEntry(
            name="qBittorrent",
            canonical_id="qbittorrent",
            os_family="linux",
            command="qbittorrent",
            aliases=("qbittorrent", "q bittorrent", "bittorrent"),
            category="utility",
        ),
        AppEntry(
            name="Steam",
            canonical_id="steam",
            os_family="linux",
            command="steam",
            aliases=("steam", "steam games"),
            category="gaming",
        ),
        AppEntry(
            name="Lutris",
            canonical_id="lutris",
            os_family="linux",
            command="lutris",
            aliases=("lutris", "lutris games"),
            category="gaming",
        ),
        AppEntry(
            name="Remmina",
            canonical_id="remmina",
            os_family="linux",
            command="remmina",
            aliases=("remmina", "remote desktop", "rdp"),
            category="utility",
        ),
        AppEntry(
            name="FileZilla",
            canonical_id="filezilla",
            os_family="linux",
            command="filezilla",
            aliases=("filezilla", "file zilla", "ftp", "sftp"),
            category="utility",
        ),
        AppEntry(
            name="Wireshark",
            canonical_id="wireshark",
            os_family="linux",
            command="wireshark",
            aliases=("wireshark", "wire shark", "packet analyzer"),
            category="development",
        ),
    )


def _build_windows_catalog() -> tuple[AppEntry, ...]:
    return (
        # Browsers
        AppEntry(
            name="Microsoft Edge",
            canonical_id="edge",
            os_family="windows",
            command="msedge.exe",
            aliases=(
                "edge",
                "microsoft edge",
                "ms edge",
                "msedge",
                "browser",
                "web browser",
                "internet browser",
            ),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Google Chrome",
            canonical_id="chrome",
            os_family="windows",
            command="chrome.exe",
            aliases=("chrome", "google chrome", "g chrome", "krome"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Firefox",
            canonical_id="firefox",
            os_family="windows",
            command="firefox.exe",
            aliases=("firefox", "fire fox", "mozilla", "mozilla firefox"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Brave",
            canonical_id="brave",
            os_family="windows",
            command="brave.exe",
            aliases=("brave", "brave browser"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Opera",
            canonical_id="opera",
            os_family="windows",
            command="opera.exe",
            aliases=("opera", "opera browser", "opera gx"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Vivaldi",
            canonical_id="vivaldi",
            os_family="windows",
            command="vivaldi.exe",
            aliases=("vivaldi", "vivaldi browser"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Arc",
            canonical_id="arc",
            os_family="windows",
            command="Arc.exe",
            aliases=("arc", "arc browser"),
            category="browser",
            is_browser=True,
        ),
        # Built-in Utilities & System
        AppEntry(
            name="Notepad",
            canonical_id="notepad",
            os_family="windows",
            command="notepad.exe",
            aliases=("notepad", "note pad", "windows notepad", "text editor"),
            category="utility",
        ),
        AppEntry(
            name="Notepad++",
            canonical_id="notepad-plus-plus",
            os_family="windows",
            command="notepad++.exe",
            aliases=("notepad++", "notepad plus plus", "npp", "notepad plus"),
            category="development",
        ),
        AppEntry(
            name="WordPad",
            canonical_id="wordpad",
            os_family="windows",
            command="wordpad.exe",
            aliases=("wordpad", "word pad"),
            category="utility",
        ),
        AppEntry(
            name="Paint",
            canonical_id="paint",
            os_family="windows",
            command="mspaint.exe",
            aliases=("paint", "ms paint", "mspaint", "microsoft paint"),
            category="graphics",
        ),
        AppEntry(
            name="Paint.NET",
            canonical_id="paint-net",
            os_family="windows",
            command="paintdotnet.exe",
            aliases=("paint.net", "paint net", "paintdotnet"),
            category="graphics",
        ),
        AppEntry(
            name="Calculator",
            canonical_id="calculator",
            os_family="windows",
            command="calc.exe",
            aliases=("calc", "calculator", "windows calculator", "cal"),
            category="utility",
        ),
        AppEntry(
            name="File Explorer",
            canonical_id="file-explorer",
            os_family="windows",
            command="explorer.exe",
            aliases=(
                "file explorer",
                "explorer",
                "file manager",
                "my computer",
                "this pc",
                "windows explorer",
                "files",
                "folders",
            ),
            category="system",
        ),
        AppEntry(
            name="Windows Terminal",
            canonical_id="windows-terminal",
            os_family="windows",
            command="wt.exe",
            aliases=("terminal", "windows terminal", "terminal window", "wt"),
            category="terminal",
        ),
        AppEntry(
            name="PowerShell",
            canonical_id="powershell",
            os_family="windows",
            command="powershell.exe",
            aliases=("powershell", "power shell", "pwsh"),
            category="terminal",
        ),
        AppEntry(
            name="Command Prompt",
            canonical_id="cmd",
            os_family="windows",
            command="cmd.exe",
            aliases=("cmd", "command prompt", "command line", "dos prompt"),
            category="terminal",
        ),
        AppEntry(
            name="Task Manager",
            canonical_id="task-manager",
            os_family="windows",
            command="taskmgr.exe",
            aliases=("task manager", "taskmgr", "system monitor", "process manager"),
            category="system",
        ),
        AppEntry(
            name="Settings",
            canonical_id="settings",
            os_family="windows",
            command="ms-settings:",
            aliases=("settings", "windows settings", "system settings", "preferences"),
            category="system",
        ),
        AppEntry(
            name="Control Panel",
            canonical_id="control-panel",
            os_family="windows",
            command="control.exe",
            aliases=("control panel", "control"),
            category="system",
        ),
        AppEntry(
            name="Snipping Tool",
            canonical_id="snipping-tool",
            os_family="windows",
            command="SnippingTool.exe",
            aliases=("snipping tool", "screenshot", "screen shot", "snip and sketch"),
            category="utility",
        ),
        AppEntry(
            name="Photos",
            canonical_id="photos",
            os_family="windows",
            command="ms-photos:",
            aliases=("photos", "windows photos", "image viewer", "picture viewer"),
            category="graphics",
        ),
        AppEntry(
            name="Media Player",
            canonical_id="media-player",
            os_family="windows",
            command="mswindowsmusic:",
            aliases=("media player", "windows media player", "groove music"),
            category="media",
        ),
        AppEntry(
            name="Mail",
            canonical_id="mail",
            os_family="windows",
            command="outlookmail:",
            aliases=("mail", "windows mail", "email"),
            category="communication",
        ),
        AppEntry(
            name="Calendar",
            canonical_id="calendar",
            os_family="windows",
            command="outlookcal:",
            aliases=("calendar", "windows calendar"),
            category="productivity",
        ),
        AppEntry(
            name="Clock",
            canonical_id="clock",
            os_family="windows",
            command="ms-clock:",
            aliases=("clock", "alarms", "timer", "stopwatch"),
            category="utility",
        ),
        AppEntry(
            name="Microsoft Store",
            canonical_id="microsoft-store",
            os_family="windows",
            command="ms-windows-store:",
            aliases=("store", "microsoft store", "windows store", "app store"),
            category="system",
        ),
        AppEntry(
            name="Sticky Notes",
            canonical_id="sticky-notes",
            os_family="windows",
            command="ms-stickynotes:",
            aliases=("sticky notes", "stickies", "notes"),
            category="productivity",
        ),
        AppEntry(
            name="Remote Desktop",
            canonical_id="rdp",
            os_family="windows",
            command="mstsc.exe",
            aliases=("remote desktop", "mstsc", "rdp"),
            category="system",
        ),
        AppEntry(
            name="Device Manager",
            canonical_id="device-manager",
            os_family="windows",
            command="devmgmt.msc",
            aliases=("device manager", "devmgmt"),
            category="system",
        ),
        AppEntry(
            name="Disk Cleanup",
            canonical_id="disk-cleanup",
            os_family="windows",
            command="cleanmgr.exe",
            aliases=("disk cleanup", "cleanmgr"),
            category="system",
        ),
        AppEntry(
            name="Registry Editor",
            canonical_id="regedit",
            os_family="windows",
            command="regedit.exe",
            aliases=("regedit", "registry editor", "registry"),
            category="system",
        ),
        AppEntry(
            name="Resource Monitor",
            canonical_id="resmon",
            os_family="windows",
            command="resmon.exe",
            aliases=("resource monitor", "resmon"),
            category="system",
        ),
        # Office & Productivity
        AppEntry(
            name="Microsoft Word",
            canonical_id="word",
            os_family="windows",
            command="winword.exe",
            aliases=("word", "microsoft word", "ms word", "winword"),
            category="productivity",
        ),
        AppEntry(
            name="Microsoft Excel",
            canonical_id="excel",
            os_family="windows",
            command="excel.exe",
            aliases=("excel", "microsoft excel", "ms excel", "spreadsheet"),
            category="productivity",
        ),
        AppEntry(
            name="Microsoft PowerPoint",
            canonical_id="powerpoint",
            os_family="windows",
            command="powerpnt.exe",
            aliases=("powerpoint", "power point", "microsoft powerpoint", "ms powerpoint", "ppt"),
            category="productivity",
        ),
        AppEntry(
            name="Microsoft Outlook",
            canonical_id="outlook",
            os_family="windows",
            command="outlook.exe",
            aliases=("outlook", "microsoft outlook", "ms outlook"),
            category="communication",
        ),
        AppEntry(
            name="Microsoft OneNote",
            canonical_id="onenote",
            os_family="windows",
            command="onenote.exe",
            aliases=("onenote", "one note", "microsoft onenote"),
            category="productivity",
        ),
        AppEntry(
            name="Microsoft Teams",
            canonical_id="teams",
            os_family="windows",
            command="ms-teams.exe",
            aliases=("teams", "microsoft teams", "ms teams"),
            category="communication",
        ),
        AppEntry(
            name="Obsidian",
            canonical_id="obsidian",
            os_family="windows",
            command="Obsidian.exe",
            aliases=("obsidian", "obsidian notes"),
            category="productivity",
        ),
        AppEntry(
            name="Notion",
            canonical_id="notion",
            os_family="windows",
            command="Notion.exe",
            aliases=("notion", "notion app"),
            category="productivity",
        ),
        AppEntry(
            name="Adobe Acrobat Reader",
            canonical_id="acrobat-reader",
            os_family="windows",
            command="AcroRd32.exe",
            aliases=("acrobat", "adobe reader", "pdf reader", "acrobat reader"),
            category="productivity",
        ),
        # Development
        AppEntry(
            name="Visual Studio Code",
            canonical_id="vscode",
            os_family="windows",
            command="code.cmd",
            aliases=(
                "vs code",
                "vscode",
                "visual studio code",
                "v s code",
                "code",
                "code editor",
                "vee ess code",
            ),
            category="development",
        ),
        AppEntry(
            name="Cursor",
            canonical_id="cursor",
            os_family="windows",
            command="Cursor.exe",
            aliases=("cursor", "cursor editor", "cursor ide"),
            category="development",
        ),
        AppEntry(
            name="Visual Studio",
            canonical_id="visual-studio",
            os_family="windows",
            command="devenv.exe",
            aliases=("visual studio", "devenv", "visual studio ide"),
            category="development",
        ),
        AppEntry(
            name="PyCharm",
            canonical_id="pycharm",
            os_family="windows",
            command="pycharm64.exe",
            aliases=("pycharm", "py charm", "python ide"),
            category="development",
        ),
        AppEntry(
            name="IntelliJ IDEA",
            canonical_id="intellij",
            os_family="windows",
            command="idea64.exe",
            aliases=("intellij", "intellij idea", "intelli j"),
            category="development",
        ),
        AppEntry(
            name="Git Bash",
            canonical_id="git-bash",
            os_family="windows",
            command="git-bash.exe",
            aliases=("git bash", "bash", "mingit"),
            category="terminal",
        ),
        AppEntry(
            name="Sublime Text",
            canonical_id="sublime-text",
            os_family="windows",
            command="sublime_text.exe",
            aliases=("sublime", "sublime text", "subl"),
            category="development",
        ),
        AppEntry(
            name="Postman",
            canonical_id="postman",
            os_family="windows",
            command="Postman.exe",
            aliases=("postman", "post man", "api client"),
            category="development",
        ),
        AppEntry(
            name="Docker Desktop",
            canonical_id="docker-desktop",
            os_family="windows",
            command="Docker Desktop.exe",
            aliases=("docker", "docker desktop"),
            category="development",
        ),
        AppEntry(
            name="PuTTY",
            canonical_id="putty",
            os_family="windows",
            command="putty.exe",
            aliases=("putty", "ssh client"),
            category="development",
        ),
        AppEntry(
            name="FileZilla",
            canonical_id="filezilla",
            os_family="windows",
            command="filezilla.exe",
            aliases=("filezilla", "file zilla", "ftp"),
            category="utility",
        ),
        AppEntry(
            name="Wireshark",
            canonical_id="wireshark",
            os_family="windows",
            command="Wireshark.exe",
            aliases=("wireshark", "wire shark"),
            category="development",
        ),
        # Communication
        AppEntry(
            name="Slack",
            canonical_id="slack",
            os_family="windows",
            command="slack.exe",
            aliases=("slack", "slack app"),
            category="communication",
        ),
        AppEntry(
            name="Discord",
            canonical_id="discord",
            os_family="windows",
            command="Discord.exe",
            aliases=("discord", "dis cord"),
            category="communication",
        ),
        AppEntry(
            name="Zoom",
            canonical_id="zoom",
            os_family="windows",
            command="Zoom.exe",
            aliases=("zoom", "zoom meeting"),
            category="communication",
        ),
        AppEntry(
            name="Telegram",
            canonical_id="telegram",
            os_family="windows",
            command="Telegram.exe",
            aliases=("telegram", "tele gram"),
            category="communication",
        ),
        AppEntry(
            name="WhatsApp",
            canonical_id="whatsapp",
            os_family="windows",
            command="WhatsApp.exe",
            aliases=("whatsapp", "whats app", "what's app"),
            category="communication",
        ),
        AppEntry(
            name="Signal",
            canonical_id="signal",
            os_family="windows",
            command="Signal.exe",
            aliases=("signal", "signal desktop"),
            category="communication",
        ),
        # Media & Creative
        AppEntry(
            name="Spotify",
            canonical_id="spotify",
            os_family="windows",
            command="Spotify.exe",
            aliases=("spotify", "spot ify", "music"),
            category="media",
        ),
        AppEntry(
            name="VLC",
            canonical_id="vlc",
            os_family="windows",
            command="vlc.exe",
            aliases=("vlc", "vlc media player", "video player"),
            category="media",
        ),
        AppEntry(
            name="OBS Studio",
            canonical_id="obs",
            os_family="windows",
            command="obs64.exe",
            aliases=("obs", "obs studio", "screen recorder"),
            category="media",
        ),
        AppEntry(
            name="GIMP",
            canonical_id="gimp",
            os_family="windows",
            command="gimp-2.10.exe",
            aliases=("gimp", "image editor"),
            category="graphics",
        ),
        AppEntry(
            name="Blender",
            canonical_id="blender",
            os_family="windows",
            command="blender.exe",
            aliases=("blender", "blender 3d"),
            category="graphics",
        ),
        AppEntry(
            name="Audacity",
            canonical_id="audacity",
            os_family="windows",
            command="audacity.exe",
            aliases=("audacity", "audio editor"),
            category="media",
        ),
        # Archivers, Security, Gaming
        AppEntry(
            name="7-Zip",
            canonical_id="7zip",
            os_family="windows",
            command="7zFM.exe",
            aliases=("7zip", "7 zip", "seven zip", "archive manager"),
            category="utility",
        ),
        AppEntry(
            name="WinRAR",
            canonical_id="winrar",
            os_family="windows",
            command="WinRAR.exe",
            aliases=("winrar", "win rar", "rar"),
            category="utility",
        ),
        AppEntry(
            name="KeePassXC",
            canonical_id="keepassxc",
            os_family="windows",
            command="KeePassXC.exe",
            aliases=("keepassxc", "keepass", "password manager"),
            category="security",
        ),
        AppEntry(
            name="Bitwarden",
            canonical_id="bitwarden",
            os_family="windows",
            command="Bitwarden.exe",
            aliases=("bitwarden", "bit warden"),
            category="security",
        ),
        AppEntry(
            name="Steam",
            canonical_id="steam",
            os_family="windows",
            command="steam.exe",
            aliases=("steam", "steam games"),
            category="gaming",
        ),
        AppEntry(
            name="Epic Games Launcher",
            canonical_id="epic-games",
            os_family="windows",
            command="EpicGamesLauncher.exe",
            aliases=("epic games", "epic", "epic launcher"),
            category="gaming",
        ),
    )


def _build_macos_catalog() -> tuple[AppEntry, ...]:
    return (
        # Browsers
        AppEntry(
            name="Safari",
            canonical_id="safari",
            os_family="macos",
            command='open -a "Safari"',
            aliases=(
                "safari",
                "safari browser",
                "browser",
                "web browser",
                "internet browser",
                "apple browser",
            ),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Google Chrome",
            canonical_id="chrome",
            os_family="macos",
            command='open -a "Google Chrome"',
            aliases=("chrome", "google chrome", "g chrome", "krome"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Firefox",
            canonical_id="firefox",
            os_family="macos",
            command='open -a "Firefox"',
            aliases=("firefox", "fire fox", "mozilla", "mozilla firefox"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Brave",
            canonical_id="brave",
            os_family="macos",
            command='open -a "Brave Browser"',
            aliases=("brave", "brave browser"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Arc",
            canonical_id="arc",
            os_family="macos",
            command='open -a "Arc"',
            aliases=("arc", "arc browser"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Microsoft Edge",
            canonical_id="edge",
            os_family="macos",
            command='open -a "Microsoft Edge"',
            aliases=("edge", "microsoft edge", "ms edge"),
            category="browser",
            is_browser=True,
        ),
        AppEntry(
            name="Vivaldi",
            canonical_id="vivaldi",
            os_family="macos",
            command='open -a "Vivaldi"',
            aliases=("vivaldi", "vivaldi browser"),
            category="browser",
            is_browser=True,
        ),
        # Built-in Apple Apps & System
        AppEntry(
            name="Finder",
            canonical_id="finder",
            os_family="macos",
            command='open -a "Finder"',
            aliases=(
                "finder",
                "file manager",
                "file explorer",
                "files",
                "folders",
                "my computer",
            ),
            category="system",
        ),
        AppEntry(
            name="Terminal",
            canonical_id="terminal",
            os_family="macos",
            command='open -a "Terminal"',
            aliases=("terminal", "terminal window", "mac terminal", "shell", "console"),
            category="terminal",
        ),
        AppEntry(
            name="iTerm2",
            canonical_id="iterm2",
            os_family="macos",
            command='open -a "iTerm"',
            aliases=("iterm", "iterm2", "i term", "i term 2"),
            category="terminal",
        ),
        AppEntry(
            name="Warp",
            canonical_id="warp",
            os_family="macos",
            command='open -a "Warp"',
            aliases=("warp", "warp terminal"),
            category="terminal",
        ),
        AppEntry(
            name="Alacritty",
            canonical_id="alacritty",
            os_family="macos",
            command='open -a "Alacritty"',
            aliases=("alacritty", "alacritty terminal"),
            category="terminal",
        ),
        AppEntry(
            name="Kitty",
            canonical_id="kitty",
            os_family="macos",
            command='open -a "kitty"',
            aliases=("kitty", "kitty terminal"),
            category="terminal",
        ),
        AppEntry(
            name="Notes",
            canonical_id="notes",
            os_family="macos",
            command='open -a "Notes"',
            aliases=("notes", "apple notes", "mac notes"),
            category="productivity",
        ),
        AppEntry(
            name="Reminders",
            canonical_id="reminders",
            os_family="macos",
            command='open -a "Reminders"',
            aliases=("reminders", "apple reminders", "todo"),
            category="productivity",
        ),
        AppEntry(
            name="Calendar",
            canonical_id="calendar",
            os_family="macos",
            command='open -a "Calendar"',
            aliases=("calendar", "apple calendar", "ical"),
            category="productivity",
        ),
        AppEntry(
            name="Mail",
            canonical_id="mail",
            os_family="macos",
            command='open -a "Mail"',
            aliases=("mail", "apple mail", "email"),
            category="communication",
        ),
        AppEntry(
            name="Messages",
            canonical_id="messages",
            os_family="macos",
            command='open -a "Messages"',
            aliases=("messages", "imessage", "i message", "texts"),
            category="communication",
        ),
        AppEntry(
            name="FaceTime",
            canonical_id="facetime",
            os_family="macos",
            command='open -a "FaceTime"',
            aliases=("facetime", "face time", "video call"),
            category="communication",
        ),
        AppEntry(
            name="Photos",
            canonical_id="photos",
            os_family="macos",
            command='open -a "Photos"',
            aliases=("photos", "apple photos", "gallery"),
            category="graphics",
        ),
        AppEntry(
            name="Preview",
            canonical_id="preview",
            os_family="macos",
            command='open -a "Preview"',
            aliases=("preview", "pdf viewer", "image viewer"),
            category="utility",
        ),
        AppEntry(
            name="QuickTime Player",
            canonical_id="quicktime",
            os_family="macos",
            command='open -a "QuickTime Player"',
            aliases=("quicktime", "quick time", "quicktime player"),
            category="media",
        ),
        AppEntry(
            name="Music",
            canonical_id="music",
            os_family="macos",
            command='open -a "Music"',
            aliases=("music", "apple music", "itunes"),
            category="media",
        ),
        AppEntry(
            name="Podcasts",
            canonical_id="podcasts",
            os_family="macos",
            command='open -a "Podcasts"',
            aliases=("podcasts", "apple podcasts"),
            category="media",
        ),
        AppEntry(
            name="TV",
            canonical_id="tv",
            os_family="macos",
            command='open -a "TV"',
            aliases=("tv", "apple tv", "apple tv app"),
            category="media",
        ),
        AppEntry(
            name="App Store",
            canonical_id="app-store",
            os_family="macos",
            command='open -a "App Store"',
            aliases=("app store", "mac app store", "store"),
            category="system",
        ),
        AppEntry(
            name="System Settings",
            canonical_id="settings",
            os_family="macos",
            command='open -a "System Settings"',
            aliases=(
                "system settings",
                "settings",
                "system preferences",
                "preferences",
            ),
            category="system",
        ),
        AppEntry(
            name="Activity Monitor",
            canonical_id="activity-monitor",
            os_family="macos",
            command='open -a "Activity Monitor"',
            aliases=(
                "activity monitor",
                "task manager",
                "system monitor",
                "process monitor",
            ),
            category="system",
        ),
        AppEntry(
            name="Calculator",
            canonical_id="calculator",
            os_family="macos",
            command='open -a "Calculator"',
            aliases=("calc", "calculator", "mac calculator", "cal"),
            category="utility",
        ),
        AppEntry(
            name="TextEdit",
            canonical_id="textedit",
            os_family="macos",
            command='open -a "TextEdit"',
            aliases=("textedit", "text edit", "text editor"),
            category="utility",
        ),
        AppEntry(
            name="Disk Utility",
            canonical_id="disk-utility",
            os_family="macos",
            command='open -a "Disk Utility"',
            aliases=("disk utility", "disks"),
            category="system",
        ),
        AppEntry(
            name="Keychain Access",
            canonical_id="keychain-access",
            os_family="macos",
            command='open -a "Keychain Access"',
            aliases=("keychain", "keychain access"),
            category="security",
        ),
        AppEntry(
            name="Contacts",
            canonical_id="contacts",
            os_family="macos",
            command='open -a "Contacts"',
            aliases=("contacts", "address book"),
            category="productivity",
        ),
        AppEntry(
            name="Voice Memos",
            canonical_id="voice-memos",
            os_family="macos",
            command='open -a "Voice Memos"',
            aliases=("voice memos", "voice recorder"),
            category="media",
        ),
        # iWork & Office
        AppEntry(
            name="Pages",
            canonical_id="pages",
            os_family="macos",
            command='open -a "Pages"',
            aliases=("pages", "apple pages"),
            category="productivity",
        ),
        AppEntry(
            name="Numbers",
            canonical_id="numbers",
            os_family="macos",
            command='open -a "Numbers"',
            aliases=("numbers", "apple numbers", "spreadsheet"),
            category="productivity",
        ),
        AppEntry(
            name="Keynote",
            canonical_id="keynote",
            os_family="macos",
            command='open -a "Keynote"',
            aliases=("keynote", "apple keynote", "presentation"),
            category="productivity",
        ),
        AppEntry(
            name="Microsoft Word",
            canonical_id="word",
            os_family="macos",
            command='open -a "Microsoft Word"',
            aliases=("word", "microsoft word", "ms word"),
            category="productivity",
        ),
        AppEntry(
            name="Microsoft Excel",
            canonical_id="excel",
            os_family="macos",
            command='open -a "Microsoft Excel"',
            aliases=("excel", "microsoft excel", "ms excel"),
            category="productivity",
        ),
        AppEntry(
            name="Microsoft PowerPoint",
            canonical_id="powerpoint",
            os_family="macos",
            command='open -a "Microsoft PowerPoint"',
            aliases=("powerpoint", "power point", "microsoft powerpoint", "ms powerpoint"),
            category="productivity",
        ),
        AppEntry(
            name="Microsoft Outlook",
            canonical_id="outlook",
            os_family="macos",
            command='open -a "Microsoft Outlook"',
            aliases=("outlook", "microsoft outlook", "ms outlook"),
            category="communication",
        ),
        AppEntry(
            name="Microsoft Teams",
            canonical_id="teams",
            os_family="macos",
            command='open -a "Microsoft Teams"',
            aliases=("teams", "microsoft teams", "ms teams"),
            category="communication",
        ),
        # Dev & Editors
        AppEntry(
            name="Visual Studio Code",
            canonical_id="vscode",
            os_family="macos",
            command='open -a "Visual Studio Code"',
            aliases=(
                "vs code",
                "vscode",
                "visual studio code",
                "v s code",
                "code",
                "code editor",
                "vee ess code",
            ),
            category="development",
        ),
        AppEntry(
            name="Cursor",
            canonical_id="cursor",
            os_family="macos",
            command='open -a "Cursor"',
            aliases=("cursor", "cursor editor", "cursor ide"),
            category="development",
        ),
        AppEntry(
            name="Xcode",
            canonical_id="xcode",
            os_family="macos",
            command='open -a "Xcode"',
            aliases=("xcode", "x code"),
            category="development",
        ),
        AppEntry(
            name="IntelliJ IDEA",
            canonical_id="intellij",
            os_family="macos",
            command='open -a "IntelliJ IDEA"',
            aliases=("intellij", "intellij idea", "intelli j"),
            category="development",
        ),
        AppEntry(
            name="PyCharm",
            canonical_id="pycharm",
            os_family="macos",
            command='open -a "PyCharm"',
            aliases=("pycharm", "py charm"),
            category="development",
        ),
        AppEntry(
            name="Sublime Text",
            canonical_id="sublime-text",
            os_family="macos",
            command='open -a "Sublime Text"',
            aliases=("sublime", "sublime text", "subl"),
            category="development",
        ),
        AppEntry(
            name="Postman",
            canonical_id="postman",
            os_family="macos",
            command='open -a "Postman"',
            aliases=("postman", "post man"),
            category="development",
        ),
        AppEntry(
            name="Docker",
            canonical_id="docker-desktop",
            os_family="macos",
            command='open -a "Docker"',
            aliases=("docker", "docker desktop"),
            category="development",
        ),
        # Productivity, Design & Media
        AppEntry(
            name="Obsidian",
            canonical_id="obsidian",
            os_family="macos",
            command='open -a "Obsidian"',
            aliases=("obsidian", "obsidian notes"),
            category="productivity",
        ),
        AppEntry(
            name="Notion",
            canonical_id="notion",
            os_family="macos",
            command='open -a "Notion"',
            aliases=("notion", "notion app"),
            category="productivity",
        ),
        AppEntry(
            name="Figma",
            canonical_id="figma",
            os_family="macos",
            command='open -a "Figma"',
            aliases=("figma", "figma design"),
            category="graphics",
        ),
        AppEntry(
            name="Sketch",
            canonical_id="sketch",
            os_family="macos",
            command='open -a "Sketch"',
            aliases=("sketch", "sketch app"),
            category="graphics",
        ),
        AppEntry(
            name="GIMP",
            canonical_id="gimp",
            os_family="macos",
            command='open -a "GIMP"',
            aliases=("gimp", "image editor"),
            category="graphics",
        ),
        AppEntry(
            name="Blender",
            canonical_id="blender",
            os_family="macos",
            command='open -a "Blender"',
            aliases=("blender", "blender 3d"),
            category="graphics",
        ),
        AppEntry(
            name="Audacity",
            canonical_id="audacity",
            os_family="macos",
            command='open -a "Audacity"',
            aliases=("audacity", "audio editor"),
            category="media",
        ),
        AppEntry(
            name="Spotify",
            canonical_id="spotify",
            os_family="macos",
            command='open -a "Spotify"',
            aliases=("spotify", "spot ify"),
            category="media",
        ),
        AppEntry(
            name="VLC",
            canonical_id="vlc",
            os_family="macos",
            command='open -a "VLC"',
            aliases=("vlc", "vlc media player", "video player"),
            category="media",
        ),
        AppEntry(
            name="OBS Studio",
            canonical_id="obs",
            os_family="macos",
            command='open -a "OBS"',
            aliases=("obs", "obs studio", "screen recorder"),
            category="media",
        ),
        # Communication, Security, Gaming
        AppEntry(
            name="Slack",
            canonical_id="slack",
            os_family="macos",
            command='open -a "Slack"',
            aliases=("slack", "slack app"),
            category="communication",
        ),
        AppEntry(
            name="Discord",
            canonical_id="discord",
            os_family="macos",
            command='open -a "Discord"',
            aliases=("discord", "dis cord"),
            category="communication",
        ),
        AppEntry(
            name="Zoom",
            canonical_id="zoom",
            os_family="macos",
            command='open -a "zoom.us"',
            aliases=("zoom", "zoom meeting", "zoom us"),
            category="communication",
        ),
        AppEntry(
            name="Telegram",
            canonical_id="telegram",
            os_family="macos",
            command='open -a "Telegram"',
            aliases=("telegram", "tele gram"),
            category="communication",
        ),
        AppEntry(
            name="WhatsApp",
            canonical_id="whatsapp",
            os_family="macos",
            command='open -a "WhatsApp"',
            aliases=("whatsapp", "whats app", "what's app"),
            category="communication",
        ),
        AppEntry(
            name="1Password",
            canonical_id="1password",
            os_family="macos",
            command='open -a "1Password"',
            aliases=("1password", "one password", "1 password"),
            category="security",
        ),
        AppEntry(
            name="Bitwarden",
            canonical_id="bitwarden",
            os_family="macos",
            command='open -a "Bitwarden"',
            aliases=("bitwarden", "bit warden"),
            category="security",
        ),
        AppEntry(
            name="KeePassXC",
            canonical_id="keepassxc",
            os_family="macos",
            command='open -a "KeePassXC"',
            aliases=("keepassxc", "keepass", "password manager"),
            category="security",
        ),
        AppEntry(
            name="Steam",
            canonical_id="steam",
            os_family="macos",
            command='open -a "Steam"',
            aliases=("steam", "steam games"),
            category="gaming",
        ),
    )


def _build_web_catalog() -> tuple[AppEntry, ...]:
    # Bare hostnames only; URLs are assembled dynamically via AppEntry.web_url.
    return (
        AppEntry(
            name="YouTube",
            canonical_id="youtube",
            os_family="web",
            command="",
            aliases=("youtube", "you tube", "yt", "u tube", "y tube"),
            category="web",
            web_host="youtube.com",
        ),
        AppEntry(
            name="Gmail",
            canonical_id="gmail",
            os_family="web",
            command="",
            aliases=("gmail", "g mail", "google mail", "gee mail"),
            category="web",
            web_host="mail.google.com",
        ),
        AppEntry(
            name="Google",
            canonical_id="google",
            os_family="web",
            command="",
            aliases=("google", "google search", "search"),
            category="web",
            web_host="google.com",
        ),
        AppEntry(
            name="GitHub",
            canonical_id="github",
            os_family="web",
            command="",
            aliases=("github", "git hub", "get hub"),
            category="web",
            web_host="github.com",
        ),
        AppEntry(
            name="Google Drive",
            canonical_id="google-drive",
            os_family="web",
            command="",
            aliases=("google drive", "gdrive", "g drive", "drive"),
            category="web",
            web_host="drive.google.com",
        ),
        AppEntry(
            name="Google Docs",
            canonical_id="google-docs",
            os_family="web",
            command="",
            aliases=("google docs", "gdocs", "g docs", "docs"),
            category="web",
            web_host="docs.google.com",
        ),
        AppEntry(
            name="Google Sheets",
            canonical_id="google-sheets",
            os_family="web",
            command="",
            aliases=("google sheets", "gsheets", "g sheets", "sheets"),
            category="web",
            web_host="sheets.google.com",
        ),
        AppEntry(
            name="Google Slides",
            canonical_id="google-slides",
            os_family="web",
            command="",
            aliases=("google slides", "gslides", "g slides", "slides"),
            category="web",
            web_host="slides.google.com",
        ),
        AppEntry(
            name="Google Maps",
            canonical_id="google-maps",
            os_family="web",
            command="",
            aliases=("google maps", "maps", "g maps"),
            category="web",
            web_host="maps.google.com",
        ),
        AppEntry(
            name="ChatGPT",
            canonical_id="chatgpt",
            os_family="web",
            command="",
            aliases=("chatgpt", "chat gpt", "open ai", "openai"),
            category="web",
            web_host="chatgpt.com",
        ),
        AppEntry(
            name="Claude",
            canonical_id="claude",
            os_family="web",
            command="",
            aliases=("claude", "claude ai", "anthropic claude"),
            category="web",
            web_host="claude.ai",
        ),
        AppEntry(
            name="Gemini",
            canonical_id="gemini",
            os_family="web",
            command="",
            aliases=("gemini", "google gemini", "gemini ai"),
            category="web",
            web_host="gemini.google.com",
        ),
        AppEntry(
            name="Wikipedia",
            canonical_id="wikipedia",
            os_family="web",
            command="",
            aliases=("wikipedia", "wiki", "wiki pedia"),
            category="web",
            web_host="wikipedia.org",
        ),
        AppEntry(
            name="Reddit",
            canonical_id="reddit",
            os_family="web",
            command="",
            aliases=("reddit", "red it"),
            category="web",
            web_host="reddit.com",
        ),
        AppEntry(
            name="X",
            canonical_id="x-twitter",
            os_family="web",
            command="",
            aliases=("x", "twitter", "x com", "x twitter", "tweet"),
            category="web",
            web_host="x.com",
        ),
        AppEntry(
            name="LinkedIn",
            canonical_id="linkedin",
            os_family="web",
            command="",
            aliases=("linkedin", "linked in"),
            category="web",
            web_host="linkedin.com",
        ),
        AppEntry(
            name="WhatsApp Web",
            canonical_id="whatsapp-web",
            os_family="web",
            command="",
            aliases=("whatsapp web", "whats app web", "web whatsapp"),
            category="web",
            web_host="web.whatsapp.com",
        ),
        AppEntry(
            name="Google Calendar",
            canonical_id="google-calendar",
            os_family="web",
            command="",
            aliases=("google calendar", "gcal", "g cal", "g calendar"),
            category="web",
            web_host="calendar.google.com",
        ),
        AppEntry(
            name="Google Translate",
            canonical_id="google-translate",
            os_family="web",
            command="",
            aliases=("translate", "google translate", "translator"),
            category="web",
            web_host="translate.google.com",
        ),
        AppEntry(
            name="Amazon",
            canonical_id="amazon",
            os_family="web",
            command="",
            aliases=("amazon", "amazon com"),
            category="web",
            web_host="amazon.com",
        ),
        AppEntry(
            name="Netflix",
            canonical_id="netflix",
            os_family="web",
            command="",
            aliases=("netflix", "net flix"),
            category="web",
            web_host="netflix.com",
        ),
        AppEntry(
            name="Stack Overflow",
            canonical_id="stackoverflow",
            os_family="web",
            command="",
            aliases=("stack overflow", "stackoverflow", "stack exchange"),
            category="web",
            web_host="stackoverflow.com",
        ),
        AppEntry(
            name="Spotify Web",
            canonical_id="spotify-web",
            os_family="web",
            command="",
            aliases=("spotify web", "web spotify", "open spotify"),
            category="web",
            web_host="open.spotify.com",
        ),
        AppEntry(
            name="Twitch",
            canonical_id="twitch",
            os_family="web",
            command="",
            aliases=("twitch", "twitch tv"),
            category="web",
            web_host="twitch.tv",
        ),
        AppEntry(
            name="Perplexity",
            canonical_id="perplexity",
            os_family="web",
            command="",
            aliases=("perplexity", "perplexity ai"),
            category="web",
            web_host="perplexity.ai",
        ),
        AppEntry(
            name="Hacker News",
            canonical_id="hacker-news",
            os_family="web",
            command="",
            aliases=("hacker news", "hackernews", "hn"),
            category="web",
            web_host="news.ycombinator.com",
        ),
    )


_LINUX_CATALOG: tuple[AppEntry, ...] = _build_linux_catalog()
_WINDOWS_CATALOG: tuple[AppEntry, ...] = _build_windows_catalog()
_MACOS_CATALOG: tuple[AppEntry, ...] = _build_macos_catalog()
_WEB_CATALOG: tuple[AppEntry, ...] = _build_web_catalog()

_CATALOG_BY_OS: dict[str, tuple[AppEntry, ...]] = {
    "linux": _LINUX_CATALOG,
    "windows": _WINDOWS_CATALOG,
    "macos": _MACOS_CATALOG,
    "web": _WEB_CATALOG,
}


class CrossOsAppCatalog:
    """Curated + dynamically discovered cross-OS app catalog with fuzzy resolution."""

    def __init__(self, os_override: Optional[str] = None) -> None:
        normalized = _normalize_os_family(os_override) if os_override else None
        if normalized in ("linux", "windows", "macos"):
            self.os_family: str = normalized
        else:
            self.os_family = _detect_os_family()
        self._discovered_cache: Optional[list[AppEntry]] = None

    def list_catalog(self, os_family: Optional[str] = None) -> list[AppEntry]:
        """Return curated entries for an OS family, or current OS + web apps if None."""
        if os_family is None:
            return list(_CATALOG_BY_OS.get(self.os_family, ())) + list(_WEB_CATALOG)
        norm = _normalize_os_family(os_family)
        if norm is None or norm not in _CATALOG_BY_OS:
            return []
        return list(_CATALOG_BY_OS[norm])

    def discover_installed(self, refresh: bool = False) -> list[AppEntry]:
        """Discover installed applications on the active OS family."""
        if self._discovered_cache is not None and not refresh:
            return list(self._discovered_cache)

        if self.os_family == "windows":
            discovered = self._discover_windows()
        elif self.os_family == "macos":
            discovered = self._discover_macos()
        else:
            discovered = self._discover_linux()

        self._discovered_cache = self._dedupe_and_enrich(discovered)
        return list(self._discovered_cache)

    def resolve(self, query: str) -> Optional[AppEntry]:
        """Resolve a voice/text query to the best matching AppEntry."""
        matches = self.resolve_all(query, limit=1)
        return matches[0] if matches else None

    def resolve_all(self, query: str, limit: int = 5) -> list[AppEntry]:
        """Return ranked matching AppEntry objects for a query."""
        if limit <= 0:
            return []
        q_norm = _normalize_text(query)
        q_compact = q_norm.replace(" ", "")
        if not q_norm:
            return []

        discovered = self.discover_installed(refresh=False)
        candidates = self._build_search_pool(discovered)

        # Build lookup maps for difflib close matching across normalized & compact forms
        scored: dict[tuple[str, str], tuple[float, AppEntry]] = {}
        key_to_entries: dict[str, list[tuple[int, AppEntry]]] = {}

        for priority, entry in candidates:
            best_score = self._score_entry(q_norm, q_compact, entry, priority)
            dedupe_key = (entry.os_family, entry.canonical_id)
            prev = scored.get(dedupe_key)
            if best_score > 0 and (prev is None or best_score > prev[0]):
                scored[dedupe_key] = (best_score, entry)

            for raw_key in (entry.name, entry.canonical_id.replace("-", " "), *entry.aliases):
                nk = _normalize_text(raw_key)
                if nk:
                    key_to_entries.setdefault(nk, []).append((priority, entry))
                ck = nk.replace(" ", "")
                if ck and ck != nk:
                    key_to_entries.setdefault(ck, []).append((priority, entry))

        # Fuzzy close matching fallback (cutoff=0.72 per spec)
        all_keys = list(key_to_entries.keys())
        close_norm = difflib.get_close_matches(q_norm, all_keys, n=12, cutoff=0.72)
        close_compact = (
            difflib.get_close_matches(q_compact, all_keys, n=12, cutoff=0.72)
            if q_compact != q_norm
            else []
        )
        matched_keys = set(close_norm) | set(close_compact)
        for mk in matched_keys:
            ratio_n = difflib.SequenceMatcher(None, q_norm, mk).ratio()
            ratio_c = difflib.SequenceMatcher(None, q_compact, mk).ratio()
            ratio = max(ratio_n, ratio_c)
            if ratio < 0.72:
                continue
            for priority, entry in key_to_entries.get(mk, ()):
                fuzzy_score = 400.0 + (ratio * 250.0) + priority
                dedupe_key = (entry.os_family, entry.canonical_id)
                prev = scored.get(dedupe_key)
                if prev is None or fuzzy_score > prev[0]:
                    scored[dedupe_key] = (fuzzy_score, entry)

        ranked = sorted(
            scored.values(),
            key=lambda pair: (-pair[0], pair[1].name.lower()),
        )
        return [entry for _, entry in ranked[:limit]]

    # ------------------------------------------------------------------
    # Scoring & Search Pool Helpers
    # ------------------------------------------------------------------

    def _build_search_pool(self, discovered: list[AppEntry]) -> list[tuple[int, AppEntry]]:
        """Assemble ranked candidate list across discovered, curated, web, and other OS."""
        pool: list[tuple[int, AppEntry]] = []
        # Highest priority: live discovered installed apps on active OS
        for entry in discovered:
            pool.append((40, entry))
        # Second: curated catalog on active OS
        for entry in _CATALOG_BY_OS.get(self.os_family, ()):
            pool.append((30, entry))
        # Third: web-app shortcuts
        for entry in _WEB_CATALOG:
            pool.append((20, entry))
        # Fourth: other OS curated catalogs (enables cross-OS queries like "safari"/"notepad")
        for other_os, entries in _CATALOG_BY_OS.items():
            if other_os in (self.os_family, "web"):
                continue
            for entry in entries:
                pool.append((10, entry))
        return pool

    def _score_entry(
        self,
        q_norm: str,
        q_compact: str,
        entry: AppEntry,
        priority: int,
    ) -> float:
        name_norm = _normalize_text(entry.name)
        name_compact = name_norm.replace(" ", "")
        cid_norm = _normalize_text(entry.canonical_id.replace("-", " "))
        cid_compact = cid_norm.replace(" ", "")

        # Exact normalized matches
        if q_norm == name_norm:
            return 1000.0 + priority
        if q_norm == cid_norm:
            return 980.0 + priority

        best = 0.0
        name_tokens = name_norm.split()
        in_name_bonus = 25.0 if (len(q_norm) >= 2 and q_norm in name_tokens) else 0.0
        exe_tok = _extract_executable_token(entry.command)
        exe_base = Path(exe_tok).name.lower() if exe_tok else ""
        exe_bonus = 15.0 if (exe_base and q_compact == _compact_text(exe_base)) else 0.0

        for alias in entry.aliases:
            a_norm = _normalize_text(alias)
            if not a_norm:
                continue
            if q_norm == a_norm:
                return 960.0 + priority + in_name_bonus + exe_bonus
            a_compact = a_norm.replace(" ", "")
            if q_compact and q_compact == a_compact:
                best = max(best, 920.0 + priority + in_name_bonus + exe_bonus)
            elif len(q_norm) >= 3 and a_norm.startswith(q_norm):
                best = max(best, 760.0 + priority - min(len(a_norm) - len(q_norm), 25) * 1.5)
            elif len(q_norm) >= 4 and q_norm in a_norm.split():
                best = max(best, 740.0 + priority)

        # Compact exact match on name / canonical id
        if q_compact and (q_compact == name_compact or q_compact == cid_compact):
            best = max(best, 930.0 + priority)

        # Word-boundary / prefix / substring matches on name
        if len(q_norm) >= 3:
            if name_norm.startswith(q_norm):
                best = max(best, 800.0 + priority - min(len(name_norm) - len(q_norm), 30) * 1.5)
            elif q_norm in name_tokens:
                best = max(best, 780.0 + priority)
            elif len(q_norm) >= 4 and q_norm in name_norm:
                best = max(best, 700.0 + priority)

        return best

    def _dedupe_and_enrich(self, discovered: list[AppEntry]) -> list[AppEntry]:
        """Deduplicate discovered apps and enrich matches with curated aliases/ids."""
        curated = _CATALOG_BY_OS.get(self.os_family, ())
        curated_by_name: dict[str, AppEntry] = {}
        curated_by_exe: dict[str, AppEntry] = {}
        for c in curated:
            curated_by_name[_normalize_text(c.name)] = c
            curated_by_name[_normalize_text(c.canonical_id.replace("-", " "))] = c
            exe = _extract_executable_token(c.command)
            if exe:
                curated_by_exe[Path(exe).name.lower()] = c

        merged: dict[tuple[str, str], AppEntry] = {}
        for entry in discovered:
            norm_name = _normalize_text(entry.name)
            exe = _extract_executable_token(entry.command)
            exe_base = Path(exe).name.lower() if exe else ""

            match = curated_by_name.get(norm_name) or (
                curated_by_exe.get(exe_base) if exe_base else None
            )
            final_entry = _merge_app_entries(match, entry) if match else entry
            key = (final_entry.os_family, final_entry.canonical_id)
            if key not in merged:
                merged[key] = final_entry

        return list(merged.values())

    # ------------------------------------------------------------------
    # Platform Discovery Backends (mockable for tests)
    # ------------------------------------------------------------------

    def _linux_desktop_dirs(self) -> list[Path]:
        home = Path.home()
        return [
            home / ".local" / "share" / "applications",
            Path("/var/lib/snapd/desktop/applications"),
            home / ".local" / "share" / "flatpak" / "exports" / "share" / "applications",
            Path("/var/lib/flatpak/exports/share/applications"),
            Path("/usr/share/applications"),
            Path("/usr/local/share/applications"),
        ]

    def _discover_linux(self) -> list[AppEntry]:
        results: list[AppEntry] = []
        seen_ids: set[str] = set()

        for directory in self._linux_desktop_dirs():
            if not directory.is_dir():
                continue
            try:
                desktop_files = sorted(directory.glob("*.desktop"))
            except OSError:
                continue
            for path in desktop_files:
                entry = self._parse_desktop_file(path)
                if entry is None:
                    continue
                if entry.canonical_id in seen_ids:
                    continue
                seen_ids.add(entry.canonical_id)
                results.append(entry)

        # Fallback: verify curated Linux binaries on $PATH via shutil.which
        for curated in _LINUX_CATALOG:
            exe = _extract_executable_token(curated.command)
            if exe and shutil.which(exe):
                results.append(curated)

        return results

    def _parse_desktop_file(self, path: Path) -> Optional[AppEntry]:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None

        in_main_section = False
        fields: dict[str, str] = {}
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_main_section = line == "[Desktop Entry]"
                continue
            if not in_main_section or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            # Skip localized variants like Name[fr]
            if "[" in key:
                continue
            if key not in fields:
                fields[key] = val.strip()

        entry_type = fields.get("Type", "Application")
        if entry_type and entry_type != "Application":
            return None
        if fields.get("NoDisplay", "").lower() == "true":
            return None
        if fields.get("Hidden", "").lower() == "true":
            return None

        name = fields.get("Name", "").strip()
        raw_exec = fields.get("Exec", "").strip()
        if not name or not raw_exec:
            return None

        command = _clean_desktop_exec(raw_exec)
        if not command:
            return None

        categories = fields.get("Categories", "")
        is_browser = _looks_like_browser(name, categories)
        category = _infer_category(categories, name, is_browser)

        keywords = [
            kw.strip()
            for kw in fields.get("Keywords", "").split(";")
            if kw.strip()
        ]
        generic_name = fields.get("GenericName", "").strip()
        stem = path.stem.replace("_", " ").replace(".", " ")
        aliases = _dedupe_aliases((name, generic_name, stem, *keywords[:8]))

        return AppEntry(
            name=name,
            canonical_id=_slugify(name),
            os_family="linux",
            command=command,
            aliases=aliases,
            category=category,
            is_browser=is_browser,
        )

    def _discover_windows(self) -> list[AppEntry]:
        results: list[AppEntry] = []

        # 1. Start Menu .lnk folders
        start_dirs: list[Path] = []
        program_data = os.environ.get("PROGRAMDATA")
        app_data = os.environ.get("APPDATA")
        if program_data:
            start_dirs.append(
                Path(program_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            )
        if app_data:
            start_dirs.append(
                Path(app_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            )

        for root in start_dirs:
            if not root.is_dir():
                continue
            try:
                lnk_files = list(root.rglob("*.lnk"))
            except OSError:
                continue
            for lnk in lnk_files:
                app_name = lnk.stem.strip()
                if not app_name:
                    continue
                is_browser = _looks_like_browser(app_name)
                results.append(
                    AppEntry(
                        name=app_name,
                        canonical_id=_slugify(app_name),
                        os_family="windows",
                        command=str(lnk),
                        aliases=_dedupe_aliases((app_name,)),
                        category="browser" if is_browser else "application",
                        is_browser=is_browser,
                    )
                )

        # 2. Registry App Paths (when winreg is available on Windows)
        try:
            import winreg  # type: ignore[import-not-found]

            reg_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
            for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(hive, reg_path) as key:
                        count = winreg.QueryInfoKey(key)[0]
                        for i in range(count):
                            sub_name = winreg.EnumKey(key, i)
                            try:
                                with winreg.OpenKey(key, sub_name) as sub_key:
                                    exe_path, _ = winreg.QueryValueEx(sub_key, None)
                            except OSError:
                                continue
                            if not exe_path:
                                continue
                            clean_name = Path(sub_name).stem.replace("_", " ").strip()
                            if not clean_name:
                                continue
                            is_browser = _looks_like_browser(clean_name)
                            results.append(
                                AppEntry(
                                    name=clean_name,
                                    canonical_id=_slugify(clean_name),
                                    os_family="windows",
                                    command=str(exe_path),
                                    aliases=_dedupe_aliases((clean_name, sub_name)),
                                    category="browser" if is_browser else "application",
                                    is_browser=is_browser,
                                )
                            )
                except OSError:
                    continue
        except ImportError:
            pass

        # 3. Get-StartApps via PowerShell (Windows only, safely guarded)
        if sys.platform.startswith("win") or shutil.which("powershell"):
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.run(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        "Get-StartApps | ConvertTo-Json -Compress",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                    creationflags=creationflags,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    payload = json.loads(proc.stdout)
                    items = payload if isinstance(payload, list) else [payload]
                    for item in items:
                        if not isinstance(item, dict):
                            continue
                        app_name = str(item.get("Name", "")).strip()
                        app_id = str(item.get("AppID", "")).strip()
                        if not app_name or not app_id:
                            continue
                        is_browser = _looks_like_browser(app_name)
                        results.append(
                            AppEntry(
                                name=app_name,
                                canonical_id=_slugify(app_name),
                                os_family="windows",
                                command=f"explorer.exe shell:AppsFolder\\{app_id}",
                                aliases=_dedupe_aliases((app_name,)),
                                category="browser" if is_browser else "application",
                                is_browser=is_browser,
                            )
                        )
            except (OSError, subprocess.SubprocessError, ValueError):
                pass

        # 4. Fallback: check $PATH for curated Windows executables
        for curated in _WINDOWS_CATALOG:
            exe = _extract_executable_token(curated.command)
            if exe and shutil.which(exe):
                results.append(curated)

        return results

    def _macos_app_dirs(self) -> list[Path]:
        return [
            Path("/Applications"),
            Path("/System/Applications"),
            Path("/System/Applications/Utilities"),
            Path.home() / "Applications",
        ]

    def _discover_macos(self) -> list[AppEntry]:
        results: list[AppEntry] = []
        seen_names: set[str] = set()

        for root in self._macos_app_dirs():
            if not root.is_dir():
                continue
            try:
                candidates = list(root.glob("*.app"))
                # Also scan one directory level deeper (e.g. Utilities/ or Setapp/)
                for child in root.iterdir():
                    if child.is_dir() and not child.name.endswith(".app"):
                        candidates.extend(child.glob("*.app"))
            except OSError:
                continue

            for app_bundle in sorted(candidates):
                app_name = app_bundle.stem.strip()
                if not app_name:
                    continue
                norm = _normalize_text(app_name)
                if norm in seen_names:
                    continue
                seen_names.add(norm)
                is_browser = _looks_like_browser(app_name)
                results.append(
                    AppEntry(
                        name=app_name,
                        canonical_id=_slugify(app_name),
                        os_family="macos",
                        command=f'open -a "{app_name}"',
                        aliases=_dedupe_aliases((app_name,)),
                        category="browser" if is_browser else "application",
                        is_browser=is_browser,
                    )
                )

        # Fallback: check $PATH for curated macOS commands
        for curated in _MACOS_CATALOG:
            exe = _extract_executable_token(curated.command)
            if exe and exe != "open" and shutil.which(exe):
                results.append(curated)

        return results


__all__ = ["AppEntry", "CrossOsAppCatalog"]
