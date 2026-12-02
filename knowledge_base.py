# ============================================================
# 知识库数据结构：FAQ 条目 + JSON 持久化 + 增删改查
# 数据文件默认位于本子文件夹的 data/faq.json，不触碰项目其他目录
# ============================================================
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from config import DEFAULT_KB_PATH


class KnowledgeBaseError(ValueError):
    """知识库内容不合法时的可预期异常。"""


def _string_list(value, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise KnowledgeBaseError(f"{field_name} 必须是非空字符串数组")
    return [v.strip() for v in value]


@dataclass
class KnowledgeItem:
    """一条客服知识。id 缺省时按标准问法生成稳定短哈希。"""

    question: str
    answer: str
    id: str = ""
    aliases: list[str] = field(default_factory=list)
    category: str = "通用"
    keywords: list[str] = field(default_factory=list)
    image: str = ""
    product_id: str = ""
    priority: int = 0
    enabled: bool = True
    updated_at: str = ""

    def __post_init__(self) -> None:
        self.question = str(self.question).strip()
        self.answer = str(self.answer).strip()
        self.category = str(self.category).strip() or "通用"
        self.aliases = _string_list(self.aliases, "aliases")
        self.keywords = _string_list(self.keywords, "keywords")
        self.image = str(self.image or "").strip()
        self.product_id = str(self.product_id or "").strip()
        if not self.question:
            raise KnowledgeBaseError("question 不能为空")
        if not self.answer:
            raise KnowledgeBaseError("answer 不能为空")
        if not isinstance(self.priority, int):
            raise KnowledgeBaseError("priority 必须是整数")
        self.id = str(self.id).strip() or hashlib.sha1(
            self.question.encode("utf-8")
        ).hexdigest()[:10]
        self.updated_at = self.updated_at or datetime.now(timezone.utc).isoformat(timespec="seconds")

    @classmethod
    def from_dict(cls, data: dict) -> "KnowledgeItem":
        if not isinstance(data, dict):
            raise KnowledgeBaseError("知识条目必须是 JSON 对象")
        required = ("question", "answer")
        for key in required:
            if key not in data:
                raise KnowledgeBaseError(f"知识条目缺少字段：{key}")
        allowed = {f for f in cls.__dataclass_fields__}
        clean = {k: v for k, v in data.items() if k in allowed}
        return cls(**clean)

    def to_dict(self) -> dict:
        return asdict(self)


class KnowledgeBase:
    """内存知识库；所有写操作都显式 save() 后才落盘。"""

    def __init__(self, items: list[KnowledgeItem] | None = None) -> None:
        self.items: list[KnowledgeItem] = list(items or [])

    @classmethod
    def load(cls, path: str | Path | None = None) -> "KnowledgeBase":
        target = Path(path) if path else DEFAULT_KB_PATH
        if not target.is_file():
            raise KnowledgeBaseError(f"知识库文件不存在：{target}")
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise KnowledgeBaseError(f"知识库读取失败：{target}（{exc}）") from exc
        raw_items = payload.get("items", []) if isinstance(payload, dict) else payload
        if not isinstance(raw_items, list):
            raise KnowledgeBaseError("知识库 items 必须是数组")
        items = []
        seen: set[str] = set()
        for index, raw in enumerate(raw_items, 1):
            try:
                item = KnowledgeItem.from_dict(raw)
            except KnowledgeBaseError as exc:
                raise KnowledgeBaseError(f"第 {index} 条知识无效：{exc}") from exc
            if item.id in seen:
                raise KnowledgeBaseError(f"知识 id 重复：{item.id}")
            seen.add(item.id)
            items.append(item)
        return cls(items)

    @classmethod
    def from_db(cls, db) -> "KnowledgeBase":
        rows = db.query(
            "SELECT id, question, answer, aliases, category, keywords, image, product_id,"
            " priority, enabled, updated_at FROM knowledge ORDER BY rowid"
        )
        items: list[KnowledgeItem] = []
        for row in rows:
            try:
                items.append(KnowledgeItem(
                    id=row["id"],
                    question=row["question"],
                    answer=row["answer"],
                    aliases=json.loads(row["aliases"] or "[]"),
                    category=row["category"],
                    keywords=json.loads(row["keywords"] or "[]"),
                    image=row["image"] or "",
                    product_id=row["product_id"] or "",
                    priority=int(row["priority"] or 0),
                    enabled=bool(row["enabled"]),
                    updated_at=row["updated_at"] or "",
                ))
            except (ValueError, KnowledgeBaseError):
                continue
        return cls(items)

    def save_to_db(self, db) -> None:
        rows = [
            (
                item.id,
                item.question,
                item.answer,
                json.dumps(item.aliases, ensure_ascii=False),
                item.category,
                json.dumps(item.keywords, ensure_ascii=False),
                item.image,
                item.product_id,
                int(item.priority),
                1 if item.enabled else 0,
                item.updated_at,
            )
            for item in self.items
        ]
        with db.transaction() as conn:
            conn.execute("DELETE FROM knowledge")
            conn.executemany(
                "INSERT INTO knowledge(id, question, answer, aliases, category, keywords,"
                " image, product_id, priority, enabled, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )

    def save(self, path: str | Path | None = None) -> Path:
        target = Path(path) if path else DEFAULT_KB_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "items": [item.to_dict() for item in self.items],
        }
        data = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        tmp = target.with_name(target.name + ".tmp")
        try:
            tmp.write_text(data, encoding="utf-8")
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
        return target

    def get(self, item_id: str) -> KnowledgeItem | None:
        for item in self.items:
            if item.id == item_id:
                return item
        return None

    def add(self, item: KnowledgeItem) -> KnowledgeItem:
        if self.get(item.id):
            raise KnowledgeBaseError(f"知识 id 已存在：{item.id}")
        self.items.append(item)
        return item

    def update(self, item: KnowledgeItem) -> None:
        for index, existing in enumerate(self.items):
            if existing.id == item.id:
                item.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
                self.items[index] = item
                return
        raise KnowledgeBaseError(f"知识不存在：{item.id}")

    def remove(self, item_id: str) -> bool:
        before = len(self.items)
        self.items = [item for item in self.items if item.id != item_id]
        return len(self.items) != before

    def enabled_items(self) -> list[KnowledgeItem]:
        return [item for item in self.items if item.enabled]

    def categories(self) -> list[str]:
        return sorted({item.category for item in self.enabled_items()})

    def popular_questions(self, limit: int = 3) -> list[str]:
        ranked = sorted(self.enabled_items(), key=lambda item: (-item.priority, item.question))
        return [item.question for item in ranked[:limit]]
