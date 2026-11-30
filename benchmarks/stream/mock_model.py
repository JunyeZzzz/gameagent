"""A scripted, OpenAI-compatible streaming model for exercising the stream harness without an API key.

It reads the snapshot the runtime sends, answers the latest viewer message, honours simple requests
("去<地点>", "坦克", "补甲"), cancels a running action when a request needs it, and otherwise keeps
playing. It measures the runtime and the harness, not model quality: real runs use a real model.
"""
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PLACES = ("市中心", "海滩", "机场", "山顶", "码头")


def wanted_action(text):
    if not text:
        return None
    place = next((p for p in reversed(PLACES) if p in text and text.rfind(p) == max(text.rfind(q) for q in PLACES)), None)
    if place:
        return "drive_to:" + place
    if "坦克" in text:
        return "spawn:tank"
    if "甲" in text:
        return "cheat:armor"
    return None


def latest_snapshot(messages):
    """The newest prefetched snapshot, and whether a tool result already followed it this round."""
    for index in range(len(messages) - 1, -1, -1):
        content = messages[index].get("content")
        parts = content if isinstance(content, list) else [{"text": content}] if isinstance(content, str) else []
        for part in parts:
            text = part.get("text") or ""
            if text.startswith('{"游戏快照"'):
                followed = any(m.get("role") == "tool" for m in messages[index + 1:])
                return json.loads(text), followed
    return None, False


def decide(round_view):
    snapshot = round_view["游戏快照"]
    ids = [a.get("id") for a in snapshot.get("actions", [])]
    conversation = snapshot.get("conversation") or []
    unanswered = snapshot.get("viewer_id") and not round_view.get("最新观众留言已答复")
    text = conversation[-1]["instruction"] if unanswered and conversation else None
    # A request stays wanted after it was answered, until the game shows it started.
    want = wanted_action(conversation[-1]["instruction"] if conversation else None)
    pending = snapshot.get("pending")
    done = {row.get("action") for row in round_view.get("最近已执行动作") or []}
    if want in done:
        want = None
    if pending:
        current = pending.get("action")
        blocked = want and not want.startswith("drive_to:") and snapshot.get("blocked_capabilities")
        if want and want != current and not blocked and "agent:cancel" in ids:
            return "game_schedule", {"action": "agent:cancel", "subgoal": "观众改了计划",
                                     "viewer_reply": "好，先停下来换计划。" if text else None}
        reply = f"正在{current}，路上。" if text else None
        return "game_observe", {"assessment": "当前动作在推进，继续。", "hold": True, "viewer_reply": reply}
    if want and want in ids:
        return "game_schedule", {"action": want, "subgoal": "观众的建议", "viewer_reply": f"好，马上{want}。"}
    if want:
        reply = "现在被通缉，秘籍用不了，先甩掉警察。" if "flee" in ids else "这个现在做不了。"
        choice = "flee" if "flee" in ids else "cruise"
        return "game_schedule", {"action": choice, "subgoal": "请求暂时不可用", "viewer_reply": reply}
    action = "flee" if "flee" in ids else "cruise" if "cruise" in ids else ids[0] if ids else None
    if action is None:
        return "game_observe", {"assessment": "暂时没有可选动作，等待。", "hold": True}
    reply = f"我在城里转转，接下来{action}。" if text else None
    return "game_schedule", {"action": action, "subgoal": "自己找点事做", "viewer_reply": reply}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        time.sleep(self.server.delay)
        round_view, followed = latest_snapshot(payload.get("messages", []))
        delta = {"role": "assistant", "content": "继续。"}
        finish = "stop"
        if round_view and not followed:
            tool, args = decide(round_view)
            args = {k: v for k, v in args.items() if v is not None}
            delta = {"role": "assistant", "tool_calls": [{"index": 0, "type": "function", "id": "mock-call",
                     "function": {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)}}]}
            finish = "tool_calls"
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for content, reason in ((delta, None), ({}, finish)):
                chunk = {"id": "mock", "model": "mock-streamer", "object": "chat.completion.chunk",
                         "created": int(time.time()), "choices": [{"index": 0, "delta": content, "finish_reason": reason}]}
                self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # The runtime aborted this request because the world changed.


def start(delay=1.2):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.delay = delay
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
