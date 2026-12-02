# ============================================================
# SQLite 数据层
#
# 所有运行时数据（账号、知识、商品、消息、工单、指标、盲区）
# 统一落在 data/app.db。首次启动时把 data/*.json 里的示例数据
# 导入数据库，之后以数据库为准；JSON 仍可作为导入/备份格式。
#
# 仅使用标准库 sqlite3，连接按线程复用，写操作串行化。
# ============================================================
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
DATA_DIR = PACKAGE_DIR / "data"
DEFAULT_DB_PATH = Path(os.environ.get("KB_DB_PATH") or (DATA_DIR / "app.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'user',
    created_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge (
    id          TEXT PRIMARY KEY,
    question    TEXT NOT NULL,
    answer      TEXT NOT NULL,
    aliases     TEXT NOT NULL DEFAULT '[]',
    category    TEXT NOT NULL DEFAULT '通用',
    keywords    TEXT NOT NULL DEFAULT '[]',
    image       TEXT NOT NULL DEFAULT '',
    product_id  TEXT NOT NULL DEFAULT '',
    priority    INTEGER NOT NULL DEFAULT 0,
    enabled     INTEGER NOT NULL DEFAULT 1,
    updated_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS products (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    category    TEXT NOT NULL,
    price       REAL NOT NULL,
    stock       INTEGER NOT NULL,
    description TEXT NOT NULL,
    image       TEXT NOT NULL,
    on_shelf    INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    username   TEXT NOT NULL DEFAULT '',
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    meta       TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cart_items (
    username   TEXT NOT NULL,
    product_id TEXT NOT NULL,
    quantity   INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (username, product_id)
);

CREATE TABLE IF NOT EXISTS orders (
    id                  TEXT PRIMARY KEY,
    username            TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT '待付款',
    amount              REAL NOT NULL DEFAULT 0,
    items               TEXT NOT NULL DEFAULT '[]',
    receiver_name       TEXT NOT NULL DEFAULT '',
    receiver_phone      TEXT NOT NULL DEFAULT '',
    receiver_address    TEXT NOT NULL DEFAULT '',
    payment_method      TEXT NOT NULL DEFAULT '在线支付',
    remark              TEXT NOT NULL DEFAULT '',
    logistics_carrier   TEXT NOT NULL DEFAULT '',
    logistics_no        TEXT NOT NULL DEFAULT '',
    logistics_latest    TEXT NOT NULL DEFAULT '',
    refund_state        TEXT NOT NULL DEFAULT 'none',
    refund_amount       REAL NOT NULL DEFAULT 0,
    refund_reason       TEXT NOT NULL DEFAULT '',
    refund_submitted_at TEXT NOT NULL DEFAULT '',
    refund_reviewed_at  TEXT NOT NULL DEFAULT '',
    invoice_state       TEXT NOT NULL DEFAULT 'not_available',
    invoice_title       TEXT NOT NULL DEFAULT '',
    invoice_type        TEXT NOT NULL DEFAULT '',
    invoice_issued_at   TEXT NOT NULL DEFAULT '',
    legacy              INTEGER NOT NULL DEFAULT 0,
    deleted_at          TEXT NOT NULL DEFAULT '',
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL DEFAULT '',
    paid_at             TEXT NOT NULL DEFAULT '',
    shipped_at          TEXT NOT NULL DEFAULT '',
    completed_at        TEXT NOT NULL DEFAULT '',
    cancelled_at        TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS order_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   TEXT NOT NULL,
    action     TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cart_user ON cart_items(username);
CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(username, created_at);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_order_events_order ON order_events(order_id, id);

CREATE TABLE IF NOT EXISTS tickets (
    id         TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    username   TEXT NOT NULL DEFAULT '',
    reason     TEXT NOT NULL,
    priority   TEXT NOT NULL DEFAULT 'normal',
    status     TEXT NOT NULL DEFAULT 'open',
    transcript TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback (
    id         TEXT PRIMARY KEY,
    session_id TEXT NOT NULL DEFAULT '',
    message_id TEXT NOT NULL DEFAULT '',
    item_id    TEXT NOT NULL DEFAULT '',
    source     TEXT NOT NULL DEFAULT '',
    rating     TEXT NOT NULL,
    comment    TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gaps (
    norm     TEXT PRIMARY KEY,
    query    TEXT NOT NULL,
    count    INTEGER NOT NULL DEFAULT 1,
    first_ts REAL NOT NULL,
    last_ts  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS counters (
    name  TEXT PRIMARY KEY,
    value INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);
CREATE INDEX IF NOT EXISTS idx_tickets_created ON tickets(created_at);
CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at);
CREATE INDEX IF NOT EXISTS idx_products_created ON products(created_at);
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """轻量 SQLite 封装：线程内连接复用，写操作加锁。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._write_lock = threading.RLock()
        self._schema()
        self._seed()

    # ---- 连接与事务 ------------------------------------------------
    def connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    def _schema(self) -> None:
        with self._write_lock:
            conn = self.connection()
            conn.executescript(SCHEMA)
            conn.commit()

    @contextmanager
    def transaction(self):
        with self._write_lock:
            conn = self.connection()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise

    def query(self, sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
        cur = self.connection().execute(sql, tuple(params))
        return cur.fetchall()

    def query_one(self, sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def execute(self, sql: str, params: tuple | list = ()) -> int:
        with self.transaction() as conn:
            cur = conn.execute(sql, tuple(params))
            return cur.lastrowid

    def executemany(self, sql: str, seq) -> None:
        with self.transaction() as conn:
            conn.executemany(sql, list(seq))

    # ---- 通用 ------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.query_one("SELECT value FROM meta WHERE key = ?", (key,))
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def count(self, table: str) -> int:
        allowed = {
            "users", "knowledge", "products", "messages", "tickets", "feedback", "gaps",
            "cart_items", "orders", "order_events",
        }
        if table not in allowed:
            raise ValueError(f"未知数据表：{table}")
        row = self.query_one(f"SELECT COUNT(*) AS n FROM {table}")
        return int(row["n"]) if row else 0

    def stats(self) -> dict:
        return {
            "users": self.count("users"),
            "knowledge": self.count("knowledge"),
            "products": self.count("products"),
            "messages": self.count("messages"),
            "tickets": self.count("tickets"),
            "feedback": self.count("feedback"),
            "cart_items": self.count("cart_items"),
            "orders": self.count("orders"),
            "order_events": self.count("order_events"),
            "path": str(self.path),
        }

    # ---- 首次导入 JSON 示例数据 -------------------------------------
    def _seed(self) -> None:
        if self.get_meta("seed:knowledge") != "1":
            if self._seed_knowledge():
                self.set_meta("seed:knowledge", "1")
        if self.get_meta("seed:products") != "1":
            if self._seed_products():
                self.set_meta("seed:products", "1")

    def _seed_knowledge(self) -> bool:
        source = DATA_DIR / "faq.json"
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        items = payload.get("items") if isinstance(payload, dict) else payload
        if not isinstance(items, list) or not items:
            return False
        rows = []
        for item in items:
            if not isinstance(item, dict) or not item.get("question") or not item.get("answer"):
                continue
            rows.append((
                str(item.get("id") or "") or f"k{abs(hash(item['question'])) % 10**10}",
                str(item["question"]),
                str(item["answer"]),
                json.dumps(item.get("aliases") or [], ensure_ascii=False),
                str(item.get("category") or "通用"),
                json.dumps(item.get("keywords") or [], ensure_ascii=False),
                str(item.get("image") or ""),
                str(item.get("product_id") or ""),
                int(item.get("priority") or 0),
                1 if item.get("enabled", True) else 0,
                str(item.get("updated_at") or _now_iso()),
            ))
        if not rows:
            return False
        try:
            self.executemany(
                "INSERT OR IGNORE INTO knowledge"
                "(id, question, answer, aliases, category, keywords, image, product_id,"
                " priority, enabled, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            return True
        except sqlite3.Error:
            return False

    def _seed_products(self) -> bool:
        source = DATA_DIR / "products.json"
        try:
            payload = json.loads(source.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(payload, list) or not payload:
            return False
        rows = []
        for item in payload:
            if not isinstance(item, dict) or not item.get("id") or not item.get("name"):
                continue
            rows.append((
                str(item["id"]),
                str(item["name"]),
                str(item.get("category") or "未分类"),
                float(item.get("price") or 0),
                int(item.get("stock") or 0),
                str(item.get("description") or ""),
                str(item.get("image") or ""),
                1 if item.get("on_shelf", True) else 0,
                str(item.get("created_at") or _now_iso()),
                str(item.get("updated_at") or _now_iso()),
            ))
        if not rows:
            return False
        try:
            self.executemany(
                "INSERT OR IGNORE INTO products"
                "(id, name, category, price, stock, description, image, on_shelf,"
                " created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            return True
        except sqlite3.Error:
            return False

    # ---- 聊天消息 --------------------------------------------------
    def add_message(
        self,
        session_id: str,
        username: str,
        role: str,
        content: str,
        meta: dict | None = None,
    ) -> None:
        try:
            self.execute(
                "INSERT INTO messages(session_id, username, role, content, meta, created_at)"
                " VALUES(?,?,?,?,?,?)",
                (
                    (session_id or "anonymous")[:64],
                    (username or "")[:64],
                    (role or "assistant")[:16],
                    str(content or "")[:4000],
                    json.dumps(meta or {}, ensure_ascii=False)[:8000],
                    _now_iso(),
                ),
            )
        except sqlite3.Error:
            # 消息归档是旁路能力，写入失败不影响问答
            pass

    def recent_messages(self, limit: int = 20) -> list[dict]:
        rows = self.query(
            "SELECT session_id, username, role, content, created_at FROM messages"
            " ORDER BY id DESC LIMIT ?", (max(int(limit), 0),)
        )
        return [dict(row) for row in rows]

    # ---- 计数器 ----------------------------------------------------
    def add_counters(self, names: list[str]) -> None:
        with self.transaction() as conn:
            for name in names:
                conn.execute(
                    "INSERT INTO counters(name, value) VALUES(?, 1) "
                    "ON CONFLICT(name) DO UPDATE SET value = value + 1",
                    (name,),
                )

    def counters(self) -> dict[str, int]:
        rows = self.query("SELECT name, value FROM counters")
        return {row["name"]: int(row["value"]) for row in rows}
