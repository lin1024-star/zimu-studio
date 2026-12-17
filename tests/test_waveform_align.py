# -*- coding: utf-8 -*-
"""句团级波形贴边算法单元测试（纯合成波形，不依赖真实音视频）。"""
import sys
import unittest
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payload"))
from core import Cue  # noqa: E402
import waveform_align  # noqa: E402


def _make_active(duration_s, spans):
    n = int(round(duration_s * 100))
    active = np.zeros(n, dtype=bool)
    rms = np.full(n, 0.001, dtype=np.float32)
    for a, b in spans:
        i0 = max(0, int(round(a * 100)))
        i1 = min(n, int(round(b * 100)))
        active[i0:i1] = True
        rms[i0:i1] = 0.05
    return rms, active


class WaveformAlignTests(unittest.TestCase):
    def test_single_cue_trims_leading_and_trailing_silence(self):
        # 真实声音在 1.30 -> 2.60，Whisper 抢跑到 1.00 且拖尾到 3.10
        rms, active = _make_active(5.0, [(1.30, 2.60)])
        cues = [Cue(1, 1.00, 3.10, "テスト")]
        out, st = waveform_align.align_clusters_to_waveform(cues, rms, active)
        self.assertTrue(st["aligned"])
        self.assertEqual(st["moved"], 1)
        self.assertAlmostEqual(out[0].start, 1.28, places=2)  # 含 20ms lead-in
        self.assertAlmostEqual(out[0].end, 2.60, places=2)

    def test_cluster_systematic_early_drift_snaps_internal_silences(self):
        # 复现真实视频 31.6-37.2s 场景：4 句紧挨且整体偏早 270~600ms，真实静音缝在 3.91~4.01 与 4.91~5.23
        rms, active = _make_active(9.0, [(1.64, 3.91), (4.01, 4.91), (5.23, 7.22)])
        cues = [
            Cue(1, 1.34, 2.66, "ずっとやってるわけじゃないんだけどね"),
            Cue(2, 2.66, 3.64, "そのいろんななんかその"),
            Cue(3, 3.64, 4.64, "例えばその"),
            Cue(4, 4.64, 6.62, "じゃあ最初に温めますね"),
        ]
        out, st = waveform_align.align_clusters_to_waveform(cues, rms, active)
        self.assertTrue(st["aligned"])
        # 第 2 句结尾落到真实静音起点 3.91，第 3 句精准落在 4.00->4.91，第 4 句落在 5.22->7.22
        self.assertAlmostEqual(out[0].start, 1.62, places=2)
        self.assertGreater(out[0].end, 2.85)  # 不再早停在 2.66
        self.assertAlmostEqual(out[1].end, 3.91, places=2)
        self.assertAlmostEqual(out[2].start, 4.00, places=2)
        self.assertAlmostEqual(out[2].end, 4.91, places=2)
        self.assertAlmostEqual(out[3].start, 5.22, places=2)
        self.assertAlmostEqual(out[3].end, 7.22, places=2)

    def test_silent_segment_keeps_original_safely(self):
        rms, active = _make_active(4.0, [])
        cues = [Cue(1, 0.5, 1.5, "耳语")]
        out, st = waveform_align.align_clusters_to_waveform(cues, rms, active)
        self.assertEqual((out[0].start, out[0].end), (0.5, 1.5))
        self.assertEqual(st["moved"], 0)

    def test_missing_media_falls_back_without_raising(self):
        cues = [Cue(1, 0.5, 1.5, "x")]
        out, st = waveform_align.align_cues_with_media(cues, Path("nonexistent_file_12345.mp4"))
        self.assertFalse(st["aligned"])
        self.assertEqual((out[0].start, out[0].end), (0.5, 1.5))

    def test_force_retranscribe_re_runs_asr_instead_of_reusing_old_project(self):
        import tempfile
        import threading
        from unittest.mock import patch
        import core

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "clip.mp4"
            media.write_bytes(b"fake-media-bytes")
            proj_path = root / "project.json"
            core.save_project(proj_path, {
                "version": 1,
                "name": "clip",
                "input": str(media),
                "language": "ja",
                "recognition_complete": True,
                "cues": [{"id": 1, "start": 0.0, "end": 5.0, "source": "旧轴", "zh": "旧译文"}],
            })
            called = []

            def fake_transcribe(*args, **kwargs):
                called.append(True)
                return [Cue(1, 0.2, 1.8, "新轴A"), Cue(2, 2.0, 3.6, "新轴B")], "ja"

            cfg = {
                "input": str(media),
                "project_path": str(proj_path),
                "output": str(root / "out"),
                "asr_model": "turbo",
                "language": "ja",
                "device": "cpu",
                "model_dir": str(root / "models"),
                "mode": "transcribe",
                "force_retranscribe": True,
                "tidy_axis": False,
            }
            with patch("core.transcribe", side_effect=fake_transcribe):
                core.run_job(cfg, threading.Event(), lambda *a: None)
            self.assertEqual(len(called), 1)
            updated = core.load_project(proj_path)
            self.assertEqual([c["source"] for c in updated["cues"]], ["新轴A", "新轴B"])
            self.assertEqual(updated["recognition"]["version"], core.RECOGNITION_VERSION)


if __name__ == "__main__":
    unittest.main()
