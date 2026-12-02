# ============================================================
# 嵌入组件、来源白名单与限流测试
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

from api import (  # noqa: E402
    MAX_QUERY_CHARS,
    create_server,
    normalize_origin,
    parse_origins,
    parse_rate_limit,
)
from service import CustomerService  # noqa: E402


class EmbedCase(unittest.TestCase):
    allowed_origins: list[str] | None = []
    rate_limit = "30/60"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        kb_path = self.tmp_path / "faq.json"
        shutil.copyfile(PACKAGE_DIR / "data" / "faq.json", kb_path)
        service = CustomerService(
            kb_path=kb_path,
            config_path=self.tmp_path / "config.json",
            ticket_path=self.tmp_path / "tickets.jsonl",
        )
        self.server = create_server(
            "127.0.0.1", 0, service,
            admin_password="pw",
            allowed_origins=self.allowed_origins,
            rate_limit=self.rate_limit,
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _request(self, method, path, body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        merged = {"Content-Type": "application/json"} if body is not None else {}
        merged.update(headers or {})
        conn.request(method, path, body=payload, headers=merged)
        response = conn.getresponse()
        raw = response.read()
        result = (response.status, dict(response.getheaders()), raw)
        conn.close()
        return result


class EmbedAssetTests(EmbedCase):
    def test_widget_script_served(self) -> None:
        status, headers, raw = self._request("GET", "/widget.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))
        self.assertIn(b"kbcs-root", raw)
        self.assertIn(b"window.KBCS", raw)

    def test_embed_page_served(self) -> None:
        status, headers, raw = self._request("GET", "/embed")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type", ""))
        self.assertIn(b'id="page"', raw)
        self.assertIn(b"js/embed.js", raw)
        self.assertIn(b"embed.css", raw)

    def test_embed_page_assets(self) -> None:
        for path in ("/js/embed.js", "/css/embed.css"):
            status, _headers, raw = self._request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(raw)


class OriginGuardTests(EmbedCase):
    def test_same_origin_allowed(self) -> None:
        origin = f"http://127.0.0.1:{self.port}"
        status, headers, raw = self._request(
            "POST", "/api/chat", {"query": "怎么退货"}, {"Origin": origin}
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), origin)
        self.assertIn("Origin", headers.get("Vary", ""))
        self.assertTrue(json.loads(raw.decode("utf-8"))["answer"])

    def test_cross_site_origin_blocked(self) -> None:
        status, headers, raw = self._request(
            "POST", "/api/chat", {"query": "怎么退货"}, {"Origin": "http://evil.example"}
        )
        self.assertEqual(status, 403)
        self.assertIn("来源", json.loads(raw.decode("utf-8"))["error"])
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

    def test_cross_site_referer_blocked_for_static(self) -> None:
        status, _headers, raw = self._request(
            "GET", "/widget.js", headers={"Referer": "http://evil.example/index.html"}
        )
        self.assertEqual(status, 403)
        self.assertIn("--allow-origin".encode("utf-8"), raw)

    def test_whitelisted_origin_allowed(self) -> None:
        self.server.allowed_origins = ["http://shop.example"]
        status, headers, raw = self._request(
            "POST", "/api/chat", {"query": "怎么退货"}, {"Origin": "http://shop.example"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "http://shop.example")
        self.assertTrue(json.loads(raw.decode("utf-8"))["matched"])

    def test_preflight_respects_whitelist(self) -> None:
        status, _headers, _raw = self._request("OPTIONS", "/api/chat", headers={"Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        status, _headers, _raw = self._request(
            "OPTIONS", "/api/chat", headers={"Origin": f"http://127.0.0.1:{self.port}"}
        )
        self.assertEqual(status, 204)

    def test_wildcard_allows_any_origin(self) -> None:
        self.server.allowed_origins = ["*"]
        status, headers, _raw = self._request(
            "POST", "/api/chat", {"query": "怎么退货"}, {"Origin": "http://any.example"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), "http://any.example")


class RateLimitTests(EmbedCase):
    rate_limit = "2/60"

    def test_third_request_is_rejected(self) -> None:
        for _ in range(2):
            status, _headers, _raw = self._request("POST", "/api/chat", {"query": "怎么退货"})
            self.assertEqual(status, 200)
        status, headers, raw = self._request("POST", "/api/chat", {"query": "怎么退货"})
        self.assertEqual(status, 429)
        self.assertIn("频繁", json.loads(raw.decode("utf-8"))["error"])
        self.assertTrue(int(headers.get("Retry-After", "0")) >= 1)

    def test_limit_does_not_block_admin_login(self) -> None:
        for _ in range(3):
            self._request("POST", "/api/chat", {"query": "怎么退货"})
        status, _headers, _raw = self._request("POST", "/api/admin/login", {"password": "pw"})
        self.assertEqual(status, 200)


class InputBoundaryTests(EmbedCase):
    def test_overlong_query_rejected(self) -> None:
        status, _headers, raw = self._request(
            "POST", "/api/chat", {"query": "退" * (MAX_QUERY_CHARS + 1)}
        )
        self.assertEqual(status, 400)
        self.assertIn("过长", json.loads(raw.decode("utf-8"))["error"])

    def test_query_at_limit_accepted(self) -> None:
        status, _headers, _raw = self._request("POST", "/api/chat", {"query": "退" * MAX_QUERY_CHARS})
        self.assertEqual(status, 200)


class ConfigParsingTests(unittest.TestCase):
    def test_normalize_origin(self) -> None:
        self.assertEqual(normalize_origin("https://A.com/"), "https://a.com")
        self.assertEqual(normalize_origin("https://a.com/path/x?y=1"), "https://a.com")
        self.assertEqual(normalize_origin("localhost:8080"), "http://localhost:8080")
        self.assertEqual(normalize_origin("*"), "*")
        self.assertIsNone(normalize_origin(""))

    def test_parse_origins_dedupes(self) -> None:
        result = parse_origins(["https://a.com,https://b.com", "https://A.com/"])
        self.assertEqual(result, ["https://a.com", "https://b.com"])

    def test_parse_rate_limit(self) -> None:
        self.assertEqual(parse_rate_limit("10/30"), (10, 30))
        self.assertEqual(parse_rate_limit("10"), (10, 60))
        self.assertEqual(parse_rate_limit("bad"), (30, 60))
        self.assertEqual(parse_rate_limit("0/60"), (30, 60))


if __name__ == "__main__":
    unittest.main()
