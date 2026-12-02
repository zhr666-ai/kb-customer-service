# ============================================================
# 配置：本子文件夹独立持有，不读写项目其他位置
# 优先级：函数传参 > config.json > 代码默认值
# ============================================================
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_KB_PATH = PACKAGE_DIR / "data" / "faq.json"
DEFAULT_CONFIG_PATH = PACKAGE_DIR / "config.json"


@dataclass
class Settings:
    """客服问答的可调参数。字段含义见 README.md。"""

    top_k: int = 3
    min_score: float = 0.20          # 原始 BM25+加分低于此值直接丢弃
    min_confidence: float = 0.34     # 归一化置信度低于此值走兜底
    high_confidence: float = 0.60    # 低于此值但高于门槛时附转人工提示
    exact_bonus: float = 0.80        # 与标准问法/别名完全一致时的加分
    contains_bonus: float = 0.35     # 互为子串时的加分
    keyword_bonus: float = 0.12      # 关键词覆盖加分上限
    context_max_turns: int = 3       # 用于指代消解的近期轮数
    chinese_ngrams: tuple[int, ...] = (1, 2, 3)
    single_char_weight: float = 0.35 # 中文单字 gram 的降权系数
    llm_enabled: bool = True         # 命中知识后用大模型润色（无 API Key 时自动回退）
    llm_model: str = ""              # 留空则读环境变量 KB_LLM_MODEL
    fallback_text: str = (
        "抱歉，我暂时没有在知识库中找到可靠答案，不能随便给您一个不准确的回复。"
        "您可以换个说法再问一次，或联系人工客服。"
    )
    handoff_hint: str = (
        "如果以上回答没有解决您的问题，可以输入“转人工”获取进一步帮助。"
    )
    handoff_text: str = (
        "已为您创建人工工单 {ticket_id}，客服会在工作时间内尽快联系您。"
        "您也可以继续描述问题，我会先帮您记录。"
    )
    small_talk: dict[str, str] = field(default_factory=lambda: {
        "你好": "您好，很高兴为您服务。请问有什么可以帮您？",
        "您好": "您好，很高兴为您服务。请问有什么可以帮您？",
        "hi": "您好，请问有什么可以帮您？",
        "谢谢": "不客气，还有其他问题需要帮忙吗？",
        "谢谢你": "不客气，还有其他问题需要帮忙吗？",
        "再见": "感谢您的咨询，祝您生活愉快。",
    })

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        if not isinstance(data, dict):
            raise ValueError("配置必须是 JSON 对象")
        known = {f for f in cls.__dataclass_fields__}
        clean = {k: v for k, v in data.items() if k in known}
        if "chinese_ngrams" in clean:
            values = clean["chinese_ngrams"]
            if not isinstance(values, (list, tuple)) or not all(isinstance(v, int) and v > 0 for v in values):
                raise ValueError("chinese_ngrams 必须是正整数数组")
            clean["chinese_ngrams"] = tuple(values)
        if "top_k" in clean and (not isinstance(clean["top_k"], int) or clean["top_k"] < 1):
            raise ValueError("top_k 必须是正整数")
        if "context_max_turns" in clean and (
            not isinstance(clean["context_max_turns"], int) or clean["context_max_turns"] < 0
        ):
            raise ValueError("context_max_turns 必须是非负整数")
        for key in ("min_score", "min_confidence", "high_confidence", "exact_bonus",
                    "contains_bonus", "keyword_bonus", "single_char_weight"):
            if key in clean and not isinstance(clean[key], (int, float)):
                raise ValueError(f"{key} 必须是数字")
        if "small_talk" in clean and not isinstance(clean["small_talk"], dict):
            raise ValueError("small_talk 必须是对象")
        if "llm_enabled" in clean and not isinstance(clean["llm_enabled"], bool):
            raise ValueError("llm_enabled 必须是布尔值")
        if "llm_model" in clean and not isinstance(clean["llm_model"], str):
            raise ValueError("llm_model 必须是字符串")
        return cls(**clean)

    def to_dict(self) -> dict:
        return asdict(self)


def load_settings(path: str | Path | None = None) -> Settings:
    """读取 config.json；文件不存在时返回默认值。"""
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    if not target.is_file():
        return Settings()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"配置文件读取失败：{target}（{exc}）") from exc
    return Settings.from_dict(data)


def save_settings(data: dict, path: str | Path | None = None) -> Settings:
    """把局部配置合并进 config.json 并原子写入，返回生效后的 Settings。"""
    if not isinstance(data, dict):
        raise ValueError("配置必须是 JSON 对象")
    target = Path(path) if path else DEFAULT_CONFIG_PATH
    current: dict = {}
    if target.is_file():
        try:
            current = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"配置文件读取失败：{target}（{exc}）") from exc
        if not isinstance(current, dict):
            raise ValueError("现有配置文件格式无效")
    merged = {**current, **data}
    settings = Settings.from_dict(merged)
    payload = json.dumps(settings.to_dict(), ensure_ascii=False, indent=2) + "\n"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return settings
