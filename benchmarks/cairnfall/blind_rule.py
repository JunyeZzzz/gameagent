"""CAIRNFALL controller fields and the bounded blind-evaluation rule."""

import math

FIELDS = ("hazard_ticks", "hazard_danger", "hazard_shape", "hazard_contains_player", "stamina", "player_hp", "dodge_ticks",
          "iframe_ticks", "stun_ticks", "counter_lock_ticks", "attack_cd_ticks", "boss_distance_xz",
          "signature_value", "signature_max")
METRICS = ("health_loss", "perfect_dodges", "player_hit_events", "damage_basic", "damage_skill")


def validate_proposal(value, actions, *, allow_binding_changes=False):
    if not isinstance(value, dict) or "rule" not in value or not isinstance(value.get("rationale"), str):
        raise ValueError("Provide rule and rationale.")
    monitor = value.get("monitoring")
    if (not isinstance(monitor, dict) or monitor.get("metric") not in METRICS
            or monitor.get("direction") not in ("increase", "decrease")
            or any(not isinstance(monitor.get(field), str) or not monitor[field].strip()
                   for field in ("inspect", "revise_if"))):
        raise ValueError("Choose a supported metric and direction and give explicit monitoring and revision criteria.")
    rule = value["rule"]
    if rule is None:
        return
    required = {"actions", "guards", "offset"}
    permitted = required | {"changes"} if allow_binding_changes else required
    if not isinstance(rule, dict) or not required <= rule.keys() <= permitted:
        raise ValueError("Use the rule fields declared for this experiment.")
    names = rule["actions"]
    if (not isinstance(names, list) or not names or any(not isinstance(name, str) for name in names)
            or not set(names) <= actions or len(names) != len(set(names))):
        raise ValueError("Use distinct action IDs from the stock action menu.")
    guards = rule["guards"]
    if not isinstance(guards, list) or len(guards) > 6:
        raise ValueError("Use a list of up to six scalar guards.")
    for guard in guards:
        if (not isinstance(guard, dict) or guard.keys() != {"field", "op", "value"}
                or guard["field"] not in FIELDS or guard["op"] not in ("lte", "gte", "eq")
                or type(guard["value"]) not in (int, float) or not math.isfinite(guard["value"])):
            raise ValueError("Each guard compares an available scalar field to a finite number.")
    offset = rule["offset"]
    if (not isinstance(offset, dict) or offset.keys() != {"field", "add"}
            or offset["field"] not in (None, *FIELDS)
            or type(offset["add"]) is not int or not -36 <= offset["add"] <= 36):
        raise ValueError("Offset must be an available field or null plus a signed integer of at most 36 ticks.")
    changes = rule.get("changes", {})
    if not isinstance(changes, dict) or not changes.keys() <= {"hold", "move"}:
        raise ValueError("Optional binding changes can set only hold and move.")
    if "hold" in changes and (type(changes["hold"]) is not int or not 1 <= changes["hold"] <= 36):
        raise ValueError("An explicit hold must be from 1 to 36 ticks.")
    if "move" in changes:
        move = changes["move"]
        if (not isinstance(move, list) or len(move) != 2
                or any(type(x) not in (int, float) or not math.isfinite(x) for x in move)
                or math.hypot(*move) > 1.000001):
            raise ValueError("Move must be a bounded X/Z vector.")


def live_fields(facts):
    values = {key: facts.get(key) for key in FIELDS}
    hazards = [item for item in facts["hazards"] if not item["resolved"] and item["resolve_tick"] >= facts["tick"]]
    if hazards:
        nearest = min(hazards, key=lambda item: item["resolve_tick"])
        values.update(hazard_ticks=nearest["resolve_tick"] - facts["tick"], hazard_danger=nearest["danger"],
                      hazard_shape=nearest["shape"])
        if "contains_player" in nearest:
            values["hazard_contains_player"] = int(nearest["contains_player"])
    if "player_pos" in facts and "boss_pos" in facts:
        player, boss = facts["player_pos"], facts["boss_pos"]
        values["boss_distance_xz"] = round(math.hypot(player[0] - boss[0], player[2] - boss[2]), 3)
    return values


def requested_binding(rule, action, facts, binding):
    """Fall back to the stock input if the rule cannot fit the action segment."""
    if action not in rule["actions"]:
        return None, "unmatched_action"
    observed = live_fields(facts)
    operations = {"gte": lambda a, b: a >= b, "lte": lambda a, b: a <= b, "eq": lambda a, b: a == b}
    for guard in rule["guards"]:
        actual = observed[guard["field"]]
        if actual is None or not operations[guard["op"]](actual, guard["value"]):
            return None, "guard_unsatisfied"
    formula = rule["offset"]
    field = 0 if formula["field"] is None else observed[formula["field"]]
    if field is None:
        return None, "offset_field_unavailable"
    offset = field + formula["add"]
    changes = {"offset": offset, **rule.get("changes", {})}
    if int(offset) != offset or offset < 0 or offset + changes.get("hold", binding["hold"]) > binding["frames"]:
        return None, "offset_outside_segment"
    changes["offset"] = int(offset)
    if "move" in changes:
        changes["move"] = tuple(changes["move"])
    changes = {field: value for field, value in changes.items() if value != binding[field]}
    if not changes:
        return None, "same_as_stock"
    return changes, "applied"


def requested_offset(rule, action, facts, binding):
    """Compatibility projection for timing-only callers."""
    if rule.get("changes"):
        raise ValueError("This caller supports timing edits only.")
    changes, reason = requested_binding(rule, action, facts, binding)
    return (changes["offset"] if changes else None), reason
