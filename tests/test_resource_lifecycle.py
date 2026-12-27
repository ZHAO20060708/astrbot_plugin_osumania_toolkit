"""Regression tests for latency, cache ownership, and renderer task lifetime."""

import ast
import asyncio
import importlib.util
import logging
import math
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty
from unittest.mock import AsyncMock, patch

PLUGIN_DIR = Path(__file__).resolve().parent.parent


def load_functions(path, names, namespace):
    """Load exact production functions without optional AstrBot dependencies.

    Args:
        path: Source file to read.
        names: Function or method names to extract unchanged.
        namespace: Globals supplied by the isolated test harness.

    Returns:
        Namespace containing the compiled production functions.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    nodes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in names
    ]
    code = ast.Module(body=nodes, type_ignores=[])
    exec(compile(code, str(path), "exec"), namespace)  # noqa: S102
    return namespace


class ResourceLifecycleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.namespace = {
            "asyncio": asyncio,
            "shutil": shutil,
            "time": time,
            "Path": Path,
            "logger": logging.getLogger("resource-lifecycle-test"),
            "_get_cache_root": lambda: self.cache,
        }
        load_functions(
            PLUGIN_DIR / "file" / "cleanup.py",
            {"_is_safe_cleanup_target", "cleanup_paths", "cleanup_old_cache"},
            self.namespace,
        )

    def tearDown(self):
        self.temp.cleanup()

    async def test_acc_answer_does_not_wait_for_delayed_cleanup(self):
        self.namespace.update(
            calculate_acc_from_dan=lambda *args: ([98.5], None),
            get_acc_result_text=lambda *args: "calculated answer",
        )
        load_functions(PLUGIN_DIR / "main.py", {"_acc_calculate"}, self.namespace)
        plugin = types.SimpleNamespace(_cleanup_tasks=set())
        result = await asyncio.wait_for(
            self.namespace["_acc_calculate"](
                plugin,
                {"mode": "predefined", "dan_name": "1danv2", "acc_str": "98.5"},
            ),
            timeout=0.1,
        )
        self.assertEqual(result, "calculated answer")

    async def test_acc_schedules_file_cleanup_after_answer(self):
        self.namespace.update(
            calculate_acc_from_dan=lambda *args: ([98.5], None),
            get_acc_result_text=lambda *args: "calculated answer",
        )
        load_functions(PLUGIN_DIR / "main.py", {"_acc_calculate"}, self.namespace)
        cached = self.cache / "downloaded.osu"
        cached.write_text("generated")
        plugin = types.SimpleNamespace(_cleanup_tasks=set())
        result = await asyncio.wait_for(
            self.namespace["_acc_calculate"](
                plugin,
                {
                    "mode": "predefined",
                    "dan_name": "1danv2",
                    "acc_str": "98.5",
                    "osu_path": cached,
                },
            ),
            timeout=0.1,
        )
        self.assertEqual(result, "calculated answer")
        self.assertTrue(cached.exists())
        self.assertEqual(len(plugin._cleanup_tasks), 1)
        tasks = list(plugin._cleanup_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.assertFalse(plugin._cleanup_tasks)

    async def test_maintenance_reserves_render_slots_and_protects_fresh_files(self):
        self.namespace["math"] = math
        load_functions(
            PLUGIN_DIR / "main.py", {"_coerce_float", "_maintain_cache"}, self.namespace
        )
        output_dir = self.root / "outputs"
        output_dir.mkdir()
        old = output_dir / "old.png"
        fresh = output_dir / "fresh.png"
        old.write_text("old")
        fresh.write_text("fresh")
        os.utime(old, (0, 0))
        plugin = types.SimpleNamespace(
            config=types.SimpleNamespace(omtk_cache_max_age=0),
            cache_dir=self.cache,
            _render_capacity=2,
            render_semaphore=asyncio.Semaphore(2),
            _render_tasks={object()},
        )
        cleanup = self.namespace["cleanup_old_cache"]

        def guarded_cleanup(*args, **kwargs):
            self.assertTrue(plugin.render_semaphore.locked())
            cleanup(*args, **kwargs)

        self.namespace["cleanup_old_cache"] = guarded_cleanup
        self.namespace["asyncio"] = types.SimpleNamespace(
            to_thread=asyncio.to_thread,
            create_task=asyncio.create_task,
            shield=asyncio.shield,
            CancelledError=asyncio.CancelledError,
            sleep=AsyncMock(side_effect=asyncio.CancelledError),
        )
        with self.assertRaises(asyncio.CancelledError):
            await self.namespace["_maintain_cache"](plugin)
        self.assertTrue(old.exists())
        plugin._render_tasks.clear()
        with self.assertRaises(asyncio.CancelledError):
            await self.namespace["_maintain_cache"](plugin)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertFalse(plugin.render_semaphore.locked())

    async def test_cancelled_maintenance_waits_for_filesystem_work(self):
        gate = threading.Event()
        started = threading.Event()

        def slow_cleanup(*args, **kwargs):
            started.set()
            gate.wait(timeout=2)

        self.namespace.update(math=math, cleanup_old_cache=slow_cleanup)
        load_functions(
            PLUGIN_DIR / "main.py", {"_coerce_float", "_maintain_cache"}, self.namespace
        )
        plugin = types.SimpleNamespace(
            config=types.SimpleNamespace(omtk_cache_max_age=24),
            cache_dir=self.cache,
            _render_capacity=1,
            render_semaphore=asyncio.Semaphore(1),
            _render_tasks=set(),
        )
        task = asyncio.create_task(self.namespace["_maintain_cache"](plugin))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            task.cancel()
            await asyncio.sleep(0)
            self.assertTrue(plugin.render_semaphore.locked())
        finally:
            gate.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertFalse(plugin.render_semaphore.locked())

    def test_renderer_cache_roots_expire_only_old_files(self):
        for name in ("outputs", "osu-download-cache", "cover-cache"):
            with self.subTest(name=name):
                root = self.root / name
                root.mkdir()
                old = root / "old-generated-file"
                fresh = root / "fresh-generated-file"
                old.write_text("old")
                fresh.write_text("fresh")
                os.utime(old, (0, 0))
                self.namespace["cleanup_old_cache"](root, max_age_hours=24)
                self.assertFalse(old.exists())
                self.assertTrue(fresh.exists())

    async def test_uploaded_original_and_runtime_are_not_cleanup_targets(self):
        for root in (self.root / "runtime", self.root / "uploads"):
            root.mkdir()
            original = root / "original.osu"
            original.write_text("keep")
            os.utime(original, (0, 0))
            self.namespace["cleanup_old_cache"](root, max_age_hours=0)
            await self.namespace["cleanup_paths"](original, delay=0)
            self.assertEqual(original.read_text(), "keep")

    async def test_symlink_does_not_escape_managed_cache(self):
        outside = self.root / "uploads"
        outside.mkdir()
        original = outside / "original.osu"
        original.write_text("keep")
        link = self.cache / "outside"
        link.symlink_to(outside, target_is_directory=True)
        await self.namespace["cleanup_paths"](link / original.name, delay=0)
        self.namespace["cleanup_old_cache"](self.cache, max_age_hours=0)
        self.assertTrue(original.exists())

    async def test_pattern_handler_preserves_uploaded_original(self):
        path = self.root / "user-upload.osu"
        path.write_text("keep")
        load_functions(
            PLUGIN_DIR / "handlers" / "pattern.py", {"_safe_unlink"}, self.namespace
        )
        await self.namespace["_safe_unlink"](path)
        self.assertTrue(path.exists())

    async def test_timed_out_render_keeps_slot_until_thread_finishes(self):
        gate = threading.Event()
        started = threading.Event()
        finished = threading.Event()

        def generate():
            started.set()
            gate.wait(timeout=2)
            finished.set()
            return {"image_path": ""}

        class Event:
            def plain_result(self, text):
                return text

        self.namespace.update(
            AstrMessageEvent=Event, ManiaMapAnalyserError=RuntimeError
        )
        load_functions(
            PLUGIN_DIR / "handlers" / "mania_map.py", {"_render"}, self.namespace
        )
        plugin = types.SimpleNamespace(
            render_service=object(),
            render_semaphore=asyncio.Semaphore(1),
            render_timeout_seconds=0.03,
            _render_tasks=set(),
        )
        try:
            replies = [
                item
                async for item in self.namespace["_render"](
                    plugin, Event(), "working", generate
                )
            ]
            self.assertTrue(started.is_set())
            self.assertIn("超时", replies[-1])
            self.assertFalse(finished.is_set())
            self.assertTrue(plugin.render_semaphore.locked())
            rejected = [
                item
                async for item in self.namespace["_render"](
                    plugin, Event(), "working", generate
                )
            ]
            self.assertIn("任务较多", rejected[-1])
        finally:
            gate.set()
            if plugin._render_tasks:
                await asyncio.gather(*plugin._render_tasks, return_exceptions=True)
        self.assertFalse(plugin.render_semaphore.locked())

    async def test_successful_render_keeps_reply_and_image_contract(self):
        image = self.root / "rendered.png"
        image.write_bytes(b"generated")

        class Event:
            message_obj = types.SimpleNamespace(message_id="message-1")

            def plain_result(self, text):
                return text

            def chain_result(self, chain):
                return chain

        self.namespace.update(
            AstrMessageEvent=Event,
            ManiaMapAnalyserError=RuntimeError,
            Reply=lambda id: ("reply", id),
            Image=types.SimpleNamespace(fromFileSystem=lambda path: ("image", path)),
        )
        load_functions(
            PLUGIN_DIR / "handlers" / "mania_map.py", {"_render"}, self.namespace
        )
        plugin = types.SimpleNamespace(
            render_service=object(),
            render_semaphore=asyncio.Semaphore(1),
            render_timeout_seconds=1,
            _render_tasks=set(),
        )
        replies = [
            item
            async for item in self.namespace["_render"](
                plugin, Event(), "working", lambda: {"image_path": str(image)}
            )
        ]
        self.assertEqual(replies[0], "working")
        self.assertEqual(replies[1], [("reply", "message-1"), ("image", str(image))])
        self.assertFalse(plugin.render_semaphore.locked())
        self.assertFalse(plugin._render_tasks)

    def test_runtime_shutdown_wakes_queued_render_callers(self):
        package_name = "toolkit_resource_test"
        package = types.ModuleType(package_name)
        package.__path__ = []
        errors = types.ModuleType(f"{package_name}.errors")
        errors.ManiaMapAnalyserError = RuntimeError
        name = f"{package_name}.browser_runtime"
        spec = importlib.util.spec_from_file_location(
            name, PLUGIN_DIR / "astrbot_service" / "browser_runtime.py"
        )
        module = importlib.util.module_from_spec(spec)
        with patch.dict(
            sys.modules,
            {package_name: package, errors.__name__: errors, name: module},
        ):
            spec.loader.exec_module(module)

        gate = threading.Event()
        started = threading.Event()

        class Runtime(module.ChromiumRenderRuntime):
            def _ensure_runtime_ready(self):
                pass

            def _render_page(self, request):
                started.set()
                gate.wait(timeout=2)
                return request.output_path

            def _shutdown_worker(self):
                pass

        runtime = Runtime(self.root)
        executor = ThreadPoolExecutor(max_workers=2)
        request = module.RenderRequest(self.root / "output.png", {}, "full_card")
        try:
            running = executor.submit(runtime.render, request)
            self.assertTrue(started.wait(timeout=1))
            queued = executor.submit(runtime.render, request)
            deadline = time.monotonic() + 1
            while runtime._jobs.empty() and time.monotonic() < deadline:
                time.sleep(0.001)
            self.assertFalse(runtime._jobs.empty())
            timer = threading.Timer(0.01, gate.set)
            timer.start()
            runtime.close()
            self.assertEqual(running.result(timeout=1), request.output_path)
            with self.assertRaisesRegex(RuntimeError, "已关闭"):
                queued.result(timeout=1)
            with self.assertRaisesRegex(RuntimeError, "已关闭"):
                runtime.render(request)
        finally:
            gate.set()
            while True:
                try:
                    job = runtime._jobs.get_nowait()
                except Empty:
                    break
                if job is not None and not job[1].done():
                    job[1].set_exception(RuntimeError("test cleanup"))
            runtime.close()
            executor.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
