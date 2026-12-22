# -*- coding: utf-8 -*-
"""
Format Sonrası Kurulum Sihirbazı - Sistem Ön Kontrol Motoru (Pre-Flight Checks)
Kurulum başlamadan önce sistem mimarisi, yetkiler, ağ ve bekleyen yeniden başlatmaları doğrular.
Gelişmiş Windows 10/11 tespiti, gerçek HTTPS 443 host kontrolü ve dinamik disk hesaplama içerir.
"""

import concurrent.futures
import ctypes
import functools
import os
import platform
import re
import shutil
import socket
import stat
import subprocess
import winreg
from typing import Dict, Any, List, Optional, Tuple


def is_admin() -> bool:
    """Yönetici hakları kontrolü."""
    try:
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


SAFE_OWNERS = {"S-1-5-32-544", "S-1-5-18"}  # Administrators, SYSTEM

# SDDL çıktısında güvenilir kabul edilen kimlikler (kısaltma ve tam SID biçimleri)
_TRUSTED_SDDL_SIDS = SAFE_OWNERS | {"BA", "SY"}
# Sahip: Administrators; korumalı DACL: yalnızca Administrators ve SYSTEM tam erişim
_SECURE_DIR_SDDL = "O:BAG:BAD:P(A;OICI;FA;;;BA)(A;OICI;FA;;;SY)"

_OWNER_SECURITY_INFORMATION = 0x1
_DACL_SECURITY_INFORMATION = 0x4
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000


@functools.lru_cache(maxsize=1)
def get_system_directory() -> str:
    """System32 yolunu ortam değişkenine güvenmeden Windows API'sinden alır."""
    try:
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.kernel32.GetSystemDirectoryW(buf, 260):
            return buf.value
    except Exception:
        pass
    return r"C:\Windows\System32"


@functools.lru_cache(maxsize=32)
def get_system32_path(binary_name: str) -> str:
    """System32 dizinindeki yürütülebilir dosyanın tam yolunu döner (binary planting önleme).
    Dosya bulunamasa bile çıplak ad dönmez; aksi halde Windows arama sırası devreye girerdi.
    """
    if os.name != "nt":
        return binary_name
    sys_dir = get_system_directory()
    clean_name = binary_name.strip()
    exe_name = clean_name if clean_name.lower().endswith(".exe") else f"{clean_name}.exe"
    if exe_name.lower() == "powershell.exe":
        return os.path.join(sys_dir, "WindowsPowerShell", "v1.0", exe_name)
    return os.path.join(sys_dir, exe_name)


def powershell_env(**extra: str) -> Dict[str, str]:
    """
    Windows PowerShell 5.1 için ortam değişkenleri. Modüller yalnızca System32'den yüklenir:
    kullanıcı klasöründeki bir modül yönetici yetkisiyle çalışamaz ve uygulama PowerShell 7'den
    başlatıldığında devralınan uyumsuz modül yolu yerleşik komutları bozamaz.
    """
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env["PSModulePath"] = os.path.join(get_system_directory(), "WindowsPowerShell", "v1.0", "Modules")
    env.update(extra)
    return env


def _parse_appexec_link(data: bytes) -> List[str]:
    """IO_REPARSE_TAG_APPEXECLINK tamponundaki metinleri döner: [paket ailesi, AUMID, hedef exe, tür]."""
    # 8 bayt başlık (etiket, uzunluk, ayrılmış) + 4 bayt sürüm, ardından NUL ile ayrılmış UTF-16 metinler
    if len(data) < 12:
        return []
    length = int.from_bytes(data[4:6], "little")
    return data[12:8 + length].decode("utf-16-le", errors="replace").split("\0")


