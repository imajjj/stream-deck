"""Automatic icon & artwork fetcher for websites, Steam games, and Windows executables."""

from __future__ import annotations

import ctypes
import hashlib
import io
import json
import os
import re
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"
HOST_RE = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,}$", re.IGNORECASE)
STEAM_RE = re.compile(r"steam://(?:rungameid|run)/(\d+)", re.IGNORECASE)


def _download_bytes(
    url: str,
    timeout: float = 5.0,
    max_bytes: int = 8 * 1024 * 1024,
) -> tuple[bytes, str] | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) >= 400:
                return None
            data = resp.read(max_bytes + 1)
            if not data or len(data) > max_bytes:
                return None
            ctype = resp.headers.get("Content-Type", "")
            return data, ctype
    except Exception:
        return None


def _save_as_png_or_jpg(
    data: bytes,
    uploads_dir: Path,
    prefix: str,
    prefer_jpg: bool = False,
) -> str | None:
    try:
        with Image.open(io.BytesIO(data)) as im:
            w, h = im.size
            if w < 16 or h < 16:
                return None
            fmt = (im.format or "").upper()
            uploads_dir.mkdir(parents=True, exist_ok=True)
            if prefer_jpg and fmt == "JPEG":
                fname = f"{prefix}.jpg"
                (uploads_dir / fname).write_bytes(data)
                return f"/uploads/{fname}"
            rgba = im.convert("RGBA")
            fname = f"{prefix}.png"
            rgba.save(uploads_dir / fname, format="PNG")
            return f"/uploads/{fname}"
    except Exception:
        return None


def _save_trimmed_logo_png(data: bytes, uploads_dir: Path, prefix: str) -> str | None:
    try:
        with Image.open(io.BytesIO(data)) as im:
            rgba = im.convert("RGBA")
            bbox = rgba.getbbox()
            if bbox:
                rgba = rgba.crop(bbox)
            w, h = rgba.size
            if max(w, h) < 16 or min(w, h) < 8:
                return None
            if w > 2048 or h > 2048:
                rgba.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            uploads_dir.mkdir(parents=True, exist_ok=True)
            fname = f"{prefix}.png"
            rgba.save(uploads_dir / fname, format="PNG")
            return f"/uploads/{fname}"
    except Exception:
        return None


def _resolve_lnk_target(lnk_path: str) -> str | None:
    try:
        escaped = lnk_path.replace("'", "''")
        cmd = [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"(New-Object -ComObject WScript.Shell).CreateShortcut('{escaped}').TargetPath",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=4)
        target = (res.stdout or "").strip()
        return target if target and Path(target).exists() else None
    except Exception:
        return None


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", ctypes.c_int),
        ("xHotspot", ctypes.c_uint32),
        ("yHotspot", ctypes.c_uint32),
        ("hbmMask", ctypes.c_void_p),
        ("hbmColor", ctypes.c_void_p),
    ]


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", ctypes.c_long),
        ("bmWidth", ctypes.c_long),
        ("bmHeight", ctypes.c_long),
        ("bmWidthBytes", ctypes.c_long),
        ("bmPlanes", ctypes.c_uint16),
        ("bmBitsPixel", ctypes.c_uint16),
        ("bmBits", ctypes.c_void_p),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


