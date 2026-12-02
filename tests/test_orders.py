# ============================================================
# 购物车、订单生命周期与订单接口测试
# 运行：python -m unittest tests.test_orders -v
# ============================================================
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1]
os.environ.setdefault("KB_METRICS_DIR", tempfile.mkdtemp(prefix="kb-metrics-"))
sys.path.insert(0, str(PACKAGE_DIR))

from api import create_server  # noqa: E402
from database import Database  # noqa: E402
from orders import (  # noqa: E402
    OrderError,
    OrderStore,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_PENDING_PAYMENT,
    STATUS_PENDING_SHIPMENT,
    STATUS_REFUNDED,
    STATUS_SHIPPED,
)
from products import ProductCatalog  # noqa: E402
from service import CustomerService  # noqa: E402

RECEIVER = {
    "name": "张三",
    "phone": "13800138000",
    "address": "上海市浦东新区世纪大道 100 号",
}


class OrderStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.tmp.name) / "orders.db")
        self.catalog = ProductCatalog(db=self.db)
        self.store = OrderStore(self.db, catalog=self.catalog)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _checkout(self, username="alice", product_id="P1001", quantity=1):
        return self.store.checkout(
            username,
            RECEIVER,
            items=[{"product_id": product_id, "quantity": quantity}],
        )

    def test_legacy_orders_seeded_read_only(self) -> None:
        order = self.store.get_order("20261201001")
        self.assertEqual(order["status"], "待收货")
        self.assertTrue(order["legacy"])
        self.assertFalse(any(order["actions"].values()))
        with self.assertRaises(OrderError) as ctx:
            self.store.pay("20261201001", "alice")
        self.assertEqual(ctx.exception.code, "legacy_order")
        with self.assertRaises(OrderError) as ctx:
            self.store.ship("20261201004", "顺丰速运", "SF0000000000")
        self.assertEqual(ctx.exception.code, "legacy_order")
        with self.assertRaises(OrderError) as ctx:
            self.store.review_refund("20261201002", True)
        self.assertEqual(ctx.exception.code, "legacy_order")
        self.assertEqual(self.store.list_orders(username="alice"), [])

    def test_cart_add_update_remove_and_stock_guard(self) -> None:
        cart = self.store.add_cart_item("alice", "P1001", 2)
        self.assertEqual(cart["total_quantity"], 2)
        self.assertAlmostEqual(cart["total_amount"], 258.0)

        cart = self.store.update_cart_item("alice", "P1001", 3)
        self.assertEqual(cart["items"][0]["quantity"], 3)
        self.assertAlmostEqual(cart["total_amount"], 387.0)

        with self.assertRaises(OrderError) as ctx:
            self.store.add_cart_item("alice", "P1007", 4)
        self.assertEqual(ctx.exception.code, "stock_not_enough")

        cart = self.store.remove_cart_item("alice", "P1001")
        self.assertEqual(cart["items"], [])
        self.assertEqual(cart["total_quantity"], 0)

    def test_checkout_deducts_stock_and_clears_cart(self) -> None:
        self.store.add_cart_item("alice", "P1001", 2)
        before = self.catalog.get("P1001").stock
        order = self.store.checkout("alice", RECEIVER)
        self.assertEqual(order["status"], STATUS_PENDING_PAYMENT)
        self.assertAlmostEqual(order["amount"], 258.0)
        self.assertEqual(order["item_count"], 2)
        self.assertEqual(self.catalog.get("P1001").stock, before - 2)
        self.assertEqual(self.store.cart("alice")["items"], [])
        self.assertTrue(order["actions"]["can_pay"])
        self.assertTrue(order["actions"]["can_cancel"])

    def test_lifecycle_pay_ship_confirm_invoice(self) -> None:
        order = self._checkout(product_id="P1002")
        order = self.store.pay(order["id"], "alice")
        self.assertEqual(order["status"], STATUS_PENDING_SHIPMENT)

        order = self.store.ship(order["id"], "顺丰速运", "SF1234567890", "已到达上海")
        self.assertEqual(order["status"], STATUS_SHIPPED)
        self.assertEqual(order["logistics"]["carrier"], "顺丰速运")
        self.assertTrue(order["actions"]["can_confirm"])

        order = self.store.confirm(order["id"], "alice")
        self.assertEqual(order["status"], STATUS_COMPLETED)
        self.assertTrue(order["actions"]["can_invoice"])

        order = self.store.issue_invoice(order["id"], "alice", "张三", "电子普通发票")
        self.assertEqual(order["invoice"]["state"], "issued")
        self.assertEqual(order["invoice"]["title"], "张三")
        with self.assertRaises(OrderError) as ctx:
            self.store.issue_invoice(order["id"], "alice")
        self.assertEqual(ctx.exception.code, "invoice_issued")
        self.assertTrue(order["actions"]["can_delete"])

    def test_cancel_after_payment_restores_stock_and_refunds(self) -> None:
        before = self.catalog.get("P1001").stock
        order = self._checkout(quantity=2)
        order = self.store.pay(order["id"], "alice")
        order = self.store.cancel(order["id"], "alice", "不想要了")
        self.assertEqual(order["status"], STATUS_CANCELLED)
        self.assertEqual(order["refund"]["state"], "completed")
        self.assertAlmostEqual(order["refund"]["amount"], order["amount"])
        self.assertEqual(self.catalog.get("P1001").stock, before)

    def test_refund_approval_and_delete_rules(self) -> None:
        before = self.catalog.get("P1001").stock
        order = self._checkout()
        order = self.store.pay(order["id"], "alice")
        order = self.store.ship(order["id"], "中通快递", "ZT1234567890")
        order = self.store.confirm(order["id"], "alice")
        order = self.store.request_refund(order["id"], "alice", "商品有瑕疵")
        self.assertEqual(order["refund"]["state"], "processing")
        self.assertFalse(order["actions"]["can_delete"])
        with self.assertRaises(OrderError) as ctx:
            self.store.delete_order(order["id"], "alice")
        self.assertEqual(ctx.exception.code, "refund_processing")

        order = self.store.review_refund(order["id"], True, "同意退款")
        self.assertEqual(order["status"], STATUS_REFUNDED)
        self.assertEqual(order["refund"]["state"], "completed")
        self.assertEqual(self.catalog.get("P1001").stock, before)
        self.assertTrue(order["actions"]["can_delete"])

        deleted = self.store.delete_order(order["id"], "alice")
        self.assertTrue(deleted["deleted_at"])
        with self.assertRaises(OrderError) as ctx:
            self.store.get_order(order["id"], username="alice")
        self.assertEqual(ctx.exception.code, "order_not_found")

    def test_delete_requires_terminal_status(self) -> None:
        order = self._checkout()
        with self.assertRaises(OrderError) as ctx:
            self.store.delete_order(order["id"], "alice")
        self.assertEqual(ctx.exception.code, "invalid_status")

    def test_ownership_isolation(self) -> None:
        order = self._checkout()
        with self.assertRaises(OrderError) as ctx:
            self.store.get_order(order["id"], username="bob")
        self.assertEqual(ctx.exception.code, "order_not_found")
        self.assertEqual(self.store.list_orders(username="bob"), [])
        with self.assertRaises(OrderError):
            self.store.cancel(order["id"], "bob")

    def test_reject_refund_restores_invoice_option(self) -> None:
        order = self._checkout(product_id="P1002")
        self.store.pay(order["id"], "alice")
        self.store.ship(order["id"], "顺丰速运", "SF0000000001")
        self.store.request_refund(order["id"], "alice", "不想要了")
        order = self.store.review_refund(order["id"], False, "商品已发出")
        self.assertEqual(order["refund"]["state"], "rejected")
        self.assertEqual(order["status"], STATUS_SHIPPED)


class OrderChatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.tmp.name) / "chat.db")
        self.service = CustomerService(db=self.db)
        self.store = self.service.order_store

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_my_orders_and_order_card(self) -> None:
        order = self.store.checkout("alice", RECEIVER, items=[
            {"product_id": "P1001", "quantity": 1}
        ])
        response = self.service.chat("我的订单", "s1", "alice")
        self.assertEqual(response.intent, "orders")
        self.assertTrue(response.matched)
        self.assertEqual(len(response.orders), 1)
        self.assertIn(order["id"], response.answer)
        self.assertEqual(response.orders[0]["id"], order["id"])

    def test_cancel_with_confirmation(self) -> None:
        order = self.store.checkout("alice", RECEIVER, items=[
            {"product_id": "P1001", "quantity": 1}
        ])
        first = self.service.chat(f"取消订单 {order['id']}", "s2", "alice")
        self.assertEqual(first.pending_slot, "confirm_action")
        self.assertEqual(first.order["status"], STATUS_PENDING_PAYMENT)

        second = self.service.chat("确认", "s2", "alice")
        self.assertTrue(second.tool_ok)
        self.assertEqual(second.order["status"], STATUS_CANCELLED)
        self.assertIsNone(second.pending_slot)

    def test_refund_reason_slot_then_confirm(self) -> None:
        order = self.store.checkout("alice", RECEIVER, items=[
            {"product_id": "P1002", "quantity": 1}
        ])
        self.store.pay(order["id"], "alice")
        first = self.service.chat(f"申请退款 {order['id']}", "s3", "alice")
        self.assertEqual(first.pending_slot, "refund_reason")
        second = self.service.chat("尺码不合适", "s3", "alice")
        self.assertEqual(second.pending_slot, "confirm_action")
        self.assertIn("尺码不合适", second.answer)
        third = self.service.chat("确认", "s3", "alice")
        self.assertTrue(third.tool_ok)
        self.assertEqual(third.order["refund"]["state"], "processing")

    def test_delete_order_by_chat(self) -> None:
        order = self.store.checkout("alice", RECEIVER, items=[
            {"product_id": "P1004", "quantity": 1}
        ])
        self.store.cancel(order["id"], "alice")
        first = self.service.chat(f"删除订单 {order['id']}", "s4", "alice")
        self.assertEqual(first.pending_slot, "confirm_action")
        second = self.service.chat("确认", "s4", "alice")
        self.assertTrue(second.tool_ok)
        self.assertIn("已删除", second.answer)
        with self.assertRaises(OrderError):
            self.store.get_order(order["id"], username="alice")


class OrderApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(Path(self.tmp.name) / "api.db")
        self.service = CustomerService(db=self.db)
        self.server = create_server(
            "127.0.0.1", 0, self.service, db=self.db, admin_password="test-admin",
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _request(self, method, path, body=None, token=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=8)
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if token:
            headers["X-Auth-Token"] = token
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        status = response.status
        conn.close()
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            data = None
        return status, data

    def _register(self, username):
        status, data = self._request("POST", "/api/auth/register", {
            "username": username, "password": "secret123",
        })
        self.assertEqual(status, 201)
        return data["token"]

    def _admin_token(self):
        status, data = self._request("POST", "/api/admin/login", {"password": "test-admin"})
        self.assertEqual(status, 200)
        return data["token"]

    def test_cart_and_checkout_api(self) -> None:
        token = self._register("alice")
        status, _data = self._request("GET", "/api/cart")
        self.assertEqual(status, 401)

        status, cart = self._request(
            "POST", "/api/cart/items", {"product_id": "P1001", "quantity": 2}, token
        )
        self.assertEqual(status, 201)
        self.assertEqual(cart["total_quantity"], 2)

        status, order = self._request("POST", "/api/orders", {"receiver": RECEIVER}, token)
        self.assertEqual(status, 201)
        self.assertEqual(order["status"], STATUS_PENDING_PAYMENT)
        self.assertAlmostEqual(order["amount"], 258.0)

        status, listing = self._request("GET", "/api/orders", token=token)
        self.assertEqual(status, 200)
        self.assertEqual(listing["total"], 1)

        status, detail = self._request("GET", f"/api/orders/{order['id']}", token=token)
        self.assertEqual(status, 200)
        self.assertTrue(detail["timeline"])

        status, paid = self._request("POST", f"/api/orders/{order['id']}/pay", {}, token)
        self.assertEqual(status, 200)
        self.assertEqual(paid["status"], STATUS_PENDING_SHIPMENT)
        self.assertTrue(paid["actions"]["can_cancel"])

        status, cancelled = self._request(
            "POST", f"/api/orders/{order['id']}/cancel", {"reason": "不想要了"}, token
        )
        self.assertEqual(status, 200)
        self.assertEqual(cancelled["status"], STATUS_CANCELLED)

        status, _data = self._request("DELETE", f"/api/orders/{order['id']}", token=token)
        self.assertEqual(status, 200)
        status, listing = self._request("GET", "/api/orders", token=token)
        self.assertEqual(listing["total"], 0)

    def test_admin_ship_and_refund_review_api(self) -> None:
        token = self._register("alice")
        status, order = self._request(
            "POST", "/api/orders",
            {"receiver": RECEIVER, "items": [{"product_id": "P1002", "quantity": 1}]},
            token,
        )
        self.assertEqual(status, 201)
        self._request("POST", f"/api/orders/{order['id']}/pay", {}, token)

        admin = self._admin_token()
        status, _data = self._request(
            "POST", f"/api/orders/{order['id']}/ship", token=token,
        )
        self.assertEqual(status, 401)

        status, shipped = self._request(
            "POST", f"/api/orders/{order['id']}/ship",
            {"carrier": "顺丰速运", "tracking_no": "SF1234567890"}, admin,
        )
        self.assertEqual(status, 200)
        self.assertEqual(shipped["status"], STATUS_SHIPPED)

        self._request("POST", f"/api/orders/{order['id']}/confirm", {}, token)
        self._request(
            "POST", f"/api/orders/{order['id']}/refund", {"reason": "商品有瑕疵"}, token
        )
        status, reviewed = self._request(
            "POST", f"/api/orders/{order['id']}/refund/review", {"approve": True}, admin
        )
        self.assertEqual(status, 200)
        self.assertEqual(reviewed["status"], STATUS_REFUNDED)

    def test_admin_order_scope_permission(self) -> None:
        token = self._register("alice")
        status, _data = self._request("GET", "/api/orders?all=1", token=token)
        self.assertEqual(status, 403)
        admin = self._admin_token()
        status, data = self._request("GET", "/api/orders?all=1", token=admin)
        self.assertEqual(status, 200)
        self.assertGreaterEqual(data["total"], 0)
        self.assertIsNotNone(data["stats"])

    def test_chat_order_endpoint_includes_order_card(self) -> None:
        token = self._register("alice")
        status, order = self._request(
            "POST", "/api/orders",
            {"receiver": RECEIVER, "items": [{"product_id": "P1001", "quantity": 1}]},
            token,
        )
        self.assertEqual(status, 201)
        status, data = self._request(
            "POST", "/api/chat",
            {"query": "我的订单", "session_id": "api-chat"}, token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["intent"], "orders")
        self.assertEqual(len(data["orders"]), 1)
        self.assertEqual(data["orders"][0]["id"], order["id"])

        status, data = self._request(
            "POST", "/api/chat",
            {"query": f"取消订单 {order['id']}", "session_id": "api-chat"}, token,
        )
        self.assertEqual(data["pending_slot"], "confirm_action")
        self.assertEqual(data["order"]["id"], order["id"])


if __name__ == "__main__":
    unittest.main()
