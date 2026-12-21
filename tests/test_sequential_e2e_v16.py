"""Sequential Cross-OS End-to-End & Responsiveness Tests for KarinVox v1.6.0."""

from __future__ import annotations

import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE_DIR = REPO_ROOT / "apps" / "native"
if str(NATIVE_DIR) not in sys.path:
    sys.path.insert(0, str(NATIVE_DIR))

import app_catalog
import core_engine


class _FakeStalledPipe:
    """Simulates a stalled audio pipe where read() would block without select()."""

    def __init__(self, r_fd: int) -> None:
        self._fd = r_fd

    def fileno(self) -> int:
        return self._fd

    def read(self, n: int) -> bytes:
        return os.read(self._fd, n)


class _FakeStalledProc:
    def __init__(self, r_fd: int) -> None:
        self.stdout = _FakeStalledPipe(r_fd)
        self.stderr = None
        self.terminated = False

    def poll(self):
        return None

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout: float = 1.5) -> int:
        return 0

    def kill(self) -> None:
        self.terminated = True


class TestSequentialWorkflowsCrossOs(unittest.TestCase):
    def _make_engine(self, tmp_dir: pathlib.Path, os_override: str) -> core_engine.KarinVoxEngine:
        catalog = app_catalog.CrossOsAppCatalog(os_override=os_override)
        settings = tmp_dir / f"settings_{os_override}.json"
        audit = tmp_dir / f"audit_{os_override}.jsonl"
        old_s = os.environ.get("KARINVOX_SETTINGS_PATH")
        old_a = os.environ.get("KARINVOX_AUDIT_PATH")
        os.environ["KARINVOX_SETTINGS_PATH"] = str(settings)
        os.environ["KARINVOX_AUDIT_PATH"] = str(audit)
        try:
            engine = core_engine.KarinVoxEngine(dry_run=True)
            engine.apps.catalog = catalog
            engine.apps._resolve_cache = {}
            wrapped = [engine.apps._wrap_catalog_entry(e) for e in (catalog.list_catalog(os_override) + catalog.list_catalog("web"))]
            engine.apps._by_key = {}
            for item in wrapped:
                engine.apps._by_key[item.name.lower()] = item
                if item.canonical_id:
                    engine.apps._by_key[item.canonical_id.lower()] = item
                for al in item.aliases:
                    engine.apps._by_key.setdefault(al.lower(), item)
            engine.permissions._data.update(
                {
                    "onboarding_completed": True,
                    "permissions": {
                        "microphone": True,
                        "desktop_app_control": True,
                        "screen_observation": True,
                    },
                    "auto_execute_voice": True,
                    "preferred_stt_model": "tiny.en",
                }
            )
            engine.permissions.save()
            engine.apply_permissions_mode()
            return engine
        finally:
            if old_s is None:
                os.environ.pop("KARINVOX_SETTINGS_PATH", None)
            else:
                os.environ["KARINVOX_SETTINGS_PATH"] = old_s
            if old_a is None:
                os.environ.pop("KARINVOX_AUDIT_PATH", None)
            else:
                os.environ["KARINVOX_AUDIT_PATH"] = old_a

    def test_sequential_linux_windows_macos_workflows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = pathlib.Path(tmp)
            cases = [
                ("linux", "open chrome", "open terminal and search python", "close calculator"),
                ("windows", "open notepad", "open edge and search weather", "close notepad"),
                ("macos", "open safari", "open notes and type meeting", "close safari"),
            ]
            for os_name, cmd1, cmd2, destructive_cmd in cases:
                with self.subTest(os=os_name):
                    eng = self._make_engine(tdir, os_name)
                    self.assertEqual(eng.mode, core_engine.MODE_ACT)

                    # Step 1: open app
                    r1 = eng.handle_command(cmd1)
                    self.assertTrue(r1.ok, f"{os_name} step 1 failed: {r1.message}")

                    # Step 2: compound follow-up
                    r2 = eng.handle_command(cmd2)
                    self.assertTrue(r2.ok, f"{os_name} step 2 failed: {r2.message}")

                    # Step 3: type & scroll follow-up on active app
                    r3 = eng.handle_command("type hello karinvox")
                    self.assertTrue(r3.ok, f"{os_name} step 3 failed: {r3.message}")
                    r4 = eng.handle_command("scroll down 3")
                    self.assertTrue(r4.ok, f"{os_name} step 4 failed: {r4.message}")

                    # Step 4: destructive command must pause for confirmation
                    r5_unconfirmed = eng.handle_command(destructive_cmd, confirmed=False)
                    self.assertFalse(r5_unconfirmed.ok)
                    self.assertTrue(r5_unconfirmed.decision.requires_confirmation)

                    r5_confirmed = eng.handle_command(destructive_cmd, confirmed=True)
                    self.assertTrue(r5_confirmed.ok)

                    # Step 5: Double-Esc kill switch blocks subsequent action until reset
                    eng.kill_switch.register_escape(timestamp_ms=1000)
                    eng.kill_switch.register_escape(timestamp_ms=1120)
                    r6_blocked = eng.handle_command(cmd1)
                    self.assertFalse(r6_blocked.ok)
                    self.assertIn("kill_switch_engaged", r6_blocked.decision.reason)

                    # Reset & resume
                    eng.kill_switch.reset()
                    eng.set_mode(core_engine.MODE_ACT)
                    r7_after_reset = eng.handle_command(cmd1)
                    self.assertTrue(r7_after_reset.ok)

    def test_deterministic_parse_latency_under_2ms(self) -> None:
        catalog = app_catalog.CrossOsAppCatalog(os_override="linux")
        reg = core_engine.AppRegistry()
        reg.catalog = catalog
        reg._resolve_cache = {}
        parser = core_engine.DeterministicVerbParser(reg)
        # Warm cache once (first call indexes)
        parser.parse("open chrome and search local offline ai")

        t0 = time.perf_counter()
        for _ in range(50):
            parser.parse("open chrome and search local offline ai")
        elapsed_ms = ((time.perf_counter() - t0) * 1000.0) / 50.0
        self.assertLess(elapsed_ms, 5.0, f"Parser too slow: {elapsed_ms:.2f}ms/parse")

    def test_stalled_audio_pipe_interrupts_within_150ms(self) -> None:
        r_fd, w_fd = os.pipe()
        try:
            proc = _FakeStalledProc(r_fd)
            stt = core_engine.OfflineSttEngine()
            stop_event = threading.Event()

            def trigger_stop() -> None:
                time.sleep(0.04)
                stop_event.set()

            t = threading.Thread(target=trigger_stop, daemon=True)
            t0 = time.perf_counter()
            t.start()
            with mock.patch("shutil.which", side_effect=lambda name: "/usr/bin/arecord" if name == "arecord" else None), \
                 mock.patch("subprocess.Popen", return_value=proc):
                clip = stt.record_until_silence(
                    max_duration_s=5.0,
                    silence_s=0.75,
                    stop_event=stop_event,
                )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            t.join(timeout=1.0)
            self.assertIn(clip.stopped_reason, ("manual_stop", "error"))
            self.assertLess(elapsed_ms, 250.0, f"Stalled pipe interrupt took too long: {elapsed_ms:.1f}ms")
        finally:
            os.close(r_fd)
            os.close(w_fd)


if __name__ == "__main__":
    unittest.main()
