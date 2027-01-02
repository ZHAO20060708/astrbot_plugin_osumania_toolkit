"""Judgement-visualisation commands: /delta, /scatter.

Both require a replied .osr/.mr replay AND a beatmap id (b<bid> / mania url): the
replay is matched against the chart and a per-column matplotlib plot is returned.
(In the upstream plugin the no-bid branch is unreachable, so these are non-interactive.)
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.message_components import Image

from ..file.cache import CACHE_DIR
from ..file.cleanup import cleanup_temp_file
from ..parser.osu_file_parser import osu_file
from ..algorithm.scoring.state import read_replay
from ..algorithm.scoring.card import validate_chart_status
from ..astrbot_service.errors import ManiaMapAnalyserError
from ..api.osu import download_file_by_id
from ..algorithm.utils import parse_cmd
from ..helpers import get_attached_file


async def _run_delta_scatter(event: AstrMessageEvent, plot_func):
    cmd_text = event.message_str.strip()
    *_, bid, _mod_display, cmd_err = parse_cmd(cmd_text)
    if cmd_err:
        yield event.plain_result("错误:\n" + "\n".join(cmd_err) + "\n请检查命令格式并重试。")
        return
    if not bid:
        yield event.plain_result("请回复一条包含回放文件的消息，同时使用 b<谱面ID> 指定谱面。")
        return

    try:
        found = await get_attached_file(event, (".osr", ".mr"))
    except ValueError as e:
        yield event.plain_result(str(e))
        return
    if not found:
        yield event.plain_result("请回复一条包含回放文件的消息。")
        return
    osr_path, file_name = found

    osu_path = None
    output_path = None
    try:
        osr, error = await read_replay(osr_path, file_name)
        if error:
            yield event.plain_result(error)
            return

        osu_path, _osu_name = await download_file_by_id(CACHE_DIR, bid)
        osu = await asyncio.to_thread(osu_file, osu_path)
        await asyncio.to_thread(osu.process)
        error = validate_chart_status(osu)
        if error:
            yield event.plain_result(error)
            return

        yield event.plain_result("已收到文件，请稍候...")
        output_path = await asyncio.to_thread(plot_func, osr, osu, str(CACHE_DIR))
        yield event.chain_result([Image.fromFileSystem(output_path)])
    except ManiaMapAnalyserError as exc:
        yield event.plain_result(str(exc))
    except Exception as exc:
        logger.warning("回放分析图生成失败: %s", type(exc).__name__)
        yield event.plain_result("分析图生成失败，请核对谱面版本或稍后重试。")
    finally:
        if osu_path and Path(osu_path).exists():
            asyncio.create_task(cleanup_temp_file(Path(osu_path)))
        if output_path and Path(output_path).exists():
            asyncio.create_task(cleanup_temp_file(Path(output_path)))


async def run_delta(plugin, event: AstrMessageEvent):
    from ..render.delta import plot_delta

    async for r in _run_delta_scatter(event, plot_delta):
        yield r


async def run_scatter(plugin, event: AstrMessageEvent):
    from ..render.scatter import plot_scatter

    async for r in _run_delta_scatter(event, plot_scatter):
        yield r
