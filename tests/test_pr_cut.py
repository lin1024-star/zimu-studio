# -*- coding: utf-8 -*-
"""Premiere Pro 粗剪导出（pr_cut.py + PrCutDialog）的回归测试。"""
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payload"))
import core  # noqa: E402
import pr_cut  # noqa: E402


class RateAndPathUrlTests(unittest.TestCase):
    def test_ntsc_and_integer_fps(self):
        self.assertEqual(pr_cut.rate_from_fps(29.97)[:2], (30, True))
        self.assertEqual(pr_cut.rate_from_fps(23.976)[:2], (24, True))
        self.assertEqual(pr_cut.rate_from_fps(59.94)[:2], (60, True))
        self.assertEqual(pr_cut.rate_from_fps(60.0), (60, False, 60.0))
        self.assertEqual(pr_cut.rate_from_fps(25.0), (25, False, 25.0))
        self.assertEqual(pr_cut.rate_from_fps("bad"), (30, False, 30.0))

    def test_windows_pathurl_encodes_drive_and_chinese(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "测试 切片 & 01.mp4"
            p.write_bytes(b"")
            url = pr_cut.path_to_pathurl(p)
            self.assertTrue(url.startswith("file://localhost/"))
            self.assertNotIn(" ", url)
            self.assertNotIn("&", url)
            if sys.platform == "win32":
                self.assertIn("%3a/", url)


class RoughCutPlanAndXmlTests(unittest.TestCase):
    def setUp(self):
        self.cues = [
            {"id": 1, "start": 2.0, "end": 4.0, "source": "一", "zh": "第一句"},
            {"id": 2, "start": 4.5, "end": 6.0, "source": "二", "zh": "第二句"},
            {"id": 3, "start": 30.0, "end": 33.0, "source": "三", "zh": "跳过这句"},
            {"id": 4, "start": 60.0, "end": 64.0, "source": "四", "zh": "精华片段"},
        ]
        self.media_info = {
            "has_video": True, "width": 1920, "height": 1080,
            "timebase": 30, "ntsc": False, "exact_fps": 30.0,
            "has_audio": True, "sample_rate": 48000, "channels": 2,
            "duration": 100.0,
        }

    def test_merges_adjacent_cues_and_recomputes_aligned_srt_times(self):
        # 勾选 1、2（相隔 0.5s <= 1.0s → 合并为 1 段）和 4（相隔很远 → 第 2 段）
        plan = pr_cut.plan_rough_cut(self.cues, {1, 2, 4}, self.media_info, pad=0.2, merge_gap=1.0)
        segs = plan["segments"]
        self.assertEqual(len(segs), 2)
        # 第 1 段：[1.8s, 6.2s] = 4.4s = 132 帧；第 2 段：[59.8s, 64.2s] = 4.4s = 132 帧
        self.assertEqual(segs[0]["in_frame"], 54)
        self.assertEqual(segs[0]["out_frame"], 186)
        self.assertEqual(segs[0]["seq_start"], 0)
        self.assertEqual(segs[0]["seq_end"], 132)
        self.assertEqual(segs[1]["seq_start"], 132)
        self.assertEqual(segs[1]["seq_end"], 264)

        new_cues = plan["cues"]
        self.assertEqual([c.id for c in new_cues], [1, 2, 3])
        # 第 1 句在段内偏移 +0.2s，第 2 句在段内偏移 +2.7s
        self.assertAlmostEqual(new_cues[0].start, 0.2, places=2)
        self.assertAlmostEqual(new_cues[1].start, 2.7, places=2)
        # 第 3 句（原第 4 句）在第 2 段起点 4.4s + 0.2s = 4.6s
        self.assertAlmostEqual(new_cues[2].start, 4.6, places=2)
        self.assertAlmostEqual(new_cues[2].end, 8.6, places=2)

    def test_empty_keep_ids_raises_user_error(self):
        with self.assertRaises(core.UserError):
            pr_cut.plan_rough_cut(self.cues, set(), self.media_info)

    def test_xml_structure_links_and_single_file_definition(self):
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "直播 & 切片.mp4"
            media.write_bytes(b"fake")
            plan = pr_cut.plan_rough_cut(self.cues, {1, 4}, self.media_info, pad=0.1, merge_gap=1.0)
            xml_text = pr_cut.build_premiere_xml(media, self.media_info, plan)

        self.assertTrue(xml_text.startswith('<?xml version="1.0" encoding="UTF-8"?>'))
        self.assertIn("<!DOCTYPE xmeml>", xml_text)
        # 去掉 DOCTYPE 后用 ElementTree 严格解析
        root = ET.fromstring(xml_text.replace("<!DOCTYPE xmeml>\n", ""))
        self.assertEqual(root.tag, "xmeml")
        self.assertEqual(root.attrib.get("version"), "4")

        vclips = root.findall(".//video/track/clipitem")
        aclips = root.findall(".//audio/track/clipitem")
        self.assertEqual(len(vclips), 2)
        self.assertEqual(len(aclips), 4)  # 2 段 × 2 声道

        # 完整 <file id="file-1">（含 pathurl）只定义一次，其余为引用
        full_files = [f for f in root.findall(".//file") if f.find("pathurl") is not None]
        ref_files = [f for f in root.findall(".//file") if f.find("pathurl") is None]
        self.assertEqual(len(full_files), 1)
        self.assertEqual(len(ref_files), 5)

        # 第一段视频切片包含音画 3 条 link（1 视频 + 2 声道）
        links = vclips[0].findall("link")
        self.assertEqual(len(links), 3)
        self.assertEqual({lk.findtext("linkclipref") for lk in links},
                         {"vclip-1", "aclip-1-1", "aclip-1-2"})

    def test_audio_only_xml_omits_video_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "voice.mp3"
            media.write_bytes(b"fake")
            audio_info = dict(self.media_info, has_video=False, channels=1)
            plan = pr_cut.plan_rough_cut(self.cues, {1}, audio_info)
            xml_text = pr_cut.build_premiere_xml(media, audio_info, plan)
        root = ET.fromstring(xml_text.replace("<!DOCTYPE xmeml>\n", ""))
        self.assertIsNone(root.find(".//media/video"))
        self.assertEqual(len(root.findall(".//audio/track/clipitem")), 1)

    def test_export_writes_xml_and_readable_srt_and_checks_missing_zh(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            media = root / "demo.mp4"
            media.write_bytes(b"fake")
            out_dir = root / "out"
            res = pr_cut.export_premiere_rough_cut(
                media, self.cues, {1, 2, 4}, out_dir, language="ja", srt_mode="zh"
            )
            self.assertTrue(res["xml_path"].is_file())
            self.assertTrue(res["srt_path"].is_file())
            self.assertEqual(res["kept_cues"], 3)
            self.assertEqual(res["segments"], 2)
            # 导出的 SRT 能被字幕工坊核心读取器原样读回
            parsed = core.read_srt(res["srt_path"])
            self.assertEqual([c.source for c in parsed], ["第一句", "第二句", "精华片段"])

            # 若勾选了无中文条目，选中文模式报 UserError，切原文模式成功
            cues_no_zh = [{"id": 1, "start": 1.0, "end": 3.0, "source": "テスト", "zh": ""}]
            with self.assertRaises(core.UserError):
                pr_cut.export_premiere_rough_cut(media, cues_no_zh, {1}, out_dir, srt_mode="zh")
            res_src = pr_cut.export_premiere_rough_cut(media, cues_no_zh, {1}, out_dir, srt_mode="source")
            self.assertIn("テスト", res_src["srt_path"].read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
