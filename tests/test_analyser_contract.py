"""Command and rendering-contract regressions, without optional dependencies."""
import ast
import asyncio
import importlib.util
import math
import platform
import re
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))


def load_source(path, names, namespace):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.Assign, ast.AnnAssign)) and (not isinstance(node, ast.FunctionDef) or node.name in names)]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


class AnalyserContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = load_source(
            ROOT / "handlers/mania_map.py",
            {"_normalize_bid", "_build_runtime_overrides", "parse_request"},
            {"re": re, "math": math, "urlsplit": urlsplit, "ManiaMapAnalyserError": ValueError},
        )["parse_request"]

    def test_prefixed_bid_matches_documented_command(self):
        self.assertEqual(type(self).parser("/ma b5774801")[0], "5774801")

    def test_existing_aliases_urls_rates_and_conversions(self):
        parse = type(self).parser
        self.assertEqual(parse("/mag5774801+dt")[1:], ({"contentBar": "Graph"}, {"speedRate": 1.5}))
        self.assertEqual(parse("/ma -p https://osu.ppy.sh/beatmapsets/2588492#mania/5774801+ht0.75")[1:], ({"contentBar": "Pattern"}, {"speedRate": .75}))
        self.assertEqual(parse("/ma 5774801+in")[2], {"cvtFlag": "IN"})
        self.assertEqual(parse("/ma 5774801+ho")[2], {"cvtFlag": "HO"})
        with self.assertRaises(ValueError):
            parse("/ma 5774801+dtNaN")

    def test_aarch64_runner_is_selected_without_changing_x86_default(self):
        spec = importlib.util.spec_from_file_location("ett_calc_test", ROOT / "algorithm/ett/calc.py")
        calc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(calc)
        with patch.object(platform, "system", return_value="Linux"), patch.object(platform, "machine", return_value="aarch64"):
            self.assertEqual(calc._ordered_runner_candidates()[0], "official_minacalc_runner-aarch64")
        with patch.object(platform, "system", return_value="Linux"), patch.object(platform, "machine", return_value="x86_64"):
            self.assertEqual(calc._ordered_runner_candidates()[0], "official_minacalc_runner")

    def test_graph_capture_requests_visible_graph(self):
        from astrbot_plugin_osumania_toolkit.astrbot_service import service_mania_map_analyser as module
        with tempfile.TemporaryDirectory() as temp, patch.object(module, "ChromiumRenderRuntime"):
            service = module.ManiaMapAnalyserService(ROOT, Path(temp), {
                "capture_target": "graph_only", "content_bar": "Auto", "enable_cover_art": False,
            })
            service.generate_from_file(ROOT / "tests/fixtures/5774801.osu", {}, {})
            request = service.runtime.render.call_args.args[0]
            self.assertEqual(request.payload["settings"]["contentBar"], "Graph")

    def test_mapview_plain_bid_reaches_modern_renderer(self):
        path = ROOT / "handlers/mapview.py"
        tree = ast.parse(path.read_text())
        node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_mapview")
        async def render_bid(*args):
            yield "rendered plain bid"
        namespace = {"Path": Path, "AstrMessageEvent": object, "_CHART_EXTS": (".osu",),
            "parse_cmd": lambda text: (1, None, [], None, "NM", []),
            "get_attached_file": AsyncMock(return_value=None),
            "parse_legacy_mapview_request": lambda text: ("5774801", {}, {}),
            "render_bid": render_bid,
            "ParseError": ValueError, "PatternParseError": ValueError,
            "NotManiaError": ValueError, "PatternNotManiaError": ValueError,
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec"), namespace)
        event = types.SimpleNamespace(message_str="/mapview 5774801", plain_result=lambda s: s)
        plugin = types.SimpleNamespace(render_service=object())
        async def invoke():
            return [item async for item in namespace["run_mapview"](plugin, event)]
        self.assertEqual(asyncio.run(invoke()), ["rendered plain bid"])


if __name__ == "__main__":
    unittest.main()
