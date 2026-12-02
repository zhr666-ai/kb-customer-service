# ============================================================
# 客服交互入口（HTTP JSON API + 完整静态前端）
# 运行：python api.py --port 8765
#
# 页面：
#   GET /                     -> web/index.html
#   GET /css/*, /js/*         -> 静态资源
#
# 接口：
#   GET    /api/health        -> 健康状态（公开）
#   POST   /api/auth/register -> {"username": "...", "password": "..."} 注册并登录
#   POST   /api/auth/login    -> {"username": "...", "password": "..."} 登录（含管理员）
#   POST   /api/auth/logout   -> 注销当前令牌
#   GET    /api/auth/session  -> 查询当前登录身份
#   POST   /api/admin/login   -> {"password": "..."} 管理员登录（兼容旧入口）
#   POST   /api/admin/logout  -> 注销管理员令牌
#   GET    /api/admin/session -> 查询当前身份
#   GET    /api/knowledge     -> 知识库条目数组（仅管理员）
#   POST   /api/knowledge     -> 新增知识
#   PUT    /api/knowledge/id  -> 更新知识
#   DELETE /api/knowledge/id  -> 删除知识
#   POST   /api/reload        -> 重新加载知识库索引
#   GET    /api/config        -> 当前配置
#   POST   /api/config        -> 保存配置
#   GET    /api/tickets       -> 人工工单列表（仅管理员）
#   GET    /api/products      -> 示例商品列表（仅管理员）
#   GET    /api/products/id   -> 商品详情（仅管理员）
#   GET    /api/cart          -> 当前用户购物车（需登录）
#   POST   /api/cart/items    -> {"product_id": "...", "quantity": 1} 加入购物车
#   PUT    /api/cart/items/id -> {"quantity": 2} 修改数量
#   DELETE /api/cart/items/id -> 移除购物车商品
#   DELETE /api/cart          -> 清空购物车
#   POST   /api/orders        -> {"receiver": {...}, "items": [...]} 结算下单
#   GET    /api/orders        -> 我的订单（管理员 ?all=1 查看全部）
#   GET    /api/orders/id     -> 订单详情与进度时间线
#   DELETE /api/orders/id     -> 删除订单（软删除）
#   POST   /api/orders/id/pay|cancel|confirm|refund|invoice -> 订单动作
#   POST   /api/orders/id/ship|refund/review -> 管理员发货/退款审核
#   POST   /api/handoff       -> {"session_id": "...", "reason": "..."} 创建人工工单
#   POST   /api/chat          -> {"query": "...", "session_id": "..."}
#
# 仅使用标准库，不修改项目其他目录。
# ============================================================
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from accounts import ADMIN_USERNAME, ROLE_ADMIN, AccountError, AccountStore
from database import Database
from knowledge_base import KnowledgeBaseError
from livechat import LiveChatError, LiveChatStore, LiveSession
from metrics import MetricsStore
from orders import ORDER_STATUSES, OrderError, OrderStore
from products import ProductCatalog, ProductError
from service import CustomerService

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except AttributeError:
    pass

WEB_DIR = Path(__file__).resolve().parent / "web"
WIDGET_DIR = Path(__file__).resolve().parent / "widget"
DEFAULT_ADMIN_PASSWORD = "123456"
TOKEN_TTL_SECONDS = 8 * 3600

# 服务标识：/api/health 会返回它，用于区分「本服务的旧实例」与「其他程序」
SERVICE_ID = "kb-customer-service"
PID_FILE = Path(__file__).resolve().parent / "data" / "server.pid"

# 单条提问长度上限（前端 textarea 限制 500，服务端留出富余但必须封顶）
MAX_QUERY_CHARS = 1000
# 默认限流：每 IP 每 60 秒 30 次提问
DEFAULT_RATE_LIMIT = "30/60"

# 退出码：0 正常启动并运行；1 通用启动失败；2 已在运行；3 端口被占用
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_ALREADY_RUNNING = 2
EXIT_PORT_CONFLICT = 3

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
}


# ------------------------------------------------------------
# 来源白名单与限流（嵌入式接入的安全边界）
#
# 白名单为空时只允许同源访问：浏览器同源请求不带 Origin 或 Origin 与 Host 一致，
# 因此本地打开页面、健康探针、管理后台都不受影响；跨站调用 /api/* 一律 403。
# 需要嵌入到其他站点时，把站点源写进 --allow-origin 或 KB_ALLOWED_ORIGINS。
# ------------------------------------------------------------
def normalize_origin(value: str) -> str | None:
    """把 'https://a.com/' / 'https://a.com/path' 统一成 'https://a.com'。"""
    text = (value or "").strip().rstrip("/")
    if not text:
        return None
    if text == "*":
        return "*"
    parsed = urlparse(text if "//" in text else f"//{text}", scheme="http")
    if not parsed.netloc:
        return None
    scheme = (parsed.scheme or "http").lower()
    return f"{scheme}://{parsed.netloc}".lower()


def parse_origins(values) -> list[str]:
    result: list[str] = []
    for raw in values or []:
        for piece in str(raw).replace(";", ",").split(","):
            origin = normalize_origin(piece)
            if origin and origin not in result:
                result.append(origin)
    return result


def parse_rate_limit(spec: str) -> tuple[int, int]:
    """'30/60' -> (30, 60)；非法输入回退默认值。"""
    try:
        limit_text, _, window_text = str(spec).partition("/")
        limit = int(limit_text)
        window = int(window_text or 60)
    except (TypeError, ValueError):
        return 30, 60
    if limit <= 0 or window <= 0:
        return 30, 60
    return limit, window


class RateLimiter:
    """按 key（客户端 IP）的滑动窗口限流，纯内存、线程安全。"""

    def __init__(self, limit: int = 30, window: int = 60) -> None:
        self.limit = max(1, limit)
        self.window = max(1, window)
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> tuple[bool, int]:
        """记录一次请求。返回 (是否放行, 建议重试秒数)。"""
        now = time.monotonic()
        cutoff = now - self.window
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(1, int(bucket[0] + self.window - now + 0.5))
                return False, retry_after
            bucket.append(now)
            if len(self._hits) > 2048:
                for stale in [k for k, v in self._hits.items() if not v or v[-1] <= cutoff]:
                    if stale != key:
                        self._hits.pop(stale, None)
            return True, 0


