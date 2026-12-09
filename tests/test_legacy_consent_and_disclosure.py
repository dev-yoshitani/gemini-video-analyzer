"""Tests for legacy CLI upload consent and derived-text upload disclosure."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import audio_transcriber
import desktop_app
import gemini_hybrid_analyzer


REPO_ROOT = Path(__file__).resolve().parents[1]


class LegacyCliConsentTests(unittest.TestCase):
    def test_audio_file_declined_skips_gemini_and_preserves_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "sample.wav"
            audio.write_bytes(b"RIFF" + b"\x00" * 64)
            with (
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
                mock.patch.object(sys, "argv", ["audio_transcriber.py", str(audio)]),
                mock.patch("builtins.input", return_value="n"),
                mock.patch.object(audio_transcriber, "transcribe_with_gemini") as transcribe,
                mock.patch.object(audio_transcriber, "generate_title_from_text") as gen_title,
            ):
                with self.assertRaises(SystemExit) as ctx:
                    audio_transcriber.main()
            self.assertEqual(ctx.exception.code, 0)
            transcribe.assert_not_called()
            gen_title.assert_not_called()
            self.assertTrue(audio.is_file())

    def test_audio_file_eof_defaults_to_decline(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "sample.wav"
            audio.write_bytes(b"RIFF" + b"\x00" * 64)
            with (
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
                mock.patch.object(sys, "argv", ["audio_transcriber.py", str(audio)]),
                mock.patch("builtins.input", side_effect=EOFError),
                mock.patch.object(audio_transcriber, "transcribe_with_gemini") as transcribe,
            ):
                with self.assertRaises(SystemExit) as ctx:
                    audio_transcriber.main()
            self.assertEqual(ctx.exception.code, 0)
            transcribe.assert_not_called()

    def test_recording_mode_saves_audio_before_declining_upload(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved_paths: list[str] = []

            class FakeRecorder:
                def start_recording(self):
                    pass

                def stop_recording(self):
                    pass

                def save_wav(self, path):
                    Path(path).write_bytes(b"RIFF" + b"\x00" * 64)
                    saved_paths.append(path)
                    return True

                def cleanup(self):
                    pass

            with (
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
                mock.patch.object(audio_transcriber, "OUTPUT_DIR", tmp),
                mock.patch.object(audio_transcriber, "AudioRecorder", FakeRecorder),
                mock.patch.object(sys, "argv", ["audio_transcriber.py"]),
                # 1st Enter: start, 2nd Enter: stop, 3rd input: decline Gemini upload
                mock.patch("builtins.input", side_effect=["", "", "n"]),
                mock.patch.object(audio_transcriber, "transcribe_with_gemini") as transcribe,
            ):
                with self.assertRaises(SystemExit) as ctx:
                    audio_transcriber.main()
            self.assertEqual(ctx.exception.code, 0)
            transcribe.assert_not_called()
            self.assertEqual(len(saved_paths), 1)
            self.assertTrue(Path(saved_paths[0]).is_file())

    def test_video_mode_declined_skips_extractor(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "sample.mp4"
            video.write_bytes(b"\x00" * 64)
            with (
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
                mock.patch.object(sys, "argv", ["audio_transcriber.py", "--video", str(video)]),
                mock.patch("builtins.input", return_value="n"),
                mock.patch("key_slide_extractor.KeySlideExtractor") as extractor_cls,
            ):
                with self.assertRaises(SystemExit) as ctx:
                    audio_transcriber.main()
            self.assertEqual(ctx.exception.code, 0)
            extractor_cls.assert_not_called()

    def test_yes_flag_bypasses_confirmation_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "sample.wav"
            audio.write_bytes(b"RIFF" + b"\x00" * 64)
            with (
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
                mock.patch.object(audio_transcriber, "OUTPUT_DIR", tmp),
                mock.patch.object(sys, "argv", ["audio_transcriber.py", str(audio), "--yes"]),
                mock.patch("builtins.input", side_effect=AssertionError("prompt should not be called")),
                mock.patch.object(audio_transcriber, "transcribe_with_gemini", return_value=("テスト本文", "テスト本文")) as transcribe,
                mock.patch.object(audio_transcriber, "generate_title_from_text", return_value="テスト"),
                mock.patch.object(audio_transcriber, "create_markdown"),
                mock.patch.object(audio_transcriber, "create_pdf"),
            ):
                audio_transcriber.main()
            transcribe.assert_called_once()

    def test_dry_run_skips_upload_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "sample.mp4"
            video.write_bytes(b"\x00" * 64)
            fake_instance = mock.Mock()
            fake_instance.run.return_value = {"success": True}
            with (
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}),
                mock.patch.object(sys, "argv", ["audio_transcriber.py", "--video", str(video), "--dry-run"]),
                mock.patch("builtins.input", side_effect=AssertionError("dry-run should not prompt")),
                mock.patch("key_slide_extractor.KeySlideExtractor", return_value=fake_instance),
            ):
                audio_transcriber.main()
            fake_instance.run.assert_called_once()


class UploadDisclosureTests(unittest.TestCase):
    def test_docs_and_ui_disclose_derived_text_uploads(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        usage = (REPO_ROOT / "USAGE.md").read_text(encoding="utf-8")
        desktop_src = Path(desktop_app.__file__).read_text(encoding="utf-8")
        hybrid_src = Path(gemini_hybrid_analyzer.__file__).read_text(encoding="utf-8")

        for text, name in (
            (readme, "README.md"),
            (usage, "USAGE.md"),
            (desktop_src, "desktop_app.py"),
            (hybrid_src, "gemini_hybrid_analyzer.py"),
        ):
            self.assertIn("5,000", text, f"{name} should disclose 5,000-char title transcript excerpt")

        self.assertNotIn("three-second audio test", readme)
        self.assertNotIn("pass the audio test", readme)
        self.assertIn("unittest", readme)


if __name__ == "__main__":
    unittest.main()
