# ============================================================
# 客服服务：把「知识库 → 匹配 → 回答/兜底 → 会话上下文」串成一条链
# 对外只暴露 CustomerService.chat(query, session_id=None, username="") -> ChatResponse
# 能力：FAQ、商品导购、购物车/订单查询、订单动作（二次确认）、
#      转人工工单、PII 与注入护栏
# ============================================================
from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from config import DEFAULT_CONFIG_PATH, DEFAULT_KB_PATH, Settings, load_settings, save_settings
from guardrails import apply_answer_guard, detect_injection, mask_pii
from handoff import HandoffError, TicketStore
from intent import (
    IntentResult,
    classify as classify_intent,
    extract_order_id,
    is_cancel,
    is_confirm,
)
from knowledge_base import KnowledgeBase, KnowledgeItem, KnowledgeBaseError
from llm import default_rewriter
from matcher import MatchResult, Matcher, normalize_text
from metrics import MetricsStore
from orders import OrderError, OrderStore
from products import ProductCatalog
from tools import TOOL_LABELS, BusinessTools, ToolError

# 只有明确指代/承接词才触发上下文拼接。
# 不能把“怎么/如何”算进来，否则“今天天气怎么样”会误接上一轮问题。
_REFERENTIAL_WORDS = ("那", "这个", "那个", "它", "上述", "刚才", "同上", "呢")

_PENDING_TTL_SECONDS = 300
_MAX_SLOT_ATTEMPTS = 2
_GUARDRAIL_ANSWER = (
    "抱歉，我无法执行涉及系统指令、身份或内部配置的请求。"
    "如果您有订单、退款或售后问题，我可以继续帮您。"
)
_ACTION_FLAGS = {
    "pay": "can_pay",
    "cancel": "can_cancel",
    "confirm": "can_confirm",
    "refund_request": "can_refund",
    "invoice_request": "can_invoice",
    "delete": "can_delete",
}
ACTION_LABELS = {
    "pay": "支付订单",
    "cancel": "取消订单",
    "confirm": "确认收货",
    "refund_request": "申请退款",
    "invoice_request": "开具发票",
    "delete": "删除订单",
}
ACTION_INTENTS = set(ACTION_LABELS)


@dataclass
class ChatResponse:
    query: str
    retrieval_query: str
    answer: str
    matched: bool
    source: str                       # knowledge / fallback / small_talk / empty / tool / handoff / guardrail
    item_id: str | None = None
    question: str | None = None
    category: str | None = None
    score: float = 0.0
    confidence: float = 0.0
    needs_human: bool = False
    suggestions: list[str] = field(default_factory=list)
    intent: str = "faq"
    tool: str | None = None
    tool_ok: bool | None = None
    ticket_id: str | None = None
    pending_slot: str | None = None
    redactions: int = 0
    compliance_flags: list[str] = field(default_factory=list)
    guardrail_flags: list[str] = field(default_factory=list)
    product: dict | None = None
    image: str = ""
    llm_used: bool = False
    order: dict | None = None
    orders: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "query": self.query,
            "retrieval_query": self.retrieval_query,
            "answer": self.answer,
            "matched": self.matched,
            "source": self.source,
            "item_id": self.item_id,
            "question": self.question,
            "category": self.category,
            "score": round(self.score, 4),
            "confidence": round(self.confidence, 4),
            "needs_human": self.needs_human,
            "suggestions": list(self.suggestions),
            "intent": self.intent,
            "tool": self.tool,
            "tool_ok": self.tool_ok,
            "ticket_id": self.ticket_id,
            "pending_slot": self.pending_slot,
            "redactions": self.redactions,
            "compliance_flags": list(self.compliance_flags),
            "guardrail_flags": list(self.guardrail_flags),
            "product": dict(self.product) if self.product else None,
            "image": self.image,
            "llm_used": self.llm_used,
            "order": dict(self.order) if self.order else None,
            "orders": [dict(item) for item in self.orders],
        }


