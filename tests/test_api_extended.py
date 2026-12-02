# ============================================================
# 扩展接口与前端静态资源测试
# 运行：python -m unittest discover -s tests -v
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

from api import create_server  # noqa: E402
from service import CustomerService  # noqa: E402


class ApiExtendedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.kb_path = self.tmp_path / "faq.json"
        self.config_path = self.tmp_path / "config.json"
        shutil.copyfile(PACKAGE_DIR / "data" / "faq.json", self.kb_path)
        self.ticket_path = self.tmp_path / "tickets.jsonl"
        self.service = CustomerService(
            kb_path=self.kb_path,
            config_path=self.config_path,
            ticket_path=self.ticket_path,
        )
        self.admin_password = "test-admin-pass"
        self.server = create_server("127.0.0.1", 0, self.service, admin_password=self.admin_password)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _conn(self) -> HTTPConnection:
        return HTTPConnection("127.0.0.1", self.port, timeout=5)

    def _request(self, method, path, body=None, extra_headers=None):
        conn = self._conn()
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if extra_headers:
            headers.update(extra_headers)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        status = response.status
        ctype = response.getheader("Content-Type", "")
        conn.close()
        return status, ctype, raw

    def _admin_headers(self):
        status, _ctype, raw = self._request("POST", "/api/admin/login", {"password": self.admin_password})
        self.assertEqual(status, 200)
        token = json.loads(raw.decode("utf-8"))["token"]
        return {"X-Admin-Token": token}

    def test_static_index_and_assets(self) -> None:
        status, ctype, raw = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(b'id="app"', raw)
        self.assertIn(b"js/main.js", raw)

        status, ctype, raw = self._request("GET", "/css/tokens.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", ctype)
        self.assertIn(b"--primary", raw)

        status, ctype, raw = self._request("GET", "/js/main.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", ctype)
        self.assertIn(b"bootstrap", raw)

    def test_static_path_traversal_blocked(self) -> None:
        status, _ctype, raw = self._request("GET", "/../data/faq.json")
        self.assertIn(status, (403, 404))
        self.assertNotIn(b"ret_001", raw)

    def test_knowledge_crud_api(self) -> None:
        headers = self._admin_headers()
        status, _ctype, raw = self._request("POST", "/api/knowledge", {
            "question": "如何修改绑定手机？",
            "answer": "请在账户安全页面修改绑定手机。",
            "aliases": ["改手机号"],
            "category": "账户服务",
        }, extra_headers=headers)
        self.assertEqual(status, 201)
        created = json.loads(raw.decode("utf-8"))
        item_id = created["id"]

        status, _ctype, raw = self._request("GET", "/api/knowledge", extra_headers=headers)
        self.assertEqual(status, 200)
        items = json.loads(raw.decode("utf-8"))
        self.assertTrue(any(item["id"] == item_id for item in items))

        created["answer"] = "请在账户安全页面使用验证后的新手机号完成修改。"
        status, _ctype, raw = self._request("PUT", f"/api/knowledge/{item_id}", created, extra_headers=headers)
        self.assertEqual(status, 200)
        self.assertIn("验证后的新手机号", json.loads(raw.decode("utf-8"))["answer"])

        status, _ctype, raw = self._request("POST", "/api/reload", {}, extra_headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["status"], "ok")

        status, _ctype, _raw = self._request("DELETE", f"/api/knowledge/{item_id}", extra_headers=headers)
        self.assertEqual(status, 200)
        status, _ctype, raw = self._request("GET", "/api/knowledge", extra_headers=headers)
        self.assertFalse(any(item["id"] == item_id for item in json.loads(raw.decode("utf-8"))))

    def test_config_api_uses_isolated_file(self) -> None:
        headers = self._admin_headers()
        status, _ctype, raw = self._request("GET", "/api/config", extra_headers=headers)
        self.assertEqual(status, 200)
        config = json.loads(raw.decode("utf-8"))
        self.assertEqual(config["top_k"], 3)

        status, _ctype, raw = self._request("POST", "/api/config", {"min_confidence": 0.45}, extra_headers=headers)
        self.assertEqual(status, 200)
        updated = json.loads(raw.decode("utf-8"))
        self.assertEqual(updated["min_confidence"], 0.45)
        self.assertTrue(self.config_path.is_file())
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["min_confidence"], 0.45)
        self.assertEqual(self.service.config_path, self.config_path)

    def test_session_isolation(self) -> None:
        self._request("POST", "/api/chat", {"query": "如何申请退货？", "session_id": "s1"})
        self._request("POST", "/api/chat", {"query": "查快递", "session_id": "s2"})
        status, _ctype, raw = self._request("GET", "/api/health")
        health = json.loads(raw.decode("utf-8"))
        self.assertEqual(status, 200)
        self.assertEqual(health["sessions"], 2)
        self.assertIn("s1", self.service.sessions)
        self.assertIn("s2", self.service.sessions)

    def test_admin_required_for_knowledge_and_config(self) -> None:
        status, _ctype, raw = self._request("GET", "/api/knowledge")
        self.assertEqual(status, 401)
        self.assertIn("管理员", json.loads(raw.decode("utf-8"))["error"])

        status, _ctype, _raw = self._request("POST", "/api/knowledge", {
            "question": "禁止写入？", "answer": "未登录不应写入",
        })
        self.assertEqual(status, 401)

        status, _ctype, _raw = self._request("PUT", "/api/knowledge/ret_001", {
            "question": "禁止修改", "answer": "未登录不应修改",
        })
        self.assertEqual(status, 401)

        status, _ctype, _raw = self._request("DELETE", "/api/knowledge/ret_001")
        self.assertEqual(status, 401)

        status, _ctype, _raw = self._request("GET", "/api/config")
        self.assertEqual(status, 401)

        status, _ctype, _raw = self._request("POST", "/api/reload", {})
        self.assertEqual(status, 401)

        # 问答接口保持公开
        status, _ctype, raw = self._request("POST", "/api/chat", {"query": "你好"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["answer"])

    def test_login_logout_and_session_role(self) -> None:
        status, _ctype, raw = self._request("POST", "/api/admin/login", {"password": "wrong-pass"})
        self.assertEqual(status, 401)

        headers = self._admin_headers()
        status, _ctype, raw = self._request("GET", "/api/admin/session", extra_headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["role"], "admin")

        status, _ctype, raw = self._request("GET", "/api/admin/session")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["role"], "user")

        status, _ctype, raw = self._request("POST", "/api/admin/logout", {}, extra_headers=headers)
        self.assertEqual(status, 200)
        status, _ctype, raw = self._request("GET", "/api/knowledge", extra_headers=headers)
        self.assertEqual(status, 401)

    def test_validation_error(self) -> None:
        status, _ctype, raw = self._request("POST", "/api/chat", {"query": ""})
        self.assertEqual(status, 400)
        self.assertIn("query", json.loads(raw.decode("utf-8"))["error"])

    def test_non_utf8_body_rejected_cleanly(self) -> None:
        """非 UTF-8 请求体应返回 400 与可读中文提示，而不是泄露解码器内部信息。"""
        payload = json.dumps({"query": "怎么退货"}, ensure_ascii=False).encode("gbk")
        conn = self._conn()
        conn.request("POST", "/api/chat", body=payload, headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        status = response.status
        raw = response.read()
        conn.close()
        self.assertEqual(status, 400)
        error = json.loads(raw.decode("utf-8"))["error"]
        self.assertIn("UTF-8", error)
        self.assertNotIn("codec", error)

    def test_malformed_json_returns_readable_error(self) -> None:
        """语法错误的 JSON 应返回 400 与中文定位信息。"""
        conn = self._conn()
        conn.request("POST", "/api/chat", body=b'{"query": ', headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        status = response.status
        raw = response.read()
        conn.close()
        self.assertEqual(status, 400)
        error = json.loads(raw.decode("utf-8"))["error"]
        self.assertIn("JSON", error)
        self.assertIn("行", error)

    def test_utf8_bom_body_accepted(self) -> None:
        """带 BOM 的 UTF-8 请求体应被正常处理。"""
        payload = b"\xef\xbb\xbf" + json.dumps({"query": "怎么退货"}, ensure_ascii=False).encode("utf-8")
        conn = self._conn()
        conn.request("POST", "/api/chat", body=payload, headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        status = response.status
        raw = response.read()
        conn.close()
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw.decode("utf-8"))["answer"])


if __name__ == "__main__":
    unittest.main()