class ForbiddenError(Exception):
    """会话归属校验失败等 403 场景。"""


class Handler(BaseHTTPRequestHandler):
    server_version = "KB-CustomerService/2.0"

    @property
    def service(self) -> CustomerService:
        return self.server.service  # type: ignore[attr-defined]

    @property
    def products(self) -> ProductCatalog:
        return self.server.products  # type: ignore[attr-defined]

    @property
    def live(self) -> LiveChatStore:
        return self.server.live  # type: ignore[attr-defined]

    @property
    def orders(self) -> OrderStore:
        return self.server.orders  # type: ignore[attr-defined]

    # ---- 基础响应 --------------------------------------------------
    def _send(self, status: int, payload: bytes, content_type: str,
              extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        origin = self._request_origin()
        if origin and self._origin_allowed(origin):
            # 回显具体来源而不是通配符，配合白名单才能真正限制调用方
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Auth-Token, X-Admin-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Cache-Control", "no-cache")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(payload)
            except OSError:
                # 长轮询期间客户端已断开，属于正常现象
                pass

    # ---- 来源白名单 -------------------------------------------------
    @property
    def allowed_origins(self) -> list[str]:
        return self.server.allowed_origins  # type: ignore[attr-defined]

    @property
    def rate_limiter(self) -> RateLimiter:
        return self.server.rate_limiter  # type: ignore[attr-defined]

    def _self_origin(self) -> str | None:
        # 反向代理场景下 Host 可能是内部地址，优先采用代理透传的外部域名。
        host = (
            (self.headers.get("X-Forwarded-Host") or "").split(",")[0].strip()
            or self.headers.get("Host")
        )
        if not host:
            return None
        forwarded = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        scheme = "https" if forwarded == "https" else "http"
        return f"{scheme}://{host}".lower()

    def _request_origin(self) -> str | None:
        origin = self.headers.get("Origin")
        if origin:
            return origin.strip().rstrip("/").lower() or None
        referer = self.headers.get("Referer")
        if referer:
            parsed = urlparse(referer)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}".lower()
        return None

    def _origin_allowed(self, origin: str | None) -> bool:
        if "*" in self.allowed_origins:
            return True
        if origin is None:
            return True  # 同源导航、curl、健康探针等非浏览器跨站场景
        if origin == self._self_origin():
            return True
        return origin in self.allowed_origins

    def _guard_origin(self, api: bool = True) -> bool:
        origin = self._request_origin()
        if self._origin_allowed(origin):
            return True
        self._drain_body()
        if api:
            self._error(403, "来源未授权：该站点不在服务端白名单中")
        else:
            hint = (
                "站点未授权访问客服组件。\n"
                f"当前来源：{origin}\n"
                f"请在启动参数中放行：python api.py --allow-origin {origin or 'https://your-site.com'}"
            ).encode("utf-8")
            self._send(403, hint, "text/plain; charset=utf-8")
        return False

    def _rate_limited(self, key_suffix: str = "chat") -> bool:
        """超限时直接写 429，返回 True 表示应中断处理。"""
        client = self.client_address[0] if self.client_address else "unknown"
        ok, retry_after = self.rate_limiter.hit(f"{client}:{key_suffix}")
        if ok:
            return False
        self._drain_body()
        payload = json.dumps(
            {"error": f"请求过于频繁，请 {retry_after} 秒后再试"}, ensure_ascii=False
        ).encode("utf-8")
        self.send_response(429)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Retry-After", str(retry_after))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)
        return True

    def _auth_limited(self) -> bool:
        """登录/注册单独的限流桶，避免连续试错拖垮服务。"""
        client = self.client_address[0] if self.client_address else "unknown"
        limiter = self.server.auth_limiter  # type: ignore[attr-defined]
        ok, retry_after = limiter.hit(client)
        if ok:
            return False
        self._drain_body()
        payload = json.dumps(
            {"error": f"尝试过于频繁，请 {retry_after} 秒后再试"}, ensure_ascii=False
        ).encode("utf-8")
        self.send_response(429)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Retry-After", str(retry_after))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)
        return True

    def _json(self, status: int, data: dict | list) -> None:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(status, payload, "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self._json(status, {"error": message})

    def _read_json(self, allow_empty: bool = False) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length < 0 or length > 2_000_000:
            raise ValueError("请求体长度无效")
        if length == 0:
            if allow_empty:
                return {}
            raise ValueError("请求体不能为空")
        raw = self.rfile.read(length)
        try:
            text = raw.decode("utf-8").lstrip("\ufeff")
        except UnicodeDecodeError:
            raise ValueError("请求体必须使用 UTF-8 编码") from None
        try:
            body = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"请求体不是合法 JSON（第 {exc.lineno} 行第 {exc.colno} 列）") from None
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return body

    # ---- 查询参数 --------------------------------------------------
    def _query_arg(self, name: str, default: str | None = None) -> str | None:
        values = getattr(self, "query_params", {}).get(name)
        if not values:
            return default
        return values[0]

    def _query_int(self, name: str, default: int = 0) -> int:
        raw = self._query_arg(name)
        if raw is None or not str(raw).strip():
            return default
        try:
            return int(str(raw).strip())
        except (TypeError, ValueError):
            return default

    def _query_float(self, name: str, default: float = 0.0) -> float:
        raw = self._query_arg(name)
        if raw is None or not str(raw).strip():
            return default
        try:
            return float(str(raw).strip())
        except (TypeError, ValueError):
            return default

    # ---- 登录身份 ----------------------------------------------
    @property
    def tokens(self) -> dict[str, dict]:
        return self.server.tokens  # type: ignore[attr-defined]

    @property
    def accounts(self) -> AccountStore:
        return self.server.accounts  # type: ignore[attr-defined]

    @property
    def admin_password(self) -> str:
        return self.server.admin_password  # type: ignore[attr-defined]

    def _current_token(self) -> str | None:
        token = self.headers.get("X-Auth-Token") or self.headers.get("X-Admin-Token")
        return token.strip() if isinstance(token, str) and token.strip() else None

    def _current_user(self) -> dict | None:
        token = self._current_token()
        if not token:
            return None
        record = self.tokens.get(token)
        if not isinstance(record, dict):
            return None
        if float(record.get("expires", 0)) <= time.time():
            self.tokens.pop(token, None)
            return None
        return record

    def _issue_token(self, username: str, role: str) -> str:
        token = secrets.token_urlsafe(24)
        self.tokens[token] = {
            "username": username,
            "role": role,
            "expires": time.time() + TOKEN_TTL_SECONDS,
        }
        return token

    def _is_admin(self) -> bool:
        user = self._current_user()
        return bool(user) and user.get("role") == ROLE_ADMIN

    def _revoke_token(self) -> None:
        token = self._current_token()
        if token:
            self.tokens.pop(token, None)

    def _drain_body(self) -> None:
        """拒绝请求前丢弃未读请求体，避免关闭连接时触发 TCP RST。"""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except (TypeError, ValueError):
            return
        if length <= 0 or length > 2_000_000:
            return
        try:
            self.rfile.read(length)
        except OSError:
            pass

    def _require_admin(self) -> bool:
        if self._is_admin():
            return True
        self._drain_body()
        self._error(401, "需要管理员权限，请先登录")
        return False

    def _require_login(self) -> dict | None:
        user = self._current_user()
        if user:
            return user
        self._drain_body()
        self._error(401, "请先登录后再使用购物车和订单功能")
        return None

    @staticmethod
    def _is_admin_user(user: dict | None) -> bool:
        return bool(user) and user.get("role") == ROLE_ADMIN

    # ---- 实时会话 --------------------------------------------------
    def _query_live_session(self) -> LiveSession:
        session_id = (self._query_arg("session_id") or "").strip()
        if not session_id:
            raise ValueError("session_id 不能为空")
        session = self.live.get(session_id)
        visitor = (self._query_arg("visitor_id") or "").strip()
        if session.visitor_id and visitor != session.visitor_id:
            raise ForbiddenError("会话归属校验失败，请重新发起人工服务")
        return session

    def _assert_visitor(self, session: LiveSession, visitor_id: str) -> None:
        visitor = (visitor_id or "").strip()
        if session.visitor_id and visitor != session.visitor_id:
            raise ForbiddenError("会话归属校验失败，请重新发起人工服务")

    @staticmethod
    def _order_action_path(path: str) -> tuple[str, str] | None:
        prefix = "/api/orders/"
        if not path.startswith(prefix):
            return None
        parts = path[len(prefix):].strip("/").split("/")
        if len(parts) < 2 or not parts[0]:
            return None
        return unquote(parts[0]), "/".join(parts[1:])

    # ---- 静态资源 --------------------------------------------------
    def _serve_file(self, candidate: Path) -> None:
        try:
            stat = candidate.stat()
            payload = candidate.read_bytes()
        except OSError as exc:
            self._error(500, f"读取文件失败：{exc}")
            return
        content_type = MIME_TYPES.get(
            candidate.suffix.lower(),
            mimetypes.guess_type(candidate.name)[0] or "application/octet-stream",
        )
        if content_type.startswith("text/") and "charset=" not in content_type:
            content_type += "; charset=utf-8"
        # 协商缓存：no-cache 让浏览器每次校验，ETag 命中则 304，
        # 既不牺牲「改版立即生效」，也不再每次重下全部前端资源。
        etag = f'W/"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        cached = self.headers.get("If-None-Match") or ""
        if etag in [item.strip() for item in cached.split(",") if item.strip()]:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        self._send(200, payload, content_type, extra={"ETag": etag})

    def _serve_static(self, path: str) -> None:
        relative = path.lstrip("/") or "index.html"
        candidate = (WEB_DIR / relative).resolve()
        try:
            candidate.relative_to(WEB_DIR.resolve())
        except ValueError:
            self._error(403, "禁止访问")
            return
        if not candidate.is_file():
            # SPA 回退：非 API 路径统一返回首页
            candidate = WEB_DIR / "index.html"
        if not candidate.is_file():
            self._error(500, "前端文件缺失")
            return
        self._serve_file(candidate)

    def _serve_widget(self) -> None:
        candidate = (WIDGET_DIR / "widget.js").resolve()
        try:
            candidate.relative_to(WIDGET_DIR.resolve())
        except ValueError:
            self._error(403, "禁止访问")
            return
        if not candidate.is_file():
            self._error(404, "嵌入脚本缺失")
            return
        # 组件脚本允许被已授权站点引用，不做 SPA 回退
        self._serve_file(candidate)

    # ---- 路由 ------------------------------------------------------
    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._guard_origin(api=True):
            return
        self._send(204, b"", "text/plain; charset=utf-8")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        self.query_params = parse_qs(parsed.query)
        path = unquote(parsed.path)
        if path.startswith("/api/"):
            if not self._guard_origin(api=True):
                return
            try:
                self._get_api(path)
            except ForbiddenError as exc:
                self._error(403, str(exc))
            except ValueError as exc:
                self._error(400, str(exc))
            except OSError as exc:
                self._error(500, f"读取失败：{exc}")
            return
        if not self._guard_origin(api=False):
            return
        if path in ("/embed", "/embed/"):
            embed_page = WEB_DIR / "embed.html"
            if not embed_page.is_file():
                self._error(500, "嵌入页缺失")
                return
            self._serve_file(embed_page)
            return
        if path == "/widget.js":
            self._serve_widget()
            return
        if path in ("/widget/demo.html", "/widget/demo"):
            demo_page = WIDGET_DIR / "demo.html"
            if not demo_page.is_file():
                self._error(404, "演示页不存在")
                return
            self._serve_file(demo_page)
            return
        self._serve_static(path)

    def _get_api(self, path: str) -> None:
        if path == "/api/health":
            db = getattr(self.server, "db", None)
            self._json(200, {
                "status": "ok",
                "service": SERVICE_ID,
                "pid": os.getpid(),
                "kb_items": len(self.service.kb.items),
                "sessions": len(self.service.sessions),
                "db": str(getattr(db, "path", "") or ""),
                "llm": self.service.llm.available,
            })
        elif path == "/api/auth/session":
            user = self._current_user()
            self._json(200, {
                "authenticated": bool(user),
                "username": (user or {}).get("username"),
                "role": (user or {}).get("role", "user"),
            })
        elif path == "/api/admin/session":
            user = self._current_user()
            self._json(200, {
                "authenticated": bool(user),
                "username": (user or {}).get("username"),
                "role": "admin" if self._is_admin() else "user",
            })
        elif path == "/api/knowledge":
            if self._require_admin():
                self._json(200, self.service.list_knowledge())
        elif path == "/api/config":
            if self._require_admin():
                self._json(200, self.service.settings.to_dict())
        elif path == "/api/llm/status":
            if self._require_admin():
                self._json(200, {
                    **self.service.llm.status(),
                    "enabled": self.service.settings.llm_enabled,
                })
        elif path == "/api/tickets":
            if self._require_admin():
                self._json(200, {"items": self.service.list_tickets(50)})
        elif path == "/api/catalog":
            items = [item.to_dict() for item in self.products.items if item.on_shelf]
            self._json(200, {
                "items": items,
                "total": len(items),
                "categories": sorted({item["category"] for item in items}),
            })
        elif path == "/api/cart":
            user = self._require_login()
            if user:
                self._json(200, self.orders.cart(user["username"]))
        elif path == "/api/orders":
            user = self._require_login()
            if not user:
                return
            status = (self._query_arg("status") or "").strip()
            if status and status not in ORDER_STATUSES:
                raise ValueError("未知的订单状态")
            show_all = (self._query_arg("all") or "").lower() in ("1", "true", "yes")
            is_admin = self._is_admin_user(user)
            if show_all and not is_admin:
                self._error(403, "只有管理员可以查看全部订单")
                return
            items = self.orders.list_orders(
                username=user["username"],
                status=status,
                is_admin=show_all and is_admin,
                limit=self._query_int("limit", 50),
            )
            self._json(200, {
                "items": items,
                "total": len(items),
                "statuses": list(ORDER_STATUSES),
                "stats": self.orders.stats() if is_admin else None,
            })
        elif path.startswith("/api/orders/"):
            user = self._require_login()
            if not user:
                return
            order_id = path[len("/api/orders/"):].strip("/")
            if not order_id or "/" in order_id:
                self._error(404, "接口不存在")
                return
            try:
                order = self.orders.get_order(
                    order_id,
                    username=user["username"],
                    is_admin=self._is_admin_user(user),
                )
            except OrderError as exc:
                status_code = 404 if exc.code == "order_not_found" else 400
                self._error(status_code, str(exc))
                return
            self._json(200, order)
        elif path == "/api/products":
            if self._require_admin():
                items = self.products.list()
                self._json(200, {
                    "items": items,
                    "total": len(items),
                    "categories": self.products.categories(),
                })
        elif path.startswith("/api/products/"):
            if not self._require_admin():
                return
            product_id = path[len("/api/products/"):].strip("/")
            if not product_id:
                self._error(404, "接口不存在")
                return
            product = self.products.get(product_id)
            if product is None:
                self._error(404, "商品不存在")
                return
            self._json(200, product.to_dict())
        elif path == "/api/live/poll":
            session = self._query_live_session()
            self._json(200, self.live.poll_visitor(
                session.id,
                self._query_int("since", 0),
                min(max(self._query_float("timeout", 15.0), 0.0), 25.0),
            ))
        elif path == "/api/live/sessions":
            if self._require_admin():
                self._json(200, {
                    "items": self.live.list(
                        self._query_arg("status"), self._query_int("limit", 100)
                    ),
                    "stats": self.live.stats(),
                })
        elif path == "/api/live/feed":
            if not self._require_admin():
                return
            session_id = (self._query_arg("session_id") or "").strip()
            if not session_id:
                raise ValueError("session_id 不能为空")
            self._json(200, self.live.poll_agent(
                session_id,
                self._query_int("since", 0),
                min(max(self._query_float("timeout", 15.0), 0.0), 25.0),
            ))
        elif path == "/api/gaps":
            if self._require_admin():
                self._json(200, {"items": self.service.metrics.gaps(self._query_int("limit", 50))})
        elif path == "/api/feedback":
            if self._require_admin():
                self._json(200, {"items": self.service.metrics.feedback(self._query_int("limit", 50))})
        elif path == "/api/analytics":
            if self._require_admin():
                snapshot = self.service.metrics.snapshot()
                snapshot["live"] = self.live.stats()
                snapshot["tickets"] = len(self.service.list_tickets(200))
                snapshot["knowledge"] = {
                    "total": len(self.service.kb.items),
                    "enabled": sum(1 for item in self.service.kb.items if item.enabled),
                }
                db = getattr(self.server, "db", None)
                snapshot["database"] = db.stats() if db is not None else {}
                self._json(200, snapshot)
        else:
            self._error(404, "接口不存在")

    def do_POST(self) -> None:  # noqa: N802
        path = unquote(urlparse(self.path).path)
        if not self._guard_origin(api=True):
            return
        if path in ("/api/chat", "/api/handoff") and self._rate_limited("ask"):
            return
        if path in ("/api/live/start", "/api/live/message", "/api/feedback") and self._rate_limited("ask"):
            return
        if path in ("/api/auth/login", "/api/auth/register", "/api/admin/login") and self._auth_limited():
            return
        try:
            if path == "/api/chat":
                body = self._read_json()
                query = body.get("query")
                session_id = body.get("session_id")
                if not isinstance(query, str) or not query.strip():
                    raise ValueError("query 必须是非空字符串")
                if len(query) > MAX_QUERY_CHARS:
                    raise ValueError(f"问题过长，最多 {MAX_QUERY_CHARS} 个字符")
                if session_id is not None and (
                    not isinstance(session_id, str) or len(session_id) > 64
                ):
                    raise ValueError("session_id 必须是长度不超过 64 的字符串")
                user = self._current_user() or {}
                self._json(200, self.service.chat(
                    query, session_id, username=str(user.get("username") or "")
                ).to_dict())
            elif path == "/api/cart/items":
                user = self._require_login()
                if not user:
                    return
                body = self._read_json()
                product_id = body.get("product_id")
                if not isinstance(product_id, str) or not product_id.strip():
                    raise ValueError("product_id 必须是非空字符串")
                quantity = body.get("quantity", 1)
                self._json(201, self.orders.add_cart_item(
                    user["username"], product_id.strip(), quantity
                ))
            elif path == "/api/orders":
                user = self._require_login()
                if not user:
                    return
                body = self._read_json()
                receiver = body.get("receiver")
                if not isinstance(receiver, dict):
                    raise ValueError("receiver 必须是包含姓名、电话、地址的对象")
                items = body.get("items")
                if items is not None and not isinstance(items, list):
                    raise ValueError("items 必须是数组")
                payment_method = body.get("payment_method", "在线支付")
                if not isinstance(payment_method, str):
                    raise ValueError("payment_method 必须是字符串")
                remark = body.get("remark", "")
                if not isinstance(remark, str):
                    raise ValueError("remark 必须是字符串")
                self._json(201, self.orders.checkout(
                    user["username"],
                    receiver,
                    items=items,
                    payment_method=payment_method,
                    remark=remark,
                ))
            elif self._order_action_path(path):
                user = self._require_login()
                if not user:
                    return
                order_id, action = self._order_action_path(path)  # type: ignore[misc]
                username = user["username"]
                is_admin = self._is_admin_user(user)
                if action == "pay":
                    self._read_json(allow_empty=True)
                    self._json(200, self.orders.pay(order_id, username))
                elif action == "cancel":
                    body = self._read_json(allow_empty=True)
                    reason = body.get("reason", "用户取消")
                    if not isinstance(reason, str):
                        raise ValueError("reason 必须是字符串")
                    self._json(200, self.orders.cancel(order_id, username, reason))
                elif action == "confirm":
                    self._read_json(allow_empty=True)
                    self._json(200, self.orders.confirm(order_id, username))
                elif action == "refund":
                    body = self._read_json()
                    reason = body.get("reason")
                    if not isinstance(reason, str) or not reason.strip():
                        raise ValueError("请填写退款原因")
                    self._json(200, self.orders.request_refund(order_id, username, reason))
                elif action == "invoice":
                    body = self._read_json(allow_empty=True)
                    title = body.get("title", "个人")
                    invoice_type = body.get("type", "电子普通发票")
                    if not isinstance(title, str) or not isinstance(invoice_type, str):
                        raise ValueError("发票抬头和类型必须是字符串")
                    self._json(200, self.orders.issue_invoice(
                        order_id, username, title, invoice_type
                    ))
                elif action == "ship":
                    if not self._require_admin():
                        return
                    body = self._read_json()
                    carrier = body.get("carrier", "顺丰速运")
                    tracking_no = body.get("tracking_no")
                    latest = body.get("latest", "")
                    if not isinstance(carrier, str) or not isinstance(latest, str):
                        raise ValueError("carrier/latest 必须是字符串")
                    if not isinstance(tracking_no, str) or not tracking_no.strip():
                        raise ValueError("请填写物流单号")
                    self._json(200, self.orders.ship(
                        order_id, carrier, tracking_no, latest
                    ))
                elif action == "refund/review":
                    if not self._require_admin():
                        return
                    body = self._read_json()
                    approve = body.get("approve")
                    if not isinstance(approve, bool):
                        raise ValueError("approve 必须是布尔值")
                    note = body.get("note", "")
                    if not isinstance(note, str):
                        raise ValueError("note 必须是字符串")
                    self._json(200, self.orders.review_refund(
                        order_id, approve, note, is_admin=True
                    ))
                else:
                    self._error(404, "接口不存在")
            elif path == "/api/auth/register":
                body = self._read_json()
                username = body.get("username")
                password = body.get("password")
                if not isinstance(username, str) or not isinstance(password, str):
                    raise AccountError("用户名和密码不能为空")
                user = self.accounts.register(username, password)
                token = self._issue_token(user["username"], user["role"])
                self._json(201, {
                    "token": token,
                    "username": user["username"],
                    "role": user["role"],
                })
            elif path == "/api/auth/login":
                body = self._read_json()
                username = body.get("username")
                password = body.get("password")
                if not isinstance(username, str) or not isinstance(password, str):
                    raise AccountError("用户名和密码不能为空")
                username = username.strip()
                if not username or len(username) > 64:
                    raise AccountError("用户名格式不正确")
                if username.casefold() == ADMIN_USERNAME:
                    if not secrets.compare_digest(password, self.admin_password):
                        self._error(401, "账号或密码错误")
                        return
                    user = {"username": ADMIN_USERNAME, "role": ROLE_ADMIN}
                else:
                    user = self.accounts.authenticate(username, password)
                    if user is None:
                        self._error(401, "账号或密码错误")
                        return
                token = self._issue_token(user["username"], user["role"])
                self._json(200, {
                    "token": token,
                    "username": user["username"],
                    "role": user["role"],
                })
            elif path == "/api/auth/logout":
                self._revoke_token()
                self._json(200, {"status": "ok"})
            elif path == "/api/admin/login":
                body = self._read_json()
                password = body.get("password")
                if not isinstance(password, str) or not secrets.compare_digest(password, self.admin_password):
                    self._error(401, "管理员密码错误")
                    return
                token = self._issue_token(ADMIN_USERNAME, ROLE_ADMIN)
                self._json(200, {"token": token, "username": ADMIN_USERNAME, "role": ROLE_ADMIN})
            elif path == "/api/admin/logout":
                if not self._require_admin():
                    return
                self._revoke_token()
                self._json(200, {"status": "ok", "role": "user"})
            elif path == "/api/knowledge":
                if not self._require_admin():
                    return
                body = self._read_json()
                item = self.service.add_knowledge(body)
                self._json(201, item.to_dict())
            elif path == "/api/products":
                if not self._require_admin():
                    return
                body = self._read_json()
                product = self.products.create(body)
                self._json(201, product)
            elif path == "/api/reload":
                if not self._require_admin():
                    return
                self._read_json(allow_empty=True)
                self.service.reload()
                self._json(200, {"status": "ok", "items": len(self.service.kb.items)})
            elif path == "/api/config":
                if not self._require_admin():
                    return
                body = self._read_json()
                self._json(200, self.service.apply_settings(body).to_dict())
            elif path == "/api/handoff":
                body = self._read_json()
                session_id = body.get("session_id") or "anonymous"
                reason = body.get("reason") or "用户请求转人工"
                if not isinstance(session_id, str) or len(session_id) > 64:
                    raise ValueError("session_id 必须是长度不超过 64 的字符串")
                if not isinstance(reason, str) or not reason.strip():
                    raise ValueError("reason 必须是非空字符串")
                ticket = self.service.create_ticket(session_id, reason, "normal")
                self._json(201, ticket)
            elif path == "/api/live/start":
                body = self._read_json()
                session_id = body.get("session_id")
                if not isinstance(session_id, str) or not session_id.strip():
                    raise ValueError("session_id 必须是非空字符串")
                visitor_id = body.get("visitor_id")
                if visitor_id is not None and not isinstance(visitor_id, str):
                    raise ValueError("visitor_id 必须是字符串")
                reason = body.get("reason")
                if reason is not None and not isinstance(reason, str):
                    raise ValueError("reason 必须是字符串")
                data = self.live.start(
                    session_id.strip(), (visitor_id or "").strip(), (reason or "").strip()
                )
                self._json(201, data)
            elif path == "/api/live/message":
                body = self._read_json()
                session_id = body.get("session_id")
                if not isinstance(session_id, str) or not session_id.strip():
                    raise ValueError("session_id 必须是非空字符串")
                session = self.live.get(session_id.strip())
                self._assert_visitor(session, str(body.get("visitor_id") or ""))
                text = body.get("text")
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("text 必须是非空字符串")
                self._json(200, self.live.visitor_message(session_id.strip(), text))
            elif path == "/api/live/claim":
                if not self._require_admin():
                    return
                body = self._read_json()
                session_id = body.get("session_id")
                if not isinstance(session_id, str) or not session_id.strip():
                    raise ValueError("session_id 必须是非空字符串")
                agent = body.get("agent")
                if agent is not None and not isinstance(agent, str):
                    raise ValueError("agent 必须是字符串")
                self._json(200, self.live.claim(session_id.strip(), agent or "坐席"))
            elif path == "/api/live/reply":
                if not self._require_admin():
                    return
                body = self._read_json()
                session_id = body.get("session_id")
                if not isinstance(session_id, str) or not session_id.strip():
                    raise ValueError("session_id 必须是非空字符串")
                text = body.get("text")
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("text 必须是非空字符串")
                agent = body.get("agent")
                if agent is not None and not isinstance(agent, str):
                    raise ValueError("agent 必须是字符串")
                self._json(200, self.live.agent_message(session_id.strip(), text, agent or ""))
            elif path == "/api/live/close":
                if not self._require_admin():
                    return
                body = self._read_json()
                session_id = body.get("session_id")
                if not isinstance(session_id, str) or not session_id.strip():
                    raise ValueError("session_id 必须是非空字符串")
                reason = body.get("reason")
                if reason is not None and not isinstance(reason, str):
                    raise ValueError("reason 必须是字符串")
                self._json(200, self.live.close(session_id.strip(), reason or ""))
            elif path == "/api/feedback":
                body = self._read_json()
                record = self.service.metrics.add_feedback(body)
                self._json(201, record)
            else:
                self._error(404, "接口不存在")
        except ForbiddenError as exc:
            self._error(403, str(exc))
        except OrderError as exc:
            status = 404 if exc.code in (
                "order_not_found", "product_not_found", "cart_item_not_found",
            ) else 400
            self._error(status, str(exc))
        except (ValueError, KnowledgeBaseError) as exc:
            self._error(400, str(exc))
        except OSError as exc:
            self._error(500, f"写入失败：{exc}")

    def do_PUT(self) -> None:  # noqa: N802
        path = unquote(urlparse(self.path).path)
        knowledge_prefix = "/api/knowledge/"
        product_prefix = "/api/products/"
        cart_prefix = "/api/cart/items/"
        if not self._guard_origin(api=True):
            return
        if path.startswith(cart_prefix) and len(path) > len(cart_prefix):
            user = self._require_login()
            if not user:
                return
            product_id = path[len(cart_prefix):].strip("/")
            body = self._read_json()
            quantity = body.get("quantity")
            try:
                cart = self.orders.update_cart_item(
                    user["username"], product_id, quantity
                )
            except OrderError as exc:
                self._error(404 if exc.code in ("cart_item_not_found", "product_not_found") else 400, str(exc))
                return
            self._json(200, cart)
            return
        if path.startswith(knowledge_prefix) and len(path) > len(knowledge_prefix):
            if not self._require_admin():
                return
            item_id = path[len(knowledge_prefix):]
            try:
                body = self._read_json()
                item = self.service.update_knowledge(item_id, body)
                self._json(200, item.to_dict())
            except ForbiddenError as exc:
                self._error(403, str(exc))
            except (ValueError, KnowledgeBaseError) as exc:
                self._error(400, str(exc))
            except OSError as exc:
                self._error(500, f"写入失败：{exc}")
            return
        if path.startswith(product_prefix) and len(path) > len(product_prefix):
            if not self._require_admin():
                return
            product_id = path[len(product_prefix):].strip("/")
            try:
                body = self._read_json()
                self._json(200, self.products.update(product_id, body))
            except ForbiddenError as exc:
                self._error(403, str(exc))
            except (ValueError, ProductError) as exc:
                self._error(400, str(exc))
            except OSError as exc:
                self._error(500, f"写入失败：{exc}")
            return
        self._error(404, "接口不存在")

    def do_DELETE(self) -> None:  # noqa: N802
        path = unquote(urlparse(self.path).path)
        knowledge_prefix = "/api/knowledge/"
        product_prefix = "/api/products/"
        cart_prefix = "/api/cart/items/"
        order_prefix = "/api/orders/"
        if not self._guard_origin(api=True):
            return
        if path.startswith(cart_prefix) and len(path) > len(cart_prefix):
            user = self._require_login()
            if not user:
                return
            product_id = path[len(cart_prefix):].strip("/")
            self._json(200, self.orders.remove_cart_item(user["username"], product_id))
            return
        if path == "/api/cart":
            user = self._require_login()
            if not user:
                return
            self._json(200, self.orders.clear_cart(user["username"]))
            return
        if path.startswith(order_prefix) and len(path) > len(order_prefix):
            user = self._require_login()
            if not user:
                return
            order_id = path[len(order_prefix):].strip("/")
            if not order_id or "/" in order_id:
                self._error(404, "接口不存在")
                return
            try:
                order = self.orders.delete_order(
                    order_id, user["username"], is_admin=self._is_admin_user(user)
                )
            except OrderError as exc:
                status = 404 if exc.code == "order_not_found" else 400
                self._error(status, str(exc))
                return
            self._json(200, {"status": "ok", "id": order_id, "order": order})
            return
        if path.startswith(knowledge_prefix) and len(path) > len(knowledge_prefix):
            if not self._require_admin():
                return
            item_id = path[len(knowledge_prefix):]
            if self.service.delete_knowledge(item_id):
                self._json(200, {"status": "ok", "id": item_id})
            else:
                self._error(404, "知识不存在")
            return
        if path.startswith(product_prefix) and len(path) > len(product_prefix):
            if not self._require_admin():
                return
            product_id = path[len(product_prefix):].strip("/")
            try:
                if self.products.delete(product_id):
                    self._json(200, {"status": "ok", "id": product_id})
                else:
                    self._error(404, "商品不存在")
            except (ValueError, ProductError) as exc:
                self._error(400, str(exc))
            except OSError as exc:
                self._error(500, f"删除失败：{exc}")
            return
        self._error(404, "接口不存在")

    def log_message(self, fmt: str, *args) -> None:
        print(f"[HTTP] {self.address_string()} - {fmt % args}", file=sys.stderr)


