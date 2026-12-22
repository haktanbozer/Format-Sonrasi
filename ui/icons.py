# -*- coding: utf-8 -*-
"""
Kurulu programların simgelerini kullanıcının kendi bilgisayarındaki dosyalardan okur.
Projeyle birlikte hiçbir program logosu dağıtılmaz; simge bulunamazsa harf rozeti kalır.
"""

import ctypes
import os
import re
import struct
import zlib
from typing import Optional, Tuple

ICON_EXTENSIONS = (".exe", ".ico", ".dll")


def parse_icon_location(value: str) -> Optional[Tuple[str, int]]:
    """Kayıt defterindeki DisplayIcon değerini ("C:\\x\\y.exe",0) yol ve simge sırası olarak ayırır.
    Yalnızca yerel sürücü yolları kabul edilir; ağ yolları istemeden uzak sunucuya bağlanmaya yol açardı.
    """
    m = re.fullmatch(r'\s*(?:"([^"]+)"|(.+?))\s*(?:,\s*(-?\d+))?\s*', value or "")
    if not m:
        return None
    path = os.path.expandvars(m.group(1) or m.group(2)).strip()
    if not re.match(r"[A-Za-z]:[\\/]", path) or not path.lower().endswith(ICON_EXTENSIONS):
        return None
    return path, int(m.group(3) or 0)


def encode_png(width: int, height: int, bgra: bytes) -> bytes:
    """Yukarıdan aşağı sıralı 32 bit BGRA pikselleri saydamlığı koruyarak PNG'ye çevirir."""
    rgba = bytearray(bgra)
    rgba[0::4], rgba[2::4] = bgra[2::4], bgra[0::4]
    stride = width * 4
    raw = b"".join(b"\0" + bytes(rgba[y * stride:(y + 1) * stride]) for y in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def load_icon_png(path: str, index: int, size: int) -> Optional[bytes]:
    """Dosyadaki simgeyi istenen piksel boyutunda PNG olarak döner; okunamazsa None."""
    if os.name != "nt" or not os.path.isfile(path):
        return None
    try:
        return _load_icon_png(path, index, size)
    except (OSError, ValueError, ctypes.ArgumentError):
        return None


def _load_icon_png(path: str, index: int, size: int) -> Optional[bytes]:
    from ctypes import wintypes as wt

    class IconInfo(ctypes.Structure):
        _fields_ = [("fIcon", wt.BOOL), ("xHotspot", wt.DWORD), ("yHotspot", wt.DWORD),
                    ("hbmMask", wt.HBITMAP), ("hbmColor", wt.HBITMAP)]

    class BitmapInfo(ctypes.Structure):
        # BITMAPINFOHEADER ve maske bitmap'inin iki renklik paleti
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                    ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD), ("palette", wt.DWORD * 4)]

    user32 = ctypes.WinDLL("user32")
    gdi32 = ctypes.WinDLL("gdi32")
    user32.PrivateExtractIconsW.argtypes = [wt.LPCWSTR, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            ctypes.POINTER(wt.HICON), ctypes.POINTER(wt.UINT), wt.UINT, wt.UINT]
    user32.PrivateExtractIconsW.restype = wt.UINT
    user32.GetIconInfo.argtypes = [wt.HICON, ctypes.POINTER(IconInfo)]
    user32.DestroyIcon.argtypes = [wt.HICON]
    user32.GetDC.argtypes = [wt.HWND]
    user32.GetDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    gdi32.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]
    gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]

    icon, icon_id = wt.HICON(), wt.UINT()
    count = user32.PrivateExtractIconsW(path, index, size, size, ctypes.byref(icon), ctypes.byref(icon_id), 1, 0)
    if count in (0, 0xFFFFFFFF) or not icon:
        return None

    info = IconInfo()
    try:
        if not user32.GetIconInfo(icon, ctypes.byref(info)):
            return None

        def pixels(bitmap) -> Optional[bytearray]:
            header = BitmapInfo(biSize=40, biWidth=size, biHeight=-size, biPlanes=1, biBitCount=32)
            buf = ctypes.create_string_buffer(size * size * 4)
            dc = user32.GetDC(None)
            try:
                lines = gdi32.GetDIBits(dc, bitmap, 0, size, buf, ctypes.byref(header), 0)
            finally:
                user32.ReleaseDC(None, dc)
            return bytearray(buf.raw) if lines == size else None

        color = pixels(info.hbmColor) if info.hbmColor else None
        if color is None:
            return None
        if not any(color[3::4]):
            # Eski biçimli simge: saydamlık ayrı maskede, siyah piksel görünür demektir
            mask = pixels(info.hbmMask)
            if mask is None:
                return None
            color[3::4] = bytes(0 if v else 255 for v in mask[0::4])
        return encode_png(size, size, bytes(color))
    finally:
        for bitmap in (info.hbmMask, info.hbmColor):
            if bitmap:
                gdi32.DeleteObject(bitmap)
        user32.DestroyIcon(icon)
