"""戏剧创作引擎 — 479人共同讨论并创作一部完整戏剧。"""

from __future__ import annotations

import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from .database import Agent, build_context
from .llm import call_with_retry
from .config import GROUP_WORKERS, MAX_WORKERS

# ── 动态温度 ──
TEMP_BASELINE = 0.85
TEMP_MIN = 0.70
TEMP_MAX = 1.00


def _calc_temperature(quality_scores: dict[str, float]) -> float:
    if not quality_scores:
        return TEMP_BASELINE
    avg = sum(quality_scores.values()) / len(quality_scores)
    temp = TEMP_BASELINE + (avg - 3.0) * 0.06
    return max(TEMP_MIN, min(TEMP_MAX, round(temp, 2)))


# ── 提案解析 ──

def parse_proposal(content: str, valid_names: set[str], self_name: str) -> str:
    """从发言中提取支持的戏剧提案。"""
    # 匹配：支持：XXX / 选择：XXX / 提案：XXX
    for prefix in ['支持', '选择', '提案']:
        m = re.search(rf'{prefix}[：:]\s*[「《]?([^」》\n]+)[」》]?\s*$', content)
        if not m:
            m = re.search(rf'{prefix}[：:]\s*(.+?)(?:\n|$)', content)
        if m:
            extracted = m.group(1).strip()
            if extracted in valid_names:
                return extracted
            for name in valid_names:
                if name in extracted or extracted in name:
                    return name
    return self_name


# ── 轮次设计 ──

DRAMA_ROUNDS = [
    (1, "提案",
     "提出你认为最值得写的戏剧构思。\n"
     "要求：\n"
     "- 给出剧名\n"
     "- 一句话说明这个戏剧写什么\n"
     "- 说明为什么这个故事值得用戏剧来呈现\n"
     "- 不超过200字",
     800, 1280),
    (2, "碰撞",
     "你看到了其他人的提案。请选择一个最触动你的提案，说明为什么。\n"
     "同时，提出你的修改建议：这个故事可以怎么改进？\n"
     "或者，如果你认为另一个提案更好，说出你的理由。\n"
     "要求：具体，不要泛泛而谈。",
     1000, 1536),
    (3, "融合",
     "讨论进入关键阶段。请尝试将你认同的多个提案融合成一个更完整的故事。\n"
     "要求：\n"
     "- 提出一个融合方案\n"
     "- 说明这个方案保留了哪些提案的核心元素\n"
     "- 说明你添加了什么新东西\n"
     "- 这个方案应该比任何单一提案都更好",
     1200, 1800),
    (4, "定稿",
     "最后一轮。请给出你对最终戏剧的完整构思。\n"
     "要求：\n"
     "- 剧名\n"
     "- 主要人物（3-5个）及简介\n"
     "- 故事梗概（每幕概要）\n"
     "- 一段代表性台词\n"
     "这是你最后的机会来说服其他人接受你的版本。",
     1500, 2048),
]


@dataclass
class DramaUtterance:
    agent_id: str
    agent_name: str
    round_num: int
    choice: str  # 支持的提案
    content: str
    changed: bool = False


@dataclass
class DramaRoundResult:
    round_num: int
    utterances: list[DramaUtterance]
    vote_counts: dict[str, int] = field(default_factory=dict)


@dataclass
class DramaGroupDiscussion:
    group_id: int
    agents: list[Agent]
    rounds: list[DramaRoundResult] = field(default_factory=list)
    final_votes: dict[str, int] = field(default_factory=dict)
    quality_scores: dict[str, float] = field(default_factory=dict)


