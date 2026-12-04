"""Run held-out CAIRNFALL openings through a frozen learned controller."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
import sys
import time

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT), str(PROJECT / "runtime")]
from blind_rule import METRICS, requested_offset, validate_proposal
from collect import collect, prepare
from engine import encounter
from environment import adapter_for, dispatch, inside, write_json
from freeze_blind import digest
from learning.evidence import read_trace
from review_run import issue


def measure(native):
    prior = native["before"]["player_hp"]
    loss = 0
    for frame in native["frames"]:
        current = frame["state"]["player_hp"]
        loss += max(0, prior - current)
        prior = current
    events = Counter(event["kind"] for event in native["events"])
    return {"health_loss": round(loss, 3), "perfect_dodges": events["perfect_dodge"],
            "player_hit_events": events["player_hurt"],
            "damage_basic": round(native["after"]["damage_basic"] - native["before"]["damage_basic"], 3),
            "damage_skill": round(native["after"]["damage_skill"] - native["before"]["damage_skill"], 3)}


def totals(segments):
    measurements = [measure(segment) for segment in segments]
    return {name: round(sum(item[name] for item in measurements), 3) for name in METRICS}


def first_native_input(segment, binding):
    button, skills, movement = binding["button"], binding["skills"], binding["move"]
    if not button and not skills and not any(movement):
        return None
    for row in segment["frames"]:
        latched = row["latched"]
        if (button and not latched[button] or skills and not latched["skills"] & skills
                or any(movement) and (latched["move"][0], latched["move"][2]) != tuple(movement)):
            continue
        return row["tick"]
    return None


def score_pair(godot, campaign, adapter, initial, control, seed, limit, tier, proposal):
    trails = []
    candidate = []
    stop = None
    rule = proposal["rule"]
    matched = True
    with encounter(godot, campaign / "game", campaign / "candidate", seed, limit, write_json, tier=tier) as world:
        alternate = adapter.read(world / "initial.json")
        comparable = ("seed", "boss", "tier", "class", "facts")
        if any(alternate[key] != initial[key] for key in comparable):
            return {"status": "unknown", "reason": "different_opening"}
        time.sleep(0.35)
        for stock in control:
            view = dispatch(adapter, world)
            if not view["ready"]:
                stop = "candidate_stopped_early"
                break
            start = view["facts"]
            binding = adapter.binding(stock["action"])
            edit, decision = requested_offset(rule, stock["action"], start, binding)
            if edit is not None:
                write_json(world / "controller-override.json", {"tick": start["tick"], "action": stock["action"],
                                                               "changes": {"offset": edit}})
            try:
                actual = issue(adapter, world, stock["action"])
            except RuntimeError:
                stop = "unconfirmed_candidate_receipt"
                break
            candidate.append(actual)
            if matched:
                if start != stock["before"] or actual["rng_before"] != stock["rng_before"]:
                    stop = "unmatched_prefix"
                if edit is None and (actual["after"] != stock["after"] or actual["events"] != stock["events"]
                                     or actual["frames"] != stock["frames"]):
                    stop = "unmatched_stock_replay"
            actual_input = first_native_input(actual, binding)
            stock_input = first_native_input(stock, binding)
            if edit is not None and actual_input != start["tick"] + edit + 1:
                stop = "rule_input_unconfirmed"
            if edit is not None:
                matched = False
            trails.append({"action": stock["action"], "start_tick": start["tick"], "rule_decision": decision,
                           "requested_offset": edit, "control_native_input": stock_input,
                           "candidate_native_input": actual_input,
                           "control_receipt": stock["id"], "candidate_receipt": actual["id"],
                           "control_events": stock["events"], "candidate_events": actual["events"],
                           "control": measure(stock), "candidate": measure(actual)})
            if stop:
                break
    counts = Counter(row["rule_decision"] for row in trails)
    applied = [row for row in trails if row["rule_decision"] == "applied"]
    if not stop and candidate[-1]["after"]["tick"] != control[-1]["after"]["tick"]:
        stop = "different_measurement_horizons"
    a, b = totals(control), totals(candidate)
    metric = proposal["monitoring"]["metric"]
    sign = 1 if proposal["monitoring"]["direction"] == "increase" else -1
    effect = round(sign * (b[metric] - a[metric]), 3)
    status = ("unknown" if stop else "no_exposure" if not applied else "improved" if effect > 0
              else "regressed" if effect < 0 else "no_change")
    return {"status": status, "reason": stop, "applied": len(applied), "rule_decisions": dict(counts),
            "control": a, "candidate": b, "metric": metric, "effect_in_expected_direction": effect,
            "applied_windows_with_more_health_loss": sum(
                row["candidate"]["health_loss"] > row["control"]["health_loss"] for row in applied),
            "applied_windows_with_no_primary_gain": sum(
                sign * (row["candidate"][metric] - row["control"][metric]) <= 0 for row in applied),
            "control_final": control[-1]["after"], "candidate_final": candidate[-1]["after"] if candidate else None,
            "paired_timeline": trails}


def run_opening(godot, source, campaign, plan, proposal):
    adapter = adapter_for("cairnfall")
    prepare(godot, source, campaign)
    stock = collect(godot, campaign, plan["seed"], plan["tick_limit"], tier=plan["tier"])
    initial = adapter.read(campaign / "baseline/initial.json")
    trace = read_trace(campaign / "gameagent/flow-trace/events.sqlite3")
    ids = {cmd["receipt"]["id"] for cmd in trace["commands"]
           if cmd["receipt"].get("status") == "completed" and cmd["receipt"].get("session") == initial["session"]}
    control = [adapter.read(path) for path in sorted((campaign / "baseline/native").glob("*.json"))]
    if not control or any(item["id"] not in ids for item in control):
        result = {"status": "unknown", "reason": "unlinked_stock_receipt"}
    else:
        result = score_pair(godot, campaign, adapter, initial, control, stock["seed"], stock["tick_limit"],
                            stock["tier"], proposal)
    result.update(plan=plan, stock_seconds=stock["seconds"])
    write_json(campaign / "paired-result.json", result)
    return result


def run(godot, source, cohort):
    adapter = adapter_for("cairnfall")
    frozen = adapter.read(cohort / "frozen.json")
    proposal = adapter.read(cohort / "learner-proposal.json")
    validate_proposal(proposal, set(adapter.BINDINGS))
    if frozen["rule_sha256"] != digest(proposal) or frozen["test_feedback_available_to_learner"]:
        raise ValueError("The candidate is not the frozen blind rule.")
    if proposal["rule"] is None:
        write_json(cohort / "score.json", {"status": "no_rule_proposed", "monitoring": proposal["monitoring"]})
        return
    # Allocate the two openings after freezing. The learner never receives this plan during the test.
    with (cohort / "blind-plan.json").open("x", encoding="utf-8") as file:
        seeds = secrets.SystemRandom().sample(range(1, 1_000_000_000), 2)
        plan = [{"tier": tier, "seed": seed, "tick_limit": 1080}
                for tier, seed in zip(("wayfarer", "veteran"), seeds)]
        json.dump(plan, file)
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(run_opening, godot, source, cohort / f"opening-{number}", item, proposal)
                for number, item in enumerate(plan, 1)]
        results = []
        for item, job in zip(plan, jobs):
            try:
                results.append(job.result())
            except (OSError, RuntimeError, ValueError, TimeoutError) as error:
                results.append({"status": "unknown", "reason": str(error), "plan": item})
    if frozen["rule_sha256"] != digest(adapter.read(cohort / "learner-proposal.json")):
        raise ValueError("The candidate changed while blind scoring was in progress.")
    status = "two_improved" if all(item["status"] == "improved" for item in results) else "not_established"
    score = {"status": status, "rule_sha256": frozen["rule_sha256"], "monitoring": proposal["monitoring"],
             "openings": [{k: v for k, v in item.items() if k != "paired_timeline"} for item in results],
             "seconds": round(time.monotonic() - started, 3)}
    write_json(cohort / "score.json", score)
    print(json.dumps(score, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort", type=Path)
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--game-source", type=Path, required=True)
    args = parser.parse_args()
    if not (os.environ.get("GAMEAGENT_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")):
        parser.error("Set GAMEAGENT_API_KEY or DEEPSEEK_API_KEY.")
    run(args.godot.resolve(strict=True), args.game_source.resolve(strict=True), inside(PROJECT, args.cohort))