def _read_reparse_data(path: str) -> bytes:
    """Reparse point'i takip etmeden ham verisini okur."""
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                    wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    # FILE_READ_ATTRIBUTES, tüm paylaşım, OPEN_EXISTING, BACKUP_SEMANTICS | OPEN_REPARSE_POINT
    handle = k32.CreateFileW(path, 0x80, 0x7, None, 3, 0x02200000, None)
    if handle is None or handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buf = ctypes.create_string_buffer(16384)
        returned = wintypes.DWORD()
        if not k32.DeviceIoControl(handle, 0x900A8, None, 0, buf, len(buf), ctypes.byref(returned), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return buf.raw[:returned.value]
    finally:
        k32.CloseHandle(handle)


def _is_genuine_winget_alias(path: str) -> bool:
    """
    %LOCALAPPDATA% kullanıcı tarafından yazılabildiği için oradaki winget.exe'nin gerçekten
    Microsoft App Installer paketine işaret eden bir uygulama takma adı olduğunu doğrular.
    """
    try:
        if getattr(os.lstat(path), "st_reparse_tag", 0) != 0x8000001B:  # IO_REPARSE_TAG_APPEXECLINK
            return False
        fields = _parse_appexec_link(_read_reparse_data(path))
        if len(fields) < 3 or fields[0].lower() != "microsoft.desktopappinstaller_8wekyb3d8bbwe":
            return False
        base = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "WindowsApps",
                            "Microsoft.DesktopAppInstaller_")
        target = os.path.normpath(fields[2]).lower()
        return target.startswith(base.lower()) and target.endswith("\\winget.exe")
    except (OSError, ValueError):
        return False


@functools.lru_cache(maxsize=1)
def get_winget_path() -> str:
    """Doğrulanmış WinGet yolunu döner; güvenilir bir kopya bulunamazsa boş metin döner."""
    if os.name != "nt":
        return "winget"
    # 1. Kullanıcı profili App Execution Alias (yalnızca gerçek App Installer takma adı ise)
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        alias = os.path.join(local_app_data, "Microsoft", "WindowsApps", "winget.exe")
        if _is_genuine_winget_alias(alias):
            return alias
    # 2. Program Files WindowsApps DesktopAppInstaller (en yeni sürüm)
    wa = os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "WindowsApps")
    try:
        found = []
        for entry in os.listdir(wa):
            m = re.fullmatch(r"Microsoft\.DesktopAppInstaller_([\d.]+)_[^_]*__8wekyb3d8bbwe", entry)
            cand = os.path.join(wa, entry, "winget.exe")
            if m and os.path.isfile(cand):
                found.append((tuple(int(n) for n in m.group(1).split(".") if n), cand))
        if found:
            return max(found)[1]
    except OSError:
        pass
    return ""


