"""实时字幕三项改进的回归测试：
1. 翻译致命错（401/402/空密钥）停重试、写日志、不被状态栏 0.2s 刷新盖掉
2. 半句与整句原文相同时复用译文，不重复调 API，且保留整句结果供导出
3. 过滤纯标点与日语单假名口癖残片，不误伤单汉字、2 字以上假名和英文短词
"""
import os
import queue
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "payload"))
from live.pipeline import (DEFAULTS, SentenceAssembler, Translator,  # noqa: E402
                           is_fatal_translate_error, is_noise_fragment)


class NoiseFragmentTests(unittest.TestCase):
    def test_filters_punct_and_single_kana(self):
        for sample in ("", "  ", "...", "。", "ポ", "よ", "ん", "だ", "よ。", "ん、"):
            self.assertTrue(is_noise_fragment(sample, "ja"), repr(sample))

    def test_keeps_meaningful_short_words(self):
        for sample in ("草", "神", "はい", "そう", "やば", "いいえ", "こんにちは"):
            self.assertFalse(is_noise_fragment(sample, "ja"), repr(sample))
        for sample in ("No", "OK", "I", "Yes"):
            self.assertFalse(is_noise_fragment(sample, "en"), repr(sample))
        self.assertTrue(is_noise_fragment("...", "en"))

    def test_assembler_drops_single_kana_and_keeps_real_words(self):
        got = []
        asm = SentenceAssembler(dict(DEFAULTS), got.append)
        asm.feed([(0.0, 0.3, "ポ")])
        asm.flush()
        asm.feed([(1.0, 1.4, "はい")])
        asm.flush()
        self.assertEqual([x["ja"] for x in got], ["はい"])
        self.assertEqual(asm.filtered, 1)


class TranslatorDedupAndFatalTests(unittest.TestCase):
    def _make_fake_client(self, calls, error=None):
        class FakeClient:
            def __init__(self, key, model):
                if not key or not key.strip():
                    raise RuntimeError("请填写有效的 DeepSeek API 密钥（不要包含空格或换行）。")
                self.key = key
                self.model = model

            def translate(self, cues, language, context, glossary):
                calls.append([c.source for c in cues])
                if error is not None:
                    raise error
                return {c.id: f"ZH:{c.source}" for c in cues}

        return FakeClient

    def test_reuses_identical_partial_translation_without_second_api_call(self):
        calls, results = [], []
        done = threading.Event()

        def on_result(item):
            results.append(item)
            if len(results) == 2:
                done.set()

        fake_cls = self._make_fake_client(calls)
        with patch("core.DeepSeekClient", fake_cls):
            tr = Translator("sk-test", "deepseek-flash", lambda: "", on_result, batch_wait=0.01)
            tr.start()
            tr.submit({"id": 7, "partial": True, "start": 0.0, "end": 1.0, "ja": "俺踏み絵俺踏み絵"})
            # 等半句翻完再发同原文整句
            deadline = time.time() + 2.0
            while len(results) < 1 and time.time() < deadline:
                time.sleep(0.01)
            tr.submit({"id": 7, "partial": False, "start": 0.0, "end": 1.0, "ja": "俺踏み絵俺踏み絵"})
            self.assertTrue(done.wait(2.0))
            tr.stop()
            tr.join(timeout=2.0)

        self.assertEqual(calls, [["俺踏み絵俺踏み絵"]])
        self.assertEqual(len(results), 2)
        self.assertTrue(results[0]["partial"])
        self.assertFalse(results[1]["partial"])
        self.assertEqual(results[1]["zh"], "ZH:俺踏み絵俺踏み絵")
        self.assertEqual(tr.stats["reused"], 1)

    def test_same_batch_drops_stale_partial_when_final_arrives(self):
        calls, results = [], []
        done = threading.Event()

        def on_result(item):
            results.append(item)
            done.set()

        fake_cls = self._make_fake_client(calls)
        with patch("core.DeepSeekClient", fake_cls):
            tr = Translator("sk-test", "deepseek-flash", lambda: "", on_result, batch_wait=0.05)
            tr.submit({"id": 9, "partial": True, "start": 0.0, "end": 1.0, "ja": "今日はいい天気"})
            tr.submit({"id": 9, "partial": False, "start": 0.0, "end": 2.0, "ja": "今日はいい天気ですね"})
            tr.start()
            self.assertTrue(done.wait(2.0))
            tr.stop()
            tr.join(timeout=2.0)

        self.assertEqual(calls, [["今日はいい天気ですね"]])
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["partial"])

    def test_fatal_401_stops_retrying_and_rejects_future_submits(self):
        calls, errors = [], []
        err = RuntimeError("DeepSeek HTTP 401：API 密钥无效，请检查 DeepSeek 设置。")
        self.assertTrue(is_fatal_translate_error(err))
        fake_cls = self._make_fake_client(calls, error=err)
        with patch("core.DeepSeekClient", fake_cls):
            tr = Translator("sk-bad", "deepseek-flash", lambda: "", lambda r: None,
                            on_error=errors.append, batch_wait=0.01)
            tr.submit({"id": 1, "partial": False, "start": 0.0, "end": 1.0, "ja": "テストです"})
            tr.start()
            tr.join(timeout=2.0)
            self.assertFalse(tr.is_alive())
            tr.submit({"id": 2, "partial": False, "start": 1.0, "end": 2.0, "ja": "次の文です"})

        self.assertEqual(len(calls), 1)
        self.assertEqual(len(errors), 1)
        self.assertIsNotNone(tr.fatal_error)
        self.assertEqual(tr.stats["dropped"], 2)

    def test_empty_key_reports_fatal_without_crashing_silently(self):
        errors = []
        fake_cls = self._make_fake_client([])
        with patch("core.DeepSeekClient", fake_cls):
            tr = Translator("", "deepseek-flash", lambda: "", lambda r: None,
                            on_error=errors.append, batch_wait=0.01)
            tr.start()
            tr.join(timeout=2.0)

        self.assertEqual(len(errors), 1)
        self.assertIsNotNone(tr.fatal_error)


class LiveAppErrorVisibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # live.app 模块导入时会设 SUBTITLE_STUDIO_ROOT，包一层避免污染其他测试读到本机用户目录
        with patch.dict(os.environ, {}, clear=False):
            from live import app as mod
            cls.live_app = mod

    def _dummy_app(self):
        app = self.live_app.LiveApp.__new__(self.live_app.LiveApp)
        app.out = queue.Queue()
        app._warn_until = 0.0
        app._last_tr_err = (0.0, "")
        app._capture_error_reported = False
        app._notice_scheduled = True
        app.started_at = time.time() - 10
        app.paused = False
        app.capture = None
        app.transcriber = None
        app.translator = None
        app.latencies = []
        app.parts = []
        app.ja_lengths = []
        app.zh_lengths = []
        app.seen_ids = set()
        app.history = []
        app.verbose = False
        app.capture_wall = time.time() - 10
        app.overlay = MagicMock()
        app.overlay.root = MagicMock()
        return app

    def test_fatal_error_persists_in_status_and_placeholder_and_logs(self):
        app = self._dummy_app()
        logged = []
        with patch.object(self.live_app, "log", side_effect=logged.append):
            app._on_translate_error(RuntimeError("DeepSeek HTTP 401：API 密钥无效，请检查 DeepSeek 设置。"))
            app._pump()
            # 再次轮询也不能把报错刷回「运行中」
            app._pump()

        self.assertEqual(len(logged), 1)
        self.assertIn("翻译已暂停", logged[0])
        self.assertEqual(app._warn_until, float("inf"))
        app.overlay.show_placeholder.assert_called_once()
        status_calls = [c.args[0] for c in app.overlay.set_status.call_args_list]
        self.assertEqual(len(status_calls), 1)
        self.assertIn("翻译已暂停", status_calls[0])

    def test_transient_warn_survives_pump_until_expiry_or_new_subtitle(self):
        app = self._dummy_app()
        logged = []
        with patch.object(self.live_app, "log", side_effect=logged.append):
            app._on_translate_error(RuntimeError("连接 DeepSeek 失败或超时。"))
            app._on_translate_error(RuntimeError("连接 DeepSeek 失败或超时。"))
            app._pump()
            app._pump()
        # 30 秒内相同错误只记 1 条日志，且多次轮询都不被「运行中」盖掉
        self.assertEqual(len(logged), 1)
        status_calls = [c.args[0] for c in app.overlay.set_status.call_args_list]
        self.assertTrue(status_calls)
        self.assertTrue(all("翻译出错" in s for s in status_calls))

        # 新字幕到达后清掉告警锁定，状态栏恢复「运行中」
        with patch.object(self.live_app, "log"):
            app.out.put(("subtitle", {"id": 1, "partial": False, "end": 1.0,
                                      "ja": "こんにちは", "zh": "你好"}))
            app._pump()
        self.assertEqual(app._warn_until, 0.0)
        self.assertIn("运行中", app.overlay.set_status.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
