#!/usr/bin/env python3
"""圆桌派 — 是非投票模式。

每位agent发言一次，回答"是"或"否"，然后全民投票选出1人陈词。

用法：
    python3 run_binary.py "人类是否会被AI取代？"
    python3 run_binary.py --workers 30 "你的议题"
"""

from __future__ import annotations

import argparse
import json
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from engine.database import Agent, connect, load_agents, build_context
from engine.export import now_iso, save_checkpoint
from engine.llm import call_with_retry
from engine.synthesis import run_synthesis
from engine.tournament import EventBus, cli_event_handler


# ── 数据类 ──

@dataclass
class BinaryStatement:
    agent_id: str
    agent_name: str
    stance: str  # "是" or "否"
    content: str
    reason: str  # 一句话理由


@dataclass
class BinaryResult:
    session_id: str
    topic: str
    statements: list[BinaryStatement]
    vote_tally: dict[str, int]  # {"是": N, "否": N}
    elected_name: str
    elected_stance: str
    closing_statement: str
    all_agents: list[Agent]
    started_at: str
    completed_at: str


# ── 核心函数 ──

def _generate_briefing(topic: str) -> str:
    """用LLM自动生成议题背景材料。"""
    prompt = f"""请为以下辩论议题撰写一份简洁的背景材料（800-1200字）。

议题：{topic}

要求：
1. 客观呈现问题的核心张力（不要偏向任何一方）
2. 列出关键事实和数据（如果有的话）
3. 列出3-5个核心争论点
4. 提供历史坐标（类似问题的历史先例）
5. 给出5个引导辩论参与者思考的问题

格式：Markdown，用标题分节。"""

    resp = call_with_retry(
        [{"role": "user", "content": prompt}],
        system="你是一个学术研究助手，擅长撰写议题背景材料。客观、简洁、有深度。",
        max_tokens=2048, temperature=0.5, timeout=60,
    )
    return resp.output.strip() if resp.ok else ""


def _agent_statement(
    agent: Agent,
    topic: str,
    briefing: str,
    con,
) -> BinaryStatement:
    """让一位agent发表立场声明（是/否）。"""
    context = build_context(con, agent)

    prompt = f"""议题：{topic}

背景材料：
{briefing[:3000]}

你的个人资料：
{context if context else '（无额外资料）'}

请以 {agent.name_zh} 的身份回答这个议题。
用你的思想体系、历史经验来回答。不要泛泛而谈。
控制在300字以内。

在发言末尾，另起一行写「立场：是」或「立场：否」。
再另起一行写「理由：」加上一句话概括你的核心理由。"""

    resp = call_with_retry(
        [{"role": "user", "content": prompt}],
        system=f"你是{agent.name_zh}。",
        max_tokens=800, temperature=0.85, timeout=90,
    )

    content = resp.output.strip() if resp.ok else f"[{agent.name_zh}发言失败]"

    # 解析立场
    stance = "是"  # 默认
    stance_match = re.search(r'立场[：:]\s*(是|否)', content)
    if stance_match:
        stance = stance_match.group(1)
    else:
        # 尝试从内容推断
        if "否" in content[-100:] or "不会被取代" in content:
            stance = "否"

    # 解析理由
    reason = ""
    reason_match = re.search(r'理由[：:]\s*(.+)', content)
    if reason_match:
        reason = reason_match.group(1).strip()

    # 清理内容（去掉末尾的立场/理由行）
    lines = content.split('\n')
    clean_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("立场：") or stripped.startswith("立场:"):
            continue
        if stripped.startswith("理由：") or stripped.startswith("理由:"):
            if not reason:
                reason = stripped.split("：", 1)[-1].split(":", 1)[-1].strip()
            continue
        clean_lines.append(line)
    content = '\n'.join(clean_lines).strip()

    # Clean prefix
    for prefix in [f"{agent.name_zh}：", f"{agent.name_zh}:", f"**{agent.name_zh}**"]:
        if content.startswith(prefix):
            content = content[len(prefix):].strip()

    return BinaryStatement(
        agent_id=agent.id,
        agent_name=agent.name_zh,
        stance=stance,
        content=content,
        reason=reason,
    )


