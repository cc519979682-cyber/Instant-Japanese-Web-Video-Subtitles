"""Single Windows entry point for the installer, control panel and MV3 host."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import __version__
from .config import AppConfig, DATA_ROOT
from .util.logging import setup_logging


def output(obj):
    if sys.stdout is not None:
        print(json.dumps(obj, ensure_ascii=True), flush=True)


def run(argv):
    if "--native-host" in argv or any(a.startswith("chrome-extension://") for a in argv):
        from .service.host import run_host
        return run_host()

    from . import control
    from .profiles import OPTIONS, Plan, detect, active, ready
    from .service import host
    p = argparse.ArgumentParser(prog="MimiCue")
    mode = p.add_mutually_exclusive_group()
    for name in ("setup", "register-native-host", "unregister-native-host", "service",
                 "status", "start", "stop"):
        mode.add_argument("--" + name, action="store_true")
    mode.add_argument("--prepare", choices=("auto", *OPTIONS))
    p.add_argument("--multilingual", action="store_true")
    p.add_argument("--cpu", action="store_true")
    p.add_argument("--source", type=Path)
    p.add_argument("--no-reuse", action="store_true")
    a = p.parse_args(argv)
    if a.register_native_host:
        host.register()
        return 0
    if a.unregister_native_host:
        from .provision import exclusive
        with exclusive(DATA_ROOT / "panel.lock"), exclusive(DATA_ROOT / "setup.lock"), exclusive(DATA_ROOT / "launch.lock"):
            control.shutdown()
            host.unregister()
        return 0
    if a.status:
        output(control.details())
        return 0 if ready(active()) else 3
    if a.stop:
        from .provision import exclusive
        with exclusive(DATA_ROOT / "panel.lock"), exclusive(DATA_ROOT / "setup.lock"), exclusive(DATA_ROOT / "launch.lock"):
            control.shutdown()
        return 0
    if a.start:
        if not ready(active()):
            return 3
        host.start_service()
        return 0
    if a.service:
        if not ready(active()):
            return 3
        from .service.server import run_service
        from .provision import exclusive, SetupError
        try:
            with exclusive(DATA_ROOT / "service.lock"):
                return run_service(AppConfig())
        except SetupError:
            return 0
    if a.prepare:
        from .provision import Provision
        rec, card = detect()
        plan = Plan(rec.tier if a.prepare == "auto" else a.prepare,
                    a.multilingual, "cpu" if a.cpu else rec.device)
        output({"tier": plan.tier, "hardware": card, "bytes": plan.total})
        Provision(source=a.source, reuse=not a.no_reuse).run(plan, control.activate)
        return 0
    from .panel import show
    from .provision import exclusive, SetupError
    try:
        with exclusive(DATA_ROOT / "panel.lock"):
            return show(setup=a.setup)
    except SetupError:
        if os.name == "nt":
            import ctypes
            window = ctypes.windll.user32.FindWindowW(None, "听幕 MimiCue   ·   控制台")
            if window:
                ctypes.windll.user32.ShowWindow(window, 9)
                ctypes.windll.user32.SetForegroundWindow(window)
        return 0


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    os.environ["NO_PROXY"] = ",".join(filter(None, [os.environ.get("NO_PROXY",""),"127.0.0.1","localhost"]))
    name = "service" if "--service" in args else "app"
    setup_logging("WARNING", DATA_ROOT / "logs" / (name + ".log"))
    try:
        return run(args)
    except Exception as exc:
        logging.exception("MimiCue %s failed", __version__)
        output({"error": type(exc).__name__})
        if not args or args == ["--setup"]:
            if os.name == "nt":
                import ctypes
                ctypes.windll.user32.MessageBoxW(0, "请重新安装听幕或查看 data\\logs\\app.log。", "听幕 MimiCue", 16)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
