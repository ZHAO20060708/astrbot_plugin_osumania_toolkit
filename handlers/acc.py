"""Direct and interactive ACC requests share the same source and value parser."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.core.utils.session_waiter import SessionController, session_waiter

from ..algorithm.acc import (
    AccRequest,
    calculate_map_notes,
    extract_note_counts_from_dan,
    parse_acc_request,
)
from ..algorithm.conversion import convert_mc_to_osu
from ..api.osu import download_file_by_id
from ..astrbot_service.errors import ManiaMapAnalyserError
from ..data import dan_data
from ..file.cache import CACHE_DIR
from ..file.cleanup import cleanup_paths
from ..helpers import SenderSessionFilter, get_attached_file


async def _select(event: AstrMessageEvent, request: AccRequest) -> dict | None:
    """Read any chart once; only counts and flags remain during the wait."""
    if request.errors:
        raise ValueError("\n".join(request.errors))
    attachment = await get_attached_file(event, (".osu", ".mc"))
    if attachment and (request.dan or request.bid or request.counts):
        raise ValueError(
            "已收到谱面附件，请只指定曲数与 ACC，或单独发送段位、谱面 ID 或物量。"
        )
    state = {
        "acc_str": request.values,
        "sv2_flag": request.sv2,
        "reverse_flag": request.reverse,
    }
    if request.dan:
        counts, error = extract_note_counts_from_dan(
            dan_data.dan_notes[request.dan], request.sv2
        )
        if error:
            raise ValueError(error)
        state.update(mode="predefined", dan_name=request.dan, note_counts=counts)
    elif request.counts:
        state.update(
            mode="custom", note_counts=request.counts, display_name="自定义物量"
        )
    elif attachment or request.bid:
        owned = []
        try:
            if attachment:
                path, name = attachment
                if name.lower().endswith(".mc"):
                    path = Path(
                        await asyncio.to_thread(
                            convert_mc_to_osu,
                            str(path),
                            str(CACHE_DIR),
                            unique=True,
                        )
                    )
                    owned.append(path)
            else:
                path, name = await download_file_by_id(CACHE_DIR, request.bid)
                owned.append(path)
            counts = await calculate_map_notes(path, request.songs or 4, request.sv2)
        except ManiaMapAnalyserError as exc:
            raise ValueError(str(exc)) from exc
        except Exception as exc:
            logger.warning("解析 ACC 谱面失败: %s", type(exc).__name__)
            raise ValueError(
                "无法读取谱面，请检查 .osu/.mc 格式及 mania 模式。"
            ) from exc
        finally:
            if owned:
                await cleanup_paths(*owned, delay=0)
        if not counts or min(counts) <= 0:
            raise ValueError(
                "有分段没有音符，请核对曲数或直接指定物量。单首可用 /acc 1。"
            )
        state.update(
            mode="file" if attachment else "bid", note_counts=counts, display_name=name
        )
    elif request.values:
        raise ValueError("请同时提供段位名、谱面或各曲物量。")
    else:
        return None
    return state


def _prompt(state: dict | None, request: AccRequest) -> str:
    if not state:
        return (
            "请发送段位名（如 beta）、各曲物量（如 1145,1419,1981），"
            "或上传 .osu/.mc 谱面。\n"
            f"自动分为 {request.songs or 4} 首，也可随谱面指定曲数。输入 0 取消。"
        )
    counts = state["note_counts"]
    source = (
        f"已选择段位：{state['dan_name']}"
        if state["mode"] == "predefined"
        else ("物量分布：" + "、".join(map(str, counts)))
    )
    kind = "单曲 ACC" if state["reverse_flag"] else "累计 ACC"
    example = "-".join(["99.5"] * len(counts))
    return f"{source}\n请输入 {len(counts)} 个{kind}，如 {example}。输入 0 取消。"


async def run_acc(plugin, event: AstrMessageEvent, text: str):
    initial = parse_acc_request(text)
    try:
        state = await _select(event, initial)
    except ValueError as exc:
        yield event.plain_result(str(exc))
        return
    if state and state["acc_str"]:
        yield event.plain_result(await plugin._acc_calculate(state))
        return

    @session_waiter(timeout=60, record_history_chains=False)
    async def answer(controller: SessionController, reply: AstrMessageEvent):
        nonlocal state
        value = reply.message_str.strip()
        if value == "0":
            await reply.send(reply.plain_result("操作已取消。"))
            controller.stop()
            return

        async def retry(prompt: str):
            await reply.send(reply.plain_result(prompt))
            controller.keep(timeout=60, reset_timeout=True)

        if not state:
            followup = parse_acc_request(value)
            if followup.reverse or followup.sv2 or followup.bid:
                return await retry(
                    "请在首条命令中指定 -r、-sv2 或谱面 ID。输入 0 取消。"
                )
            followup.reverse = initial.reverse
            followup.sv2 = initial.sv2
            followup.songs = followup.songs or initial.songs
            try:
                state = await _select(reply, followup)
            except ValueError as exc:
                return await retry(f"{exc} 输入 0 取消。")
            if not state or not state["acc_str"]:
                return await retry(_prompt(state, initial))
        else:
            if not re.fullmatch(r"\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)*", value):
                return await retry(_prompt(state, initial))
            state["acc_str"] = value

        result = await plugin._acc_calculate(state)
        if result.startswith("计算错误"):
            return await retry(f"{result}\n请重新输入或输入 0 取消。")
        await reply.send(reply.plain_result(result))
        controller.stop()

    yield event.plain_result(_prompt(state, initial))
    try:
        await answer(event, session_filter=SenderSessionFilter())
    except TimeoutError:
        yield event.plain_result("操作已超时，会话结束。")
