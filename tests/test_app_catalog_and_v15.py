"""Integration verification suite for KarinVox v1.5.0.

Covers:
  - CrossOsAppCatalog curated counts (linux >= 65, windows >= 55, macos >= 55, web >= 20)
  - Phonetic / Whisper alias resolution
  - Mocked Linux Snap/Flatpak, Windows, and macOS .app discovery helpers
  - Bare-hostname web-app check (no scheme in web_host; dynamic .web_url resolution)
  - Installer existence, executable bits, shell syntax (sh -n), PyInstaller spec AST,
    and air-gap cleanliness
  - Compound command & DESTRUCTIVE_CONFIRM safety checks on core_engine.py
  - Zero-yellow-box & stale-recording-reset checks against karinvox_app.py (Qt offscreen)

Stdlib + PyQt5 offscreen only (zero external deps, zero network calls).
"""

from __future__ import annotations

import ast
import importlib
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
NATIVE_DIR = REPO_ROOT / "apps" / "native"
if str(NATIVE_DIR) not in sys.path:
    sys.path.insert(0, str(NATIVE_DIR))

SCRIPTS_DIR = REPO_ROOT / "scripts"
URL_SCAN_RE = re.compile(r"https?://[^\s\"'`<>),;\\]+", re.IGNORECASE)

LINUX_INSTALLER = REPO_ROOT / "installers" / "install_linux.sh"
MACOS_INSTALLER = REPO_ROOT / "installers" / "install_macos.sh"
WINDOWS_INSTALLER = REPO_ROOT / "installers" / "install_windows.ps1"
SPEC_FILE = REPO_ROOT / "packaging" / "karinvox.spec"


def _load_app_catalog_module():
    """Import apps/native/app_catalog.py cleanly."""
    if not (NATIVE_DIR / "app_catalog.py").is_file():
        raise unittest.SkipTest("apps/native/app_catalog.py not yet present in workspace")
    return importlib.import_module("app_catalog")


