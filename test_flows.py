# -*- coding: utf-8 -*-
"""
Format Sonrası Kurulum Sihirbazı - Uçtan Uca Akış Testleri
Bellekte tutulan sahte kayıt defteri ve sahte alt süreçlerle ince ayar, kurulum, doğrulama ve pencere akışları.
"""

import copy
import io
import json
import os
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, patch

import apps_data
import installer_core
import system_checks
import tweaks
import verifier
from installer_core import InstallationWorker
from ui.text import fold


class FakeRegistry:
    """winreg'in bu projede kullanılan bölümünün bellekteki karşılığı."""
    HKEY_LOCAL_MACHINE, HKEY_CURRENT_USER = "HKLM", "HKCU"
    KEY_READ, KEY_SET_VALUE, KEY_WOW64_64KEY, KEY_WOW64_32KEY = 1, 2, 256, 512
    REG_SZ, REG_EXPAND_SZ, REG_DWORD = 1, 2, 4

    class Key:
        def __init__(self, path):
            self.path = path

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def __init__(self):
        self.keys = {}

    def _path(self, root, sub):
        return f"{root.path if isinstance(root, self.Key) else root}\\{sub}".lower()

    def put(self, root, sub, **values):
        self.keys.setdefault(self._path(root, sub), {}).update(
            {k.lower(): (v, self.REG_DWORD if isinstance(v, int) else self.REG_SZ) for k, v in values.items()})

    def OpenKey(self, root, sub, reserved=0, access=1):
        path = self._path(root, sub)
        if path not in self.keys:
            raise FileNotFoundError(path)
        return self.Key(path)

    def CreateKey(self, root, sub):
        path = self._path(root, sub)
        self.keys.setdefault(path, {})
        return self.Key(path)

    def CreateKeyEx(self, root, sub, reserved=0, access=1):
        return self.CreateKey(root, sub)

    def DeleteKey(self, root, sub):
        if self.keys.pop(self._path(root, sub), None) is None:
            raise FileNotFoundError

    def QueryValueEx(self, key, name):
        try:
            return self.keys[key.path][name.lower()]
        except KeyError:
            raise FileNotFoundError from None

    def SetValueEx(self, key, name, reserved, vtype, data):
        self.keys[key.path][name.lower()] = (data, vtype)

    def DeleteValue(self, key, name):
        if self.keys[key.path].pop(name.lower(), None) is None:
            raise FileNotFoundError

    def _children(self, key):
        prefix = key.path + "\\"
        return sorted({p[len(prefix):].split("\\")[0] for p in self.keys if p.startswith(prefix)})

    def QueryInfoKey(self, key):
        return len(self._children(key)), len(self.keys[key.path]), 0

    def EnumKey(self, key, i):
        return self._children(key)[i]

    def CloseKey(self, key):
        pass

    def values(self):
        return {(p, n): v for p, vals in self.keys.items() for n, v in vals.items()}


REGISTRY_TWEAKS = [t["id"] for t in tweaks.TWEAKS
                   if t["id"] not in ("ultimate_performance", "install_wsl2", "virtual_machine_platform")]


