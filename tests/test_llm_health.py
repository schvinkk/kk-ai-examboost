"""AI 健康状态：真实探测、错误分类、未知状态不得乐观可用。"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import ellm


class ClassifyErrorTests(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(ellm.classify_error(200, {}), "ok")

    def test_auth(self):
        self.assertEqual(ellm.classify_error(401, {}), "auth")
        self.assertEqual(ellm.classify_error(403, {}), "auth")

    def test_rate_limit(self):
        self.assertEqual(ellm.classify_error(402, {}), "rate_limit")
        self.assertEqual(ellm.classify_error(429, {}), "rate_limit")

    def test_timeout(self):
        self.assertEqual(ellm.classify_error(0, "URLError: timed out"), "timeout")

    def test_dns(self):
        self.assertEqual(ellm.classify_error(0, " gaierror: name not known"), "dns")

    def test_model_missing(self):
        self.assertEqual(ellm.classify_error(404, {"error": "model not found"}), "model_missing")

    def test_http_server(self):
        self.assertEqual(ellm.classify_error(503, {}), "http")


class QuickProviderTests(unittest.TestCase):
    def test_unprobed_channels_are_unknown_not_available(self):
        providers = ellm.quick_providers()
        for p in providers:
            self.assertNotEqual(p["available"], True, f"{p['id']} 未探测不能标记可用")
            self.assertIn(p["available"], (False, "unknown"))
            self.assertEqual(p["error_kind"], "unknown")
            self.assertIn("last_checked", p)

    def test_relay_provider_is_unknown(self):
        p = ellm.relay_provider("sk_test")
        self.assertEqual(p["available"], "unknown")
        self.assertEqual(p["error_kind"], "unknown")


class ProbeResultTests(unittest.TestCase):
    def test_probe_success_returns_models(self):
        with mock.patch.object(ellm, "http_json", return_value=(200, {"data": [{"id": "m1"}]}, 0, "ok")):
            ok, models, err, kind, checked = ellm.probe_models("http://x/v1")
        self.assertTrue(ok)
        self.assertEqual(models, ["m1"])
        self.assertEqual(kind, "ok")
        self.assertIsInstance(checked, int)

    def test_probe_failure_is_not_available(self):
        with mock.patch.object(ellm, "http_json",
                               return_value=(0, "gaierror: bad host", 0, "dns")):
            ok, models, err, kind, checked = ellm.probe_models("http://x/v1")
        self.assertFalse(ok)
        self.assertEqual(models, [])
        self.assertEqual(kind, "dns")
        self.assertTrue(err)

    def test_discover_failed_probe_marked_unavailable(self):
        def failing(url, payload=None, headers=None, timeout=None):
            return 0, "Connection refused", 0, "http"
        with mock.patch.object(ellm, "http_json", side_effect=failing):
            providers = ellm.discover(None)
        by_id = {p["id"]: p for p in providers}
        for p in providers:
            self.assertFalse(p["available"], f"{p['id']} 探测失败不能可用")
            self.assertNotEqual(p["error_kind"], "ok")
        self.assertIn("kilo", by_id)
        self.assertFalse(by_id["kilo"]["available"])

    def test_discover_success_marked_available(self):
        def ok(url, payload=None, headers=None, timeout=None):
            if url.endswith("/models"):
                return 200, {"data": [{"id": "k1"}]}, 0, "ok"
            return 200, {}, 0, "ok"
        with mock.patch.object(ellm, "http_json", side_effect=ok):
            providers = ellm.discover(None)
        self.assertTrue(any(p["available"] is True for p in providers))


class PickDefaultTests(unittest.TestCase):
    def test_pick_default_ignores_unknown_and_false(self):
        providers = [
            {"id": "a", "available": "unknown"},
            {"id": "b", "available": False},
            {"id": "c", "available": True},
        ]
        self.assertEqual(ellm.pick_default(providers)["id"], "c")

    def test_pick_default_none_when_nothing_ready(self):
        providers = [{"id": "a", "available": "unknown"}, {"id": "b", "available": False}]
        self.assertIsNone(ellm.pick_default(providers))

    def test_chain_summary_only_counts_ready(self):
        providers = [
            {"label": "A", "available": True},
            {"label": "B", "available": "unknown"},
            {"label": "C", "available": False},
        ]
        self.assertIn("A", ellm.chain_summary(providers))
        self.assertNotIn("B", ellm.chain_summary(providers))
        self.assertNotIn("C", ellm.chain_summary(providers))


class TimeoutConfigTests(unittest.TestCase):
    def test_chat_timeout_is_bounded(self):
        # 重新读取环境变量钳制逻辑：默认值在 10–180s 区间
        self.assertGreaterEqual(ellm.TIMEOUT_CHAT, 10)
        self.assertLessEqual(ellm.TIMEOUT_CHAT, 180)

    def test_env_timeout_clamped(self):
        old = os.environ.get("EB_TIMEOUT_CHAT")
        try:
            os.environ["EB_TIMEOUT_CHAT"] = "999"
            # 直接复用钳制函数
            v = ellm._env_float("EB_TIMEOUT_CHAT", 120, 10, 180)
            self.assertEqual(v, 180)
        finally:
            if old is None:
                os.environ.pop("EB_TIMEOUT_CHAT", None)
            else:
                os.environ["EB_TIMEOUT_CHAT"] = old


if __name__ == "__main__":
    unittest.main()
