# ============================================================
# 意图路由：把用户输入分流到 FAQ、订单/退款/发票工具、人工工单
# 纯规则实现，不依赖模型；未命中任何业务意图时回落到原有 FAQ 链路
# ============================================================
from __future__ import annotations

import re
from dataclasses import dataclass, field

from matcher import normalize_text

HANDOFF_WORDS = ("转人工", "人工客服", "找人工", "要人工", "接人工", "真人客服", "人工处理")
HANDOFF_EXCLUDE = ("时间", "几点", "电话", "热线", "工作时间", "多久")
COMPLAINT_WORDS = ("投诉", "举报", "差评", "曝光", "欺诈")
CANCEL_WORDS = ("取消", "算了", "不用了", "不查了", "退出")
CONFIRM_WORDS = ("确认", "确定", "是的", "没错", "同意", "执行", "可以", "好的")

STATUS_STRONG = (
    "我的订单", "订单状态", "订单进度", "订单到哪", "订单查询",
    "退款进度", "退款到哪", "我的退款", "退到哪了", "退款查询", "退款状态",
    "发票状态", "我的发票", "发票进度", "发票查询",
)
GENERAL_STRONG = ("查订单", "查单", "开发票", "要发票")
FAQ_MARKERS = ("如何", "怎么", "怎样", "流程", "政策", "规则", "需要什么")
ORDER_LIST_WORDS = (
    "我的订单", "订单列表", "全部订单", "所有订单", "购买记录",
    "订单记录", "我买的东西", "我的购买", "查我的订单", "看看我的订单",
)
CART_WORDS = ("购物车", "我的购物车", "看看购物车", "购物车有什么")
# 注意顺序：更具体的动作（删除/确认收货）放在“取消/退款”等宽泛词之前
ORDER_ACTIONS = (
    ("delete", ("删除订单", "删掉订单", "删除该订单")),
    ("confirm", ("确认收货", "确认收到", "收到货了", "已经收到", "已签收")),
    ("cancel", ("取消订单", "取消购买", "不想要了", "不要了", "退订")),
    ("refund_request", ("申请退款", "我要退款", "申请售后", "申请退货", "退款申请")),
    ("invoice_request", ("开发票", "开具发票", "要发票", "申请开票", "申请发票", "发票申请")),
    ("pay", ("支付订单", "去支付", "立即支付")),
)
ACTION_QUERY_MARKERS = ("进度", "状态", "到哪", "多久", "怎么查", "查询")

ORDER_ID_RE = re.compile(r"(?<![0-9A-Za-z])([A-Za-z]{0,4}[-_ ]?\d{8,20})(?![0-9A-Za-z])")
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


@dataclass
class IntentResult:
    name: str                       # faq / order / refund / invoice / handoff / complaint
    confidence: float
    slots: dict[str, str] = field(default_factory=dict)
    matched_by: str = "default"


def extract_order_id(text: str) -> str | None:
    """从文本中提取订单号；11 位手机号不会被误判为订单号。"""
    for match in ORDER_ID_RE.finditer(str(text)):
        raw = match.group(1)
        digits = re.sub(r"\D", "", raw)
        if not digits or len(digits) < 8:
            continue
        if len(digits) == 11 and PHONE_RE.match(digits):
            continue
        canonical = re.sub(r"[-_ ]", "", raw).upper()
        if canonical.startswith("ORDER"):
            canonical = canonical[5:]
        elif canonical.startswith("ORD") and canonical[3:].isdigit():
            canonical = canonical[3:]
        if len(canonical) >= 8:
            return canonical
    return None


def is_cancel(text: str) -> bool:
    q = normalize_text(text)
    return any(word in q for word in CANCEL_WORDS)


def _has_faq_marker(q: str) -> bool:
    return any(word in q for word in FAQ_MARKERS)


def is_confirm(text: str) -> bool:
    q = normalize_text(text)
    if not q:
        return False
    # “不确认 / 不确定”是拒绝，不能因为包含“确认”就当成同意
    if any(word in q for word in ("不确认", "不确定", "先不", "不要")):
        return False
    # “确认取消”这类既含确认又含取消的说法，以确认为准
    if any(word in q for word in CONFIRM_WORDS):
        return True
    return q in ("是", "嗯", "好", "可以")


def _action_for(q: str) -> str | None:
    for action, words in ORDER_ACTIONS:
        if any(word in q for word in words):
            return action
    return None


def classify(text: str) -> IntentResult:
    """规则分流；业务意图需要强特征词或订单号，避免抢走 FAQ 问题。"""
    raw = str(text).strip()
    q = normalize_text(raw)
    order_id = extract_order_id(raw)
    slots = {"order_id": order_id} if order_id else {}

    if any(word in q for word in HANDOFF_WORDS) and not any(word in q for word in HANDOFF_EXCLUDE):
        return IntentResult("handoff", 0.99, slots, "handoff_keyword")
    if any(word in q for word in COMPLAINT_WORDS):
        return IntentResult("complaint", 0.9, slots, "complaint_keyword")

    has_refund_word = any(word in q for word in ("退款", "退钱", "退到"))
    has_invoice_word = "发票" in q

    action = _action_for(q)
    if action:
        # “申请退款进度”“如何开发票”这类是在问规则或进度，不是执行动作
        asks_progress = any(word in q for word in ACTION_QUERY_MARKERS)
        if action in ("refund_request", "invoice_request") and asks_progress:
            action = None
        elif not order_id and _has_faq_marker(q):
            action = None
    if action:
        return IntentResult(action, 0.92, slots, "order_action")

    if any(word in q for word in ORDER_LIST_WORDS):
        return IntentResult("orders", 0.85, {}, "order_list")
    if any(word in q for word in CART_WORDS) and not _has_faq_marker(q):
        return IntentResult("cart", 0.8, {}, "cart_keyword")

    if order_id:
        if has_invoice_word:
            return IntentResult("invoice", 0.95, slots, "order_id+invoice")
        if has_refund_word:
            return IntentResult("refund", 0.95, slots, "order_id+refund")
        return IntentResult("order", 0.95, slots, "order_id")

    # 带“进度/状态/我的”等强业务特征时优先于“怎么/如何”，
    # 例如“退款进度怎么查”应走工具，而“如何开发票”仍是 FAQ。
    if any(word in q for word in STATUS_STRONG):
        if "发票" in q:
            return IntentResult("invoice", 0.85, slots, "invoice_status")
        if any(word in q for word in ("退款", "退钱", "退到")):
            return IntentResult("refund", 0.85, slots, "refund_status")
        return IntentResult("order", 0.85, slots, "order_status")

    if _has_faq_marker(q):
        return IntentResult("faq", 0.0, {}, "faq_marker")

    if any(word in q for word in GENERAL_STRONG):
        if "发票" in q:
            return IntentResult("invoice", 0.8, slots, "invoice_keyword")
        if any(word in q for word in ("退款", "退钱")):
            return IntentResult("refund", 0.8, slots, "refund_keyword")
        return IntentResult("order", 0.8, slots, "order_keyword")

    return IntentResult("faq", 0.0, {}, "default")
