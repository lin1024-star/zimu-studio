# -*- coding: utf-8 -*-
"""单元测试：DeepSeek / Google Gemini 双服务商支持、多密钥存储、费用估算与实时字幕共用配置。"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

PAYLOAD = Path(__file__).resolve().parents[1] / "payload"
sys.path.insert(0, str(PAYLOAD))

import app as app_module  # noqa: E402
import core  # noqa: E402
import friendly_errors as fe  # noqa: E402
import winsecret  # noqa: E402
from live import pipeline as live_pipeline  # noqa: E402


class MultiKeyStorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_root = winsecret.DATA_ROOT
        winsecret.DATA_ROOT = Path(self.tmp.name)

    def tearDown(self):
        winsecret.DATA_ROOT = self.old_root
        self.tmp.cleanup()

    def test_pack_and_roundtrip_multi_provider_keys(self):
        with patch("winsecret.protect", side_effect=lambda b: b"enc:" + b), \
             patch("winsecret.unprotect", side_effect=lambda b: b[4:]):
            # 仅 deepseek 时保持纯字符串，兼容旧版单密钥习惯
            self.assertEqual(winsecret.pack_keys({"deepseek": "sk-1"}), "sk-1")
            packed = winsecret.pack_keys({"deepseek": "sk-1", "gemini": "AIzaTestKey1234567890"})
            winsecret.save_key(packed)
            self.assertEqual(winsecret.load_keys(), {"deepseek": "sk-1", "gemini": "AIzaTestKey1234567890"})
            self.assertEqual(winsecret.load_key("deepseek"), "sk-1")
            self.assertEqual(winsecret.load_key("gemini"), "AIzaTestKey1234567890")
            self.assertEqual(live_pipeline.load_key(Path(self.tmp.name), provider="gemini"), "AIzaTestKey1234567890")

    def test_persist_api_key_removes_only_current_provider_when_other_exists(self):
        class FakeVar:
            def __init__(self, v):
                self.v = v

            def get(self):
                return self.v

        class FakeApp:
            persist_api_key = app_module.Application.persist_api_key

            def __init__(self):
                self._active_provider = "gemini"
                self.provider_keys = {"deepseek": "sk-keep", "gemini": "AIzaDropMe123456"}
                self.remember_var = FakeVar(False)
                self.api_key_var = FakeVar("AIzaDropMe123456")

        saved, forgot = [], []
        with patch("winsecret.save_key", lambda v: saved.append(v)), \
             patch("winsecret.forget_key", lambda: forgot.append(1)):
            ok = FakeApp().persist_api_key()
        self.assertTrue(ok)
        self.assertEqual(forgot, [])
        self.assertEqual(saved, ["sk-keep"])


class GeminiClientAndCostTests(unittest.TestCase):
    def test_gemini_client_endpoint_body_markdown_json_and_spend(self):
        seen_bodies = []

        def fake_transport(body):
            seen_bodies.append(body)
            return {
                "choices": [{"finish_reason": "stop", "message": {
                    "content": '```json\n{"translations":[{"id":1,"text":"你好"}]}\n```'
                }}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
            }

        c25 = core.DeepSeekClient("AIzaTest123", "gemini-2.5-flash", transport=fake_transport)
        self.assertEqual(c25.provider, "gemini")
        self.assertEqual(c25.api_url, core.GEMINI_API_URL)
        got = c25.translate([core.Cue(1, 0.0, 1.0, "こんにちは")], "ja", [], "")
        self.assertEqual(got, {1: "你好"})
        self.assertNotIn("thinking", seen_bodies[0])
        self.assertEqual(seen_bodies[0]["reasoning_effort"], "none")
        spent = c25.spent()
        # (1000 * 0.30 + 500 * 2.50) / 1e6 = 0.00155 USD -> * 7.2 = 0.01116 CNY
        self.assertAlmostEqual(spent["usd"], 0.00155, places=6)
        self.assertAlmostEqual(spent["cny"], 0.00155 * core.USD_TO_CNY, places=6)

        c3 = core.DeepSeekClient("AIzaTest123", "gemini-4-hydrogen", transport=fake_transport, provider="gemini")
        c3.json_chat("sys", "usr")
        self.assertEqual(seen_bodies[-1]["reasoning_effort"], "low")
        self.assertGreaterEqual(seen_bodies[-1]["max_tokens"], 2048)
        self.assertNotIn("thinking", seen_bodies[-1])

    def test_extract_http_error_detail_handles_gemini_array_and_redacts_key(self):
        import io
        import urllib.error
        body = json.dumps([{"error": {"message": "Invalid argument for AIzaSySecretKey1234567890"}}]).encode("utf-8")
        err = urllib.error.HTTPError(core.GEMINI_API_URL, 400, "Bad Request", {}, io.BytesIO(body))
        detail = core._extract_http_error_detail(err)
        self.assertIn("Invalid argument", detail)
        self.assertNotIn("AIzaSySecretKey", detail)
        self.assertIn("已隐去", detail)

    def test_estimate_and_cost_message_for_gemini(self):
        cues = [core.Cue(1, 0.0, 1.5, "おはようございます", "")]
        est = core.estimate_cost(cues, "gemini-2.5-flash", provider="gemini")
        self.assertEqual(est["provider"], "gemini")
        self.assertGreater(est["usd_cost"], 0.0)
        msg = core.cost_message(est, "gemini-2.5-flash")
        self.assertIn("Google Gemini", msg)
        self.assertIn("¥", msg)
        self.assertIn("$", msg)

    def test_format_cny_and_redact_aiza_key(self):
        self.assertEqual(core.format_cny(0.00234), "¥0.0023")
        self.assertEqual(core.format_cny(0.156), "¥0.16")
        redacted = fe.redact("HTTP 401 bad key AIzaSyAbCdEfGhIjKlMnOpQrStUvWxYz")
        self.assertNotIn("AIzaSyAbCdEf", redacted)
        self.assertIn("已隐去", redacted)


class LiveSharedProviderTests(unittest.TestCase):
    def test_load_provider_config_and_translator_cost_tracking(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old_root = winsecret.DATA_ROOT
            winsecret.DATA_ROOT = root
            try:
                (root / "settings.json").write_text(json.dumps({
                    "provider": "gemini",
                    "model": "gemini-2.5-flash-lite",
                    "provider_models": {"deepseek": "deepseek-flash", "gemini": "gemini-2.5-flash-lite"},
                }, ensure_ascii=False), encoding="utf-8")
                with patch("winsecret.protect", side_effect=lambda b: b"enc:" + b), \
                     patch("winsecret.unprotect", side_effect=lambda b: b[4:]):
                    winsecret.save_key(winsecret.pack_keys({
                        "deepseek": "sk-ds-123",
                        "gemini": "AIzaLiveSharedKey99999",
                    }))
                    with patch.dict(os.environ, {"GEMINI_API_KEY": "", "DEEPSEEK_API_KEY": ""}, clear=False):
                        prov, model, key = live_pipeline.load_provider_config(root)
                self.assertEqual((prov, model, key), ("gemini", "gemini-2.5-flash-lite", "AIzaLiveSharedKey99999"))
            finally:
                winsecret.DATA_ROOT = old_root

    def test_live_translator_tracks_cost_with_gemini_provider(self):
        seen_init = []
        results = []
        done = threading.Event()

        class FakeClient:
            def __init__(self, key, model, provider=None):
                seen_init.append((key, model, provider))
                self.input_tokens = 0
                self.output_tokens = 0

            def translate(self, cues, language, context, glossary):
                self.input_tokens += 2000
                self.output_tokens += 1000
                return {c.id: f"译:{c.source}" for c in cues}

        def on_res(item):
            results.append(item)
            done.set()

        with patch("core.DeepSeekClient", FakeClient):
            tr = live_pipeline.Translator("AIzaLive123", "gemini-2.5-flash", lambda: "", on_res,
                                          batch_wait=0.01, provider="gemini")
            tr.start()
            tr.submit({"id": 1, "partial": False, "start": 0.0, "end": 1.0, "ja": "テストです"})
            self.assertTrue(done.wait(2.0))
            tr.stop()
            tr.join(timeout=2.0)

        self.assertEqual(seen_init, [("AIzaLive123", "gemini-2.5-flash", "gemini")])
        self.assertEqual(tr.stats["input_tokens"], 2000)
        self.assertEqual(tr.stats["output_tokens"], 1000)
        self.assertGreater(tr.stats["cost_cny"], 0.0)


if __name__ == "__main__":
    unittest.main()
