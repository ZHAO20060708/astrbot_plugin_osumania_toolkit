"""Etterna MSD difficulty calculation: /ett (alias /msd).

Accepts a replied .osu/.mc chart, an .osz/.mcz mapset (batch -> forwarded cards),
or a beatmap id / mania url, and computes MSD via the bundled MinaCalc runner.
Accepts a rate (x1.4) and score goal (0.93), but no mods or OD overrides.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.message_components import Image, Plain

from ..file.cache import CACHE_DIR
from ..file.cleanup import cleanup_temp_file
from ..algorithm.utils import parse_cmd, parse_bid_or_url
from ..algorithm.ett.ett import DEFAULT_SCORE_GOAL
from ..algorithm.ett import (
    ETTNotManiaError,
    ETTParseError,
    ETTUnsupportedKeyError,
    OfficialRunnerError,
    analyze_ett_chart,
    analyze_ett_zip,
    format_ett_result_text,
)
from ..render.ett import render_ett_card
from ..helpers import get_attached_file, forward_results

_CHART_EXTS = (".osu", ".mc", ".osz", ".mcz")


def _parse_ett_request(text: str):
    speed, od, flags, bid, mods, errors = parse_cmd(text)
    goal = None
    if mods != "NM" or flags or od is not None:
        errors.append("/ett 只支持倍速和目标分数率，例如 /msd b5774801 x1.25 0.96。")
    for part in text.split()[1:]:
        if part.lower().startswith(("x", "*", "×", "+", "od")):
            continue
        parsed_bid, error = parse_bid_or_url(part)
        if parsed_bid is not None or error:
            continue
        # Plain IDs are accepted in addition to the documented b<bid> form.
        if part.isdecimal() and len(part) > 1 and int(part) > 1 and bid is None:
            bid = int(part)
            continue
        try:
            value = float(part)
        except ValueError:
            errors.append("无法识别该参数。示例：/msd b5774801 x1.25 0.96。")
            continue
        if goal is not None or not 0 < value <= 1:
            errors.append("请只给出一个大于 0 且不超过 1 的目标分数率。")
        goal = value
    return speed, bid, goal if goal is not None else DEFAULT_SCORE_GOAL, errors


async def run_ett(plugin, event: AstrMessageEvent):
    speed_rate, bid, score_goal, err_msg = _parse_ett_request(event.message_str.strip())
    if err_msg:
        yield event.plain_result("错误:\n" + "\n".join(err_msg) + "\n请检查命令格式并重试。")
        return

    chart_path = None
    try:
        try:
            found = await get_attached_file(event, _CHART_EXTS)
        except ValueError as e:
            yield event.plain_result(str(e))
            return

        if found is not None:
            chart_path, file_name = found
            if file_name.lower().endswith((".osz", ".mcz")):
                yield event.plain_result(f"已收到图包：{file_name}，正在分析，请稍候...")
                rows, errors, total = await analyze_ett_zip(
                    chart_path, speed_rate, [], "NM", CACHE_DIR, score_goal=score_goal
                )
                if not rows and not errors:
                    yield event.plain_result("图包中没有可分析的谱面文件。")
                    return
                if not rows:
                    yield event.plain_result("错误:\n" + "\n".join(errors))
                    return
                if total >= 3:
                    yield event.plain_result(f"分析完成，有效 {len(rows)} / {total}，正在生成图片...")
                items = await _build_card_items(rows)
                if errors:
                    items.append("部分谱面分析失败:\n" + "\n".join(errors))
                async for r in forward_results(event, items):
                    yield r
                return
            else:
                yield event.plain_result(f"已收到文件：{file_name}，正在生成分析图片...")
                row = await analyze_ett_chart(
                    chart_path, file_name, speed_rate, [], "NM", CACHE_DIR, score_goal=score_goal
                )
                async for r in _send_single_card(event, row):
                    yield r
                return

        if bid is not None:
            from ..api.osu import download_file_by_id

            chart_path, file_name = await download_file_by_id(CACHE_DIR, bid)
            row = await analyze_ett_chart(
                chart_path, file_name, speed_rate, [], "NM", CACHE_DIR, score_goal=score_goal
            )
            async for r in _send_single_card(event, row):
                yield r
            return

        yield event.plain_result(
            "请回复包含 .osu/.mc/.osz/.mcz 文件的消息，或使用 bid/mania 谱面网址指定谱面。"
        )
    except ETTParseError:
        yield event.plain_result("谱面解析失败，可能是文件损坏或格式不兼容。")
    except ETTNotManiaError:
        yield event.plain_result("该谱面不是 mania 模式，无法分析。")
    except ETTUnsupportedKeyError as e:
        yield event.plain_result(f"分析失败：{e}")
    except OfficialRunnerError as e:
        yield event.plain_result(f"计算失败：{e}")
    except Exception as e:
        text = str(e)
        if "超过" in text or "过大" in text:
            yield event.plain_result(
                "分析失败：文件过大。\n建议：可以删除图包内的媒体文件（音频/背景视频/图片）后再重新打包上传。"
            )
        else:
            yield event.plain_result(f"分析失败：{e}")
    finally:
        if chart_path and Path(chart_path).exists():
            asyncio.create_task(cleanup_temp_file(Path(chart_path)))


async def _build_card_items(rows: list) -> list:
    items: list = []
    for row in rows:
        try:
            img_path = await render_ett_card(row["template"])
            items.append([Plain(f"{row['file_name']}\n"), Image.fromFileSystem(img_path)])
        except Exception:
            logger.exception("ett card render failed")
            items.append(f"{row['file_name']}:\n{format_ett_result_text(row)}")
    return items


async def _send_single_card(event: AstrMessageEvent, row: dict):
    try:
        img_path = await render_ett_card(row["template"])
        yield event.chain_result([Image.fromFileSystem(img_path)])
    except Exception:
        logger.exception("ett card render failed")
        yield event.plain_result(format_ett_result_text(row))
