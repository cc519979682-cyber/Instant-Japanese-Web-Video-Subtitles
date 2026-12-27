"""Administration of this installation's own loopback service."""
from __future__ import annotations

import json
import os
import time

from . import __version__
from .config import DATA_ROOT
from .profiles import Plan, active, ready


def shutdown(timeout=18.0):
    from .service.host import service_alive
    from .service.server import EXTENSION_ID
    state = service_alive()
    if not state:
        return
    from websockets.sync.client import connect
    port = int(state["port"])
    if not (1 <= port <= 65535):
        raise RuntimeError("无效的本机字幕服务端口")
    url = f"ws://127.0.0.1:{port}/?token={state['token']}"
    with connect(url, origin=f"chrome-extension://{EXTENSION_ID}",
                 proxy=None, open_timeout=4, close_timeout=2) as link:
        link.send('{"type":"shutdown"}')
        if json.loads(link.recv(timeout=4))["type"] != "stopping":
            raise RuntimeError("听幕服务未确认停止")
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not service_alive():
            break
        time.sleep(.12)
    else:
        raise RuntimeError("请先关闭正在使用听幕的视频页，再试一次")
    # Wait for the exact old process to release its engine files, without
    # enumerating or terminating any browser or third-party model process.
    if os.name == "nt":
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x100000, False, int(state["pid"]))
        if handle:
            try:
                if ctypes.windll.kernel32.WaitForSingleObject(handle, 12000) != 0:
                    raise RuntimeError("听幕服务仍在释放模型，请稍后再试")
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)


def activate(plan: Plan):
    from .provision import exclusive, SetupError
    if not ready(plan):
        raise SetupError("缺少必需的模型文件，未改变原设置")
    with exclusive(DATA_ROOT / "launch.lock"):
        if plan != active():
            shutdown()
        plan.save()


def details():
    from .service.host import service_alive
    plan = active()
    return {"version": __version__, "tier": plan.tier if plan else None,
            "device": plan.device if plan else None, "ready": ready(plan),
            "multilingual": bool(plan and plan.multilingual),
            "service": bool(service_alive())}
