"""Independent buttons.json persistence store with atomic writes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_DATA: dict[str, Any] = {
    "settings": {
        "title": "CUSTOM STREAM DECK",
        "port": 8899,
        "pin_enabled": True,
        "pin_code": "1234",
        "cols_mobile": 3,
        "cols_tablet": 5,
        "accent": "#ef4444",
        "bg_image": "",
        "bg_dim": 55,
        "bg_blur": 0,
        "bg_zoom": 100,
        "bg_fit": "cover",
        "instant_https": True,
        "sound_feedback": True,
        "haptic_feedback": True,
        "eco_mode": True,
    },
    "buttons": [
        {
            "id": "btn_youtube",
            "label": "يوتيوب",
            "icon": "svg:youtube",
            "color": "#ef4444",
            "action_type": "open_url",
            "url": "https://www.youtube.com",
            "browser": "brave",
            "toggle": False,
        },
        {
            "id": "btn_tiktok",
            "label": "تيك توك",
            "icon": "svg:tiktok",
            "color": "#f43f5e",
            "action_type": "open_url",
            "url": "https://www.tiktok.com",
            "browser": "brave",
            "toggle": False,
        },
        {
            "id": "btn_twitch",
            "label": "تويتش",
            "icon": "svg:twitch",
            "color": "#a855f7",
            "action_type": "open_url",
            "url": "https://www.twitch.tv",
            "browser": "brave",
            "toggle": False,
        },
        {
            "id": "btn_dbd",
            "label": "Dead by Daylight",
            "icon": "svg:dbd",
            "color": "#dc2626",
            "action_type": "launch_app",
            "path": "steam://rungameid/381210",
            "args": "",
            "toggle": False,
        },
        {
            "id": "btn_mw4",
            "label": "MW4",
            "icon": "svg:cod_mw4",
            "color": "#ef4444",
            "action_type": "launch_app",
            "path": "steam://rungameid/1938090",
            "args": "",
            "toggle": False,
        },
        {
            "id": "btn_spotify",
            "label": "سبوتفاي",
            "icon": "svg:spotify",
            "color": "#22c55e",
            "action_type": "launch_app",
            "path": "%APPDATA%\\Spotify\\Spotify.exe",
            "args": "",
            "toggle": False,
        },
        {
            "id": "btn_mute_mic",
            "label": "كتم المايك",
            "icon": "svg:mic",
            "active_label": "المايك مكتوم",
            "active_icon": "svg:mic_off",
            "color": "#10b981",
            "active_color": "#ef4444",
            "action_type": "hotkey",
            "keys": "delete",
            "toggle": True,
        },
        {
            "id": "btn_deafen",
            "label": "كتم الصوت",
            "icon": "svg:headphones",
            "active_label": "السماعة مكتومة",
            "active_icon": "svg:deafen",
            "color": "#3b82f6",
            "active_color": "#dc2626",
            "action_type": "hotkey",
            "keys": "ctrl+shift+d",
            "toggle": True,
        },
        {
            "id": "btn_clip_gg",
            "label": "حفظ لقطة GG",
            "icon": "svg:steelseries",
            "color": "#f97316",
            "action_type": "hotkey",
            "keys": "\\",
            "toggle": False,
        },
        {
            "id": "btn_multi_setup",
            "label": "تجهيز سريع",
            "icon": "svg:rocket",
            "color": "#ef4444",
            "action_type": "multi_action",
            "toggle": False,
            "steps": [
                {
                    "action_type": "open_url",
                    "url": "https://www.youtube.com",
                    "browser": "brave",
                    "delay_ms": 0,
                },
                {
                    "action_type": "open_url",
                    "url": "https://www.tiktok.com",
                    "browser": "brave",
                    "delay_ms": 350,
                },
            ],
        },
    ],
}


class ButtonsStore:
    def __init__(self, json_path: Path) -> None:
        self.path = json_path
        self.data: dict[str, Any] = {}
        self.load()

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            self.data = json.loads(json.dumps(DEFAULT_DATA))
            self.save(self.data)
            return self.data
        try:
            raw = self.path.read_text(encoding="utf-8")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict) or "buttons" not in parsed:
                raise ValueError("Invalid buttons.json schema")
            # Merge missing default settings safely
            merged_settings = dict(DEFAULT_DATA["settings"])
            merged_settings.update(parsed.get("settings") or {})
            parsed["settings"] = merged_settings
            self.data = parsed
        except Exception:
            self.data = json.loads(json.dumps(DEFAULT_DATA))
            self.save(self.data)
        return self.data

    def save(self, new_data: dict[str, Any]) -> dict[str, Any]:
        self.data = new_data
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(new_data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        return self.data

    def find_button(self, button_id: str) -> dict[str, Any] | None:
        for btn in self.data.get("buttons", []):
            if btn.get("id") == button_id:
                return btn
        return None