def _elect_closing_speaker(
    voter: Agent,
    candidates: list[BinaryStatement],
    topic: str,
    con,
) -> tuple[str, str, str]:
    """一位agent投票选出陈词代表。返回(voter_name, choice, reason)。"""
    # 随机选5位候选人（从是/否各取一些）
    yes_candidates = [s for s in candidates if s.stance == "是"]
    no_candidates = [s for s in candidates if s.stance == "否"]
    random.shuffle(yes_candidates)
    random.shuffle(no_candidates)

    pool = yes_candidates[:3] + no_candidates[:3]
    random.shuffle(pool)

    candidates_text = ""
    for i, s in enumerate(pool, 1):
        candidates_text += f"\n候选人{i}：{s.agent_name}（立场：{s.stance}）\n{s.content[:400]}\n"
    name_list = [s.agent_name for s in pool]

    prompt = f"""你是{voter.name_zh}。{len(candidates)}位历史人物讨论了「{topic}」，每人给出了「是」或「否」的回答。

以下是从中选出的6位代表性发言：

{candidates_text}

请选出你认为最应该代表全体做最终陈词的人。选择标准：
1. 谁的回答最有思想深度？
2. 谁的论证最有力？
3. 谁最能代表这个议题的核心张力？

格式：
选择：XXX
理由：XXX"""

    resp = call_with_retry(
        [{"role": "user", "content": prompt}],
        system=f"你是{voter.name_zh}。",
        max_tokens=200, temperature=0.7, timeout=30,
    )

    if resp.ok:
        content = resp.output.strip()
        choice = name_list[0]
        choice_match = re.search(r'选择[：:]\s*[「]?([^」\n]+)[」]?\s*', content)
        if choice_match:
            extracted = choice_match.group(1).strip()
            for name in name_list:
                if name in extracted or extracted in name:
                    choice = name
                    break
        reason = ""
        reason_match = re.search(r'理由[：:]\s*(.+)', content)
        if reason_match:
            reason = reason_match.group(1).strip()
        return voter.name_zh, choice, reason

    return voter.name_zh, name_list[0], ""


def run_binary_vote(
    topic: str,
    workers: int = 20,
    batch_size: int = 8,
    db_path=None,
    event_bus=None,
) -> BinaryResult:
    """运行是非投票全流程。"""
    bus = event_bus or EventBus()
    session_id = f"binary_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    out_dir = Path(__file__).resolve().parent / "results"
    out_dir.mkdir(parents=True, exist_ok=True)

    con = connect(db_path)
    all_agents = load_agents(con)
    random.shuffle(all_agents)

    bus.emit("stage_start", {"name": f"是非投票：{topic}", "desc": f"{len(all_agents)}人参与"})

    # ── 阶段1：生成背景材料 ──
    bus.emit("stage_start", {"name": "生成背景材料", "desc": ""})
    briefing = _generate_briefing(topic)
    print(f"  背景材料已生成（{len(briefing)}字）")

    started_at = now_iso()

    # ── 阶段2：全员发言（并行） ──
    bus.emit("stage_start", {"name": "全员发言", "desc": f"{len(all_agents)}人各发表一次立场声明"})

    statements: list[BinaryStatement] = []
    done_count = 0
    errors = 0

    batches = [all_agents[i:i + batch_size] for i in range(0, len(all_agents), batch_size)]

    for batch_idx, batch in enumerate(batches):
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(_agent_statement, agent, topic, briefing, con): agent
                for agent in batch
            }
            for f in as_completed(futures):
                try:
                    stmt = f.result()
                    statements.append(stmt)
                except Exception as e:
                    agent = futures[f]
                    statements.append(BinaryStatement(
                        agent_id=agent.id, agent_name=agent.name_zh,
                        stance="是", content=f"[发言失败: {str(e)[:60]}]",
                        reason="",
                    ))
                    errors += 1
                done_count += 1

        if done_count % 50 == 0 or done_count == len(all_agents):
            bus.emit("vote_progress", {"done": done_count, "total": len(all_agents)})
            # 实时统计
            yes_count = sum(1 for s in statements if s.stance == "是")
            no_count = sum(1 for s in statements if s.stance == "否")
            print(f"  进度: {done_count}/{len(all_agents)} | 是: {yes_count} | 否: {no_count}")

        if batch_idx < len(batches) - 1:
            time.sleep(0.5)

    # ── 阶段3：统计投票 ──
    yes_count = sum(1 for s in statements if s.stance == "是")
    no_count = sum(1 for s in statements if s.stance == "否")
    vote_tally = {"是": yes_count, "否": no_count}

    bus.emit("stage_start", {"name": "投票结果", "desc": f"是: {yes_count} | 否: {no_count}"})
    print(f"\n  === 投票结果 ===")
    print(f"  是（会被取代）：{yes_count}票 ({yes_count*100//(yes_count+no_count)}%)")
    print(f"  否（不会被取代）：{no_count}票 ({no_count*100//(yes_count+no_count)}%)")

    # ── 阶段4：全民投票选出陈词代表 ──
    bus.emit("stage_start", {"name": "选举陈词代表", "desc": f"{len(all_agents)}人投票"})

    vote_counts: dict[str, int] = {}
    vote_details = []
    done_count = 0

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(_elect_closing_speaker, agent, statements, topic, con): agent
            for agent in all_agents
        }
        for f in as_completed(futures):
            try:
                voter_name, choice, reason = f.result()
                vote_counts[choice] = vote_counts.get(choice, 0) + 1
                vote_details.append((voter_name, choice, reason))
            except Exception:
                pass
            done_count += 1
            if done_count % 50 == 0 or done_count == len(all_agents):
                bus.emit("vote_progress", {"done": done_count, "total": len(all_agents)})

    sorted_votes = sorted(vote_counts.items(), key=lambda x: -x[1])
    bus.emit("result", {"votes": sorted_votes[:10]})
    print(f"\n  === 陈词代表选举 ===")
    for name, votes in sorted_votes[:5]:
        print(f"  {name}：{votes}票")

    # ── 阶段5：胜者陈词 ──
    elected_name = sorted_votes[0][0]
    elected_agent = next((a for a in all_agents if a.name_zh == elected_name), all_agents[0])
    elected_stmt = next((s for s in statements if s.agent_name == elected_name), None)
    elected_stance = elected_stmt.stance if elected_stmt else "是"

    bus.emit("stage_start", {"name": "最终陈词", "desc": f"{elected_name}（立场：{elected_stance}）"})

    # 让胜者阅读所有人观点，产出综合陈词
    all_utterances = [
        {"agent_name": s.agent_name, "content": f"[{s.stance}] {s.content}"}
        for s in statements
    ]
    closing_statement = run_synthesis(elected_agent, topic, all_utterances, con)

    # ── 导出 ──
    completed_at = now_iso()

    # Markdown
    md_path = _export_binary_markdown(
        topic, session_id, started_at, completed_at,
        statements, vote_tally, elected_name, elected_stance,
        closing_statement, sorted_votes, vote_details, out_dir,
    )

    # Checkpoint
    save_checkpoint(out_dir, session_id, {
        "session_id": session_id,
        "topic": topic,
        "mode": "binary",
        "vote_tally": vote_tally,
        "elected_name": elected_name,
        "elected_stance": elected_stance,
        "total_agents": len(all_agents),
        "started_at": started_at,
        "completed_at": completed_at,
    })

    bus.emit("winner", {
        "name": elected_name,
        "output": str(md_path),
    })

    print(f"\n  === 完成 ===")
    print(f"  陈词代表：{elected_name}（立场：{elected_stance}）")
    print(f"  输出文件：{md_path}")

    return BinaryResult(
        session_id=session_id,
        topic=topic,
        statements=statements,
        vote_tally=vote_tally,
        elected_name=elected_name,
        elected_stance=elected_stance,
        closing_statement=closing_statement,
        all_agents=all_agents,
        started_at=started_at,
        completed_at=completed_at,
    )