# ------------------------------------------------------------
# 启动期端口守卫
#
# 目标：重复执行启动命令时，行为必须明确可预期，而不是静默退出。
#   - 端口空闲                -> 正常启动
#   - 端口上是本服务旧实例     -> 默认拒绝并给出提示（退出码 2）；--force 安全接管
#   - 端口上被其他程序占用     -> 明确报错（退出码 3），绝不结束别人的进程
# 接管只允许结束「健康探针确认是本服务」且「PID 记录匹配」的进程。
# ------------------------------------------------------------
def _probe_host(host: str) -> str:
    """把通配监听地址换成可连接的回环地址。"""
    return "127.0.0.1" if host in {"0.0.0.0", "", "::", "[::]"} else host


def port_in_use(host: str, port: int, timeout: float = 0.4) -> bool:
    if port <= 0:
        return False
    try:
        with socket.create_connection((_probe_host(host), port), timeout=timeout):
            return True
    except OSError:
        return False


def probe_instance(host: str, port: int, timeout: float = 1.0) -> dict | None:
    """探测端口上是否为本服务实例；是则返回健康负载，否则返回 None。"""
    conn = None
    try:
        conn = HTTPConnection(_probe_host(host), port, timeout=timeout)
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        if response.status != 200:
            return None
        payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        if conn is not None:
            conn.close()
    if not isinstance(payload, dict) or payload.get("service") != SERVICE_ID:
        return None
    return payload


