/**
 * LocalDive v1.1 — Real Offline Live Mic & Voice Activity Tester.
 *
 * Classic IIFE exposing window.LocalDiveVoiceTester (mirrors ipc-bridge.js).
 * Uses browser Web Audio API (getUserMedia + AnalyserNode + MediaRecorder)
 * and the local loopback companion server (/api/audio/*, /api/stt/transcribe).
 * Strictly offline: zero Web Speech API cloud calls, zero fake transcripts.
 */
(function (global) {
  "use strict";

  class VoiceTester {
    constructor(onUpdate) {
      this.onUpdate = typeof onUpdate === "function" ? onUpdate : function () {};
      this.stream = null;
      this.audioCtx = null;
      this.analyser = null;
      this.recorder = null;
      this.chunks = [];
      this.rafId = null;
      this.active = false;
      this.clipUrl = null;
      this.lastWavBase64 = null;
      this.peakDbfs = -96;
      this.voiceDetectedCount = 0;
      this.vadThresholdDbfs = -38;
    }

    _emit(patch) {
      this.onUpdate({
        active: this.active,
        peakDbfs: +this.peakDbfs.toFixed(1),
        clipUrl: this.clipUrl,
        voiceDetected: this.voiceDetectedCount > 0,
        ...patch,
      });
    }

    async startLiveTest() {
      if (this.active) return;
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        this._emit({
          status: "ERROR",
          message: "Browser getUserMedia unavailable. Try the Host Mic Test (arecord).",
          rmsDbfs: -96,
          levelPct: 0,
        });
        return;
      }

      try {
        this.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (err) {
        this._emit({
          status: "ERROR",
          message: "Microphone access denied or unavailable: " + (err && err.message ? err.message : String(err)),
          rmsDbfs: -96,
          levelPct: 0,
        });
        return;
      }

      this.active = true;
      this.peakDbfs = -96;
      this.voiceDetectedCount = 0;
      this.chunks = [];
      if (this.clipUrl) {
        URL.revokeObjectURL(this.clipUrl);
        this.clipUrl = null;
      }

      const AudioCtx = global.AudioContext || global.webkitAudioContext;
      this.audioCtx = new AudioCtx();
      const source = this.audioCtx.createMediaStreamSource(this.stream);
      this.analyser = this.audioCtx.createAnalyser();
      this.analyser.fftSize = 1024;
      source.connect(this.analyser);

      if (typeof MediaRecorder !== "undefined") {
        try {
          this.recorder = new MediaRecorder(this.stream);
          this.recorder.ondataavailable = (ev) => {
            if (ev.data && ev.data.size > 0) this.chunks.push(ev.data);
          };
          this.recorder.onstop = () => {
            if (this.chunks.length > 0) {
              const blob = new Blob(this.chunks, { type: this.recorder.mimeType || "audio/webm" });
              this.clipUrl = URL.createObjectURL(blob);
              this._emit({
                status: "CLIP_READY",
                message:
                  this.voiceDetectedCount > 0
                    ? "Voice detected! Peak " + this.peakDbfs.toFixed(1) + " dBFS. Play back your clip below."
                    : "Recording finished (low/no speech detected, peak " + this.peakDbfs.toFixed(1) + " dBFS).",
                clipUrl: this.clipUrl,
                levelPct: 0,
              });
            }
          };
          this.recorder.start();
        } catch {
          this.recorder = null;
        }
      }

      const buf = new Float32Array(this.analyser.fftSize);
      const tick = () => {
        if (!this.active || !this.analyser) return;
        this.analyser.getFloatTimeDomainData(buf);
        let sumSq = 0;
        let peak = 0;
        for (let i = 0; i < buf.length; i += 1) {
          const v = buf[i];
          const a = Math.abs(v);
          if (a > peak) peak = a;
          sumSq += v * v;
        }
        const rms = Math.sqrt(sumSq / buf.length);
        const rmsDbfs = 20 * Math.log10(Math.max(rms, 1e-5));
        const peakDbfs = 20 * Math.log10(Math.max(peak, 1e-5));
        if (peakDbfs > this.peakDbfs) this.peakDbfs = peakDbfs;
        const isVoice = rmsDbfs >= this.vadThresholdDbfs || peakDbfs >= -20;
        if (isVoice) this.voiceDetectedCount += 1;

        const levelPct = Math.max(0, Math.min(100, Math.round(((rmsDbfs + 60) / 60) * 100)));
        this._emit({
          status: isVoice ? "VOICE_DETECTED" : "LISTENING",
          message: isVoice ? "Voice Detected!" : "Listening… speak into your microphone.",
          rmsDbfs: +rmsDbfs.toFixed(1),
          levelPct,
        });

        this.rafId = requestAnimationFrame(tick);
      };
      this.rafId = requestAnimationFrame(tick);
    }

    stopLiveTest() {
      if (!this.active) return;
      this.active = false;
      if (this.rafId) {
        cancelAnimationFrame(this.rafId);
        this.rafId = null;
      }
      if (this.recorder && this.recorder.state !== "inactive") {
        try {
          this.recorder.stop();
        } catch {
          // ignore
        }
      }
      if (this.stream) {
        this.stream.getTracks().forEach((t) => t.stop());
        this.stream = null;
      }
      if (this.audioCtx) {
        this.audioCtx.close().catch(() => {});
        this.audioCtx = null;
      }
      this.analyser = null;
      this._emit({ status: "STOPPED", levelPct: 0 });
    }

    async runHostMicTest(durationSec) {
      const secs = Number(durationSec) > 0 ? Number(durationSec) : 2;
      this._emit({
        status: "RECORDING_HOST",
        message: "Recording " + secs + "s from host microphone via local arecord…",
        levelPct: 28,
      });
      try {
        const resp = await fetch("/api/audio/record", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ duration_s: secs }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.ok) {
          this._emit({
            status: "ERROR",
            message: (data && data.message) || "Host microphone capture unavailable.",
            levelPct: 0,
          });
          return data;
        }
        const m = data.metrics;
        this.peakDbfs = m.peak_dbfs;
        if (m.voice_detected) this.voiceDetectedCount += 1;
        this.lastWavBase64 = data.wav_base64 || null;
        if (data.wav_base64) {
          const bin = atob(data.wav_base64);
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
          if (this.clipUrl) URL.revokeObjectURL(this.clipUrl);
          this.clipUrl = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
        }
        const levelPct = Math.max(0, Math.min(100, Math.round(((m.rms_dbfs + 60) / 60) * 100)));
        this._emit({
          status: m.voice_detected ? "VOICE_DETECTED" : "CLIP_READY",
          message: m.voice_detected
            ? "Voice Detected! (RMS " + m.rms_dbfs + " dBFS, Peak " + m.peak_dbfs + " dBFS)"
            : "Captured " + m.duration_s + "s clip (low/no speech, RMS " + m.rms_dbfs + " dBFS).",
          rmsDbfs: m.rms_dbfs,
          levelPct,
          clipUrl: this.clipUrl,
        });
        return data;
      } catch (err) {
        this._emit({
          status: "ERROR",
          message: "Loopback companion server unavailable: " + (err && err.message ? err.message : String(err)),
          levelPct: 0,
        });
        return { ok: false };
      }
    }

    async fetchAudioDevices() {
      try {
        const resp = await fetch("/api/audio/devices", { cache: "no-store" });
        if (resp.ok) return await resp.json();
      } catch {
        // ignore
      }
      return { count: 0, devices: [], note: "Companion server offline." };
    }

    async checkOfflineStt() {
      try {
        const resp = await fetch("/api/stt/transcribe", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(this.lastWavBase64 ? { wav_base64: this.lastWavBase64 } : {}),
        });
        return await resp.json();
      } catch (err) {
        return { ok: false, message: "No offline STT model loaded yet." };
      }
    }
  }

  global.LocalDiveVoiceTester = VoiceTester;
})(typeof window !== "undefined" ? window : globalThis);
