"""Transient mirror errors, invalid cached content and per-request ownership."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from astrbot_plugin_osumania_toolkit.api.osu import download_file_by_id
from astrbot_plugin_osumania_toolkit.astrbot_service import downloader

CHART = (
    b"\xef\xbb\xbfosu file format v14\r\n\r\n[General]\r\nMode: 3\r\n"
    b"[HitObjects]\r\n64,192,1000,1,0,0:0:0:0:\r\n"
)


def response(body):
    src = io.BytesIO(body)
    src.headers = {"Content-Disposition": 'attachment; filename="Test.osu"'}
    return src


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name)
        sleep = patch.object(downloader.time, "sleep")
        self.addCleanup(sleep.stop)
        sleep.start()

    def test_bad_responses_never_reach_cache(self):
        for i, bad in enumerate(
            (
                b"",
                b"<html>Busy</html>",
                b"osu file format v14\n[HitObjects]\n",
                CHART.split(b"64,")[0] + b"bad",
            ),
            start=1,
        ):
            with patch.object(
                downloader, "urlopen", side_effect=[response(bad), response(CHART)]
            ) as fetch:
                path = downloader.download_beatmap_file(str(i), self.temp)
                self.assertEqual(path.read_bytes(), CHART)
                self.assertEqual(
                    downloader.download_beatmap_file(str(i), self.temp), path
                )
                self.assertEqual(fetch.call_count, 2)
        self.assertFalse(list(self.temp.glob("*.tmp")))

    def test_invalid_existing_entry_refetched(self):
        (self.temp / "123.osu").write_text("<html>Busy</html>")
        with patch.object(downloader, "urlopen", return_value=response(CHART)):
            path = downloader.download_beatmap_file("123", self.temp)
        self.assertEqual(path.read_bytes(), CHART)

    def test_short_response_is_retried_even_after_first_hit_object(self):
        first = response(CHART)
        complete = CHART + b"192,192,1300,1,0,0:0:0:0:\n"
        first.headers["Content-Length"] = str(len(complete))
        with patch.object(
            downloader, "urlopen", side_effect=[first, response(complete)]
        ) as fetch:
            path = downloader.download_beatmap_file("123", self.temp)
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(path.read_bytes(), complete)

    def test_retry_budget_and_404(self):
        for problem, attempts in (
            (HTTPError("test", 404, "missing", {}, None), 1),
            (TimeoutError("test"), 4),
            (lambda *a, **kw: response(b"not a chart"), 4),
        ):
            with patch.object(downloader, "urlopen", side_effect=problem) as fetch:
                with self.assertRaises(downloader.ManiaMapAnalyserError):
                    downloader.download_beatmap_file("456", self.temp)
                self.assertEqual(fetch.call_count, attempts)
                self.assertFalse(list(self.temp.iterdir()))

    async def test_legacy_retries_preserves_name_and_separates_paths(self):
        with patch.object(
            downloader,
            "urlopen",
            side_effect=[response(b""), response(CHART), response(CHART)],
        ) as fetch:
            first, name = await download_file_by_id(self.temp, 123)
            second, _ = await download_file_by_id(self.temp, 123)
        self.assertEqual(name, "Test.osu")
        self.assertNotEqual(first, second)
        first.unlink()
        self.assertEqual(second.read_bytes(), CHART)
        self.assertEqual(fetch.call_count, 3)
