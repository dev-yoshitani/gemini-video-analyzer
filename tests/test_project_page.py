"""The project page in site/ quotes the app. These tests fail when the page and the app drift apart."""
import html
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "site"


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def words(markup):
    """The text of a piece of the page, one line for each <p> or <br>."""
    text = re.sub(r"<br>|</p>", "\n", markup)
    return [line.strip() for line in html.unescape(re.sub(r"<[^>]+>", "", text)).split("\n") if line.strip()]


class ProjectPageTests(unittest.TestCase):
    def setUp(self):
        self.page = read("site/index.html")
        self.samples = {name: json.loads(read(f"site/sample/{name}.json")) for name in ("ja", "en")}

    def test_consent_dialog_is_the_one_the_app_shows(self):
        app = read("desktop_app.py")
        limits = re.search(r'"max_candidates": (\d+), "max_audio_minutes": (\d+)', app)
        app = app.replace("{job.settings['max_candidates']}", limits.group(1))
        app = app.replace("{job.settings['max_audio_minutes']}", limits.group(2))
        dialog = self.page.split('<div class="dialog"', 1)[1].split('<p class="answers">', 1)[0]
        title, japanese, english = re.split(r'<div class="(?:ja|en)">', dialog)
        for line in words(title.split(">", 1)[1].replace('</span><span class="en">', "<br>")):
            self.assertTrue(f'"{line}"' in app, line)
        for part in (japanese, english):
            for line in words(part)[1:]:  # The first line names the sample file.
                self.assertTrue(line in app, line)

    def test_scene_selection_numbers_match_the_app(self):
        call = read("gemini_hybrid_analyzer.py").split("scenes, video_metadata = extract_scenes(", 1)[1].split("_limit_candidates", 1)[0]
        rate = float(re.search(r"scan_fps=([\d.]+)", call).group(1))
        limit = float(re.search(r"scene_threshold=([\d.]+)", call).group(1))
        for claim in (f"1秒に{rate:g}回", f"変化が{limit:g}を超え", f"the change passes {limit:g}"):
            self.assertTrue(claim in self.page, claim)
        for sample in self.samples.values():
            self.assertEqual(sample["limit"], limit)
            self.assertEqual(sample["samples"], sample["length"] * rate)
            self.assertEqual(len(sample["scores"]), sample["samples"])
            claim = f"{sample['samples']}回見比べて、{len(sample['picks'])}枚だけ選ぶ"
            self.assertTrue(claim in self.page, claim)

    def test_download_buttons_name_the_released_files(self):
        self.assertIn('f"Gemini-Video-Analyzer-Windows-{language}.zip"', read("tools/package_release.py"))
        for language in ("Japanese", "English"):
            name = f"releases/latest/download/Gemini-Video-Analyzer-Windows-{language}.zip"
            self.assertTrue(name in self.page, name)
        self.assertTrue("requirements-app.txt" in self.page)
        self.assertTrue((ROOT / "requirements-app.txt").is_file())

    def test_every_local_file_is_there(self):
        used = set(re.findall(r'(?:src|href)="(?!https?:|#)([^"]+)"', self.page))
        used |= {name for name in re.findall(r"url\(([^)'\"]+)\)", read("site/style.css")) if not name.startswith("data:")}
        for name, sample in self.samples.items():
            used |= {f"sample/{name}-{start:03}.webp" for start in sample["slides"]}
            used |= {f"sample/sheet-{name}.webp"}
        self.assertGreater(len(used), 30)
        self.assertEqual([path for path in sorted(used) if not (SITE / path).is_file()], [])

    def test_page_asks_nothing_of_other_sites(self):
        for tag in re.findall(r"<(?:script|link|img|iframe)\b[^>]*>", self.page):
            if 'rel="canonical"' not in tag:
                self.assertNotRegex(tag, r"https?://")
        self.assertNotRegex(read("site/style.css") + read("site/app.js"), r"https?://(?!www\.w3\.org/)")


if __name__ == "__main__":
    unittest.main()
