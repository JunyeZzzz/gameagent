"""Expose a native binding's revision-bound mailbox to the original GameAgent."""
import json
import os
import time

from environment import write_json


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def observe(root):
    path = root / "view.json"
    try:
        with path.open(encoding="utf-8") as file:
            view = json.load(file)
            sampled = os.fstat(file.fileno()).st_mtime
    except FileNotFoundError:
        return {"ready": False, "reason": "waiting_for_native_scene"}
    episode = read(root / "episode.json")
    receipt = view["receipt"] or None
    if view["protocol"] != 1:
        raise ValueError("Unsupported combat mailbox protocol")
    if view["result"]:
        return {"ready": False, "reason": view["result"], "last_result": receipt}
    facts = view["observation"]
    facts = {**facts, "hazards": facts.get("hazards", [])[:5], "active_action": view["active_action"],
             "active_until": view["active_until"], "counters": view["counts"], "advice": episode["advice"],
             "hints": view.get("hints", []), "reserve_until": view.get("controller_stats", {}).get("reserve_until", 0)}
    actions = [{"id": candidate["id"], "description": candidate["description"]} for candidate in view["actions"]]
    return {"ready": True, "session": episode["session"], "revision": str(view["revision"]),
            "goal": "单挑并击败当前 Boss。立即用 game_schedule 选一个短动作。首条指令开始战斗，之后时钟持续推进，"
                    "动作到期后当前指令结束，每个新动作会替换上一条。",
            "observed_at": time.time() if facts["tick"] == 0 else sampled, "valid_for": 3,
            "facts": facts, "actions": actions, "last_result": receipt,
            "decision_event": facts["boss"]["phase"], "continuous_activity": True}


def act(root, intent):
    view = observe(root)
    last = view.get("last_result") or {}
    if (last.get("id"), last.get("session")) == (intent["id"], intent["session"]):
        return last
    if not view["ready"] or view["revision"] != intent["revision"] or view["session"] != intent["session"]:
        return dict(intent, status="rejected", reason="native_revision_changed")
    if time.time() > intent["expires_at"] or intent["action"] not in {row["id"] for row in view["actions"]}:
        return dict(intent, status="rejected", reason="native_action_unavailable")
    write_json(root / "command.json", {key: intent[key] for key in
               ("id", "session", "revision", "action", "subgoal") if key in intent})
    return dict(intent, status="accepted")
