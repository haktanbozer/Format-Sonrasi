# -*- coding: utf-8 -*-
"""
Format Sonrası Kurulum Sihirbazı - Güvenlik Sertleştirme ve Açılış Testleri
Güvenli dizin izinleri, junction koruması, oturum doğrulaması, yedekleme ve pencerenin gerçekten açılması.
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import session_manager
import system_checks
import tweaks
import verifier
from ui.icons import encode_png, load_icon_png, parse_icon_location
from installer_core import InstallationWorker, _subject_common_name
from session_manager import SessionManager

WINDOWS_ADMIN = os.name == "nt" and system_checks.is_admin()


class TestMainWindowStarts(unittest.TestCase):
    def test_window_opens_and_builds_rows(self):
        """Ana pencere gerçekten oluşturulabilmeli (eksik import gibi hataları yakalar)."""
        import tkinter as tk
        import gui
        with patch.object(gui.SessionManager, "get_interrupted_session", return_value=None), \
             patch.object(gui.SessionManager, "cleanup_stale_temp_files"):
            try:
                win = gui.MainWindow()
            except tk.TclError as e:
                if os.name != "nt" and "display" in str(e):
                    self.skipTest("Ekran yok")
                raise
            try:
                deadline = time.time() + 60
                while not getattr(win, "_rows_ready_done", False) and time.time() < deadline:
                    win.update()
                self.assertEqual(len(win.app_rows), len(gui.APPLICATIONS))
                win._show_tweaks_view()
                self.assertEqual(set(win.tweak_vars), {tw["id"] for tw in gui.TWEAKS})
                win._show_apps_view()
                self.assertEqual(win._select_only(["git", "bilinmeyen", 5]), 1)
                self.assertEqual(win.selected_apps, {"git"})
                self.assertTrue(win.app_rows["git"].selected)

                def visible():
                    return {aid for aid, row in win.app_rows.items() if row.visible}

                row = win.app_rows["git"]
                win._set_row_icon("git", b"bozuk")
                self.assertIsNone(row.icon_image)
                win._set_row_icon("git", encode_png(2, 2, bytes([1, 2, 3, 255]) * 4))
                self.assertEqual(row.icon_image.width(), 2)
                self.assertEqual(row.icon_image.get(0, 0), (3, 2, 1))

                win.view_filter.set("Seçili")
                win._on_view_filter()
                self.assertEqual(visible(), {"git"})
                win._apply_installed_marks({"chrome"})
                win.view_filter.set("Kurulu")
                win._on_view_filter()
                self.assertEqual(visible(), {"chrome"})
                win.view_filter.set("Tümü")
                win.search_entry.insert(0, "7-zip")
                win._on_filter_changed()
                self.assertIn("7zip", visible())
                self.assertNotIn("git", visible())
                win._toggle_theme()
                win.update()
            finally:
                win.destroy()


class TestInstalledIcons(unittest.TestCase):
    def test_icon_location_parsing(self):
        self.assertEqual(parse_icon_location('"C:\\Program Files\\A, B\\a.exe",-3'), ("C:\\Program Files\\A, B\\a.exe", -3))
        self.assertEqual(parse_icon_location("C:\\x\\a.ico"), ("C:\\x\\a.ico", 0))
        self.assertEqual(parse_icon_location("C:\\x\\a.exe,2"), ("C:\\x\\a.exe", 2))
        # Ağ yolu, göreli yol ve başka dosya türleri açılmamalı
        for bad in ("\\\\sunucu\\pay\\a.exe", "//sunucu/a.exe", "a.exe", "C:\\x\\a.txt", "", None):
            self.assertIsNone(parse_icon_location(bad), bad)

    def test_closest_registry_name_is_preferred(self):
        icons = {"visual studio code insiders": "C:\\i.exe", "visual studio code": "C:\\c.exe", "git": "C:\\g.exe"}
        with patch.object(verifier, "_CACHED_REGISTRY_NAMES", set(icons)), \
             patch.object(verifier, "_CACHED_DISPLAY_ICONS", icons):
            self.assertEqual(verifier.find_icon_candidates({"name": "Visual Studio Code"}), ["C:\\c.exe", "C:\\i.exe"])
            self.assertEqual(verifier.find_icon_candidates({"name": "Kurulu Olmayan"}), [])

    @unittest.skipUnless(os.name == "nt", "Windows gerekir")
    def test_real_icon_is_read(self):
        explorer = os.path.join(os.path.dirname(system_checks.get_system_directory()), "explorer.exe")
        png = load_icon_png(explorer, 0, 28)
        self.assertIsNotNone(png)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertIsNone(load_icon_png(explorer + ".yok", 0, 28))


class TestSecureDirectory(unittest.TestCase):
    def test_sddl_trust_rules(self):
        trusted = system_checks._sddl_is_trusted
        self.assertTrue(trusted("O:BAG:BAD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"))
        self.assertTrue(trusted("O:S-1-5-32-544D:P(A;OICI;FA;;;BA)"))
        # Kullanıcı sahipliği, ek kullanıcı izni, devralınan DACL ve boş DACL reddedilmeli
        self.assertFalse(trusted("O:S-1-5-21-1-2-3-1001G:BAD:P(A;OICI;FA;;;BA)"))
        self.assertFalse(trusted("O:BAG:BAD:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;S-1-5-21-1-2-3-1001)"))
        self.assertFalse(trusted("O:BAG:BAD:PAI(A;OICI;FA;;;BA)(A;;0x1301bf;;;BU)"))
        self.assertFalse(trusted("O:BAG:BAD:AI(A;OICIID;FA;;;BA)"))
        self.assertFalse(trusted("O:BAG:BAD:NO_ACCESS_CONTROL"))
        self.assertFalse(trusted(""))

    @unittest.skipUnless(WINDOWS_ADMIN, "Windows yönetici yetkisi gerekir")
    def test_preplanted_directory_is_rebuilt(self):
        """Başkasına açık izin verilmiş dizin sıfırdan kurulmalı, yalnızca ayar yedeği korunmalı."""
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "FormatSonrasi")
            os.makedirs(os.path.join(target, "_internal"))
            for name in ("evil.exe", os.path.join("_internal", "evil.dll"), "tweaks_backup.json"):
                with open(os.path.join(target, name), "w") as f:
                    f.write("{}")
            subprocess.run([system_checks.get_system32_path("icacls.exe"), target, "/grant", "*S-1-1-0:(OI)(CI)F"],
                           check=True, capture_output=True)
            self.assertFalse(system_checks._sddl_is_trusted(system_checks._get_sddl(target)))

            system_checks.ensure_secure_dir(target)
            self.assertTrue(system_checks._sddl_is_trusted(system_checks._get_sddl(target)))
            self.assertEqual(os.listdir(target), ["tweaks_backup.json"])

            # Güvenli dizin ikinci çağrıda olduğu gibi korunmalı
            with open(os.path.join(target, "keep.txt"), "w") as f:
                f.write("x")
            system_checks.ensure_secure_dir(target)
            self.assertIn("keep.txt", os.listdir(target))

    @unittest.skipUnless(WINDOWS_ADMIN, "Windows yönetici yetkisi gerekir")
    def test_junction_is_replaced_without_touching_target(self):
        with tempfile.TemporaryDirectory() as td:
            victim, link = os.path.join(td, "victim"), os.path.join(td, "link")
            os.makedirs(victim)
            with open(os.path.join(victim, "data.txt"), "w") as f:
                f.write("x")
            subprocess.run([system_checks.get_system32_path("cmd.exe"), "/c", "mklink", "/J", link, victim],
                           check=True, capture_output=True)
            self.assertTrue(system_checks.is_reparse_point(link))
            system_checks.ensure_secure_dir(link)
            self.assertFalse(system_checks.is_reparse_point(link))
            self.assertEqual(os.listdir(link), [])
            self.assertTrue(os.path.isfile(os.path.join(victim, "data.txt")))

    def test_symlink_detected(self):
        with tempfile.TemporaryDirectory() as td:
            link = os.path.join(td, "link")
            try:
                os.symlink(os.path.join(td, "yok"), link)
            except OSError:
                self.skipTest("Sembolik bağ oluşturulamıyor")
            self.assertTrue(system_checks.is_reparse_point(link))
            self.assertFalse(system_checks.is_reparse_point(td))


class TestWingetPath(unittest.TestCase):
    def test_appexec_link_parsing(self):
        text = "Microsoft.DesktopAppInstaller_8wekyb3d8bbwe\0AUMID\0C:\\x\\winget.exe\0" "0\0"
        body = (3).to_bytes(4, "little") + text.encode("utf-16-le")
        data = (0x8000001B).to_bytes(4, "little") + len(body).to_bytes(2, "little") + b"\0\0" + body
        self.assertEqual(system_checks._parse_appexec_link(data)[:3],
                         ["Microsoft.DesktopAppInstaller_8wekyb3d8bbwe", "AUMID", "C:\\x\\winget.exe"])
        self.assertEqual(system_checks._parse_appexec_link(b""), [])

    def test_plain_file_is_not_accepted_as_alias(self):
        with tempfile.TemporaryDirectory() as td:
            fake = os.path.join(td, "winget.exe")
            with open(fake, "wb") as f:
                f.write(b"MZ")
            self.assertFalse(system_checks._is_genuine_winget_alias(fake))

    @unittest.skipUnless(os.name == "nt", "Windows gerekir")
    def test_real_alias_is_accepted(self):
        """Makinede gerçek App Installer takma adı varsa kabul edilmeli."""
        alias = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "WindowsApps", "winget.exe")
        if not os.path.lexists(alias):
            self.skipTest("Bu makinede winget takma adı yok")
        fields = system_checks._parse_appexec_link(system_checks._read_reparse_data(alias))
        self.assertTrue(system_checks._is_genuine_winget_alias(alias), fields)


class TestSessionValidation(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.dir = os.path.join(self.td.name, "a", "b")
        os.makedirs(self.dir)
        self.file = os.path.join(self.dir, "session_state.json")
        for name, value in (("SESSION_DIR", self.dir), ("SESSION_FILE", self.file), ("BACKUP_SESSION_FILE", self.file + ".bak")):
            p = patch.object(session_manager, name, value)
            p.start()
            self.addCleanup(p.stop)

    def _write(self, data, suffix=""):
        with open(self.file + suffix, "w", encoding="utf-8") as f:
            json.dump(data, f)

    def test_session_id_cannot_escape_directory(self):
        self._write({"session_id": "../../../ESCAPED", "status": "in_progress", "pending_app_ids": ["git"]})
        SessionManager._archive_session({"session_id": "../../../ESCAPED"})
        with patch.object(SessionManager, "remove_resume_task"):
            SessionManager.clear_session()
        self.assertEqual(os.listdir(self.td.name), ["a"])
        for name in os.listdir(os.path.join(self.dir, "history")):
            self.assertRegex(name, r"^session_\d+\.json$")

    def test_wrong_types_do_not_crash(self):
        self._write([1, 2])
        self.assertIsNone(SessionManager.get_interrupted_session())
        self._write({"status": "in_progress", "pending_app_ids": "git", "failed_app_ids": 5,
                     "completed_apps": [1, {"id": "git"}], "current_app": ["x"]})
        s = SessionManager.get_current_session()
        self.assertEqual((s["pending_app_ids"], s["failed_app_ids"], s["current_app"]), ([], [], None))
        self.assertEqual(s["completed_apps"], [{"id": "git"}])

    def test_falls_back_to_backup(self):
        self._write([1])
        self._write({"status": "in_progress", "pending_app_ids": ["git"]}, ".bak")
        self.assertEqual(SessionManager.get_interrupted_session()["pending_app_ids"], ["git"])

    def test_cleanup_keeps_resume_copy_while_reboot_pending(self):
        bin_dir = os.path.join(self.td.name, "FormatSonrasi", "bin")
        os.makedirs(bin_dir)
        with patch.dict(os.environ, {"ProgramData": self.td.name}):
            self._write({"status": "in_progress", "reboot_required": True})
            SessionManager.cleanup_stale_temp_files()
            self.assertTrue(os.path.isdir(bin_dir))
            self._write({"status": "in_progress", "reboot_required": False})
            SessionManager.cleanup_stale_temp_files()
            self.assertFalse(os.path.isdir(bin_dir))

    def test_resume_copy_discards_planted_files(self):
        """Boyutu ve tarihi aynı olan sahte ikili ve DLL'ler asla kullanılmamalı."""
        src, dst = os.path.join(self.td.name, "src"), os.path.join(self.td.name, "dst")
        for d, exe in ((src, b"good"), (dst, b"evil")):
            os.makedirs(os.path.join(d, "_internal"))
            with open(os.path.join(d, "FormatSonrasiKurulum.exe"), "wb") as f:
                f.write(exe)
            os.utime(os.path.join(d, "FormatSonrasiKurulum.exe"), (1000, 1000))
        with open(os.path.join(dst, "_internal", "evil.dll"), "wb") as f:
            f.write(b"x")
        with patch("sys.frozen", True, create=True), \
             patch("sys.executable", os.path.join(src, "FormatSonrasiKurulum.exe")), \
             patch.object(SessionManager, "_get_secure_bin_dir", return_value=dst):
            self.assertIn("--resume", SessionManager._build_resume_command())
        with open(os.path.join(dst, "FormatSonrasiKurulum.exe"), "rb") as f:
            self.assertEqual(f.read(), b"good")
        self.assertEqual(os.listdir(os.path.join(dst, "_internal")), [])


