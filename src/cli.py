# ============================================================
# 客服交互入口（命令行）
# 运行：python cli.py
#       python cli.py --kb path/to/faq.json --config config.json
# ============================================================
from __future__ import annotations

import argparse
import sys

from config import Settings, load_settings
from knowledge_base import KnowledgeBaseError
from service import CustomerService

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except AttributeError:
    pass

HELP = """可用命令：
  /help          显示帮助
  /list          查看知识库条目
  /add           交互式新增一条知识
  /delete <id>   按 id 删除知识
  /reload        从磁盘重新加载知识库
  /history       查看当前会话轮数
  /tickets       查看最近 10 条人工工单
  /clear         清空当前会话上下文
  /config        查看当前生效配置
  /quit          退出（也可直接输入 exit）"""


def _print_response(response) -> None:
    print(f"\n客服> {response.answer}")
    if response.source == "tool":
        state = "成功" if response.tool_ok else "失败"
        print(f"  [业务] 工具：{response.tool or response.intent}（{state}）")
    elif response.source == "handoff":
        print(f"  [工单] 编号：{response.ticket_id or '未创建'}")
    elif response.source == "guardrail":
        print(f"  [护栏] 已拦截：{', '.join(response.guardrail_flags)}")
    elif response.matched:
        print(
            f"  [命中] 标准问：{response.question} | 分类：{response.category} "
            f"| 置信度：{response.confidence:.2f}"
        )
    else:
        print(f"  [兜底] 未找到可靠答案（来源：{response.source}）")
    if response.pending_slot:
        print(f"  [待补充] {response.pending_slot}")
    if response.redactions:
        print(f"  [脱敏] 已处理 {response.redactions} 处个人信息")
    if response.needs_human and response.source != "handoff":
        print("  [提示] 建议转人工处理")
    if response.suggestions:
        print("  [猜你想问] " + " / ".join(response.suggestions))


def _interactive_add(service: CustomerService) -> None:
    print("\n新增知识（直接回车可跳过可选项）")
    question = input("标准问法：").strip()
    answer = input("回答内容：").strip()
    if not question or not answer:
        print("已取消：标准问法和回答内容不能为空")
        return
    aliases = [part.strip() for part in input("别名（逗号分隔）：").split(",") if part.strip()]
    category = input("分类（默认 通用）：").strip() or "通用"
    keywords = [part.strip() for part in input("关键词（逗号分隔）：").split(",") if part.strip()]
    try:
        item = service.add_knowledge({
            "question": question,
            "answer": answer,
            "aliases": aliases,
            "category": category,
            "keywords": keywords,
        })
    except KnowledgeBaseError as exc:
        print(f"新增失败：{exc}")
        return
    print(f"已新增知识：{item.id}（知识库已保存并重新建立索引）")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="知识库型客服 · 命令行入口")
    parser.add_argument("--kb", default=None, help="知识库 JSON 路径")
    parser.add_argument("--config", default=None, help="配置文件 config.json 路径")
    args = parser.parse_args(argv)

    try:
        service = CustomerService(kb_path=args.kb, config_path=args.config)
    except (KnowledgeBaseError, ValueError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 1

    print(f"知识库已加载：{len(service.kb.items)} 条（{service.kb_path}）")
    print(HELP)
    while True:
        try:
            text = input("\n你> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n再见")
            return 0
        if not text:
            continue
        if text.lower() in {"/quit", "/exit", "exit", "quit"}:
            print("再见")
            return 0
        if text == "/help":
            print(HELP)
            continue
        if text == "/list":
            for item in service.kb.items:
                state = "启用" if item.enabled else "停用"
                print(f"  [{item.id}] {item.question}（{item.category} · {state}）")
            continue
        if text == "/add":
            _interactive_add(service)
            continue
        if text.startswith("/delete "):
            item_id = text.split(maxsplit=1)[1].strip()
            print("已删除" if service.delete_knowledge(item_id) else f"未找到 id：{item_id}")
            continue
        if text == "/reload":
            try:
                service.reload()
                print(f"已重新加载：{len(service.kb.items)} 条")
            except (KnowledgeBaseError, ValueError) as exc:
                print(f"重新加载失败：{exc}")
            continue
        if text == "/history":
            print(f"当前会话保留 {len(service.history)} 条消息")
            continue
        if text == "/tickets":
            tickets = service.list_tickets(10)
            if not tickets:
                print("暂无人工工单")
            for ticket in tickets:
                print(
                    f"  [{ticket['id']}] {ticket['reason']} "
                    f"（{ticket['priority']} · {ticket['status']} · {ticket['created_at']}）"
                )
            continue
        if text == "/clear":
            service.clear_history()
            print("会话上下文已清空")
            continue
        if text == "/config":
            settings: Settings = service.settings
            for key in ("top_k", "min_score", "min_confidence", "high_confidence",
                        "context_max_turns", "fallback_text"):
                print(f"  {key} = {getattr(settings, key)}")
            continue

        try:
            _print_response(service.chat(text))
        except KnowledgeBaseError as exc:
            print(f"本轮出错：{exc}")


if __name__ == "__main__":
    raise SystemExit(main())
