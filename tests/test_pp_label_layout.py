"""Real-browser regression for the screenshot bridge's PP value capsules."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))


class PpLabelLayoutTests(unittest.TestCase):
    def test_pp_capsules_fit_track_at_both_ends_and_keep_full_text(self):
        from playwright.sync_api import sync_playwright
        from astrbot_plugin_osumania_toolkit.astrbot_service.browser_runtime import StaticFileServer

        server = StaticFileServer(ROOT)
        server.start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
                try:
                    page = browser.new_page(viewport={"width": 900, "height": 800})
                    base = f"http://127.0.0.1:{server.port}"
                    page.goto(f"{base}/bridge/render_bridge.html")
                    page.set_content(f"""
                        <link rel="stylesheet" href="{base}/osumania_map_analyser/ManiaMapAnalyser%20by%20Leo_Black/styles/main.css">
                        <link rel="stylesheet" href="{base}/bridge/render_theme.css">
                        <section class="card main-card use-osu-font"><ol id="pp-bars" class="pp-bars bars-live">
                        {''.join(f'<li class="pp-item"><div class="pp-track" style="width:{width}px"><div class="pp-head" style="--label-pos:{pos}%">{value}</div></div></li>' for width in (300, 420) for value, pos in (("1751.106", 97), ("100.0%", 97), ("0.000", 8), ("1.058", 50)))}
                        </ol></section>
                    """, wait_until="networkidle")
                    page.evaluate("document.fonts.ready")
                    bounds = page.locator(".pp-head").evaluate_all("""heads => heads.map(head => {
                        const pill = head.getBoundingClientRect();
                        const track = head.parentElement.getBoundingClientRect();
                        return {text: head.textContent, left: pill.left - track.left,
                            right: track.right - pill.right, clipped: head.scrollWidth > head.clientWidth};
                    })""")
                    self.assertEqual(len(bounds), 8)
                    for result in bounds:
                        with self.subTest(result=result):
                            self.assertGreaterEqual(result["left"], -0.5)
                            self.assertGreaterEqual(result["right"], -0.5)
                            self.assertFalse(result["clipped"])
                finally:
                    browser.close()
        finally:
            server.stop()


if __name__ == "__main__":
    unittest.main()
