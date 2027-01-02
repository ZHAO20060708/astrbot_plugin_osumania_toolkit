from __future__ import annotations

import http.client
import io
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from astrbot.api import logger

from .errors import ManiaMapAnalyserError


_BID_RE = re.compile(r"^[1-9]\d*$")
_MAX_BEATMAP_BYTES = 64 * 1024 * 1024
_LOCKS_GUARD = threading.Lock()
_DOWNLOAD_LOCKS: dict[Path, tuple[threading.Lock, int]] = {}
_ATTEMPTS = 4


@contextmanager
def _download_lock(path: Path):
    # Include queued callers: releasing one owner must not let a third request
    # create another lock while a second caller is waking up.
    with _LOCKS_GUARD:
        lock, users = _DOWNLOAD_LOCKS.get(path, (threading.Lock(), 0))
        _DOWNLOAD_LOCKS[path] = lock, users + 1
    try:
        with lock:
            yield
    finally:
        with _LOCKS_GUARD:
            _, users = _DOWNLOAD_LOCKS[path]
            if users == 1:
                del _DOWNLOAD_LOCKS[path]
            else:
                _DOWNLOAD_LOCKS[path] = lock, users - 1


def _has_chart(data: bytes) -> bool:
    """Reject empty/HTML/truncated upstream responses before caching them.

    Leave mode selection to the parser, which can explain a non-mania chart.
    """
    lines = iter(io.BytesIO(data))
    header = next(lines, b"").removeprefix(b"\xef\xbb\xbf").strip()
    if not re.fullmatch(rb"osu file format v\d+", header, re.IGNORECASE):
        return False
    for raw in lines:
        if raw.strip() == b"[HitObjects]":
            break
    for raw in lines:
        line = raw.strip()
        if line.startswith(b"["):
            break
        if line and not line.startswith(b"//"):
            fields = line.split(b",", 5)
            if len(fields) >= 5 and all(x.strip().lstrip(b"-").isdigit() for x in fields[:5]):
                return True
    return False


def fetch_beatmap(bid: str, max_bytes: int | None) -> tuple[bytes, str]:
    """Shared synchronous network boundary; callers run it outside the event loop."""
    if not _BID_RE.fullmatch(bid):
        raise ManiaMapAnalyserError("谱面 ID 无效，请输入正整数 bid")
    request = Request(
        url=f"https://osu.ppy.sh/osu/{bid}",
        headers={"User-Agent": "astrbot-osu-mania-map-analyser/1.0"},
    )
    for attempt in range(1, _ATTEMPTS + 1):
        try:
            with urlopen(request, timeout=20) as response:
                headers = getattr(response, "headers", {})
                length = str(headers.get("Content-Length", "")).strip()
                expected = int(length) if length.isdecimal() else None
                if max_bytes and expected is not None and expected > max_bytes:
                    raise ManiaMapAnalyserError(f"谱面文件超过 {max_bytes / 1024**2:g} MiB 限制。")
                data = response.read(max_bytes + 1) if max_bytes else response.read()
                if max_bytes and len(data) > max_bytes:
                    raise ManiaMapAnalyserError(f"谱面文件超过 {max_bytes / 1024**2:g} MiB 限制。")
                if expected is not None and len(data) != expected:
                    reason = "返回的谱面大小与响应头不符"
                elif _has_chart(data):
                    return data, headers.get("Content-Disposition", "")
                else:
                    reason = "返回内容为空" if not data else "返回的谱面格式无效"
        except HTTPError as exc:
            exc.close()
            if exc.code == 404:
                raise ManiaMapAnalyserError(f"未找到 bid {bid} 对应的谱面") from exc
            reason = f"HTTP {exc.code}"
        except (OSError, http.client.HTTPException, ValueError):
            reason = "网络请求失败"
        if attempt < _ATTEMPTS:
            logger.warning("下载谱面 %s 失败（%s，第 %s/%s 次），重试中", bid, reason, attempt, _ATTEMPTS)
            time.sleep(1)
    raise ManiaMapAnalyserError(f"下载谱面 {bid} 失败：{reason}，请稍后重试。")


def download_beatmap_file(bid: str, temp_dir: Path) -> Path:
    bid = str(bid).strip()
    if not _BID_RE.fullmatch(bid):
        raise ManiaMapAnalyserError("谱面 ID 无效，请输入正整数 bid")
    temp_dir.mkdir(parents=True, exist_ok=True)
    target_path = temp_dir / f"{bid}.osu"
    with _download_lock(target_path):
        try:
            if target_path.stat().st_size <= _MAX_BEATMAP_BYTES and _has_chart(target_path.read_bytes()):
                return target_path
        except FileNotFoundError:
            pass
        data, _ = fetch_beatmap(bid, _MAX_BEATMAP_BYTES)

        # Do not leave a partially written cache file visible to another task.
        temporary_path = temp_dir / f".{bid}.{uuid4().hex}.tmp"
        try:
            temporary_path.write_bytes(data)
            os.replace(temporary_path, target_path)
        except OSError as exc:
            raise ManiaMapAnalyserError(f"保存谱面 {bid} 失败，请稍后重试。") from exc
        finally:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass

        return target_path
