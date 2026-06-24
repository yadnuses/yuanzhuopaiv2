#!/usr/bin/env python3
"""圆桌派 · 戏剧创作 — 479人共同讨论并创作一部完整戏剧。"""

from __future__ import annotations

import argparse
from pathlib import Path

from engine.tournament_drama import DramaConfig, run_drama_tournament


def main():
    parser = argparse.ArgumentParser(description="圆桌派 · 戏剧创作")
    parser.add_argument("topic", help="戏剧创作议题")
    parser.add_argument("--group-size", type=int, default=10, help="每组人数（默认10）")
    parser.add_argument("--rounds", type=int, default=4, help="每组讨论轮数（默认4）")
    parser.add_argument("--db", type=str, default=None, help="数据库路径")
    parser.add_argument("--agents", type=str, default=None, help="agent ID列表文件路径（每行一个ID）")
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

    config = DramaConfig(
        group_size=args.group_size,
        rounds=args.rounds,
    )

    # 运行
    result = run_drama_tournament(
        topic=args.topic,
        config=config,
        db_path=db_path,
        briefing=briefing,
        agent_ids=agent_ids,
    )


if __name__ == "__main__":
    main()
