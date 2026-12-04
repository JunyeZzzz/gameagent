"""Give a clean learner its own CAIRNFALL traces and test its controller proposal."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import partial
import math
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT), str(PROJECT / "runtime")]

from benchmarks.learning_sandbox import ask_model
from environment import adapter_for, dispatch, inside, write_json
from learning.evidence import read_trace
from learning.investigate import investigate, reconsider
from engine import encounter


EVENTS = ("rally_started", "perfect_dodge", "root_broken", "player_hurt")
FIELDS = ("damage_basic", "damage_skill")
CASTS = tuple(f"skill_{i}_starts" for i in range(1, 5))
METRICS = (*FIELDS, *EVENTS, *CASTS, "player_hp_delta", "dodge_starts", "displacement")
CONDITION_FIELDS = ("skill_cooldowns", "attack_cd_ticks", "stun_ticks", "counter_lock_ticks",
                    "iframe_ticks", "dodge_ticks", "stamina", "player_hp", "boss_hp", "tick")
COLUMNS = ("tick", "latched", "action_seq", "animation", "player_hp", "boss_hp", "stamina", "player_pos",
           "boss_pos", "facing", "stun_ticks", "attack_cd_ticks", "counter_lock_ticks", "dodge_ticks",
           "iframe_ticks", "skill_cooldowns", "signature_value", "damage_basic", "damage_skill", "rally_seconds")


def values(segment):
    start, end = segment["before"], segment["after"]
    kinds = [event["kind"] for event in segment["events"]]
    result = {field: round(end[field] - start[field], 3) for field in FIELDS}
    result.update({event: kinds.count(event) for event in EVENTS})
    result["player_hp_delta"] = round(end["player_hp"] - start["player_hp"], 3)
    result["displacement"] = round(math.dist(start["player_pos"], end["player_pos"]), 3)
    prior = start["dodge_ticks"]
    cooldown = start["skill_cooldowns"]
    result.update(dict.fromkeys(CASTS, 0))
    result["dodge_starts"] = 0
    for frame in segment["frames"]:
        current = frame["state"]["dodge_ticks"]
        result["dodge_starts"] += current > prior
        prior = current
        current_cooldown = frame["state"]["skill_cooldowns"]
        for name, before_cd, after_cd in zip(CASTS, cooldown, current_cooldown):
            result[name] += after_cd > before_cd + 0.01
        cooldown = current_cooldown
    return result


def compact(segment):
    frames = segment["frames"]
    hazards = {}
    for frame in frames:
        for hazard in frame["state"]["hazards"]:
            key = (hazard["start_tick"], hazard["resolve_tick"], hazard["shape"], hazard["danger"])
            hazards[key] = {key: value for key, value in hazard.items() if key != "resolved"}
    return {"receipt_id": segment["id"], "action": segment["action"], "before": segment["before"],
            "action_seq_before": segment.get("action_seq_before"),
            "after": segment["after"], "events": segment["events"], "hazards": list(hazards.values()),
            "columns": COLUMNS, "frames": [[frame.get(key, frame["state"].get(key)) for key in COLUMNS]
                                           for frame in frames]}


def validate(adapter, segments, proposal):
    chosen = next(item for item in segments if item["id"] == proposal["receipt_id"])
    ticks = proposal.get("evidence_ticks")
    if (not isinstance(ticks, list) or not ticks
            or any(type(tick) is not int or not chosen["before"]["tick"] <= tick <= chosen["after"]["tick"]
                   for tick in ticks)):
        raise ValueError("The diagnosis must cite ticks from the selected receipt's timeline.")
    trial = proposal["trial"]
    changes = trial.get("changes")
    if not isinstance(changes, dict) or not changes or not changes.keys() <= {"offset", "hold", "move", "condition"}:
        raise ValueError("Select actual runtime changes from the editable controller binding.")
    current = adapter.binding(chosen["action"])
    frames = trial.get("observe_frames", current["frames"])
    if type(frames) is not int or not current["frames"] <= frames <= 360:
        raise ValueError("The shared observation horizon must be between 36 and 360 ticks.")
    effective = {**current, **changes}
    offset, hold, move = effective["offset"], effective["hold"], effective["move"]
    condition = changes.get("condition")
    if "condition" in changes:
        if not isinstance(condition, dict) or condition.get("field") not in CONDITION_FIELDS:
            raise ValueError("Choose an observable numeric field for the controller condition.")
        vector = condition["field"] == "skill_cooldowns"
        keys = {"field", "op", "value", "index"} if vector else {"field", "op", "value"}
        if (condition.keys() != keys or condition.get("op") not in ("lte", "gte")
                or type(condition.get("value")) not in (float, int) or not math.isfinite(condition["value"])
                or vector and (type(condition["index"]) is not int or not 0 <= condition["index"] < 4)):
            raise ValueError("The condition must give a numeric comparison and an index for array fields.")
    if (type(offset) is not int or type(hold) is not int or offset < 0 or hold < 1 or offset + hold > frames
            or not isinstance(move, (tuple, list)) or len(move) != 2
            or not all(type(x) in (int, float) and math.isfinite(x) for x in move) or math.hypot(*move) > 1.000001):
        raise ValueError("The change must produce a distinct valid input segment.")
    if not condition and (offset, hold, tuple(move)) == (current["offset"], current["hold"], tuple(current["move"])):
        raise ValueError("The proposed binding is identical to the existing binding.")
    signal = trial.get("metric")
    prediction = trial.get("prediction")
    if (signal not in METRICS or not isinstance(prediction, dict) or set(prediction) != {"control", "candidate_min"}
            or any(type(x) not in (int, float) or not math.isfinite(x) for x in prediction.values())
            or prediction["candidate_min"] <= prediction["control"]):
        raise ValueError("Choose a measured signal and a greater numeric candidate threshold.")
    return chosen, trial, frames


def issue(adapter, root, action):
    view = dispatch(adapter, root)
    command = {"id": uuid4().hex, "session": view["session"], "revision": view["revision"], "action": action,
               "goal": view["goal"], "expires_at": view["observed_at"] + view["valid_for"]}
    receipt = dispatch(adapter, root, command)
    segment = adapter.native_result(root)
    if (receipt.get("status") != "completed" or not segment
            or (segment["id"], segment["session"], segment["action"]) != (command["id"], command["session"], action)):
        raise RuntimeError("The replay action has no corresponding completion in the engine timeline.")
    return segment


def arm(adapter, godot, campaign, initial, limit, prefix, chosen, frames, changes, root):
    end_tick = int(chosen["before"]["tick"]) + frames
    with encounter(godot, campaign / "game", root, initial["seed"], max(end_tick, limit), write_json) as world:
        start = adapter.read(world / "initial.json")
        if start["facts"] != initial["facts"]:
            return {"status": "unknown", "reason": "opening_mismatch", "start": start["facts"]}
        time.sleep(0.35)
        for step in prefix:
            replayed = issue(adapter, world, step["action"])
            if replayed["after"] != step["after"] or replayed.get("rng_after") != step.get("rng_after"):
                return {"status": "unknown", "reason": "prefix_mismatch", "tick": step["after"]["tick"],
                        "expected": step["after"], "actual": replayed["after"]}
        before = dispatch(adapter, world)["facts"]
        if before != chosen["before"]:
            return {"status": "unknown", "reason": "intervention_start_mismatch", "tick": before["tick"]}
        write_json(world / "controller-override.json", {"tick": before["tick"], "action": chosen["action"],
                                                       "changes": {"frames": frames, **changes}})
        actual = issue(adapter, world, chosen["action"])
        n = len(chosen["frames"])
        original_end = chosen["after"]["tick"]
        head = {**actual, "frames": actual["frames"][:n],
                "events": [event for event in actual["events"] if event["tick"] <= original_end]}
        head["after"] = head["frames"][-1]["state"]
        return {"status": "measured", "before": before, "after": actual["after"],
                "original_window_matches": head["after"] == chosen["after"] and values(head) == values(chosen),
                "rng_before": actual["rng_before"], "metrics": values(actual),
                "receipt": actual["id"], "timeline": compact(actual)}


def run(godot, campaign, model, key, revise=False):
    adapter = adapter_for("cairnfall")
    report = adapter.read(campaign / "baseline-result.json")
    initial = adapter.read(campaign / "baseline/initial.json")
    evidence = read_trace(campaign / "gameagent/flow-trace/events.sqlite3")
    linked = {cmd["receipt"]["id"]: cmd for cmd in evidence["commands"] if cmd["receipt"].get("status") == "completed"
              and cmd["receipt"].get("session") == initial["session"] and cmd["observation_event"] is not None}
    segments = [adapter.read(path) for path in sorted((campaign / "baseline/native").glob("*.json"))]
    if not segments or any(row["session"] != initial["session"] or row["id"] not in linked for row in segments):
        raise ValueError("Each selected native segment must be linked to this GameAgent episode.")
    previous = campaign / "learning"
    output = previous / "reconsidered" if revise else previous
    output.mkdir()
    catalog = [{"receipt_id": row["id"], "action": row["action"], "from_tick": row["before"]["tick"],
                "through_tick": row["after"]["tick"], "events": row["events"], "signals": values(row),
                "player_start": row["before"]["player_pos"], "boss_start": row["before"]["boss_pos"],
                "player_end": row["after"]["player_pos"], "boss_end": row["after"]["boss_pos"],
                "binding": adapter.binding(row["action"])} for row in segments]
    positions = {item["id"]: index for index, item in enumerate(segments)}

    def inspect(identifier):
        index = positions[identifier]
        return {"selected": compact(segments[index]), "nearby_events": [
            event for segment in segments[max(0, index - 1):index + 2] for event in segment["events"]]}

    editable = {"offset": "integer; earliest active tick relative to the segment start, zero-based",
                "hold": "integer; number of active ticks, at least 1; offset + hold <= observe_frames",
                "move": "two world X/Z components, norm <= 1; input applied together with the bound action",
                "condition": {"fields": CONDITION_FIELDS, "index": "required for arrays; zero-based",
                              "op": ["lte", "gte"], "value": "number; latch at first matching frame at or after offset"},
                "observe_frames": {"minimum": adapter.FRAMES, "maximum": 360},
                "metric": list(METRICS), "signal_notes": {
                    "skill_N_starts": "counts increases in the corresponding engine cooldown"}}
    learner = partial(ask_model, model, key)
    def record(name, data):
        write_json(output / name, data)

    if revise:
        prior = adapter.read(previous / "feedback.json")
        evidence = adapter.read(previous / "diagnosis-input.json")
        summary = {name: prior.get(name) for name in ("proposal", "status", "measured")}
        for label in ("control", "candidate"):
            if label in prior:
                summary[label] = {name: prior[label].get(name) for name in ("status", "metrics", "reason", "tick")}
        result = reconsider(evidence, summary, learner, record)
    else:
        result = investigate(catalog, inspect, editable, learner, record)
    if result["status"] != "proposed":
        write_json(output / "feedback.json", result)
        return result
    chosen, trial, frames = validate(adapter, segments, result["proposal"])
    prefix = segments[:positions[chosen["id"]]]
    started = time.monotonic()
    replay = partial(arm, adapter, godot, campaign, initial, report["tick_limit"], prefix, chosen, frames)
    with ThreadPoolExecutor(max_workers=2) as pool:
        control_future = pool.submit(replay, {}, output / "control")
        candidate_future = pool.submit(replay, trial["changes"], output / "candidate")
        control, candidate = control_future.result(), candidate_future.result()
    status = "unknown"
    measured = None
    if control["status"] == candidate["status"] == "measured":
        metric = trial["metric"]
        measured = {label: item["metrics"][metric] for label, item in (("control", control), ("candidate", candidate))}
        prediction = trial["prediction"]
        if control["original_window_matches"] and control["rng_before"] == candidate["rng_before"]:
            status = ("supported" if measured["control"] == prediction["control"]
                      and measured["candidate"] >= prediction["candidate_min"] else "refuted")
    result.update(status=status, measured=measured, control=control, candidate=candidate,
                  replayed_prefix_segments=len(prefix), comparison_seconds=round(time.monotonic() - started, 3),
                  model=model)
    write_json(output / "feedback.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--reconsider", action="store_true", help="Review the learner's own previous result once.")
    args = parser.parse_args()
    key = os.environ.get("GAMEAGENT_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        parser.error("Set GAMEAGENT_API_KEY or DEEPSEEK_API_KEY.")
    result = run(args.godot.resolve(strict=True), inside(PROJECT, args.campaign),
                 os.environ.get("LEARNING_MODEL", "deepseek-v4-pro"), key, args.reconsider)
    print({name: result[name] for name in ("status", "proposal", "measured", "comparison_seconds") if name in result})
