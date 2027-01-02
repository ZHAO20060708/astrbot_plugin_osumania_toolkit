import asyncio
import re
from pathlib import Path
from urllib.parse import unquote

from uuid import uuid4

from ..astrbot_service.downloader import fetch_beatmap

from ..config import Config, get_plugin_config

config = get_plugin_config(Config)


def _max_file_size() -> int | None:
    if config.max_file_size_mb <= 0:
        return None
    return config.max_file_size_mb * 1024 * 1024


async def download_file_by_id(cache_dir: Path, map_id: int) -> tuple[Path, str]:
    # Legacy handlers clean up their own chart, unlike /ma's persistent cache.
    content, disposition = await asyncio.to_thread(fetch_beatmap, str(map_id), _max_file_size())
    match = re.search(r"filename\*?=UTF-8''([^;]+)", disposition, re.IGNORECASE) or re.search(
        r'filename="([^"]+)"', disposition, re.IGNORECASE
    )
    name = unquote(match.group(1)).replace("\\", "/").split("/")[-1] if match else f"b{map_id}"
    path = cache_dir / f"{map_id}_{uuid4().hex}.osu"
    try:
        await asyncio.to_thread(path.write_bytes, content)
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path, name
