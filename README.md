# 🎛️ Custom Stream Deck (FastAPI + WebSockets)

An ultra-fast (<10ms latency), lightweight, open-source **Windows Stream Deck** with a **Dark Neon Red & Black Glassmorphism PWA** for iPhone, iPad, and desktop browsers.

تطبيق **ستريم ديك مخصص** فائق السرعة والاستجابة (أقل من `10ms`) مبني بـ **FastAPI + WebSockets** مع واجهة زجاجية داكنة للآيفون والآيباد والبي سي.

---

## ✨ Features

- **Zero-Latency WebSockets (`/ws`):** FastAPI + Uvicorn + batched Win32 `SendInput` (<10ms command dispatch).
- **Instant Wake Auto-Reconnect:** Automatically detects iPhone/iPad screen lock & wake (`visibilitychange`, `focus`, `pageshow`, `online`, heartbeat) and reconnects instantly without refreshing Safari.
- **System Tray App:** Runs quietly next to the Windows clock with quick QR pairing and single-instance protection.
- **Fully Custom Buttons (`buttons.json`):** Add, edit, delete, and drag-reorder buttons directly from iPad/iPhone/PC:
  - `open_url` — Open any website (YouTube, TikTok, Twitch, Pinterest, etc.) in Brave, Chrome, Edge, or default browser.
  - `launch_app` — Launch `.exe`, shortcuts, or Steam games (with automatic PC & Steam game discovery).
  - `hotkey` — Instant Win32 keyboard shortcuts with built-in Hotkey Recorder.
  - `multi_action` — Sequential multi-step macros with configurable delays.
- **PIN Protection & Optional HTTPS QR Tunnel:** Protects access with PIN + rate-limiting.

---

## 🚀 Quick Start (From Source)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\pythonw.exe app\tray.py
```

Or double-click `Start-StreamDeck.bat`.

---

## 🛡️ Code Signing

Free code signing provided by [SignPath.io](https://signpath.io), certificate by [SignPath Foundation](https://signpath.org).  
See [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md) for our signing & privacy policies.

## 📄 License

Licensed under the [MIT License](LICENSE).
