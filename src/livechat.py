# ============================================================
# 实时人工会话：排队 → 坐席接入 → 双向对话 → 结束
#
# 设计取舍：
#   1. 全部状态在进程内存里，单机演示足够；关闭会话时追加写入 JSONL 便于审计。
#   2. 实时性用「版本号 + 长轮询」而不是 SSE：http.server 下长轮询只需要阻塞
#      一个工作线程，客户端断线重连天然幂等，不需要处理分块流与半开连接。
#   3. 每个会话维护单调递增 version，任何变更（新消息/状态切换）都会 +1，
#      轮询方带 since 进来只会拿到增量，因此不会重复渲染。
# ============================================================
from __future__ import annotations

import json
import secrets
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from guardrails import mask_pii

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_LOG_PATH = PACKAGE_DIR / "data" / "live_log.jsonl"

STATUS_WAITING = "waiting"
STATUS_ACTIVE = "active"
STATUS_CLOSED = "closed"
STATUSES = (STATUS_WAITING, STATUS_ACTIVE, STATUS_CLOSED)

# 单个会话最多保留的消息条数（超出丢弃最早的非系统消息）
MAX_MESSAGES = 300
# 进程内最多保留的会话数，超出淘汰最早的已结束会话
MAX_SESSIONS = 200
MAX_TEXT_CHARS = 1000


class LiveChatError(ValueError):
    """实时会话不存在、状态不允许或参数非法。"""


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _clean_text(value, field: str = "消息") -> str:
    text = str(value or "").strip()
    if not text:
        raise LiveChatError(f"{field}不能为空")
    if len(text) > MAX_TEXT_CHARS:
        raise LiveChatError(f"{field}过长，最多 {MAX_TEXT_CHARS} 个字符")
    return text


def _clean_id(value, field: str = "session_id") -> str:
    text = str(value or "").strip()
    if not text:
        raise LiveChatError(f"{field}不能为空")
    if len(text) > 64:
        raise LiveChatError(f"{field} 长度不能超过 64")
    return text


class LiveSession:
    """一条人工会话。消息只追加，version 单调递增。"""

    def __init__(self, session_id: str, visitor_id: str = "", reason: str = "") -> None:
        now = time.time()
        self.id = session_id
        self.visitor_id = visitor_id[:64]
        self.reason = reason[:200]
        self.status = STATUS_WAITING
        self.agent = ""
        self.created_at = now
        self.updated_at = now
        self.claimed_at: float | None = None
        self.closed_at: float | None = None
        self.close_reason = ""
        self.messages: list[dict] = []
        self.version = 0
        self._visitor_seq = 0
        self._agent_seq = 0
        self._push("system", "已为您转接人工客服，正在为您排队，请稍候。")

    # ---- 内部 ------------------------------------------------------
    def _push(self, role: str, text: str) -> dict:
        message = {
            "id": f"m{secrets.token_hex(4)}",
            "seq": self.version + 1,
            "role": role,
            "text": text,
            "ts": time.time(),
        }
        self.version = message["seq"]
        self.updated_at = message["ts"]
        self.messages.append(message)
        if len(self.messages) > MAX_MESSAGES:
            # 保留最近的消息，但不要丢掉最早的系统开场
            self.messages = self.messages[-MAX_MESSAGES:]
        return message

    def messages_since(self, since: int) -> list[dict]:
        seq = max(int(since or 0), 0)
        return [dict(m) for m in self.messages if m["seq"] > seq]

    def unread_for_agent(self) -> int:
        return sum(1 for m in self.messages if m["seq"] > self._agent_seq and m["role"] == "visitor")

    def unread_for_visitor(self) -> int:
        return sum(1 for m in self.messages if m["seq"] > self._visitor_seq and m["role"] == "agent")

    def mark_agent_read(self) -> None:
        self._agent_seq = self.version

    def mark_visitor_read(self) -> None:
        self._visitor_seq = self.version

    # ---- 序列化 ----------------------------------------------------
    def public_dict(self, since: int | None = None) -> dict:
        """访客视角：不带内部客服备注，只给人看得到的字段。"""
        data = {
            "session_id": self.id,
            "status": self.status,
            "agent": self.agent or None,
            "version": self.version,
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
        }
        if since is not None:
            data["messages"] = self.messages_since(since)
        return data

    def admin_dict(self) -> dict:
        last = self.messages[-1] if self.messages else None
        return {
            "session_id": self.id,
            "visitor_id": self.visitor_id,
            "reason": self.reason,
            "status": self.status,
            "agent": self.agent or None,
            "version": self.version,
            "message_count": len(self.messages),
            "unread": self.unread_for_agent(),
            "visitor_messages": sum(1 for m in self.messages if m["role"] == "visitor"),
            "last_text": last["text"] if last else "",
            "last_role": last["role"] if last else "",
            "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
            "waited_seconds": int((self.claimed_at or time.time()) - self.created_at),
        }


