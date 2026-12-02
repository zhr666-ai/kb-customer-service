# ============================================================
# 客服服务：把「知识库 → 匹配 → 回答/兜底 → 会话上下文」串成一条链
# 对外只暴露 CustomerService.chat(query, session_id=None) -> ChatResponse
# 新增：意图路由、业务工具、转人工工单、PII 与注入护栏
# ============================================================
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from config import DEFAULT_CONFIG_PATH, DEFAULT_KB_PATH, Settings, load_settings, save_settings
from guardrails import apply_answer_guard, detect_injection, mask_pii
from handoff import HandoffError, TicketStore
from intent import IntentResult, classify as classify_intent, extract_order_id, is_cancel
from knowledge_base import KnowledgeBase, KnowledgeItem, KnowledgeBaseError
from llm import default_rewriter
from matcher import MatchResult, Matcher, normalize_text
from metrics import MetricsStore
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
        self.tools = BusinessTools(orders_path)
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

    # ---- 主链路 ----------------------------------------------------
    def _history_for(self, session_id: str | None) -> list[tuple[str, str]]:
        if session_id is None:
            return self.history
        return self.sessions.setdefault(session_id, [])

    @staticmethod
    def _session_key(session_id: str | None) -> str:
        return session_id or "__default__"

    def chat(self, query: str, session_id: str | None = None, username: str = "") -> ChatResponse:
        response = self._chat(query, session_id)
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
                        "llm_used": response.llm_used,
                    },
                )
            except Exception:  # noqa: BLE001 - 归档失败不影响问答
                pass
        return response

    def _chat(self, query: str, session_id: str | None = None) -> ChatResponse:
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

        pending_response = self._handle_pending(raw, session_key, redactions)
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

        if intent.name in TOOL_LABELS:
            if not intent.slots.get("order_id"):
                response = self._ask_order_id(raw, retrieval_query, session_key, intent, redactions)
            else:
                response = self._run_tool(raw, retrieval_query, intent, redactions)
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
        self._set_pending(session_key, {"intent": intent.name, "attempts": 0, "created_at": time.time()})
        label = {"order": "订单", "refund": "退款", "invoice": "发票"}.get(intent.name, "业务")
        return ChatResponse(
            query=query,
            retrieval_query=retrieval_query,
            answer=f"好的，请提供订单号（例如 20261201001），我帮您查询{label}信息。",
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
    ) -> ChatResponse:
        try:
            result = self.tools.execute(intent.name, intent.slots)
        except ToolError as exc:
            needs_human = exc.code in ("data_unavailable", "order_not_found")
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
        )

    def _handle_pending(self, query: str, session_key: str, redactions: int) -> ChatResponse | None:
        pending = self._get_pending(session_key)
        if pending is None:
            return None

        if is_cancel(query):
            self._clear_pending(session_key)
            return ChatResponse(
                query=query,
                retrieval_query=query,
                answer="已取消本次查询。还有其他问题需要帮忙吗？",
                matched=False,
                source="tool",
                intent=pending["intent"],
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
                    intent=pending["intent"],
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
                intent=pending["intent"],
                pending_slot="order_id",
                suggestions=["转人工"],
                redactions=redactions,
            )

        self._clear_pending(session_key)
        intent = IntentResult(pending["intent"], 0.95, {"order_id": order_id}, "pending_slot")
        return self._run_tool(query, query, intent, redactions)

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
