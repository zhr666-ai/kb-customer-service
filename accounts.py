# ============================================================
# 账号存储：注册、登录、密码散列
#
# 默认落在 SQLite（data/app.db 的 users 表），密码以 PBKDF2-SHA256
# 散列存储，不落明文。显式传入 path 时仍使用 JSON，便于独立脚本
# 或迁移场景。管理员账号不在本文件中，由启动参数 --admin-password
# （或环境变量 KB_ADMIN_PASSWORD）配置。
# ============================================================
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_\u4e00-\u9fa5]{2,20}$")
MIN_PASSWORD_CHARS = 6
MAX_PASSWORD_CHARS = 64
HASH_ITERATIONS = 120_000
ADMIN_USERNAME = "admin"
ROLE_USER = "user"
ROLE_ADMIN = "admin"


class AccountError(ValueError):
    """账号相关的业务错误（参数不合法、用户名重复等）。"""


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), HASH_ITERATIONS
    ).hex()
    return f"pbkdf2_sha256${HASH_ITERATIONS}${salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations_text, salt, digest = stored.split("$")
        iterations = int(iterations_text)
    except (AttributeError, ValueError):
        return False
    if algorithm != "pbkdf2_sha256" or iterations <= 0:
        return False
    calculated = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations
    ).hex()
    return secrets.compare_digest(calculated, digest)


def validate_username(username: str) -> str:
    username = (username or "").strip()
    if not USERNAME_PATTERN.match(username):
        raise AccountError("用户名需为 2–20 位中文、字母、数字或下划线")
    return username


def validate_password(password: str) -> str:
    if not isinstance(password, str):
        raise AccountError("密码格式不正确")
    if not MIN_PASSWORD_CHARS <= len(password) <= MAX_PASSWORD_CHARS:
        raise AccountError(f"密码长度需为 {MIN_PASSWORD_CHARS}–{MAX_PASSWORD_CHARS} 位")
    return password


class AccountStore:
    """普通用户账号存储，默认 SQLite，显式 path 时使用 JSON。"""

    def __init__(self, path: str | Path | None = None, db=None) -> None:
        self._lock = threading.Lock()
        self.db = None
        self.path: Path | None = None
        self._users: list[dict] = []
        if db is not None and path is None:
            self.db = db
        elif path is not None:
            self.path = Path(path)
            self._users = self._load()
        else:
            from database import Database
            self.db = Database()

    # ---- JSON 模式 -------------------------------------------------
    def _load(self) -> list[dict]:
        assert self.path is not None
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = raw.get("users") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return []
        users: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            username = item.get("username")
            password_hash = item.get("password_hash")
            if not isinstance(username, str) or not isinstance(password_hash, str):
                continue
            users.append({
                "id": item.get("id") or secrets.token_hex(8),
                "username": username,
                "password_hash": password_hash,
                "role": item.get("role") or ROLE_USER,
                "created_at": item.get("created_at") or time.time(),
            })
        return users

    def _save(self) -> None:
        assert self.path is not None
        payload = {"users": self._users, "updated_at": time.time()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    # ---- 查询与写入 ------------------------------------------------
    def count(self) -> int:
        if self.db is not None:
            return self.db.count("users")
        with self._lock:
            return len(self._users)

    def register(self, username: str, password: str) -> dict:
        username = validate_username(username)
        validate_password(password)
        if username.casefold() == ADMIN_USERNAME:
            raise AccountError("该用户名为系统保留，请换一个")
        user = {
            "id": secrets.token_hex(8),
            "username": username,
            "password_hash": hash_password(password),
            "role": ROLE_USER,
            "created_at": time.time(),
        }
        if self.db is not None:
            try:
                self.db.execute(
                    "INSERT INTO users(id, username, password_hash, role, created_at)"
                    " VALUES(?,?,?,?,?)",
                    (user["id"], username, user["password_hash"], ROLE_USER, user["created_at"]),
                )
            except sqlite3.IntegrityError as exc:
                raise AccountError("用户名已被注册") from exc
        else:
            with self._lock:
                for existing in self._users:
                    if existing["username"].casefold() == username.casefold():
                        raise AccountError("用户名已被注册")
                self._users.append(user)
                self._save()
        return {"username": username, "role": ROLE_USER, "created_at": user["created_at"]}

    def authenticate(self, username: str, password: str) -> dict | None:
        username = (username or "").strip()
        if not username or not isinstance(password, str):
            return None
        if self.db is not None:
            row = self.db.query_one(
                "SELECT username, password_hash, created_at FROM users"
                " WHERE username = ? COLLATE NOCASE",
                (username,),
            )
            if row is None:
                return None
            if not verify_password(password, row["password_hash"]):
                return None
            return {"username": row["username"], "role": ROLE_USER, "created_at": row["created_at"]}
        with self._lock:
            target = username.casefold()
            found = next(
                (u for u in self._users if u["username"].casefold() == target), None
            )
        if found is None or not verify_password(password, found["password_hash"]):
            return None
        return {
            "username": found["username"],
            "role": found.get("role") or ROLE_USER,
            "created_at": found["created_at"],
        }

    def list_public(self) -> list[dict]:
        if self.db is not None:
            rows = self.db.query(
                "SELECT username, created_at FROM users ORDER BY created_at DESC"
            )
            return [
                {"username": row["username"], "created_at": row["created_at"]}
                for row in rows
            ]
        with self._lock:
            return [
                {"username": user["username"], "created_at": user["created_at"]}
                for user in self._users
            ]