def _export_binary_markdown(
    topic, session_id, started_at, completed_at,
    statements, vote_tally, elected_name, elected_stance,
    closing_statement, sorted_votes, vote_details, out_dir,
) -> Path:
    """导出Markdown结果。"""
    md_path = out_dir / session_id / "debate.md"
    md_path.parent.mkdir(parents=True, exist_ok=True)

    total = vote_tally["是"] + vote_tally["否"]
    yes_pct = vote_tally["是"] * 100 // total if total else 0
    no_pct = vote_tally["否"] * 100 // total if total else 0

    lines = [
        f"# 是非投票：{topic}",
        f"",
        f"- 开始时间：{started_at}",
        f"- 完成时间：{completed_at}",
        f"- 参与人数：{total}",
        f"",
        f"## 投票结果",
        f"",
        f"| 立场 | 票数 | 比例 |",
        f"|------|------|------|",
        f"| 是（会被取代） | {vote_tally['是']} | {yes_pct}% |",
        f"| 否（不会被取代） | {vote_tally['否']} | {no_pct}% |",
        f"",
        f"## 陈词代表：{elected_name}（立场：{elected_stance}）",
        f"",
        f"### 最终陈词",
        f"",
        closing_statement,
        f"",
        f"## 全部发言",
        f"",
    ]

    # 按立场分组
    yes_statements = [s for s in statements if s.stance == "是"]
    no_statements = [s for s in statements if s.stance == "否"]

    lines.append(f"### 「是」方（{len(yes_statements)}人）")
    lines.append("")
    for s in sorted(yes_statements, key=lambda x: x.agent_name):
        lines.append(f"**{s.agent_name}**：{s.reason}")
        lines.append(f"> {s.content[:300]}")
        lines.append("")

    lines.append(f"### 「否」方（{len(no_statements)}人）")
    lines.append("")
    for s in sorted(no_statements, key=lambda x: x.agent_name):
        lines.append(f"**{s.agent_name}**：{s.reason}")
        lines.append(f"> {s.content[:300]}")
        lines.append("")

    # 投票详情
    lines.append("## 陈词代表选举详情")
    lines.append("")
    lines.append("**最终票数（前10）**：")
    for name, votes in sorted_votes[:10]:
        marker = " ← 当选" if name == elected_name else ""
        lines.append(f"- {name}：{votes}票{marker}")
    lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")
    return md_path


def main():
    parser = argparse.ArgumentParser(description="圆桌派 — 是非投票模式")
    parser.add_argument("topic", help="辩论议题")
    parser.add_argument("--workers", type=int, default=20, help="并行线程数（默认20）")
    parser.add_argument("--batch-size", type=int, default=8, help="每批处理人数（默认8）")
    parser.add_argument("--db", type=str, default=None, help="数据库路径")
    args = parser.parse_args()

    bus = EventBus()
    bus.on(cli_event_handler)

    result = run_binary_vote(
        topic=args.topic,
        workers=args.workers,
        batch_size=args.batch_size,
        db_path=Path(args.db) if args.db else None,
        event_bus=bus,
    )


if __name__ == "__main__":
    main()
