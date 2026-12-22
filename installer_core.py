# -*- coding: utf-8 -*-
"""
Format Sonrası Kurulum Sihirbazı - Kurulum Motoru (Installer Core)
Winget altyapısını, doğrudan resmi indirmeleri ve özel temiz paket yükleyicilerini destekler.
Güvenli geçici dosyalar, HTTPS zorunluluğu, SHA-256 hash doğrulaması ve girdi filtreleme içerir.
"""

import ctypes
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import urllib.parse
import zipfile
from typing import Callable, List, Dict, Any, Set, Tuple, Optional

from verifier import verify_application_installed, invalidate_registry_cache, invalidate_all_verification_caches
from session_manager import SessionManager
from system_checks import ensure_secure_dir, get_system32_path, get_winget_path, powershell_env
from app_logger import get_logger
from version import __version__

logger = get_logger("installer_core")

# WinGet / AppInstaller dönüş kodları (Microsoft AppInstallerErrors.h)
APPINSTALLER_CLI_ERROR_UPDATE_NOT_APPLICABLE = 0x8A15002B      # 2316632107 (Güncelleme yok / güncel)
APPINSTALLER_CLI_ERROR_PACKAGE_ALREADY_INSTALLED = 0x8A150061  # 2316632161 (Paket zaten kurulu)
APPINSTALLER_CLI_ERROR_REBOOT_REQUIRED = 0x8A150109            # 2316632329 (Yeniden başlatma gerekli)
APPINSTALLER_CLI_ERROR_REBOOT_INITIATED = 0x8A15010B           # 2316632331 (Yeniden başlatma başlatıldı)

WINGET_REBOOT_CODES = {
    3010,
    1641,
    APPINSTALLER_CLI_ERROR_REBOOT_REQUIRED,
    APPINSTALLER_CLI_ERROR_REBOOT_INITIATED,
}

# Tarayıcı gibi görünen istekleri Chocolatey 403 ile reddeder; program kendini adıyla tanıtır
USER_AGENT = f"FormatSonrasi/{__version__}"

WINGET_SUCCESS_CODES = {0} | WINGET_REBOOT_CODES

WINGET_ALREADY_INSTALLED_CODES = {
    APPINSTALLER_CLI_ERROR_UPDATE_NOT_APPLICABLE,
    APPINSTALLER_CLI_ERROR_PACKAGE_ALREADY_INSTALLED,
}


def get_app_timeout(app: Dict[str, Any], default_sec: int = 900) -> int:
    """Uygulama için zaman aşımı süresini (saniye) hesaplar."""
    if app.get("timeout_sec"):
        try:
            return max(int(app["timeout_sec"]), 300)
        except (ValueError, TypeError):
            pass
    size_mb = 100
    try:
        raw_size = app.get("size_mb")
        if raw_size is not None and str(raw_size).strip():
            size_mb = int(raw_size)
    except (ValueError, TypeError):
        size_mb = 100

    weight = app.get("weight", 2)
    calc_sec = max(default_sec, int(size_mb * 2.5))
    if weight == 4:
        calc_sec = max(calc_sec, 1800)  # En az 30 dakika
    return min(calc_sec, 7200)  # En fazla 2 saat



