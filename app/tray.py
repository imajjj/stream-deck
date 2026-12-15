"""Ultra-Light Windows System Tray Host for FastAPI Custom Stream Deck."""

from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

if getattr(sys, "frozen", False):
    ROOT_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", ROOT_DIR))
else:
    ROOT_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = ROOT_DIR
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import pystray
import uvicorn
from PIL import Image, ImageDraw

from app.engine import BROWSER_PATHS
from app.main import create_app, get_lan_ip


def _set_clipboard(text: str) -> None:
    user32 = ctypes.WinDLL("user32")
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    user32.OpenClipboard.argtypes = [ctypes.c_void_p]
    user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    encoded = (text + "\0").encode("utf-16-le")
    hmem = kernel32.GlobalAlloc(0x0002, len(encoded))
    ptr = kernel32.GlobalLock(hmem)
    ctypes.memmove(ptr, encoded, len(encoded))
    kernel32.GlobalUnlock(hmem)
    if user32.OpenClipboard(None):
        try:
            user32.EmptyClipboard()
            user32.SetClipboardData(13, hmem)
        finally:
            user32.CloseClipboard()


def _is_port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.25)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _pick_free_port(preferred: int = 8899) -> int:
    for p in range(preferred, preferred + 25):
        if not _is_port_open(p):
            return p
    return preferred


def _detect_browser() -> Path | None:
    order = ["brave", "chrome", "edge"]
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice",
        ) as k:
            pid = str(winreg.QueryValueEx(k, "ProgId")[0]).lower()
            if "chrome" in pid:
                order = ["chrome", "brave", "edge"]
            elif "edge" in pid:
                order = ["edge", "brave", "chrome"]
    except Exception:
        pass
    for b in order:
        for raw in BROWSER_PATHS.get(b, []):
            p = Path(os.path.expandvars(raw))
            if p.exists():
                return p
    return None


def open_app_window(url: str) -> None:
    browser = _detect_browser()
    if browser:
        try:
            subprocess.Popen(
                [str(browser), f"--app={url}", "--new-window", "--window-size=1080,680"],
                shell=False,
            )
            return
        except Exception:
            pass
    os.startfile(url)


def make_tray_icon() -> Image.Image:
    icon_file = BUNDLE_DIR / "static" / "icons" / "icon-192.png"
    if icon_file.exists():
        return Image.open(icon_file).resize((64, 64))
    img = Image.new("RGBA", (64, 64), (7, 7, 10, 255))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([6, 6, 28, 28], radius=6, fill=(239, 68, 68, 255))
    d.rounded_rectangle([36, 6, 58, 28], radius=6, fill=(45, 45, 55, 255))
    d.rounded_rectangle([6, 36, 28, 58], radius=6, fill=(45, 45, 55, 255))
    d.rounded_rectangle([36, 36, 58, 58], radius=6, fill=(220, 38, 38, 255))
    return img


def main() -> None:
    # Redirect stdio safely to app.log when launched via pythonw.exe
    log_path = ROOT_DIR / "app.log"
    if sys.stdout is None or sys.stderr is None:
        try:
            log_fp = log_path.open("a", encoding="utf-8", buffering=1)
        except OSError:
            log_fp = open(os.devnull, "w", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = log_fp
        if sys.stderr is None:
            sys.stderr = log_fp

    preferred_port = 8899
    cfg_file = ROOT_DIR / "buttons.json"
    if cfg_file.exists():
        try:
            preferred_port = int(json.loads(cfg_file.read_text(encoding="utf-8")).get("settings", {}).get("port", 8899))
        except Exception:
            pass

    # Single-instance Windows Mutex: prevents duplicate background servers 100%
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    mutex = kernel32.CreateMutexW(None, False, "Global\\CustomStreamDeck_FastAPI_SingleInstance")
    already_running = (ctypes.get_last_error() == 183)  # ERROR_ALREADY_EXISTS

    if already_running or _is_port_open(preferred_port):
        for p_try in range(preferred_port, preferred_port + 10):
            if _is_port_open(p_try):
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{p_try}/api/auth/status", timeout=1.5) as r:
                        info = json.loads(r.read().decode("utf-8"))
                        tok = info.get("local_token", "")
                        open_app_window(f"http://127.0.0.1:{p_try}/?token={tok}" if tok else f"http://127.0.0.1:{p_try}/")
                        return
                except Exception:
                    continue
        if already_running:
            return

    port = _pick_free_port(preferred_port)
    api, runtime = create_app(port=port)

    config = uvicorn.Config(api, host="0.0.0.0", port=port, log_level="warning", access_log=False)
    uv_server = uvicorn.Server(config)

    srv_thread = threading.Thread(target=uv_server.run, daemon=True)
    srv_thread.start()

    # Wait briefly until uvicorn binds
    for _ in range(40):
        if _is_port_open(port):
            break
        time.sleep(0.1)

    local_url = f"http://127.0.0.1:{port}/?token={runtime.local_token}"

    def on_open(_icon=None, _item=None) -> None:
        open_app_window(local_url)

    def on_show_qr(_icon=None, _item=None) -> None:
        open_app_window(f"{local_url}&qr=1")

    def on_copy_link(icon, _item=None) -> None:
        url = runtime.tunnel.public_url or f"http://{get_lan_ip()}:{port}"
        try:
            _set_clipboard(url)
            icon.notify(f"تم نسخ الرابط:\n{url}", "Custom Stream Deck")
        except Exception:
            pass

    def on_quit(icon, _item=None) -> None:
        uv_server.should_exit = True
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("🎛️ فتح لوحة التحكم", on_open, default=True),
        pystray.MenuItem("📱 إظهار كود QR للربط", on_show_qr),
        pystray.MenuItem("📋 نسخ رابط الجوال / الآيباد", on_copy_link),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("❌ إغلاق السيرفر", on_quit),
    )

    tray = pystray.Icon("StreamDeckFastAPI", make_tray_icon(), f"Custom Stream Deck (:{port})", menu)

    if "--tray" not in sys.argv:
        threading.Timer(0.25, on_open).start()

    try:
        tray.run()
    finally:
        uv_server.should_exit = True


if __name__ == "__main__":
    main()
