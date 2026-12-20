# 圆桌派 · Roundtable

> 一个支持 200+ 历史人物智能体参与的大规模辩论引擎。给定一个议题，几百位思想家分组交锋、层层晋级、全局投票，最终产出一份结构化的深度报告——以及，有时候，一套能反哺 LLM 自身的方法论。

圆桌派不是"多个 AI 角色聊天"。它是一套带**质量门控**、**反偏投票**和**多种赛制**的辩论编排系统，核心目标是对抗多智能体讨论里最常见的三个失败模式：**规模受限、观点同质化、质量不可控**。

---

## 它能做什么

输入一个议题（例如"AI 是否应该拥有决策权"），系统会：

1. 从 200+ 历史人物智能体库中分组（默认每组 10 人）
2. 每组进行 4 轮结构化辩论（立场 → 互驳 → 深化 → 收束）
3. **质量门控**：用 LLM 对每条发言的"思想密度"打分（1–5），过滤泛泛而谈
4. 各组晋级 → 跨组对决 → 全体智能体**全局投票**选出胜者
5. 胜者综合全场观点，产出最终的结构化报告

一次完整运行会生成数十万字的辩论实录。`results/` 目录里保留了 **22 次真实运行记录**，最大单次产出 2.3MB / 880 条发言。

---

## 核心设计：为什么不会沦为"AI 复读机"

多智能体辩论最容易翻车的地方是：跑起来很热闹，输出全是套话。圆桌派在三个点上做了针对性设计。

### 1. 质量门控（Quality Gate）
每轮发言后，一个评估 Agent 按四个维度打分：是否引用具体史实、是否有独特视角、是否回应他人、思想密度。低分发言不进入晋级计算。这把"谁说得多"换成了"谁说得有信息量"。
> 实现：`engine/debate.py`

### 2. 反偏投票（Anti-Bias Voting）
投票环节做了三层去偏：
- **5 套随机投票模板**，避免固定措辞诱导固定答案（例如"选那个改变了你想法的人"而非"选你最认同的人"）
- **50% 概率注入反从众提示**，对抗多数票滚雪球
- **候选人顺序随机打乱**，消除位置偏见
> 实现：`engine/voting.py`

### 3. 五类赛制（Tournament Modes）
同一套引擎支持 5 种赛制，应对不同的讨论目标：

| 赛制 | 用途 |
|------|------|
| `elimination` | 标准淘汰赛，从多到少收敛出胜者 |
| `roundtable` | 圆桌会议，多轮平等深化 |
| `hybrid` | 淘汰 + 圆桌混合 |
| `meta` | 元评论：基于前一轮实录再讨论 |
| `top3` | 前三名深度对决 |

> 实现：`engine/tournament.py`

---

## 架构

模块化引擎，每个关注点独立成模块：

```
engine/
├── tournament.py   ← 赛制编排（5 种 mode、分组、晋级、全局投票）
├── debate.py       ← 组内辩论 + 思想密度评估
├── voting.py       ← 反偏投票
├── synthesis.py    ← 胜者综合全场观点
├── grouping.py     ← 分组策略
├── database.py     ← SQLite 持久化
├── export.py       ← 报告导出（Markdown）
├── analysis.py     ← 结果分析
├── drama.py        ← 叙事化输出（衍生玩法）
└── llm.py          ← LLM 调用层（环境变量配置，无硬编码密钥）

web/                ← Web 端（Flask app + 静态页面）
results/            ← 22 次真实运行实录
data/               ← 智能体库与议题材料
```

CLI 与 Web 双端均可运行，端到端验证通过。

---

## 一个意外产物：19 条 LLM 搜索行为准则

在一场以"如何变换规则，让一个问题的答案更有价值"为议题的 200-agent 辩论中，胜者（Aaron Swartz，与 Linus Torvalds 100:100 平局后加赛胜出）综合全场 880 条发言，产出了一份方法论。我把它蒸馏成了 **19 条可直接嵌入 LLM system prompt 的行为准则**，并通过 6 轮对照实验做了验证。

这套规则覆盖问题重构、信息过滤、搜索深度、反偏见和输出自检，每一条都能溯源到具体思想家的方法论（波普尔的证伪优先、哈耶克的禁止性规则、桑塔格的自我审计……）。

详见 `llm-rules.md`（中文）/ `llm-rules-en.md`（英文）/ `SKILL.md`（完整推导）。这部分也单独开源在 [19-rules-for-deepthinking](https://github.com/yadnuses/19-rules-for-deepthinking)。

> 换句话说：这个系统不只是"用 Agent 跑了场辩论"，而是"用 Agent 系统产出了能反哺 Agent 的方法论"。

---

## 快速开始

```bash
# 配置 LLM（从环境变量读取，不写进代码）
export ANTHROPIC_BASE_URL="https://your-api-endpoint"
export ANTHROPIC_AUTH_TOKEN="your-token"
export ANTHROPIC_MODEL="your-model"

# 标准淘汰赛
python3 run.py "AI 是否应该拥有决策权"

# 指定赛制与规模
python3 run.py --mode roundtable --rounds 5 "你的议题"
python3 run.py --mode hybrid --group-size 10 "你的议题"

# 元评论（基于前一轮实录再讨论）
python3 run.py --mode meta --prev-session roundtable_20260511_000950 "你的议题"
```

运行参数（节选）：

| 参数 | 默认 | 说明 |
|------|------|------|
| `--mode` | `elimination` | 赛制：elimination / roundtable / hybrid / meta / top3 |
| `--group-size` | `10` | 每组人数 |
| `--advancers` | `2` | 每组晋级人数 |
| `--rounds` | `5` | 圆桌模式轮数 |
| `--no-quality-gate` | — | 关闭质量门控 |

---

## 技术栈

Python · SQLite · Flask（Web 端）· Anthropic Messages API（可配置任意兼容端点）

## License

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)
