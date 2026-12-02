# ============================================================
# 运营指标：问答分布、知识盲区（未命中问句）、满意度（CSAT）
#
# 三件事放在一个模块里，因为它们共享同一批运行时采样点：
#   - service.chat() 结束时记一次结果分布
#   - 兜底回答时额外把问句记进盲区表
#   - 前端点「有用/没用」时记一条评价
# 落盘用 JSONL 追加，读取时聚合；文件损坏的行直接跳过，不影响服务。
# ============================================================
from __future__ import annotations

import json
import os
import secrets
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
# 测试或临时环境可用 KB_METRICS_DIR 把指标文件重定向，避免污染演示数据
_METRICS_DIR = Path(os.environ.get("KB_METRICS_DIR") or (PACKAGE_DIR / "data"))
DEFAULT_GAP_PATH = _METRICS_DIR / "gaps.jsonl"
DEFAULT_FEEDBACK_PATH = _METRICS_DIR / "feedback.jsonl"

RATINGS = ("up", "down")
# 同一问句最多保留的采样条数，防止单机长时间运行后文件无限增长
MAX_GAP_LINES = 20000


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def normalize_question(text: str) -> str:
    """用于聚合的归一化：去空白、去常见标点、转小写。"""
    dropped = " \t\r\n，。！？、；：,.!?;:~～\"'“”‘’（）()【】[]{}<>《》"
    table = {ord(ch): None for ch in dropped}
    return str(text or "").translate(table).lower()[:60]


