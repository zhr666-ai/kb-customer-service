"""商品目录：默认读写 SQLite，显式 path 时保持只读 JSON 模式。

支持商品的增删改查；编号、价格、库存、图片、上下架状态都会校验。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PRODUCT_PATH = Path(__file__).resolve().parent / "data" / "products.json"
PLACEHOLDER_IMAGE = "assets/products/placeholder.svg"
_ID_PATTERN = re.compile(r"^P(\d+)$", re.IGNORECASE)


class ProductError(ValueError):
    """商品数据不可用或输入不合法时抛出。"""


@dataclass(frozen=True)
class Product:
    id: str
    name: str
    category: str
    price: float
    stock: int
    description: str
    image: str
    on_shelf: bool
    created_at: str

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "price": round(self.price, 2),
            "stock": self.stock,
            "description": self.description,
            "image": self.image,
            "on_shelf": self.on_shelf,
            "created_at": self.created_at,
        }

    def card(self) -> dict:
        """聊天商品卡使用的精简字段。"""
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "price": round(self.price, 2),
            "stock": self.stock,
            "description": self.description,
            "image": self.image,
            "on_shelf": self.on_shelf,
        }

    @classmethod
    def from_dict(cls, raw: object) -> "Product":
        if not isinstance(raw, dict):
            raise ProductError("商品条目必须是 JSON 对象")

        def text(key: str, label: str, limit: int = 200) -> str:
            value = raw.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ProductError(f"商品字段 {label} 必须是非空字符串")
            value = value.strip()
            if len(value) > limit:
                raise ProductError(f"商品字段 {label} 不能超过 {limit} 个字符")
            return value

        price = raw.get("price")
        if isinstance(price, bool) or not isinstance(price, (int, float)) or price < 0:
            raise ProductError("商品字段 价格 必须是非负数字")
        stock = raw.get("stock")
        if isinstance(stock, bool) or not isinstance(stock, int) or stock < 0:
            raise ProductError("商品字段 库存 必须是非负整数")
        on_shelf = raw.get("on_shelf")
        if not isinstance(on_shelf, bool):
            raise ProductError("商品字段 上下架状态 必须是布尔值")

        return cls(
            id=text("id", "编号", 32),
            name=text("name", "名称", 80),
            category=text("category", "分类", 24),
            price=float(price),
            stock=stock,
            description=text("description", "描述", 1000),
            image=text("image", "图片", 300),
            on_shelf=on_shelf,
            created_at=text("created_at", "创建时间", 40),
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value, label: str, limit: int, required: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ProductError(f"商品字段 {label} 必须是字符串")
    value = value.strip()
    if required and not value:
        raise ProductError(f"商品字段 {label} 不能为空")
    if len(value) > limit:
        raise ProductError(f"商品字段 {label} 不能超过 {limit} 个字符")
    return value


def _number(value, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProductError(f"商品字段 {label} 必须是数字")
    if value < 0:
        raise ProductError(f"商品字段 {label} 不能为负")
    return round(float(value), 2)


def _integer(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProductError(f"商品字段 {label} 必须是非负整数")
    return int(value)


class ProductCatalog:
    """商品目录，按创建时间倒序返回；db 模式支持写操作。"""

    def __init__(self, path: str | Path | None = None, db=None) -> None:
        self.db = None
        self.path: Path | None = None
        self._items: tuple[Product, ...] = ()
        if db is not None and path is None:
            self.db = db
        else:
            self.path = Path(path) if path is not None else DEFAULT_PRODUCT_PATH
        self.reload()

    # ---- 读取 ------------------------------------------------------
    def reload(self) -> None:
        if self.db is not None:
            rows = self.db.query(
                "SELECT id, name, category, price, stock, description, image,"
                " on_shelf, created_at FROM products ORDER BY created_at DESC"
            )
            items = [
                Product(
                    id=row["id"],
                    name=row["name"],
                    category=row["category"],
                    price=float(row["price"]),
                    stock=int(row["stock"]),
                    description=row["description"],
                    image=row["image"],
                    on_shelf=bool(row["on_shelf"]),
                    created_at=row["created_at"],
                )
                for row in rows
            ]
            self._items = tuple(items)
            return

        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ProductError(f"商品数据文件不存在：{self.path}") from exc
        except OSError as exc:
            raise ProductError(f"读取商品数据失败：{exc}") from exc
        except json.JSONDecodeError as exc:
            raise ProductError(f"商品数据 JSON 解析失败：第 {exc.lineno} 行第 {exc.colno} 列") from exc

        if not isinstance(raw, list):
            raise ProductError("商品数据根节点必须是数组")

        items: list[Product] = []
        seen: set[str] = set()
        for entry in raw:
            product = Product.from_dict(entry)
            if product.id in seen:
                raise ProductError(f"商品编号重复：{product.id}")
            seen.add(product.id)
            items.append(product)
        items.sort(key=lambda item: item.created_at, reverse=True)
        self._items = tuple(items)

    @property
    def items(self) -> tuple[Product, ...]:
        return self._items

    def list(self) -> list[dict]:
        return [item.to_dict() for item in self._items]

    def get(self, product_id: str) -> Product | None:
        wanted = (product_id or "").strip().upper()
        for item in self._items:
            if item.id.upper() == wanted:
                return item
        return None

    def categories(self) -> list[str]:
        return sorted({item.category for item in self._items})

    def find_by_name(self, text: str) -> Product | None:
        query = (text or "").casefold()
        best: Product | None = None
        for item in self._items:
            name = item.name.casefold()
            if name and name in query:
                if best is None or len(item.name) > len(best.name):
                    best = item
        return best

    # ---- 写入（仅 SQLite 模式） ------------------------------------
    def _require_db(self) -> None:
        if self.db is None:
            raise ProductError("当前商品目录为只读 JSON 模式，无法写入")

    def _next_id(self) -> str:
        numbers = []
        for item in self._items:
            match = _ID_PATTERN.match(item.id)
            if match:
                numbers.append(int(match.group(1)))
        return f"P{max(numbers) + 1 if numbers else 1001}"

    def _normalize(self, payload: dict, existing: Product | None = None) -> Product:
        if not isinstance(payload, dict):
            raise ProductError("商品数据必须是对象")
        product_id = _text(
            payload.get("id") if payload.get("id") not in (None, "") else (
                existing.id if existing else self._next_id()
            ),
            "编号", 32,
        )
        if not _ID_PATTERN.match(product_id):
            raise ProductError("商品编号需形如 P1001")
        return Product(
            id=product_id.upper(),
            name=_text(payload.get("name", existing.name if existing else ""), "名称", 80),
            category=_text(
                payload.get("category", existing.category if existing else ""),
                "分类", 24,
            ),
            price=_number(
                payload.get("price", existing.price if existing else 0), "价格"
            ),
            stock=_integer(
                payload.get("stock", existing.stock if existing else 0), "库存"
            ),
            description=_text(
                payload.get("description", existing.description if existing else ""),
                "描述", 1000, required=False,
            ),
            image=_text(
                payload.get("image", existing.image if existing else PLACEHOLDER_IMAGE),
                "图片", 300,
            ),
            on_shelf=bool(payload.get("on_shelf", existing.on_shelf if existing else True)),
            created_at=existing.created_at if existing else _now_iso(),
        )

    def create(self, payload: dict) -> dict:
        self._require_db()
        product = self._normalize(payload)
        if self.get(product.id):
            raise ProductError(f"商品编号已存在：{product.id}")
        self.db.execute(
            "INSERT INTO products(id, name, category, price, stock, description, image,"
            " on_shelf, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                product.id, product.name, product.category, product.price, product.stock,
                product.description, product.image, 1 if product.on_shelf else 0,
                product.created_at, _now_iso(),
            ),
        )
        self.reload()
        return product.to_dict()

    def update(self, product_id: str, payload: dict) -> dict:
        self._require_db()
        existing = self.get(product_id)
        if existing is None:
            raise ProductError(f"商品不存在：{product_id}")
        product = self._normalize(payload, existing=existing)
        if product.id != existing.id and self.get(product.id):
            raise ProductError(f"商品编号已存在：{product.id}")
        self.db.execute(
            "UPDATE products SET id=?, name=?, category=?, price=?, stock=?, description=?,"
            " image=?, on_shelf=?, updated_at=? WHERE id=?",
            (
                product.id, product.name, product.category, product.price, product.stock,
                product.description, product.image, 1 if product.on_shelf else 0,
                _now_iso(), existing.id,
            ),
        )
        self.reload()
        return product.to_dict()

    def delete(self, product_id: str) -> bool:
        self._require_db()
        existing = self.get(product_id)
        if existing is None:
            return False
        self.db.execute("DELETE FROM products WHERE id = ?", (existing.id,))
        self.reload()
        return True
