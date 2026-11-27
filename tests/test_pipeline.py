import importlib.util
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PIPELINE_PATH = PROJECT_ROOT / "pipeline_v4.0.py"


def load_pipeline():
    spec = importlib.util.spec_from_file_location("cinematix_pipeline_test", str(PIPELINE_PATH))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PipelineUnitTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_pipeline()

    def test_merge_short_segments(self):
        segs = [
            {"text": "Hello", "start": 0.0, "end": 1.2, "duration": 1.2, "words": [{"word": "Hello", "start": 0.0, "end": 1.2}]},
            {"text": "world", "start": 1.2, "end": 2.6, "duration": 1.4, "words": [{"word": "world", "start": 1.2, "end": 2.6}]},
            {"text": "today.", "start": 2.6, "end": 4.0, "duration": 1.4, "words": [{"word": "today.", "start": 2.6, "end": 4.0}]},
            {"text": "Next full sentence.", "start": 4.0, "end": 8.2, "duration": 4.2, "words": [{"word": "Next", "start": 4.0, "end": 4.5}]},
        ]
        merged = self.mod.merge_short_segments(segs, min_sec=3.5, log=lambda *_: None)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["text"], "Hello world today.")
        self.assertEqual(merged[0]["duration"], 4.0)
        self.assertEqual(len(merged[0]["words"]), 3)

    def test_resolve_batch_items_prevents_renumber_overwrite(self):
        batch = [{"index": 20}, {"index": 21}]
        llm_output = [
            {"index": 0, "queries": ["train station", "railway", "train"], "visual_note": "shot 20"},
            {"index": 1, "queries": ["ticket counter", "queue", "people"], "visual_note": "shot 21"},
        ]
        resolved = self.mod._resolve_batch_items(batch, llm_output)
        self.assertIn(20, resolved)
        self.assertIn(21, resolved)
        self.assertNotIn(0, resolved)
        self.assertEqual(resolved[20]["visual_note"], "shot 20")

    def test_director_split_uses_word_timestamps(self):
        words = [
            {"word": "First", "start": 0.0, "end": 1.0},
            {"word": "scene", "start": 1.0, "end": 2.0},
            {"word": "then", "start": 2.1, "end": 3.0},
            {"word": "second", "start": 3.0, "end": 4.5},
            {"word": "scene.", "start": 4.5, "end": 6.5},
        ]
        segs = [{"text": "First scene then second scene.", "start": 0.0, "end": 6.5, "duration": 6.5, "words": words}]
        dir_data = [{
            "index": 0,
            "split_after_word": 1,
            "queries_part1": ["alpha", "beta", "gamma"],
            "visual_note_part1": "first shot",
            "queries_part2": ["delta", "epsilon", "zeta"],
            "visual_note_part2": "second shot",
        }]
        out = self.mod._apply_director_data(segs, dir_data)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["duration"], 2.0)
        self.assertEqual(out[1]["duration"], 4.4)
        self.assertEqual(out[0]["source"], "director_split_1")
        self.assertEqual(out[1]["source"], "director_split_2")

    def test_director_fails_without_yake_flag_when_ollama_unreachable(self):
        segs = [{"text": "Sample narration", "start": 0.0, "end": 4.0, "duration": 4.0, "words": []}]
        with mock.patch.object(self.mod, "_query_ollama_tags", return_value=(False, [], "connection refused")):
            with self.assertRaises(self.mod.DirectorError):
                self.mod.run_director("Sample script", segs, allow_yake_fallback=False, log=lambda *_: None)

    def test_score_clip_raises_on_non_numeric_response_instead_of_fake_five(self):
        with tempfile.TemporaryDirectory() as tmp:
            fp = Path(tmp) / "f.jpg"
            fp.write_bytes(b"fakejpeg")
            fake_resp = mock.Mock(status_code=200)
            fake_resp.json.return_value = {"response": "cannot tell"}
            with mock.patch.object(self.mod.requests, "post", return_value=fake_resp):
                with self.assertRaises(self.mod.VisionScoringError):
                    self.mod.score_clip([fp], "text", "note")

    def test_search_pexels_raises_on_401_auth_error(self):
        self.mod.PEXELS_API_KEY = "bad-key"
        fake_resp = mock.Mock(status_code=401, text="Unauthorized")
        with mock.patch.object(self.mod.requests, "get", return_value=fake_resp):
            with self.assertRaises(self.mod.StockSearchError):
                self.mod.search_pexels("railway station")

    def test_export_edl_sanitizes_newlines_and_marks_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            edl_path = Path(tmp) / "timeline.edl"
            segs = [{
                "text": "Line one\nline two",
                "visual_note": "Wide shot\nwith newline",
                "duration": 4.0,
                "clip_path": "clip_0000.mp4",
                "source": "director",
                "is_placeholder": True,
            }]
            self.mod.export_edl(segs, edl_path, fps=24)
            content = edl_path.read_text(encoding="utf-8")
            self.assertIn("FROM CLIP NAME: clip_0000.mp4", content)
            self.assertIn("[director,placeholder] Wide shot with newline", content)

    def test_missing_script_path_raises_configuration_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = Path(tmp) / "vo.wav"
            audio.write_bytes(b"RIFF")
            with mock.patch.object(self.mod, "reload_config"):
                self.mod.PEXELS_API_KEY = "dummy"
                with mock.patch.object(self.mod.shutil, "which", return_value="/usr/bin/ffmpeg"):
                    with self.assertRaises(self.mod.ConfigurationError):
                        self.mod.run_pipeline(
                            audio_path=str(audio),
                            script_path=str(Path(tmp) / "does_not_exist.txt"),
                            use_vision=False,
                            allow_yake_fallback=True,
                        )

    def test_cancel_event_stops_pipeline_cleanly(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(self.mod.PipelineCancelledError):
            self.mod._check_cancelled(cancel)


if __name__ == "__main__":
    unittest.main()
