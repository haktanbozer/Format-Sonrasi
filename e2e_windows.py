# -*- coding: utf-8 -*-
"""
Gerçek Windows üzerinde uçtan uca deneme. Program kurar ve sistem ayarlarını değiştirir:
YALNIZCA tek kullanımlık bir makinede (GitHub Actions veya sanal makine) çalıştırın.

Kullanım: python e2e_windows.py install|store|cancel|tweaks|resume
"""

import os
import subprocess
import sys
import time
import winreg
from unittest.mock import patch

import session_manager
import system_checks
import tweaks
import verifier
from session_manager import SessionManager

FAILURES = []


def check(name, ok, detail=""):
    print(f"[{'OK' if ok else 'HATA'}] {name}{' - ' + str(detail) if detail != '' else ''}", flush=True)
    if not ok:
        FAILURES.append(name)


def powershell(command):
    r = subprocess.run([system_checks.get_system32_path("powershell.exe"), "-NoProfile", "-Command", command],
                       env=system_checks.powershell_env(), capture_output=True, text=True, errors="replace", timeout=60)
    return r.stdout.strip()


class Gui:
    """Gerçek pencereyi açar; onay kutularını otomatik yanıtlar ve gösterilen metinleri kaydeder."""

    def __init__(self):
        import gui
        self.gui, self.messages = gui, []

        def answer(value):
            def show(title, message, **_kw):
                self.messages.append((title, message))
                print(f"    [pencere] {title}: {' '.join(message.split())[:300]}", flush=True)
                return value
            return show

        for name, value in (("askyesno", True), ("showinfo", "ok"), ("showwarning", "ok"), ("showerror", "ok")):
            patch.object(gui.messagebox, name, answer(value)).start()
        self.win = gui.MainWindow()
        self.pump(lambda: getattr(self.win, "_rows_ready_done", False), 60)

    def pump(self, condition, timeout):
        deadline = time.monotonic() + timeout
        slowest = 0.0
        while not condition():
            if time.monotonic() > deadline:
                return None
            t = time.monotonic()
            self.win.update()
            slowest = max(slowest, time.monotonic() - t)
            time.sleep(0.01)
        return slowest

    def start(self, ids):
        self.win._select_only(ids)
        self.win._start_installation()
        self.pump(lambda: self.win.worker is not None, 90)
        return self.win.worker

    def logs(self):
        return "\n".join(self.win.log_history)


def run_install(ids):
    apps = {a["id"]: a for a in __import__("apps_data").APPLICATIONS}
    for i in ids:
        ok, _ = verifier.verify_application_installed(apps[i], allow_subprocess=False)
        print(f"    önce kurulu mu: {i} = {ok}")
    g = Gui()
    worker = g.start(ids)
    check("Kurulum başladı", worker is not None, g.messages[-1:] if worker is None else "")
    if worker is None:
        return
    slowest = g.pump(lambda: not worker.is_alive() and any(t.startswith("Kurulum ve") for t, _ in g.messages), 1500)
    check("Kuyruk tamamlandı", slowest is not None)
    if slowest is not None:
        check("Pencere kurulum boyunca donmadı", slowest < 2, f"en uzun takılma {slowest:.2f} sn")
    g.pump(lambda: False, 2)
    print(g.logs())
    verifier.invalidate_all_verification_caches()
    for i in ids:
        row = g.win.app_rows[i]
        ok, how = verifier.verify_application_installed(apps[i], allow_winget_refresh=True)
        check(f"{i} kuruldu", ok and row.status_badge.cget("text") == "Tamamlandı", f"{row.status_badge.cget('text')}; {how}")
        print(f"    simge okundu: {i} = {row.icon_image is not None}")
    check("Oturum kapandı", SessionManager.get_interrupted_session() is None)
    leftovers = os.path.join(os.environ["ProgramData"], "FormatSonrasi", "downloads")
    check("İndirme klasörü temiz", not os.path.isdir(leftovers) or not os.listdir(leftovers))
    g.win.destroy()


def scenario_install():
    run_install(["sumatrapdf", "notepadplusplus", "crystaldiskinfo", "vcredist_14_x86", "uv", "localsend", "rustdesk", "filezilla"])


def scenario_store():
    run_install(["whatsapp"])


def scenario_cancel():
    g = Gui()
    worker = g.start(["libreoffice", "gimp"])
    check("Kurulum başladı", worker is not None)
    g.pump(lambda: worker.current_process is not None, 60)
    pid = worker.current_process.pid
    g.pump(lambda: False, 12)
    t = time.monotonic()
    g.win._on_close_request()
    while time.monotonic() - t < 60:
        try:
            g.win.update()
            if not g.win.winfo_exists():
                break
        except Exception:
            break
        time.sleep(0.01)
    check("Kapatınca kurulum durdu ve pencere kapandı", not worker.is_alive(), f"{time.monotonic() - t:.1f} sn")
    alive = powershell(f"(Get-Process -Id {pid} -ErrorAction SilentlyContinue).Name")
    check("winget süreci kalmadı", alive == "", alive)
    s = SessionManager.get_interrupted_session()
    check("Yarım oturum sonraki açılışta öneriliyor", bool(s) and set(s["pending_app_ids"]) == {"libreoffice", "gimp"}, s and s["pending_app_ids"])
    g.win = g.gui.MainWindow()
    g.pump(lambda: any(t.startswith("Yarım Kalan") for t, _ in g.messages), 60)
    g.pump(lambda: False, 1)
    check("Yeniden açılışta programlar seçili geldi", g.win.selected_apps == {"libreoffice", "gimp"}, g.win.selected_apps)
    g.win.destroy()


