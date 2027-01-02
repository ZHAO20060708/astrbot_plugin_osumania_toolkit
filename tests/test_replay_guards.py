"""Synthetic inputs only: malformed replay, chart, session and grade handling."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from astrbot.api.message_components import File, Image
from astrbot_plugin_osumania_toolkit import helpers
from astrbot_plugin_osumania_toolkit.algorithm.detector import delta as detector
from astrbot_plugin_osumania_toolkit.algorithm.detector.pipeline import (
    format_analyze_result,
)
from astrbot_plugin_osumania_toolkit.algorithm.scoring import card, convert, ruleset
from astrbot_plugin_osumania_toolkit.handlers import (
    analyze,
    cvtscore,
    delta_scatter,
    replay_viz,
)
from astrbot_plugin_osumania_toolkit.main import OsuManiaToolkit
from astrbot_plugin_osumania_toolkit.parser.osu_file_parser import osu_file
from astrbot_plugin_osumania_toolkit.render import lifebar
from astrbot_plugin_osumania_toolkit.render import utils as plots


def message(text, *components):
    return SimpleNamespace(
        message_str=text,
        plain_result=str,
        message_obj=SimpleNamespace(message=list(components)),
    )


class ReplayGuards(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    async def test_expired_files_do_not_leak_exceptions(self):
        attachment = File(name="expired.osr", file="")
        with patch.object(
            File, "get_file", AsyncMock(side_effect=TimeoutError("private-URL"))
        ):
            for cmd, handler in (
                ("analyze", analyze.run_analyze),
                ("cvtscore", cvtscore.run_cvtscore),
                ("delta b123", delta_scatter.run_delta),
                ("spectrum", replay_viz.run_spectrum),
                ("lifebar", replay_viz.run_lifebar),
            ):
                result = [
                    item async for item in handler(None, message("/" + cmd, attachment))
                ]
                self.assertEqual(len(result), 1)
                self.assertIn("重新上传", result[0])
                self.assertNotIn("private-URL", result[0])

    async def test_expired_image_errors_are_safe_for_both_effects(self):
        tool = OsuManiaToolkit.__new__(OsuManiaToolkit)
        image = Image.fromFileSystem(str(self.root / "expired.png"))
        with patch.object(
            Image,
            "convert_to_file_path",
            AsyncMock(side_effect=ValueError("private-URL")),
        ):
            for handler in (
                tool.osugreek_cmd(message("/希腊字母 alpha", image), "alpha"),
                tool.oli_cmd(message("/oli diff", image)),
            ):
                result = [item async for item in handler]
                self.assertEqual(len(result), 1)
                self.assertIn("重新上传", result[0])
                self.assertNotIn("private-URL", result[0])

    async def test_truncated_files_rejected_before_download_and_plot(self):
        for ext in ("mr", "osr"):
            path = self.root / f"truncated.{ext}"
            path.write_bytes(b"\x03\x01")
            attachment = File(name=path.name, file=str(path))
            plot = AsyncMock()
            with (
                patch.object(analyze, "download_file_by_id", AsyncMock()) as dl1,
                patch.object(delta_scatter, "download_file_by_id", AsyncMock()) as dl2,
            ):
                ev = message("/analyze b123", attachment)
                for gen in (
                    analyze.run_analyze(None, ev),
                    delta_scatter._run_delta_scatter(ev, plot),
                    replay_viz._run_replay_viz(ev, plot, allow_mr=True),
                ):
                    result = [item async for item in gen]
                    self.assertEqual(len(result), 1)
                    self.assertIn("回放", result[0])
                    self.assertNotIn("分析完成", result[0])
                dl1.assert_not_called()
                dl2.assert_not_called()
                plot.assert_not_called()

    def test_empty_chart_and_empty_key_stream(self):
        path = self.root / "empty.osu"
        path.write_text("not a chart")
        parsed = osu_file(path)
        parsed.process()
        self.assertNotEqual(parsed.status, "OK")
        self.assertTrue(card.validate_chart_status(parsed))
        replay = SimpleNamespace(status="OK", press_events_chart=[])
        self.assertTrue(card.validate_replay_status("osr", osr_obj=replay))
        self.assertTrue(card.validate_replay_status("mr", mr_obj=replay))

    def test_detector_and_charts_share_source_od_and_sv2_order(self):
        for build in (plots.build_default_rulesets, detector._build_default_rulesets):
            for od, expected in ((0, 0), (None, 8), (6.5, 6.5)):
                charts = build(
                    SimpleNamespace(od=od), SimpleNamespace(mods=["ScoreV2"])
                )
                self.assertEqual(
                    [r.template_context["template"] for r in charts], ["osu-sv2", "osu"]
                )
                self.assertEqual(
                    [r.template_context["diff"] for r in charts], [expected, expected]
                )

    async def test_replay_plots_keep_other_figures_and_same_named_files(self):
        from matplotlib import pyplot as plt
        from PIL import Image as Screenshot

        other = plt.figure()
        self.addCleanup(plt.close, other)

        def plot(name):
            data = SimpleNamespace(
                file_path="replay.osr",
                player_name=name,
                life_bar_graph="0|1,1000|0.6,2000|1,",
            )
            return Path(lifebar.plot_life(data, str(self.root)))

        first = await asyncio.to_thread(plot, "First")
        self.assertTrue(plt.fignum_exists(other.number))
        before = first.read_bytes()
        second, third = await asyncio.gather(
            asyncio.to_thread(plot, "Second"), asyncio.to_thread(plot, "Third")
        )
        self.assertEqual(len({first, second, third}), 3)
        self.assertEqual(first.read_bytes(), before)
        self.assertNotEqual(second.read_bytes(), third.read_bytes())
        for file in (first, second, third):
            with Screenshot.open(file) as picture:
                self.assertEqual(picture.size, (1200, 400))
        self.assertTrue(plt.fignum_exists(other.number))

    def test_suspicious_flag_visible_without_details(self):
        result = {"sus": True, "cheat": False, "reasons": ["details"]}
        self.assertIn("可疑", format_analyze_result(result, False))
        self.assertNotIn("details", format_analyze_result(result, False))
        self.assertIn("details", format_analyze_result(result, True))

    def test_session_keys_distinguish_senders_groups_and_direct_messages(self):
        key = helpers.SenderSessionFilter().filter

        def make(origin, sender):
            return SimpleNamespace(
                unified_msg_origin=origin, get_sender_id=lambda: sender
            )

        one = make("platform:GroupMessage:g", "alice")
        self.assertEqual(key(one), key(make("platform:GroupMessage:g", "alice")))
        for origin, sender in (
            ("platform:GroupMessage:g", "bob"),
            ("platform:GroupMessage:h", "alice"),
            ("platform:FriendMessage:alice", "alice"),
        ):
            self.assertNotEqual(key(one), key(make(origin, sender)))

    def test_header_grade_lamp_and_od_match_judgements(self):
        osr = SimpleNamespace(
            judge={"320": 150, "300": 10, "0": 0}, max_combo=160, mod=0
        )
        rule, info, error = ruleset.detect_source_ruleset(
            replay_kind="osr",
            osu_obj=SimpleNamespace(od=0),
            osr_obj=osr,
            mr_obj=None,
            force_sv2=None,
        )
        self.assertIsNone(error)
        self.assertEqual(info["od"], 0)
        score = {
            "status": "OK",
            "accuracy_fraction": 0.8833,
            "lamp": "MILL",
            "grade": {"name": "B"},
            "combo": {"combo_breaks": 3},
        }
        merged = convert._align_source_score_with_osr_header(
            score=score, source_ruleset=rule, osr_obj=osr
        )
        self.assertEqual(merged["accuracy_fraction"], 1)
        self.assertEqual(merged["grade"]["name"], "SS")
        self.assertEqual(merged["lamp"], "SS")
        self.assertEqual(merged["combo"]["combo_breaks"], 0)
        self.assertIn("谱面版本", convert._format_score_block("source", merged, rule))
        self.assertEqual(score["grade"]["name"], "B")
        osr.judge = {}
        self.assertIs(
            convert._align_source_score_with_osr_header(
                score=score, source_ruleset=rule, osr_obj=osr
            ),
            score,
        )
