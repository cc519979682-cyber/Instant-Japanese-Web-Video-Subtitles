"""Verified, resumable downloads. Only explicit catalog entries are ever read.

The user may pick an old data folder or an offline folder with the original
files. We copy verified weights, never settings, executables from other apps,
logs, browser data, temporary recordings or subtitle caches.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sys
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import requests

from .config import DATA_ROOT
from .profiles import Plan

log = logging.getLogger(__name__)
BLOCK = 1024 * 1024


class Cancelled(Exception):
    pass


class SetupError(Exception):
    pass


@contextmanager
def exclusive(path):
    """Hold a per-folder lock. The OS releases it even on an interrupted install."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SetupError("另一个听幕进程正在配置，请稍后重试") from exc
        yield


def old_models():
    """Read just the previous app's model location from its native-host registration."""
    if sys.platform != "win32":
        return None
    import winreg
    path = r"Software\Google\Chrome\NativeMessagingHosts\io.github.preygle.realtime_subtitles"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            file = Path(winreg.QueryValueEx(key, "")[0])
        folder = file.parent.parent / "models"
        if file.is_absolute() and not str(file).startswith("\\\\") and folder.is_dir():
            return folder
    except (OSError, ValueError):
        pass
    return None


def verify(path, size, digest, cancel=None):
    if not path.is_file() or path.stat().st_size != size:
        return False
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(4 * BLOCK), b""):
            if cancel and cancel.is_set():
                raise Cancelled
            h.update(block)
    return h.hexdigest() == digest


def archive_name(item):
    return Path(urlsplit(item["urls"][0]).path).name


def _space(parent, need):
    space = shutil.disk_usage(parent).free
    if space < need + 96 * BLOCK:
        raise SetupError(f"磁盘空间不足，至少还需要 {(need + 96 * BLOCK - space) / 1e9:.2f} GB")