def _registry_snapshot():
    result = {}
    for entries in tweaks._ALLOWED_REVERT.values():
        for root, path, name in entries:
            hive = winreg.HKEY_LOCAL_MACHINE if root == "HKLM" else winreg.HKEY_CURRENT_USER
            try:
                with winreg.OpenKey(hive, path) as k:
                    result[(root, path, name)] = winreg.QueryValueEx(k, name)
            except FileNotFoundError:
                result[(root, path, name)] = None
    return result


def scenario_tweaks():
    before, plan = _registry_snapshot(), powershell("powercfg /getactivescheme")
    skip = {"install_wsl2", "virtual_machine_platform"}
    applied = []
    for tw in tweaks.TWEAKS:
        if tw["id"] in skip:
            continue
        ok, msg = tweaks.TWEAK_ACTIONS[tw["id"]](True, scope="all")
        check(f"Uygulandı: {tw['id']}", ok, msg)
        if ok:
            applied.append(tw["id"])
    after = _registry_snapshot()
    check("Kayıt defteri gerçekten değişti", after != before, f"{sum(after[k] != before[k] for k in before)} değer")
    sddl = system_checks._get_sddl(os.path.dirname(tweaks.BACKUP_FILE))
    check("Yedek klasörü yalnızca yöneticilere açık", system_checks._sddl_is_trusted(sddl), sddl)
    for t_id, ok, msg in tweaks.revert_all_tweaks():
        check(f"Geri alındı: {t_id}", ok, msg)
    final = _registry_snapshot()
    check("Kayıt defteri özgün haline döndü", final == before, {k: (before[k], final[k]) for k in before if before[k] != final[k]} or "")
    check("Güç planı özgün haline döndü", powershell("powercfg /getactivescheme") == plan)
    check("Yedek dosyası temizlendi", not os.path.exists(tweaks.BACKUP_FILE))
    check("Gezgin yeniden başladı", tweaks.restart_explorer()[0])
    print("    geri yükleme noktası:", tweaks.create_system_restore_point())


def scenario_resume():
    exe = os.path.abspath(sys.argv[2])
    SessionManager.create_session([{"id": "sumatrapdf", "name": "SumatraPDF"}])
    with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", exe):
        check("Yeniden başlatma görevi oluşturuldu", SessionManager.mark_reboot_required())
    xml = subprocess.run([system_checks.get_system32_path("schtasks.exe"), "/query", "/tn", "FormatSonrasiResume", "/xml"],
                         capture_output=True, text=True, errors="replace").stdout
    check("Görev oturum açılışında en yüksek yetkiyle çalışacak", "LogonTrigger" in xml and "HighestAvailable" in xml)
    bin_dir = os.path.join(os.environ["ProgramData"], "FormatSonrasi", "bin")
    check("Görev korumalı kopyayı çalıştırıyor", bin_dir.lower() in xml.lower() and "--resume" in xml)
    check("Korumalı klasör yalnızca yöneticilere açık", system_checks._sddl_is_trusted(system_checks._get_sddl(bin_dir)))
    # Oturum açılışı yerine görevi elle tetikle: aynı komut, aynı yetki
    subprocess.run([system_checks.get_system32_path("schtasks.exe"), "/run", "/tn", "FormatSonrasiResume"], capture_output=True)
    path = ""
    for _ in range(30):
        time.sleep(1)
        path = powershell("(Get-Process FormatSonrasiKurulum -ErrorAction SilentlyContinue).Path")
        if path:
            break
    check("Görev uygulamayı açtı", path.lower().startswith(bin_dir.lower()), path)
    time.sleep(10)
    gone = subprocess.run([system_checks.get_system32_path("schtasks.exe"), "/query", "/tn", "FormatSonrasiResume"],
                          capture_output=True).returncode != 0
    check("Açılan uygulama görevi sildi (her açılışta tekrar etmez)", gone)
    title = powershell("(Get-Process FormatSonrasiKurulum -ErrorAction SilentlyContinue).MainWindowTitle")
    check("Devam sorusu ekranda", title in ("Oturuma Devam Et", "Format Sonrası Kurulum Sihirbazı"), title)
    powershell("Stop-Process -Name FormatSonrasiKurulum -Force -ErrorAction SilentlyContinue")
    crash = os.path.join(os.environ["LOCALAPPDATA"], "FormatSonrasi_Crash.log")
    check("Çökme kaydı yok", not os.path.exists(crash))
    SessionManager.clear_session()
    check("Oturum temizlendi", not os.path.exists(session_manager.SESSION_FILE))


if __name__ == "__main__":
    check("Yönetici yetkisi", system_checks.is_admin())
    globals()[f"scenario_{sys.argv[1]}"]()
    print(f"\nSONUÇ {sys.argv[1]}: {'BAŞARILI' if not FAILURES else 'HATALI: ' + ', '.join(FAILURES)}")
    sys.exit(bool(FAILURES))
