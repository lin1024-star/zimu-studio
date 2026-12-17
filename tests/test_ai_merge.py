# -*- coding: utf-8 -*-
"""单元测试：手动合句与 AI 语义合句校验、执行及中文自检引用迁移。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payload"))
import core


def _make_cues(specs):
    return [core.Cue(i, s, e, src, zh) for i, (s, e, src, zh) in enumerate(specs, 1)]


class TestAiMerge(unittest.TestCase):
    def test_validate_ai_merge_groups_filters_invalid_and_keeps_valid(self):
        cues = _make_cues([
            (0.0, 1.0, "そのいろんな", "那个各种"),
            (1.05, 1.8, "なんかその", "就是那个"),      # 可合: gap=0.05, dur=1.8, len=10
            (2.5, 3.5, "次に行きます", "接下来去"),      # gap=0.70 > 0.35，不可与2合
            (3.55, 6.2, "かなり長い文でとても一回では言い切れないような説明です", "长句"),  # len超28，不可与3合
            (6.3, 6.9, "じゃあ", "那么"),
            (6.95, 7.8, "流しますね", "冲一下哦"),       # 可合: gap=0.05, dur=1.5
            (7.85, 8.3, "みたいな", "之类的"),          # 3条连合 dur=2.0, len=12 合法；若单独与6冲突则留先来的
        ])
        raw = [
            [1, 2],           # 合法
            [2, 3],           # 与[1,2]重叠且gap过大 -> 过滤
            [3, 4],           # 字数与时长超标 -> 过滤
            [5, 7],           # 不连续 -> 过滤
            [5, 6, 7],        # 合法3连合
            [1, 2, 3, 4],     # 超过3条 -> 过滤
            ["bad", 2],       # 非法类型 -> 过滤
        ]
        got = core.validate_ai_merge_groups(cues, raw, language="ja")
        self.assertEqual(got, [[1, 2], [5, 6, 7]])

    def test_apply_merge_groups_ja_and_en_and_manual_non_strict(self):
        # 日语无缝拼接；manual strict=False 即使间隔>0.35s与超长也能合
        ja_proj = {
            "language": "ja",
            "cues": [
                {"id": 1, "start": 10.0, "end": 11.2, "source": "ずっとやってるわけじゃないんだけどね", "zh": "也不是一直做啦"},
                {"id": 2, "start": 12.2, "end": 13.0, "source": "そのいろんななんかその", "zh": "就是各种"},
                {"id": 3, "start": 13.5, "end": 14.5, "source": "次", "zh": "下一句"},
            ],
        }
        updated, info = core.apply_merge_groups(ja_proj, [[1, 2]], strict=False)
        self.assertIsNotNone(updated)
        self.assertEqual(info["before_count"], 3)
        self.assertEqual(info["after_count"], 2)
        self.assertEqual(updated["cues"][0]["source"], "ずっとやってるわけじゃないんだけどねそのいろんななんかその")
        self.assertEqual(updated["cues"][0]["start"], 10.0)
        self.assertEqual(updated["cues"][0]["end"], 13.0)
        self.assertEqual(updated["cues"][0]["zh"], "")
        self.assertEqual(updated["cues"][1]["id"], 2)
        self.assertEqual(updated["cues"][1]["zh"], "下一句")
        self.assertEqual(len(updated["axis_raw"]), 3)

        # 英文用空格拼接
        en_proj = {
            "language": "en",
            "cues": [
                {"id": 1, "start": 0.0, "end": 1.0, "source": "hello", "zh": "你好"},
                {"id": 2, "start": 1.1, "end": 2.0, "source": "world", "zh": "世界"},
            ],
        }
        en_upd, _ = core.apply_merge_groups(en_proj, [[1, 2]], strict=True)
        self.assertEqual(en_upd["cues"][0]["source"], "hello world")

    def test_apply_merge_groups_shifts_chinese_check_and_preserves_existing_raw(self):
        existing_raw = [{"id": 1, "start": 0.0, "end": 1.0, "source": "orig", "zh": ""}]
        proj = {
            "language": "ja",
            "axis_raw": existing_raw,
            "cues": [
                {"id": 1, "start": 0.0, "end": 1.0, "source": "えっと", "zh": "呃"},
                {"id": 2, "start": 1.1, "end": 2.0, "source": "なんだろう", "zh": "怎么说呢"},
                {"id": 3, "start": 2.1, "end": 3.0, "source": "保留句A", "zh": "A"},
                {"id": 4, "start": 3.1, "end": 3.5, "source": "あの", "zh": "那个"},
                {"id": 5, "start": 3.6, "end": 4.2, "source": "ね", "zh": "呢"},
                {"id": 6, "start": 5.0, "end": 6.0, "source": "保留句B", "zh": "B"},
            ],
            "chinese_check": {
                "at": "2026-12-06",
                "items": [
                    {"id": 2, "reason": "被合并应删"},
                    {"id": 3, "reason": "应顺移为2"},
                    {"id": 4, "reason": "被合并应删"},
                    {"id": 6, "reason": "应顺移为4"},
                ],
            },
        }
        updated, _ = core.apply_merge_groups(proj, [[1, 2], [4, 5]], strict=True)
        self.assertEqual(updated["axis_raw"], existing_raw)
        kept = updated["chinese_check"]["items"]
        self.assertEqual([(it["id"], it["reason"]) for it in kept], [(2, "应顺移为2"), (4, "应顺移为4")])

    def test_suggest_ai_merge_groups_batches_and_filters_hallucination(self):
        cues = _make_cues([
            (i * 1.0, i * 1.0 + 0.8, f"句{i}", "") for i in range(65)
        ])

        calls = []

        class FakeClient:
            def json_chat(self, system, user, max_tokens=1500):
                calls.append(user)
                if len(calls) == 1:
                    return {"merges": [[1, 2], [999, 1000], [10, 12]]}
                return {"merges": [[61, 62]]}

        groups = core.suggest_ai_merge_groups(cues, FakeClient(), language="ja", batch_size=60)
        self.assertEqual(len(calls), 2)
        self.assertEqual(groups, [[1, 2], [61, 62]])

    def test_apply_merge_groups_invalid_returns_none(self):
        proj = {"language": "ja", "cues": [{"id": 1, "start": 0.0, "end": 1.0, "source": "a", "zh": ""}]}
        updated, info = core.apply_merge_groups(proj, [[1, 2]], strict=False)
        self.assertIsNone(updated)
        self.assertIn("error", info)


if __name__ == "__main__":
    unittest.main()