def shell_execute_unelevated(target: str, arguments: str = "") -> bool:
    """
    Hedefi masaüstünü çalıştıran Explorer sürecine açtırır. Böylece yönetici yetkili bu süreçten
    başlatılan tarayıcı normal kullanıcı yetkisiyle açılır.
    """
    if os.name != "nt":
        return False
    script = (
        "$ErrorActionPreference = 'Stop'; "
        "$w = (New-Object -ComObject Shell.Application).Windows(); "
        "$h = 0; "
        "$d = $w.FindWindowSW(0, [Type]::Missing, 8, [ref]$h, 1); "  # 8: masaüstü, 1: dispatch nesnesi gerekli
        "$d.Document.Application.ShellExecute($env:FS_TARGET, $env:FS_ARGS)"
    )
    try:
        res = subprocess.run(
            [get_system32_path("powershell.exe"), "-NoProfile", "-NonInteractive", "-Command", script],
            env=powershell_env(FS_TARGET=target, FS_ARGS=arguments),
            capture_output=True, timeout=20, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return res.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def is_reparse_point(path: str) -> bool:
    """Yolun reparse point (junction / sembolik bağ) olup olmadığını hedefi takip etmeden denetler."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _sddl_is_trusted(sddl: str) -> bool:
    """Sahip güvenilir, DACL korumalı ve tüm izinler yalnızca Administrators/SYSTEM'e ait ise True döner."""
    m = re.match(r"O:(?P<owner>S-[\d-]+|[A-Z]{2})(?:G:(?:S-[\d-]+|[A-Z]{2}))?D:(?P<flags>[A-Z]*)(?P<aces>(?:\([^()]*\))+)", sddl)
    if not m or m["owner"] not in _TRUSTED_SDDL_SIDS or "P" not in m["flags"]:
        return False
    for ace in re.findall(r"\(([^()]*)\)", m["aces"]):
        fields = ace.split(";")
        if len(fields) != 6 or fields[0] != "A" or fields[5] not in _TRUSTED_SDDL_SIDS:
            return False
    return True


def _advapi():
    from ctypes import wintypes
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
    adv.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    adv.GetNamedSecurityInfoW.restype = wintypes.DWORD
    adv.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    return adv


def _local_free(ptr):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    k32.LocalFree.restype = ctypes.c_void_p
    k32.LocalFree(ptr)


def _get_sddl(path: str) -> str:
    """Dizinin sahip ve DACL bilgisini SDDL metni olarak döner."""
    adv = _advapi()
    info = _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION
    sd = ctypes.c_void_p()
    err = adv.GetNamedSecurityInfoW(path, 1, info, None, None, None, None, ctypes.byref(sd))  # 1: SE_FILE_OBJECT
    if err:
        raise ctypes.WinError(err)
    text = ctypes.c_void_p()
    try:
        if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(sd, 1, info, ctypes.byref(text), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.wstring_at(text.value)
    finally:
        if text:
            _local_free(text)
        _local_free(sd)


def _with_secure_descriptor(fn):
    """fn'i güvenli dizin güvenlik tanımlayıcısıyla çağırır; fn 0 dönerse OSError fırlatır."""
    sd = ctypes.c_void_p()
    if not _advapi().ConvertStringSecurityDescriptorToSecurityDescriptorW(_SECURE_DIR_SDDL, 1, ctypes.byref(sd), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not fn(sd):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        _local_free(sd)


def _create_secure_dir(path: str):
    """Dizini, izinleri daha oluşturulduğu anda kısıtlı olacak şekilde oluşturur (yarış penceresi yok).
    Dizin zaten varsa hata verir.
    """
    from ctypes import wintypes

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", wintypes.BOOL)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes)]

    def _create(sd):
        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), sd, False)
        ok = k32.CreateDirectoryW(path, ctypes.byref(attrs))
        return ok

    _with_secure_descriptor(_create)


def _lock_down_dir(path: str):
    """Güvenilmeyen dizinin sahipliğini alır ve DACL'sini tümüyle değiştirir (açık izinler dahil)."""
    subprocess.run([get_system32_path("takeown.exe"), "/f", path, "/a"],
                   capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)
    adv = _advapi()
    info = _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION
    _with_secure_descriptor(lambda sd: adv.SetFileSecurityW(path, info, sd))


def _read_tweak_backups(path: str) -> Dict[str, bytes]:
    """Dizin yeniden kurulurken korunacak ince ayar yedeklerini okur (bağları takip etmez)."""
    saved: Dict[str, bytes] = {}
    for fname in os.listdir(path):
        fpath = os.path.join(path, fname)
        if fname.startswith("tweaks_backup.json") and not is_reparse_point(fpath) and os.path.isfile(fpath):
            if os.path.getsize(fpath) <= 1024 * 1024:
                with open(fpath, "rb") as bf:
                    saved[fname] = bf.read()
    return saved


def ensure_secure_dir(path: str) -> str:
    """
    Yalnızca Administrators ve SYSTEM'in erişebildiği bir dizin oluşturur veya doğrular.
    Mevcut dizinin sahibi ya da izinlerinden herhangi biri güvenilir değilse (ör. standart bir kullanıcı
    önceden oluşturduysa) dizin kilitlenir, içeriği silinir ve sıfırdan kurulur; yalnızca
    tweaks_backup.json yedekleri korunur (geri alma bunları ayrıca beyaz listeyle doğrular).
    Hata durumunda RuntimeError fırlatır (asla %TEMP%'e düşmez).
    """
    if os.name != "nt":
        os.makedirs(path, exist_ok=True)
        return path

    abs_path = os.path.abspath(path)

    # Önce ana C:\ProgramData\FormatSonrasi kökünü güvenceye al
    program_data = os.environ.get("ProgramData", r"C:\ProgramData")
    root_base = os.path.abspath(os.path.join(program_data, "FormatSonrasi"))
    if abs_path.lower().startswith(root_base.lower() + os.sep):
        ensure_secure_dir(root_base)

    try:
        if is_reparse_point(abs_path):
            # Yalnızca bağın kendisini kaldırır, hedefe dokunmaz
            try:
                os.rmdir(abs_path)
            except OSError:
                os.unlink(abs_path)
        elif os.path.lexists(abs_path) and not os.path.isdir(abs_path):
            os.remove(abs_path)

        saved: Dict[str, bytes] = {}
        if os.path.isdir(abs_path):
            if _sddl_is_trusted(_get_sddl(abs_path)):
                return abs_path
            _lock_down_dir(abs_path)
            saved = _read_tweak_backups(abs_path)
            shutil.rmtree(abs_path)

        _create_secure_dir(abs_path)
        for fname, bdata in saved.items():
            with open(os.path.join(abs_path, fname), "wb") as bf:
                bf.write(bdata)

        if is_reparse_point(abs_path) or not _sddl_is_trusted(_get_sddl(abs_path)):
            raise RuntimeError("izinler doğrulanamadı")
    except Exception as e:
        raise RuntimeError(f"Güvenli dizin oluşturulamadı veya doğrulanamadı: {abs_path} ({e})") from e
    return abs_path


def check_windows_version() -> Dict[str, Any]:
    """Windows sürüm ve derleme numarası kontrolü."""
    ver = platform.version()
    try:
        build = int(ver.split(".")[-1])
    except Exception:
        build = 0

    # Windows 11 Build >= 22000, Windows 10 Build >= 17763 (1809 LTSC / SAC)
    is_win11 = build >= 22000
    is_win10_supported = 17763 <= build < 22000
    supported = is_win11 or is_win10_supported

    os_name = "Windows 11" if is_win11 else ("Windows 10" if build >= 10240 else "Eski Windows Sürümü")
    detail = f"{os_name} (Derleme: {build})"
    if not supported:
        detail += " - UYARI: WinGet ve modern paketler için Windows 10 1809 (17763) veya Windows 11 gereklidir."

    return {
        "name": "Windows Sürümü",
        "status": supported,
        "detail": detail,
        "critical": True,
    }


def check_architecture() -> Dict[str, Any]:
    """İşlemci ve işletim sistemi mimarisi kontrolü."""
    arch = platform.machine()
    is_64bit = "64" in arch or platform.architecture()[0] == "64bit"
    return {
        "name": "Sistem Mimarisi",
        "status": is_64bit,
        "detail": f"{arch} mimarisi (64-bit)" if is_64bit else f"{arch} (32-bit desteklenmez)",
        "critical": True,
    }


def check_admin_privileges() -> Dict[str, Any]:
    """Yönetici yetkisi kontrolü."""
    admin = is_admin()
    return {
        "name": "Yönetici İzni",
        "status": admin,
        "detail": "Yönetici hakları aktif" if admin else "Yönetici izni yok (Makine geneli kurulumlar ve ayarlar için gereklidir)",
        "critical": True,  # Makine geneli registry ve yazılımlar için artık kritik
    }


def check_internet_connection() -> Dict[str, Any]:
    """
    Paket sunucularına 443 üzerinden paralel bağlantı kontrolü (ThreadPoolExecutor).
    Ana iş parçacığını dondurmadan eşzamanlı test eder.
    Sadece ana paket dağıtım sunucusu (cdn.winget.microsoft.com) kritik kabul edilir.
    """
    hosts = [
        ("cdn.winget.microsoft.com", True),   # Kritik paket sunucusu
        ("github.com", False),                # Yardımcı (doğrudan araçlar ve indirmeler)
        ("community.chocolatey.org", False),  # Yedek paket kaynağı
    ]
    ok, failed = [], []

    def _probe_host(target_host: str) -> Tuple[str, bool]:
        try:
            with socket.create_connection((target_host, 443), timeout=2.5):
                return target_host, True
        except OSError:
            return target_host, False

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(hosts)) as executor:
        future_map = {executor.submit(_probe_host, h[0]): h[0] for h in hosts}
        for future in concurrent.futures.as_completed(future_map):
            h, success = future.result()
            if success:
                ok.append(h)
            else:
                failed.append(h)

    winget_ok = "cdn.winget.microsoft.com" in ok
    detail = f"Erişilebilir: {', '.join(ok) or 'Yok'}"
    if failed:
        detail += f" | Erişilemeyen: {', '.join(failed)}"

    return {
        "name": "İnternet ve Paket Sunucusu Erişimi",
        "status": winget_ok,
        "detail": detail,
        "critical": True,
    }


