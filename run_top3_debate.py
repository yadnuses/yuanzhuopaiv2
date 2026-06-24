#!/usr/bin/env python3
"""圆桌派·前3深度辩论 — 便捷别名，内部调用tournament引擎。

用法：python3 run_top3_debate.py --prev-session roundtable_20260511_004640 "你的议题"
"""

from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine.tournament import TournamentConfig, EventBus, cli_event_handler, run_tournament


def main():
    import argparse
    parser = argparse.ArgumentParser(description="圆桌派·前3深度辩论")
    parser.add_argument("topic", help="辩论议题")
    parser.add_argument("--prev-session", required=True, help="前轮session ID")
    parser.add_argument("--db", type=str, default=None)
    args = parser.parse_args()

    config = TournamentConfig(
        mode="top3",
        prev_session=args.prev_session,
    )
    bus = EventBus()
    bus.on(cli_event_handler)

    run_tournament(
        topic=args.topic,
        config=config,
        db_path=Path(args.db) if args.db else None,
        event_bus=bus,
    )


if __name__ == "__main__":
    main()
