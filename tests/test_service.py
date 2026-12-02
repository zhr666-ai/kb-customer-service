# ============================================================
# 自测：python -m unittest discover -s tests -v
# 只使用标准库；临时复制知识库，不改动示例数据文件
# ============================================================
from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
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

from knowledge_base import KnowledgeBase, KnowledgeBaseError, KnowledgeItem  # noqa: E402
from service import CustomerService  # noqa: E402


class ServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.kb_path = Path(self.tmp.name) / "faq.json"
        self.orders_path = PACKAGE_DIR / "data" / "orders.json"
        self.ticket_path = Path(self.tmp.name) / "tickets.jsonl"
        shutil.copyfile(PACKAGE_DIR / "data" / "faq.json", self.kb_path)
        self.service = CustomerService(
            kb_path=self.kb_path,
            orders_path=self.orders_path,
            ticket_path=self.ticket_path,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_exact_question_matches(self) -> None:
        response = self.service.chat("如何申请退货？")
        self.assertTrue(response.matched)
        self.assertEqual(response.source, "knowledge")
        self.assertEqual(response.item_id, "ret_001")
        self.assertIn("我的订单", response.answer)

    def test_alias_matches(self) -> None:
        response = self.service.chat("查快递")
        self.assertTrue(response.matched)
        self.assertEqual(response.category, "物流配送")

    def test_handoff_category(self) -> None:
        response = self.service.chat("转人工")
        self.assertTrue(response.matched)
        self.assertTrue(response.needs_human)

    def test_fallback_for_unrelated_question(self) -> None:
        response = self.service.chat("今天天气怎么样")
        self.assertFalse(response.matched)
        self.assertEqual(response.source, "fallback")
        self.assertTrue(response.needs_human)
        self.assertIn("知识库", response.answer)
        self.assertTrue(response.suggestions)

    def test_small_talk(self) -> None:
        response = self.service.chat("你好")
        self.assertEqual(response.source, "small_talk")
        self.assertFalse(response.matched)

    def test_empty_query_falls_back(self) -> None:
        response = self.service.chat("   ")
        self.assertEqual(response.source, "empty")
        self.assertTrue(response.needs_human)

    def test_add_delete_and_persist(self) -> None:
        item = self.service.add_knowledge({
            "question": "如何注销账号？",
            "answer": "请在设置页面提交注销申请。",
            "aliases": ["注销账号"],
            "category": "账户服务",
        })
        self.service.delete_knowledge(item.id)
        self.assertFalse(self.service.kb.get(item.id))

        fresh = CustomerService(kb_path=self.kb_path)
        self.assertIsNone(fresh.kb.get(item.id))

        self.service.add_knowledge({
            "question": "如何注销账号？",
            "answer": "请在设置页面提交注销申请。",
            "aliases": ["注销账号"],
            "category": "账户服务",
        })
        fresh = CustomerService(kb_path=self.kb_path)
        response = fresh.chat("注销账号")
        self.assertTrue(response.matched)
        self.assertEqual(response.category, "账户服务")

    def test_invalid_item_rejected(self) -> None:
        with self.assertRaises(KnowledgeBaseError):
            KnowledgeItem.from_dict({"question": "", "answer": "有内容"})

    def test_context_is_used_for_short_followup(self) -> None:
        self.service.chat("如何申请退货？")
        response = self.service.chat("那运费谁出")
        self.assertIn("如何申请退货", response.retrieval_query)
        self.assertTrue(response.matched)

    def test_api_chat_endpoint(self) -> None:
        from api import create_server

        server = create_server("127.0.0.1", 0, CustomerService(kb_path=self.kb_path))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request(
                "POST", "/api/chat",
                body=json.dumps({"query": "查快递"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            data = json.loads(response.read().decode("utf-8"))
            self.assertEqual(response.status, 200)
            self.assertTrue(data["matched"])
            self.assertEqual(data["category"], "物流配送")

            conn.request("GET", "/api/health")
            health_response = conn.getresponse()
            health = json.loads(health_response.read().decode("utf-8"))
            self.assertEqual(health["status"], "ok")
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