def _build_drama_prompt(
    agent: Agent,
    round_num: int,
    round_desc: str,
    topic: str,
    group: list[Agent],
    prev_utterances: list[DramaUtterance],
    context: str,
    brief: str,
    round_summaries: dict[int, str] | None = None,
) -> list[dict[str, str]]:
    agent_names = [a.name_zh for a in group]
    brief_section = f"\n\n议题背景：\n{brief[:3000]}" if brief else ""

    # 构建历史上下文
    history_parts = []
    if round_summaries:
        for rn in sorted(round_summaries.keys()):
            if rn < round_num:
                history_parts.append(round_summaries[rn])

    # 最近一轮的完整发言
    if prev_utterances:
        recent_round = max(u.round_num for u in prev_utterances)
        recent_utts = [u for u in prev_utterances if u.round_num == recent_round]
        lines = []
        for utt in recent_utts:
            lines.append(f"【{utt.agent_name}】支持「{utt.choice}」：{utt.content[:400]}")
        history_parts.append(f"【第{recent_round}轮发言】\n" + "\n".join(lines))

    history_section = ""
    if history_parts:
        history_section = "\n\n之前的讨论：\n" + "\n\n".join(history_parts)

    if round_num == 1:
        user_prompt = f"""{topic}

{brief_section}

你的个人资料：
{context if context else '（无额外资料）'}

同组其他人：{', '.join(agent_names)}

请以 {agent.name_zh} 的身份，提出你认为最值得写的戏剧构思。

【必须遵守】在你的发言最后一行，单独写一行：支持：{agent.name_zh}
这一行必须出现，否则你的发言无效。"""
    else:
        user_prompt = f"""{topic}

{history_section}

你的个人资料：
{context if context else '（无额外资料）'}

本轮任务：{round_desc}

同组成员：{', '.join(agent_names)}

请以 {agent.name_zh} 的身份发言。你可以坚持之前的提案，也可以改变。

【必须遵守】在你的发言最后一行，单独写一行：支持：XXX
其中XXX必须是同组成员之一（{', '.join(agent_names)}）。
这一行必须出现，否则你的发言无效。"""

    return [{"role": "user", "content": user_prompt}]


def _speak_drama(
    agent: Agent, round_num: int, round_desc: str,
    topic: str, group: list[Agent], prev_utterances: list[DramaUtterance],
    con: sqlite3.Connection, char_limit: int, token_limit: int, brief: str,
    round_summaries: dict[int, str] | None = None,
    temperature: float = TEMP_BASELINE,
) -> DramaUtterance:
    context = build_context(con, agent)
    messages = _build_drama_prompt(
        agent, round_num, round_desc, topic,
        group, prev_utterances, context, brief,
        round_summaries=round_summaries,
    )
    system_prompt = (
        f"你是{agent.name_zh}（{agent.identity}）。\n"
        f"你正在参与一场关于「{topic}」的戏剧创作讨论。\n\n"
        "核心规则：\n"
        "- 你是编剧，不是演员。你在讨论应该写一部什么样的戏剧\n"
        "- 用你对人性、历史、艺术的理解来构思故事\n"
        "- 你可以引用你的经历、著作来说明为什么这个故事值得讲\n"
        "- 不要用通用的套话，要具体\n"
        "- 如果你不同意某人，直接说出理由\n"
        "- 保持角色一致性，像一个真正的创作者在思考\n"
        "- 【最重要】你的发言最后一行必须是「支持：XXX」，XXX是同组成员名字。没有这行，发言作废。"
    )
    resp = call_with_retry(
        messages,
        system=system_prompt,
        max_tokens=token_limit, temperature=temperature, timeout=90,
    )
    content = resp.output.strip() if resp.ok else ""
    if not content:
        content = f"[{agent.name_zh}发言失败: API返回空内容]"

    # Clean prefix
    for prefix in [f"{agent.name_zh}：", f"{agent.name_zh}:", f"**{agent.name_zh}**"]:
        if content.startswith(prefix):
            content = content[len(prefix):].strip()

    # Parse choice
    valid_names = {a.name_zh for a in group}
    choice = parse_proposal(content, valid_names, agent.name_zh)

    changed = False
    if prev_utterances:
        for utt in reversed(prev_utterances):
            if utt.agent_id == agent.id:
                if utt.choice != choice:
                    changed = True
                break

    return DramaUtterance(
        agent_id=agent.id, agent_name=agent.name_zh,
        round_num=round_num, choice=choice, content=content, changed=changed,
    )


