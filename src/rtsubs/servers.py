"""Start and stop the llama.cpp servers the app needs.

The installed app manages its own model servers instead of relying on
PowerShell scripts: it starts them when captioning or file subtitling begins,
reuses any already running with the right model, and stops the ones it
started when it exits.

Children are placed in a Windows job object that kills them when the app's
process ends, so a crash can't leave a server holding gigabytes of VRAM.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import requests

from .components import BY_ID, find_in
from .config import DATA_ROOT, MODELS_DIR, AppConfig
from . import model_worker

log = logging.getLogger(__name__)

LOG_DIR = DATA_ROOT / "logs"
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


class ServerError(RuntimeError):
    pass


def find_llama_server() -> str | None:
    path = find_in(BY_ID["llama-runtime"].path, "llama-server.exe")
    return str(path) if path else None


_DEVICE = re.compile(r"^\s*(\w+\d+):\s*(.+?)\s*\((\d+)\s*MiB", re.MULTILINE)


def pick_device(server: str) -> str:
    """The GPU with the most memory, e.g. "Vulkan0"; "" means let llama.cpp choose.

    Laptops often expose the integrated GPU as a second Vulkan device, and the
    numbering is not guaranteed, so choose by memory rather than by index.
    """
    try:
        out = subprocess.run(
            [server, "--list-devices"], capture_output=True, text=True,
            timeout=30, creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    devices = [(int(mib), name) for name, _, mib in _DEVICE.findall(out.stdout + out.stderr)]
    return max(devices)[1] if devices else ""


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.025)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _loaded_model(base_url: str) -> str | None:
    """The model a llama-server is serving, or None if nothing healthy is there."""
    try:
        if requests.get(f"{base_url}/health", timeout=(0.10,2)).status_code != 200:
            return None
        data = requests.get(f"{base_url}/v1/models", timeout=2).json()
        return " ".join(str(m.get("id", "")) for m in data.get("data", []))
    except (requests.RequestException, ValueError):
        return None


class _KillOnClose:
    """A Windows job object: every process assigned to it dies with this one."""

    def __init__(self) -> None:
        self.handle = None
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes

        class _Limits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _Io(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class _Extended(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _Limits),
                ("IoInfo", _Io),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE
        job = k32.CreateJobObjectW(None, None)
        info = _Extended()
        info.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
        if job and k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            self.handle, self._k32 = job, k32

    def adopt(self, pid: int) -> None:
        if not self.handle:
            return
        process = self._k32.OpenProcess(0x0101, False, pid)  # TERMINATE | SET_QUOTA
        if process:
            self._k32.AssignProcessToJobObject(self.handle, process)
            self._k32.CloseHandle(process)


@dataclass
class _Server:
    name: str
    process: subprocess.Popen
    log_path: Path


@dataclass
class ServerManager:
    """Owns the llama-server processes for one app session."""

    _servers: list[_Server] = field(default_factory=list)
    _job: _KillOnClose = field(default_factory=_KillOnClose)
    _original_urls: dict[str, str] = field(default_factory=dict)

    _loading: threading.Thread | None = field(default=None,init=False)
    _startup_error: Exception | None = field(default=None,init=False)

    def begin_browser_load(self,cfg):
        """Only on a native launch for an enabled video or live caption request.
        Overlap the two local workers with Python, ONNX and websocket setup.
        """
        if (self._loading or cfg.asr.backend not in {"llamacpp", "reazon-ja"} or cfg.translate.backend!="llamacpp"
                or cfg.asr.base_url.rstrip("/")!="http://127.0.0.1:8090"
                or cfg.translate.base_url.rstrip("/")!="http://127.0.0.1:8081"):
            return
        def load():
            try:
                from .components import missing
                if missing(cfg,browser=True):
                    raise ServerError("model components missing")
                self._ensure(cfg)
            except Exception as error:
                self._startup_error=error
        self._loading=threading.Thread(target=load,name="rtsubs-warm",daemon=True)
        self._loading.start()

    def ensure(self, cfg: AppConfig, on_status=lambda msg: None, timeout: float = 240) -> None:
        if self._loading is not None:
            self._loading.join()
            self._loading=None
            if self._startup_error is None:
                return
            error,self._startup_error=self._startup_error,None
            raise error
        return self._ensure(cfg,on_status,timeout)

    def _ensure(self, cfg: AppConfig, on_status=lambda msg: None, timeout: float = 240) -> None:
        """Make sure the servers ``cfg`` needs are up, starting any that aren't.

        May change ``cfg.asr.base_url`` / ``cfg.translate.base_url`` when the
        configured port is taken by another program; :meth:`stop` restores them.
        """
        from .translate.registry import server_model_file

        jobs = []
        if cfg.asr.backend == "llamacpp":
            jobs.append(("asr", "speech recognition", BY_ID["asr"].target, cfg.asr))
        translator_model = server_model_file(cfg.translate)
        if translator_model:
            jobs.append(("translator", "translation", translator_model, cfg.translate))
        if not jobs:
            return

        server_exe = None
        device = None
        starting = []
        for name, label, model_file, section in jobs:
            endpoint = urlparse(section.base_url)
            port = endpoint.port or 8080
            occupied = _port_open(port)
            # Never adopt a worker belonging to another app or profile.
            owned = any(job.name == name and job.process.poll() is None for job in self._servers)
            if endpoint.hostname != "127.0.0.1":
                raise ServerError("MimiCue accepts local worker endpoints only")
            current = _loaded_model(section.base_url) if owned and occupied else None
            if current is not None and model_file.lower() in current.lower():
                on_status(f"{label.capitalize()} server already running")
                continue
            if server_exe is None:
                server_exe = find_llama_server()
                if server_exe is None:
                    raise ServerError(
                        "The llama.cpp runtime isn't installed. Open Models and download it."
                    )
                from .profiles import active
                plan = active()
                device = plan.device if plan and plan.device != "auto" else pick_device(server_exe)
            if occupied or not owned:
                # Prefer a private ephemeral port over the default: another program, or a server
                # with a different model. Run ours beside it instead.
                port = _free_port()
                self._original_urls.setdefault(name, section.base_url)
                section.base_url = f"http://127.0.0.1:{port}"
            on_status(f"Starting {label} server ({model_file}, port {port})...")
            params = (name, server_exe, device, model_file, port)
            starting.append((self._launch(*params), section, params))

        deadline = time.monotonic() + timeout
        for server, section, params in starting:
            while _loaded_model(section.base_url) is None:
                if server.process.poll() is not None:
                    if params[2] and params[2] != "cpu" and not _port_open(params[4]):
                        # Low VRAM or an incompatible driver. Retry just once
                        # on CPU, keeping the same translation model and URL.
                        log.warning("Vulkan worker failed to load. Retrying on CPU.")
                        self._servers.remove(server)
                        params = (*params[:2], "cpu", *params[3:])
                        server = self._launch(*params)
                        continue
                    raise ServerError(
                        f"The {server.name} server stopped while loading:\n{_tail(server.log_path)}"
                    )
                if time.monotonic() > deadline:
                    raise ServerError(f"The {server.name} server didn't start within {timeout:.0f} s")
                time.sleep(0.045)
            if section.base_url.rstrip("/") == f"http://127.0.0.1:{params[-1]}":
                model_worker.attach(section.base_url, server,
                    lambda failed, p=params, url=section.base_url: self._recover(failed,p,url))
        if starting:
            on_status("Models loaded")

    def _recover(self, server, params, url):
        """Only a process started by this manager, on its original loopback port."""
        if server not in self._servers or _port_open(params[-1]):
            raise ServerError("worker is no longer ours or its port was reused")
        fresh=self._launch(*params)
        self._servers.remove(fresh)
        server.process=fresh.process
        deadline=time.monotonic()+35
        while time.monotonic()<deadline and fresh.process.poll() is None:
            model=_loaded_model(url)
            if model and params[-2].lower() in model.lower():
                return
            time.sleep(.06)
        raise ServerError("model did not recover")

    def _launch(self, name: str, exe: str, device: str, model_file: str, port: int) -> _Server:
        model = MODELS_DIR / model_file
        if not model.is_file():
            raise ServerError(f"Missing model {model_file}. Open Models and download it.")
        args = [exe, "--model", str(model), "--host", "127.0.0.1", "--port", str(port),
                "--ctx-size", "4096", "--gpu-layers", "99", "--no-webui"]
        if name == "asr":
            audio = MODELS_DIR / BY_ID["asr-audio"].target
            if not audio.is_file():
                raise ServerError(f"Missing model {audio.name}. Open Models and download it.")
            args += ["--mmproj", str(audio), "--batch-size", "512"]
        else:
            args += ["--batch-size", "256"]
        if device == "cpu":
            args[args.index("--gpu-layers") + 1] = "0"
            args += ["--device", "none"]
        elif device:
            args += ["--device", device]
        # Same Vulkan settings used in the local translation comparison.
        from .profiles import SMALL, LARGE
        mt_files = {name.lower() + ".gguf" for name in (SMALL, LARGE)}
        if device.startswith("Vulkan") and model_file.lower() in {
                *mt_files, "confucius4-r2t2-q8_0.gguf","qwen3-4b-instruct-2507-q4_k_m.gguf"}:
            args += ["--no-warmup", "--parallel", "1"]
            if model_file.lower() in mt_files:
                args += ["--fit", "off"]

        LOG_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOG_DIR / f"mimicue-{name}_server.log"
        with log_path.open("w", encoding="utf-8") as out:
            process = subprocess.Popen(
                args, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
        self._job.adopt(process.pid)
        log.info("started %s server (pid %d): %s", name, process.pid, " ".join(args))
        server = _Server(name, process, log_path)
        self._servers.append(server)
        return server

    def stop(self, cfg: AppConfig | None = None) -> None:
        """Stop the servers this manager started, and restore moved ports."""
        if self._loading is not None:
            self._loading.join()
            self._loading=None
        for server in self._servers:
            model_worker.detach(server)
            if server.process.poll() is None:
                server.process.terminate()
                try:
                    server.process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.process.kill()
        self._servers.clear()
        if cfg is not None:
            if "asr" in self._original_urls:
                cfg.asr.base_url = self._original_urls["asr"]
            if "translator" in self._original_urls:
                cfg.translate.base_url = self._original_urls["translator"]
        self._original_urls.clear()

    @property
    def started_any(self) -> bool:
        return bool(self._servers)


def _tail(path: Path, lines: int = 12) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except OSError:
        return "(no log)"