def check_winget_availability() -> Dict[str, Any]:
    """Winget komut satırı aracının varlığı ve çalışabilirliği."""
    available = False
    detail = "WinGet bulunamadı"
    try:
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        winget_bin = get_winget_path()
        if not winget_bin:
            # Kullanıcı bu arada WinGet kurarsa sonraki denetimde yeniden aransın
            get_winget_path.cache_clear()
            raise FileNotFoundError("doğrulanmış bir winget.exe yok (App Installer paketini Microsoft Store'dan kurun)")
        res = subprocess.run(
            [winget_bin, "--version"],
            capture_output=True,
            text=True,
            creationflags=creationflags,
            timeout=8,
        )
        if res.returncode == 0:
            available = True
            clean_ver = res.stdout.strip().lstrip("v")
            detail = f"WinGet v{clean_ver} hazır"
        else:
            detail = "WinGet çağrılamadı veya hata kodu döndürdü"
    except Exception as e:
        detail = f"WinGet bulunamadı: {e}"

    return {
        "name": "WinGet Paket Motoru",
        "status": available,
        "detail": detail,
        "critical": True,
    }


def check_disk_space(required_mb: Optional[int] = None) -> Dict[str, Any]:
    """
    Sistem sürücüsündeki (%SystemDrive%) boş disk alanı kontrolü.
    Seçilen uygulamaların tahmini boyutuna göre dinamik eşik hesaplar.
    """
    try:
        sys_drive = os.environ.get("SystemDrive", "C:")
        if not sys_drive.endswith("\\"):
            sys_drive += "\\"

        total, used, free = shutil.disk_usage(sys_drive)
        free_gb = round(free / (1024**3), 1)

        # Taban 5 GB sistem çalışma payı + seçilen uygulamaların boyutu
        min_required_gb = 5.0
        if required_mb:
            min_required_gb += round((required_mb * 1.5) / 1024, 1)

        sufficient = free_gb >= min_required_gb
        return {
            "name": f"Boş Disk Alanı ({sys_drive})",
            "status": sufficient,
            "detail": f"{free_gb} GB boş alan mevcut (Gereken asgari: ~{min_required_gb:.1f} GB)",
            "critical": not sufficient,
        }
    except Exception as e:
        return {
            "name": "Boş Disk Alanı",
            "status": True,
            "detail": f"Disk alanı okunamadı: {e}",
            "critical": False,
        }


