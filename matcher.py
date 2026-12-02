# ============================================================
# 问题检索与匹配：中文 n-gram + BM25 + 标准问法/别名精确加分
# 纯标准库实现，不依赖向量模型、不联网、不需要 API Key
# ============================================================
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from config import Settings
from knowledge_base import KnowledgeBase, KnowledgeItem

_TOKEN_RE = re.compile(r"[a-z0-9-]+|[\u3400-\u9fff]+")
_PUNCT_RE = re.compile(r"[\s，。！？；：、,.!?;:()（）\[\]【】\"'“”‘’\-_]+")

# 疑问词/语气词信息量低，且普遍出现在各条 FAQ 中。
# 只在查询侧过滤，避免无关问题靠“怎么/如何”拿到虚高分。
_STOPWORDS = {
    "怎么", "如何", "什么", "怎样", "怎么样", "可以", "是否", "需要",
    "请问", "我要", "一下", "这个", "那个", "多少", "吗", "呢", "吧", "啊",
}


def normalize_text(text: str) -> str:
    """去掉标点与空白，用于标准问法/别名的精确比较。"""
    return _PUNCT_RE.sub("", str(text)).lower()


def tokenize(
    text: str,
    ngrams: tuple[int, ...] = (1, 2, 3),
    single_char_weight: float = 0.35,
) -> Counter[str]:
    """英文/数字整词 + 中文 1/2/3-gram；单字 gram 降权降噪。"""
    result: Counter[str] = Counter()
    for word in _TOKEN_RE.findall(str(text).lower()):
        if word.isascii():
            result[word] += 1.0
            continue
        for n in ngrams:
            if n > len(word):
                continue
            for i in range(len(word) - n + 1):
                gram = word[i:i + n]
                result[gram] += single_char_weight if n == 1 else 1.0
    return result


@dataclass(frozen=True)
class MatchResult:
    item: KnowledgeItem
    score: float
    confidence: float
    matched_terms: tuple[str, ...]
    matched_by: tuple[str, ...]

    @property
    def answer(self) -> str:
        return self.item.answer

    def as_dict(self) -> dict:
        return {
            "id": self.item.id,
            "question": self.item.question,
            "category": self.item.category,
            "score": round(self.score, 4),
            "confidence": round(self.confidence, 4),
            "matched_by": list(self.matched_by),
        }


@dataclass
class _IndexedDoc:
    item: KnowledgeItem
    tf: Counter[str]
    length: float
    norms: tuple[str, ...]


class Matcher:
    """可反复 fit 的检索器；知识库变化后由客服服务重新 fit。"""

    K1 = 1.5
    B = 0.75

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        self._docs: list[_IndexedDoc] = []
        self._idf: dict[str, float] = {}
        self._avgdl = 0.0

    def fit(self, kb: KnowledgeBase) -> None:
        docs: list[_IndexedDoc] = []
        for item in kb.enabled_items():
            tf = Counter()
            for text, weight in (
                (item.question, 3.0),
                *((alias, 2.0) for alias in item.aliases),
                *((keyword, 1.5) for keyword in item.keywords),
                (item.category, 1.0),
            ):
                for term, freq in tokenize(
                    text, self.settings.chinese_ngrams, self.settings.single_char_weight
                ).items():
                    tf[term] += freq * weight
            norms = tuple(
                normalize_text(v) for v in (item.question, *item.aliases) if normalize_text(v)
            )
            docs.append(_IndexedDoc(item=item, tf=tf, length=sum(tf.values()), norms=norms))

        self._docs = docs
        if not docs:
            self._idf = {}
            self._avgdl = 0.0
            return

        self._avgdl = sum(doc.length for doc in docs) / len(docs)
        df: Counter[str] = Counter()
        for doc in docs:
            df.update(doc.tf.keys())
        n = len(docs)
        self._idf = {
            term: math.log(1.0 + (n - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def match(self, query: str, top_k: int | None = None) -> list[MatchResult]:
        q = str(query).strip()
        if not q or not self._docs:
            return []
        # 先剥掉疑问词/口头语，再切词：只过滤完整 token 仍会残留
        # “怎么/么样”这类子串，让“今天天气怎么样”误命中商品问答。
        clean_query = q
        for word in sorted(_STOPWORDS, key=len, reverse=True):
            clean_query = clean_query.replace(word, " ")
        qtf = tokenize(clean_query, self.settings.chinese_ngrams, self.settings.single_char_weight)
        # 查询侧丢弃疑问词和中文单字：单字 gram 几乎不携带区分度，
        # 却会让无关问题靠“怎/么/呢”拿到虚高分数。
        qtf = Counter({
            term: freq for term, freq in qtf.items()
            if term not in _STOPWORDS and not (len(term) == 1 and not term.isascii())
        })
        if not qtf:
            return []
        qnorm = normalize_text(q)
        # 查询覆盖度：只靠“配方”“影响”这类单个通用词命中的长问句，
        # 主题词（量子、奶茶）完全没被知识条目覆盖，应判为无关。
        q_units = re.findall(r"[a-z0-9-]+|[\u3400-\u9fff]", qnorm)
        results: list[MatchResult] = []

        for doc in self._docs:
            score = self._bm25(qtf, doc)
            if score <= 0 and not doc.norms:
                continue

            if len(q_units) >= 4:
                covered = sum(1 for unit in q_units if unit in doc.tf)
                if covered / len(q_units) < 0.45:
                    continue

            matched_by: list[str] = ["bm25"] if score > 0 else []
            if qnorm and any(qnorm == norm for norm in doc.norms):
                score += self.settings.exact_bonus
                matched_by.append("exact")
            elif qnorm and len(qnorm) >= 3 and any(
                qnorm in norm or (len(norm) >= 3 and norm in qnorm) for norm in doc.norms
            ):
                score += self.settings.contains_bonus
                matched_by.append("contains")

            keyword_tokens = Counter()
            for keyword in doc.item.keywords:
                keyword_tokens.update(
                    tokenize(keyword, self.settings.chinese_ngrams, self.settings.single_char_weight)
                )
            if keyword_tokens:
                overlap = sum(min(qtf[term], freq) for term, freq in keyword_tokens.items())
                coverage = min(overlap / sum(keyword_tokens.values()), 1.0)
                score += self.settings.keyword_bonus * coverage
                if coverage > 0:
                    matched_by.append("keyword")

            if score < self.settings.min_score:
                continue
            confidence = score / (score + 1.0)
            matched_terms = tuple(
                sorted((term for term in qtf if term in doc.tf), key=lambda t: (-qtf[t], t))[:8]
            )
            results.append(MatchResult(
                item=doc.item,
                score=round(score, 6),
                confidence=round(confidence, 6),
                matched_terms=matched_terms,
                matched_by=tuple(matched_by),
            ))

        results.sort(key=lambda r: (-r.score, -r.item.priority, r.item.id))
        return results[:top_k or self.settings.top_k]

    def _bm25(self, qtf: Counter[str], doc: _IndexedDoc) -> float:
        dl = doc.length or 1.0
        score = 0.0
        for term, qf in qtf.items():
            freq = doc.tf.get(term, 0.0)
            if not freq or term not in self._idf:
                continue
            denom = freq + self.K1 * (1.0 - self.B + self.B * dl / (self._avgdl or 1.0))
            score += self._idf[term] * (freq * (self.K1 + 1.0)) / denom * min(qf, 3)
        return score