class MetricsStore:
    def __init__(
        self,
        gap_path: str | Path | None = None,
        feedback_path: str | Path | None = None,
        db=None,
    ) -> None:
        self.db = db if (db is not None and gap_path is None and feedback_path is None) else None
        self.gap_path = Path(gap_path) if gap_path else DEFAULT_GAP_PATH
        self.feedback_path = Path(feedback_path) if feedback_path else DEFAULT_FEEDBACK_PATH
        self._lock = threading.Lock()
        self._counts: Counter[str] = Counter()
        self._gaps: dict[str, dict] = {}
        self._feedback: list[dict] = []
        self._gap_lines = 0
        self._load()

    # ---- 读取历史 --------------------------------------------------
    def _load(self) -> None:
        if self.db is not None:
            for name, value in self.db.counters().items():
                self._counts[name] = int(value)
            for row in self.db.query(
                "SELECT norm, query, count, first_ts, last_ts FROM gaps"
            ):
                self._gaps[row["norm"]] = {
                    "key": row["norm"],
                    "count": int(row["count"]),
                    "last_ts": float(row["last_ts"]),
                    "sample": row["query"],
                }
            for row in self.db.query(
                "SELECT id, session_id, message_id, item_id, source, rating, comment,"
                " created_at FROM feedback ORDER BY created_at DESC LIMIT 5000"
            ):
                self._feedback.append(dict(row))
            self._feedback.reverse()
            return
        for row in self._iter_jsonl(self.gap_path):
            key = row.get("norm") or normalize_question(row.get("query", ""))
            if not key:
                continue
            self._ingest_gap(key, row.get("query", ""), row.get("ts") or time.time())
        for row in self._iter_jsonl(self.feedback_path):
            if row.get("rating") in RATINGS:
                self._feedback.append(row)

    @staticmethod
    def _iter_jsonl(path: Path):
        if not path.is_file():
            return
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                yield item

    def _ingest_gap(self, key: str, query: str, ts: float) -> None:
        entry = self._gaps.get(key)
        if entry is None:
            self._gaps[key] = {"key": key, "count": 1, "last_ts": ts, "sample": query[:120]}
        else:
            entry["count"] += 1
            entry["last_ts"] = max(entry["last_ts"], ts)
            if len(query) < len(entry["sample"]):
                entry["sample"] = query[:120]

    def _append(self, path: Path, record: dict) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError:
            # 指标是旁路功能，落盘失败不能影响问答主链路
            return

    # ---- 采样 ------------------------------------------------------
    def record_chat(self, source: str, matched: bool, needs_human: bool = False,
                    handoff: bool = False) -> None:
        with self._lock:
            self._counts["queries"] += 1
            self._counts[f"source:{source}"] += 1
            self._counts["matched" if matched else "unmatched"] += 1
            if needs_human:
                self._counts["needs_human"] += 1
            if handoff:
                self._counts["handoff"] += 1
        if self.db is not None:
            names = ["queries", f"source:{source}", "matched" if matched else "unmatched"]
            if needs_human:
                names.append("needs_human")
            if handoff:
                names.append("handoff")
            try:
                self.db.add_counters(names)
            except Exception:
                pass

    def record_gap(self, query: str, session_id: str | None = None) -> None:
        text = str(query or "").strip()
        key = normalize_question(text)
        if not key:
            return
        now = time.time()
        with self._lock:
            self._ingest_gap(key, text, now)
            if self._gap_lines < MAX_GAP_LINES:
                self._gap_lines += 1
        if self.db is not None:
            try:
                self.db.execute(
                    "INSERT INTO gaps(norm, query, count, first_ts, last_ts) VALUES(?,?,1,?,?)"
                    " ON CONFLICT(norm) DO UPDATE SET count = count + 1,"
                    " last_ts = excluded.last_ts,"
                    " query = CASE WHEN length(excluded.query) < length(query)"
                    " THEN excluded.query ELSE query END",
                    (key, text[:120], now, now),
                )
            except Exception:
                pass
            return
        with self._lock:
            self._append(self.gap_path, {
                "query": text[:120], "norm": key, "session": (session_id or "")[:64], "ts": now,
            })

    def add_feedback(self, payload: dict) -> dict:
        rating = str(payload.get("rating") or "").strip().lower()
        if rating not in RATINGS:
            raise ValueError("rating 只能是 up 或 down")
        comment = str(payload.get("comment") or "").strip()[:300]
        record = {
            "id": f"F{secrets.token_hex(4).upper()}",
            "session_id": str(payload.get("session_id") or "")[:64],
            "message_id": str(payload.get("message_id") or "")[:64],
            "item_id": str(payload.get("item_id") or "")[:64],
            "source": str(payload.get("source") or "")[:32],
            "rating": rating,
            "comment": comment,
            "created_at": _iso(time.time()),
        }
        with self._lock:
            self._feedback.append(record)
            if len(self._feedback) > 5000:
                self._feedback = self._feedback[-5000:]
        if self.db is not None:
            try:
                self.db.execute(
                    "INSERT INTO feedback(id, session_id, message_id, item_id, source,"
                    " rating, comment, created_at) VALUES(?,?,?,?,?,?,?,?)",
                    (
                        record["id"], record["session_id"], record["message_id"],
                        record["item_id"], record["source"], record["rating"],
                        record["comment"], record["created_at"],
                    ),
                )
            except Exception:
                pass
            return record
        with self._lock:
            self._append(self.feedback_path, record)
        return record

    # ---- 读取 ------------------------------------------------------
    def gaps(self, limit: int = 50) -> list[dict]:
        with self._lock:
            items = [dict(v) for v in self._gaps.values()]
        items.sort(key=lambda item: (-item["count"], -item["last_ts"]))
        try:
            size = max(int(limit), 0)
        except (TypeError, ValueError):
            size = 50
        result = []
        for item in items[:size]:
            result.append({
                "query": item["sample"],
                "count": item["count"],
                "last_seen": _iso(item["last_ts"]),
            })
        return result

    def feedback(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return list(reversed(self._feedback[-max(int(limit), 0):]))

    def snapshot(self) -> dict:
        with self._lock:
            counts = Counter(self._counts)
            feedback = list(self._feedback)
            gap_total = len(self._gaps)
            gap_mentions = sum(item["count"] for item in self._gaps.values())
        queries = counts.get("queries", 0)
        matched = counts.get("matched", 0)
        up = sum(1 for f in feedback if f["rating"] == "up")
        down = sum(1 for f in feedback if f["rating"] == "down")
        rated = up + down
        return {
            "queries": queries,
            "matched": matched,
            "unmatched": counts.get("unmatched", 0),
            "hit_rate": round(matched / queries, 4) if queries else 0.0,
            "handoff": counts.get("handoff", 0),
            "handoff_rate": round(counts.get("handoff", 0) / queries, 4) if queries else 0.0,
            "needs_human": counts.get("needs_human", 0),
            "sources": {
                key.split(":", 1)[1]: value
                for key, value in counts.items() if key.startswith("source:")
            },
            "csat": {
                "up": up,
                "down": down,
                "rated": rated,
                "rate": round(up / rated, 4) if rated else 0.0,
            },
            "gap_topics": gap_total,
            "gap_mentions": gap_mentions,
        }