def check_pending_reboot() -> Dict[str, Any]:
    """Sistemde bekleyen bir Windows yeniden başlatması olup olmadığını tespit eder."""
    reboot_pending = False
    reasons = []

    # 1. Component Based Servicing (CBS)
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
        )
        winreg.CloseKey(key)
        reboot_pending = True
        reasons.append("Windows Bileşen Güncellemesi")
    except Exception:
        pass

    # 2. Windows Update Auto Update
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
        )
        winreg.CloseKey(key)
        reboot_pending = True
        reasons.append("Windows Update Güncellemesi")
    except Exception:
        pass

    # Not: PendingFileRenameOperations temiz sistemlerde bile sürücü kilitleri yüzünden
    # sıkça dolu çıktığından tek başına reboot_pending sayılmaz (false-positive önleme).

    return {
        "name": "Bekleyen Yeniden Başlatma",
        "status": not reboot_pending,
        "detail": "Temiz (Yeniden başlatma gerekmiyor)" if not reboot_pending else f"Dikkat: {', '.join(reasons)} için sistem yeniden başlatma bekliyor",
        "critical": False,
    }


def run_all_preflight_checks(required_mb: Optional[int] = None) -> List[Dict[str, Any]]:
    """Tüm ön kontrolleri çalıştırıp sonuç listesi döner."""
    return [
        check_windows_version(),
        check_architecture(),
        check_admin_privileges(),
        check_internet_connection(),
        check_winget_availability(),
        check_disk_space(required_mb),
        check_pending_reboot(),
    ]


def get_interactive_console_user() -> Optional[str]:
    """Aktif etkileşimli konsol oturumunun kullanıcı adını döner."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
        buf = ctypes.c_wchar_p()
        ret_bytes = wintypes.DWORD()
        # WTS_CURRENT_SERVER_HANDLE = 0, WTS_CURRENT_SESSION = -1, WTSUserName = 5
        if wtsapi32.WTSQuerySessionInformationW(0, -1, 5, ctypes.byref(buf), ctypes.byref(ret_bytes)):
            user = buf.value
            wtsapi32.WTSFreeMemory(buf)
            return user
    except Exception:
        pass
    return None


def detect_elevation_user_mismatch() -> Optional[Tuple[str, str]]:
    """
    Uygulama yöneticisi ile masaüstünde oturum açan kullanıcı farklı ise
    (örn: standart kullanıcının UAC'de başka bir yöneticinin parolasını girmesi),
    (process_user, interactive_user) çifti döner; aksi halde None döner.
    """
    if os.name != "nt":
        return None
    try:
        process_user = os.environ.get("USERNAME", "")
        interactive_user = get_interactive_console_user()
        if process_user and interactive_user:
            if process_user.strip().lower() != interactive_user.strip().lower():
                return (process_user.strip(), interactive_user.strip())
    except Exception:
        pass
    return None
