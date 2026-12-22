"""FastAPI + Native WebSocket Server for Zero-Latency Custom Stream Deck."""

from __future__ import annotations

import asyncio
import ctypes
import gc
import io
import json
import os
import secrets
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from app.engine import ActionEngine, discover_pc_items
from app.store import ButtonsStore
from app.tunnel import QuickTunnel


def _trim_memory(pid: int | None = None) -> None:
    if pid is None:
        gc.collect()
    if os.name != "nt":
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
        if pid is None:
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p
            psapi.EmptyWorkingSet(kernel32.GetCurrentProcess())
            return
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        hproc = kernel32.OpenProcess(0x0500, False, pid)
        if hproc:
            try:
                psapi.EmptyWorkingSet(hproc)
            finally:
                kernel32.CloseHandle(hproc)
    except Exception:
        pass

if getattr(sys, "frozen", False):
    ROOT_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", ROOT_DIR))
else:
    ROOT_DIR = Path(__file__).resolve().parent.parent
    BUNDLE_DIR = ROOT_DIR
STATIC_DIR = BUNDLE_DIR / "static"
UPLOADS_DIR = ROOT_DIR / "uploads"
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"}
ALLOWED_BG_EXTS = ALLOWED_IMAGE_EXTS | {".mp4", ".webm"}
MAX_UPLOAD_BYTES = 35 * 1024 * 1024
MAX_BG_UPLOAD_BYTES = 100 * 1024 * 1024


def get_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class DeckRuntime:
    def __init__(self, root_dir: Path, port: int | None = None) -> None:
        self.root_dir = root_dir
        self.store = ButtonsStore(root_dir / "buttons.json")
        self.engine = ActionEngine()
        self.port = port or int(self.store.data["settings"].get("port", 8899))
        self.clients: set[WebSocket] = set()
        self.tokens: set[str] = set()
        self.local_token = secrets.token_urlsafe(24)
        self.tokens.add(self.local_token)
        self.pin_failures: dict[str, list[float]] = {}
        self.tunnel = QuickTunnel(
            bin_path=BUNDLE_DIR / "bin" / "cloudflared.exe",
            port=self.port,
            on_change=self._on_tunnel_change,
        )

    def pin_required(self) -> bool:
        return bool(self.store.data["settings"].get("pin_enabled", True))

    def is_token_valid(self, token: str | None) -> bool:
        if not self.pin_required():
            return True
        return bool(token and token in self.tokens)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if not self.clients:
            return
        text = json.dumps(payload, ensure_ascii=False)
        dead: list[WebSocket] = []
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def _on_tunnel_change(self, info: dict[str, str]) -> None:
        await self.broadcast({"type": "tunnel", "tunnel": info})

    def state_payload(self) -> dict[str, Any]:
        lan_url = f"http://{get_lan_ip()}:{self.port}"
        return {
            "type": "state",
            "buttons": self.store.data.get("buttons", []),
            "settings": self.store.data.get("settings", {}),
            "toggles": dict(self.engine.toggle_states),
            "tunnel": self.tunnel.info(),
            "lan_url": lan_url,
            "best_url": self.tunnel.public_url or lan_url,
        }


