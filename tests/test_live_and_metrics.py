# ============================================================
# 实时人工会话、满意度评价、知识盲区与缓存策略测试
# 运行：python -m unittest tests.test_live_and_metrics -v
# ============================================================
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1]

# 指标文件重定向到临时目录，避免测试污染 data/gaps.jsonl 与 data/feedback.jsonl
import os as _metrics_os
import tempfile as _metrics_tmp
_metrics_os.environ.setdefault(
    "KB_METRICS_DIR", _metrics_tmp.mkdtemp(prefix="kb-metrics-")
)

sys.path.insert(0, str(PACKAGE_DIR))

from api import create_server  # noqa: E402
from livechat import (  # noqa: E402
    STATUS_ACTIVE, STATUS_CLOSED, STATUS_WAITING, LiveChatError, LiveChatStore,
)
from metrics import MetricsStore, normalize_question  # noqa: E402
from service import CustomerService  # noqa: E402


class LiveChatStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.log_path = Path(self.tmp.name) / "live_log.jsonl"
        self.store = LiveChatStore(self.log_path)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_start_returns_waiting_session(self) -> None:
        data = self.store.start("s1", "v1", "转人工")
        self.assertEqual(data["status"], STATUS_WAITING)
        self.assertEqual(len(data["messages"]), 1)
        self.assertEqual(data["messages"][0]["role"], "system")

    def test_start_is_idempotent_while_open(self) -> None:
        first = self.store.start("s1", "v1")
        second = self.store.start("s1", "v1")
        self.assertEqual(first["session_id"], second["session_id"])
        self.assertEqual(len(second["messages"]), 1)

    def test_claim_then_reply(self) -> None:
        self.store.start("s1", "v1")
        claimed = self.store.claim("s1", "小美")
        self.assertEqual(claimed["status"], STATUS_ACTIVE)
        self.assertEqual(claimed["agent"], "小美")
        data = self.store.agent_message("s1", "您好，请问订单号是多少", "小美")
        self.assertEqual(data["messages"][-1]["text"], "您好，请问订单号是多少")

    def test_reply_requires_active_status(self) -> None:
        self.store.start("s1", "v1")
        with self.assertRaises(LiveChatError):
            self.store.agent_message("s1", "提前回复", "小美")

    def test_second_agent_cannot_steal_session(self) -> None:
        self.store.start("s1", "v1")
        self.store.claim("s1", "小美")
        with self.assertRaises(LiveChatError):
            self.store.claim("s1", "小刚")
        with self.assertRaises(LiveChatError):
            self.store.agent_message("s1", "抢答", "小刚")

    def test_visitor_message_masks_pii(self) -> None:
        self.store.start("s1", "v1")
        data = self.store.visitor_message("s1", "我的手机号是 13812345678")
        text = data["messages"][-1]["text"]
        self.assertNotIn("13812345678", text)
        self.assertIn("*", text)

    def test_close_then_message_rejected(self) -> None:
        self.store.start("s1", "v1")
        self.store.claim("s1", "小美")
        closed = self.store.close("s1", "已解决")
        self.assertEqual(closed["status"], STATUS_CLOSED)
        with self.assertRaises(LiveChatError):
            self.store.visitor_message("s1", "还在吗")
        with self.assertRaises(LiveChatError):
            self.store.agent_message("s1", "结束语", "小美")

    def test_close_writes_log(self) -> None:
        self.store.start("s1", "v1")
        self.store.claim("s1", "小美")
        self.store.agent_message("s1", "再见")
        self.store.close("s1")
        lines = self.log_path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["session_id"], "s1")
        self.assertTrue(record["messages"])

    def test_poll_returns_only_increment(self) -> None:
        self.store.start("s1", "v1")
        base = self.store.poll_visitor("s1", 0, 0)
        cursor = base["version"]
        self.store.claim("s1", "小美")
        self.store.agent_message("s1", "在的", "小美")
        delta = self.store.poll_visitor("s1", cursor, 0)
        self.assertTrue(delta["messages"])
        self.assertTrue(all(m["seq"] > cursor for m in delta["messages"]))
        self.assertEqual(delta["messages"][-1]["text"], "在的")

    def test_poll_timeout_returns_empty(self) -> None:
        self.store.start("s1", "v1")
        cursor = self.store.poll_visitor("s1", 0, 0)["version"]
        started = time.time()
        data = self.store.poll_visitor("s1", cursor, 0.2)
        elapsed = time.time() - started
        self.assertEqual(data["messages"], [])
        self.assertGreaterEqual(elapsed, 0.15)

    def test_poll_wakes_up_on_new_message(self) -> None:
        self.store.start("s1", "v1")
        cursor = self.store.poll_visitor("s1", 0, 0)["version"]

        def push() -> None:
            time.sleep(0.1)
            self.store.claim("s1", "小美")
            self.store.agent_message("s1", "马上为您处理", "小美")

        thread = threading.Thread(target=push)
        thread.start()
        data = self.store.poll_visitor("s1", cursor, 3)
        thread.join(timeout=2)
        self.assertTrue(data["messages"])
        self.assertEqual(data["messages"][-1]["text"], "马上为您处理")

    def test_unknown_session_raises(self) -> None:
        with self.assertRaises(LiveChatError):
            self.store.visitor_message("nope", "你好")
        with self.assertRaises(LiveChatError):
            self.store.poll_visitor("nope", 0, 0)

    def test_empty_text_rejected(self) -> None:
        self.store.start("s1", "v1")
        with self.assertRaises(LiveChatError):
            self.store.visitor_message("s1", "   ")

    def test_stats_counts_by_status(self) -> None:
        self.store.start("a")
        self.store.start("b")
        self.store.claim("a", "小美")
        self.store.close("b")
        stats = self.store.stats()
        self.assertEqual(stats["waiting"], 0)
        self.assertEqual(stats["active"], 1)
        self.assertEqual(stats["closed"], 1)
        self.assertEqual(stats["total"], 2)

    def test_restart_after_close_creates_new_session(self) -> None:
        self.store.start("s1", "v1")
        self.store.close("s1")
        again = self.store.start("s1", "v1", "再次咨询")
        self.assertEqual(again["status"], STATUS_WAITING)
        self.assertLessEqual(len(again["messages"]), 1)


class MetricsStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.store = MetricsStore(base / "gaps.jsonl", base / "feedback.jsonl")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_normalize_question_strips_punctuation(self) -> None:
        self.assertEqual(normalize_question("怎么 退货？"), "怎么退货")
        self.assertEqual(normalize_question("怎么退货"), "怎么退货")

    def test_gap_aggregation_merges_same_question(self) -> None:
        self.store.record_gap("怎么退货？")
        self.store.record_gap("怎么退货")
        self.store.record_gap("运费多少")
        gaps = self.store.gaps(10)
        self.assertEqual(len(gaps), 2)
        self.assertEqual(gaps[0]["count"], 2)

    def test_gap_persisted_and_reloaded(self) -> None:
        self.store.record_gap("有没有货到付款")
        reloaded = MetricsStore(self.store.gap_path, self.store.feedback_path)
        self.assertEqual(reloaded.gaps(5)[0]["query"], "有没有货到付款")

    def test_empty_gap_ignored(self) -> None:
        self.store.record_gap("   ")
        self.assertEqual(self.store.gaps(5), [])

    def test_feedback_validation(self) -> None:
        with self.assertRaises(ValueError):
            self.store.add_feedback({"rating": "maybe"})
        record = self.store.add_feedback({"rating": "up", "session_id": "s1"})
        self.assertTrue(record["id"].startswith("F"))

    def test_snapshot_metrics(self) -> None:
        self.store.record_chat("knowledge", True)
        self.store.record_chat("fallback", False, needs_human=True)
        self.store.record_chat("handoff", True, needs_human=True, handoff=True)
        self.store.add_feedback({"rating": "up"})
        self.store.add_feedback({"rating": "down"})
        snap = self.store.snapshot()
        self.assertEqual(snap["queries"], 3)
        self.assertEqual(snap["matched"], 2)
        self.assertAlmostEqual(snap["hit_rate"], 0.6667, places=3)
        self.assertEqual(snap["handoff"], 1)
        self.assertEqual(snap["csat"]["rate"], 0.5)
        self.assertEqual(snap["sources"]["fallback"], 1)


class LiveApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        shutil.copyfile(PACKAGE_DIR / "data" / "faq.json", base / "faq.json")
        self.service = CustomerService(
            kb_path=base / "faq.json",
            config_path=base / "config.json",
            ticket_path=base / "tickets.jsonl",
            metrics=MetricsStore(base / "gaps.jsonl", base / "feedback.jsonl"),
        )
        self.live = LiveChatStore(base / "live_log.jsonl")
        self.server = create_server(
            "127.0.0.1", 0, self.service,
            admin_password="test-admin-pass", live=self.live,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.token = self._login()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _request(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        base_headers = {"Content-Type": "application/json"} if body is not None else {}
        if headers:
            base_headers.update(headers)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        conn.request(method, path, body=payload, headers=base_headers)
        response = conn.getresponse()
        raw = response.read()
        status = response.status
        response_headers = dict(response.getheaders())
        conn.close()
        data = None
        if raw:
            try:
                data = json.loads(raw.decode("utf-8"))
            except ValueError:
                data = raw.decode("utf-8", "replace")
        return status, data, response_headers

    def _login(self) -> str:
        status, data, _ = self._request("POST", "/api/admin/login", {"password": "test-admin-pass"})
        self.assertEqual(status, 200)
        return data["token"]

    def _auth(self) -> dict:
        return {"X-Admin-Token": self.token}

    def test_full_live_flow(self) -> None:
        status, data, _ = self._request(
            "POST", "/api/live/start",
            {"session_id": "s1", "visitor_id": "v1", "reason": "订单问题"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(data["status"], STATUS_WAITING)

        status, sessions, _ = self._request("GET", "/api/live/sessions", headers=self._auth())
        self.assertEqual(status, 200)
        self.assertEqual(sessions["stats"]["waiting"], 1)
        self.assertEqual(sessions["items"][0]["session_id"], "s1")

        status, claimed, _ = self._request(
            "POST", "/api/live/claim", {"session_id": "s1", "agent": "小美"}, headers=self._auth()
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed["status"], STATUS_ACTIVE)

        status, _, _ = self._request(
            "POST", "/api/live/reply",
            {"session_id": "s1", "text": "您好，我帮您查一下", "agent": "小美"},
            headers=self._auth(),
        )
        self.assertEqual(status, 200)

        status, polled, _ = self._request("GET", "/api/live/poll?session_id=s1&visitor_id=v1&timeout=0")
        self.assertEqual(status, 200)
        texts = [m["text"] for m in polled["messages"]]
        self.assertIn("您好，我帮您查一下", texts)

        status, _, _ = self._request(
            "POST", "/api/live/message",
            {"session_id": "s1", "visitor_id": "v1", "text": "订单号 A1001"},
        )
        self.assertEqual(status, 200)

        status, feed, _ = self._request(
            "GET", "/api/live/feed?session_id=s1&since=0&timeout=0", headers=self._auth()
        )
        self.assertEqual(status, 200)
        self.assertIn("订单号 A1001", [m["text"] for m in feed["messages"]])

        status, closed, _ = self._request(
            "POST", "/api/live/close", {"session_id": "s1", "reason": "已解决"}, headers=self._auth()
        )
        self.assertEqual(status, 200)
        self.assertEqual(closed["status"], STATUS_CLOSED)

    def test_admin_endpoints_require_token(self) -> None:
        self._request("POST", "/api/live/start", {"session_id": "s1"})
        for method, path, body in (
            ("GET", "/api/live/sessions", None),
            ("GET", "/api/live/feed?session_id=s1", None),
            ("POST", "/api/live/claim", {"session_id": "s1"}),
            ("POST", "/api/live/reply", {"session_id": "s1", "text": "x"}),
            ("POST", "/api/live/close", {"session_id": "s1"}),
            ("GET", "/api/analytics", None),
            ("GET", "/api/gaps", None),
        ):
            status, _, _ = self._request(method, path, body)
            self.assertEqual(status, 401, f"{method} {path}")

    def test_visitor_ownership_enforced(self) -> None:
        self._request("POST", "/api/live/start", {"session_id": "s1", "visitor_id": "v1"})
        status, _, _ = self._request("GET", "/api/live/poll?session_id=s1&visitor_id=other&timeout=0")
        self.assertEqual(status, 403)
        status, _, _ = self._request(
            "POST", "/api/live/message", {"session_id": "s1", "visitor_id": "other", "text": "hi"}
        )
        self.assertEqual(status, 403)

    def test_start_requires_session_id(self) -> None:
        status, data, _ = self._request("POST", "/api/live/start", {"visitor_id": "v1"})
        self.assertEqual(status, 400)
        self.assertIn("session_id", data["error"])

    def test_feedback_and_analytics(self) -> None:
        status, record, _ = self._request(
            "POST", "/api/feedback",
            {"rating": "up", "session_id": "s1", "message_id": "m1", "source": "knowledge"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(record["rating"], "up")

        status, _, _ = self._request("POST", "/api/feedback", {"rating": "bad"})
        self.assertEqual(status, 400)

        self.service.chat("怎么退货", "s1")
        status, snap, _ = self._request("GET", "/api/analytics", headers=self._auth())
        self.assertEqual(status, 200)
        self.assertGreaterEqual(snap["queries"], 1)
        self.assertEqual(snap["csat"]["up"], 1)
        self.assertIn("live", snap)
        self.assertIn("knowledge", snap)

    def test_fallback_records_gap(self) -> None:
        response = self.service.chat("量子纠缠对奶茶配方有什么影响", "gap-1")
        self.assertEqual(response.source, "fallback")
        gaps = self.service.metrics.gaps(10)
        self.assertTrue(any("量子纠缠" in item["query"] for item in gaps))
        status, data, _ = self._request("GET", "/api/gaps", headers=self._auth())
        self.assertEqual(status, 200)
        self.assertTrue(data["items"])

    def test_static_etag_returns_304(self) -> None:
        status, _, headers = self._request("GET", "/css/base.css")
        self.assertEqual(status, 200)
        etag = headers.get("ETag")
        self.assertTrue(etag)
        status, _, _ = self._request("GET", "/css/base.css", headers={"If-None-Match": etag})
        self.assertEqual(status, 304)


if __name__ == "__main__":
    unittest.main()
