"""A saved plan changes only after the full download and verification succeed."""
from __future__ import annotations

import json
import os
import subprocess
import re
import uuid
from dataclasses import dataclass, asdict
from pathlib import Path

from .config import DATA_ROOT, ENGINE

OPTIONS = ("lite", "standard", "pro")
LABELS = {"lite": "轻量", "standard": "均衡", "pro": "精听"}
SMALL = "Hy-MT2-1.8B-Q4_K_M"
LARGE = "Hy-MT3-7B-Q4_K_M"
SETTINGS = DATA_ROOT / "profile.json"
CATALOG = json.loads((Path(__file__).parent / "assets" / "catalog.json").read_bytes())


@dataclass(frozen=True)
class Plan:
    tier: str = "pro"
    multilingual: bool = False
    device: str = "auto"

    def __post_init__(self):
        if (self.tier not in OPTIONS or type(self.multilingual) is not bool
                or not isinstance(self.device, str)
                or not re.fullmatch(r"auto|cpu|Vulkan[0-9]{1,2}", self.device)):
            raise ValueError("配置无效，请重新选择模型")

    @property
    def model(self):
        return LARGE if self.tier == "pro" else SMALL

    def items(self):
        groups = {"tools", "k2", "large" if self.tier == "pro" else "small"}
        if self.tier != "lite":
            groups.add("haas")
        if self.multilingual:
            groups.add("conf")
        return [a for a in CATALOG if a["group"] in groups]

    @property
    def total(self):
        return sum(i["size"] for i in self.items())

    def save(self, path=SETTINGS):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf8")
        os.replace(tmp, path)


def active(path=SETTINGS):
    try:
        return Plan(**json.loads(path.read_bytes()))
    except (ValueError, OSError, TypeError):
        return None


def ready(plan, root=DATA_ROOT):
    if plan is None:
        return False
    try:
        for item in plan.items():
            f = root / item["dest"]
            size = item.get("installed_size", item["size"])
            if not f.is_file() or f.stat().st_size != size:
                return False
        return True
    except OSError:
        return False


def recommend(devices):
    """Avoid treating shared iGPU memory as dedicated VRAM."""
    cards = []
    for line in devices.splitlines():
        m = re.match(r"^(Vulkan\d+)\s+gpu\s+(.+?),\s*([\d.]+)\s*GB", line.strip())
        if m:
            cards.append((float(m[3]), m[1], m[2].strip()))
    if not cards:
        return Plan("lite", device="cpu"), "CPU · 未检测到独立 Vulkan 显卡"
    gb, name, label = max(cards)
    tier = "pro" if gb >= 8.0 else ("standard" if gb >= 3.8 else "lite")
    return Plan(tier, device=name), f"{label}  ·  约 {gb/1.073741824:.0f} GiB"


def detect():
    try:
        probe = subprocess.run([str(ENGINE / "speech" / "speech.exe"), "devices"],
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return recommend(probe.stdout.decode("utf8", errors="replace"))
    except (OSError, subprocess.TimeoutExpired):
        return recommend("")
