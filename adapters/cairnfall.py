"""GameAgent adapter for the CAIRNFALL benchmark's isolated engine mailbox."""

import json
import time
from pathlib import Path

from environment import write_json

FRAMES = 36
AXES = {"north": (0, -1), "south": (0, 1), "west": (-1, 0), "east": (1, 0)}
BINDINGS = {"wait": {"hold": 0}, "attack": {"button": "attack", "hold": FRAMES},
            "counter": {"button": "counter"}, "dodge": {"button": "dodge"}}
BINDINGS.update({f"move_{axis}": {"move": move, "hold": FRAMES} for axis, move in AXES.items()})
BINDINGS.update({f"dodge_{axis}": {"move": move, "button": "dodge"} for axis, move in AXES.items()})
BINDINGS.update({f"skill_{i+1}": {"skills": 1 << i} for i in range(4)})
ACTIONS = [{"id": action, "description": action.replace("_", " ") + " (aim at the boss)"}
           for action in BINDINGS]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def binding(action):
    return {"frames": FRAMES, "offset": 0, "hold": 1, "move": (0, 0), "button": "", "skills": 0,
            **BINDINGS[action]}


def native_result(root):
    path = root / "response.json"
    if not path.exists():
        return None
    result = read(path)
    target = root / "native" / f"{int(result['before']['tick']):06d}.json"
    if not target.exists():
        write_json(target, result)
    return result


def receipt(result):
    if result is None:
        return None
    summary = {field: result[field] for field in ("id", "session", "action", "status")}
    summary["effect"] = "input_segment_finished" if result["status"] == "completed" else "segment_not_executed"
    summary["from_tick"] = result["before"]["tick"]
    summary["through_tick"] = result["after"]["tick"]
    return summary


def observe(root):
    path = root / "initial.json"
    if not path.exists():
        return {"ready": False, "reason": "engine_starting"}
    initial = read(path)
    prior = native_result(root)
    facts = prior["after"] if prior else initial["facts"]
    limit = read(root / "config.json")["tick_limit"]
    ended = bool(facts["result"]) or facts["dead"] or facts["tick"] >= limit
    goal = f"Defeat {initial['boss']} in the current CAIRNFALL encounter."
    return {"ready": not ended, "reason": "encounter_stopped" if ended else None,
            "session": initial["session"], "revision": str(int(facts["tick"])), "goal": goal,
            "observed_at": time.time(), "valid_for": 90, "facts": facts,
            "actions": [] if ended else ACTIONS, "last_result": receipt(prior)}


def act(root, intent):
    command = binding(intent["action"])
    override = root / "controller-override.json"
    if override.exists():
        change = read(override)
        if change["action"] == intent["action"] and str(change["tick"]) == intent["revision"]:
            command.update(change["changes"])
    write_json(root / "request.json", {**command, "action": intent["action"], "id": intent["id"]})
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        result = reconcile_pending(root, intent)
        if result:
            return result
        time.sleep(0.01)
    return {**{key: intent[key] for key in ("id", "session", "action")}, "status": "unknown",
            "reason": "native_segment_receipt_timeout"}


def reconcile_pending(root, intent):
    result = receipt(native_result(root))
    return result if result and (result["id"], result["session"]) == (intent["id"], intent["session"]) else None
