# -*- coding: utf-8 -*-
"""打轴规范引擎与自定义规则管理的回归测试。"""
import sys
from dataclasses import asdict
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payload"))
import core  # noqa: E402
import timing_rules  # noqa: E402


class SingleSpeakerRuleTests(unittest.TestCase):
    def setUp(self):
        self.rule = timing_rules.get_rule(timing_rules.load_store(Path(tempfile.gettempdir()) / "_nonexist_tr"),
                                          "builtin_single")

    def test_extend_300ms_and_min_500ms(self):
        cues = [
            {"id": 1, "start": 1.0, "end": 1.1, "source": "短", "zh": "短"},    # 1.1+0.3=1.4 < 1.5 -> 补到 1.5
            {"id": 2, "start": 5.0, "end": 6.0, "source": "长", "zh": "长"},    # 6.0+0.3=6.3
        ]
        out, st = timing_rules.apply_timing_rule(cues, self.rule)
        self.assertAlmostEqual(out[0].start, 1.0, places=3)
        self.assertAlmostEqual(out[0].end, 1.5, places=3)
        self.assertAlmostEqual(out[1].end, 6.3, places=3)
        self.assertEqual(st["extended"], 2)
        self.assertEqual(st["min_padded"], 1)

    def test_closes_flash_gap_under_300ms_and_trims_overlap(self):
        cues = [
            # 1.0->2.0 延后到 2.3，距下一句 2.55 仅 250ms < 300ms -> 延至 2.55 消闪轴
            {"id": 1, "start": 1.0, "end": 2.0, "source": "a", "zh": "第一句"},
            # 2.55->3.5 延后到 3.8 > 下一句 3.6 -> 切齐到 3.6 避免叠轴
            {"id": 2, "start": 2.55, "end": 3.5, "source": "b", "zh": "第二句"},
            {"id": 3, "start": 3.6, "end": 4.2, "source": "c", "zh": "第三句"},
        ]
        out, st = timing_rules.apply_timing_rule(cues, self.rule)
        self.assertAlmostEqual(out[0].end, 2.55, places=3)
        self.assertAlmostEqual(out[1].end, 3.6, places=3)
        self.assertAlmostEqual(out[2].end, 4.5, places=3)
        self.assertEqual(st["gaps_closed"], 1)
        self.assertEqual(st["overlaps_trimmed"], 1)


class MultiSpeakerRuleTests(unittest.TestCase):
    def setUp(self):
        self.rule = timing_rules.get_rule(timing_rules.load_store(Path(tempfile.gettempdir()) / "_nonexist_tr"),
                                          "builtin_multi")

    def test_same_start_puts_longer_duration_then_longer_text_first(self):
        # 规则：同开始时间，时间较长的放屏幕底部（ASS 中先出现）；结束一致则文字较长的放底部
        cues = [
            {"id": 1, "start": 2.0, "end": 3.0, "source": "s", "zh": "短句"},
            {"id": 2, "start": 2.0, "end": 4.5, "source": "l", "zh": "时长最长的轴"},
            {"id": 3, "start": 2.0, "end": 4.5, "source": "xl", "zh": "时长同样最长但文字更长的一句"},
        ]
        out, st = timing_rules.apply_timing_rule(cues, self.rule)
        self.assertEqual([c.zh for c in out], [
            "时长同样最长但文字更长的一句",
            "时长最长的轴",
            "短句",
        ])
        self.assertGreater(st["reordered"], 0)

    def test_unifies_nearby_overlapping_end_times(self):
        # 两条重叠轴结束时间分别为 4.1+0.3=4.4 和 4.3+0.3=4.6（差 200ms <= 300ms）-> 统一到 4.6
        cues = [
            {"id": 1, "start": 1.0, "end": 4.1, "source": "a", "zh": "甲"},
            {"id": 2, "start": 2.0, "end": 4.3, "source": "b", "zh": "乙"},
        ]
        out, st = timing_rules.apply_timing_rule(cues, self.rule)
        self.assertAlmostEqual(out[0].end, 4.6, places=3)
        self.assertAlmostEqual(out[1].end, 4.6, places=3)
        self.assertEqual(st["ends_unified"], 1)

    def test_none_rule_keeps_original(self):
        none_rule = timing_rules.get_rule(timing_rules.load_store(Path(tempfile.gettempdir()) / "_nonexist_tr"), "none")
        cues = [{"id": 1, "start": 1.0, "end": 1.2, "source": "x", "zh": "y"}]
        out, st = timing_rules.apply_timing_rule(cues, none_rule)
        self.assertAlmostEqual(out[0].end, 1.2, places=3)
        self.assertEqual(sum(st.values()), 0)


class RuleStorePersistenceTests(unittest.TestCase):
    def test_save_reload_custom_rules_and_corrupt_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = timing_rules.load_store(root)
            self.assertEqual(store["active_id"], "builtin_single")
            custom = timing_rules.normalize_rule({
                "name": "我的直播快轴",
                "mode": "single",
                "end_extend_ms": 200,
                "min_duration_ms": 400,
                "close_gap_ms": 250,
                "avoid_overlap_ms": 250,
            })
            store["rules"].append(custom)
            store["active_id"] = custom["id"]
            timing_rules.save_store(store, root)

            reloaded = timing_rules.load_store(root)
            self.assertEqual(reloaded["active_id"], custom["id"])
            active = timing_rules.get_rule(reloaded)
            self.assertEqual(active["name"], "我的直播快轴")
            self.assertEqual(active["end_extend_ms"], 200)

            # 损坏文件不崩溃，回退内置默认
            timing_rules.rules_path(root).write_text("{broken json", encoding="utf-8")
            fallback = timing_rules.load_store(root)
            self.assertEqual(fallback["active_id"], "builtin_single")

    def test_export_files_with_timing_rule_asdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj_path = root / "demo.json"
            project = {
                "version": 1,
                "media": str(root / "demo.mp4"),
                "output_dir": str(root / "out"),
                "duration": 10.0,
                "language": "ja",
                "cues": [
                    {"id": 1, "start": 1.0, "end": 1.3, "source": "こんにちは", "zh": "你好"},
                    {"id": 2, "start": 2.0, "end": 2.4, "source": "ありがとう", "zh": "谢谢"},
                ],
            }
            core.save_project(proj_path, project)
            rule = timing_rules.get_rule(timing_rules.load_store(root), "builtin_single")
            adjusted, st = timing_rules.apply_timing_rule(project["cues"], rule, duration=project["duration"])
            export_project = dict(project, cues=[asdict(c) for c in adjusted])
            files = core.export_files(proj_path, export_project, True, None, "Default", include={"zh_ass"})
            self.assertEqual(len(files), 1)
            self.assertTrue(files[0].name.endswith(".ass"))
            self.assertTrue(files[0].exists())
            self.assertEqual(st["extended"], 2)


if __name__ == "__main__":
    unittest.main()