def port_owner_pid(port: int) -> int | None:
    """尽力找出监听该端口的进程 PID（仅 Windows，用于报错提示）。"""
    if os.name != "nt":
        return None
    try:
        completed = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, text=True, errors="replace", timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    target = str(port)
    for line in completed.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING":
            if parts[1].rsplit(":", 1)[-1] == target:
                try:
                    return int(parts[4])
                except ValueError:
                    return None
    return None


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except (OSError, AttributeError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def terminate_pid(pid: int, timeout: float = 6.0) -> bool:
    """结束指定进程并等待其退出；返回是否确认已结束。"""
    if not pid_alive(pid):
        return True
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True, text=True, errors="replace", timeout=10, check=False,
            )
        else:
            os.kill(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        return False
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.15)
    return not pid_alive(pid)


def wait_port_free(host: str, port: int, timeout: float = 6.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not port_in_use(host, port):
            return True
        time.sleep(0.15)
    return not port_in_use(host, port)


def read_pid_record(path: Path | None = None) -> dict | None:
    target = path or PID_FILE
    try:
        record = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def write_pid_record(record: dict, path: Path | None = None) -> bool:
    target = path or PID_FILE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".pid.tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        tmp.replace(target)
        return True
    except OSError:
        return False


def clear_pid_record(pid: int, path: Path | None = None) -> None:
    """只在记录属于当前进程时删除，避免误删新实例的记录。"""
    record = read_pid_record(path)
    if record is None or record.get("pid") != pid:
        return
    try:
        (path or PID_FILE).unlink(missing_ok=True)
    except OSError:
        pass


def create_server(
    host: str = "127.0.0.1", port: int = 8765,
    service: CustomerService | None = None,
    admin_password: str | None = None,
    allowed_origins: list[str] | None = None,
    rate_limit: str | None = None,
    live: LiveChatStore | None = None,
    accounts: AccountStore | None = None,
    db: Database | None = None,
) -> ThreadingHTTPServer:
    db = db or Database()
    service = service or CustomerService(db=db)
    server = ThreadingHTTPServer((host, port), Handler)
    server.service = service  # type: ignore[attr-defined]
    server.db = db  # type: ignore[attr-defined]
    service_catalog = getattr(service, "products", None)
    if getattr(service_catalog, "db", None) is db:
        catalog = service_catalog
    else:
        catalog = ProductCatalog(db=db)
    order_store = getattr(service, "order_store", None)
    store_catalog = getattr(order_store, "catalog", None) if order_store else None
    if (
        order_store is None
        or getattr(order_store, "db", None) is not db
        or getattr(store_catalog, "db", None) is not db
    ):
        order_store = OrderStore(db, catalog=catalog)
        service.attach_orders(order_store)
    server.products = service_catalog or catalog  # type: ignore[attr-defined]
    server.orders = order_store  # type: ignore[attr-defined]
    server.live = live or LiveChatStore()  # type: ignore[attr-defined]
    server.admin_password = admin_password or os.environ.get(  # type: ignore[attr-defined]
        "KB_ADMIN_PASSWORD", DEFAULT_ADMIN_PASSWORD
    )
    server.accounts = accounts or AccountStore(db=db)  # type: ignore[attr-defined]
    server.tokens = {}  # type: ignore[attr-defined]
    origins = parse_origins(
        allowed_origins if allowed_origins is not None
        else os.environ.get("KB_ALLOWED_ORIGINS", "").split(",")
    )
    server.allowed_origins = origins  # type: ignore[attr-defined]
    limit, window = parse_rate_limit(
        rate_limit or os.environ.get("KB_RATE_LIMIT", DEFAULT_RATE_LIMIT)
    )
    # 管理类接口共用同一计数器，避免坐席刷新后台把额度打满
    server.rate_limiter = RateLimiter(limit, window)  # type: ignore[attr-defined]
    # 登录、注册使用独立且更严的限流桶
    server.auth_limiter = RateLimiter(10, 60)  # type: ignore[attr-defined]
    return server


def resolve_startup_conflict(host: str, port: int, force: bool) -> tuple[bool, str, int]:
    """启动前处理端口占用。返回 (是否可继续启动, 提示文本, 退出码)。"""
    if port <= 0 or not port_in_use(host, port):
        return True, "", EXIT_OK

    health = probe_instance(host, port)
    if health is None:
        owner = port_owner_pid(port)
        owner_hint = f"（PID {owner}）" if owner else ""
        return False, (
            f"启动失败：端口 {port} 已被其他程序占用{owner_hint}，本服务不会结束它。\n"
            f"请先关闭该程序，或换一个端口：python api.py --port {port + 1}"
        ), EXIT_PORT_CONFLICT

    record = read_pid_record() or {}
    record_pid = record.get("pid") if record.get("port") == port else None
    old_pid = record_pid if isinstance(record_pid, int) else health.get("pid")
    url = f"http://{host}:{port}/"
    kb_items = health.get("kb_items")

    if not force:
        return False, (
            f"服务已在运行：{url}（PID {old_pid}，知识库 {kb_items} 条），本次未重复启动。\n"
            f"打开页面直接用它即可；如需用新代码重启，请加 --force：\n"
            f"    python api.py --port {port} --force"
        ), EXIT_ALREADY_RUNNING

    if not isinstance(old_pid, int) or not pid_alive(old_pid):
        return False, (
            f"启动失败：端口 {port} 上确认是本服务实例，但无法定位其进程（PID {old_pid}）。\n"
            f"请手动结束该进程后重试。"
        ), EXIT_PORT_CONFLICT

    print(f"检测到旧实例（PID {old_pid}），正在停止…", file=sys.stderr)
    if not terminate_pid(old_pid):
        return False, (
            f"启动失败：无法停止旧实例 PID {old_pid}，请手动结束后重试。"
        ), EXIT_PORT_CONFLICT
    if not wait_port_free(host, port):
        return False, f"启动失败：旧实例已结束，但端口 {port} 仍未释放。", EXIT_PORT_CONFLICT
    print(f"旧实例已停止，正在以新配置启动…", file=sys.stderr)
    return True, "", EXIT_OK


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="知识库型客服 · HTTP 入口")
    # 托管环境通过 PORT 注入公开端口；本地默认仍为 8765。
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8765")))
    parser.add_argument("--kb", default=None, help="知识库 JSON 路径")
    parser.add_argument("--config", default=None, help="配置文件路径")
    parser.add_argument("--admin-password", default=None, help="管理员密码（默认取环境变量 KB_ADMIN_PASSWORD 或 123456）")
    parser.add_argument(
        "--force", action="store_true",
        help="端口被本服务的旧实例占用时，先停止旧实例再启动（不会结束其他程序）",
    )
    parser.add_argument(
        "--allow-origin", action="append", default=None, metavar="ORIGIN",
        help="允许嵌入的站点源，可重复传入，例如 --allow-origin https://shop.example.com；"
             "传 * 表示放开所有来源（不建议）；默认只允许同源",
    )
    parser.add_argument(
        "--rate-limit", default=None, metavar="N/SEC",
        help=f"每 IP 每 SEC 秒最多 N 次提问，默认 {DEFAULT_RATE_LIMIT}",
    )
    args = parser.parse_args(argv)
    host, port = args.host, args.port

    can_start, message, code = resolve_startup_conflict(host, port, args.force)
    if not can_start:
        print(message, file=sys.stderr)
        return code

    try:
        db = Database()
        service = CustomerService(kb_path=args.kb, config_path=args.config, db=db)
        server = create_server(
            host, port, service,
            admin_password=args.admin_password,
            allowed_origins=args.allow_origin,
            rate_limit=args.rate_limit,
            db=db,
        )
    except (KnowledgeBaseError, ValueError, OSError) as exc:
        winerror = getattr(exc, "winerror", None)
        errno = getattr(exc, "errno", None)
        if winerror == 10048 or errno in (98, 10048):
            print(
                f"启动失败：端口 {port} 在启动瞬间被其他程序抢占，请稍后重试或改用其他端口。",
                file=sys.stderr,
            )
            return EXIT_PORT_CONFLICT
        print(f"启动失败：{exc}", file=sys.stderr)
        return EXIT_FAILED

    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    record_written = False
    if actual_port > 0:
        record_written = write_pid_record({
            "pid": os.getpid(),
            "host": host,
            "port": actual_port,
            "started_at": time.time(),
        })
    print(f"客服已启动：{url} （知识库 {len(service.kb.items)} 条，PID {os.getpid()}）", flush=True)
    origins = server.allowed_origins  # type: ignore[attr-defined]
    limit, window = parse_rate_limit(args.rate_limit or os.environ.get("KB_RATE_LIMIT", DEFAULT_RATE_LIMIT))
    print(
        "允许来源：" + ("全部（*）" if "*" in origins else ("仅同源" if not origins else "、".join(origins)))
        + f"；限流：每 IP {window}s 内 {limit} 次",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()
        if record_written:
            clear_pid_record(os.getpid())
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
