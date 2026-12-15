"""Optional Cloudflare Signed Instant HTTPS Tunnel (zero firewall changes)."""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from typing import Awaitable, Callable

CF_URL_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


class QuickTunnel:
    def __init__(
        self,
        bin_path: Path,
        port: int,
        on_change: Callable[[dict[str, str]], Awaitable[None]] | None = None,
    ) -> None:
        self.bin_path = bin_path
        self.port = port
        self.on_change = on_change
        self.proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task[None] | None = None
        self.status = "stopped"
        self.public_url = ""

    def info(self) -> dict[str, str]:
        return {"status": self.status, "public_url": self.public_url}

    async def _emit(self) -> None:
        if self.on_change:
            try:
                await self.on_change(self.info())
            except Exception:
                pass

    async def start(self) -> None:
        await self.stop()
        if not self.bin_path.exists():
            self.status = "unavailable"
            await self._emit()
            return
        self.status = "starting"
        self.public_url = ""
        await self._emit()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = await asyncio.create_subprocess_exec(
            str(self.bin_path),
            "tunnel",
            "--protocol",
            "http2",
            "--url",
            f"http://127.0.0.1:{self.port}",
            "--no-autoupdate",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=flags,
        )
        self._task = asyncio.create_task(self._watch())

    async def _watch(self) -> None:
        proc = self.proc
        if not proc or not proc.stderr:
            return
        pending_url = ""
        try:
            while True:
                raw = await proc.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace")
                m = CF_URL_RE.search(line)
                if m and not pending_url:
                    pending_url = m.group(0)
                if pending_url and "Registered tunnel connection" in line:
                    self.public_url = pending_url
                    self.status = "connected"
                    await self._emit()
                    break
            while await proc.stderr.readline():
                pass
        except asyncio.CancelledError:
            return

    async def stop(self) -> None:
        self.status = "stopped"
        self.public_url = ""
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if self.proc:
            try:
                self.proc.kill()
            except Exception:
                pass
            self.proc = None
        await self._emit()
