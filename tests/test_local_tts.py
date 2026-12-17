import importlib.util
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import ppt2video as p
from local_tts_cuda import PredictorGraph, batch_capacity


class LocalAccelerationTests(unittest.TestCase):
    def test_batch_size_uses_available_memory(self):
        self.assertEqual([batch_capacity(gib << 30) for gib in (1, 3, 6, 10, 27)],
                         [1, 2, 4, 8, 16])

    def test_unsupported_sampling_bypasses_graph_and_capture_failure_falls_back_once(self):
        class Predictor:
            config = SimpleNamespace(_attn_implementation="sdpa")
            lm_head = range(15)

            def generate(self, **kwargs):
                return kwargs["top_p"]

        class Inputs:
            is_cuda = True
            shape = (1, 2, 1024)

            def __len__(self):
                return 1

        predictor = Predictor()
        model = SimpleNamespace(model=SimpleNamespace(talker=SimpleNamespace(code_predictor=predictor)))
        options = dict(inputs_embeds=Inputs(), max_new_tokens=15, do_sample=True, top_k=50,
                       temperature=0.9, return_dict_in_generate=True, output_hidden_states=True)
        graph = PredictorGraph(4, Mock())
        with patch.object(graph, "_capture", side_effect=RuntimeError("unsupported")) as capture:
            with graph.accelerate(model):
                self.assertEqual(predictor.generate(top_p=0.8, **options), 0.8)
                capture.assert_not_called()
                self.assertEqual(predictor.generate(top_p=1.0, **options), 1.0)
                self.assertEqual(predictor.generate(top_p=1.0, **options), 1.0)
            capture.assert_called_once()
        self.assertNotIn("generate", vars(predictor))


class LocalBatchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        reference = self.cache / "voice.mp3"
        reference.write_bytes(b"fixture")
        with patch.object(p, "LOCAL_VOICE", reference):
            self.backend = p.LocalVoiceTTS(p.pipeline_args(tts="local"))
        self.slides = [
            p.SlideScript(1, "", segments=[p.Segment("text", "甲"), p.Segment("pause", pause=1)]),
            p.SlideScript(2, "", segments=[p.Segment("text", "乙"), p.Segment("next"), p.Segment("text", "甲")]),
            p.SlideScript(3, "", segments=[p.Segment("text", "丙")]),
        ]

    def test_existing_cache_never_loads_model(self):
        def save(path):
            path.write_bytes(b"cached audio")
            return [p.Word(0, 1, "甲")]

        p.tts_cached(self.backend, "甲", self.cache, False, writer=save)
        with patch.object(self.backend, "_load_model", side_effect=AssertionError):
            result = self.backend.prepare(self.slides[:1], list, self.cache, False)
        self.assertTrue(result["甲"][2])

    @unittest.skipUnless(all(importlib.util.find_spec(lib) for lib in ("soundfile", "numpy", "torch")),
                         "local voice libraries required")
    def test_cross_page_order_oom_retry_offsets_dedup_and_resume(self):
        import numpy as np
        import soundfile as sf
        import torch

        calls = []
        chunks = {"甲": ["a", "b", "c"], "乙": ["d", "e"], "丙": ["f"]}

        def generate(text, **kwargs):
            calls.append("".join(text))
            if len(text) > 2:
                raise torch.cuda.OutOfMemoryError("fixture")
            return [np.full(100, (ord(c) - 96) / 10) for c in text], 1000

        backend = self.backend
        backend.model = SimpleNamespace(generate_voice_clone=generate)
        backend.prompt = None
        backend.batch_size = 4
        backend.graph = PredictorGraph(4, Mock())
        with patch.object(backend, "_chunks", side_effect=chunks.__getitem__), patch("torch.cuda.empty_cache"):
            ready = backend.prepare(self.slides, list, self.cache, False)
            self.assertEqual(calls, ["abcd", "ab", "cd", "ef"])
            for text, expected in chunks.items():
                path, words, cached = ready[text]
                self.assertFalse(cached)
                self.assertEqual([w.text for w in words], expected)
                self.assertEqual(words[0].start, 0)
                self.assertEqual(words[-1].end, len(expected) / 10)
                audio, sr = sf.read(path)
                self.assertEqual(sr, 1000)
                np.testing.assert_allclose(audio[::100], [(ord(c) - 96) / 10 for c in expected], atol=0.0001)
            calls.clear()
            ready["乙"][0].unlink()
            resumed = backend.prepare(self.slides, list, self.cache, False)
            self.assertEqual(calls, ["de"])
            self.assertTrue(resumed["甲"][2])
            self.assertFalse(resumed["乙"][2])
            calls.clear()
            backend.prepare(self.slides, list, self.cache, True)
            self.assertEqual(calls, ["ab", "cd", "ef"])


if __name__ == "__main__":
    unittest.main()