class CustomerService:
    """知识库型客服。所有状态都限制在本实例内，不影响外部代码。"""

    def __init__(
        self,
        kb_path: str | Path | None = None,
        config_path: str | Path | None = None,
        settings: Settings | None = None,
        orders_path: str | Path | None = None,
        ticket_path: str | Path | None = None,
        metrics: MetricsStore | None = None,
        db=None,
        catalog: ProductCatalog | None = None,
        order_store: OrderStore | None = None,
    ) -> None:
        self.settings = settings or load_settings(config_path)
        self.config_path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
        self.db = db
        self.kb_path = Path(kb_path) if kb_path else DEFAULT_KB_PATH
        self._kb_db_mode = bool(db is not None and kb_path is None)
        self.kb = KnowledgeBase.from_db(db) if self._kb_db_mode else KnowledgeBase.load(self.kb_path)
        self.matcher = Matcher(self.settings)
        self.matcher.fit(self.kb)
        self.products = catalog or (
            ProductCatalog(db=db) if db is not None else ProductCatalog()
        )
        if order_store is not None:
            self.order_store = order_store
        elif db is not None and orders_path is None:
            self.order_store = OrderStore(db, catalog=self.products)
        else:
            self.order_store = None
        self.tools = BusinessTools(orders_path, order_store=self.order_store)
        if db is not None and ticket_path is None:
            self.tickets = TicketStore(db=db)
        else:
            self.tickets = TicketStore(ticket_path)
        if metrics is not None:
            self.metrics = metrics
        elif db is not None:
            self.metrics = MetricsStore(db=db)
        else:
            self.metrics = MetricsStore()
        self.llm = default_rewriter()
        self.history: list[tuple[str, str]] = []          # 默认会话，兼容原有调用
        self.sessions: dict[str, list[tuple[str, str]]] = {}  # 前端多会话
        self._pending: dict[str, dict] = {}
        self._pending_lock = threading.Lock()
        self._small_talk = {
            normalize_text(k): v for k, v in self.settings.small_talk.items()
        }

    def attach_orders(self, store: OrderStore | None) -> None:
        """由 HTTP 层注入 SQLite 订单仓库（测试或延迟初始化时使用）。"""
        self.order_store = store
        self.tools = BusinessTools(None, order_store=store)

    # ---- 主链路 ----------------------------------------------------
    def _history_for(self, session_id: str | None) -> list[tuple[str, str]]:
        if session_id is None:
            return self.history
        return self.sessions.setdefault(session_id, [])

    @staticmethod
    def _session_key(session_id: str | None) -> str:
        return session_id or "__default__"

    def chat(self, query: str, session_id: str | None = None, username: str = "") -> ChatResponse:
        response = self._chat(query, session_id, username)
        # 指标是旁路采样，任何异常都不应让问答失败
        try:
            self.metrics.record_chat(
                response.source,
                response.matched,
                response.needs_human,
                handoff=response.source == "handoff",
            )
            if response.source == "fallback":
                self.metrics.record_gap(response.query, session_id)
        except Exception:  # noqa: BLE001 - 采样失败不影响主链路
            pass
        if self.db is not None:
            try:
                self.db.add_message(
                    session_id or "__default__", username, "user", str(query or "")[:4000],
                    {"redactions": response.redactions},
                )
                self.db.add_message(
                    session_id or "__default__", username, "assistant", response.answer,
                    {
                        "source": response.source,
                        "item_id": response.item_id,
                        "matched": response.matched,
                        "product_id": (response.product or {}).get("id"),
                        "order_id": (response.order or {}).get("id"),
                        "llm_used": response.llm_used,
                    },
                )
            except Exception:  # noqa: BLE001 - 归档失败不影响问答
                pass
        return response

    def _chat(
        self,
        query: str,
        session_id: str | None = None,
        username: str = "",
    ) -> ChatResponse:
        raw = str(query).strip()
        history = self._history_for(session_id)
        session_key = self._session_key(session_id)
        masked, pii_hits = mask_pii(raw)
        redactions = len(pii_hits)
        retrieval_query = self._with_context(raw, history) if raw else raw

        if not raw:
            return self._fallback(raw, retrieval_query, source="empty")

        guard_hits = detect_injection(raw)
        if guard_hits:
            response = ChatResponse(
                query=raw,
                retrieval_query=retrieval_query,
                answer=_GUARDRAIL_ANSWER,
                matched=False,
                source="guardrail",
                redactions=redactions,
                guardrail_flags=guard_hits,
            )
            return self._finish(response, history, masked or raw)

        talk = self._small_talk.get(normalize_text(raw))
        if talk:
            self._clear_pending(session_key)
            response = ChatResponse(
                query=raw, retrieval_query=raw, answer=talk,
                matched=False, source="small_talk",
                suggestions=self.kb.popular_questions(3),
                redactions=redactions,
            )
            return self._finish(response, history, masked or raw)

        pending_response = self._handle_pending(raw, session_key, redactions, username)
        if pending_response is not None:
            return self._finish(pending_response, history, masked or raw)

        if self._is_catalog_query(raw):
            response = self._catalog_response(raw, retrieval_query, redactions)
            return self._finish(response, history, masked or raw)

        intro_product = self._mentioned_product(raw)
        if intro_product is not None and self._is_generic_product_query(raw, intro_product):
            response = self._from_product_query(raw, retrieval_query, intro_product, redactions)
            return self._finish(response, history, masked or raw)

        intent = classify_intent(raw)
        if intent.name in ("handoff", "complaint"):
            response = self._handle_handoff(raw, retrieval_query, session_key, history, intent, redactions)
            return self._finish(response, history, masked or raw)

        if intent.name == "orders":
            response = self._handle_order_list(raw, retrieval_query, username, redactions)
            return self._finish(response, history, masked or raw)

        if intent.name == "cart":
            response = self._handle_cart(raw, retrieval_query, username, redactions)
            return self._finish(response, history, masked or raw)

        if intent.name in ACTION_INTENTS:
            response = self._handle_action_intent(
                raw, retrieval_query, session_key, intent, username, redactions
            )
            return self._finish(response, history, masked or raw)

        if intent.name in TOOL_LABELS:
            if not intent.slots.get("order_id"):
                order = self._latest_order_for(intent.name, username)
                if order is not None:
                    intent = IntentResult(
                        intent.name, 0.9, {"order_id": order["id"]}, "latest_order"
                    )
                    response = self._run_tool(raw, retrieval_query, intent, redactions, username)
                    response.answer = (
                        f"已为您定位到最近一笔订单 {order['id']}。\n{response.answer}"
                    )
                else:
                    response = self._ask_order_id(
                        raw, retrieval_query, session_key, intent, redactions
                    )
            else:
                response = self._run_tool(raw, retrieval_query, intent, redactions, username)
            return self._finish(response, history, masked or raw)

        results = self.matcher.match(retrieval_query, top_k=self.settings.top_k)
        best = results[0] if results else None
        if best is None or best.confidence < self.settings.min_confidence:
            product = self._mentioned_product(raw)
            if product is not None:
                response = self._from_product_query(raw, retrieval_query, product, redactions)
            else:
                response = self._fallback(q=raw, retrieval_query=retrieval_query, source="fallback", redactions=redactions)
        else:
            response = self._from_match(raw, retrieval_query, best, results[1:], redactions)

        return self._finish(response, history, masked or raw)

    def _finish(self, response: ChatResponse, history: list[tuple[str, str]], query: str) -> ChatResponse:
        self._remember(query, response.answer, history)
        return response

    # ---- 业务工具与槽位 --------------------------------------------
    def _ask_order_id(
        self,
        query: str,
        retrieval_query: str,
        session_key: str,
        intent: IntentResult,
        redactions: int,
    ) -> ChatResponse:
        pending = {"kind": "order_id", "intent": intent.name, "attempts": 0,
                   "created_at": time.time()}
        if intent.name in ACTION_LABELS:
            pending["action"] = intent.name
            label = ACTION_LABELS[intent.name]
            answer = f"好的，请提供要{label}的订单号（例如 20261201001）。"
        else:
            label = {"order": "订单", "refund": "退款", "invoice": "发票"}.get(intent.name, "业务")
            answer = f"好的，请提供订单号（例如 20261201001），我帮您查询{label}信息。"
        self._set_pending(session_key, pending)
        return ChatResponse(
            query=query,
            retrieval_query=retrieval_query,
            answer=answer,
            matched=False,
            source="tool",
            intent=intent.name,
            pending_slot="order_id",
            suggestions=["转人工"],
            redactions=redactions,
        )

    def _run_tool(
        self,
        query: str,
        retrieval_query: str,
        intent: IntentResult,
        redactions: int,
        username: str = "",
    ) -> ChatResponse:
        try:
            result = self.tools.execute(intent.name, intent.slots, username=username)
        except ToolError as exc:
            needs_human = exc.code in (
                "data_unavailable", "order_not_found", "legacy_order",
            )
            return ChatResponse(
                query=query,
                retrieval_query=retrieval_query,
                answer=str(exc),
                matched=False,
                source="tool",
                intent=intent.name,
                tool=intent.name,
                tool_ok=False,
                needs_human=needs_human,
                suggestions=["转人工"],
                redactions=redactions,
            )
        answer, flags = apply_answer_guard(result.answer)
        return ChatResponse(
            query=query,
            retrieval_query=retrieval_query,
            answer=answer,
            matched=True,
            source="tool",
            intent=intent.name,
            question=TOOL_LABELS.get(intent.name),
            category="业务查询",
            confidence=1.0,
            tool=intent.name,
            tool_ok=True,
            suggestions=["转人工"],
            redactions=redactions,
            compliance_flags=flags,
            order=result.data.get("order"),
        )

    # ---- 购物车与订单导购 ------------------------------------------
    def _login_required_response(self, query: str, retrieval_query: str,
                                 intent: str, redactions: int) -> ChatResponse:
        return ChatResponse(
            query=query,
            retrieval_query=retrieval_query,
            answer=(
                "查看或操作订单需要先登录。登录后可以直接问我“我的订单”、"
                "“取消订单 订单号”或“申请退款 订单号”。"
            ),
            matched=False,
            source="tool",
            intent=intent,
            tool_ok=False,
            suggestions=["转人工"],
            redactions=redactions,
        )

    @staticmethod
    def _order_brief(order: dict) -> str:
        names = "、".join(
            f"{item['name']} ×{item['quantity']}" for item in order.get("items", [])[:2]
        ) or "商品信息暂缺"
        refund = "（退款处理中）" if order.get("refund", {}).get("state") == "processing" else ""
        return (
            f"{order['id']} · {order.get('display_status', order.get('status'))}{refund} · "
            f"¥{float(order.get('amount', 0)):.2f} · {names}"
        )

    def _handle_order_list(
        self, query: str, retrieval_query: str, username: str, redactions: int,
    ) -> ChatResponse:
        if not username:
            return self._login_required_response(query, retrieval_query, "orders", redactions)
        if self.order_store is None:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer="订单服务暂时不可用，请稍后再试或转人工。",
                matched=False, source="tool", intent="orders", tool_ok=False,
                needs_human=True, suggestions=["转人工"], redactions=redactions,
            )
        try:
            orders = self.order_store.list_orders(username=username, limit=10)
        except (OrderError, sqlite3.Error) as exc:  # type: ignore[name-defined]
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer=f"订单查询失败：{exc}。请稍后重试或转人工。",
                matched=False, source="tool", intent="orders", tool_ok=False,
                needs_human=True, suggestions=["转人工"], redactions=redactions,
            )
        if not orders:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer=(
                    "您目前还没有订单。可以先去商品橱窗挑选商品，加入购物车后结算；"
                    "下单后我就能帮您查物流、取消订单或申请售后。"
                ),
                matched=True, source="tool", intent="orders", question="我的订单",
                category="订单服务", confidence=1.0, tool="orders", tool_ok=True,
                suggestions=["有哪些商品", "我的购物车", "转人工"],
                redactions=redactions, orders=[],
            )
        lines = [f"您最近有 {len(orders)} 笔订单："]
        for index, order in enumerate(orders, start=1):
            lines.append(f"{index}. {self._order_brief(order)}")
        lines.append("回复订单号可查看详情；也可以说“取消订单 订单号”“申请退款 订单号”。")
        return ChatResponse(
            query=query, retrieval_query=retrieval_query,
            answer="\n".join(lines), matched=True, source="tool", intent="orders",
            question="我的订单", category="订单服务", confidence=1.0,
            tool="orders", tool_ok=True, suggestions=["我的购物车", "转人工"],
            redactions=redactions, orders=orders,
        )

    def _handle_cart(
        self, query: str, retrieval_query: str, username: str, redactions: int,
    ) -> ChatResponse:
        if not username:
            return self._login_required_response(query, retrieval_query, "cart", redactions)
        if self.order_store is None:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer="购物车服务暂时不可用，请稍后再试。",
                matched=False, source="tool", intent="cart", tool_ok=False,
                needs_human=True, suggestions=["转人工"], redactions=redactions,
            )
        cart = self.order_store.cart(username)
        if not cart["items"]:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer=(
                    "您的购物车还是空的。可以去商品橱窗挑选商品加入购物车，"
                    "选好后在购物车页面填写收货信息并结算。"
                ),
                matched=True, source="tool", intent="cart", question="我的购物车",
                category="订单服务", confidence=1.0, tool="cart", tool_ok=True,
                suggestions=["有哪些商品", "我的订单"], redactions=redactions,
            )
        lines = [f"您的购物车里有 {cart['count']} 种商品，共 {cart['total_quantity']} 件："]
        for index, item in enumerate(cart["items"], start=1):
            state = "" if item["available"] else "（库存不足或已下架）"
            lines.append(
                f"{index}. {item['name']} ×{item['quantity']} · "
                f"¥{item['subtotal']:.2f}{state}"
            )
        lines.append(f"合计：¥{cart['total_amount']:.2f}")
        lines.append("在「购物车」页面填写收货人信息即可结算下单。")
        return ChatResponse(
            query=query, retrieval_query=retrieval_query,
            answer="\n".join(lines), matched=True, source="tool", intent="cart",
            question="我的购物车", category="订单服务", confidence=1.0,
            tool="cart", tool_ok=True, suggestions=["我的订单", "有哪些商品"],
            redactions=redactions,
        )

    def _latest_order_for(self, intent_name: str, username: str) -> dict | None:
        if self.order_store is None or not username:
            return None
        orders = self.order_store.list_orders(username=username, limit=50)
        if not orders:
            return None
        if intent_name == "refund":
            for order in orders:
                if order["refund"]["state"] in ("processing", "completed", "rejected"):
                    return order
        if intent_name == "invoice":
            for order in orders:
                if order["actions"].get("can_invoice"):
                    return order
        return orders[0]

    # ---- 订单动作：确认后再执行 ------------------------------------
    @staticmethod
    def _action_blocked_message(order: dict, action: str) -> str:
        if order.get("legacy"):
            return "该订单是演示数据，暂不支持在线操作；如需处理请转人工客服。"
        status = order.get("display_status") or order.get("status")
        if action == "cancel":
            if status == "待收货":
                return "订单已发货，不能直接取消；您可以申请退款，由商家审核。"
            return f"订单当前状态为「{status}」，暂时不能取消。"
        if action == "confirm":
            return f"只有待收货订单可以确认收货，当前状态为「{status}」。"
        if action == "refund_request":
            refund_state = order.get("refund", {}).get("state")
            if refund_state == "processing":
                return "该订单的退款正在处理中，请耐心等待审核结果。"
            if refund_state == "completed":
                return "该订单已经退款完成，无需重复申请。"
            return f"订单当前状态为「{status}」，暂时不能申请退款。"
        if action == "invoice_request":
            if order.get("invoice", {}).get("state") == "issued":
                return "该订单已经开过发票，请勿重复申请。"
            return f"订单当前状态为「{status}」，发货后才能申请开票。"
        if action == "delete":
            return f"只有已完成、已取消或已退款的订单可以删除，当前状态为「{status}」。"
        if action == "pay":
            return f"订单当前状态为「{status}」，无需或暂不能支付。"
        return f"订单当前状态为「{status}」，暂时不能执行该操作。"

    def _begin_action(
        self,
        query: str,
        retrieval_query: str,
        session_key: str,
        action: str,
        order_id: str,
        username: str,
        redactions: int,
    ) -> ChatResponse:
        if not username:
            return self._login_required_response(query, retrieval_query, action, redactions)
        if self.order_store is None:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer="订单服务暂时不可用，请稍后再试或转人工。",
                matched=False, source="tool", intent=action, tool=action,
                tool_ok=False, needs_human=True, suggestions=["转人工"],
                redactions=redactions,
            )
        try:
            order = self.order_store.get_order(order_id, username=username, timeline=True)
        except OrderError as exc:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer=str(exc), matched=False, source="tool", intent=action,
                tool=action, tool_ok=False, needs_human=True,
                suggestions=["我的订单", "转人工"], redactions=redactions,
            )
        flag = _ACTION_FLAGS.get(action)
        if not flag or not order["actions"].get(flag):
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer=self._action_blocked_message(order, action),
                matched=False, source="tool", intent=action, tool=action,
                tool_ok=False, needs_human=True, order=order,
                suggestions=["我的订单", "转人工"], redactions=redactions,
            )
        if action == "refund_request":
            self._set_pending(session_key, {
                "kind": "refund_reason", "action": action, "order_id": order["id"],
                "attempts": 0, "created_at": time.time(),
            })
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer=(
                    f"要为订单 {order['id']}（¥{order['amount']:.2f}）申请退款，"
                    "请先告诉我退款原因，例如：尺码不合适、商品有瑕疵、不想要了。"
                ),
                matched=True, source="tool", intent=action, tool=action,
                tool_ok=None, order=order, pending_slot="refund_reason",
                suggestions=["取消"], redactions=redactions,
            )
        self._set_pending(session_key, {
            "kind": "confirm_action", "action": action, "order_id": order["id"],
            "reason": "", "created_at": time.time(),
        })
        return self._action_prompt_response(
            query, retrieval_query, action, order, "", redactions,
        )

    def _action_prompt_response(
        self,
        query: str,
        retrieval_query: str,
        action: str,
        order: dict,
        reason: str,
        redactions: int,
    ) -> ChatResponse:
        if action == "cancel":
            text = (
                f"订单 {order['id']} 当前状态为「{order['display_status']}」，"
                f"金额 ¥{order['amount']:.2f}。\n"
                "确认取消吗？取消后库存会释放，已支付金额将原路退回。"
            )
        elif action == "confirm":
            text = (
                f"确认已经收到订单 {order['id']} 的商品了吗？\n"
                "确认收货后订单将完成，之后可以申请开具发票。"
            )
        elif action == "refund_request":
            text = (
                f"将按原因「{reason}」为订单 {order['id']} 提交退款申请，"
                f"退款金额 ¥{order['amount']:.2f}，需商家审核。"
            )
        elif action == "invoice_request":
            text = (
                f"将为订单 {order['id']} 开具电子普通发票（抬头：个人）。"
                "如需修改抬头，请到「我的订单」页面申请。"
            )
        elif action == "delete":
            text = (
                f"确认删除订单 {order['id']} 吗？\n"
                "删除后该订单将从您的订单列表隐藏，订单记录仍会保留用于售后核实。"
            )
        elif action == "pay":
            text = (
                f"订单 {order['id']} 待支付 ¥{order['amount']:.2f}。"
                "当前为演示环境，确认后将直接标记为已支付并进入待发货。"
            )
        else:
            text = f"确认对订单 {order['id']} 执行{ACTION_LABELS.get(action, action)}吗？"
        text += "\n回复「确认」执行，回复「取消」放弃。"
        return ChatResponse(
            query=query, retrieval_query=retrieval_query, answer=text,
            matched=True, source="tool", intent=action, tool=action,
            tool_ok=None, order=order, pending_slot="confirm_action",
            suggestions=["确认", "取消"], redactions=redactions,
        )

    def _execute_action(
        self,
        action: str,
        order_id: str,
        reason: str,
        query: str,
        retrieval_query: str,
        username: str,
        redactions: int,
    ) -> ChatResponse:
        if self.order_store is None:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer="订单服务暂时不可用，请稍后再试或转人工。",
                matched=False, source="tool", intent=action, tool=action,
                tool_ok=False, needs_human=True, suggestions=["转人工"],
                redactions=redactions,
            )
        try:
            if action == "pay":
                order = self.order_store.pay(order_id, username)
                answer = f"订单 {order['id']} 已支付 ¥{order['amount']:.2f}，当前状态：待发货。"
            elif action == "cancel":
                order = self.order_store.cancel(order_id, username, reason or "用户取消")
                answer = (
                    f"订单 {order['id']} 已取消，库存已释放。"
                    "如已支付，款项将原路退回，请留意支付渠道通知。"
                )
            elif action == "confirm":
                order = self.order_store.confirm(order_id, username)
                answer = (
                    f"订单 {order['id']} 已确认收货，交易完成。"
                    "如需发票，可以在「我的订单」里申请。"
                )
            elif action == "refund_request":
                order = self.order_store.request_refund(
                    order_id, username, reason or "用户申请退款"
                )
                answer = (
                    f"订单 {order['id']} 的退款申请已提交，金额 ¥{order['amount']:.2f}，"
                    "商家审核后会更新结果，通常 1–3 个工作日。"
                )
            elif action == "invoice_request":
                order = self.order_store.issue_invoice(
                    order_id, username, "个人", "电子普通发票"
                )
                answer = (
                    f"订单 {order['id']} 的电子普通发票已开具，抬头：个人。"
                    "可在「我的订单」详情中查看。"
                )
            elif action == "delete":
                order = self.order_store.delete_order(order_id, username)
                answer = f"订单 {order_id} 已删除，不再显示在您的订单列表。"
            else:
                raise OrderError("unsupported", "暂不支持该订单操作。")
        except OrderError as exc:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer=str(exc), matched=False, source="tool", intent=action,
                tool=action, tool_ok=False,
                needs_human=exc.code in (
                    "legacy_order", "invalid_status", "refund_processing",
                    "order_not_found", "forbidden", "invalid_refund",
                ),
                suggestions=["我的订单", "转人工"], redactions=redactions,
            )
        return ChatResponse(
            query=query, retrieval_query=retrieval_query, answer=answer,
            matched=True, source="tool", intent=action,
            question=ACTION_LABELS.get(action), category="订单服务",
            confidence=1.0, tool=action, tool_ok=True, order=order,
            suggestions=["我的订单", "转人工"], redactions=redactions,
        )

    def _handle_action_intent(
        self,
        query: str,
        retrieval_query: str,
        session_key: str,
        intent: IntentResult,
        username: str,
        redactions: int,
    ) -> ChatResponse:
        action = intent.name
        if not username:
            return self._login_required_response(query, retrieval_query, action, redactions)
        if self.order_store is None:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer="订单服务暂时不可用，请稍后再试或转人工。",
                matched=False, source="tool", intent=action, tool=action,
                tool_ok=False, needs_human=True, suggestions=["转人工"],
                redactions=redactions,
            )
        order_id = str(intent.slots.get("order_id") or "").strip()
        if order_id:
            return self._begin_action(
                query, retrieval_query, session_key, action, order_id, username, redactions
            )
        flag = _ACTION_FLAGS.get(action)
        eligible = [
            order for order in self.order_store.list_orders(username=username, limit=50)
            if flag and order["actions"].get(flag)
        ]
        if not eligible:
            return ChatResponse(
                query=query, retrieval_query=retrieval_query,
                answer=(
                    f"您当前没有可以{ACTION_LABELS.get(action, action)}的订单。"
                    "可以回复“我的订单”查看全部订单状态。"
                ),
                matched=True, source="tool", intent=action, tool=action,
                tool_ok=False, suggestions=["我的订单", "转人工"],
                redactions=redactions,
            )
        if len(eligible) == 1:
            return self._begin_action(
                query, retrieval_query, session_key, action,
                eligible[0]["id"], username, redactions,
            )
        self._set_pending(session_key, {
            "kind": "order_id", "intent": action, "action": action,
            "attempts": 0, "created_at": time.time(),
        })
        lines = [
            f"您有 {len(eligible)} 笔订单可以{ACTION_LABELS.get(action, action)}，请回复订单号：",
        ]
        for order in eligible[:5]:
            lines.append(f"- {self._order_brief(order)}")
        return ChatResponse(
            query=query, retrieval_query=retrieval_query,
            answer="\n".join(lines), matched=False, source="tool",
            intent=action, tool=action, tool_ok=None, pending_slot="order_id",
            suggestions=["取消", "转人工"], redactions=redactions,
        )

    def _handle_pending(
        self,
        query: str,
        session_key: str,
        redactions: int,
        username: str = "",
    ) -> ChatResponse | None:
        pending = self._get_pending(session_key)
        if pending is None:
            return None
        kind = pending.get("kind") or "order_id"
        intent_name = pending.get("intent") or pending.get("action") or "order"

        if kind == "confirm_action":
            if is_confirm(query):
                self._clear_pending(session_key)
                return self._execute_action(
                    pending["action"], pending["order_id"], pending.get("reason", ""),
                    query, query, username, redactions,
                )
            if is_cancel(query):
                self._clear_pending(session_key)
                return ChatResponse(
                    query=query, retrieval_query=query,
                    answer="好的，已取消本次操作。还有其他问题需要帮忙吗？",
                    matched=False, source="tool", intent=intent_name,
                    suggestions=self.kb.popular_questions(3), redactions=redactions,
                )
            self._clear_pending(session_key)
            return None

        if kind == "refund_reason":
            if is_cancel(query) and not is_confirm(query):
                self._clear_pending(session_key)
                return ChatResponse(
                    query=query, retrieval_query=query,
                    answer="好的，已取消退款申请。还有其他问题需要帮忙吗？",
                    matched=False, source="tool", intent="refund_request",
                    suggestions=self.kb.popular_questions(3), redactions=redactions,
                )
            if classify_intent(query).name in ("handoff", "complaint", "orders", "cart"):
                self._clear_pending(session_key)
                return None
            if is_confirm(query):
                return ChatResponse(
                    query=query, retrieval_query=query,
                    answer="请先简要说明退款原因（至少 2 个字），例如：尺码不合适。",
                    matched=False, source="tool", intent="refund_request",
                    pending_slot="refund_reason", suggestions=["取消"],
                    redactions=redactions,
                )
            reason = str(query).strip()
            if len(reason) < 2:
                updated = self._bump_pending(session_key)
                if updated is None or updated["attempts"] >= _MAX_SLOT_ATTEMPTS:
                    self._clear_pending(session_key)
                    return ChatResponse(
                        query=query, retrieval_query=query,
                        answer="没有获取到有效的退款原因。您可以稍后重试，或转人工协助处理。",
                        matched=False, source="tool", intent="refund_request",
                        needs_human=True, suggestions=["转人工"], redactions=redactions,
                    )
                return ChatResponse(
                    query=query, retrieval_query=query,
                    answer="请至少用 2 个字说明退款原因，例如：尺码不合适。",
                    matched=False, source="tool", intent="refund_request",
                    pending_slot="refund_reason", suggestions=["取消"],
                    redactions=redactions,
                )
            self._set_pending(session_key, {
                "kind": "confirm_action", "action": "refund_request",
                "order_id": pending["order_id"], "reason": reason[:200],
                "created_at": time.time(),
            })
            try:
                order = self.order_store.get_order(
                    pending["order_id"], username=username, timeline=True
                ) if self.order_store else None
            except OrderError:
                order = None
            if order is None:
                self._clear_pending(session_key)
                return ChatResponse(
                    query=query, retrieval_query=query,
                    answer="订单信息已变化，请重新说“申请退款 订单号”。",
                    matched=False, source="tool", intent="refund_request",
                    suggestions=["我的订单", "转人工"], redactions=redactions,
                )
            return self._action_prompt_response(
                query, query, "refund_request", order, reason, redactions,
            )

        if is_cancel(query) and not is_confirm(query):
            self._clear_pending(session_key)
            return ChatResponse(
                query=query,
                retrieval_query=query,
                answer="已取消本次查询。还有其他问题需要帮忙吗？",
                matched=False,
                source="tool",
                intent=intent_name,
                suggestions=self.kb.popular_questions(3),
                redactions=redactions,
            )

        order_id = extract_order_id(query)
        if not order_id:
            # 用户改问别的业务或直接转人工时，放弃当前槽位，交回主链路处理。
            switched = classify_intent(query)
            if switched.name != "faq" or any("\u4e00" <= ch <= "\u9fff" for ch in query):
                self._clear_pending(session_key)
                return None

            updated = self._bump_pending(session_key)
            if updated is None or updated["attempts"] >= _MAX_SLOT_ATTEMPTS:
                self._clear_pending(session_key)
                return ChatResponse(
                    query=query,
                    retrieval_query=query,
                    answer="没有识别到有效的订单号。您可以重新输入订单号，或转人工由客服帮您查询。",
                    matched=False,
                    source="tool",
                    intent=intent_name,
                    needs_human=True,
                    suggestions=["转人工"],
                    redactions=redactions,
                )
            return ChatResponse(
                query=query,
                retrieval_query=query,
                answer="订单号看起来不完整，请提供 8 位以上的订单号（例如 20261201001）。",
                matched=False,
                source="tool",
                intent=intent_name,
                pending_slot="order_id",
                suggestions=["转人工"],
                redactions=redactions,
            )

        switched = classify_intent(query)
        self._clear_pending(session_key)
        if switched.name in ACTION_INTENTS and switched.slots.get("order_id"):
            return self._handle_action_intent(
                query, query, session_key, switched, username, redactions
            )
        if switched.name in TOOL_LABELS and switched.slots.get("order_id"):
            return self._run_tool(query, query, switched, redactions, username)
        action = pending.get("action")
        if action:
            return self._begin_action(
                query, query, session_key, action, order_id, username, redactions
            )
        intent = IntentResult(intent_name, 0.95, {"order_id": order_id}, "pending_slot")
        return self._run_tool(query, query, intent, redactions, username)

    def _get_pending(self, session_key: str) -> dict | None:
        with self._pending_lock:
            pending = self._pending.get(session_key)
            if pending is None:
                return None
            if time.time() - pending.get("created_at", 0) > _PENDING_TTL_SECONDS:
                self._pending.pop(session_key, None)
                return None
            return dict(pending)

    def _set_pending(self, session_key: str, pending: dict) -> None:
        with self._pending_lock:
            self._pending[session_key] = dict(pending)

    def _bump_pending(self, session_key: str) -> dict | None:
        with self._pending_lock:
            pending = self._pending.get(session_key)
            if pending is None:
                return None
            pending["attempts"] = int(pending.get("attempts", 0)) + 1
            pending["created_at"] = time.time()
            return dict(pending)

    def _clear_pending(self, session_key: str) -> None:
        with self._pending_lock:
            self._pending.pop(session_key, None)

    # ---- 人工工单 ---------------------------------------------------
    def _handle_handoff(
        self,
        query: str,
        retrieval_query: str,
        session_key: str,
        history: list[tuple[str, str]],
        intent: IntentResult,
        redactions: int,
    ) -> ChatResponse:
        reason = "用户投诉" if intent.name == "complaint" else "用户请求转人工"
        priority = "high" if intent.name == "complaint" else "normal"
        try:
            ticket = self.tickets.create(session_key, reason, self._transcript(history), priority)
        except HandoffError as exc:
            return ChatResponse(
                query=query,
                retrieval_query=retrieval_query,
                answer=f"人工工单暂时无法创建（{exc}），请稍后再试或直接联系人工客服。",
                matched=False,
                source="handoff",
                intent=intent.name,
                needs_human=True,
                redactions=redactions,
            )
        answer = self.settings.handoff_text.replace("{ticket_id}", ticket["id"])
        return ChatResponse(
            query=query,
            retrieval_query=retrieval_query,
            answer=answer,
            matched=True,
            source="handoff",
            question="转人工",
            category="人工服务",
            needs_human=True,
            ticket_id=ticket["id"],
            intent=intent.name,
            suggestions=self.kb.popular_questions(3),
            redactions=redactions,
        )

    @staticmethod
    def _transcript(history: list[tuple[str, str]]) -> str:
        lines = []
        for question, answer in history[-3:]:
            lines.append(f"用户：{question}\n客服：{str(answer)[:120]}")
        return "\n".join(lines)

    def create_ticket(self, session_id: str, reason: str, priority: str = "normal") -> dict:
        return self.tickets.create(session_id, reason, "", priority)

    def list_tickets(self, limit: int = 50) -> list[dict]:
        return self.tickets.list(limit)

    # ---- FAQ --------------------------------------------------------
    def _from_match(
        self,
        query: str,
        retrieval_query: str,
        best: MatchResult,
        others: list[MatchResult],
        redactions: int = 0,
    ) -> ChatResponse:
        product = None
        if best.item.product_id:
            product = self.products.get(best.item.product_id)
        if product is None:
            product = self._mentioned_product(query)
        answer, llm_used = self._compose_answer(query, best, others, product)
        needs_human = best.item.category == "人工服务"
        if best.confidence < self.settings.high_confidence and not needs_human:
            answer = f"{answer}\n\n{self.settings.handoff_hint}"
        answer, flags = apply_answer_guard(answer)
        return ChatResponse(
            query=query,
            retrieval_query=retrieval_query,
            answer=answer,
            matched=True,
            source="knowledge",
            item_id=best.item.id,
            question=best.item.question,
            category=best.item.category,
            score=best.score,
            confidence=best.confidence,
            needs_human=needs_human,
            suggestions=[result.item.question for result in others[:2]],
            redactions=redactions,
            compliance_flags=flags,
            product=product.card() if product else None,
            image=best.item.image or (product.image if product else ""),
            llm_used=llm_used,
        )

    def _compose_answer(
        self,
        question: str,
        best: MatchResult,
        others: list[MatchResult],
        product,
    ) -> tuple[str, bool]:
        """在知识答案基础上做受控扩写：优先大模型润色，否则多知识源拼接。"""
        base = best.item.answer
        threshold = max(self.settings.min_confidence, best.confidence * 0.55)
        secondary = None
        for result in others:
            if result.item.id == best.item.id:
                continue
            if result.item.answer.strip() == base.strip():
                continue
            if result.confidence >= threshold:
                secondary = result
                break

        context = ""
        if secondary is not None:
            context = f"{secondary.item.question}：{secondary.item.answer}"

        if self.settings.llm_enabled:
            rewritten = self.llm.rewrite(
                question,
                base,
                context=context,
                product=product.card() if product else None,
            )
            if rewritten:
                return rewritten, True

        if secondary is not None and len(base) < 260:
            extra = secondary.item.answer.strip()
            if len(extra) > 120:
                extra = extra[:120].rstrip("，。；;") + "…"
            topic = secondary.item.question.rstrip("？?")
            return f"{base}\n\n另外，{topic}：{extra}", False
        return base, False

    @staticmethod
    def _is_catalog_query(query: str) -> bool:
        text = normalize_text(query)
        hints = (
            "有哪些商品", "有什么商品", "商品有哪些", "产品有哪些",
            "有哪些产品", "有什么产品", "卖什么", "商品列表", "产品列表",
            "商品目录", "产品目录", "在售商品", "看看商品", "看看产品",
            "都有什么", "都有些什么",
        )
        return any(hint in text for hint in hints)

    @staticmethod
    def _is_generic_product_query(query: str, product) -> bool:
        """只问“这款怎么样/介绍一下”，不走某条具体知识，直接给商品卡。"""
        text = normalize_text(query)
        name = normalize_text(product.name)
        product_id = normalize_text(product.id)
        for token in (name, product_id):
            if token and token in text:
                text = text.replace(token, "")
        tail = text.strip("?？!！。 ")
        return tail in (
            "", "怎么样", "如何", "介绍", "介绍一下", "详情", "具体介绍",
            "好吗", "值得买吗", "有什么特点", "这款怎么样",
        )

    def _catalog_response(
        self, query: str, retrieval_query: str, redactions: int
    ) -> ChatResponse:
        items = [item for item in self.products.items if item.on_shelf]
        if not items:
            return ChatResponse(
                query=query,
                retrieval_query=retrieval_query,
                answer="本店目前没有上架商品，补货后会在商品橱窗更新。",
                matched=True,
                source="catalog",
                question="在售商品",
                category="商品导购",
                confidence=1.0,
                suggestions=["转人工"],
                redactions=redactions,
            )
        lines = [f"本店目前有 {len(items)} 件在售商品："]
        for index, item in enumerate(items, start=1):
            price = f"{item.price:.2f}".rstrip("0").rstrip(".")
            stock = "暂时缺货" if item.stock <= 0 else f"库存 {item.stock} 件"
            lines.append(
                f"{index}. {item.name}（{item.id}）¥{price} · {item.category} · {stock}"
            )
        lines.append("回复商品名称或编号，我可以继续介绍材质、尺码、发货和退换。")
        return ChatResponse(
            query=query,
            retrieval_query=retrieval_query,
            answer="\n".join(lines),
            matched=True,
            source="catalog",
            question="在售商品",
            category="商品导购",
            confidence=1.0,
            suggestions=[item.name for item in items[:3]],
            redactions=redactions,
        )

    def _mentioned_product(self, query: str):
        match = re.search(r"(?<![a-z0-9])p\d{4}(?!\d)", query or "", re.IGNORECASE)
        if match:
            product = self.products.get(match.group(0))
            if product is not None:
                return product
        return self.products.find_by_name(query)

    def _product_suggestions(self, product, limit: int = 3) -> list[str]:
        questions = []
        for item in getattr(self.kb, "items", []):
            if getattr(item, "product_id", "") != product.id:
                continue
            if item.question and item.question not in questions:
                questions.append(item.question)
            if len(questions) >= limit:
                break
        return questions or self.kb.popular_questions(limit)

    def _from_product_query(self, query: str, retrieval_query: str, product, redactions: int) -> ChatResponse:
        state = "在售" if product.on_shelf else "已下架"
        price = f"{product.price:.2f}".rstrip("0").rstrip(".")
        answer = (
            f"「{product.name}」当前售价 ¥{price}，库存 {product.stock} 件，状态：{state}。\n"
            f"{product.description}\n\n"
            "想了解更详细的参数、发货或退换，可以继续问我。"
        )
        return ChatResponse(
            query=query,
            retrieval_query=retrieval_query,
            answer=answer,
            matched=True,
            source="product",
            question=f"{product.name} · 商品信息",
            category="商品咨询",
            confidence=0.66,
            suggestions=self._product_suggestions(product),
            redactions=redactions,
            product=product.card(),
            image=product.image,
        )

    def _fallback(
        self,
        q: str,
        retrieval_query: str,
        source: str,
        redactions: int = 0,
    ) -> ChatResponse:
        return ChatResponse(
            query=q,
            retrieval_query=retrieval_query,
            answer=self.settings.fallback_text,
            matched=False,
            source=source,
            needs_human=True,
            suggestions=self.kb.popular_questions(3),
            redactions=redactions,
        )

    def _with_context(self, query: str, history: list[tuple[str, str]]) -> str:
        """短指代问句拼接上一轮问题，提高“那运费呢”这类追问的召回率。"""
        if not history or self.settings.context_max_turns <= 0:
            return query
        if len(query) > 12 or not any(word in query for word in _REFERENTIAL_WORDS):
            return query
        last_question = history[-self.settings.context_max_turns:][-1][0]
        return f"{query} {last_question}" if last_question != query else query

    def _remember(self, query: str, answer: str, history: list[tuple[str, str]]) -> None:
        history.append((query, answer))
        limit = max(self.settings.context_max_turns, 1) * 2
        if len(history) > limit:
            del history[:-limit]

    # ---- 知识库运维 -------------------------------------------------
    def _save_kb(self) -> None:
        if self._kb_db_mode and self.db is not None:
            self.kb.save_to_db(self.db)
        else:
            self.kb.save(self.kb_path)

    def reload(self) -> None:
        self.kb = KnowledgeBase.from_db(self.db) if self._kb_db_mode and self.db is not None \
            else KnowledgeBase.load(self.kb_path)
        self.matcher.fit(self.kb)
        self.tools.reload()
        self.products.reload()

    def add_knowledge(self, data: dict) -> KnowledgeItem:
        item = KnowledgeItem.from_dict(data)
        self.kb.add(item)
        self._save_kb()
        self.matcher.fit(self.kb)
        return item

    def update_knowledge(self, item_id: str, data: dict) -> KnowledgeItem:
        existing = self.kb.get(item_id)
        if existing is None:
            raise KnowledgeBaseError(f"知识不存在：{item_id}")
        merged = {**existing.to_dict(), **data, "id": item_id}
        item = KnowledgeItem.from_dict(merged)
        self.kb.update(item)
        self._save_kb()
        self.matcher.fit(self.kb)
        return item

    def delete_knowledge(self, item_id: str) -> bool:
        removed = self.kb.remove(item_id)
        if removed:
            self._save_kb()
            self.matcher.fit(self.kb)
        return removed

    def list_knowledge(self) -> list[dict]:
        return [item.to_dict() for item in self.kb.items]

    def apply_settings(self, data: dict) -> Settings:
        """保存配置并让当前检索器立即使用新参数。"""
        self.settings = save_settings(data, self.config_path)
        self.matcher = Matcher(self.settings)
        self.matcher.fit(self.kb)
        self._small_talk = {
            normalize_text(k): v for k, v in self.settings.small_talk.items()
        }
        return self.settings

    def clear_history(self, session_id: str | None = None) -> None:
        if session_id is None:
            self.history.clear()
            self._clear_pending("__default__")
        else:
            self.sessions.pop(session_id, None)
            self._clear_pending(session_id)

    def clear_all_sessions(self) -> None:
        self.history.clear()
        self.sessions.clear()
        with self._pending_lock:
            self._pending.clear()

    @property
    def kb_error_type(self) -> type[KnowledgeBaseError]:
        """便于调用方捕获知识库内容错误，无需直接 import 内部模块。"""
        return KnowledgeBaseError
