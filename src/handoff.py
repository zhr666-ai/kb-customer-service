# ============================================================
# 转人工工单：默认 SQLite 持久化；显式 path 时保持 JSONL 模式
# ============================================================
from __future__ import annotations

import json
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_TICKET_PATH = PACKAGE_DIR / "data" / "tickets.jsonl"

PRIORITIES = ("normal", "high")


class HandoffError(ValueError):
    """工单创建或读取失败。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TicketStore:
    """工单存储；db 模式写 SQLite，path 模式追加 JSONL。"""

    def __init__(self, path: str | Path | None = None, db=None) -> None:
        self.db = db if path is None else None
        self.path = Path(path) if path else DEFAULT_TICKET_PATH
        self._lock = threading.Lock()

    def create(
        self,
        session_id: str,
        reason: str,
        transcript: str = "",
        priority: str = "normal",
        username: str = "",
    ) -> dict:
        session = str(session_id or "anonymous").strip()[:64]
        text = str(reason or "").strip()
        if not text:
            raise HandoffError("工单原因不能为空")
        if len(text) > 200:
            raise HandoffError("工单原因不能超过 200 字")
        if priority not in PRIORITIES:
            raise HandoffError(f"工单优先级无效：{priority}")
        history = str(transcript or "").strip()
        if len(history) > 2000:
            history = history[-2000:]
        ticket = {
            "id": self._new_id(),
            "session_id": session or "anonymous",
            "username": str(username or "").strip()[:64],
            "reason": text,
            "priority": priority,
            "status": "open",
            "created_at": _now(),
            "transcript": history,
        }
        if self.db is not None:
            try:
                self.db.execute(
                    "INSERT INTO tickets(id, session_id, username, reason, priority, status,"
                    " transcript, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        ticket["id"], ticket["session_id"], ticket["username"], text,
                        priority, "open", history, ticket["created_at"],
                    ),
                )
            except Exception as exc:
                raise HandoffError(f"工单写入失败：{exc}") from exc
            return ticket

        line = json.dumps(ticket, ensure_ascii=False) + "\n"
        try:
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
        except OSError as exc:
            raise HandoffError(f"工单写入失败：{exc}") from exc
        return ticket

    def list(self, limit: int = 50) -> list[dict]:
        try:
            size = max(int(limit), 0)
        except (TypeError, ValueError):
            size = 50
        if self.db is not None:
            rows = self.db.query(
                "SELECT id, session_id, username, reason, priority, status, transcript,"
                " created_at FROM tickets ORDER BY created_at DESC LIMIT ?", (size,)
            )
            return [dict(row) for row in rows]
        if not self.path.is_file():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            raise HandoffError(f"工单读取失败：{exc}") from exc
        tickets = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict) and item.get("id"):
                tickets.append(item)
        return list(reversed(tickets))[:size]

    def get(self, ticket_id: str) -> dict | None:
        target = str(ticket_id or "").strip()
        if not target:
            return None
        if self.db is not None:
            row = self.db.query_one(
                "SELECT id, session_id, username, reason, priority, status, transcript,"
                " created_at FROM tickets WHERE id = ?", (target,)
            )
            return dict(row) if row else None
        for ticket in self.list(limit=1000):
            if ticket.get("id") == target:
                return ticket
        return None

    @staticmethod
    def _new_id() -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        return f"T{stamp}{secrets.token_hex(3).upper()}"
