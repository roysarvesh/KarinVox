# KarinVox v1.6.0 — X (Twitter) Launch Assets

---

## 1. Short Hook Post (Ready to Copy-Paste)

> Desktop AI agents shouldn’t need a cloud subscription or stream your screen to someone else’s servers.
>
> Today we’re releasing **KarinVox v1.6.0** — an open-source, 100% offline screen-and-voice desktop agent (inspired by Opensky, alternative to OpenAI Skydive).
>
> - Zero internet, zero telemetry
> - Native PyQt5 Command Bar (`640px`) + local `tiny.en`
> - `0.75s` VAD auto-stop & compound app actions across 264 apps
> - `Double-Esc <= 400ms` kill switch + local `~/.localdive/audit.jsonl`
>
> MIT / Apache-2.0 on GitHub: `github.com/roysarvesh/KarinVox`

---

## 2. X Article

# KarinVox v1.6.0: A 100% Offline Desktop Screen-and-Voice Agent

Most desktop AI agents ask for a bad trade: give them continuous access to your screen, microphone, and active windows, route everything through cloud APIs, and pay a recurring subscription for the privilege.

**KarinVox v1.6.0** takes the opposite approach. Inspired by Opensky and built as an open-source alternative to OpenAI Skydive, KarinVox runs **100% offline** on your machine—with **zero internet** and **zero telemetry**.

---

### Built as a Native Desktop Utility, Not a Browser Wrapper

KarinVox ships as a lightweight, native **PyQt5 floating Command Bar** (`640px` fixed width) anchored to your system tray.

- **Local voice, pre-warmed:** `tiny.en` is pre-warmed locally so there is no cold-start cloud handshake when you trigger voice input.
- **0.75s VAD auto-stop:** Click `Speak`, say `"Open whatsapp"`, and Voice Activity Detection automatically stops after `0.75s` of silence—launching `/snap/bin/whatsapp-linux-app` directly with **zero yellow bounding-box clutter**.
- **Clean session resets:** Hit `New` (`Ctrl+N`) to clear context and immediately chain a compound command like `"Open chrome and search offline AI"`.

---

### Works Across Your Real App Ecosystem

Desktop workflows are messy—especially on Linux, where apps live across package managers. KarinVox `v1.6.0` resolves commands across **264 curated + live-discovered applications**, supporting:

- **Linux / Ubuntu (Verified Live):** APT, Snap, and Flatpak
- **Windows (Open Beta):** Start Menu, Registry, and `Get-StartApps`
- **macOS (Open Beta):** `/Applications`, `/System/Applications`, and `~/Applications`

---

### Safety and Auditability by Design

Giving an agent control over your desktop requires hard guardrails that live locally, not in a remote policy server:

- **`DESTRUCTIVE_CONFIRM` modal:** High-impact actions like `"Close calculator"` pause for explicit user confirmation before executing.
- **`Double-Esc <= 400ms` kill switch:** Tap `Esc` twice within `400ms` to immediately halt execution.
- **`PromptInjectionFirewall` & `PrivacyCurtain`:** Built-in local defenses against untrusted on-screen content and sensitive window exposure.
- **Local audit log:** Every action is recorded locally at `~/.localdive/audit.jsonl`—never uploaded anywhere.

---

### Open-Source and Ready to Install

KarinVox `v1.6.0` is dual-licensed under **MIT / Apache-2.0** with turnkey installers for **Linux, Windows, and macOS**.

- **Source & Installers:** `github.com/roysarvesh/KarinVox`

If you want a fast, inspectable, offline-first desktop agent that stays on your hardware, give `v1.6.0` a spin and open an issue with what you build.