class TestTweakRoundTrip(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.backup = os.path.join(td.name, "tweaks_backup.json")
        self.reg = FakeRegistry()
        for p in (patch.object(tweaks, "winreg", self.reg), patch.object(tweaks, "BACKUP_FILE", self.backup),
                  patch.object(tweaks, "is_admin", return_value=False)):
            p.start()
            self.addCleanup(p.stop)

    def _apply_all(self):
        for t_id in REGISTRY_TWEAKS:
            ok, msg = tweaks.TWEAK_ACTIONS[t_id](True, scope="all")
            self.assertTrue(ok, f"{t_id}: {msg}")

    def test_apply_then_revert_restores_original_values(self):
        advanced = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Advanced"
        self.reg.put("HKCU", advanced, HideFileExt=1, Hidden=2)
        self.reg.put("HKLM", r"SYSTEM\CurrentControlSet\Control\Session Manager\Power", HiberbootEnabled=1)
        before = copy.deepcopy(self.reg.values())

        self._apply_all()
        self.assertEqual(self.reg.values()[(f"hkcu\\{advanced}".lower(), "hidefileext")][0], 0)
        self.assertNotEqual(self.reg.values(), before)

        self._apply_all()  # İkinci uygulama özgün yedeği ezmemeli
        results = tweaks.revert_all_tweaks()
        self.assertTrue(all(ok for _, ok, _ in results), results)
        self.assertEqual(self.reg.values(), before)
        self.assertFalse(os.path.exists(self.backup))

    def test_single_revert_keeps_other_backups(self):
        self._apply_all()
        self.assertTrue(tweaks.apply_disable_telemetry(False)[0])
        self.assertTrue(tweaks.apply_disable_bing_search(False)[0])
        remaining = tweaks._load_backup()
        self.assertNotIn("disable_telemetry", remaining)
        self.assertIn("show_file_extensions", remaining)

    def test_ultimate_performance_round_trip(self):
        old, new = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
        calls = []

        def run(cmd, **kw):
            calls.append(cmd[1:])
            out = {"/getactivescheme": f"GUID: {old} (Dengeli)", "/list": "", "-duplicatescheme": f"GUID: {new}"}
            return MagicMock(returncode=0, stdout=out.get(cmd[1], ""))

        with patch("subprocess.run", side_effect=run):
            self.assertTrue(tweaks.apply_ultimate_performance(True)[0])
            self.assertIn(["-setactive", new], calls)
            calls.clear()
            self.assertTrue(all(ok for _, ok, _ in tweaks.revert_all_tweaks()))
        self.assertEqual(calls, [["-setactive", old], ["-delete", new]])

    def test_dism_reboot_code_marks_session(self):
        with patch("subprocess.run", return_value=MagicMock(returncode=3010)), \
             patch("session_manager.SessionManager.mark_reboot_required") as mark:
            self.assertTrue(tweaks.apply_virtual_machine_platform(True)[0])
        mark.assert_called_once()


class TestVerifierRegistry(unittest.TestCase):
    def setUp(self):
        self.reg = FakeRegistry()
        base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
        self.reg.put("HKLM", base)
        self.reg.put("HKLM", base + r"\A", DisplayName="Notepad++ (64-bit x64)", DisplayIcon=r"C:\npp\notepad++.exe")
        self.reg.put("HKLM", base + r"\B", DisplayName="Opera GX Stable")
        self.reg.put("HKLM", base + r"\C", Publisher="Adsız kayıt")
        p = patch.object(verifier, "winreg", self.reg)
        p.start()
        self.addCleanup(p.stop)
        verifier.invalidate_all_verification_caches()
        self.addCleanup(verifier.invalidate_all_verification_caches)

    def _installed(self, name):
        return verifier.verify_application_installed({"name": name}, allow_subprocess=False)[0]

    def test_names_and_icons(self):
        self.assertTrue(self._installed("Notepad++"))
        self.assertFalse(self._installed("Notepad"[:4] + "x"))
        self.assertFalse(self._installed("Opera"))
        self.assertTrue(self._installed("Opera GX"))
        self.assertEqual(verifier.find_icon_candidates({"name": "Notepad++"}), [r"C:\npp\notepad++.exe"])

    def test_visual_cpp_architectures_are_distinguished(self):
        base = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
        self.reg.put("HKLM", base + r"\VC", DisplayName="Microsoft Visual C++ 2015-2022 Redistributable (x64) - 14.42.34433")
        result = {a["id"]: verifier.verify_application_installed(a, allow_subprocess=False)[0]
                  for a in apps_data.APPLICATIONS if a["id"].startswith("vcredist_")}
        self.assertEqual(result, {"vcredist_14_x64": True, "vcredist_14_x86": False, "vcredist_aio": False})

    def test_winget_export_parsing(self):
        def run(cmd, **kw):
            with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as f:
                f.write('{"Sources": [{"Packages": [{"PackageIdentifier": "Git.Git"}]}]}')
            return MagicMock(returncode=0)

        with patch.object(verifier, "get_winget_path", return_value="winget"), patch("subprocess.run", side_effect=run):
            self.assertEqual(verifier.get_all_winget_installed_ids(force_refresh=True), {"git.git"})


class TestInstallationRun(unittest.TestCase):
    APPS = [{"id": i, "name": i, "winget_id": f"X.{i}"} for i in ("ok", "reboot", "bad", "crash")]

    def _run(self, apps, install):
        done, summary = [], {}
        worker = InstallationWorker(apps, lambda s: None, lambda *a: None, lambda *a: done.append(a[:2]), summary.update)
        with patch.object(installer_core, "SessionManager") as session, \
             patch.object(worker, "_install_winget", side_effect=lambda i, t, app: install(worker, app)), \
             patch.object(installer_core, "verify_application_installed", return_value=(True, "")):
            worker.run()
        return done, summary, session

    def test_mixed_results(self):
        def install(_worker, app):
            if app["id"] == "crash":
                raise OSError("bozuk")
            return app["id"] != "bad", "", app["id"] == "reboot", False

        done, summary, session = self._run(self.APPS, install)
        self.assertEqual(done, [("ok", True), ("reboot", True), ("bad", False), ("crash", False)])
        self.assertEqual((summary["successful"], summary["failed"], summary["reboot_required"]), (2, 2, True))
        session.mark_reboot_required.assert_called_once()
        session.finish_session.assert_not_called()  # Başarısızlar yeniden denenebilsin

    def test_success_closes_session(self):
        _, summary, session = self._run(self.APPS[:1], lambda w, a: (True, "", False, False))
        self.assertFalse(summary["cancelled"])
        session.finish_session.assert_called_once()

    def test_cancel_stops_queue_and_keeps_pending(self):
        def install(worker, _app):
            worker.is_cancelled = True
            return False, "", False, False

        done, summary, session = self._run(self.APPS, install)
        self.assertEqual(done, [("ok", False)])
        self.assertTrue(summary["cancelled"])
        session.record_app_result.assert_not_called()
        session.finish_session.assert_not_called()


class TestAuthenticode(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows gerekir")
    def test_signature_check_survives_foreign_module_path(self):
        """PowerShell 7'nin veya kullanıcının modül yolu imza denetimini etkilememeli."""
        worker = InstallationWorker([], lambda s: None, *[lambda *a: None] * 3)
        target = system_checks.get_system32_path("notepad.exe")
        with patch.dict(os.environ, {"PSModulePath": r"C:\Program Files\PowerShell\7\Modules"}):
            self.assertEqual(worker._verify_authenticode(target)[0], True, worker._verify_authenticode(target))
            self.assertFalse(worker._verify_authenticode(target, publisher="Baska Yayinci")[0])


class TestLatestRelease(unittest.TestCase):
    APP = {"name": "R", "publisher": "P", "pinned_version": "1.9.0", "download_url": "https://github.com/o/r/eski.exe",
           "sha256": "0" * 64, "github_latest": {"repo": "o/r", "asset": "r-{version}.exe"}}

    def _resolve(self, tag="1.10.0", url="https://github.com/o/r/releases/download/1.10.0/r-1.10.0.exe",
                 digest="sha256:" + "a" * 64, app=None):
        body = json.dumps({"tag_name": tag, "assets": [
            {"name": "r-1.10.0.exe", "browser_download_url": url, "digest": digest}]}).encode()
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = io.BytesIO(body)
        with patch("urllib.request.build_opener", return_value=opener):
            return installer_core.resolve_github_latest(app or self.APP)

    def test_accepts_newer_release(self):
        for tag in ("1.10.0", "v1.10.0"):  # 1.10 > 1.9, metin sırasıyla değil sayıyla
            self.assertEqual(self._resolve(tag)["version"], "1.10.0")

    def test_rejects_unexpected_answers(self):
        self.assertIsNone(self._resolve(tag="1.8.0"))
        self.assertIsNone(self._resolve(tag="nightly"))
        self.assertIsNone(self._resolve(tag="1.11.0"))  # Beklenen adda dosya yok
        self.assertIsNone(self._resolve(url="https://kotu.example/r-1.10.0.exe"))
        self.assertIsNone(self._resolve(digest=None))
        self.assertIsNone(self._resolve(app={**self.APP, "publisher": ""}))

    def test_offline_falls_back_to_pinned_version(self):
        requested = []

        def open_url(req, timeout):
            requested.append(req.full_url)
            raise OSError("ağ yok")

        worker = InstallationWorker([], lambda s: None, *[lambda *a: None] * 3)
        with tempfile.TemporaryDirectory() as td, \
             patch.object(worker, "_secure_download_dir", return_value=td), \
             patch("urllib.request.build_opener", return_value=MagicMock(open=open_url)):
            with self.assertRaises(OSError):
                worker._install_direct_exe(1, 1, self.APP)
        self.assertEqual(requested, ["https://api.github.com/repos/o/r/releases/latest", self.APP["download_url"]])


class TestBackgroundInstaller(unittest.TestCase):
    def test_waits_for_files_after_installer_exits(self):
        worker = InstallationWorker([], lambda s: None, *[lambda *a: None] * 3)
        with patch.object(installer_core, "verify_application_installed", side_effect=[(False, ""), (True, "")]) as verify, \
             patch.object(installer_core.time, "sleep"):
            worker._wait_until_installed({"name": "R"})
        self.assertEqual(verify.call_count, 2)

    def test_downloads_do_not_pose_as_browser(self):
        self.assertTrue(installer_core.USER_AGENT.startswith("FormatSonrasi/"))


class TestPreflight(unittest.TestCase):
    def test_disk_space_threshold(self):
        gb = 1024 ** 3
        with patch.object(system_checks.shutil, "disk_usage", return_value=(100 * gb, 90 * gb, 10 * gb)):
            self.assertTrue(system_checks.check_disk_space(1024)["status"])
            self.assertFalse(system_checks.check_disk_space(10 * 1024)["status"])

    def test_windows_versions(self):
        for version, ok in (("10.0.22631", True), ("10.0.19045", True), ("10.0.17134", False), ("bozuk", False)):
            with patch.object(system_checks.platform, "version", return_value=version):
                self.assertEqual(system_checks.check_windows_version()["status"], ok, version)

    def test_missing_winget_is_reported(self):
        with patch.object(system_checks, "get_winget_path") as path:
            path.return_value = ""
            self.assertFalse(system_checks.check_winget_availability()["status"])
            path.cache_clear.assert_called_once()

    @unittest.skipUnless(os.name == "nt", "Windows gerekir")
    def test_unelevated_launch_through_explorer(self):
        import ctypes
        if not ctypes.windll.user32.GetShellWindow():
            self.skipTest("Masaüstü kabuğu çalışmıyor")
        with tempfile.TemporaryDirectory() as td:
            marker = os.path.join(td, "acildi.txt")
            cmd = system_checks.get_system32_path("cmd.exe")
            self.assertTrue(system_checks.shell_execute_unelevated(cmd, f'/c echo x> "{marker}"'))
            deadline = time.time() + 15
            while not os.path.exists(marker) and time.time() < deadline:
                time.sleep(0.2)
            self.assertTrue(os.path.exists(marker))
            time.sleep(0.5)


class TestSearch(unittest.TestCase):
    def test_turkish_case_and_accents(self):
        for variant in ("İSTEMCİ", "istemci", "ISTEMCI", "ıstemcı"):
            self.assertEqual(fold(variant), "istemci")
        self.assertEqual(fold("İşletim Çağrı Güç"), "isletim cagri guc")


class TestWindowBehaviour(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        import gui
        self.gui = gui
        for p in (patch.object(gui.SessionManager, "get_interrupted_session", return_value=None),
                  patch.object(gui.SessionManager, "cleanup_stale_temp_files"),
                  patch.object(gui.MainWindow, "_detect_installed_background_worker")):
            p.start()
            self.addCleanup(p.stop)
        try:
            self.win = gui.MainWindow()
        except tk.TclError as e:
            if os.name != "nt" and "display" in str(e):
                self.skipTest("Ekran yok")
            raise
        self.addCleanup(lambda: self._alive() and self.win.destroy())
        self._pump(lambda: getattr(self.win, "_rows_ready_done", False))

    def _alive(self):
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    def _pump(self, condition, timeout=30):
        deadline = time.time() + timeout
        while not condition() and time.time() < deadline:
            self.win.update()
            time.sleep(0.005)
        self.assertTrue(condition())

    def _visible(self):
        return [aid for aid, row in self.win.app_rows.items() if row.visible]

    def test_search_finds_turkish_uppercase(self):
        counts = []
        for query in ("internet", "İNTERNET", "INTERNET"):
            self.win.search_entry.delete(0, "end")
            self.win.search_entry.insert(0, query)
            self.win._on_filter_changed()
            counts.append(len(self._visible()))
        self.assertGreater(counts[0], 0)
        self.assertEqual(len(set(counts)), 1, counts)

    def test_keyboard_cursor(self):
        rows, order = self.win.app_rows, self._visible()
        focusable = lambda: [a for a, r in rows.items() if str(r.cget("takefocus")) == "1"]
        self.assertEqual(focusable(), [order[0]])
        self.win._move_cursor("<Down>", 1)
        self.win._set_cursor(order[1])
        self.assertEqual(focusable(), [order[1]])
        self.win._move_cursor("<End>", None)
        self.win.update()
        canvas = self.win.apps_scroll._parent_canvas
        self.assertGreater(canvas.canvasy(0), 0)
        self.win._select_category_view("gaming")
        self.assertEqual(focusable(), [self._visible()[0]])

    def test_buttons_are_reachable_by_keyboard(self):
        import tkinter as tk
        self.assertEqual(str(tk.Misc.cget(self.win.install_btn, "takefocus")), "1")
        self.assertTrue(tk.Misc.bind(self.win.install_btn, "<Return>"))

    def test_close_without_work(self):
        with patch.object(self.gui.messagebox, "askyesno") as ask:
            self.win._on_close_request()
        ask.assert_not_called()
        self.assertFalse(self._alive())

    def test_close_during_tweaks_is_refused(self):
        self.win._tweaks_running = True
        with patch.object(self.gui.messagebox, "showinfo") as info:
            self.win._on_close_request()
        info.assert_called_once()
        self.assertTrue(self._alive())

    def test_close_during_install(self):
        stop = threading.Event()
        worker = threading.Thread(target=stop.wait, daemon=True)
        worker.cancel = MagicMock(side_effect=lambda: threading.Timer(0.3, stop.set).start())
        worker.start()
        self.win.worker = worker
        with patch.object(self.gui.messagebox, "askyesno", return_value=False):
            self.win._on_close_request()
        worker.cancel.assert_not_called()
        self.assertTrue(self._alive())

        with patch.object(self.gui.messagebox, "askyesno", return_value=True):
            self.win._on_close_request()
        worker.cancel.assert_called_once()
        self.assertTrue(self._alive(), "Kurulum durmadan pencere kapanmamalı")
        deadline = time.time() + 10
        while self._alive() and time.time() < deadline:
            self.win.update()
            time.sleep(0.01)
        self.assertFalse(self._alive())
        self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()