def extract_exe_icon_png(exe_path: str, uploads_dir: Path) -> str | None:
    if os.name != "nt":
        return None
    cleaned = os.path.expandvars((exe_path or "").strip().strip('"').strip("'"))
    if not cleaned:
        return None
    p = Path(cleaned)
    if not p.exists():
        return None
    if p.suffix.lower() == ".lnk":
        resolved = _resolve_lnk_target(str(p))
        if not resolved:
            return None
        p = Path(resolved)
    if p.suffix.lower() not in (".exe", ".ico"):
        return None

    digest = hashlib.sha1(str(p).lower().encode("utf-8")).hexdigest()[:10]
    out_name = f"auto_exe_{digest}.png"
    out_path = uploads_dir / out_name
    if out_path.exists() and out_path.stat().st_size > 100:
        return f"/uploads/{out_name}"

    if p.suffix.lower() == ".ico":
        try:
            with Image.open(p) as im:
                if im.size[0] >= 16 and im.size[1] >= 16:
                    uploads_dir.mkdir(parents=True, exist_ok=True)
                    im.convert("RGBA").save(out_path, format="PNG")
                    return f"/uploads/{out_name}"
        except Exception:
            return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    user32.PrivateExtractIconsW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_uint),
        ctypes.c_uint,
        ctypes.c_uint,
    ]
    user32.GetIconInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ICONINFO)]
    user32.DestroyIcon.argtypes = [ctypes.c_void_p]
    user32.GetDC.restype = ctypes.c_void_p
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.GetObjectW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.GetDIBits.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint,
    ]

    for size in (256, 128, 64, 48, 32):
        hicon = ctypes.c_void_p()
        icon_id = ctypes.c_uint()
        n = user32.PrivateExtractIconsW(
            str(p), 0, size, size, ctypes.byref(hicon), ctypes.byref(icon_id), 1, 0
        )
        if not n or not hicon.value:
            continue
        try:
            ii = _ICONINFO()
            if not user32.GetIconInfo(hicon.value, ctypes.byref(ii)):
                continue
            try:
                if not ii.hbmColor:
                    continue
                bm = _BITMAP()
                gdi32.GetObjectW(ii.hbmColor, ctypes.sizeof(bm), ctypes.byref(bm))
                w, h = bm.bmWidth, bm.bmHeight
                if w < 16 or h < 16:
                    continue
                bmi = _BITMAPINFOHEADER()
                bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                bmi.biWidth = w
                bmi.biHeight = -h  # top-down DIB
                bmi.biPlanes = 1
                bmi.biBitCount = 32
                bmi.biCompression = 0
                buf = ctypes.create_string_buffer(w * h * 4)
                hdc = user32.GetDC(None)
                if not hdc:
                    continue
                try:
                    lines = gdi32.GetDIBits(hdc, ii.hbmColor, 0, h, buf, ctypes.byref(bmi), 0)
                finally:
                    user32.ReleaseDC(None, hdc)
                if not lines:
                    continue
                img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).copy()
                # Check non-empty image and handle icons with zeroed alpha channel
                r_band, g_band, b_band, a_band = img.split()
                if a_band.getbbox() is None:
                    if not (r_band.getbbox() or g_band.getbbox() or b_band.getbbox()):
                        continue
                    px = img.load()
                    for yy in range(h):
                        for xx in range(w):
                            rv, gv, bv, _ = px[xx, yy]
                            if rv or gv or bv:
                                px[xx, yy] = (rv, gv, bv, 255)
                uploads_dir.mkdir(parents=True, exist_ok=True)
                img.save(out_path, format="PNG")
                return f"/uploads/{out_name}"
            finally:
                if ii.hbmColor:
                    gdi32.DeleteObject(ii.hbmColor)
                if ii.hbmMask:
                    gdi32.DeleteObject(ii.hbmMask)
        finally:
            user32.DestroyIcon(hicon.value)
    return None


def _suggest_label_from_host(host: str) -> str:
    clean = host.lower().strip(".")
    for prefix in ("www.", "m.", "app.", "web."):
        if clean.startswith(prefix):
            clean = clean[len(prefix):]
    parts = [p for p in clean.split(".") if p]
    if not parts:
        return ""
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "gov", "edu"):
        brand = parts[-3]
    elif len(parts) >= 2:
        brand = parts[-2]
    else:
        brand = parts[0]
    return brand.replace("-", " ").replace("_", " ").strip().title()


def fetch_website_icon(url: str, uploads_dir: Path) -> dict[str, Any]:
    raw = (url or "").strip()
    if not raw:
        return {"ok": False, "error": "أدخل رابط الموقع أولاً"}
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw):
        raw = "https://" + raw
    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower().strip(".")
    if not host or not HOST_RE.match(host):
        return {"ok": False, "error": "رابط الموقع غير صالح"}

    suggested_label = _suggest_label_from_host(host)
    digest = hashlib.sha1(host.encode("utf-8")).hexdigest()[:10]
    prefix = f"auto_web_{digest}"
    cached = uploads_dir / f"{prefix}.png"
    if cached.exists() and cached.stat().st_size > 100:
        return {
            "ok": True,
            "icon": f"/uploads/{prefix}.png",
            "icon_fill": False,
            "suggested_label": suggested_label,
        }

    q_host = urllib.parse.quote(host)
    candidates = [
        f"https://www.google.com/s2/favicons?domain={q_host}&sz=256",
        f"https://icons.duckduckgo.com/ip3/{q_host}.ico",
        f"https://{host}/apple-touch-icon.png",
        f"https://{host}/favicon.ico",
    ]
    for cand in candidates:
        dl = _download_bytes(cand, timeout=4.5, max_bytes=2 * 1024 * 1024)
        if not dl:
            continue
        data, _ = dl
        saved = _save_as_png_or_jpg(data, uploads_dir, prefix, prefer_jpg=False)
        if saved:
            return {
                "ok": True,
                "icon": saved,
                "icon_fill": False,
                "suggested_label": suggested_label,
            }
    return {"ok": False, "error": "تعذر جلب أيقونة الموقع"}


