"""Headless verification tests for KarinVox v1.4.0 native PyQt5 desktop app."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_PATH = REPO_ROOT / "apps" / "native" / "karinvox_app.py"


class TestNativeDesktopApp(unittest.TestCase):
    def test_native_app_files_exist(self) -> None:
        self.assertTrue((REPO_ROOT / "apps" / "native" / "core_engine.py").is_file())
        self.assertTrue((REPO_ROOT / "apps" / "native" / "overlay_window.py").is_file())
        self.assertTrue(APP_PATH.is_file())
        self.assertTrue((REPO_ROOT / "apps" / "native" / "README.md").is_file())
        self.assertTrue((REPO_ROOT / "scripts" / "launch_karinvox.sh").is_file())
        self.assertTrue((REPO_ROOT / "packaging" / "karinvox.desktop").is_file())

    def test_headless_self_test_passes_with_safety_gates_and_fixed_width(self) -> None:
        env = os.environ.copy()
        env.pop("DISPLAY", None)
        env["QT_QPA_PLATFORM"] = "offscreen"
        proc = subprocess.run(
            [sys.executable, str(APP_PATH), "--self-test"],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, f"self-test failed: {proc.stderr}\n{proc.stdout}")
        data = json.loads(proc.stdout)
        self.assertEqual(data.get("self_test"), "PASS")
        self.assertTrue(data.get("air_gapped"))
        checks = data.get("checks", {})
        for key in (
            "defaults",
            "permissions_persistence",
            "app_discovery",
            "deterministic_verbs_point_only",
            "real_action_verbs",
            "destructive_confirm_gate",
            "prompt_injection_firewall",
            "kill_switch_double_esc",
            "privacy_curtain",
            "wav_metrics_stub",
            "flight_recorder",
            "tiny_en_cached",
            "fixed_width_layout_500_chars",
        ):
            self.assertTrue(checks.get(key, {}).get("pass"), f"check failed: {key}")

        layout_check = checks["fixed_width_layout_500_chars"]
        self.assertLessEqual(layout_check["width_px"], 640)
        self.assertTrue(layout_check["horizontal_scrollbar_off"])
        self.assertGreater(checks["app_discovery"]["desktop_apps_found"], 0)


if __name__ == "__main__":
    unittest.main()