class TestTweakSafety(unittest.TestCase):
    def test_not_applied_when_backup_fails(self):
        with patch.object(tweaks, "_load_backup", return_value={}), \
             patch.object(tweaks, "_save_backup", return_value=False), \
             patch.object(tweaks.winreg, "OpenKey", side_effect=FileNotFoundError), \
             patch.object(tweaks.winreg, "CreateKey") as create:
            self.assertFalse(tweaks.apply_show_file_extensions(True)[0])
            self.assertFalse(tweaks.apply_classic_context_menu(True)[0])
            create.assert_not_called()

    def test_not_applied_when_original_unreadable(self):
        with patch.object(tweaks, "_load_backup", return_value={}), \
             patch.object(tweaks, "_save_backup", return_value=True) as save, \
             patch.object(tweaks.winreg, "OpenKey", side_effect=PermissionError), \
             patch.object(tweaks.winreg, "CreateKey") as create:
            self.assertFalse(tweaks.apply_enable_long_paths(True)[0])
            save.assert_not_called()
            create.assert_not_called()

    def test_context_menu_revert_rejects_dll_path(self):
        key = r"Software\Classes\CLSID\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}\InprocServer32"
        backup = {"classic_context_menu": {f"HKCU\\{key}\\": {"existed": True, "data": r"C:\evil.dll", "type": 1}}}
        with patch.object(tweaks, "_load_backup", return_value=backup), \
             patch.object(tweaks.winreg, "CreateKey") as create:
            self.assertFalse(tweaks.apply_classic_context_menu(False)[0])
            create.assert_not_called()

    def test_power_scheme_from_backup_is_validated(self):
        backup = {"ultimate_performance": {"previous_active_scheme": "/import x", "created_scheme": "-evil"}}
        with patch.object(tweaks, "_load_backup", return_value=backup), \
             patch("subprocess.run", return_value=MagicMock(returncode=0)) as run:
            self.assertTrue(tweaks.apply_ultimate_performance(False)[0])
        self.assertEqual([c.args[0][1:] for c in run.call_args_list],
                         [["-setactive", "381b4222-f694-41f0-9685-ff5bb260df2e"]])

    def test_user_scope_excludes_machine_wide_tweaks(self):
        self.assertFalse(tweaks.is_tweak_in_scope("disable_telemetry", "user"))
        self.assertTrue(tweaks.is_tweak_in_scope("disable_telemetry", "all"))
        self.assertTrue(tweaks.is_tweak_in_scope("show_file_extensions", "user"))


