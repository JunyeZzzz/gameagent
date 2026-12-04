"""Return a completed blind cohort to its learner for an independent review."""

import argparse
from functools import partial
import json
import os
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT), str(PROJECT / "runtime")]
from benchmarks.learning_sandbox import ask_model
from environment import adapter_for, inside, write_json
from freeze_blind import digest
from learning.control_candidate import review_outcome


def settlement_trace(adapter, path, expected_receipt):
    native = adapter.read(path)
    if native["id"] != expected_receipt:
        raise ValueError("The post-review timeline does not belong to the scored receipt.")
    ticks = {item["resolve_tick"] for item in native["before"]["hazards"] if not item["resolved"]}
    ticks.update(item["tick"] for item in native["events"])
    frames = []
    for row in native["frames"]:
        if row["tick"] in ticks or row["issued"]:
            state = row["state"]
            frames.append({"tick": row["tick"], "latched": row["latched"],
                           **{name: state[name] for name in ("player_hp", "player_pos", "iframe_ticks", "dodge_ticks")}})
    return {"starting_hazards": native["before"]["hazards"], "frames": frames, "events": native["events"]}


def review(cohort, model, key, recheck=False):
    adapter = adapter_for("cairnfall")
    score = adapter.read(cohort / "score.json")
    frozen = adapter.read(cohort / "learner-proposal.json")
    if score.get("rule_sha256") != digest(frozen):
        raise ValueError("The score does not link to this frozen candidate.")
    results = []
    for number, outcome in enumerate(score["openings"], 1):
        path = cohort / f"opening-{number}/paired-result.json"
        row = {name: outcome[name] for name in ("status", "reason", "applied", "rule_decisions", "control", "candidate",
                "applied_windows_with_more_health_loss", "applied_windows_with_no_primary_gain") if name in outcome}
        row["tier"] = outcome["plan"]["tier"]
        if "rule_decisions" in row:
            counts = row["rule_decisions"]
            commands = sum(counts.values())
            row["exposure_funnel"] = {"commands": commands,
                                      "matching_action": commands - counts.get("unmatched_action", 0),
                                      "rejected_by_guard": counts.get("guard_unsatisfied", 0),
                                      "applied": row["applied"]}
        if path.exists():
            applied = [item for item in adapter.read(path).get("paired_timeline", []) if item["rule_decision"] == "applied"]
            windows = []
            for item in applied[:8]:
                name = f"{int(item['start_tick']):06d}.json"
                windows.append({**item, **{f"{label}_trace": settlement_trace(
                    adapter, path.parent / arm / "native" / name, item[f"{label}_receipt"])
                    for label, arm in (("control", "baseline"), ("candidate", "candidate"))}})
            row["applied_native_windows"] = windows
        results.append(row)
    packet = {"frozen_candidate": frozen, "cohort_status": score["status"], "opening_results": results}
    directory = cohort / "post-blind"
    if recheck:
        packet["previous_review"] = adapter.read(directory / "learner-review.json")
        directory = directory / "rechecked"
    directory.mkdir()
    write_json(directory / "input.json", packet)
    result = review_outcome(packet, partial(ask_model, model, key))
    write_json(directory / "learner-review.json", result)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort", type=Path)
    parser.add_argument("--recheck", action="store_true", help="Audit the learner's earlier review against the exposure funnel.")
    args = parser.parse_args()
    key = os.environ.get("GAMEAGENT_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        parser.error("Set GAMEAGENT_API_KEY or DEEPSEEK_API_KEY.")
    cohort = inside(PROJECT, args.cohort)
    freeze = adapter_for("cairnfall").read(cohort / "frozen.json")
    review(cohort, freeze["model"], key, args.recheck)