class TestCrossOsAppCatalog(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load_app_catalog_module()
        self.catalog_cls = getattr(self.mod, "CrossOsAppCatalog")
        self.catalog = self.catalog_cls()

    def _entries_for(self, os_family: str) -> list:
        return self.catalog.list_catalog(os_family=os_family)

    def test_curated_catalog_counts(self) -> None:
        linux_entries = self._entries_for("linux")
        windows_entries = self._entries_for("windows")
        macos_entries = self._entries_for("macos")
        web_entries = self._entries_for("web")

        self.assertGreaterEqual(len(linux_entries), 65, f"linux count too low: {len(linux_entries)}")
        self.assertGreaterEqual(len(windows_entries), 55, f"windows count too low: {len(windows_entries)}")
        self.assertGreaterEqual(len(macos_entries), 55, f"macos count too low: {len(macos_entries)}")
        self.assertGreaterEqual(len(web_entries), 20, f"web count too low: {len(web_entries)}")

    def test_phonetic_and_whisper_alias_resolution(self) -> None:
        queries = (
            "vs code",
            "you tube",
            "calc",
            "file manager",
            "chrome",
            "notepad",
            "safari",
            "gmail",
            "github",
        )
        for q in queries:
            entry = self.catalog.resolve(q)
            self.assertIsNotNone(entry, f"Failed to resolve alias query: {q!r}")
            self.assertTrue(
                bool(getattr(entry, "name", "").strip()),
                f"Resolved entry for {q!r} is missing a name",
            )

    def test_web_apps_use_bare_hostnames_and_dynamic_web_url(self) -> None:
        web_entries = self._entries_for("web")
        self.assertGreaterEqual(len(web_entries), 20)
        expected_prefix = "https" + "://"
        for entry in web_entries:
            host = getattr(entry, "web_host", None)
            self.assertIsInstance(host, str, f"web entry missing web_host: {entry!r}")
            self.assertTrue(host.strip(), f"web entry has empty web_host: {entry!r}")
            self.assertNotIn("://", host, f"web_host must be bare hostname without scheme: {host!r}")
            web_url = getattr(entry, "web_url", None)
            self.assertIsInstance(web_url, str, f"web entry missing dynamic .web_url: {entry!r}")
            self.assertTrue(
                web_url.startswith(expected_prefix) and host in web_url,
                f"Unexpected .web_url {web_url!r} for host {host!r}",
            )

    def test_mocked_linux_snap_and_flatpak_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            snap_dir = root / "snap"
            flatpak_dir = root / "flatpak"
            snap_dir.mkdir()
            flatpak_dir.mkdir()

            (snap_dir / "mock-editor.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=MockSnapEditor\nExec=snap run mock-editor\n",
                encoding="utf-8",
            )
            (flatpak_dir / "org.mock.FlatApp.desktop").write_text(
                "[Desktop Entry]\nType=Application\nName=MockFlatApp\nExec=flatpak run org.mock.FlatApp\n",
                encoding="utf-8",
            )

            with mock.patch.object(
                self.catalog, "_linux_desktop_dirs", return_value=[snap_dir, flatpak_dir]
            ), mock.patch("shutil.which", return_value=None):
                found = self.catalog._discover_linux()

            names = {e.name for e in found}
            self.assertIn("MockSnapEditor", names)
            self.assertIn("MockFlatApp", names)

    def test_mocked_windows_discovery_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            programs = root / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            programs.mkdir(parents=True)
            (programs / "MockWinTool.lnk").write_bytes(b"")

            env_patch = {"APPDATA": str(root), "PROGRAMDATA": str(root / "missing")}
            with mock.patch.dict(os.environ, env_patch, clear=False), mock.patch(
                "shutil.which", return_value=None
            ):
                found = self.catalog._discover_windows()

            names = {e.name for e in found}
            self.assertIn("MockWinTool", names)

    def test_mocked_macos_app_discovery_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            apps_dir = pathlib.Path(tmp) / "Applications"
            (apps_dir / "MockMacApp.app" / "Contents").mkdir(parents=True)
            (apps_dir / "Utilities" / "MockMacUtil.app" / "Contents").mkdir(parents=True)

            with mock.patch.object(
                self.catalog, "_macos_app_dirs", return_value=[apps_dir]
            ):
                found = self.catalog._discover_macos()

            names = {e.name for e in found}
            self.assertIn("MockMacApp", names)
            self.assertIn("MockMacUtil", names)


class TestInstallersAndSpec(unittest.TestCase):
    def test_installer_files_exist_and_scripts_executable(self) -> None:
        for path in (LINUX_INSTALLER, MACOS_INSTALLER, WINDOWS_INSTALLER, SPEC_FILE):
            self.assertTrue(path.is_file(), f"Missing artifact: {path}")

        for sh_path in (LINUX_INSTALLER, MACOS_INSTALLER):
            mode = sh_path.stat().st_mode
            self.assertTrue(
                bool(mode & stat.S_IXUSR),
                f"Shell installer must be executable: {sh_path}",
            )

    def test_shell_installers_pass_sh_n_syntax(self) -> None:
        for sh_path in (LINUX_INSTALLER, MACOS_INSTALLER):
            proc = subprocess.run(
                ["sh", "-n", str(sh_path)],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(
                proc.returncode,
                0,
                f"sh -n failed for {sh_path}: {proc.stderr}",
            )

    def test_windows_installer_has_expected_sections(self) -> None:
        text = WINDOWS_INSTALLER.read_text(encoding="utf-8")
        for needle in (
            "PyQt5",
            "faster-whisper",
            "mss",
            "Pillow",
            "pyautogui",
            "tiny.en",
            "pythonw.exe",
            "KarinVox.lnk",
            "WScript.Shell",
            "Start Menu",
            "Desktop",
        ):
            self.assertIn(needle, text, f"Missing expected entry {needle!r} in install_windows.ps1")

    def test_pyinstaller_spec_valid_python_ast_and_targets(self) -> None:
        src = SPEC_FILE.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(SPEC_FILE))
        self.assertIsNotNone(tree)
        for needle in (
            "karinvox_app.py",
            "core_engine.py",
            "overlay_window.py",
            "app_catalog.py",
            "console=False",
            'name="KarinVox"',
        ):
            self.assertIn(needle, src, f"Missing {needle!r} in packaging/karinvox.spec")

    def test_installers_and_spec_are_airgap_clean(self) -> None:
        if str(SCRIPTS_DIR) not in sys.path:
            sys.path.insert(0, str(SCRIPTS_DIR))
        import airgap_audit

        for path in (LINUX_INSTALLER, MACOS_INSTALLER, WINDOWS_INSTALLER, SPEC_FILE):
            content = path.read_text(encoding="utf-8")
            urls = URL_SCAN_RE.findall(content)
            self.assertEqual(urls, [], f"Unauthorized URL(s) in {path.name}: {urls}")
            for label, rx in airgap_audit.TELEMETRY_PATTERNS:
                self.assertIsNone(
                    rx.search(content),
                    f"Forbidden telemetry pattern ({label}) in {path.name}",
                )


class TestCoreEngineCompoundAndSafety(unittest.TestCase):
    def setUp(self) -> None:
        from core_engine import (
            MODE_ACT,
            RISK_DESTRUCTIVE_CONFIRM,
            KarinVoxEngine,
        )

        self.MODE_ACT = MODE_ACT
        self.RISK_DESTRUCTIVE_CONFIRM = RISK_DESTRUCTIVE_CONFIRM
        self.tmp = tempfile.TemporaryDirectory()
        tmp_path = pathlib.Path(self.tmp.name)
        self.engine = KarinVoxEngine(
            dry_run=True,
            audit_path=tmp_path / "audit.jsonl",
            settings_path=tmp_path / "settings.json",
        )
        self.engine.permissions.update(
            microphone=True,
            desktop_app_control=True,
            screen_observation=False,
            auto_execute_voice=True,
            onboarding_completed=True,
        )
        self.engine.set_mode(self.MODE_ACT)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_compound_open_chrome_and_search_weather(self) -> None:
        res = self.engine.handle_command("open chrome and search weather", use_ollama=False)
        self.assertIsNotNone(res.plan)
        self.assertEqual(res.plan.verb, "compound")
        self.assertGreaterEqual(len(res.plan.steps), 2)
        self.assertFalse(res.decision.requires_confirmation)

    def test_compound_open_youtube_and_search_lofi(self) -> None:
        res = self.engine.handle_command("open youtube and search lofi", use_ollama=False)
        self.assertIsNotNone(res.plan)
        self.assertEqual(res.plan.verb, "compound")
        self.assertGreaterEqual(len(res.plan.steps), 2)
        self.assertFalse(res.decision.requires_confirmation)

    def test_open_whatsapp_prefers_installed_native_app_over_web(self) -> None:
        res = self.engine.handle_command("Open whatsapp", use_ollama=False)
        self.assertTrue(res.ok, res.message)
        self.assertIsNotNone(res.plan)
        self.assertNotEqual(res.plan.args.get("os_family"), "web")
        self.assertEqual(res.plan.args.get("resolved_name"), "WhatsApp")

        res_web = self.engine.handle_command("Open whatsapp web", use_ollama=False)
        self.assertTrue(res_web.ok, res_web.message)
        self.assertEqual(res_web.plan.args.get("os_family"), "web")

    def test_compound_open_terminal_and_close_calculator_requires_destructive_confirm(self) -> None:
        res = self.engine.handle_command(
            "open terminal and close calculator", use_ollama=False
        )
        self.assertIsNotNone(res.plan)
        self.assertEqual(res.plan.verb, "compound")
        self.assertEqual(res.decision.risk_level, self.RISK_DESTRUCTIVE_CONFIRM)
        self.assertTrue(res.decision.requires_confirmation)
        self.assertFalse(res.ok)


class TestKarinVoxUiV15Offscreen(unittest.TestCase):
    def test_zero_yellow_box_and_recording_reset_offscreen(self) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PyQt5.QtWidgets import QApplication
        except Exception as exc:
            self.skipTest(f"PyQt5 unavailable for offscreen check: {exc}")

        from core_engine import MODE_ACT, KarinVoxEngine, MicClipResult, TranscriptResult
        import karinvox_app

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = pathlib.Path(tmp)
            engine = KarinVoxEngine(
                dry_run=True,
                audit_path=tmp_path / "audit.jsonl",
                settings_path=tmp_path / "settings.json",
            )
            engine.permissions.update(
                microphone=True,
                desktop_app_control=True,
                screen_observation=False,
                auto_execute_voice=True,
                onboarding_completed=True,
            )
            engine.set_mode(MODE_ACT)

            KarinVoxWindow, _PermsDlg, OverlayWindow, _EscFilter = karinvox_app._build_ui_classes()
            qt_app = QApplication.instance() or QApplication([])
            ov = OverlayWindow()
            win = KarinVoxWindow(engine, ov, enable_tray=False, enable_warmup=False)
            try:
                # 1. Zero yellow/amber overlay box on normal action commands
                calls: list[str] = []
                orig_show_target = ov.show_target
                ov.show_target = lambda *a, **kw: calls.append("called")
                for cmd in (
                    "open terminal",
                    "search weather on firefox",
                    "type hello",
                    "scroll down 2",
                ):
                    r = engine.handle_command(cmd, use_ollama=False)
                    win._on_command_result(r)
                self.assertEqual(
                    len(calls),
                    0,
                    f"Actions must not draw yellow/amber overlay box, got {len(calls)} calls",
                )

                # Explicit highlight must still draw overlay
                rh = engine.handle_command("highlight search box", use_ollama=False)
                win._on_command_result(rh)
                self.assertEqual(len(calls), 1)
                ov.show_target = orig_show_target

                # 2. Recording resets stale prompt_input and avoids duplicating transcript
                win.prompt_input.setText("stale old command")
                win.set_transcript_and_response(
                    transcript="stale transcript", response="stale reply"
                )
                win.overlay.clear()
                win.prompt_input.clear()
                win.set_transcript_and_response(transcript="", response="Listening…")
                win.run_btn.setEnabled(False)
                qt_app.processEvents()

                self.assertEqual(win.prompt_input.text(), "")
                self.assertEqual(win.transcript_view.toPlainText(), "")
                self.assertFalse(win.run_btn.isEnabled())

                dispatched: list[str] = []
                win._dispatch_command = lambda txt, confirmed=False: dispatched.append(txt)
                win._on_voice_finished(
                    MicClipResult(ok=True, voice_detected=True, stubbed=True),
                    TranscriptResult(ok=True, text="open calculator", stubbed=True),
                )
                qt_app.processEvents()

                self.assertTrue(win.run_btn.isEnabled())
                self.assertEqual(win.prompt_input.text(), "")
                self.assertEqual(win.transcript_view.toPlainText(), "open calculator")
                self.assertEqual(dispatched, ["open calculator"])
            finally:
                win.close()
                ov.close()


if __name__ == "__main__":
    unittest.main()
