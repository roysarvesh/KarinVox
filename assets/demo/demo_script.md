# KarinVox v1.6.0 — 60-Second Demo Video Script

- **Target Runtime:** `00:00–01:00` (60 seconds, 6 scenes)
- **Voiceover Word Count:** ~134 words (natural speaking pace)
- **Recording Target:** Native KarinVox `v1.6.0` PyQt5 desktop app (offline, air-gapped / Wi-Fi off indicator visible if possible)

---

## Scene 1 (`00:00–00:08`) — The Hook: Zero Cloud, Zero Telemetry
- **On-Screen Visual Cues:**
  - Split or quick contrast card: "Cloud agents (Skydive): cloud APIs + subscriptions" -> cut to clean desktop with Wi-Fi/network disconnected.
  - Lower-third title card: **KarinVox `v1.6.0` — 100% Offline Desktop Agent** (inspired by Opensky, open-source alternative to OpenAI Skydive).
- **Voiceover:**
  > Cloud desktop agents want your screen, your voice, and a monthly subscription. KarinVox v1.6.0 runs 100% offline, with zero internet and zero telemetry.

---

## Scene 2 (`00:08–00:18`) — Native PyQt5 Command Bar & Local Warm-Up
- **On-Screen Visual Cues:**
  - Click the KarinVox system tray icon (or hotkey) to summon the floating native PyQt5 Command Bar (`640px` fixed width).
  - Subtle callout pointing to local `tiny.en` status: pre-warmed in memory, ready immediately.
- **Voiceover:**
  > Launch the native PyQt5 Command Bar from your system tray: 640 pixels wide, with tiny.en pre-warmed locally and zero cloud round-trips.

---

## Scene 3 (`00:18–00:30`) — Voice-to-Action Without Visual Clutter
- **On-Screen Visual Cues:**
  - Cursor clicks **`Speak`** on the Command Bar.
  - Mic waveform/status listens as user says: `"Open whatsapp"`.
  - After **`0.75s`** of silence, VAD auto-stops recording and immediately launches `/snap/bin/whatsapp-linux-app`.
  - Callout: *Zero yellow bounding-box clutter.*
- **Voiceover:**
  > Click Speak and say, "Open WhatsApp." After 0.75 seconds of silence, VAD auto-stops and launches the native Snap app immediately, without yellow box clutter.

---

## Scene 4 (`00:30–00:42`) — Reset & Compound Cross-Platform Execution
- **On-Screen Visual Cues:**
  - Click **`New`** (or press `Ctrl+N`) to cleanly reset the Command Bar state.
  - Enter/speak compound command: `"Open chrome and search offline AI"`.
  - Chrome launches and navigates to the search query; brief overlay notes **`264` curated + live-discovered apps** across **Linux/Ubuntu (APT + Snap + Flatpak), Windows, and macOS**.
- **Voiceover:**
  > Hit New or Ctrl+N to reset, then run a compound command: "Open Chrome and search offline AI." KarinVox resolves across 264 curated and live-discovered apps.

---

## Scene 5 (`00:42–00:52`) — Safety by Design
- **On-Screen Visual Cues:**
  - Trigger `"Close calculator"` -> **`DESTRUCTIVE_CONFIRM`** modal pops up before execution.
  - Quick visual flash of the safety stack:
    - **`Double-Esc <= 400ms`** hardware kill switch
    - **`PromptInjectionFirewall`** & **`PrivacyCurtain`**
    - Terminal/file preview showing local-only **`~/.localdive/audit.jsonl`**
- **Voiceover:**
  > Safety is built in: "Close calculator" triggers a destructive confirmation modal, Double-Esc kills execution within 400 milliseconds, and every action logs locally.

---

## Scene 6 (`00:52–01:00`) — Open-Source CTA
- **On-Screen Visual Cues:**
  - End card with GitHub repo **`github.com/roysarvesh/KarinVox`** (`MIT / Apache-2.0`).
  - Turnkey installer badges: **Linux (Verified) · Windows & macOS (Open Beta)**.
- **Voiceover:**
  > KarinVox is open-source under MIT and Apache-2.0 on GitHub, verified on Linux with Open Beta installers for Windows and macOS.
