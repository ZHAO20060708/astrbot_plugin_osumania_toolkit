"""Offline plugin regressions. Use an isolated AstrBot environment; no external I/O."""

import asyncio
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from astrbot_plugin_osumania_toolkit.algorithm import mapview, utils
from astrbot_plugin_osumania_toolkit.algorithm.conversion import convert_mc_to_osu
from astrbot_plugin_osumania_toolkit.algorithm.ett import ett
from astrbot_plugin_osumania_toolkit.handlers import pattern, percy, mania_map, omtk
from astrbot_plugin_osumania_toolkit.handlers import ett as ett_handler


def event(text):
    return SimpleNamespace(
        message_str=text, plain_result=str, chain_result=lambda value: value
    )


class ChartTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def archive(self, name, contents):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as fp:
            for filename, content in contents.items():
                fp.writestr(filename, content)
        return path

    async def test_requests_never_share_chart_files_or_cleanup(self):
        first = self.archive("a.osz", {"same.osu": "A"})
        second = self.archive("b.osz", {"same.osu": "B"})
        for mod, method, analyze in (
            (
                ett,
                "analyze_ett_chart",
                lambda z: ett.analyze_ett_zip(z, 1, [], "NM", self.root),
            ),
            (
                mapview,
                "analyze_mapview_chart",
                lambda z: mapview.analyze_mapview_zip(z, 1, None, [], "NM", self.root),
            ),
            (pattern, "_analyze_single_chart", lambda z: pattern._analyze_zip(z, 1)),
        ):
            with (
                self.subTest(name=method),
                patch.object(pattern, "CACHE_DIR", self.root),
            ):
                entered = asyncio.Event()
                release = asyncio.Event()
                files = []

                async def read(path, *args, **kwargs):
                    files.append(path)
                    if len(files) == 1:
                        entered.set()
                        await release.wait()
                    return path.read_text()

                with patch.object(mod, method, read):
                    pending = asyncio.create_task(analyze(first))
                    try:
                        await asyncio.wait_for(entered.wait(), 2)
                        other = await analyze(second)
                    finally:
                        release.set()
                    result = await pending
                self.assertEqual(other[0], ["B"])
                self.assertEqual(result[0], ["A"])
                self.assertNotEqual(files[0], files[1])
                self.assertFalse(any(p.exists() for p in files))

    async def test_duplicate_basenames_and_limits_before_extraction(self):
        archive = self.archive(
            "test.osz", {"a/x.osu": "A", "b/x.osu": "B", "c/x_1.osu": "C"}
        )
        files = utils.extract_zip_file(archive, self.root)
        self.assertEqual([p.read_text() for p in files], list("ABC"))
        archive = self.archive("many.osz", {f"{i}.osu": str(i) for i in range(16)})

        async def count(path, *args):
            return len(list(path.parent.glob("*.osu")))

        with patch.object(mapview, "analyze_mapview_chart", count):
            for limit, expected in ((15, 15), (0, 16)):
                images, _, total = await mapview.analyze_mapview_zip(
                    archive, 1, None, [], "NM", self.root, max_charts=limit
                )
                self.assertEqual((total, images), (16, [expected] * expected))
        empty = self.root / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "超过"):
            utils.extract_chart_batch(archive, empty, max_charts=2, max_bytes=1)
        self.assertFalse(list(empty.iterdir()))

    async def test_skin_same_name_different_results(self):
        files = []

        async def render(path, degree, lazer, output):
            output.write_text(str(degree))
            files.append(output)

        with (
            patch.object(percy, "CACHE_DIR", self.root),
            patch.object(percy, "process_ln_image", render),
            patch(
                "astrbot_plugin_osumania_toolkit.helpers.get_attached_file",
                AsyncMock(return_value=(self.root / "skin.png", "skin.png")),
            ),
            patch.object(percy, "cleanup_temp_file", AsyncMock()),
        ):
            for degree in (25, 30):
                self.assertEqual(
                    len(
                        [
                            item
                            async for item in percy.run_percy(
                                None, event(f"/percy {degree}")
                            )
                        ]
                    ),
                    1,
                )
        self.assertNotEqual(*files)
        self.assertEqual([float(p.read_text()) for p in files], [25, 30])

    def test_sample_filename_goes_in_custom_sample_field(self):
        path = self.root / "test.mc"
        data = {
            "meta": {
                "mode": 0,
                "mode_ext": {"column": 4},
                "creator": "test",
                "version": "4K",
                "song": {"title": "test", "artist": "test"},
            },
            "time": [{"beat": [0, 0, 1], "bpm": 120}],
            "note": [
                {"beat": [1, 0, 1], "column": 1, "sound": "tap.wav"},
                {
                    "beat": [2, 0, 1],
                    "endbeat": [3, 0, 1],
                    "column": 2,
                    "sound": "ln.wav",
                },
            ],
        }
        path.write_text(json.dumps(data))
        chart = Path(convert_mc_to_osu(str(path))).read_text()
        rows = chart.split("[HitObjects]")[1].strip().splitlines()
        self.assertEqual([r.split(",")[4] for r in rows], ["0", "0"])
        self.assertTrue(rows[0].endswith(":tap.wav") and rows[1].endswith(":ln.wav"))

    def test_mod_order_speed_range_and_conflicts(self):
        for flags in ("+DT +HR", "+HR +DT", "+DTHR", "+HRDT"):
            values = utils.parse_cmd("/mapview b123 " + flags)
            self.assertEqual(values[:4], (1.5, "HR", [], 123))
            self.assertFalse(values[-1])
        for flags in (
            "+HR OD8",
            "OD8 +HR",
            "+HR +EZ",
            "+DT +HT",
            "+NC +DT",
            "+HO +IN",
            "+DT x3",
            "x3 +DT",
            "+DT +DT",
        ):
            self.assertTrue(utils.parse_cmd("/mapview b123 " + flags)[-1], flags)
        for flags in ("x1.1 +DT", "+DT x1.1"):
            self.assertAlmostEqual(utils.parse_cmd(flags)[0], 1.65)
        self.assertEqual(
            mania_map.parse_legacy_mapview_request("/rework b123 OD0")[2]["odFlag"], 0
        )
        with self.assertRaises(mania_map.ManiaMapAnalyserError):
            mania_map.parse_request("/ma 123 456")

    async def test_msd_score_goal_reaches_chart_and_batch(self):
        for name, target in (
            ("chart.osu", "analyze_ett_chart"),
            ("charts.osz", "analyze_ett_zip"),
        ):
            with (
                patch.object(
                    ett_handler,
                    "get_attached_file",
                    AsyncMock(return_value=(self.root / name, name)),
                ),
                patch.object(
                    ett_handler, target, AsyncMock(side_effect=ett.ETTParseError())
                ) as analyze,
            ):
                results = [
                    item
                    async for item in ett_handler.run_ett(
                        None, event("/msd x1.25 0.98")
                    )
                ]
                self.assertTrue(results)
                self.assertIn(1.25, analyze.await_args.args)
                self.assertEqual(analyze.await_args.kwargs["score_goal"], 0.98)
        for arg in ("0.98 0.97", "nan", "1.1", "x1.1 x1.2", "nonsense"):
            results = [
                item async for item in ett_handler.run_ett(None, event("/ett " + arg))
            ]
            self.assertIn("错误", results[0], arg)

    async def test_help_aliases(self):
        for cmd, example in (("ma", "/mag"), ("msd", "0.98")):
            results = [
                item async for item in omtk.run_omtk(None, event(f"/omtk {cmd} 1"))
            ]
            self.assertEqual(len(results), 1)
            self.assertIn(example, results[0])
