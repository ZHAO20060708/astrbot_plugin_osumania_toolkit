"""Run actual session_waiter dispatch for direct, follow-up and cancellation cases."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from astrbot.api.message_components import File
from astrbot.core.utils.session_waiter import SessionWaiter, USER_SESSIONS
from astrbot_plugin_osumania_toolkit.main import OsuManiaToolkit
from astrbot_plugin_osumania_toolkit.handlers import acc
from astrbot_plugin_osumania_toolkit.helpers import SenderSessionFilter


class Event:
    def __init__(self, text, path=None, sender="A", origin="group:test"):
        self.message_str = text
        self.message_obj = self
        self.message = [File(name=path.name, file=str(path))] if path else []
        self.unified_msg_origin = origin
        self.get_sender_id = lambda: sender
        self.plain_result = str
        self.sent = []

    async def send(self, value):
        self.sent.append(value)


class AccSessions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.chart = self.root / "input.osu"
        self.chart.write_text(
            "osu file format v14\n[General]\nMode: 3\n[Difficulty]\nCircleSize:4\n[HitObjects]\n"
            + "".join(f"64,192,{1000 + i * 250},1,0,0:0:0:0:\n" for i in range(16))
        )
        self.plugin = OsuManiaToolkit.__new__(OsuManiaToolkit)
        self.plugin._cleanup_tasks = set()
        self.key = SenderSessionFilter().filter

    async def start(self, event):
        sequence = self.plugin.acc_cmd(event)
        prompt = await anext(sequence)
        done = asyncio.create_task(anext(sequence, None))
        await asyncio.sleep(0)
        self.assertIn(self.key(event), USER_SESSIONS)
        return prompt, done

    async def submit(self, event):
        await SessionWaiter.trigger(self.key(event), event)
        return event.sent

    async def test_direct_and_single_song_file(self):
        for text, path, expected in (
            ("/acc 1145,1419,1981 99-98-97", None, "第3首"),
            ("/单曲 1 99.5", self.chart, "第1首: 99.5"),
            ("/acc beta nan-nan-nan-nan", None, "计算错误"),
            ("/acc beta 101-102-103-104 -r", None, "计算错误"),
            ("/acc beta 99-100-10-10", None, "第2首"),
            ("/acc 1,0 95-95", None, "正整数"),
        ):
            result = [r async for r in self.plugin.acc_cmd(Event(text, path))]
            self.assertEqual(len(result), 1)
            self.assertIn(expected, result[0])

    async def test_member_isolation_direct_mode_and_cancel(self):
        first = Event("/acc beta")
        _, done = await self.start(first)
        for other in (
            Event("0", sender="B"),
            Event("95-95-95-95", sender="B"),
            Event("0", origin="group:other"),
            Event("0", origin="private:A"),
        ):
            self.assertEqual(await self.submit(other), [])
            self.assertFalse(done.done())
        self.assertIn("计算错误", (await self.submit(Event("95-95")))[0])
        self.assertIn("第4首", (await self.submit(Event("95-95-95-95")))[0])
        await asyncio.wait_for(done, 1)
        self.assertNotIn(self.key(first), USER_SESSIONS)

        _, done = await self.start(Event("/单曲", self.chart))
        self.assertIn("取消", (await self.submit(Event("0")))[0])
        await asyncio.wait_for(done, 1)

    async def test_bare_reverse_then_counts_or_chart(self):
        for selection, values, expected in (
            (Event("1145,1419,1981"), "99-98-97", "第3首"),
            (Event("1", self.chart), "99.5", "第1首: 99.5"),
            (Event("beta"), "95-95-95-95", "第4首"),
        ):
            prompt, done = await self.start(Event("/acc -r"))
            self.assertIn("段位", prompt)
            prompt = (await self.submit(selection))[0]
            self.assertIn("单曲 ACC", prompt)
            result = (await self.submit(Event(values)))[0]
            self.assertIn("推算段位ACC变化", result)
            self.assertIn(expected, result)
            await asyncio.wait_for(done, 1)

    async def test_single_song_bid_then_scalar(self):
        with patch.object(
            acc,
            "download_file_by_id",
            AsyncMock(return_value=(self.chart, "chart.osu")),
        ):
            prompt, done = await self.start(Event("/acc b123 1"))
        self.assertIn("99.5", prompt)
        self.assertIn("99.5", (await self.submit(Event("99.5")))[0])
        await asyncio.wait_for(done, 1)

    async def test_bare_then_malody_file(self):
        path = self.root / "input.mc"
        path.write_text(
            json.dumps(
                {
                    "meta": {
                        "mode": 0,
                        "mode_ext": {"column": 4},
                        "creator": "test",
                        "version": "4K",
                        "song": {"title": "test", "artist": "test"},
                    },
                    "time": [{"beat": [0, 0, 1], "bpm": 120}],
                    "note": [{"beat": [1, 0, 1], "column": 1}],
                }
            )
        )
        _, done = await self.start(Event("/acc 1"))
        prompt = (await self.submit(Event("", path)))[0]
        self.assertIn("物量分布：1", prompt)
        result = await self.submit(Event("100"))
        self.assertIn("第1首: 100", result[0])
        await asyncio.wait_for(done, 1)
        self.assertTrue(path.is_file())
