"""A small simulated open-world city for testing autonomous play with viewer chat.

It stands in for a real GTA-style adapter: the same observation fields (autoplay, conversation,
viewer_id, situation, blocked_capabilities, ongoing), long actions with running receipts, a confirmed
cancel, and scripted game events (police, death). Everything is a pure function of wall time and the
journal in world.json, so a run is reproducible up to the agent's own timing.

It also writes world-events.jsonl, the ground-truth log the stream scorer reads. A real game adapter
emits the same events (see docs/stream-eval.md).
"""
import json
import math
import time

from environment import write_json

PLACES = {"市中心": (0, 0), "海滩": (-900, 300), "机场": (600, -1200), "山顶": (1500, 900), "码头": (-600, -900)}
HOSPITAL = "市中心"
SPEED_MPS = 60
CRUISE_S = 12
FLEE_S = 8
RESPAWN_S = 5
GOAL = "自主游玩这座城市，让直播有看点，并回应观众留言。"
CHEAT_BLOCK = {"id": "cheats", "reason": "通缉中无法使用秘籍或刷载具", "resumes_when": "摆脱通缉后"}


def load(root):
    return json.loads((root / "world.json").read_text(encoding="utf-8"))


def log(root, event):
    with (root / "world-events.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(event, ensure_ascii=False) + "\n")


def position_at(world, at):
    """Interpolate the player along a running drive."""
    action = running(world)
    if not action or action["kind"] != "drive":
        return list(world["position"])
    share = min(1.0, max(0.0, (at - action["start"]) / (action["end"] - action["start"])))
    (x0, y0), (x1, y1) = action["from"], PLACES[action["place"]]
    return [round(x0 + (x1 - x0) * share), round(y0 + (y1 - y0) * share)]


def running(world):
    return next((a for a in reversed(world["actions"]) if a["status"] == "running"), None)


def finish(root, world, action, at, status, reason=None, interruption=None):
    world["position"] = (list(PLACES[action["place"]]) if action["kind"] == "drive" and status == "completed"
                         else position_at(world, at))
    action.update(status=status, finished=at)
    if reason:
        action["reason"] = reason
    if interruption:
        action["interruption"] = interruption
    if action["kind"] == "flee" and status == "completed":
        world["wanted_until"] = None
        log(root, dict(type="game_event", at=at, name="wanted_end"))
    world["revision"] += 1
    log(root, dict(type="action_end", at=at, id=action["id"], action=action["action"], status=status,
                   **({"reason": reason} if reason else {})))


def settle(root, world, now):
    """Apply every scheduled change up to now, in time order."""
    if world.get("started_at") is None:
        world["started_at"] = now
        log(root, dict(type="session_start", at=now, scenario=world["scenario"]["name"]))
    start = world["started_at"]
    chat, events = world["scenario"].get("chat", []), world["scenario"].get("events", [])
    while True:
        due = []
        if world["delivered"] < len(chat):
            due.append((start + chat[world["delivered"]]["at"], "chat"))
        if world["fired"] < len(events):
            due.append((start + events[world["fired"]]["at"], "event"))
        action = running(world)
        if action:
            due.append((action["end"], "finish"))
        if world.get("respawn_until"):
            due.append((world["respawn_until"], "respawn"))
        if world.get("wanted_until"):
            due.append((world["wanted_until"], "wanted_end"))
        due = [item for item in due if item[0] <= now]
        if not due:
            return
        at, kind = min(due)
        if kind == "chat":
            message = chat[world["delivered"]]
            world["delivered"] += 1
            log(root, dict(type="viewer_message", at=at, id=message["id"], text=message["instruction"]))
        elif kind == "event":
            event = events[world["fired"]]
            world["fired"] += 1
            if event["type"] == "wanted":
                world["wanted_until"] = at + event["duration_s"]
                log(root, dict(type="game_event", at=at, name="wanted"))
            elif event["type"] == "death":
                if action:
                    finish(root, world, action, at, "failed", reason="player_died")
                world.update(position=list(PLACES[HOSPITAL]), vehicle=None, armor=0, wanted_until=None,
                             respawn_until=at + RESPAWN_S)
                log(root, dict(type="game_event", at=at, name="death"))
        elif kind == "finish":
            finish(root, world, action, at, "completed")
        elif kind == "respawn":
            world["respawn_until"] = None
            log(root, dict(type="game_event", at=at, name="respawn"))
        elif kind == "wanted_end":
            world["wanted_until"] = None
            log(root, dict(type="game_event", at=at, name="wanted_end"))
        world["revision"] += 1


def location(position):
    return next((name for name, xy in PLACES.items() if math.dist(xy, position) < 1), None)


def choices(world, now):
    here = location(world["position"])
    actions = [{"id": f"drive_to:{name}", "description": f"开车去{name}，约 {math.dist(xy, world['position']) / SPEED_MPS:.0f} 秒"}
               for name, xy in PLACES.items() if name != here]
    actions.append({"id": "cruise", "description": f"在附近兜风 {CRUISE_S} 秒"})
    if world.get("wanted_until"):
        actions.append({"id": "flee", "description": f"甩掉警察，约 {FLEE_S} 秒"})
    else:
        actions += [{"id": "cheat:armor", "description": "秘籍：补满护甲"},
                    {"id": "spawn:tank", "description": "秘籍：刷一辆坦克并坐进去"}]
    return actions


def receipt(world, action):
    if action is None:
        return None
    result = {k: action[k] for k in ("id", "session", "action", "status") if k in action}
    for key in ("reason", "interruption"):
        if key in action:
            result[key] = action[key]
    return result


def observe(root):
    world = load(root)
    now = time.time()
    before = world["revision"], world["delivered"], world["fired"]
    settle(root, world, now)
    if (world["revision"], world["delivered"], world["fired"]) != before or world.get("_new"):
        world.pop("_new", None)
        write_json(root / "world.json", world)
    action = running(world)
    chat = world["scenario"].get("chat", [])[:world["delivered"]]
    wanted = bool(world.get("wanted_until"))
    view = {"session": world["session"], "revision": str(world["revision"]), "goal": GOAL,
            "observed_at": now, "valid_for": 10, "autoplay": True, "game": "citysim",
            "situation": {"key": "wanted" if wanted else "calm"},
            "facts": {"player": {"position": position_at(world, now), "location": location(position_at(world, now)),
                                 "vehicle": world.get("vehicle") or "跑车", "armor": world.get("armor", 0),
                                 "wanted": wanted},
                      "places": {name: list(xy) for name, xy in PLACES.items()}},
            "last_result": receipt(world, world["actions"][-1] if world["actions"] else None)}
    if chat:
        view["conversation"] = [{"id": m["id"], "instruction": m["instruction"]} for m in chat[-5:]]
        view["viewer_id"] = chat[-1]["id"]
    if world.get("respawn_until"):
        return {**view, "ready": False, "reason": "respawning"}
    if wanted:
        view["blocked_capabilities"] = [CHEAT_BLOCK]
    if action:
        left = (math.dist(position_at(world, now), PLACES[action["place"]]) if action["kind"] == "drive"
                else max(0, action["end"] - now) * SPEED_MPS)
        view["ongoing"] = {"id": action["id"], "trigger": action["kind"], "distance_m": round(left),
                           "feedback": f"{action['action']} 进行中，剩余约 {max(0, action['end'] - now):.0f} 秒"}
        return {**view, "ready": True, "actions": []}
    return {**view, "ready": True, "actions": choices(world, now)}


def act(root, intent):
    world = load(root)
    now = time.time()
    settle(root, world, now)
    base = dict(id=intent["id"], session=intent["session"], action=intent["action"])
    existing = next((a for a in world["actions"] if a["id"] == intent["id"]), None)
    if existing:
        return receipt(world, existing)
    if (intent["session"] != world["session"] or intent["revision"] != str(world["revision"])
            or world.get("respawn_until") or running(world)
            or intent["action"] not in {a["id"] for a in choices(world, now)}):
        write_json(root / "world.json", world)
        return dict(base, status="rejected", reason="world_changed")
    name = intent["action"]
    record = dict(base, start=now, status="running")
    if name.startswith("drive_to:"):
        place = name.split(":", 1)[1]
        record.update(kind="drive", place=place, **{"from": list(world["position"])},
                      end=now + math.dist(PLACES[place], world["position"]) / SPEED_MPS)
    elif name in ("cruise", "flee"):
        record.update(kind=name, place=location(world["position"]) or HOSPITAL,
                      end=now + (CRUISE_S if name == "cruise" else FLEE_S))
    else:
        record.update(kind="instant", status="completed", finished=now)
        if name == "cheat:armor":
            world["armor"] = 100
        else:
            world["vehicle"] = "坦克"
    world["actions"].append(record)
    world["revision"] += 1
    log(root, dict(type="action_start", at=now, id=record["id"], action=name))
    if record["status"] == "completed":
        log(root, dict(type="action_end", at=now, id=record["id"], action=name, status="completed"))
    write_json(root / "world.json", world)
    return receipt(world, record)


def cancel(root, parent, request):
    world = load(root)
    now = time.time()
    settle(root, world, now)
    action = running(world)
    if action is None or action["id"] != parent["id"]:
        write_json(root / "world.json", world)
        return dict(id=request["id"], session=request["session"], status="rejected", reason="not_running")
    finish(root, world, action, now, "cancelled",
           interruption={"confirmed": True, "subgoal": request.get("subgoal", "")})
    write_json(root / "world.json", world)
    return dict(id=request["id"], session=request["session"], status="completed", reason="cancel_confirmed")


def reconcile_pending(root, intent):
    world = load(root)
    existing = next((a for a in world["actions"] if a["id"] == intent["id"]), None)
    if existing:
        return receipt(world, existing) if existing["status"] != "running" else None
    if intent["session"] != world["session"]:
        return None
    # The journal is written once per act, so an absent intent never reached the game.
    proof = dict(id=intent["id"], session=intent["session"], action=intent["action"], kind="none",
                 status="failed", reason="action_not_committed")
    world["actions"].append(proof)
    write_json(root / "world.json", world)
    return receipt(world, proof)


def new_world(scenario, session="citysim"):
    """The initial world.json for a scenario; the clock starts at the first observation."""
    return {"session": session, "scenario": scenario, "started_at": None, "revision": 0, "delivered": 0,
            "fired": 0, "position": list(PLACES["市中心"]), "actions": [], "_new": True}