class Provision:
    def __init__(self, root=DATA_ROOT, report=None, cancel=None, source=None, reuse=True):
        self.root = root
        self.report = report or (lambda *args: None)
        self.cancel = cancel or threading.Event()
        self.source = source
        self.legacy = old_models() if reuse else None
        self.total = self.done = 0
        self.session = requests.Session()
        self.session.headers["Accept-Encoding"] = "identity"

    def _event(self, title, detail="", n=0):
        if self.cancel.is_set():
            raise Cancelled
        self.report(title, detail, self.done + n, self.total)

    def _local(self, item):
        rel = Path(item["dest"])
        if self.source:
            yield self.source / archive_name(item)
            if "member" not in item:
                yield self.source / rel
                yield self.source / rel.name
                if rel.parts[0] == "models":
                    yield self.source / rel.relative_to("models")
        if self.legacy and rel.parts[0] == "models":
            yield self.legacy / rel.relative_to("models")

    def _copy(self, item, partial):
        for candidate in self._local(item):
            if not candidate.is_file() or candidate.stat().st_size != item["size"]:
                continue
            if candidate.resolve() == partial.resolve():
                continue
            self._event("复用本机模型", candidate.name)
            temp = partial.with_suffix(".import")
            try:
                _space(partial.parent, item["size"])
                h = hashlib.sha256()
                with candidate.open("rb") as src, temp.open("wb") as out:
                    for block in iter(lambda: src.read(4 * BLOCK), b""):
                        out.write(block)
                        h.update(block)
                        self._event("导入并校验", candidate.name, out.tell())
                if h.hexdigest() == item["sha256"]:
                    os.replace(temp, partial)
                    return True
            finally:
                temp.unlink(missing_ok=True)
        return False

    def _stream(self, item, url, partial):
        if urlsplit(url).scheme != "https":
            raise SetupError("组件地址不是 HTTPS")
        start = partial.stat().st_size if partial.is_file() else 0
        size = item["size"]
        headers = {"Accept": "application/octet-stream"}
        if start:
            headers["Range"] = f"bytes={start}-{size - 1}"
        label = archive_name(item)
        self._event("连接下载源", f"{urlsplit(url).hostname}  ·  {label}", start)
        with self.session.get(url, stream=True, timeout=(9, 30), headers=headers) as r:
            r.raise_for_status()
            if urlsplit(r.url).scheme != "https":
                raise SetupError("重定向地址不是 HTTPS")
            if r.status_code == 206:
                expected = f"bytes {start}-{size - 1}/{size}"
                if r.headers.get("Content-Range") != expected:
                    raise SetupError("断点位置不一致")
            elif r.status_code == 200:
                start = 0
            else:
                raise SetupError(f"下载状态异常 {r.status_code}")
            length = r.headers.get("Content-Length")
            if length and length.isdigit() and int(length) != size - start:
                raise SetupError("下载源返回的文件长度不符")
            _space(partial.parent, size - start)
            started = time.monotonic()
            with partial.open("ab" if start else "wb") as out:
                for block in r.iter_content(256 * 1024):
                    if out.tell() + len(block) > size:
                        raise SetupError("文件超过预期大小")
                    out.write(block)
                    n = out.tell()
                    speed = (n - start) / max(.2, time.monotonic() - started) / 1e6
                    self._event("正在下载", f"{label}  ·  {speed:.1f} MB/s", n)
                if out.tell() != size:
                    raise SetupError("下载中断，已保留进度")

    def _fetch(self, item, partial):
        size, digest = item["size"], item["sha256"]
        if partial.is_file() and partial.stat().st_size >= size:
            if verify(partial, size, digest, self.cancel):
                return
            partial.unlink()
        if self._copy(item, partial):
            return
        last = ""
        for attempt in range(3):
            for url in item["urls"]:
                try:
                    self._stream(item, url, partial)
                    self._event("校验文件", archive_name(item), size)
                    if verify(partial, size, digest, self.cancel):
                        return
                    partial.unlink(missing_ok=True)
                    raise SetupError("SHA-256 校验不通过，已丢弃损坏的下载")
                except (requests.RequestException, SetupError) as exc:
                    last = str(exc) if isinstance(exc, SetupError) else type(exc).__name__
                    log.warning("Download %s from %s: %s", archive_name(item),
                                urlsplit(url).hostname, last)
                    if last.startswith("磁盘空间不足"):
                        raise
                if self.cancel.is_set():
                    raise Cancelled
            if attempt < 2 and self.cancel.wait(1 + attempt * 2):
                raise Cancelled
        raise SetupError(f"{archive_name(item)} 下载失败（{last}），可重试或从文件夹导入")

    def install(self, item):
        dest = self.root / item["dest"]
        if not dest.resolve().is_relative_to(self.root.resolve()):
            raise SetupError("目标位置超出数据目录")
        dest.parent.mkdir(exist_ok=True, parents=True)
        size = item.get("installed_size", item["size"])
        digest = item.get("installed_sha256", item["sha256"])
        self._event("检查已安装文件", dest.name)
        if verify(dest, size, digest, self.cancel):
            return
        part = dest.with_name(dest.name + ".part")
        self._fetch(item, part)
        if "member" in item:
            self._event("安装视频组件", dest.name, item["size"])
            _space(dest.parent, size)
            temp = dest.with_name(dest.name + ".install")
            try:
                with zipfile.ZipFile(part) as archive:
                    info = archive.getinfo(item["member"])
                    if info.file_size != size:
                        raise SetupError("组件大小与清单不符")
                    with archive.open(info) as src, temp.open("wb") as out:
                        shutil.copyfileobj(src, out, BLOCK)
                if not verify(temp, size, digest, self.cancel):
                    raise SetupError("视频组件校验失败")
                os.replace(temp, dest)
                part.unlink(missing_ok=True)
            finally:
                temp.unlink(missing_ok=True)
        else:
            os.replace(part, dest)

    def run(self, plan: Plan, activate=None):
        self.done = 0
        self.total = plan.total
        try:
            with exclusive(self.root / "setup.lock"):
                for item in plan.items():
                    self.install(item)
                    self.done += item["size"]
                self._event("应用本机配置")
                if activate is not None:
                    activate(plan)
                else:
                    plan.save(self.root / "profile.json")
        finally:
            self.session.close()
