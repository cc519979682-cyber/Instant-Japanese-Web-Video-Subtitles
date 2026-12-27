"""Remember finished work per video, so a revisit or a second language is instant."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from pathlib import Path

from ..config import DATA_ROOT

log = logging.getLogger(__name__)

CACHE_DIR = DATA_ROOT / "cache" / "subtitles"
VERSION = 2


def _path(key: str, folder: Path) -> Path:
    return folder / (hashlib.sha256(key.encode("utf-8")).hexdigest() + ".json")


def load(key: str, folder: Path | None = None) -> dict | None:
    folder = folder or CACHE_DIR
    try:
        data = json.loads(_path(key, folder).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if data.get("version") != VERSION or data.get("key") != _path(key, folder).stem:
        return None
    return data


def save(key: str, data: dict, folder: Path | None = None) -> None:
    folder = folder or CACHE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    path = _path(key, folder)
    temp = path.with_suffix("."+uuid.uuid4().hex+".tmp")
    try:
        # Keep subtitles for replay, without persisting full media links,
        # signed query strings or video titles.
        data = {k: v for k, v in data.items() if k not in {"title", "url", "page_url", "headers"}}
        temp.write_text(
            json.dumps({**data, "version": VERSION, "key": path.stem}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temp, path)
    except OSError:
        # A full disk loses the cache, never the subtitles on screen.
        log.exception("could not save subtitle cache")