def create_app(port: int | None = None) -> tuple[FastAPI, DeckRuntime]:
    runtime = DeckRuntime(ROOT_DIR, port=port)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if runtime.store.data["settings"].get("instant_https", True):
            await runtime.tunnel.start()

        async def _periodic_trim() -> None:
            try:
                await asyncio.sleep(4.0)
                await asyncio.to_thread(_trim_memory)
                if runtime.tunnel.proc and runtime.tunnel.proc.pid:
                    await asyncio.to_thread(_trim_memory, runtime.tunnel.proc.pid)
                while True:
                    await asyncio.sleep(300.0)
                    await asyncio.to_thread(_trim_memory)
                    if runtime.tunnel.proc and runtime.tunnel.proc.pid:
                        await asyncio.to_thread(_trim_memory, runtime.tunnel.proc.pid)
            except asyncio.CancelledError:
                return

        trim_task = asyncio.create_task(_periodic_trim())
        try:
            yield
        finally:
            trim_task.cancel()
            try:
                await trim_task
            except asyncio.CancelledError:
                pass
            await runtime.tunnel.stop()
            for ws in list(runtime.clients):
                try:
                    await ws.close()
                except Exception:
                    pass

    api = FastAPI(title="Custom Stream Deck", version="3.0.0", lifespan=lifespan)

    @api.middleware("http")
    async def no_cache_ui(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path in ("/", "/sw.js", "/manifest.json") or path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response

    def _auth_request(request: Request) -> None:
        tok = request.headers.get("X-Deck-Token") or request.query_params.get("token")
        if not runtime.is_token_valid(tok):
            raise HTTPException(status_code=401, detail="يلزم إدخال رمز PIN")

    @api.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @api.get("/manifest.json")
    async def manifest() -> FileResponse:
        return FileResponse(STATIC_DIR / "manifest.json")

    @api.get("/sw.js")
    async def sw() -> FileResponse:
        return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")

    @api.get("/api/auth/status")
    async def auth_status(request: Request) -> JSONResponse:
        tok = request.headers.get("X-Deck-Token") or request.query_params.get("token")
        lan_url = f"http://{get_lan_ip()}:{runtime.port}"
        client_host = request.client.host if request.client else ""
        is_direct_local = (
            client_host in ("127.0.0.1", "::1")
            and not request.headers.get("CF-Connecting-IP")
            and not request.headers.get("X-Forwarded-For")
        )
        body: dict[str, Any] = {
            "pin_enabled": runtime.pin_required(),
            "authorized": runtime.is_token_valid(tok),
            "title": runtime.store.data["settings"].get("title", "CUSTOM STREAM DECK"),
            "lan_url": lan_url,
            "tunnel": runtime.tunnel.info(),
            "best_url": runtime.tunnel.public_url or lan_url,
        }
        if is_direct_local:
            body["local_token"] = runtime.local_token
        return JSONResponse(body)

    @api.post("/api/auth/login")
    async def auth_login(request: Request) -> JSONResponse:
        ip = request.headers.get("CF-Connecting-IP") or (request.client.host if request.client else "unknown")
        if not runtime.pin_required():
            tok = secrets.token_urlsafe(24)
            runtime.tokens.add(tok)
            return JSONResponse({"ok": True, "token": tok})

        now = time.time()
        recent = [t for t in runtime.pin_failures.get(ip, []) if now - t < 60.0]
        runtime.pin_failures[ip] = recent
        if len(recent) >= 5:
            return JSONResponse({"ok": False, "error": "محاولات كثيرة — انتظر دقيقة"}, status_code=429)

        body = await request.json()
        pin = str(body.get("pin", "")).strip()
        expected = str(runtime.store.data["settings"].get("pin_code", "1234")).strip()
        if pin != expected:
            recent.append(now)
            runtime.pin_failures[ip] = recent
            return JSONResponse({"ok": False, "error": "رمز PIN غير صحيح"}, status_code=401)

        runtime.pin_failures.pop(ip, None)
        tok = secrets.token_urlsafe(24)
        runtime.tokens.add(tok)
        return JSONResponse({"ok": True, "token": tok})

    @api.get("/api/discover")
    async def discover(request: Request) -> JSONResponse:
        _auth_request(request)
        items = await asyncio.to_thread(discover_pc_items)
        return JSONResponse({"ok": True, **items})

    @api.post("/api/tunnel/restart")
    async def restart_tunnel(request: Request) -> JSONResponse:
        _auth_request(request)
        await runtime.tunnel.start()
        return JSONResponse({"ok": True, "tunnel": runtime.tunnel.info()})

    def _validate_image_upload(
        filename: str,
        data: bytes,
        content_type: str = "",
        allow_video: bool = False,
    ) -> str:
        allowed_exts = ALLOWED_BG_EXTS if allow_video else ALLOWED_IMAGE_EXTS
        max_bytes = MAX_BG_UPLOAD_BYTES if allow_video else MAX_UPLOAD_BYTES
        decoded = unquote(filename or "")
        ext = Path(decoded).suffix.lower()
        if ext not in allowed_exts:
            mime_map = {
                "image/png": ".png",
                "image/jpeg": ".jpg",
                "image/jpg": ".jpg",
                "image/webp": ".webp",
                "image/gif": ".gif",
                "image/svg+xml": ".svg",
            }
            if allow_video:
                mime_map["video/mp4"] = ".mp4"
                mime_map["video/webm"] = ".webm"
            ext = mime_map.get((content_type or "").split(";")[0].strip().lower(), "")
        if ext not in allowed_exts:
            msg = (
                "صيغة الملف غير مدعومة (PNG/JPG/WEBP/GIF/SVG/MP4/WEBM)"
                if allow_video
                else "صيغة الصورة غير مدعومة (PNG/JPG/WEBP/GIF/SVG)"
            )
            raise HTTPException(status_code=400, detail=msg)
        if not data:
            raise HTTPException(status_code=400, detail="الملف فارغ")
        if len(data) > max_bytes:
            limit_mb = 100 if allow_video else 35
            raise HTTPException(status_code=400, detail=f"حجم الملف يتجاوز {limit_mb}MB")
        return ext

    @api.post("/api/upload/bg")
    async def upload_bg(request: Request) -> JSONResponse:
        _auth_request(request)
        filename = request.headers.get("X-Filename", "bg.png")
        data = await request.body()
        ext = _validate_image_upload(
            filename,
            data,
            request.headers.get("content-type", ""),
            allow_video=True,
        )
        for old in UPLOADS_DIR.glob("bg_*"):
            try:
                old.unlink()
            except OSError:
                pass
        fname = f"bg_{int(time.time() * 1000)}{ext}"
        (UPLOADS_DIR / fname).write_bytes(data)
        url = f"/uploads/{fname}"
        new_data = dict(runtime.store.data)
        settings = dict(new_data.get("settings", {}))
        settings["bg_image"] = url
        new_data["settings"] = settings
        runtime.store.save(new_data)
        await runtime.broadcast(runtime.state_payload())
        del data
        await asyncio.to_thread(_trim_memory)
        return JSONResponse({"ok": True, "url": url})

    @api.delete("/api/upload/bg")
    async def delete_bg(request: Request) -> JSONResponse:
        _auth_request(request)
        for old in UPLOADS_DIR.glob("bg_*"):
            try:
                old.unlink()
            except OSError:
                pass
        new_data = dict(runtime.store.data)
        settings = dict(new_data.get("settings", {}))
        settings["bg_image"] = ""
        new_data["settings"] = settings
        runtime.store.save(new_data)
        await runtime.broadcast(runtime.state_payload())
        return JSONResponse({"ok": True})

    @api.post("/api/upload/icon")
    async def upload_icon(request: Request) -> JSONResponse:
        _auth_request(request)
        filename = request.headers.get("X-Filename", "icon.png")
        data = await request.body()
        ext = _validate_image_upload(filename, data, request.headers.get("content-type", ""))
        fname = f"icon_{int(time.time() * 1000)}{ext}"
        (UPLOADS_DIR / fname).write_bytes(data)
        del data
        await asyncio.to_thread(_trim_memory)
        return JSONResponse({"ok": True, "url": f"/uploads/{fname}"})

    @api.post("/api/auto-icon")
    async def auto_icon(request: Request) -> JSONResponse:
        _auth_request(request)
        from app.auto_icon import resolve_auto_icon
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(status_code=400, detail="طلب غير صالح")
        res = await asyncio.to_thread(
            resolve_auto_icon,
            str(body.get("action_type", "")).strip().lower(),
            str(body.get("url", "")),
            str(body.get("path", "")),
            str(body.get("label", "")),
            UPLOADS_DIR,
        )
        return JSONResponse(res)

    @api.get("/api/qr.png")
    async def qr_png(mode: str = "auto") -> Response:
        import qrcode
        lan_url = f"http://{get_lan_ip()}:{runtime.port}"
        url = lan_url if mode == "lan" else (runtime.tunnel.public_url or lan_url)
        qr = qrcode.QRCode(version=1, box_size=8, border=2)
        qr.add_data(url)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#09090b", back_color="#ffffff")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return Response(content=buf.getvalue(), media_type="image/png")

    @api.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket, token: str = "") -> None:
        if not runtime.is_token_valid(token):
            await ws.close(code=4401)
            return

        await ws.accept()
        runtime.clients.add(ws)
        try:
            await ws.send_text(json.dumps(runtime.state_payload(), ensure_ascii=False))
            while True:
                raw = await ws.receive_text()
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue

                m_type = msg.get("type")

                if m_type == "ping":
                    await ws.send_text(json.dumps({"type": "pong", "ts": msg.get("ts")}))
                    continue

                if m_type == "press":
                    btn_id = str(msg.get("button_id", "")).strip()
                    btn = runtime.store.find_button(btn_id)
                    if not btn:
                        await ws.send_text(
                            json.dumps(
                                {"type": "result", "ok": False, "button_id": btn_id, "error": "الزر غير موجود"},
                                ensure_ascii=False,
                            )
                        )
                        continue
                    res = await runtime.engine.execute_button(btn)
                    await ws.send_text(json.dumps({"type": "result", "req_id": msg.get("req_id"), **res}, ensure_ascii=False))
                    if res.get("toggle_state") is not None:
                        await runtime.broadcast(
                            {"type": "toggles", "toggles": dict(runtime.engine.toggle_states)}
                        )
                    continue

                if m_type == "save_buttons":
                    buttons = msg.get("buttons")
                    if isinstance(buttons, list):
                        new_data = dict(runtime.store.data)
                        new_data["buttons"] = buttons
                        runtime.store.save(new_data)
                        await runtime.broadcast(runtime.state_payload())
                    continue

                if m_type == "save_settings":
                    new_settings = msg.get("settings")
                    if isinstance(new_settings, dict):
                        old_https = bool(runtime.store.data["settings"].get("instant_https", True))
                        new_data = dict(runtime.store.data)
                        merged = dict(new_data.get("settings", {}))
                        merged.update(new_settings)
                        new_data["settings"] = merged
                        runtime.store.save(new_data)
                        want_https = bool(merged.get("instant_https", True))
                        if want_https and not old_https:
                            await runtime.tunnel.start()
                        elif not want_https and old_https:
                            await runtime.tunnel.stop()
                        await runtime.broadcast(runtime.state_payload())
                    continue
        except WebSocketDisconnect:
            pass
        finally:
            runtime.clients.discard(ws)

    api.mount("/uploads", StaticFiles(directory=str(UPLOADS_DIR)), name="uploads")
    api.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return api, runtime


# Direct ASGI export for `uvicorn app.main:app`
app, _default_runtime = create_app()
