"""商品目录与管理员商品接口测试。"""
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
from products import ProductCatalog, ProductError  # noqa: E402
from service import CustomerService  # noqa: E402


class ProductCatalogTests(unittest.TestCase):
    def test_loads_sample_data(self) -> None:
        catalog = ProductCatalog()
        items = catalog.list()
        self.assertEqual(len(items), 8)
        self.assertEqual(items, sorted(items, key=lambda item: item["created_at"], reverse=True))
        first = items[0]
        for key in (
            "id", "name", "category", "price", "stock",
            "description", "image", "on_shelf", "created_at",
        ):
            self.assertIn(key, first)
        self.assertIsInstance(first["price"], float)
        self.assertIsInstance(first["stock"], int)
        self.assertIsInstance(first["on_shelf"], bool)

    def test_detail_lookup_is_case_insensitive(self) -> None:
        catalog = ProductCatalog()
        self.assertIsNotNone(catalog.get("p1002"))
        self.assertIsNotNone(catalog.get(" P1002 "))
        self.assertIsNone(catalog.get("P9999"))

    def test_rejects_invalid_data(self) -> None:
        base = {
            "id": "P1", "name": "测试商品", "category": "测试", "price": 1.0,
            "stock": 1, "description": "描述", "image": "assets/products/p1001.svg",
            "on_shelf": True, "created_at": "2026-01-01T00:00:00+08:00",
        }
        cases = [
            ({**base, "name": "  "}, "名称"),
            ({**base, "price": -1}, "价格"),
            ({**base, "stock": 1.5}, "库存"),
            ({**base, "on_shelf": "yes"}, "上下架状态"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "products.json"
            for payload, keyword in cases:
                path.write_text(json.dumps([payload], ensure_ascii=False), encoding="utf-8")
                with self.assertRaises(ProductError) as ctx:
                    ProductCatalog(path)
                self.assertIn(keyword, str(ctx.exception))

    def test_rejects_duplicate_ids(self) -> None:
        item = {
            "id": "P1", "name": "测试商品", "category": "测试", "price": 1.0,
            "stock": 1, "description": "描述", "image": "assets/products/p1001.svg",
            "on_shelf": True, "created_at": "2026-01-01T00:00:00+08:00",
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "products.json"
            path.write_text(json.dumps([item, item], ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ProductError) as ctx:
                ProductCatalog(path)
            self.assertIn("重复", str(ctx.exception))


class ProductApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        kb_path = self.tmp_path / "faq.json"
        shutil.copyfile(PACKAGE_DIR / "data" / "faq.json", kb_path)
        self.service = CustomerService(
            kb_path=kb_path,
            config_path=self.tmp_path / "config.json",
            ticket_path=self.tmp_path / "tickets.jsonl",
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

    def _request(self, method, path, body=None, extra_headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=5)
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

    def test_products_require_admin(self) -> None:
        status, _ctype, _raw = self._request("GET", "/api/products")
        self.assertEqual(status, 401)
        status, _ctype, _raw = self._request("GET", "/api/products/P1001")
        self.assertEqual(status, 401)

    def test_list_and_detail(self) -> None:
        headers = self._admin_headers()
        status, _ctype, raw = self._request("GET", "/api/products", extra_headers=headers)
        self.assertEqual(status, 200)
        payload = json.loads(raw.decode("utf-8"))
        self.assertEqual(payload["total"], 8)
        self.assertEqual(len(payload["items"]), 8)
        self.assertIn("数码", payload["categories"])

        status, _ctype, raw = self._request("GET", "/api/products/P1002", extra_headers=headers)
        self.assertEqual(status, 200)
        item = json.loads(raw.decode("utf-8"))
        self.assertEqual(item["id"], "P1002")
        self.assertEqual(item["name"], "轻量降噪蓝牙耳机")
        self.assertTrue(item["on_shelf"])

    def test_admin_session_uses_token(self) -> None:
        headers = self._admin_headers()
        status, _ctype, raw = self._request("GET", "/api/admin/session", extra_headers=headers)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["role"], "admin")

    def test_unknown_product_returns_404(self) -> None:
        headers = self._admin_headers()
        status, _ctype, raw = self._request("GET", "/api/products/P9999", extra_headers=headers)
        self.assertEqual(status, 404)
        self.assertIn("商品不存在", json.loads(raw.decode("utf-8"))["error"])

    def test_product_image_is_served(self) -> None:
        status, ctype, raw = self._request("GET", "/assets/products/p1001.svg")
        self.assertEqual(status, 200)
        self.assertIn("image/svg+xml", ctype)
        self.assertIn(b"<svg", raw)


if __name__ == "__main__":
    unittest.main()
