"""Flask Web应用 — 实时可视化辩论进度。"""

from __future__ import annotations

import json
import queue
import threading
from pathlib import Path

from flask import Flask, Response, jsonify, send_from_directory

app = Flask(__name__, static_folder="static")

# 事件队列（SSE用）
_event_queues: list[queue.Queue] = []
_current_status: dict = {}
_results_cache: dict[str, dict] = {}

SKILL_DIR = Path(__file__).resolve().parents[1]
RESULTS_DIR = SKILL_DIR / "results"


def push_event(event_type: str, data: dict):
    """推送事件到所有SSE客户端。"""
    msg = json.dumps({"type": event_type, "data": data}, ensure_ascii=False)
    dead = []
    for q in _event_queues:
        try:
            q.put_nowait(msg)
        except queue.Full:
            dead.append(q)
    for q in dead:
        _event_queues.remove(q)

    # 更新状态
    _current_status["last_event"] = event_type
    _current_status["last_data"] = data


@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/api/stream")
def stream():
    """SSE事件流。"""
    q = queue.Queue(maxsize=100)
    _event_queues.append(q)

    def generate():
        try:
            while True:
                try:
                    msg = q.get(timeout=30)
                    yield f"data: {msg}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        except GeneratorExit:
            if q in _event_queues:
                _event_queues.remove(q)

    return Response(generate(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.route("/api/status")
def status():
    return jsonify(_current_status)


@app.route("/api/results")
def results():
    """列出所有历史辩论结果。"""
    items = []
    if RESULTS_DIR.exists():
        for d in sorted(RESULTS_DIR.iterdir(), reverse=True):
            if d.is_dir():
                cp = d / "checkpoint.json"
                if cp.exists():
                    try:
                        data = json.loads(cp.read_text())
                        items.append({
                            "session_id": data.get("session_id", d.name),
                            "topic": data.get("topic", ""),
                            "winner": data.get("winner_name", ""),
                            "started_at": data.get("started_at", ""),
                        })
                    except (json.JSONDecodeError, OSError):
                        pass
    return jsonify(items)


@app.route("/api/results/<session_id>")
def result_detail(session_id: str):
    """获取特定辩论的完整结果。"""
    cp = RESULTS_DIR / session_id / "checkpoint.json"
    if not cp.exists():
        return jsonify({"error": "not found"}), 404
    try:
        data = json.loads(cp.read_text())
        # 读取Markdown内容
        md_path = RESULTS_DIR / session_id / "debate.md"
        if md_path.exists():
            data["markdown_preview"] = md_path.read_text()[:5000]
        return jsonify(data)
    except (json.JSONDecodeError, OSError) as e:
        return jsonify({"error": str(e)}), 500


def create_web_event_handler():
    """创建用于tournament引擎的Web事件处理器。"""
    def handler(event_type: str, data: dict):
        push_event(event_type, data)
        # 同时调用CLI处理器
        from engine.tournament import cli_event_handler
        cli_event_handler(event_type, data)
    return handler


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
