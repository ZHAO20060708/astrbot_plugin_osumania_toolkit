"""Check what a user sees, including the last row and warnings below it."""
import unittest
from pathlib import Path

from jinja2 import Template
from playwright.sync_api import sync_playwright


TEMPLATES = Path(__file__).resolve().parents[1] / "render" / "templates"


class CardLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        browser_api = sync_playwright().start()
        cls.addClassCleanup(browser_api.stop)
        browser = browser_api.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
        cls.addClassCleanup(browser.close)
        cls.page = browser.new_page(viewport={"width": 475, "height": 500}, offline=True)

    def render(self, template_name, **values):
        template = Template((TEMPLATES / template_name).read_text(encoding="utf-8"))
        self.page.set_content(template.render(**values))

    def assert_visible_above_footer(self, selector):
        bounds = self.page.locator(selector).evaluate("""node => {
            const box = node.getBoundingClientRect();
            const footer = document.querySelector(".footer-note").getBoundingClientRect();
            let limit = footer.top;
            for (let parent = node.parentElement; parent; parent = parent.parentElement) {
                if (getComputedStyle(parent).overflowY !== "visible")
                    limit = Math.min(limit, parent.getBoundingClientRect().bottom);
            }
            return [box.height, box.bottom, limit, node.scrollWidth - node.clientWidth];
        }""")
        height, bottom, limit, clipped = bounds
        self.assertGreater(height, 0, selector)
        self.assertLessEqual(bottom, limit + 0.5, selector)
        self.assertLessEqual(clipped, 1, selector)

    def test_conversion_last_judgement_and_wrapped_warning(self):
        for count, warning in (
            (6, ""),
            (6, "回放头与重算 ACC 相差至少 2 个百分点，请核对谱面版本。"),
            (8, "请核对谱面版本和判定规则。" * 4),
            (12, "请核对谱面版本和判定规则。" * 4),
        ):
            with self.subTest(rows=count, warning=bool(warning)):
                rows = [{"name": f"Judge {i}", "count": i} for i in range(count)]
                self.render(
                    "cvtscore.html",
                    card_height=380 + 20 * count,
                    status_text="Conversion Complete",
                    source_display="osu",
                    target_display="osu",
                    target=dict(
                        show_grade=True, show_lamp=True, grade="B", lamp="PERF",
                        accuracy="88.33%", combo="160 (0X)", use_bar_chart=count <= 8,
                        judgement_bars=rows, judgements=rows, warnings_text=warning,
                    ),
                )
                if warning:
                    self.assert_visible_above_footer(".warning")
                selector = ".judge-bar-item" if count <= 8 else ".judge-chip"
                self.assertEqual(self.page.locator(selector).count(), count)
                self.assert_visible_above_footer(selector + ":last-child")

    def test_msd_last_skill_and_goal(self):
        for keys, count in ((4, 7), (7, 6)):
            with self.subTest(keys=keys):
                self.render(
                    "ett.html",
                    card_height=520 if keys == 4 else 500,
                    status_text="Test",
                    ett_meta_lines=["LN%: 12.25%", "Rate: x1.25", f"Keys: {keys}K", "Goal: 98% → 96.5%"],
                    overall_value="12.11",
                    skillsets=[dict(label=f"Skill {i}", value_text="6.01", width="20%") for i in range(count)],
                )
                self.assert_visible_above_footer(".meta-line:last-child")
                self.assert_visible_above_footer(".skill-item:last-child")
