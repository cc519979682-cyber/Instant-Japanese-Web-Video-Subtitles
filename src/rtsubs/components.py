"""Paths used by the browser service. Provisioning lives in provision.py."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from .config import DATA_ROOT, ENGINE, MODELS_DIR


@dataclass(frozen=True)
class Component:
    id: str
    path: Path
    label: str
    target: str = ""


BY_ID = {
    "llama-runtime": Component("llama-runtime", ENGINE / "llama", "llama.cpp"),
    "ffmpeg": Component("ffmpeg", DATA_ROOT / "runtime/ffmpeg", "FFmpeg"),
    "asr": Component("asr", MODELS_DIR, "多语言识别", "Confucius4-R2T2-Q8_0.gguf"),
    "asr-audio": Component("asr-audio", MODELS_DIR, "多语言音频编码器",
                           "mmproj-Confucius4-R2T2-f16.gguf"),
}


def find_in(folder: Path, executable: str):
    path = folder / executable
    return path if executable and path.is_file() else None


def find_tool(component_id: str):
    files = {"yt-dlp": "yt-dlp.exe", "deno": "deno/deno.exe", "ffmpeg": "ffmpeg/ffmpeg.exe"}
    path = DATA_ROOT / "runtime" / files[component_id]
    return str(path) if path.is_file() else None


def missing(cfg, browser=False):
    from .profiles import active
    plan = active()
    checks = [Component("llama", ENGINE / "llama/llama-server.exe", "llama.cpp"),
              Component("vad", ENGINE / "silero_vad.onnx", "Silero VAD")]
    if plan:
        if plan.tier != "lite":
            checks.append(Component("speech", ENGINE / "speech/speech.exe", "speech.cpp"))
        checks.extend(Component(i["group"], DATA_ROOT / i["dest"], Path(i["dest"]).name)
                      for i in plan.items() if browser or i["group"] != "tools")
    else:
        checks.append(Component("setup", DATA_ROOT / "profile.json", "听幕首次配置"))
    return [item for item in checks if not item.path.is_file()]
