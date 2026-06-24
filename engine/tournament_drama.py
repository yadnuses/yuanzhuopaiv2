"""戏剧创作赛制 — 479人共同讨论并创作一部完整戏剧。"""

from __future__ import annotations

import random
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .database import Agent, connect, load_agents
from .drama import DramaGroupDiscussion, DramaRoundResult, DramaUtterance, run_drama_group
from .grouping import assign_groups
from .llm import call_with_retry

from .config import MAX_WORKERS, GROUP_BATCH, GROUP_WORKERS


@dataclass
class DramaConfig:
    group_size: int = 10
    rounds: int = 3  # 每组讨论轮数
    quality_gate: bool = True


@dataclass
class DramaResult:
    session_id: str
    topic: str
    config: DramaConfig
    groups: list[DramaGroupDiscussion]
    winning_proposal: str
    winning_agent: str
    full_script: str
    started_at: str
    completed_at: str


def _export_drama_markdown(
    topic: str,
    session_id: str,
    started_at: str,
    completed_at: str,
    winning_proposal: str,
    winning_agent: str,
    full_script: str,
    groups: list[DramaGroupDiscussion],
    out_dir: Path,
) -> Path:
    """导出戏剧创作结果为Markdown。"""
    md_path = out_dir / session_id / "drama.md"
    md_path.parent.mkdir(parents=True, exist_ok=True)

    lines = [
        f"# 圆桌派 · 戏剧创作",
        f"",
        f"## 议题",
        f"",
        f"{topic}",
        f"",
        f"- 开始时间：{started_at}",
        f"- 完成时间：{completed_at}",
        f"",
    ]

    # 获胜提案
    lines.extend([
        f"## 获胜提案",
        f"",
        f"**提案人：{winning_agent}**",
        f"",
        winning_proposal,
        f"",
    ])

    # 完整剧本
    lines.extend([
        f"## 完整剧本",
        f"",
        full_script,
        f"",
    ])

    # 各组讨论详情
    lines.extend([
        f"## 讨论详情",
        f"",
    ])

    for gi, group in enumerate(groups):
        agent_names = [a.name_zh for a in group.agents]
        lines.extend([
            f"### 第 {gi + 1} 组：{'、'.join(agent_names[:5])}等{len(agent_names)}人",
            f"",
        ])

        for rr in group.rounds:
            round_names = {1: "提案", 2: "碰撞", 3: "融合", 4: "定稿"}
            round_name = round_names.get(rr.round_num, f"第{rr.round_num}轮")
            lines.append(f"#### 第 {rr.round_num} 轮（{round_name}）")
            lines.append("")

            for utt in rr.utterances:
                lines.append(f"**{utt.agent_name}** → 支持「{utt.choice}」：")
                lines.append(f"{utt.content}")
                lines.append("")

            if rr.vote_counts:
                lines.append("**支持统计**：")
                for name, count in rr.vote_counts.items():
                    marker = " ←" if count == max(rr.vote_counts.values()) else ""
                    lines.append(f"- {name}：{count}票{marker}")
                lines.append("")

    md_path.write_text("\n".join(lines), encoding="utf-8")
    return md_path


def _generate_drama_script(
    topic: str,
    winning_proposal: str,
    winning_agent: str,
    all_utterances: list[DramaUtterance],
    con: sqlite3.Connection,
) -> str:
    """用LLM生成完整戏剧剧本。"""
    # 收集所有提案和讨论
    proposals = []
    for utt in all_utterances:
        if len(utt.content) > 100:  # 过滤掉太短的发言
            proposals.append(f"【{utt.agent_name}】支持「{utt.choice}」：{utt.content[:500]}")

    # 采样代表性发言
    sampled = random.sample(proposals, min(50, len(proposals)))
    discussions = "\n".join(sampled)

    prompt = f"""你是一位顶级戏剧编剧。基于以下479位历史人物的讨论，请创作一部完整的戏剧剧本。

## 议题
{topic}

## 获胜提案
提案人：{winning_agent}
{winning_proposal}

## 讨论摘要
以下是部分参与者的讨论内容：
{discussions}

## 要求

请创作一部完整的戏剧剧本，包含：

1. **剧名**
2. **人物表**（含人物简介）
3. **完整的分幕分场**（至少3幕）
4. **全部台词**
5. **舞台指示**（场景、动作、灯光、音效等）

要求：
- 保留获胜提案的核心元素
- 融合讨论中有价值的观点
- 人物要立体，不要脸谱化
- 对话要自然，不要像论文
- 要有冲突和张力
- 结尾要有回味

格式：
```markdown
# 《剧名》

## 人物表
- 人物A：简介
- 人物B：简介
...

## 第一幕：幕名

[场景描述]

**人物A**：台词

**人物B**：台词

[舞台指示]

...

## 第二幕：幕名
...

## 第三幕：幕名
...

## 剧终
```

请直接输出完整剧本，不要解释创作过程。"""

    resp = call_with_retry(
        [{"role": "user", "content": prompt}],
        system="你是一位顶级戏剧编剧，擅长将众人的智慧凝聚成一部完整的戏剧作品。",
        max_tokens=8000, temperature=0.8, timeout=300,
    )

    if resp.ok:
        return resp.output.strip()
    return "（剧本生成失败）"


