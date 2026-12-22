"""Zero-Latency (<10ms) Windows Action Engine for Custom Stream Deck.

Supports:
1. open_url     : Opens any URL in Brave / Chrome / Edge / default PC browser
2. launch_app   : Launches any .exe, .lnk shortcut, folder, or steam:// URI
3. hotkey       : Pure ctypes Win32 SendInput keyboard shortcut execution
4. multi_action : Runs an ordered sequence of steps with configurable delay_ms
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import shlex
import subprocess
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path
from typing import Any

# ---------------- Win32 SendInput (Zero-dependency, <5ms) ----------------
user32 = ctypes.WinDLL("user32", use_last_error=True)

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
MAPVK_VK_TO_VSC = 0
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("_pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


VK_MAP: dict[str, int] = {
    "ctrl": 0xA2, "control": 0xA2, "lctrl": 0xA2, "rctrl": 0xA3,
    "shift": 0xA0, "lshift": 0xA0, "rshift": 0xA1,
    "alt": 0xA4, "lalt": 0xA4, "ralt": 0xA5,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "space": 0x20,
    "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "bs": 0x08, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "ins": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "prtsc": 0x2C, "printscreen": 0x2C, "pause": 0x13,
    "volume_mute": 0xAD, "volume_down": 0xAE, "volume_up": 0xAF,
    "media_next": 0xB0, "media_prev": 0xB1, "media_stop": 0xB2, "media_play_pause": 0xB3,
    "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE,
    ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0, "\\": 0xDC, "backslash": 0xDC,
    "num0": 0x60, "num1": 0x61, "num2": 0x62, "num3": 0x63, "num4": 0x64,
    "num5": 0x65, "num6": 0x66, "num7": 0x67, "num8": 0x68, "num9": 0x69,
    "num_mul": 0x6A, "num_add": 0x6B, "num_sub": 0x6D, "num_dec": 0x6E, "num_div": 0x6F,
}
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_c] = ord(_c.upper())
for _d in "0123456789":
    VK_MAP[_d] = ord(_d)
for _n in range(1, 25):
    VK_MAP[f"f{_n}"] = 0x6F + _n

EXTENDED_VKS = {
    0xA3, 0xA5, 0x5B, 0x5C, 0x2D, 0x2E, 0x24, 0x23, 0x21, 0x22,
    0x25, 0x26, 0x27, 0x28, 0x2C, 0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3,
}

BROWSER_PATHS: dict[str, list[str]] = {
    "brave": [
        r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%ProgramFiles(x86)%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
    "chrome": [
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    ],
    "edge": [
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
    ],
}

_RESOLVED_BROWSERS: dict[str, Path | None] = {}


def resolve_browser(name: str) -> Path | None:
    key = (name or "default").strip().lower()
    if key in ("default", ""):
        return None
    if key in _RESOLVED_BROWSERS:
        return _RESOLVED_BROWSERS[key]
    for raw in BROWSER_PATHS.get(key, []):
        p = Path(os.path.expandvars(raw))
        if p.exists():
            _RESOLVED_BROWSERS[key] = p
            return p
    _RESOLVED_BROWSERS[key] = None
    return None


def send_hotkey_fast(keys: str) -> None:
    """Reliable Win32 SendInput hotkey dispatch (65ms hold so Discord & SteelSeries GG always register)."""
    parts = [p.strip().lower() for p in (keys or "").split("+") if p.strip()]
    if not parts:
        raise ValueError("الاختصار فارغ")
    vks: list[int] = []
    for part in parts:
        vk = VK_MAP.get(part)
        if vk is None:
            raise ValueError(f"المفتاح '{part}' غير معروف")
        vks.append(vk)

    def _send_one(vk: int, key_up: bool = False) -> None:
        scan = user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
        flags = 0
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        if key_up:
            flags |= KEYEVENTF_KEYUP
        inp = INPUT(
            type=INPUT_KEYBOARD,
            union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)),
        )
        sent = user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        if sent != 1:
            err = ctypes.get_last_error()
            raise OSError(f"SendInput failed for vk=0x{vk:02X} (err={err})")

    for idx, vk in enumerate(vks):
        _send_one(vk, key_up=False)
        if len(vks) > 1 and idx < len(vks) - 1:
            time.sleep(0.015)

    time.sleep(0.065)

    for idx, vk in enumerate(reversed(vks)):
        _send_one(vk, key_up=True)
        if len(vks) > 1 and idx < len(vks) - 1:
            time.sleep(0.012)


shell32 = ctypes.WinDLL("shell32", use_last_error=True)
SW_SHOWNORMAL = 1
ASFW_ANY = 0xFFFFFFFF


def _shell_open_foreground(target: str, params: str = "") -> None:
    """Launch a URL or application via Win32 ShellExecuteW so it ALWAYS appears in the foreground."""
    try:
        user32.AllowSetForegroundWindow(ASFW_ANY)
    except Exception:
        pass
    ret = shell32.ShellExecuteW(None, "open", target, params or None, None, SW_SHOWNORMAL)
    if ret <= 32:
        raise OSError(f"فشل التشغيل (Win32 ShellExecute code {ret}): {target}")


def _exec_single_sync(action: dict[str, Any]) -> str:
    a_type = (action.get("action_type") or "").strip().lower()

    if a_type == "open_url":
        url = (action.get("url") or "").strip()
        if not url:
            raise ValueError("الرابط فارغ")
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
            url = "https://" + url
        browser_name = (action.get("browser") or "default").strip().lower()
        browser_exe = resolve_browser(browser_name)
        if browser_exe:
            _shell_open_foreground(str(browser_exe), f'"{url}"')
            return f"تم فتح الرابط في {browser_name.title()}"
        _shell_open_foreground(url)
        return "تم فتح الرابط"

    if a_type == "launch_app":
        raw_path = (action.get("path") or "").strip()
        args = (action.get("args") or "").strip()
        if not raw_path:
            raise ValueError("مسار البرنامج غير محدد")
        if "://" in raw_path:
            _shell_open_foreground(raw_path)
            return f"تم التشغيل ({raw_path})"

        expanded = os.path.expandvars(raw_path)
        target = Path(expanded)
        if not target.exists():
            low = target.name.lower()
            if low == "spotify.exe":
                _shell_open_foreground("spotify:")
                return "تم تشغيل Spotify"
            if low == "brave.exe" and args.startswith(("http://", "https://")):
                _shell_open_foreground(args)
                return "تم فتح الرابط في المتصفح الافتراضي"
            raise FileNotFoundError(f"المسار غير موجود: {expanded}")

        if target.is_dir() or not args:
            _shell_open_foreground(str(target))
            return f"تم تشغيل {target.name}"

        _shell_open_foreground(str(target), args)
        return f"تم تشغيل {target.name}"

    if a_type == "hotkey":
        keys = (action.get("keys") or "").strip()
        send_hotkey_fast(keys)
        return f"تم إرسال الاختصار ({keys})"

    raise ValueError(f"نوع أمر غير مدعوم: {a_type}")


class ActionEngine:
    def __init__(self) -> None:
        self.toggle_states: dict[str, bool] = {}

    async def execute_button(self, btn: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        btn_id = btn.get("id", "")
        a_type = (btn.get("action_type") or "").strip().lower()

        try:
            if a_type == "multi_action":
                steps = btn.get("steps") or []
                if not steps:
                    raise ValueError("لا توجد خطوات داخل سلسلة الأوامر")
                msgs: list[str] = []
                for step in steps:
                    delay_ms = int(step.get("delay_ms") or 0)
                    if delay_ms > 0:
                        await asyncio.sleep(delay_ms / 1000.0)
                    msg = await asyncio.to_thread(_exec_single_sync, step)
                    msgs.append(msg)
                summary = " ← ".join(msgs)
            else:
                summary = await asyncio.to_thread(_exec_single_sync, btn)

            new_toggle: bool | None = None
            if btn.get("toggle"):
                new_toggle = not self.toggle_states.get(btn_id, False)
                self.toggle_states[btn_id] = new_toggle

            exec_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": True,
                "button_id": btn_id,
                "message": summary,
                "exec_ms": exec_ms,
                "toggle_state": new_toggle,
            }
        except Exception as exc:
            exec_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "button_id": btn_id,
                "error": str(exc) or exc.__class__.__name__,
                "exec_ms": exec_ms,
            }


def discover_pc_items() -> dict[str, list[dict[str, str]]]:
    """Quickly scan installed Steam games and common apps for 1-click button creation."""
    apps_catalog = [
        ("Discord", "svg:discord", [r"%LOCALAPPDATA%\Discord\Update.exe"], "--processStart Discord.exe"),
        ("Spotify", "svg:spotify", [r"%APPDATA%\Spotify\Spotify.exe", r"%LOCALAPPDATA%\Microsoft\WindowsApps\Spotify.exe"], ""),
        ("Brave", "svg:brave", BROWSER_PATHS["brave"], ""),
        ("Google Chrome", "svg:globe", BROWSER_PATHS["chrome"], ""),
        ("Antigravity", "svg:antigravity", [r"%LOCALAPPDATA%\Programs\Antigravity\Antigravity.exe"], ""),
        ("SteelSeries GG", "svg:steelseries", [r"%ProgramFiles%\SteelSeries\GG\SteelSeriesGG.exe"], ""),
        ("OBS Studio", "svg:obs", [r"%ProgramFiles%\obs-studio\bin\64bit\obs64.exe"], ""),
    ]
    apps: list[dict[str, str]] = []
    for name, icon, paths, args in apps_catalog:
        for raw in paths:
            p = Path(os.path.expandvars(raw))
            if p.exists():
                apps.append({"name": name, "icon": icon, "path": str(p), "args": args})
                break

    games: list[dict[str, str]] = []
    steam_dirs = [
        Path(os.path.expandvars(r"%ProgramFiles(x86)%\Steam\steamapps")),
        Path(os.path.expandvars(r"%ProgramFiles%\Steam\steamapps")),
        Path(r"D:\SteamLibrary\steamapps"),
    ]
    seen: set[str] = set()
    for sdir in steam_dirs:
        if not sdir.exists():
            continue
        for acf in sdir.glob("appmanifest_*.acf"):
            try:
                txt = acf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            m_id = re.search(r'"appid"\s+"(\d+)"', txt)
            m_name = re.search(r'"name"\s+"([^"]+)"', txt)
            if not m_id or not m_name:
                continue
            aid, gname = m_id.group(1), m_name.group(1).strip()
            if aid in seen or "redistributable" in gname.lower():
                continue
            seen.add(aid)
            icon = "svg:gamepad"
            if "dead by daylight" in gname.lower():
                icon = "svg:dbd"
            elif "call of duty" in gname.lower():
                icon = "svg:cod_mw4"
            games.append({"name": gname, "icon": icon, "path": f"steam://rungameid/{aid}", "args": ""})
    games.sort(key=lambda x: x["name"].lower())
    return {"apps": apps, "games": games}
