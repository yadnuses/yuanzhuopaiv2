"""并发参数配置 — 支持环境变量覆盖。

默认值针对 mimo API 有效并发 ≤20 的限制调优。可通过环境变量调整：
    RT_GROUP_WORKERS   组内单批并发的 agent 数（默认 5）
    RT_MAX_WORKERS     跨组/全局投票的线程数（默认 5）
    RT_GROUP_BATCH     同时进行辩论的组数（默认 20）
"""

from __future__ import annotations

import os


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


GROUP_WORKERS = _env_int("RT_GROUP_WORKERS", 5)
MAX_WORKERS = _env_int("RT_MAX_WORKERS", 5)
GROUP_BATCH = _env_int("RT_GROUP_BATCH", 20)