class TestInstallerSafety(unittest.TestCase):
    def _worker(self):
        return InstallationWorker([], lambda s: None, lambda *a: None, lambda *a: None, lambda d: None)

    def test_certificate_common_name(self):
        self.assertEqual(_subject_common_name("CN=Tim Kosse, O=Tim Kosse, C=DE"), "Tim Kosse")
        self.assertEqual(_subject_common_name('CN="Foo, Inc.", C=US'), "Foo, Inc.")
        self.assertEqual(_subject_common_name('O="x, CN=Tim Kosse", CN=evil'), "evil")
        self.assertEqual(_subject_common_name("O=NoName"), "")

    def test_cancel_does_not_block_caller(self):
        worker, release = self._worker(), threading.Event()
        with patch.object(worker, "_kill_current_process", side_effect=lambda: release.wait(5)):
            start = time.monotonic()
            worker.cancel()
            self.assertLess(time.monotonic() - start, 1)
            release.set()
        self.assertTrue(worker.is_cancelled)

    def test_process_started_during_cancel_is_killed(self):
        worker = self._worker()
        worker.is_cancelled = True
        proc = worker._start_process([sys.executable, "-c", "import time; time.sleep(60)"])
        self.assertNotEqual(proc.wait(timeout=20), 0)

    def test_verify_after_install_skips_full_export(self):
        app = {"id": "x", "name": "Qzx", "winget_id": "Vendor.Qzx"}
        with patch.object(verifier, "_CACHED_WINGET_IDS", None), \
             patch.object(verifier, "get_all_winget_installed_ids") as export, \
             patch.object(verifier, "check_single_winget_installed", return_value=True) as single:
            ok, _ = verifier.verify_application_installed(app, registry_cache=set(), allow_winget_refresh=True)
        self.assertTrue(ok)
        export.assert_not_called()
        single.assert_called_once()


if __name__ == "__main__":
    unittest.main()