class StrictHTTPSRedirectHandler(urllib.request.HTTPRedirectHandler):
    """
    HTTP downgrade saldırılarını önler: Yalnızca HTTPS -> HTTPS yönlendirmelerine izin verir.
    Herhangi bir http:// yönlendirmesini veya izin verilmeyen hedef sunucuları derhal reddeder.
    """
    ALLOWED_HOST_SUFFIXES = (
        "microsoft.com", ".microsoft.com",
        "aka.ms",
        "github.com", ".github.com",
        "githubusercontent.com", ".githubusercontent.com",
        "chocolatey.org", ".chocolatey.org",
    )

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise ValueError(f"Güvenlik Engeli: Güvenli olmayan HTTP protokolüne yönlendirme reddedildi: {newurl}")
        parsed = urllib.parse.urlparse(newurl)
        host = parsed.netloc.lower().split(":")[0]
        allowed = any(host == s or host.endswith(s if s.startswith(".") else "." + s) for s in self.ALLOWED_HOST_SUFFIXES)
        if not allowed:
            raise ValueError(f"Güvenlik Engeli: İzin verilmeyen sunucuya yönlendirme engellendi: {host}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _version_tuple(version: str) -> Tuple[int, ...]:
    return tuple(int(n) for n in version.split("."))


def resolve_github_latest(app: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """
    'github_latest' tanımlı programın son kararlı sürümünü bulur: {version, download_url, sha256}.
    Beklenmeyen bir yanıtta, özet bilgisi yoksa veya sürüm katalogdakinden eskiyse None döner;
    çağıran katalogdaki sabit sürümü kullanır. Yayıncı imzası kurulumdan önce ayrıca denetlenir.
    """
    source = app.get("github_latest")
    if not source or not app.get("publisher"):
        return None
    repo = source["repo"]
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/releases/latest",
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.build_opener(StrictHTTPSRedirectHandler()).open(req, timeout=15) as resp:
            release = json.loads(resp.read(4 * 1024 * 1024))
        version = release["tag_name"].removeprefix("v")
        if not re.fullmatch(r"\d+(\.\d+){1,3}", version):
            return None
        if _version_tuple(version) < _version_tuple(app["pinned_version"]):
            return None
        name = source["asset"].format(version=version)
        asset = next(a for a in release["assets"] if a["name"] == name)
        url, digest = asset["browser_download_url"], asset.get("digest") or ""
        if not url.startswith(f"https://github.com/{repo}/releases/download/"):
            return None
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            return None
        return {"version": version, "download_url": url, "sha256": digest.split(":")[1]}
    except Exception as e:
        logger.info(f"Son sürüm öğrenilemedi ({repo}): {e}")
        return None


def _subject_common_name(subject: str) -> str:
    """Sertifika konusundaki CN alanını döner; tırnaklı alanların içindeki virgül ve 'CN=' metnini ayırır."""
    for m in re.finditer(r'\s*([^=,"]+)=("(?:[^"]|"")*"|[^,]*)(?:,|$)', subject):
        if m.group(1).strip().upper() == "CN":
            value = m.group(2).strip()
            if value.startswith('"') and value.endswith('"') and len(value) >= 2:
                value = value[1:-1].replace('""', '"')
            return value.strip()
    return ""


def request_admin_elevation() -> bool:
    """Programı yönetici olarak güvenle (komut enjeksiyonu korumalı) yeniden başlatır.
    Kullanıcı UAC onayını verirse True, reddederse False döner.
    """
    if os.name != "nt":
        return False
    if getattr(sys, "frozen", False):
        exe = sys.executable
        args = subprocess.list2cmdline(sys.argv[1:])
    else:
        exe = sys.executable
        args = subprocess.list2cmdline(sys.argv)
    ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, args, None, 1)
    return ret > 32


def detect_installed_packages() -> Set[str]:
    """Sistemde kurulu olan winget paket kimliklerini doğrulanmış JSON motoruyla tespit eder."""
    try:
        from verifier import get_all_winget_installed_ids
        return get_all_winget_installed_ids()
    except Exception as e:
        sys.stderr.write(f"[UYARI] Kurulu paket tarama hatası: {e}\n")
        return set()


class InstallationWorker(threading.Thread):
    def __init__(
        self,
        app_list: List[Dict[str, Any]],
        on_log: Callable[[str], None],
        on_progress: Callable[[int, int, str, str], None],
        on_app_completed: Callable[[str, bool, str], None],
        on_finished: Callable[[Dict[str, Any]], None],
    ):
        super().__init__(daemon=True)
        self.app_list = app_list
        self.on_log = on_log
        self.on_progress = on_progress
        self.on_app_completed = on_app_completed
        self.on_finished = on_finished
        self.is_cancelled = False
        self.current_process = None

    def _kill_current_process(self):
        """Aktif alt süreç ağacını Windows üzerinde kalıntı bırakmadan zorla sonlandırır."""
        proc = self.current_process
        if proc:
            try:
                pid = proc.pid
                creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                subprocess.run(
                    [get_system32_path("taskkill.exe"), "/F", "/T", "/PID", str(pid)],
                    capture_output=True,
                    creationflags=creationflags,
                    timeout=5,
                )
            except Exception as e:
                logger.debug(f'taskkill çağrısı başarısız: {e}')
            try:
                proc.kill()
            except Exception as e:
                logger.debug(f'proc.kill çağrısı başarısız: {e}')
            self.current_process = None

    def cancel(self):
        """Devam eden ve sıradaki kurulumları iptal eder. Arayüzü dondurmamak için süreç arka planda sonlandırılır."""
        self.is_cancelled = True
        threading.Thread(target=self._kill_current_process, daemon=True).start()

    def _start_process(self, cmd: List[str], **kwargs) -> subprocess.Popen:
        """Alt süreci başlatır; tam başlatma anında gelen iptalin gözden kaçmasını önler."""
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        proc = subprocess.Popen(cmd, creationflags=creationflags, **kwargs)
        self.current_process = proc
        if self.is_cancelled:
            self._kill_current_process()
        return proc

    def run(self):
        total = len(self.app_list)
        successful = 0
        verified_count = 0
        unverified_count = 0
        already_installed_count = 0
        failed = 0
        reboot_required = False
        results = []

        # Oturum kaydını başlat (kurtarma ve dayanıklılık mekanizması)
        SessionManager.create_session(self.app_list)
        invalidate_all_verification_caches()

        self.on_log(f"[İŞLEM] Kurulum sırası başlatıldı. Toplam {total} uygulama kurulacak.")
        self.on_log("[BİLGİ] Uygulamalar dosya ağırlığına göre optimize edilerek sıraya dizildi (Hafif -> Ağır).\n")

        for index, app in enumerate(self.app_list, start=1):
            if self.is_cancelled:
                self.on_log("\n[UYARI] Kurulum kullanıcı tarafından durduruldu.")
                break

            app_id = app["id"]
            app_name = app["name"]
            install_type = app.get("install_type", "winget")

            # Aktif kurulan uygulamayı oturuma işle
            SessionManager.update_current_app(app_id, app_name)

            self.on_progress(index, total, app_name, "Kuruluyor")
            success = False
            verified = False
            msg = ""

            try:
                if install_type == "filezilla_clean":
                    success, msg, is_reboot, is_already = self._install_filezilla_clean(index, total, app)
                elif install_type == "dism_feature":
                    success, msg, is_reboot, is_already = self._install_dism_feature(index, total, app_name, app.get("feature_name", "NetFx3"))
                elif install_type == "direct_exe":
                    success, msg, is_reboot, is_already = self._install_direct_exe(index, total, app)
                else:
                    success, msg, is_reboot, is_already = self._install_winget(index, total, app)

                if is_reboot:
                    reboot_required = True
                    task_ok = SessionManager.mark_reboot_required()
                    if not task_ok:
                        self.on_log("    [UYARI] Otomatik devam görevi zamanlanamadı. Sistemi yeniden başlattıktan sonra uygulamayı lütfen elle açın.")
                    self.on_log(f"    [YENİDEN BAŞLATMA] '{app_name}' sistem yeniden başlatması istiyor.")

                # Kurulum sonrası hafif kayıt defteri önbelleğini yenile ve gerçek doğrulama motorunu çalıştır
                invalidate_registry_cache()
                if success:
                    is_ok, v_detail = verify_application_installed(app, allow_winget_refresh=True)
                    if is_ok:
                        verified = True
                        if is_already:
                            already_installed_count += 1
                            self.on_log(f"    > Dogrulama: [ONCEDEN KURULU] {v_detail}\n")
                        else:
                            verified_count += 1
                            self.on_log(f"    > Dogrulama: [BASARILI] {v_detail}\n")
                    else:
                        verified = False
                        unverified_count += 1
                        self.on_log(f"    > Dogrulama: [UYARI] Kurulum bitti fakat sistem kaydi dogrulanamadi ({v_detail})\n")
                else:
                    self.on_log(f"    > Kurulum basarisiz oldu: {msg}\n")

            except Exception as e:
                success = False
                verified = False
                msg = str(e)
                self.on_log(f"[{index}/{total}] [HATA] '{app_name}' calistirilirken istisna: {e}\n")

            if self.is_cancelled:
                if success:
                    successful += 1
                    SessionManager.record_app_result(app_id, app_name, success, verified, msg)
                    results.append({
                        "app": app,
                        "success": success,
                        "verified": verified,
                        "message": msg,
                    })
                    self.on_app_completed(app_id, success, msg)
                else:
                    self.on_log(f"[{index}/{total}] [İPTAL] '{app_name}' kurulumu kullanıcı tarafından durduruldu.")
                    self.on_app_completed(app_id, False, "İptal Edildi")
                break

            if success:
                successful += 1
            else:
                failed += 1

            # Oturumu güncelle
            SessionManager.record_app_result(app_id, app_name, success, verified, msg)

            results.append({
                "app": app,
                "success": success,
                "verified": verified,
                "message": msg,
            })
            self.on_app_completed(app_id, success, msg)

        if not self.is_cancelled:
            if failed == 0:
                SessionManager.finish_session()
            else:
                self.on_log(f"\n[BİLGİ] {failed} uygulama tamamlanamadı. Oturum açık tutuldu; 'Seçim' menüsünden başarısız olanları seçip tekrar deneyebilirsiniz.")

        summary = {
            "total": total,
            "successful": successful,
            "verified_count": verified_count,
            "unverified_count": unverified_count,
            "already_installed_count": already_installed_count,
            "failed": failed,
            "cancelled": self.is_cancelled,
            "reboot_required": reboot_required,
            "results": results,
        }
        self.on_finished(summary)

    def _install_winget(self, index: int, total: int, app: Dict[str, Any], timeout_sec: Optional[int] = None) -> Tuple[bool, str, bool, bool]:
        timeout_sec = get_app_timeout(app, default_sec=timeout_sec or 900)
        app_name = app["name"]
        winget_id = app["winget_id"]
        self.on_log(f"[{index}/{total}] [İNDİRİLİYOR] '{app_name}' winget ile indiriliyor ve kuruluyor ({winget_id})...")

        source = app.get("source", "winget")
        # Yalnızca bilinen WinGet kaynak adlarına izin ver (komut listesi olsa da savunma derinliği)
        if source not in {"winget", "msstore"}:
            self.on_log(f"[{index}/{total}] [GÜVENLİK HATASI] Bilinmeyen kaynak reddedildi: {source!r}\n")
            return False, f"Güvenlik Engeli: Bilinmeyen winget kaynağı ({source!r})", False, False
        winget_bin = get_winget_path()
        cmd = [
            winget_bin,
            "install",
            "--id",
            winget_id,
            "-e",
            "--silent",
            "--disable-interactivity",
            "--accept-package-agreements",
            "--accept-source-agreements",
            "--source",
            source,
        ]

        start_time = time.time()
        try:
            proc = self._start_process(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except Exception as e:
            return False, f"Başlatılamadı: {e}", False, False

        stdout_lines = []
        ret_code = -1
        timed_out = threading.Event()

        def _on_timeout():
            timed_out.set()
            self.on_log(f"[{index}/{total}] [ZAMAN AŞIMI] '{app_name}' kurulumu {timeout_sec} saniye zaman aşımına uğradı.\n")
            self._kill_current_process()

        timer = threading.Timer(timeout_sec, _on_timeout)
        timer.daemon = True
        timer.start()

        try:
            for line in iter(proc.stdout.readline, ""):
                if self.is_cancelled or timed_out.is_set():
                    break
                clean_line = line.strip()
                if clean_line:
                    stdout_lines.append(clean_line)
                    if any(k in clean_line.lower() for k in ["indiriliyor", "downloading", "kuruluyor", "installing", "successfully", "başarıyla", "hata", "error"]):
                        self.on_log(f"    > {clean_line}")

            if timed_out.is_set():
                return False, f"Zaman aşımı ({timeout_sec // 60} dk)", False, False

            if self.is_cancelled:
                self._kill_current_process()
                return False, "Kullanıcı tarafından iptal edildi", False, False

            proc.wait(timeout=30)
            ret_code = proc.returncode
        except subprocess.TimeoutExpired:
            self._kill_current_process()
            return False, "Zaman aşımı", False, False
        finally:
            timer.cancel()
            self.current_process = None

        if timed_out.is_set():
            return False, f"Zaman aşımı ({timeout_sec // 60} dk)", False, False

        elapsed = round(time.time() - start_time, 1)
        ret_u = ret_code & 0xFFFFFFFF

        if ret_u in WINGET_SUCCESS_CODES:
            is_reboot = (ret_u in WINGET_REBOOT_CODES)
            self.on_log(f"[{index}/{total}] [TAMAMLANDI] '{app_name}' başarıyla kuruldu ({elapsed} sn).\n")
            return True, f"Kuruldu ({elapsed} sn)", is_reboot, False
        elif ret_u in WINGET_ALREADY_INSTALLED_CODES:
            # WinGet paket zaten kurulu veya güncel (0x8A15002B / 0x8A150061)
            self.on_log(f"[{index}/{total}] [BİLGİ] '{app_name}' zaten sistemde güncel sürümde mevcut.\n")
            return True, "Zaten kurulu", False, True
        else:
            self.on_log(f"[{index}/{total}] [HATA] '{app_name}' kurulumu tamamlanamadı (Kod: {ret_code}).")
            if stdout_lines:
                self.on_log(f"    Son çıktı: {stdout_lines[-1]}\n")
            return False, f"Hata Kodu: {ret_code}", False, False

    def _verify_authenticode(self, path: str, publisher: Optional[str] = None) -> Tuple[bool, str]:
        """PowerShell Get-AuthenticodeSignature ile güvenli imza ve yayıncı kontrolü yapar."""
        env = powershell_env(FS_PATH=path)
        ps = (
            "$s = Get-AuthenticodeSignature -LiteralPath $env:FS_PATH; "
            "$s.Status.ToString(); "
            "if ($s.SignerCertificate) { $s.SignerCertificate.Subject } else { '' }"
        )
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        ps_bin = get_system32_path("powershell.exe")
        try:
            r = subprocess.run(
                [ps_bin, "-NoProfile", "-Command", ps],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                creationflags=creationflags,
            )
            lines = [line.strip() for line in r.stdout.strip().splitlines() if line.strip()]
            if not lines:
                return False, f"İmza okunamadı: {r.stderr.strip()[:300] or 'PowerShell yanıt vermedi'}"
            status = lines[0]
            subject = lines[1] if len(lines) > 1 else ""
            # Tam CN= eşleşmesi — substring kontrolü "Tim Kosse Evil Corp" gibi sahte CN'leri geçirir.
            if publisher:
                cn = _subject_common_name(subject)
                ok = (status == "Valid") and (publisher.lower() == cn.lower())
            else:
                ok = (status == "Valid")
            return ok, f"{status} | {subject}"
        except Exception as e:
            return False, f"Doğrulama Hatası: {e}"

    def _secure_download_dir(self) -> str:
        """
        Yalnızca Administrators ve SYSTEM'in yazabildiği güvenli indirme dizini döner.
        İmza kontrolü ile çalıştırma arasındaki TOCTOU penceresini kapatır.
        Hata durumunda RuntimeError fırlatır (güvenlik gereği asla %TEMP%'e düşmez).
        """
        program_data = os.environ.get("ProgramData", r"C:\ProgramData")
        base = os.path.join(program_data, "FormatSonrasi", "downloads")
        return ensure_secure_dir(base)

    def _install_direct_exe(self, index: int, total: int, app: Dict[str, Any]) -> Tuple[bool, str, bool, bool]:
        app_name = app["name"]
        if app.get("github_latest"):
            latest = resolve_github_latest(app)
            if latest:
                app = {**app, **latest}
                self.on_log(f"[{index}/{total}] [BİLGİ] '{app_name}' için son sürüm: {latest['version']}")
            else:
                self.on_log(f"[{index}/{total}] [BİLGİ] '{app_name}' son sürümü öğrenilemedi, {app.get('pinned_version')} kurulacak.")
        download_url = app["download_url"]
        silent_args = app.get("silent_args", ["/quiet", "/norestart"])
        expected_sha256 = app.get("sha256")
        try:
            raw_size = app.get("size_mb")
            size_mb = int(raw_size) if raw_size else 100
        except (ValueError, TypeError):
            size_mb = 100
        max_size_mb = min(max(size_mb * 3, 50), 4096)  # Güvenlik sınırı (50 MB - 4096 MB)
        max_bytes = max_size_mb * 1024 * 1024

        # 1. URL Güvenlik Doğrulaması (Yalnızca HTTPS kabul edilir)
        if not download_url.startswith("https://"):
            self.on_log(f"[{index}/{total}] [GÜVENLİK HATASI] Güvenli olmayan URL reddedildi: {download_url}\n")
            return False, "Güvenlik Engeli: Yalnızca HTTPS URL'leri desteklenir", False, False

        # Güvenlik ilkesi: İndirilecek doğrudan ikilinin ya bilinen SHA-256 özeti ya da resmi yayıncısı tanımlı olmalıdır
        expected_pub = app.get("publisher")
        if not expected_sha256 and not expected_pub:
            self.on_log(f"[{index}/{total}] [GÜVENLİK ENGELİ] '{app_name}' için ne SHA-256 ne de yayıncı sertifikası tanımlı!\n")
            return False, "Güvenlik Engeli: Ne SHA-256 ne de yayıncı sertifikası tanımlanmış", False, False

        self.on_log(f"[{index}/{total}] [İNDİRİLİYOR] '{app_name}' resmi sunucudan güvenle indiriliyor...")
        start_time = time.time()

        temp_fd = None
        temp_exe = None
        try:
            # 2. Yalnızca yöneticinin yazabildiği güvenli dizine indirme (TOCTOU koruması)
            # İmza kontrolü ile çalıştırma arasındaki pencerede aynı kullanıcı dosyayı değiştiremez.
            secure_dir = self._secure_download_dir()
            temp_fd, temp_exe = tempfile.mkstemp(prefix="inst_", suffix=".exe", dir=secure_dir)
            hasher = hashlib.sha256()
            total_bytes = 0

            req = urllib.request.Request(
                download_url,
                headers={"User-Agent": USER_AGENT},
            )
            # HTTP Downgrade ve hedef alan adı kontrolü yapan özel yönlendirme yöneticisi
            opener = urllib.request.build_opener(StrictHTTPSRedirectHandler())
            download_deadline = time.monotonic() + get_app_timeout(app, default_sec=1800)
            with opener.open(req, timeout=30) as resp:
                with os.fdopen(temp_fd, "wb") as f:
                    temp_fd = None  # fdopen sahiplendi
                    while True:
                        if self.is_cancelled:
                            self.on_log(f"[{index}/{total}] [İPTAL] '{app_name}' indirmesi kullanıcı tarafından durduruldu.\n")
                            return False, "Kullanıcı tarafından iptal edildi", False, False
                        if time.monotonic() > download_deadline:
                            raise TimeoutError("İndirme süresi sınırı aşıldı.")
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > max_bytes:
                            raise ValueError(f"İndirilen dosya boyutu güvenlik sınırını aştı ({max_size_mb} MB).")
                        hasher.update(chunk)
                        f.write(chunk)

            # 3. İsteğe Bağlı SHA-256 Hash veya Authenticode İmza Doğrulaması
            calculated_hash = hasher.hexdigest().lower()
            if expected_sha256:
                if calculated_hash != expected_sha256.lower():
                    self.on_log(f"[{index}/{total}] [GÜVENLİK ENGELİ] SHA-256 bütünlük doğrulaması başarısız!\n")
                    return False, "Hash Uyuşmazlığı (Dosya değiştirilmiş olabilir)", False, False
                self.on_log("    > SHA-256 bütünlük doğrulaması başarılı.")

            if not expected_sha256 or expected_pub:
                ok, sig_info = self._verify_authenticode(temp_exe, publisher=expected_pub)
                if not ok:
                    self.on_log(f"[{index}/{total}] [GÜVENLİK ENGELİ] Dijital imza doğrulaması başarısız ({sig_info})!\n")
                    return False, f"Güvenlik Engeli: Geçersiz Dijital İmza ({sig_info})", False, False
                self.on_log(f"    > Authenticode dijital imzası geçerli ({sig_info}).")

            # 4. Çalıştırmadan hemen önce diskteki dosyanın hash'ini yeniden doğrula (bütünlük denetimi)
            if expected_sha256:
                h_final = hashlib.sha256()
                with open(temp_exe, "rb") as f_chk:
                    while chunk := f_chk.read(65536):
                        h_final.update(chunk)
                if h_final.hexdigest().lower() != expected_sha256.lower():
                    self.on_log(f"[{index}/{total}] [GÜVENLİK ENGELİ] Çalıştırma öncesi hash uyuşmazlığı!\n")
                    return False, "Güvenlik Engeli: Çalıştırma öncesi dosya bütünlüğü bozulmuş", False, False

            if self.is_cancelled:
                self.on_log(f"[{index}/{total}] [İPTAL] '{app_name}' kurulumu başlatılmadan durduruldu.\n")
                return False, "Kullanıcı tarafından iptal edildi", False, False

            timeout_sec = get_app_timeout(app, default_sec=600)
            self.on_log(f"[{index}/{total}] [KURULUYOR] '{app_name}' sessiz kurulum çalıştırılıyor...")
            cmd = [temp_exe] + silent_args
            proc = self._start_process(cmd)
            try:
                proc.wait(timeout=timeout_sec)
                ret_code = proc.returncode
            except subprocess.TimeoutExpired:
                self.on_log(f"[{index}/{total}] [ZAMAN AŞIMI] '{app_name}' sessiz kurulumu {timeout_sec // 60} dakika zaman aşımına uğradı.\n")
                self._kill_current_process()
                return False, f"Zaman aşımı ({timeout_sec // 60} dk)", False, False
            finally:
                self.current_process = None

            elapsed = round(time.time() - start_time, 1)
            if ret_code in [0, 1641, 3010]:
                if app.get("finishes_in_background"):
                    self._wait_until_installed(app)
                is_reboot = (ret_code in [1641, 3010])
                self.on_log(f"[{index}/{total}] [TAMAMLANDI] '{app_name}' başarıyla kuruldu ({elapsed} sn).\n")
                return True, f"Kuruldu ({elapsed} sn)", is_reboot, False
            else:
                self.on_log(f"[{index}/{total}] [HATA] '{app_name}' hata kodu ile bitti: {ret_code}\n")
                return False, f"Hata: {ret_code}", False, False

        finally:
            if temp_fd is not None:
                try:
                    os.close(temp_fd)
                except Exception as e:
                    logger.debug(f'temp_fd kapatılamadı: {e}')
            if temp_exe and os.path.exists(temp_exe):
                try:
                    os.remove(temp_exe)
                except Exception as e:
                    logger.debug(f'temp_exe silinemedi: {e}')

    def _wait_until_installed(self, app: Dict[str, Any], timeout_sec: int = 90):
        """Kurucusu hemen kapanıp işi arka planda bitiren programların dosyaları gelene kadar bekler."""
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline and not self.is_cancelled:
            invalidate_registry_cache()
            if verify_application_installed(app, allow_subprocess=False)[0]:
                return
            time.sleep(1)

    def _install_filezilla_clean(self, index: int, total: int, app: Dict[str, Any]) -> Tuple[bool, str, bool, bool]:
        app_name = app["name"]
        self.on_log(f"[{index}/{total}] [İNDİRİLİYOR] '{app_name}' reklamsız paket indiriliyor...")
        start_time = time.time()

        max_pkg_size = 60 * 1024 * 1024  # En fazla 60 MB paket boyutu
        req = urllib.request.Request(
            "https://community.chocolatey.org/api/v2/package/filezilla",
            headers={"User-Agent": USER_AGENT},
        )
        opener = urllib.request.build_opener(StrictHTTPSRedirectHandler())
        pkg_chunks = []
        pkg_total = 0
        download_deadline = time.monotonic() + get_app_timeout(app, default_sec=900)
        with opener.open(req, timeout=30) as resp:
            while True:
                if self.is_cancelled:
                    self.on_log(f"[{index}/{total}] [İPTAL] '{app_name}' indirmesi durduruldu.\n")
                    return False, "Kullanıcı tarafından iptal edildi", False, False
                if time.monotonic() > download_deadline:
                    raise TimeoutError("İndirme süresi sınırı aşıldı.")
                chunk = resp.read(65536)
                if not chunk:
                    break
                pkg_total += len(chunk)
                if pkg_total > max_pkg_size:
                    return False, "Güvenlik Sınırı: Paket boyutu aşırı büyük", False, False
                pkg_chunks.append(chunk)
        pkg_data = b"".join(pkg_chunks)

        z = zipfile.ZipFile(io.BytesIO(pkg_data))
        target_name = None
        for name in z.namelist():
            if name.startswith("tools/FileZilla_") and name.endswith("_win64-setup.exe"):
                # Zip bomb koruması: Açılmış boyut 80 MB'tan büyük olamaz
                info = z.getinfo(name)
                if info.file_size > 80 * 1024 * 1024:
                    return False, "Güvenlik Sınırı: Paketten çıkan dosya aşırı büyük (Zip bomb koruması)", False, False
                target_name = name
                break

        if not target_name:
            self.on_log(f"[{index}/{total}] [HATA] FileZilla kurulum ikili dosyasi bulunamadi.\n")
            return False, "Paket icerigi gecersiz", False, False

        installer_bytes = z.read(target_name)
        temp_fd = None
        temp_exe = None

        try:
            # Yalnızca yöneticinin yazabildiği güvenli dizine yaz (TOCTOU koruması)
            secure_dir = self._secure_download_dir()
            temp_fd, temp_exe = tempfile.mkstemp(prefix="fz_clean_", suffix=".exe", dir=secure_dir)
            with os.fdopen(temp_fd, "wb") as f:
                temp_fd = None
                f.write(installer_bytes)

            # FileZilla temiz paketinin dijital imzasını ve yayıncısını doğrula
            target_pub = app.get("publisher", "Tim Kosse")
            ok, sig_info = self._verify_authenticode(temp_exe, publisher=target_pub)
            if not ok:
                self.on_log(f"[{index}/{total}] [GÜVENLİK ENGELİ] FileZilla dijital imza doğrulaması başarısız ({sig_info})!\n")
                return False, f"Güvenlik Engeli: Geçersiz FileZilla İmzası ({sig_info})", False, False
            self.on_log(f"    > FileZilla resmi dijital imzası doğrulandı ({sig_info}).")

            if self.is_cancelled:
                self.on_log(f"[{index}/{total}] [İPTAL] '{app_name}' kurulumu başlatılmadan durduruldu.\n")
                return False, "Kullanıcı tarafından iptal edildi", False, False

            timeout_sec = get_app_timeout(app, default_sec=300)
            self.on_log(f"[{index}/{total}] [KURULUYOR] Sessiz kurulum calistiriliyor...")
            cmd = [temp_exe, "/S"]
            proc = self._start_process(cmd)
            try:
                proc.wait(timeout=timeout_sec)
                ret_code = proc.returncode
            except subprocess.TimeoutExpired:
                self.on_log(f"[{index}/{total}] [ZAMAN AŞIMI] '{app_name}' kurulumu {timeout_sec // 60} dakika zaman aşımına uğradı.\n")
                self._kill_current_process()
                return False, f"Zaman aşımı ({timeout_sec // 60} dk)", False, False
            finally:
                self.current_process = None

            elapsed = round(time.time() - start_time, 1)
            if ret_code in [0, 1641, 3010]:
                is_reboot = (ret_code in [1641, 3010])
                self.on_log(f"[{index}/{total}] [TAMAMLANDI] '{app_name}' başarıyla kuruldu ({elapsed} sn).\n")
                return True, f"Kuruldu ({elapsed} sn)", is_reboot, False
            else:
                self.on_log(f"[{index}/{total}] [HATA] '{app_name}' kurulum kodu: {ret_code}\n")
                return False, f"Hata: {ret_code}", False, False
        finally:
            if temp_fd is not None:
                try:
                    os.close(temp_fd)
                except Exception as e:
                    logger.debug(f'temp_fd kapatılamadı: {e}')
            if temp_exe and os.path.exists(temp_exe):
                try:
                    os.remove(temp_exe)
                except Exception as e:
                    logger.debug(f'temp_exe silinemedi: {e}')

    def _install_dism_feature(self, index: int, total: int, app_name: str, feature_name: str) -> Tuple[bool, str, bool, bool]:
        # Girdi Temizliği (Komut enjeksiyonu önleme)
        if not re.match(r"^[A-Za-z0-9_.-]+$", feature_name):
            return False, "Geçersiz Windows bileşen adı", False, False

        self.on_log(f"[{index}/{total}] [ISLEM] '{app_name}' Windows bileseni etkinlestiriliyor (DISM)...")
        start_time = time.time()
        timeout_sec = 600

        dism_bin = get_system32_path("dism.exe")
        cmd = [dism_bin, "/Online", "/Enable-Feature", f"/FeatureName:{feature_name}", "/All", "/NoRestart"]
        try:
            proc = self._start_process(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except Exception as e:
            return False, f"DISM başlatılamadı: {e}", False, False

        ret_code = -1
        timed_out = threading.Event()

        def _on_timeout():
            timed_out.set()
            self.on_log(f"[{index}/{total}] [ZAMAN AŞIMI] DISM işlemi {timeout_sec} saniye zaman aşımına uğradı.\n")
            self._kill_current_process()

        timer = threading.Timer(timeout_sec, _on_timeout)
        timer.daemon = True
        timer.start()

        try:
            for line in iter(proc.stdout.readline, ""):
                if self.is_cancelled or timed_out.is_set():
                    break
                clean = line.strip()
                if "%" in clean or "başarılı" in clean.lower() or "success" in clean.lower():
                    self.on_log(f"    > {clean}")

            if timed_out.is_set():
                return False, f"DISM zaman aşımı ({timeout_sec // 60} dk)", False, False

            if self.is_cancelled:
                self._kill_current_process()
                return False, "Kullanıcı tarafından iptal edildi", False, False

            proc.wait(timeout=30)
            ret_code = proc.returncode
        except subprocess.TimeoutExpired:
            self._kill_current_process()
            return False, "DISM zaman aşımı", False, False
        finally:
            timer.cancel()
            self.current_process = None

        if timed_out.is_set():
            return False, f"DISM zaman aşımı ({timeout_sec // 60} dk)", False, False

        elapsed = round(time.time() - start_time, 1)

        if ret_code in [0, 1641, 3010]:
            is_reboot = (ret_code in [1641, 3010])
            self.on_log(f"[{index}/{total}] [TAMAMLANDI] '{app_name}' başarıyla etkinleştirildi ({elapsed} sn).\n")
            return True, f"Etkinleştirildi ({elapsed} sn)", is_reboot, False
        else:
            self.on_log(f"[{index}/{total}] [HATA] DISM hatası: Kod {ret_code}\n")
            return False, f"DISM Kodu: {ret_code}", False, False
