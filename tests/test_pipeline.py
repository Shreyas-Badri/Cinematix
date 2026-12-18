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

    def test_run_subprocess_handles_large_stderr_without_deadlock(self):
        res = self.mod._run_subprocess(
            [sys.executable, "-c", "import sys; sys.stderr.write('X' * 20000); sys.stdout.write('OK')"],
            timeout=5.0,
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout, "OK")
        self.assertEqual(len(res.stderr), 20000)

    def test_script_to_segments_reading_pace_and_merging(self):
        script = (
            'Dr. Rao visited the U.S. lab in version 4.0. '
            '“Life never stops.” He watched the busy train station. '
            'Short beat. Another short beat.'
        )
        segs = self.mod.script_to_segments(script, wpm=150.0, min_sec=3.5, log=lambda *_: None)
        self.assertGreaterEqual(len(segs), 2)
        # Abbreviations and decimals should not split mid-sentence
        self.assertIn("Dr. Rao visited the U.S. lab in version 4.0.", segs[0]["text"])
        # Contiguous timestamps and minimum duration respected
        cursor = 0.0
        for seg in segs:
            self.assertEqual(seg["start"], round(cursor, 3))
            self.assertGreaterEqual(seg["duration"], 3.5)
            self.assertEqual(seg["end"], round(seg["start"] + seg["duration"], 3))
            self.assertTrue(seg["words"])
            self.assertEqual(seg["words"][0]["start"], seg["start"])
            self.assertEqual(seg["words"][-1]["end"], seg["end"])
            cursor = seg["end"]

    def test_script_to_segments_splits_long_unpunctuated_text_and_clamps_short_single(self):
        single = self.mod.script_to_segments("A bright sunrise.", wpm=150.0, min_sec=3.5, log=lambda *_: None)
        self.assertEqual(len(single), 1)
        self.assertEqual(single[0]["duration"], 3.5)

        long_line = " ".join(f"word{i}" for i in range(60))
        long_segs = self.mod.script_to_segments(long_line, wpm=150.0, min_sec=3.5, log=lambda *_: None)
        self.assertGreaterEqual(len(long_segs), 3)
        for seg in long_segs:
            self.assertLessEqual(len(seg["words"]), self.mod.MAX_SCRIPT_WORDS_PER_CHUNK)

    def test_run_pipeline_text_only_without_audio_skips_whisper(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            script = tmp_path / "script.txt"
            script.write_text(
                "A sleek train speeds across the viaduct at dawn. "
                "Commuters crowd the bright station concourse.",
                encoding="utf-8",
            )
            out_dir = tmp_path / "out"

            def fake_placeholder(dest, duration, **kwargs):
                dest.write_bytes(b"fake-clip")

            def fake_assemble(audio_path, clips, out, output_dir, cancel_event=None):
                self.assertIsNone(audio_path)
                self.assertTrue(clips)
                out.write_bytes(b"fake-mp4")

            with (
                mock.patch.object(self.mod, "reload_config"),
                mock.patch.object(self.mod.shutil, "which", return_value="/usr/bin/ffmpeg"),
                mock.patch.object(self.mod, "_query_ollama_tags", return_value=(True, ["qwen2.5:14b"], None)),
                mock.patch.object(self.mod, "transcribe_audio") as mock_whisper,
                mock.patch.object(
                    self.mod,
                    "run_director",
                    side_effect=lambda full_script, segs, **kw: [
                        {**s, "queries": ["train viaduct", "station crowd", "railway"], "visual_note": "wide shot", "source": "director"}
                        for s in segs
                    ],
                ),
                mock.patch.object(self.mod, "gather_candidates", return_value=[]),
                mock.patch.object(self.mod, "black_placeholder", side_effect=fake_placeholder),
                mock.patch.object(self.mod, "assemble_video", side_effect=fake_assemble),
            ):
                self.mod.PEXELS_API_KEY = "dummy"
                result = self.mod.run_pipeline(
                    script_path=str(script),
                    use_gpu=True,
                    use_vision=False,
                    output_dir=str(out_dir),
                    wpm=150.0,
                    min_segment_sec=3.5,
                )

            mock_whisper.assert_not_called()
            self.assertEqual(result["mode"], "text_only")
            self.assertTrue((out_dir / "rough_cut.mp4").exists())
            self.assertTrue((out_dir / "timeline.edl").exists())
            self.assertTrue((out_dir / "segments.json").exists())

    def test_run_pipeline_text_only_validation_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty_script = Path(tmp) / "empty.txt"
            empty_script.write_text("   \n\t  ", encoding="utf-8")
            with (
                mock.patch.object(self.mod, "reload_config"),
                mock.patch.object(self.mod.shutil, "which", return_value="/usr/bin/ffmpeg"),
            ):
                self.mod.PEXELS_API_KEY = "dummy"
                with self.assertRaises(self.mod.ConfigurationError):
                    self.mod.run_pipeline(use_vision=False, allow_yake_fallback=True)
                with self.assertRaises(self.mod.ConfigurationError):
                    self.mod.run_pipeline(
                        script_path=str(empty_script),
                        use_vision=False,
                        allow_yake_fallback=True,
                    )
                with self.assertRaises(self.mod.ConfigurationError):
                    self.mod.run_pipeline(
                        script_path=str(empty_script),
                        wpm=0,
                        use_vision=False,
                        allow_yake_fallback=True,
                    )

    def test_assemble_video_silent_with_real_ffmpeg(self):
        if not self.mod.shutil.which("ffmpeg") or not self.mod.shutil.which("ffprobe"):
            self.skipTest("ffmpeg/ffprobe not installed")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            c1 = tmp_path / "c1.mp4"
            c2 = tmp_path / "c2.mp4"
            out = tmp_path / "rough_cut.mp4"
            self.mod.black_placeholder(c1, duration=1.0, width=320, height=180, fps=24)
            self.mod.black_placeholder(c2, duration=1.0, width=320, height=180, fps=24)
            self.mod.assemble_video(None, [c1, c2], out, output_dir=tmp_path)
            self.assertTrue(out.exists())
            dur = self.mod.probe_video_duration(out)
            self.assertGreater(dur, 1.5)
            probe = self.mod._run_subprocess([
                "ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                "-of", "json", str(out),
            ])
            streams = json.loads(probe.stdout).get("streams", [])
            self.assertEqual([s["codec_type"] for s in streams], ["video"])

    def test_cli_argument_resolution_for_text_only_and_audio_modes(self):
        parser = self.mod.build_arg_parser()

        args_script_flag = parser.parse_args(["--script", "story.txt"])
        self.assertEqual(self.mod._resolve_cli_inputs(args_script_flag, parser), (None, "story.txt"))

        args_pos_txt = parser.parse_args(["story.txt"])
        self.assertEqual(self.mod._resolve_cli_inputs(args_pos_txt, parser), (None, "story.txt"))

        args_text_only = parser.parse_args(["--text-only", "--script", "story.txt", "--wpm", "130"])
        self.assertEqual(self.mod._resolve_cli_inputs(args_text_only, parser), (None, "story.txt"))
        self.assertEqual(args_text_only.wpm, 130.0)

        args_audio = parser.parse_args(["vo.wav", "--script", "story.txt"])
        self.assertEqual(self.mod._resolve_cli_inputs(args_audio, parser), ("vo.wav", "story.txt"))

        with mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                self.mod._resolve_cli_inputs(parser.parse_args([]), parser)
            with self.assertRaises(SystemExit):
                self.mod._resolve_cli_inputs(parser.parse_args(["--text-only", "vo.wav"]), parser)
            with self.assertRaises(SystemExit):
                self.mod._resolve_cli_inputs(parser.parse_args(["a.txt", "--script", "b.txt"]), parser)


if __name__ == "__main__":
    unittest.main()