def fetch_steam_artwork(appid: str, uploads_dir: Path) -> str | None:
    aid = str(appid or "").strip()
    if not aid.isdigit():
        return None

    # 1. Prefer official transparent Steam logo.png (auto-trimmed of empty borders)
    logo_prefix = f"auto_steam_logo_{aid}"
    cached_logo = uploads_dir / f"{logo_prefix}.png"
    if cached_logo.exists() and cached_logo.stat().st_size > 200:
        return f"/uploads/{logo_prefix}.png"

    pf86 = os.path.expandvars(r"%ProgramFiles(x86)%\Steam\appcache\librarycache")
    local_logo_candidates = [
        Path(pf86) / f"{aid}_logo.png",
        Path(pf86) / aid / "logo.png",
    ]
    for lp in local_logo_candidates:
        if lp.exists() and lp.stat().st_size > 200:
            try:
                saved = _save_trimmed_logo_png(lp.read_bytes(), uploads_dir, logo_prefix)
                if saved:
                    return saved
            except OSError:
                continue

    logo_cdn_urls = [
        f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{aid}/logo_2x.png",
        f"https://cdn.akamai.steamstatic.com/steam/apps/{aid}/logo_2x.png",
        f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{aid}/logo.png",
        f"https://cdn.akamai.steamstatic.com/steam/apps/{aid}/logo.png",
    ]
    for url in logo_cdn_urls:
        dl = _download_bytes(url, timeout=5.0, max_bytes=4 * 1024 * 1024)
        if not dl:
            continue
        saved = _save_trimmed_logo_png(dl[0], uploads_dir, logo_prefix)
        if saved:
            return saved

    # 2. Fallback to Steam header.jpg if no transparent logo.png exists
    prefix = f"auto_steam_{aid}"
    cached_jpg = uploads_dir / f"{prefix}.jpg"
    if cached_jpg.exists() and cached_jpg.stat().st_size > 500:
        return f"/uploads/{prefix}.jpg"
    cached_png = uploads_dir / f"{prefix}.png"
    if cached_png.exists() and cached_png.stat().st_size > 500:
        return f"/uploads/{prefix}.png"

    local_candidates = [
        Path(pf86) / f"{aid}_header.jpg",
        Path(pf86) / aid / "header.jpg",
        Path(pf86) / f"{aid}_library_600x900.jpg",
    ]
    for lp in local_candidates:
        if lp.exists() and lp.stat().st_size > 500:
            try:
                saved = _save_as_png_or_jpg(lp.read_bytes(), uploads_dir, prefix, prefer_jpg=True)
                if saved:
                    return saved
            except OSError:
                continue

    cdn_urls = [
        f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{aid}/header.jpg",
        f"https://cdn.akamai.steamstatic.com/steam/apps/{aid}/header.jpg",
    ]
    for url in cdn_urls:
        dl = _download_bytes(url, timeout=5.0, max_bytes=4 * 1024 * 1024)
        if not dl:
            continue
        saved = _save_as_png_or_jpg(dl[0], uploads_dir, prefix, prefer_jpg=True)
        if saved:
            return saved
    return None


def search_steam_game_art(query: str, uploads_dir: Path) -> tuple[str | None, str | None]:
    q = (query or "").strip()
    if len(q) < 2:
        return None, None
    url = (
        "https://store.steampowered.com/api/storesearch/?term="
        + urllib.parse.quote(q)
        + "&l=english&cc=US"
    )
    dl = _download_bytes(url, timeout=4.0, max_bytes=1024 * 1024)
    if not dl:
        return None, None
    try:
        payload = json.loads(dl[0].decode("utf-8", errors="ignore"))
        items = payload.get("items") or []
        if not items:
            return None, None
        first = items[0]
        appid = str(first.get("id") or "")
        name = str(first.get("name") or "").strip() or None
        art = fetch_steam_artwork(appid, uploads_dir)
        return art, name
    except Exception:
        return None, None


def resolve_auto_icon(
    action_type: str,
    url: str = "",
    path: str = "",
    label: str = "",
    uploads_dir: Path | None = None,
) -> dict[str, Any]:
    if uploads_dir is None:
        return {"ok": False, "error": "مجلد الرفع غير متوفر"}

    a_type = (action_type or "").strip().lower()
    clean_url = (url or "").strip()
    clean_path = (path or "").strip()
    clean_label = (label or "").strip()

    if a_type == "open_url" and clean_url:
        return fetch_website_icon(clean_url, uploads_dir)

    if a_type == "launch_app":
        m_steam = STEAM_RE.search(clean_path)
        if m_steam:
            art = fetch_steam_artwork(m_steam.group(1), uploads_dir)
            if art:
                return {"ok": True, "icon": art, "icon_fill": False}
            return {"ok": False, "error": "تعذر جلب غلاف لعبة Steam"}

        if re.match(r"^https?://", clean_path, re.IGNORECASE):
            return fetch_website_icon(clean_path, uploads_dir)

        if clean_path:
            exe_icon = extract_exe_icon_png(clean_path, uploads_dir)
            if exe_icon:
                expanded = os.path.expandvars(clean_path.strip('"').strip("'"))
                return {
                    "ok": True,
                    "icon": exe_icon,
                    "icon_fill": False,
                    "suggested_label": Path(expanded).stem,
                }

        if clean_label and clean_label != "زر جديد":
            art, matched_name = search_steam_game_art(clean_label, uploads_dir)
            if art:
                res: dict[str, Any] = {"ok": True, "icon": art, "icon_fill": False}
                if matched_name:
                    res["suggested_label"] = matched_name
                return res

    return {"ok": False, "error": "أدخل رابط موقع أو مسار لعبة/برنامج أولاً"}
