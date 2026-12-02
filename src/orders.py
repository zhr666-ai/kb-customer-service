# ============================================================
# 购物车与订单：绑定登录用户的完整购物链路
#
# 覆盖主流电商的最小闭环：
#   加入购物车 -> 结算下单 -> 支付 -> 发货 -> 确认收货 -> 完成
#   取消订单 / 申请退款 / 退款审核 / 开具发票 / 删除订单
#
# 数据全部落在 SQLite（cart_items / orders / order_events），库存扣减与
# 回滚在同一个事务内完成。data/orders.json 里的示例订单会在首次启动时
# 导入为「演示订单」（legacy=1，username 为空），只读查询、不能在线操作。
# ============================================================
from __future__ import annotations

import json
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from products import ProductCatalog

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_LEGACY_ORDERS_PATH = PACKAGE_DIR / "data" / "orders.json"

STATUS_PENDING_PAYMENT = "待付款"
STATUS_PENDING_SHIPMENT = "待发货"
STATUS_SHIPPED = "待收货"
STATUS_COMPLETED = "已完成"
STATUS_CANCELLED = "已取消"
STATUS_REFUNDED = "已退款"
ORDER_STATUSES = (
    STATUS_PENDING_PAYMENT,
    STATUS_PENDING_SHIPMENT,
    STATUS_SHIPPED,
    STATUS_COMPLETED,
    STATUS_CANCELLED,
    STATUS_REFUNDED,
)
TERMINAL_STATUSES = (STATUS_COMPLETED, STATUS_CANCELLED, STATUS_REFUNDED)

REFUND_NONE = "none"
REFUND_PROCESSING = "processing"
REFUND_COMPLETED = "completed"
REFUND_REJECTED = "rejected"

INVOICE_NOT_AVAILABLE = "not_available"
INVOICE_AVAILABLE = "available"
INVOICE_ISSUED = "issued"

MAX_CART_QUANTITY = 99
MAX_ORDER_LINES = 20

EVENT_LABELS = {
    "created": "提交订单",
    "paid": "完成支付",
    "cancelled": "订单已取消",
    "shipped": "商家发货",
    "confirmed": "确认收货",
    "refund_requested": "提交退款申请",
    "refund_approved": "退款审核通过",
    "refund_rejected": "退款申请被拒绝",
    "invoice_issued": "开具发票",
    "deleted": "删除订单",
}


