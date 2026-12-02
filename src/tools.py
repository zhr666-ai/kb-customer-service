# ============================================================
# 业务查询工具：订单查询、退款进度、发票状态
#
# 传入 order_store 时查询 SQLite 中绑定登录用户的订单；否则退回
# data/orders.json 只读示例模式（单测、独立脚本兼容）。
# 取消/退款申请/开票/删除等写操作由 service.py + orders.py 负责，
# 不放在本文件的只读查询工具里。
# ============================================================
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from orders import OrderError

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_ORDERS_PATH = PACKAGE_DIR / "data" / "orders.json"

TOOL_LABELS = {
    "order": "订单查询",
    "refund": "退款进度",
    "invoice": "发票状态",
}


class ToolError(ValueError):
    """可预期的工具错误：缺槽位、订单不存在、数据不可用。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class ToolResult:
    tool: str
    answer: str
    data: dict = field(default_factory=dict)


def _money(value: float) -> str:
    return f"¥{value:.2f}"


def _mask_tail(value: str, keep: int = 4) -> str:
    text = str(value)
    if len(text) <= keep:
        return "*" * len(text)
    return f"{text[:max(len(text) - keep - 4, 2)]}****{text[-keep:]}"


class BusinessTools:
    """订单类工具集合；数据文件缺失时返回可预期错误，不影响 FAQ 主链路。

    传入 order_store 时优先查询 SQLite 中绑定用户的真实订单，否则保持
    原有 data/orders.json 只读模式（便于单测与独立脚本使用）。
    """

    def __init__(
        self,
        path: str | Path | None = None,
        order_store=None,
    ) -> None:
        self.path = Path(path) if path else DEFAULT_ORDERS_PATH
        self.order_store = order_store
        self._orders: dict[str, dict] | None = None

    def reload(self) -> None:
        self._orders = None

    def _load(self) -> dict[str, dict]:
        if self._orders is not None:
            return self._orders
        if not self.path.is_file():
            raise ToolError("data_unavailable", "订单查询服务暂时不可用，请稍后再试或转人工。")
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ToolError("data_unavailable", "订单数据读取失败，请稍后再试或转人工。") from exc
        raw_orders = payload.get("orders", []) if isinstance(payload, dict) else payload
        if not isinstance(raw_orders, list):
            raise ToolError("data_unavailable", "订单数据格式无效，请稍后再试或转人工。")
        orders: dict[str, dict] = {}
        for raw in raw_orders:
            if not isinstance(raw, dict):
                continue
            order_id = str(raw.get("order_id", "")).strip()
            if not order_id or order_id in orders:
                continue
            orders[order_id] = raw
        if not orders:
            raise ToolError("data_unavailable", "订单查询服务暂时没有可用数据，请转人工。")
        self._orders = orders
        return orders

    def find(self, order_id: str) -> dict:
        target = str(order_id).strip().upper()
        orders = self._load()
        order = orders.get(target)
        if order is None:
            raise ToolError("order_not_found", f"没有找到订单 {target}，请核对订单号后重试。")
        return order

    def fetch(self, order_id: str, username: str = "") -> tuple[dict, dict | None]:
        """返回 (工具字段结构, 聊天订单卡数据)；JSON 模式没有订单卡。"""
        if self.order_store is not None:
            try:
                public = self.order_store.get_order(
                    order_id, username=username, timeline=True
                )
            except OrderError as exc:
                raise ToolError(exc.code, str(exc)) from exc
            return self.order_store.legacy_view(public), public
        return self.find(order_id), None

    def execute(self, intent: str, slots: dict, username: str = "") -> ToolResult:
        order_id = str(slots.get("order_id", "")).strip()
        if not order_id:
            raise ToolError("missing_slot", "请提供订单号，例如 20261201001。")
        if intent not in TOOL_LABELS:
            raise ToolError("unsupported", f"暂不支持的业务类型：{intent}")
        order, card = self.fetch(order_id, username)
        data = self._public_data(order)
        if card is not None:
            data["order"] = card
        if intent == "order":
            return ToolResult(intent, self._order_answer(order), data)
        if intent == "refund":
            return ToolResult(intent, self._refund_answer(order), data)
        return ToolResult(intent, self._invoice_answer(order), data)

    def _order_answer(self, order: dict) -> str:
        order_id = str(order.get("order_id", ""))
        status = str(order.get("status", "未知状态"))
        amount = float(order.get("amount", 0) or 0)
        items = self._items_text(order)
        lines = [f"订单 {order_id} 当前状态：{status}。", f"商品：{items}", f"金额：{_money(amount)}"]
        logistics = order.get("logistics")
        if isinstance(logistics, dict) and logistics.get("latest"):
            carrier = str(logistics.get("carrier", "快递"))
            tracking = _mask_tail(str(logistics.get("tracking_no", "")))
            lines.append(f"物流：{carrier} {tracking}，最新进度：{logistics.get('latest')}")
        elif status == "待发货":
            lines.append("物流：商家尚未发货，发货后可查看物流进度。")
        return "\n".join(lines)

    def _refund_answer(self, order: dict) -> str:
        order_id = str(order.get("order_id", ""))
        refund = order.get("refund") if isinstance(order.get("refund"), dict) else {}
        state = str(refund.get("state", "none"))
        if state == "none":
            return (
                f"订单 {order_id} 当前没有退款申请。\n"
                "如果商品符合售后条件，可在订单详情页提交退款申请，或转人工协助处理。"
            )
        amount = float(refund.get("amount", order.get("amount", 0)) or 0)
        if state == "processing":
            submitted = refund.get("submitted_at", "")
            suffix = f"（提交时间：{submitted}）" if submitted else ""
            return f"订单 {order_id} 的退款正在处理中{suffix}，金额 {_money(amount)}，预计 1-3 个工作日原路退回。"
        if state == "completed":
            refunded_at = refund.get("refunded_at", "")
            suffix = f"，到账时间：{refunded_at}" if refunded_at else ""
            return f"订单 {order_id} 的退款已完成，金额 {_money(amount)}{suffix}，请留意原支付渠道到账通知。"
        if state == "rejected":
            reason = str(refund.get("reason", "未说明原因"))
            return f"订单 {order_id} 的退款申请未通过，原因：{reason}。如需申诉，可以转人工进一步处理。"
        return f"订单 {order_id} 的退款状态为：{state}。如需进一步核实，可以转人工。"

    def _invoice_answer(self, order: dict) -> str:
        order_id = str(order.get("order_id", ""))
        invoice = order.get("invoice") if isinstance(order.get("invoice"), dict) else {}
        state = str(invoice.get("state", "not_available"))
        if state == "available":
            return f"订单 {order_id} 支持开票，可在订单详情页填写抬头后申请电子发票。"
        if state == "issued":
            title = str(invoice.get("title", "个人"))
            invoice_type = str(invoice.get("type", "电子普通发票"))
            return f"订单 {order_id} 的发票已开具，抬头：{title}，类型：{invoice_type}。"
        reason = str(invoice.get("reason", "当前订单暂不支持开票"))
        return f"订单 {order_id} 暂不能开票：{reason}。如需帮助，可以转人工。"

    def _items_text(self, order: dict) -> str:
        items = order.get("items")
        if not isinstance(items, list) or not items:
            return "商品信息暂缺"
        parts = []
        for item in items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title", "商品"))
            quantity = item.get("quantity", 1)
            parts.append(f"{title} ×{quantity}")
        return "、".join(parts) or "商品信息暂缺"

    def _public_data(self, order: dict) -> dict:
        logistics = order.get("logistics") if isinstance(order.get("logistics"), dict) else {}
        refund = order.get("refund") if isinstance(order.get("refund"), dict) else {}
        invoice = order.get("invoice") if isinstance(order.get("invoice"), dict) else {}
        return {
            "order_id": order.get("order_id"),
            "status": order.get("status"),
            "amount": order.get("amount"),
            "logistics_latest": logistics.get("latest"),
            "refund_state": refund.get("state", "none"),
            "invoice_state": invoice.get("state", "not_available"),
        }