def _extract_winning_proposal(
    groups: list[DramaGroupDiscussion],
    all_agents: list[Agent],
) -> tuple[str, str]:
    """从所有组的讨论中提取获胜提案。"""
    # 收集所有最后一轮的发言
    final_proposals = []
    for group in groups:
        if group.rounds:
            last_round = group.rounds[-1]
            for utt in last_round.utterances:
                if len(utt.content) > 200:  # 只保留有实质内容的
                    final_proposals.append((utt.agent_name, utt.content, utt.choice))

    if not final_proposals:
        return "（无提案）", "无"

    # 找到获得最多支持的提案
    support_counts: dict[str, int] = {}
    for name, content, choice in final_proposals:
        support_counts[name] = support_counts.get(name, 0) + 1

    if support_counts:
        winner_name = max(support_counts.items(), key=lambda x: x[1])[0]
        # 找到这个人的提案内容
        for name, content, choice in final_proposals:
            if name == winner_name:
                return content, winner_name

    # 默认返回第一个
    return final_proposals[0][1], final_proposals[0][0]


def run_drama_tournament(
    topic: str,
    config: DramaConfig | None = None,
    db_path: Path | None = None,
    briefing: str = "",
    agent_ids: list[str] | None = None,
) -> DramaResult:
    """运行一场完整的戏剧创作。"""
    if config is None:
        config = DramaConfig()

    session_id = f"drama_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    out_dir = Path(__file__).resolve().parents[1] / "results"
    out_dir.mkdir(parents=True, exist_ok=True)

    con = connect(db_path)
    all_agents = load_agents(con)

    # 如果指定了agent_ids，只保留这些agent
    if agent_ids:
        agent_id_set = set(agent_ids)
        all_agents = [a for a in all_agents if a.id in agent_id_set]
        print(f"已筛选 {len(all_agents)} 个指定agent")

    current_agents = list(all_agents)
    random.shuffle(current_agents)

    # 如果没有briefing，使用默认的戏剧创作议题
    if not briefing:
        briefing = "我们要共同写一部戏剧。479位来自不同时代、不同文明、不同领域的人物，坐在一起，讨论出一部完整的戏剧剧本。"

    started_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    print(f"\n=== 圆桌派 · 戏剧创作 ===")
    print(f"议题：{topic}")
    print(f"参与者：{len(current_agents)}人")
    print(f"并发配置：GROUP_BATCH={GROUP_BATCH}, GROUP_WORKERS={GROUP_WORKERS}")
    print()

    # 运行分组讨论
    all_groups = []
    groups = assign_groups(current_agents, config.group_size)
    valid_groups = [(i, g) for i, g in enumerate(groups) if len(g) >= 3]

    print(f"分为 {len(valid_groups)} 组，每组约 {config.group_size} 人")

    # 并发运行各组
    GROUP_BATCH_ACTUAL = GROUP_BATCH
    batches = [valid_groups[i:i + GROUP_BATCH_ACTUAL] for i in range(0, len(valid_groups), GROUP_BATCH_ACTUAL)]

    for batch_idx, batch in enumerate(batches):
        print(f"\n--- 第 {batch_idx + 1}/{len(batches)} 批 ({len(batch)} 组) ---")

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            def _run_group_task(g_idx_group):
                g_idx, group = g_idx_group
                names = [a.name_zh for a in group]
                print(f"  [开始] 第 {g_idx + 1} 组: {', '.join(names[:3])}等{len(names)}人")
                gr = run_drama_group(con, group, g_idx, topic, briefing)
                return gr

            futures = {executor.submit(_run_group_task, gi): gi for gi in batch}
            for f in as_completed(futures):
                try:
                    result = f.result()
                    all_groups.append(result)
                    print(f"  [完成] 第 {result.group_id + 1} 组")
                except Exception as e:
                    g_idx = futures[f]
                    print(f"  [错误] 第 {g_idx + 1} 组失败: {e}")

        # 批次间休息，避免API过载
        if batch_idx < len(batches) - 1:
            time.sleep(2)

    # 按组ID排序
    all_groups.sort(key=lambda x: x.group_id)

    # 提取获胜提案
    print("\n=== 提取获胜提案 ===")
    winning_proposal, winning_agent = _extract_winning_proposal(all_groups, current_agents)
    print(f"获胜提案人：{winning_agent}")

    # 收集所有发言
    all_utterances = []
    for gr in all_groups:
        for rr in gr.rounds:
            all_utterances.extend(rr.utterances)

    # 生成完整剧本
    print("\n=== 生成完整剧本 ===")
    full_script = _generate_drama_script(
        topic, winning_proposal, winning_agent, all_utterances, con,
    )

    completed_at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")

    # 导出
    md_path = _export_drama_markdown(
        topic=topic,
        session_id=session_id,
        started_at=started_at,
        completed_at=completed_at,
        winning_proposal=winning_proposal,
        winning_agent=winning_agent,
        full_script=full_script,
        groups=all_groups,
        out_dir=out_dir,
    )

    print(f"\n=== 完成 ===")
    print(f"剧本已保存至：{md_path}")

    return DramaResult(
        session_id=session_id,
        topic=topic,
        config=config,
        groups=all_groups,
        winning_proposal=winning_proposal,
        winning_agent=winning_agent,
        full_script=full_script,
        started_at=started_at,
        completed_at=completed_at,
    )