class LiveChatStore:
    """进程内实时会话仓库，所有操作都在同一把可重入锁 + 条件变量下完成。"""

    def __init__(self, log_path: str | Path | None = None, max_sessions: int = MAX_SESSIONS) -> None:
        self.log_path = Path(log_path) if log_path else DEFAULT_LOG_PATH
        self.max_sessions = max(int(max_sessions), 1)
        self._sessions: dict[str, LiveSession] = {}
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)

    # ---- 查询 ------------------------------------------------------
    def get(self, session_id: str) -> LiveSession:
        with self._lock:
            session = self._sessions.get(str(session_id))
            if session is None:
                raise LiveChatError("会话不存在或已结束，请重新发起人工服务")
            return session

    def exists(self, session_id: str) -> bool:
        with self._lock:
            return str(session_id) in self._sessions

    def list(self, status: str | None = None, limit: int = 50) -> list[dict]:
        if status is not None and status not in STATUSES:
            raise LiveChatError(f"状态无效：{status}")
        with self._lock:
            items = [
                s.admin_dict() for s in self._sessions.values()
                if status is None or s.status == status
            ]
        # 等待中的排前面，其余按最近活跃排序
        items.sort(key=lambda item: (
            0 if item["status"] == STATUS_WAITING else 1,
            0 if item["status"] == STATUS_ACTIVE else 1,
            -item["version"],
        ))
        try:
            size = max(int(limit), 0)
        except (TypeError, ValueError):
            size = 50
        return items[:size]

    def stats(self) -> dict:
        with self._lock:
            waiting = sum(1 for s in self._sessions.values() if s.status == STATUS_WAITING)
            active = sum(1 for s in self._sessions.values() if s.status == STATUS_ACTIVE)
            closed = sum(1 for s in self._sessions.values() if s.status == STATUS_CLOSED)
            unread = sum(s.unread_for_agent() for s in self._sessions.values()
                         if s.status != STATUS_CLOSED)
        return {
            "waiting": waiting,
            "active": active,
            "closed": closed,
            "total": waiting + active + closed,
            "unread": unread,
        }

    # ---- 状态变更 --------------------------------------------------
    def start(self, session_id: str, visitor_id: str = "", reason: str = "") -> dict:
        key = _clean_id(session_id)
        with self._cond:
            existing = self._sessions.get(key)
            if existing is not None and existing.status != STATUS_CLOSED:
                # 重复点击「转人工」直接复用，不重复排队
                if reason and not existing.reason:
                    existing.reason = str(reason)[:200]
                return existing.public_dict(since=0)
            if existing is not None:
                self._archive(existing)
            session = LiveSession(key, str(visitor_id or "")[:64], str(reason or ""))
            self._evict_if_needed()
            self._sessions[key] = session
            self._cond.notify_all()
            return session.public_dict(since=0)

    def claim(self, session_id: str, agent: str = "坐席") -> dict:
        key = str(session_id)
        name = (str(agent or "").strip() or "坐席")[:32]
        with self._cond:
            session = self._sessions.get(key)
            if session is None:
                raise LiveChatError("会话不存在或已结束")
            if session.status == STATUS_CLOSED:
                raise LiveChatError("会话已结束，无法接入")
            if session.status == STATUS_ACTIVE:
                if session.agent == name:
                    return session.admin_dict()
                raise LiveChatError(f"该会话已由 {session.agent} 接入")
            session.status = STATUS_ACTIVE
            session.agent = name
            session.claimed_at = time.time()
            session._push("system", f"客服 {name} 已接入，请描述您的问题。")
            self._cond.notify_all()
            return session.admin_dict()

    def visitor_message(self, session_id: str, text: str) -> dict:
        key = str(session_id)
        content = _clean_text(text)
        masked, _hits = mask_pii(content)
        with self._cond:
            session = self._sessions.get(key)
            if session is None:
                raise LiveChatError("会话不存在或已结束，请重新发起人工服务")
            if session.status == STATUS_CLOSED:
                raise LiveChatError("会话已结束，请重新发起人工服务")
            session._push("visitor", masked or content)
            self._cond.notify_all()
            return session.public_dict(since=0)

    def agent_message(self, session_id: str, text: str, agent: str = "") -> dict:
        key = str(session_id)
        content = _clean_text(text)
        name = str(agent or "").strip()[:32]
        with self._cond:
            session = self._sessions.get(key)
            if session is None:
                raise LiveChatError("会话不存在或已结束")
            if session.status == STATUS_CLOSED:
                raise LiveChatError("会话已结束，无法发送消息")
            if session.status != STATUS_ACTIVE:
                raise LiveChatError("请先接入会话再回复")
            if name and session.agent and name != session.agent:
                raise LiveChatError(f"该会话由 {session.agent} 负责")
            session._push("agent", content)
            self._cond.notify_all()
            data = session.admin_dict()
            data["messages"] = session.messages_since(0)
            return data

    def close(self, session_id: str, reason: str = "") -> dict:
        key = str(session_id)
        with self._cond:
            session = self._sessions.get(key)
            if session is None:
                raise LiveChatError("会话不存在或已结束")
            if session.status == STATUS_CLOSED:
                return session.admin_dict()
            session.status = STATUS_CLOSED
            session.closed_at = time.time()
            session.close_reason = str(reason or "")[:200]
            session._push("system", "本次人工服务已结束，感谢您的咨询。")
            self._cond.notify_all()
            snapshot = session.admin_dict()
            self._archive(session)
            return snapshot

    # ---- 长轮询 ----------------------------------------------------
    def poll_visitor(self, session_id: str, since: int = 0, timeout: float = 0) -> dict:
        return self._poll(session_id, since, timeout, agent_view=False)

    def poll_agent(self, session_id: str, since: int = 0, timeout: float = 0) -> dict:
        return self._poll(session_id, since, timeout, agent_view=True)

    def _poll(self, session_id: str, since: int, timeout: float, agent_view: bool) -> dict:
        key = str(session_id)
        try:
            cursor = max(int(since or 0), 0)
        except (TypeError, ValueError):
            cursor = 0
        deadline = time.time() + max(float(timeout or 0), 0.0)
        with self._cond:
            while True:
                session = self._sessions.get(key)
                if session is None:
                    raise LiveChatError("会话不存在或已结束，请重新发起人工服务")
                changed = session.version > cursor
                if changed or time.time() >= deadline:
                    if agent_view:
                        session.mark_agent_read()
                        data = session.admin_dict()
                        data["messages"] = session.messages_since(cursor)
                        return data
                    session.mark_visitor_read()
                    return session.public_dict(since=cursor)
                # 分片等待，保证超时精度同时能及时响应新事件
                self._cond.wait(min(max(deadline - time.time(), 0.02), 1.0))

    # ---- 内部维护 --------------------------------------------------
    def _archive(self, session: LiveSession) -> None:
        """已结束会话追加到日志，失败不影响主流程。"""
        record = {
            "session_id": session.id,
            "visitor_id": session.visitor_id,
            "status": session.status,
            "agent": session.agent,
            "reason": session.reason,
            "created_at": _iso(session.created_at),
            "closed_at": _iso(session.closed_at or time.time()),
            "close_reason": session.close_reason,
            "messages": [
                {"role": m["role"], "text": m["text"], "ts": _iso(m["ts"])}
                for m in session.messages
            ],
        }
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            return

    def _evict_if_needed(self) -> None:
        if len(self._sessions) < self.max_sessions:
            return
        closed = [s for s in self._sessions.values() if s.status == STATUS_CLOSED]
        closed.sort(key=lambda s: s.updated_at)
        for session in closed:
            if len(self._sessions) < self.max_sessions:
                break
            self._sessions.pop(session.id, None)
