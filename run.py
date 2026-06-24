#!/usr/bin/env python3
"""圆桌派 CLI 入口 — 支持多种赛制和模式。

用法：
    # 标准淘汰赛（默认）
    python3 run.py "你的议题"

    # 指定人数和赛制
    python3 run.py --mode elimination --group-size 10 "你的议题"
    python3 run.py --mode roundtable --rounds 5 "你的议题"
    python3 run.py --mode hybrid "你的议题"

    # 元评论（基于前轮实录）
    python3 run.py --mode meta --prev-session roundtable_20260511_000950 "你的议题"

    # 前3深度对决
    python3 run.py --mode top3 --prev-session roundtable_20260511_004640 "你的议题"
"""

from __future__ import annotations

import argparse
from pathlib import Path

from engine.tournament import (
    TournamentConfig, TournamentResult, EventBus,
    cli_event_handler, run_tournament,
)


def main():
    parser = argparse.ArgumentParser(description="圆桌派：历史人物思想圆桌辩论")
    parser.add_argument("topic", help="辩论议题")
    parser.add_argument("--mode", default="elimination",
                        choices=["elimination", "roundtable", "hybrid", "meta", "top3"],
                        help="赛制模式（默认elimination）")
    parser.add_argument("--group-size", type=int, default=10, help="每组人数（默认10）")
    parser.add_argument("--advancers", type=int, default=2, help="每组晋级人数（默认2）")
    parser.add_argument("--rounds", type=int, default=5, help="圆桌会议轮数（默认5）")
    parser.add_argument("--prev-session", default=None, help="前轮session ID（meta/top3模式）")
    parser.add_argument("--db", type=str, default=None, help="数据库路径")
    parser.add_argument("--agents", type=str, default=None, help="agent ID列表文件路径（每行一个ID）")
    parser.add_argument("--no-quality-gate", action="store_true", help="关闭质量门控")
    parser.add_argument("--briefing-file", type=str, default=None, help="议题材料文件路径（Markdown格式）")
    args = parser.parse_args()

    db_path = Path(args.db) if args.db else None

    # 加载agent列表
    agent_ids = None
    if args.agents:
        agent_path = Path(args.agents)
        if agent_path.exists():
            agent_ids = [line.strip() for line in agent_path.read_text().splitlines() if line.strip()]
        else:
            print(f"错误：agent列表文件不存在：{args.agents}")
            return

    # 加载议题材料
    briefing = ""
    if args.briefing_file:
        briefing_path = Path(args.briefing_file)
        if briefing_path.exists():
            briefing = briefing_path.read_text(encoding='utf-8')
            print(f"已加载议题材料：{briefing_path} ({len(briefing)}字)")
        else:
            print(f"错误：议题材料文件不存在：{args.briefing_file}")
            return

    config = TournamentConfig(
        mode=args.mode,
        group_size=args.group_size,
        advancers_per_group=args.advancers,
        roundtable_rounds=args.rounds,
        quality_gate=not args.no_quality_gate,
        prev_session=args.prev_session,
    )

    # 设置事件总线
    bus = EventBus()
    bus.on(cli_event_handler)

    # 运行
    result = run_tournament(
        topic=args.topic,
        config=config,
        db_path=db_path,
        event_bus=bus,
        agent_ids=agent_ids,
        briefing=briefing,
    )


if __name__ == "__main__":
    main()
