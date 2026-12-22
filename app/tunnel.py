"""Optional Cloudflare Signed Instant HTTPS Tunnel (zero firewall changes)."""

from __future__ import annotations

import asyncio
import ctypes
import os
import re
import subprocess
from pathlib import Path
from typing import Awaitable, Callable

CF_URL_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_kill_on_close_job() -> int | None:
    if os.name != "nt":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        hjob = kernel32.CreateJobObjectW(None, None)
        if not hjob:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(hjob, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(hjob)
            return None
        return int(hjob)
    except Exception:
        return None


def _assign_pid_to_job(job_handle: int | None, pid: int) -> None:
    if os.name != "nt" or not job_handle or not pid:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001
        hproc = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid)
        if hproc:
            try:
                kernel32.AssignProcessToJobObject(ctypes.c_void_p(job_handle), hproc)
            finally:
                kernel32.CloseHandle(hproc)
    except Exception:
        pass


def _close_job(job_handle: int | None) -> None:
    if os.name != "nt" or not job_handle:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(ctypes.c_void_p(job_handle))
    except Exception:
        pass


def _trim_pid_working_set(pid: int | None) -> None:
    if os.name != "nt" or not pid:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        psapi.EmptyWorkingSet.argtypes = [ctypes.c_void_p]
        hproc = kernel32.OpenProcess(0x0500, False, pid)
        if hproc:
            try:
                psapi.EmptyWorkingSet(hproc)
            finally:
                kernel32.CloseHandle(hproc)
    except Exception:
        pass


def _kill_stale_cloudflared_for_port(port: int) -> None:
    if os.name != "nt":
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    target = f"http://127.0.0.1:{port}"
    ps_cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='cloudflared.exe'\" "
        f"| Where-Object {{ $_.CommandLine -like '*{target}*' }} "
        "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
            capture_output=True,
            timeout=5,
            creationflags=flags,
        )
    except Exception:
        pass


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
        self._job_handle: int | None = None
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
        await asyncio.to_thread(_kill_stale_cloudflared_for_port, self.port)
        self.status = "starting"
        self.public_url = ""
        await self._emit()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self._job_handle = _create_kill_on_close_job()
        self.proc = await asyncio.create_subprocess_exec(
            str(self.bin_path),
            "tunnel",
            "--protocol",
            "http2",
            "--url",
            f"http://127.0.0.1:{self.port}",
            "--no-autoupdate",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            creationflags=flags,
        )
        if self.proc and self.proc.pid:
            _assign_pid_to_job(self._job_handle, self.proc.pid)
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
                    if proc.pid:
                        await asyncio.to_thread(_trim_pid_working_set, proc.pid)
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
        if self._job_handle:
            _close_job(self._job_handle)
            self._job_handle = None
        await self._emit()