def _compress_drama_summary(
    round_num: int,
    round_name: str,
    utterances: list[DramaUtterance],
    topic: str,
) -> str:
    """用LLM生成单轮结构化摘要。"""
    if not utterances:
        return ""

    entries = []
    for utt in utterances:
        entries.append(f"【{utt.agent_name}】支持「{utt.choice}」：{utt.content[:600]}")

    prompt = f"""请对以下关于「{topic}」的第{round_num}轮（{round_name}）戏剧创作讨论进行结构化压缩。

发言记录：
{chr(10).join(entries[:10])}

请输出以下结构（每项1-2句话，总计300字以内）：

**主要提案**：本轮出现了哪些戏剧构思？
**支持分布**：哪些提案获得最多支持？
**关键修改**：对提案的主要修改建议是什么？
**未解分歧**：哪些分歧尚未解决？"""

    resp = call_with_retry(
        [{"role": "user", "content": prompt}],
        system="你是讨论记录压缩专家。输出简洁的结构化摘要，不添加个人评论。",
        max_tokens=400, temperature=0.3, timeout=30,
    )

    if resp.ok and resp.output.strip():
        return f"【第{round_num}轮·{round_name}摘要】\n{resp.output.strip()}"

    # fallback
    lines = [f"第{round_num}轮 {utt.agent_name}→{utt.choice}: {utt.content[:150]}" for utt in utterances]
    return "\n".join(lines)


def run_drama_group(
    con: sqlite3.Connection,
    group: list[Agent],
    group_id: int,
    topic: str,
    brief: str = "",
) -> DramaGroupDiscussion:
    """运行一个戏剧创作小组的讨论。"""
    result = DramaGroupDiscussion(group_id=group_id, agents=group)
    all_utterances: list[DramaUtterance] = []
    round_summaries: dict[int, str] = {}

    executor = ThreadPoolExecutor(max_workers=GROUP_WORKERS)
    cur_temp = TEMP_BASELINE
    try:
        for round_num, round_name, round_desc, char_limit, token_limit in DRAMA_ROUNDS:
            round_utts = []

            for batch_start in range(0, len(group), GROUP_WORKERS):
                batch = group[batch_start:batch_start + GROUP_WORKERS]
                futures = {
                    executor.submit(
                        _speak_drama, agent, round_num, round_desc,
                        topic, group, all_utterances, con,
                        char_limit, token_limit, brief,
                        round_summaries, cur_temp,
                    ): agent
                    for agent in batch
                }
                for f in as_completed(futures):
                    try:
                        round_utts.append(f.result())
                    except Exception as exc:
                        agent = futures[f]
                        round_utts.append(DramaUtterance(
                            agent_id=agent.id, agent_name=agent.name_zh,
                            round_num=round_num, choice=agent.name_zh,
                            content=f"[{agent.name_zh}发言失败: {str(exc)[:60]}]",
                        ))

            agent_order = {a.id: i for i, a in enumerate(group)}
            round_utts.sort(key=lambda n: agent_order.get(n.agent_id, 999))

            vote_counts: dict[str, int] = {}
            for utt in round_utts:
                vote_counts[utt.choice] = vote_counts.get(utt.choice, 0) + 1

            rr = DramaRoundResult(
                round_num=round_num,
                utterances=round_utts,
                vote_counts=dict(sorted(vote_counts.items(), key=lambda x: -x[1])),
            )
            result.rounds.append(rr)
            all_utterances.extend(round_utts)

            # 生成本轮压缩摘要
            round_summaries[round_num] = _compress_drama_summary(
                round_num, round_name, round_utts, topic,
            )

            # 质量评估
            try:
                from .debate import assess_quality_batch, _calc_temperature
                scores = assess_quality_batch(round_utts, topic)
                result.quality_scores.update(scores)
                cur_temp = _calc_temperature(scores)
                avg_q = sum(scores.values()) / len(scores) if scores else 0
                print(f"  质量均分: {avg_q:.1f} → 下轮温度: {cur_temp}")
            except Exception:
                pass

            top = list(rr.vote_counts.items())[:3]
            top_str = ", ".join(f"{n}({v}票)" for n, v in top)
            changes = sum(1 for u in round_utts if u.changed)
            print(f"  第{round_num}轮[{round_name}] 完成 | 支持前三: {top_str} | 改变: {changes}人")

    finally:
        executor.shutdown(wait=False)

    if result.rounds:
        result.final_votes = result.rounds[-1].vote_counts

    return result