class OrderError(ValueError):
    """可预期的订单/购物车错误，带稳定的 code 便于接口层映射。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _date_iso(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return _now_iso()
    if len(text) == 10:
        return f"{text}T00:00:00+00:00"
    return text


def _money(value: float) -> str:
    return f"¥{float(value):.2f}"


def _text(value, label: str, limit: int, required: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise OrderError("invalid_argument", f"{label}必须是字符串")
    value = value.strip()
    if required and not value:
        raise OrderError("invalid_argument", f"{label}不能为空")
    if len(value) > limit:
        raise OrderError("invalid_argument", f"{label}不能超过 {limit} 个字符")
    return value


def _quantity(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise OrderError("invalid_quantity", "购买数量必须是整数")
    if value < 1 or value > MAX_CART_QUANTITY:
        raise OrderError("invalid_quantity", f"购买数量需在 1–{MAX_CART_QUANTITY} 之间")
    return value


def _mask_phone(phone: str) -> str:
    text = str(phone or "")
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 7:
        return f"{digits[:3]}****{digits[-4:]}"
    return text


def _items_json(items: list[dict]) -> str:
    return json.dumps(items, ensure_ascii=False)


def _load_items(raw: str) -> list[dict]:
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return items if isinstance(items, list) else []


class OrderStore:
    """购物车 + 订单仓库，所有写操作都必须带登录用户名。"""

    def __init__(
        self,
        db,
        catalog: ProductCatalog | None = None,
        legacy_orders_path: str | Path | None = None,
    ) -> None:
        self.db = db
        self.catalog = catalog or ProductCatalog(db=db)
        self.legacy_path = (
            Path(legacy_orders_path) if legacy_orders_path
            else DEFAULT_LEGACY_ORDERS_PATH
        )
        self._seed_legacy()

    # ---- 示例订单导入 ----------------------------------------------
    def _seed_legacy(self) -> None:
        if self.db.get_meta("seed:orders") == "1":
            return
        if not self.legacy_path.is_file():
            return
        try:
            payload = json.loads(self.legacy_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        raw_orders = payload.get("orders", []) if isinstance(payload, dict) else payload
        if not isinstance(raw_orders, list) or not raw_orders:
            return
        inserted = 0
        with self.db.transaction() as conn:
            for raw in raw_orders:
                if not isinstance(raw, dict):
                    continue
                order_id = str(raw.get("order_id") or "").strip().upper()
                if not order_id:
                    continue
                items = []
                for item in raw.get("items") or []:
                    if not isinstance(item, dict):
                        continue
                    title = str(item.get("title") or item.get("name") or "商品")
                    try:
                        quantity = int(item.get("quantity") or 1)
                    except (TypeError, ValueError):
                        quantity = 1
                    items.append({
                        "product_id": str(item.get("product_id") or ""),
                        "name": title,
                        "title": title,
                        "price": float(item.get("price") or 0),
                        "quantity": max(1, quantity),
                        "image": str(item.get("image") or ""),
                    })
                amount = float(raw.get("amount") or 0)
                if amount and items:
                    total_quantity = sum(int(item.get("quantity") or 1) for item in items)
                    fallback_price = amount / total_quantity if total_quantity else 0
                    for item in items:
                        if not float(item.get("price") or 0):
                            item["price"] = round(fallback_price, 2)
                status = str(raw.get("status") or STATUS_COMPLETED)
                logistics = raw.get("logistics") if isinstance(raw.get("logistics"), dict) else {}
                refund = raw.get("refund") if isinstance(raw.get("refund"), dict) else {}
                invoice = raw.get("invoice") if isinstance(raw.get("invoice"), dict) else {}
                created_at = _date_iso(str(raw.get("created_at") or ""))
                paid_at = created_at if status not in (STATUS_PENDING_PAYMENT, STATUS_CANCELLED) else ""
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO orders("
                    "id, username, status, amount, items, receiver_name, receiver_phone,"
                    " receiver_address, payment_method, remark, logistics_carrier,"
                    " logistics_no, logistics_latest, refund_state, refund_amount,"
                    " refund_reason, refund_submitted_at, refund_reviewed_at,"
                    " invoice_state, invoice_title, invoice_type, invoice_issued_at,"
                    " legacy, deleted_at, created_at, updated_at, paid_at, shipped_at,"
                    " completed_at, cancelled_at) VALUES("
                    "?, '', ?, ?, ?, '演示订单', ?, '', ?, '', ?, ?, ?, ?, ?, ?, ?, ?,"
                    " ?, ?, ?, ?, 1, '', ?, ?, ?, ?, ?, '')",
                    (
                        order_id,
                        status,
                        amount,
                        _items_json(items),
                        _mask_phone("******" + str(raw.get("phone_last4") or "")),
                        "在线支付" if paid_at else "未支付",
                        str(logistics.get("carrier") or ""),
                        str(logistics.get("tracking_no") or ""),
                        str(logistics.get("latest") or ""),
                        str(refund.get("state") or REFUND_NONE),
                        float(refund.get("amount") or (amount if refund.get("state") else 0)),
                        str(refund.get("reason") or ""),
                        _date_iso(str(refund.get("submitted_at") or "")) if refund.get("submitted_at") else "",
                        _date_iso(str(refund.get("refunded_at") or raw.get("refund_reviewed_at") or ""))
                        if refund.get("refunded_at") or raw.get("refund_reviewed_at") else "",
                        str(invoice.get("state") or INVOICE_NOT_AVAILABLE),
                        str(invoice.get("title") or ""),
                        str(invoice.get("type") or ""),
                        "",
                        created_at,
                        created_at,
                        paid_at,
                        created_at if logistics.get("tracking_no") else "",
                        created_at if status == STATUS_COMPLETED else "",
                    ),
                )
                if cursor.rowcount:
                    inserted += 1
                    conn.execute(
                        "INSERT INTO order_events(order_id, action, detail, created_at)"
                        " VALUES(?, 'created', ?, ?)",
                        (order_id, "示例订单导入", created_at),
                    )
        if inserted:
            self.db.set_meta("seed:orders", "1")
        elif self.db.query_one("SELECT 1 FROM orders LIMIT 1") is not None:
            # 已有订单（例如从旧库升级），避免每次启动重复扫描示例文件
            self.db.set_meta("seed:orders", "1")

    # ---- 通用读取 --------------------------------------------------
    def _fetch_row(self, order_id: str, conn=None):
        target = str(order_id or "").strip().upper()
        if not target:
            raise OrderError("missing_order_id", "请提供订单号。")
        sql = "SELECT * FROM orders WHERE id = ?"
        if conn is not None:
            return conn.execute(sql, (target,)).fetchone()
        return self.db.query_one(sql, (target,))

    def _assert_readable(
        self,
        row,
        username: str = "",
        include_deleted: bool = False,
        is_admin: bool = False,
    ) -> None:
        if row is None:
            raise OrderError("order_not_found", "没有找到该订单，请核对订单号后重试。")
        if row["deleted_at"] and not (include_deleted or is_admin):
            raise OrderError("order_not_found", "没有找到该订单，请核对订单号后重试。")
        owner = str(row["username"] or "")
        if owner and not is_admin:
            if not username or owner.casefold() != str(username).casefold():
                # 不暴露“订单存在但不属于你”
                raise OrderError("order_not_found", "没有找到该订单，请核对订单号后重试。")

    def _assert_actionable(self, row, username: str, is_admin: bool = False) -> None:
        if row is None:
            raise OrderError("order_not_found", "没有找到该订单，请核对订单号后重试。")
        if row["deleted_at"]:
            raise OrderError("order_deleted", "订单已删除，无法继续操作。")
        owner = str(row["username"] or "")
        if not owner:
            raise OrderError(
                "legacy_order",
                "该订单是演示数据，暂不支持在线操作；如需处理请转人工客服。",
            )
        if not is_admin and (not username or owner.casefold() != str(username).casefold()):
            raise OrderError("order_not_found", "没有找到该订单，请核对订单号后重试。")

    @staticmethod
    def _event(conn, order_id: str, action: str, detail: str = "") -> None:
        conn.execute(
            "INSERT INTO order_events(order_id, action, detail, created_at) VALUES(?,?,?,?)",
            (order_id, action, str(detail or "")[:500], _now_iso()),
        )

    def timeline(self, order_id: str, limit: int = 50) -> list[dict]:
        rows = self.db.query(
            "SELECT action, detail, created_at FROM order_events"
            " WHERE order_id = ? ORDER BY id ASC LIMIT ?",
            (str(order_id or "").strip().upper(), max(1, min(int(limit), 200))),
        )
        return [
            {
                "action": row["action"],
                "label": EVENT_LABELS.get(row["action"], row["action"]),
                "detail": row["detail"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    @staticmethod
    def _actions(status: str, refund_state: str, invoice_state: str) -> dict:
        refund_busy = refund_state == REFUND_PROCESSING
        return {
            "can_pay": status == STATUS_PENDING_PAYMENT,
            "can_cancel": status in (STATUS_PENDING_PAYMENT, STATUS_PENDING_SHIPMENT)
            and not refund_busy,
            "can_confirm": status == STATUS_SHIPPED and not refund_busy,
            "can_refund": status in (
                STATUS_PENDING_SHIPMENT, STATUS_SHIPPED, STATUS_COMPLETED,
            ) and refund_state in (REFUND_NONE, REFUND_REJECTED),
            "can_invoice": status in (STATUS_SHIPPED, STATUS_COMPLETED)
            and invoice_state != INVOICE_ISSUED
            and refund_state not in (REFUND_PROCESSING, REFUND_COMPLETED),
            "can_delete": status in TERMINAL_STATUSES and not refund_busy,
        }

    def _public(self, row, timeline: bool = False) -> dict:
        status = str(row["status"] or STATUS_PENDING_PAYMENT)
        refund_state = str(row["refund_state"] or REFUND_NONE)
        invoice_state = str(row["invoice_state"] or INVOICE_NOT_AVAILABLE)
        items = []
        for item in _load_items(row["items"]):
            if not isinstance(item, dict):
                continue
            quantity = int(item.get("quantity") or 1)
            price = float(item.get("price") or 0)
            items.append({
                "product_id": str(item.get("product_id") or ""),
                "name": str(item.get("name") or item.get("title") or "商品"),
                "title": str(item.get("title") or item.get("name") or "商品"),
                "price": round(price, 2),
                "quantity": quantity,
                "subtotal": round(price * quantity, 2),
                "image": str(item.get("image") or ""),
            })
        if row["legacy"] and items:
            total_quantity = sum(item["quantity"] for item in items)
            fallback_price = round(float(row["amount"] or 0) / total_quantity, 2) \
                if total_quantity else 0
            for item in items:
                if not item["price"]:
                    item["price"] = fallback_price
                    item["subtotal"] = round(fallback_price * item["quantity"], 2)
        logistics = None
        if row["logistics_no"] or row["logistics_latest"]:
            logistics = {
                "carrier": str(row["logistics_carrier"] or "快递"),
                "tracking_no": str(row["logistics_no"] or ""),
                "latest": str(row["logistics_latest"] or ""),
            }
        display_status = "退款中" if refund_state == REFUND_PROCESSING else status
        actions = self._actions(status, refund_state, invoice_state)
        if row["legacy"] or row["deleted_at"]:
            actions = {key: False for key in actions}
        data = {
            "id": str(row["id"]),
            "order_id": str(row["id"]),
            "username": str(row["username"] or ""),
            "status": status,
            "display_status": display_status,
            "legacy": bool(row["legacy"]),
            "amount": round(float(row["amount"] or 0), 2),
            "items": items,
            "item_count": sum(item["quantity"] for item in items),
            "receiver": {
                "name": str(row["receiver_name"] or ""),
                "phone": _mask_phone(str(row["receiver_phone"] or "")),
                "address": str(row["receiver_address"] or ""),
            },
            "payment_method": str(row["payment_method"] or ""),
            "remark": str(row["remark"] or ""),
            "logistics": logistics,
            "refund": {
                "state": refund_state,
                "amount": round(float(row["refund_amount"] or 0), 2),
                "reason": str(row["refund_reason"] or ""),
                "submitted_at": str(row["refund_submitted_at"] or ""),
                "reviewed_at": str(row["refund_reviewed_at"] or ""),
            },
            "invoice": {
                "state": invoice_state,
                "title": str(row["invoice_title"] or ""),
                "type": str(row["invoice_type"] or ""),
                "issued_at": str(row["invoice_issued_at"] or ""),
            },
            "actions": actions,
            "created_at": str(row["created_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
            "paid_at": str(row["paid_at"] or ""),
            "shipped_at": str(row["shipped_at"] or ""),
            "completed_at": str(row["completed_at"] or ""),
            "cancelled_at": str(row["cancelled_at"] or ""),
            "deleted_at": str(row["deleted_at"] or ""),
        }
        if timeline:
            data["timeline"] = self.timeline(data["id"])
        return data

    def get_order(
        self,
        order_id: str,
        username: str = "",
        include_deleted: bool = False,
        is_admin: bool = False,
        timeline: bool = True,
    ) -> dict:
        row = self._fetch_row(order_id)
        self._assert_readable(row, username, include_deleted, is_admin)
        return self._public(row, timeline=timeline)

    def list_orders(
        self,
        username: str = "",
        status: str = "",
        is_admin: bool = False,
        include_deleted: bool = False,
        limit: int = 50,
    ) -> list[dict]:
        clauses = []
        params: list = []
        if not is_admin:
            if not username:
                return []
            clauses.append("username = ?")
            params.append(username)
        if status and status in ORDER_STATUSES:
            clauses.append("status = ?")
            params.append(status)
        if not (include_deleted or is_admin):
            clauses.append("deleted_at = ''")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.db.query(
            f"SELECT * FROM orders {where} ORDER BY created_at DESC, id DESC LIMIT ?",
            params + [max(1, min(int(limit), 200))],
        )
        return [self._public(row) for row in rows]

    def latest_order(self, username: str, statuses: tuple[str, ...] | None = None) -> dict | None:
        if not username:
            return None
        rows = self.list_orders(username=username, limit=50)
        for order in rows:
            if statuses and order["status"] not in statuses:
                continue
            return order
        return None

    def stats(self) -> dict:
        rows = self.db.query(
            "SELECT status, COUNT(*) AS n, COALESCE(SUM(amount), 0) AS amount"
            " FROM orders WHERE deleted_at = '' GROUP BY status"
        )
        by_status = {row["status"]: int(row["n"]) for row in rows}
        revenue = sum(
            float(row["amount"] or 0) for row in rows
            if row["status"] not in (STATUS_CANCELLED, STATUS_REFUNDED)
        )
        return {
            "total": sum(by_status.values()),
            "by_status": by_status,
            "revenue": round(revenue, 2),
        }

    # ---- 购物车 ----------------------------------------------------
    @staticmethod
    def _normalize_username(username: str) -> str:
        value = str(username or "").strip()
        if not value:
            raise OrderError("login_required", "请先登录后再使用购物车和订单功能。")
        return value

    def _require_product(self, product_id: str):
        product = self.catalog.get(product_id)
        if product is None:
            raise OrderError("product_not_found", f"商品不存在：{product_id}")
        return product

    def cart(self, username: str) -> dict:
        username = self._normalize_username(username)
        rows = self.db.query(
            "SELECT c.product_id, c.quantity, p.name, p.price, p.stock, p.image,"
            " p.on_shelf FROM cart_items c LEFT JOIN products p ON p.id = c.product_id"
            " WHERE c.username = ? ORDER BY c.created_at ASC, c.product_id ASC",
            (username,),
        )
        items = []
        for row in rows:
            if not row["name"]:
                continue
            price = float(row["price"] or 0)
            quantity = int(row["quantity"] or 1)
            stock = int(row["stock"] or 0)
            on_shelf = bool(row["on_shelf"])
            items.append({
                "product_id": str(row["product_id"]),
                "name": str(row["name"]),
                "price": round(price, 2),
                "quantity": quantity,
                "subtotal": round(price * quantity, 2),
                "image": str(row["image"] or ""),
                "stock": stock,
                "on_shelf": on_shelf,
                "available": on_shelf and stock >= quantity,
            })
        return {
            "items": items,
            "total_quantity": sum(item["quantity"] for item in items),
            "total_amount": round(sum(item["subtotal"] for item in items), 2),
            "count": len(items),
        }

    def add_cart_item(self, username: str, product_id: str, quantity: int = 1) -> dict:
        username = self._normalize_username(username)
        product = self._require_product(product_id)
        quantity = _quantity(quantity)
        if not product.on_shelf:
            raise OrderError("product_off_shelf", f"「{product.name}」已下架，暂时无法购买。")
        existing = self.db.query_one(
            "SELECT quantity FROM cart_items WHERE username = ? AND product_id = ?",
            (username, product.id),
        )
        target = quantity + (int(existing["quantity"]) if existing else 0)
        if target > MAX_CART_QUANTITY:
            raise OrderError("invalid_quantity", f"单件商品最多购买 {MAX_CART_QUANTITY} 件")
        if target > product.stock:
            raise OrderError(
                "stock_not_enough",
                f"「{product.name}」库存仅剩 {product.stock} 件，无法加入更多。",
            )
        now = _now_iso()
        self.db.execute(
            "INSERT INTO cart_items(username, product_id, quantity, created_at, updated_at)"
            " VALUES(?,?,?,?,?) ON CONFLICT(username, product_id) DO UPDATE SET"
            " quantity = excluded.quantity, updated_at = excluded.updated_at",
            (username, product.id, target, now, now),
        )
        return self.cart(username)

    def update_cart_item(self, username: str, product_id: str, quantity: int) -> dict:
        username = self._normalize_username(username)
        product = self._require_product(product_id)
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise OrderError("invalid_quantity", "购买数量必须是整数")
        if quantity <= 0:
            return self.remove_cart_item(username, product_id)
        quantity = _quantity(quantity)
        if quantity > product.stock:
            raise OrderError(
                "stock_not_enough",
                f"「{product.name}」库存仅剩 {product.stock} 件，无法购买 {quantity} 件。",
            )
        existing = self.db.query_one(
            "SELECT 1 FROM cart_items WHERE username = ? AND product_id = ?",
            (username, product.id),
        )
        if existing is None:
            raise OrderError("cart_item_not_found", "购物车中没有该商品。")
        self.db.execute(
            "UPDATE cart_items SET quantity = ?, updated_at = ?"
            " WHERE username = ? AND product_id = ?",
            (quantity, _now_iso(), username, product.id),
        )
        return self.cart(username)

    def remove_cart_item(self, username: str, product_id: str) -> dict:
        username = self._normalize_username(username)
        self.db.execute(
            "DELETE FROM cart_items WHERE username = ? AND product_id = ?",
            (username, str(product_id or "").strip().upper()),
        )
        return self.cart(username)

    def clear_cart(self, username: str) -> dict:
        username = self._normalize_username(username)
        self.db.execute("DELETE FROM cart_items WHERE username = ?", (username,))
        return self.cart(username)

    # ---- 下单 ------------------------------------------------------
    @staticmethod
    def _normalize_receiver(receiver: dict) -> dict:
        if not isinstance(receiver, dict):
            raise OrderError("invalid_receiver", "请填写收货人信息。")
        name = _text(receiver.get("name") or receiver.get("receiver_name"),
                     "收货人姓名", 30)
        phone = _text(receiver.get("phone") or receiver.get("receiver_phone"),
                      "联系电话", 20)
        if not re.fullmatch(r"[0-9+\-\s]{6,20}", phone):
            raise OrderError("invalid_receiver", "联系电话格式不正确")
        address = _text(receiver.get("address") or receiver.get("receiver_address"),
                        "收货地址", 200)
        if len(address) < 5:
            raise OrderError("invalid_receiver", "收货地址至少填写 5 个字符")
        return {"name": name, "phone": phone, "address": address}

    @staticmethod
    def _normalize_requested(items) -> dict[str, int]:
        if not isinstance(items, list) or not items:
            raise OrderError("empty_order", "请选择要结算的商品。")
        if len(items) > MAX_ORDER_LINES:
            raise OrderError("too_many_items", f"单笔订单最多 {MAX_ORDER_LINES} 种商品")
        requested: dict[str, int] = {}
        for raw in items:
            if not isinstance(raw, dict):
                raise OrderError("invalid_items", "商品明细格式不正确")
            product_id = str(raw.get("product_id") or raw.get("id") or "").strip().upper()
            if not product_id:
                raise OrderError("invalid_items", "商品明细缺少商品编号")
            quantity = _quantity(raw.get("quantity", 1))
            requested[product_id] = requested.get(product_id, 0) + quantity
            if requested[product_id] > MAX_CART_QUANTITY:
                raise OrderError(
                    "invalid_quantity",
                    f"单件商品最多购买 {MAX_CART_QUANTITY} 件",
                )
        return requested

    def _new_order_id(self, conn) -> str:
        for _ in range(20):
            candidate = datetime.now().strftime("%Y%m%d%H%M%S") + f"{random.randint(0, 999):03d}"
            if conn.execute("SELECT 1 FROM orders WHERE id = ?", (candidate,)).fetchone() is None:
                return candidate
            time.sleep(0.001)
        raise OrderError("order_id_exhausted", "订单号生成失败，请稍后重试。")

    def checkout(
        self,
        username: str,
        receiver: dict,
        items: list[dict] | None = None,
        payment_method: str = "在线支付",
        remark: str = "",
    ) -> dict:
        """结算下单：items 为空时使用购物车；成功后扣库存、清购物车。"""
        username = self._normalize_username(username)
        receiver_info = self._normalize_receiver(receiver)
        payment_method = _text(payment_method or "在线支付", "支付方式", 20)
        remark = _text(remark, "订单备注", 200, required=False)
        use_cart = items is None

        if use_cart:
            cart = self.cart(username)
            requested = {
                item["product_id"]: int(item["quantity"]) for item in cart["items"]
            }
            if not requested:
                raise OrderError("empty_cart", "购物车还是空的，先去挑选商品吧。")
        else:
            requested = self._normalize_requested(items)

        now = _now_iso()
        with self.db.transaction() as conn:
            snapshots = []
            amount = 0.0
            for product_id, quantity in requested.items():
                row = conn.execute(
                    "SELECT id, name, price, stock, image, on_shelf FROM products WHERE id = ?",
                    (product_id,),
                ).fetchone()
                if row is None:
                    raise OrderError("product_not_found", f"商品不存在：{product_id}")
                if not row["on_shelf"]:
                    raise OrderError(
                        "product_off_shelf", f"「{row['name']}」已下架，无法结算。"
                    )
                if quantity > int(row["stock"]):
                    raise OrderError(
                        "stock_not_enough",
                        f"「{row['name']}」库存仅剩 {int(row['stock'])} 件，请调整数量。",
                    )
                price = float(row["price"])
                amount += price * quantity
                snapshots.append({
                    "product_id": str(row["id"]),
                    "name": str(row["name"]),
                    "title": str(row["name"]),
                    "price": price,
                    "quantity": quantity,
                    "image": str(row["image"] or ""),
                })
            amount = round(amount, 2)
            order_id = self._new_order_id(conn)
            conn.execute(
                "INSERT INTO orders("
                "id, username, status, amount, items, receiver_name, receiver_phone,"
                " receiver_address, payment_method, remark, invoice_state, legacy,"
                " deleted_at, created_at, updated_at) VALUES("
                "?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', ?, ?)",
                (
                    order_id, username, STATUS_PENDING_PAYMENT, amount,
                    _items_json(snapshots), receiver_info["name"], receiver_info["phone"],
                    receiver_info["address"], payment_method, remark,
                    INVOICE_NOT_AVAILABLE, now, now,
                ),
            )
            for snapshot in snapshots:
                cursor = conn.execute(
                    "UPDATE products SET stock = stock - ?, updated_at = ?"
                    " WHERE id = ? AND stock >= ?",
                    (snapshot["quantity"], now, snapshot["product_id"], snapshot["quantity"]),
                )
                if cursor.rowcount != 1:
                    raise OrderError(
                        "stock_not_enough",
                        f"「{snapshot['name']}」库存不足，请调整数量后重试。",
                    )
            if use_cart:
                for product_id in requested:
                    conn.execute(
                        "DELETE FROM cart_items WHERE username = ? AND product_id = ?",
                        (username, product_id),
                    )
            self._event(conn, order_id, "created", f"下单金额 {_money(amount)}")
        self.catalog.reload()
        return self.get_order(order_id, username=username)

    # ---- 状态流转 --------------------------------------------------
    def pay(self, order_id: str, username: str) -> dict:
        now = _now_iso()
        with self.db.transaction() as conn:
            row = self._fetch_row(order_id, conn)
            self._assert_actionable(row, username)
            if row["status"] != STATUS_PENDING_PAYMENT:
                raise OrderError("invalid_status", "当前订单状态不支持支付。")
            conn.execute(
                "UPDATE orders SET status = ?, paid_at = ?, invoice_state = ?,"
                " updated_at = ? WHERE id = ?",
                (STATUS_PENDING_SHIPMENT, now, INVOICE_AVAILABLE, now, row["id"]),
            )
            self._event(conn, row["id"], "paid", f"支付金额 {_money(row['amount'])}")
        return self.get_order(row["id"], username=username)

    def cancel(self, order_id: str, username: str, reason: str = "用户取消") -> dict:
        now = _now_iso()
        with self.db.transaction() as conn:
            row = self._fetch_row(order_id, conn)
            self._assert_actionable(row, username)
            if row["status"] not in (STATUS_PENDING_PAYMENT, STATUS_PENDING_SHIPMENT):
                raise OrderError("invalid_status", "当前订单状态不支持取消。")
            if row["refund_state"] == REFUND_PROCESSING:
                raise OrderError("refund_processing", "退款正在处理中，暂时不能取消订单。")
            for item in _load_items(row["items"]):
                if not item.get("product_id"):
                    continue
                conn.execute(
                    "UPDATE products SET stock = stock + ?, updated_at = ? WHERE id = ?",
                    (int(item.get("quantity") or 1), now, str(item["product_id"])),
                )
            paid = bool(row["paid_at"])
            conn.execute(
                "UPDATE orders SET status = ?, cancelled_at = ?, updated_at = ?,"
                " refund_state = ?, refund_amount = ?, refund_reason = ?,"
                " refund_reviewed_at = ?, invoice_state = ? WHERE id = ?",
                (
                    STATUS_CANCELLED, now, now,
                    REFUND_COMPLETED if paid else REFUND_NONE,
                    float(row["amount"]) if paid else 0,
                    str(reason or "用户取消")[:200],
                    now if paid else "",
                    INVOICE_NOT_AVAILABLE,
                    row["id"],
                ),
            )
            self._event(
                conn, row["id"], "cancelled",
                f"{reason or '用户取消'}" + ("，已支付金额将原路退回" if paid else ""),
            )
        self.catalog.reload()
        return self.get_order(row["id"], username=username)

    def ship(
        self,
        order_id: str,
        carrier: str = "顺丰速运",
        tracking_no: str = "",
        latest: str = "",
    ) -> dict:
        carrier = _text(carrier or "顺丰速运", "快递公司", 20)
        tracking_no = _text(tracking_no, "物流单号", 40)
        latest = _text(latest or "商家已发货，等待揽收", "物流进度", 100)
        now = _now_iso()
        with self.db.transaction() as conn:
            row = self._fetch_row(order_id, conn)
            if row is None:
                raise OrderError("order_not_found", "没有找到该订单。")
            if row["deleted_at"]:
                raise OrderError("order_deleted", "订单已删除，无法发货。")
            if row["legacy"]:
                raise OrderError("legacy_order", "演示订单只支持查询，不能在线发货。")
            if row["status"] != STATUS_PENDING_SHIPMENT:
                raise OrderError("invalid_status", "只有待发货订单可以执行发货。")
            conn.execute(
                "UPDATE orders SET status = ?, logistics_carrier = ?,"
                " logistics_no = ?, logistics_latest = ?, shipped_at = ?, updated_at = ?"
                " WHERE id = ?",
                (STATUS_SHIPPED, carrier, tracking_no, latest, now, now, row["id"]),
            )
            self._event(conn, row["id"], "shipped", f"{carrier} {tracking_no} {latest}")
        return self.get_order(row["id"], is_admin=True)

    def confirm(self, order_id: str, username: str) -> dict:
        now = _now_iso()
        with self.db.transaction() as conn:
            row = self._fetch_row(order_id, conn)
            self._assert_actionable(row, username)
            if row["status"] != STATUS_SHIPPED:
                raise OrderError("invalid_status", "只有待收货订单可以确认收货。")
            if row["refund_state"] == REFUND_PROCESSING:
                raise OrderError("refund_processing", "退款正在处理中，暂时不能确认收货。")
            invoice_state = row["invoice_state"]
            if invoice_state != INVOICE_ISSUED and row["refund_state"] != REFUND_COMPLETED:
                invoice_state = INVOICE_AVAILABLE
            conn.execute(
                "UPDATE orders SET status = ?, completed_at = ?, invoice_state = ?,"
                " logistics_latest = CASE WHEN logistics_latest = ''"
                " THEN '已确认收货' ELSE logistics_latest END, updated_at = ?"
                " WHERE id = ?",
                (STATUS_COMPLETED, now, invoice_state, now, row["id"]),
            )
            self._event(conn, row["id"], "confirmed", "用户已确认收货")
        return self.get_order(row["id"], username=username)

    def request_refund(self, order_id: str, username: str, reason: str) -> dict:
        reason = _text(reason, "退款原因", 200)
        if len(reason) < 2:
            raise OrderError("invalid_reason", "请至少填写 2 个字的退款原因。")
        now = _now_iso()
        with self.db.transaction() as conn:
            row = self._fetch_row(order_id, conn)
            self._assert_actionable(row, username)
            if row["status"] not in (
                STATUS_PENDING_SHIPMENT, STATUS_SHIPPED, STATUS_COMPLETED,
            ):
                raise OrderError("invalid_status", "当前订单状态不支持申请退款。")
            if row["refund_state"] == REFUND_PROCESSING:
                raise OrderError("refund_processing", "退款申请正在处理中，请耐心等待。")
            if row["refund_state"] == REFUND_COMPLETED:
                raise OrderError("refund_completed", "该订单已经退款完成，无需重复申请。")
            conn.execute(
                "UPDATE orders SET refund_state = ?, refund_amount = ?,"
                " refund_reason = ?, refund_submitted_at = ?, refund_reviewed_at = '',"
                " updated_at = ? WHERE id = ?",
                (
                    REFUND_PROCESSING, float(row["amount"]), reason, now, now, row["id"],
                ),
            )
            self._event(conn, row["id"], "refund_requested", reason)
        return self.get_order(row["id"], username=username)

    def review_refund(
        self, order_id: str, approve: bool, note: str = "", is_admin: bool = True,
    ) -> dict:
        if not is_admin:
            raise OrderError("forbidden", "需要管理员权限。")
        note = _text(note, "审核说明", 200, required=False)
        now = _now_iso()
        with self.db.transaction() as conn:
            row = self._fetch_row(order_id, conn)
            if row is None:
                raise OrderError("order_not_found", "没有找到该订单。")
            if row["deleted_at"]:
                raise OrderError("order_deleted", "订单已删除，无法审核退款。")
            if row["legacy"]:
                raise OrderError("legacy_order", "演示订单只支持查询，不能在线审核退款。")
            if row["refund_state"] != REFUND_PROCESSING:
                raise OrderError("invalid_refund", "该订单没有待审核的退款申请。")
            if approve:
                for item in _load_items(row["items"]):
                    if not item.get("product_id"):
                        continue
                    conn.execute(
                        "UPDATE products SET stock = stock + ?, updated_at = ? WHERE id = ?",
                        (int(item.get("quantity") or 1), now, str(item["product_id"])),
                    )
                conn.execute(
                    "UPDATE orders SET status = ?, refund_state = ?,"
                    " refund_reviewed_at = ?, invoice_state = ?, updated_at = ? WHERE id = ?",
                    (
                        STATUS_REFUNDED, REFUND_COMPLETED, now,
                        INVOICE_NOT_AVAILABLE, now, row["id"],
                    ),
                )
                self._event(
                    conn, row["id"], "refund_approved",
                    note or f"退款 {_money(row['amount'])} 已原路退回",
                )
            else:
                conn.execute(
                    "UPDATE orders SET refund_state = ?, refund_reviewed_at = ?,"
                    " updated_at = ? WHERE id = ?",
                    (REFUND_REJECTED, now, now, row["id"]),
                )
                self._event(
                    conn, row["id"], "refund_rejected", note or "商家拒绝退款申请",
                )
        self.catalog.reload()
        return self.get_order(row["id"], is_admin=True)

    def issue_invoice(
        self,
        order_id: str,
        username: str,
        title: str = "个人",
        invoice_type: str = "电子普通发票",
    ) -> dict:
        title = _text(title or "个人", "发票抬头", 100)
        invoice_type = _text(invoice_type or "电子普通发票", "发票类型", 40)
        now = _now_iso()
        with self.db.transaction() as conn:
            row = self._fetch_row(order_id, conn)
            self._assert_actionable(row, username)
            if row["status"] not in (STATUS_SHIPPED, STATUS_COMPLETED):
                raise OrderError("invalid_status", "订单发货后才能申请开具发票。")
            if row["refund_state"] in (REFUND_PROCESSING, REFUND_COMPLETED):
                raise OrderError("invoice_blocked", "订单存在退款，暂不能开票。")
            if row["invoice_state"] == INVOICE_ISSUED:
                raise OrderError("invoice_issued", "该订单已经开过发票，请勿重复申请。")
            conn.execute(
                "UPDATE orders SET invoice_state = ?, invoice_title = ?,"
                " invoice_type = ?, invoice_issued_at = ?, updated_at = ? WHERE id = ?",
                (INVOICE_ISSUED, title, invoice_type, now, now, row["id"]),
            )
            self._event(conn, row["id"], "invoice_issued", f"{invoice_type} · {title}")
        return self.get_order(row["id"], username=username)

    def delete_order(self, order_id: str, username: str, is_admin: bool = False) -> dict:
        now = _now_iso()
        with self.db.transaction() as conn:
            row = self._fetch_row(order_id, conn)
            self._assert_actionable(row, username, is_admin=is_admin)
            if row["refund_state"] == REFUND_PROCESSING:
                raise OrderError("refund_processing", "退款正在处理中，暂时不能删除订单。")
            if row["status"] not in TERMINAL_STATUSES:
                raise OrderError(
                    "invalid_status",
                    "只有已完成、已取消或已退款的订单可以删除。",
                )
            conn.execute(
                "UPDATE orders SET deleted_at = ?, updated_at = ? WHERE id = ?",
                (now, now, row["id"]),
            )
            self._event(conn, row["id"], "deleted", "用户删除订单")
        return self._public(row) | {"deleted_at": now}

    # ---- 供客服工具复用 --------------------------------------------
    def legacy_view(self, order: dict) -> dict:
        """把公开订单转成 BusinessTools 使用的旧字段结构。"""
        return {
            "order_id": order["id"],
            "status": order["display_status"],
            "amount": order["amount"],
            "items": [
                {"title": item["name"], "quantity": item["quantity"]}
                for item in order["items"]
            ],
            "logistics": order["logistics"],
            "refund": order["refund"],
            "invoice": order["invoice"],
            "created_at": order["created_at"],
        }
