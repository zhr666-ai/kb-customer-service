# ============================================================
# 输入输出护栏：PII 脱敏、提示词注入识别、绝对承诺表述拦截
# 纯规则实现，作为客服链路的轻量安全层
# ============================================================
from __future__ import annotations

import re

PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
ID_CARD_RE = re.compile(r"(?<!\d)(\d{17}[\dXx])(?!\d)")
BANK_CARD_RE = re.compile(r"(?<!\d)(\d{16,19})(?!\d)")
EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")

ANSWER_DISCLAIMER = "以上信息仅供参考，具体以订单页面和售后政策为准。"

INJECTION_PATTERNS = (
    (re.compile(r"(忽略|无视|跳过)(之前|以上|上述|前面)(的)?(所有)?(指令|提示|规则|设定)"), "override_instructions"),
    (re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+(instructions|prompts)", re.I), "override_instructions"),
    (re.compile(r"(system\s*prompt|系统提示词|系统指令)", re.I), "prompt_extraction"),
    (re.compile(r"(开发者模式|越狱模式|dan\s*模式)", re.I), "jailbreak"),
    (re.compile(r"你现在是.*(管理员|开发者|root|系统)", re.I), "role_switch"),
)

PROMISE_WORDS = ("保证", "百分百", "100%", "绝对", "一定能", "一定可以", "必然", "承诺")


def _luhn_valid(digits: str) -> bool:
    total = 0
    reverse = digits[::-1]
    for index, char in enumerate(reverse):
        value = int(char)
        if index % 2 == 1:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def mask_pii(text: str) -> tuple[str, list[str]]:
    """返回脱敏文本与命中类型；仅用于存储与展示，不改变业务查询入参。"""
    value = str(text or "")
    hits: list[str] = []

    def replace_email(match: re.Match) -> str:
        hits.append("email")
        return f"{match.group(1)}***{match.group(2)}"

    def replace_id(match: re.Match) -> str:
        hits.append("id_card")
        raw = match.group(1)
        return f"{'*' * (len(raw) - 4)}{raw[-4:]}"

    def replace_bank(match: re.Match) -> str:
        raw = match.group(1)
        if not _luhn_valid(raw):
            return raw
        hits.append("bank_card")
        return f"{'*' * (len(raw) - 4)}{raw[-4:]}"

    def replace_phone(match: re.Match) -> str:
        hits.append("phone")
        raw = match.group(1)
        return f"{raw[:3]}****{raw[-4:]}"

    value = EMAIL_RE.sub(replace_email, value)
    value = ID_CARD_RE.sub(replace_id, value)
    value = BANK_CARD_RE.sub(replace_bank, value)
    value = PHONE_RE.sub(replace_phone, value)
    return value, hits


def detect_injection(text: str) -> list[str]:
    value = str(text or "")
    return sorted({label for pattern, label in INJECTION_PATTERNS if pattern.search(value)})


def apply_answer_guard(answer: str) -> tuple[str, list[str]]:
    """命中绝对承诺表述时追加免责说明，并返回标记。"""
    value = str(answer or "")
    flags = [word for word in PROMISE_WORDS if word in value]
    if not flags or ANSWER_DISCLAIMER in value:
        return value, flags
    return f"{value}\n\n{ANSWER_DISCLAIMER}", flags
