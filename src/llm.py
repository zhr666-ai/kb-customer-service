# ============================================================
# 大模型润色层（可选）
#
# 设计原则是“检索 + 改写”，不是让模型自由发挥：
#   1. 只对已经命中知识库的回答做口语化改写；
#   2. 提示词禁止新增事实，输出再做数字一致性校验；
#   3. 任何失败、超时、无 Key 都回退到规则答案。
#
# 通过环境变量配置（兼容 OpenAI Chat Completions 协议）：
#   KB_LLM_API_KEY   必填，没有则视为未启用
#   KB_LLM_BASE_URL  默认 https://api.openai.com/v1
#   KB_LLM_MODEL     默认 gpt-4o-mini
# ============================================================
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import urllib.error
import urllib.request
from collections import OrderedDict

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_BAD_PREFIXES = (
    "根据知识库", "根据提供的", "作为一个AI", "作为AI", "以下是", "答案：",
)

SYSTEM_PROMPT = (
    "你是电商客服知识库的润色助手。只能依据给出的【知识库答案】和【补充资料】作答，"
    "不得新增、修改或推测任何事实，尤其是价格、库存、发货时效、退款比例、优惠力度和售后政策。"
    "把答案改写得自然、口语、简洁，最多三句话，不用列表，不用 emoji，不称呼“亲”。"
    "如果原答案已经清楚，可以只做轻微调整。只输出回答正文，不要解释你的改写过程。"
)


class LLMRewriter:
    """线程安全的轻量客户端，带结果缓存与事实一致性校验。"""

    def __init__(self) -> None:
        self.api_key = os.environ.get("KB_LLM_API_KEY", "").strip()
        self.base_url = (
            os.environ.get("KB_LLM_BASE_URL", "").strip() or "https://api.openai.com/v1"
        ).rstrip("/")
        self.model = (
            os.environ.get("KB_LLM_MODEL", "").strip() or "gpt-4o-mini"
        )
        self._cache: OrderedDict[str, str] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def status(self) -> dict:
        return {
            "configured": self.available,
            "model": self.model,
            "base_url": self.base_url,
        }

    # ---- 对外 ------------------------------------------------------
    def rewrite(
        self,
        question: str,
        answer: str,
        context: str = "",
        product: dict | None = None,
    ) -> str | None:
        if not self.available or not answer.strip():
            return None
        key = hashlib.sha1(
            f"{self.model}|{question}|{answer}|{context}".encode("utf-8")
        ).hexdigest()
        with self._lock:
            cached = self._cache.get(key)
            if cached:
                self._cache.move_to_end(key)
                return cached

        payload = {
            "model": self.model,
            "temperature": 0.25,
            "max_tokens": 420,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": self._user_prompt(question, answer, context, product)},
            ],
        }
        try:
            request = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=10) as response:
                body = json.loads(response.read().decode("utf-8"))
            text = (
                body.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
            )
        except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError):
            return None

        cleaned = self._clean(text)
        if not cleaned or not self._fact_safe(cleaned, question, answer, context, product):
            return None
        with self._lock:
            self._cache[key] = cleaned
            while len(self._cache) > 256:
                self._cache.popitem(last=False)
        return cleaned

    # ---- 内部 ------------------------------------------------------
    @staticmethod
    def _user_prompt(question: str, answer: str, context: str, product: dict | None) -> str:
        lines = [f"用户问题：{question}", f"知识库答案：{answer}"]
        if context:
            lines.append(f"补充资料：{context[:600]}")
        if product:
            lines.append(
                "商品资料："
                f"{product.get('name', '')}，价格 {product.get('price', '')} 元，"
                f"库存 {product.get('stock', '')}，状态 "
                f"{'在售' if product.get('on_shelf') else '已下架'}"
            )
        return "\n".join(lines)

    @staticmethod
    def _clean(text: str) -> str:
        text = str(text or "").strip().strip('"').strip("“”").strip()
        text = re.sub(r"^\s*(客服|回答|答复)\s*[：:]\s*", "", text)
        for prefix in _BAD_PREFIXES:
            if text.startswith(prefix):
                text = text[len(prefix):].lstrip("：:，, ")
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        if not 8 <= len(text) <= 420:
            return ""
        return text

    @staticmethod
    def _fact_safe(
        output: str,
        question: str,
        answer: str,
        context: str,
        product: dict | None,
    ) -> bool:
        source = " ".join([question, answer, context])
        if product:
            source += " " + " ".join(str(value) for value in product.values())
        source_numbers = set(_NUMBER.findall(source))
        output_numbers = set(_NUMBER.findall(output))
        # 输出里出现资料中没有的数字，视为模型自行编造，直接回退
        if output_numbers - source_numbers:
            return False
        # 不允许绝对化承诺
        for phrase in ("绝对", "百分百", "一定能", "保证最低", "全网最低"):
            if phrase in output and phrase not in source:
                return False
        return True


_DEFAULT = None
_DEFAULT_LOCK = threading.Lock()


def default_rewriter() -> LLMRewriter:
    global _DEFAULT
    with _DEFAULT_LOCK:
        if _DEFAULT is None:
            _DEFAULT = LLMRewriter()
        return _DEFAULT
