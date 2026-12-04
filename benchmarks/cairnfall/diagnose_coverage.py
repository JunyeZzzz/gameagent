"""Let a learner discover a fresh failure and produce an executable binding rule."""

import argparse
from functools import partial
import json
import os
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT), str(PROJECT / "runtime")]
from benchmarks.learning_sandbox import ask_model
from blind_rule import FIELDS, METRICS, live_fields, requested_binding, validate_proposal
from blind_run import measure
from coverage import native_openings
from environment import adapter_for, inside, write_json
from freeze_blind import digest
from learning.control_candidate import INSTRUCTIONS, propose_candidate
from learning.investigate import SELECT
from review_run import compact, values


CRITERIA = {"min_independent_improving_seeds": 2, "min_primary_improvement": 0.001,
            "side_effects": {"increase_health_loss": 0, "increase_player_hits": 0, "decrease_player_damage": 0,
                             "additional_death": 0, "lost_action_latch": 0},
            "followup_segments": 2, "openings_per_cohort": 9, "opportunities_per_opening": 2,
            "pre_intervention_replay_attempts": 3}

DIAGNOSE = INSTRUCTIONS + """
Start by diagnosing a failure from the inspected current engine receipts. Include
diagnosis {receipt_id, evidence_ticks, stage, explanation} alongside the rule.
Use stage one of input, action_start, target_effect, settlement. Cite integer engine
ticks in the selected receipt. An input can be delivered and the action still fail.
Any proposed rule must change the actual binding on the diagnosed example. The rule
may only see the available features, and has to transfer without the episode timestamp.
Both test arms submit the same high-level intent that was issued in the diagnosed receipt.
The rule can change only that intent's native timing, hold or movement binding. It cannot
replace a submitted intent with a different action or select new high-level intents.
The proposed mechanism remains a hypothesis pending a paired engine result.
If closed results from your own previous trial are present, use them to distinguish
no exposure, an unchanged settlement, and a proven benefit. Select a diagnosis from
the new inspected receipts. Your next rule must be tested on unseen seeds again.
"""
SELECT_CASES = SELECT + """
Interpret each array using its column names. Action-specific measured outcomes include movement
in world coordinates and the native action start signals. A segment without outgoing damage
does not by itself identify an ineffective movement, defense or observation command.
When a resource requirement is visible, distinguish an action the engine could not reasonably
start from an execution failure a controller binding can change within the recorded window.
The last columns show whether the relevant hazard settles inside the observed trail and what
events followed the command. Select an incident supported by a measured outcome when possible.
"""


def closed_feedback(adapter, candidate, cohort, *, full_native=False):
    manifest = adapter.read(candidate / "candidate.json")
    proposal = adapter.read(candidate / "learner-proposal.json")
    score = adapter.read(cohort / "score.json")
    if (manifest.get("origin") != "learner-current-clean-native-evidence"
            or manifest.get("initial_external_knowledge") != []
            or manifest["candidate_sha256"] != digest(proposal)
            or score["frozen_candidate"] != digest(proposal)):
        raise ValueError("Feedback must come from the completed cohort for the clean learner's previous candidate.")
    openings = {plan["seed"]: plan for plan, _, _ in native_openings(adapter, cohort)}
    seen = set(openings) | set(manifest.get("previously_seen_seeds", []))
    design = adapter.read(cohort / "coverage-plan.json").get("trial_design", {})
    seen.update(design.get("excluded_seen_seeds", []))
    prior_development = candidate.parent / manifest["development"]
    seen.update(plan["seed"] for plan, _, _ in native_openings(adapter, prior_development))
    rows = []
    for result in score["results"]:
        result = {name: result[name] for name in ("seed", "tier", "status", "reason", "opportunity", "effect", "control",
                  "candidate", "pair_state", "violations", "scored_arm_prefix") if name in result}
        result["cohort"] = cohort.name
        plan = openings[result["seed"]]
        state = result.get("pair_state") or {}
        if result.get("control") is not None and state.get("native_candidate_ticks"):
            op = result["opportunity"]
            tick = int(op["tick"])
            prefix = result.get("scored_arm_prefix", "evaluation")
            for label in ("control", "candidate"):
                raw = adapter.read(cohort / plan["session"] / f"{prefix}-{label}" / "native" / f"{tick:06}.json")
                if raw["id"] != state[f"{label}_receipt"]:
                    raise ValueError("A feedback trace does not match its scored native receipt.")
                moments = {event["tick"] for event in raw["events"]}
                moments.update(hazard["resolve_tick"] for hazard in raw["before"]["hazards"])
                if full_native:
                    result[f"{label}_native_window"] = {
                        "before": raw["before"], "after": raw["after"], "events": raw["events"],
                        "values": values(raw), "frames": [
                            {"tick": frame["tick"], "latched": frame["latched"],
                             **{k: frame["state"][k] for k in ("player_hp", "player_pos", "iframe_ticks",
                                 "dodge_ticks", "stun_ticks", "stamina", "hazards")}}
                            for frame in raw["frames"]],
                    }
                    continue
                result[f"{label}_native_window"] = {"values": values(raw), "events": raw["events"], "frames": [
                    {"tick": frame["tick"], "player_hp": frame["state"]["player_hp"],
                     "player_pos": frame["state"]["player_pos"], "iframe_ticks": frame["state"]["iframe_ticks"],
                     "dodge_ticks": frame["state"]["dodge_ticks"], "stamina": frame["state"]["stamina"]}
                    for frame in raw["frames"] if frame["tick"] in moments]}
        rows.append(result)
    return {"previous_candidate": proposal, "closed_scores": rows, "score": score["status"],
            "previous_candidate_sha256": manifest["candidate_sha256"], "seen_seeds": sorted(seen)}


def followthrough(segment, opening, index):
    snapshots = [segment["before"], *(frame["state"] for frame in segment["frames"])]
    hazards = {hazard["resolve_tick"] for state in snapshots for hazard in state["hazards"]
               if not hazard["resolved"] and hazard["resolve_tick"] >= segment["before"]["tick"]}
    through = max(segment["after"]["tick"], min(max(hazards, default=0), segment["after"]["tick"] + 144))
    watched = [row for row in opening[index:index + 5] if row["before"]["tick"] < through]
    trail = []
    for row in watched:
        events = [event for event in row["events"] if event["tick"] <= through]
        important = hazards | {event["tick"] for event in events}
        trail.append({"receipt_id": row["id"], "intent": row["action"], "start": row["before"]["tick"],
                      "observed_through": min(through, row["after"]["tick"]), "events": events,
                      "settlement_frames": [{"tick": frame["tick"], "latched": frame["latched"],
                          **{key: frame["state"][key] for key in ("player_hp", "player_pos", "iframe_ticks", "hazards")}}
                          for frame in row["frames"] if frame["tick"] in important]})
    end = trail[-1]["observed_through"] if trail else segment["before"]["tick"]
    return {"observed_through": end, "unobserved_hazard_ticks": sorted(tick for tick in hazards if tick > end),
            "prior_events": [event for row in opening[max(0, index - 2):index] for event in row["events"]],
            "trail": trail}


def develop(directory, output, learner, previous=None):
    adapter = adapter_for("cairnfall")
    cases = {}
    opening_rows = {}
    for plan, _, rows in native_openings(adapter, directory):
        opening_rows[plan["session"]] = rows
        for index, row in enumerate(rows):
            cases[row["id"]] = (plan["session"], row, index)
    columns = ("id", "opening", "tick", "intent", "active_hazard_ticks", "danger", "shape", "hazard_contains_player",
               "distance_xz", "stamina", "damage_taken", "basic_damage", "skill_damage", "movement_xz",
               "dodge_starts", "matching_skill_starts", "signature_resource", "submitted_skill_resource_cost",
               "engine_events", "later_events_before_resolution", "unobserved_hazard_ticks")
    catalog = []
    for identifier, (opening, segment, index) in cases.items():
        observed = live_fields(segment["before"])
        result = measure(segment)
        summary = values(segment)
        before, after = segment["before"]["player_pos"], segment["after"]["player_pos"]
        movement = [round(after[i] - before[i], 3) for i in (0, 2)]
        costs = segment["before"].get("skill_resource_costs")
        action = segment["action"]
        resource_cost = costs[int(action[-1]) - 1] if costs is not None and action.startswith("skill_") else None
        trail = followthrough(segment, opening_rows[opening], index)
        catalog.append([identifier, opening, segment["before"]["tick"], segment["action"],
                        *(observed[key] for key in ("hazard_ticks", "hazard_danger", "hazard_shape", "hazard_contains_player",
                                                   "boss_distance_xz", "stamina")),
                        *(result[key] for key in ("health_loss", "damage_basic", "damage_skill")), movement,
                        summary["dodge_starts"], summary.get(f"{segment['action']}_starts"),
                        observed["signature_value"], resource_cost,
                        [event["kind"] for event in segment["events"]],
                        [event["kind"] for row in trail["trail"][1:] for event in row["events"]],
                        trail["unobserved_hazard_ticks"]])
    output.mkdir()

    def record(name, data):
        write_json(output / name, data)

    intake = {"initial_external_knowledge": [], "columns": columns, "receipt_catalog": catalog,
              "collection": "balanced shuffled stock action menu through the public GameAgent adapter"}
    record("selection-input.json", intake)
    selected = json.loads(learner(SELECT_CASES, intake, []))
    record("selection.json", selected)
    ids = selected.get("inspect")
    if (not isinstance(ids, list) or len(ids) > 3 or any(not isinstance(i, str) or i not in cases for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Inspect between zero and three distinct observed receipt IDs.")
    if not ids:
        write_json(output / "no_candidate.json", selected)
        return
    evidence = []
    for identifier in ids:
        opening, segment, index = cases[identifier]
        evidence.append({**compact(segment), "followthrough": followthrough(segment, opening_rows[opening], index)})
    packet = {"initial_external_knowledge": [], "inspected_native_receipts": evidence,
               "action_bindings": {action: adapter.binding(action) for action in adapter.BINDINGS},
               "available_features": list(FIELDS), "metrics": list(METRICS), "cohort_criteria": CRITERIA,
               "rule_schema": {"actions": ["stock action IDs"], "guards": [
                   {"field": "live feature", "op": "lte, gte or eq", "value": "finite number"}],
                   "offset": {"field": "live feature or null", "add": "integer ticks"},
                   "changes": {"hold": "optional 1-36 ticks", "move": "optional bounded [x, z] vector"}},
               "feature_notes": "Hazard fields describe the nearest unresolved hazard in the current observation. "
                                "hazard_contains_player is the original engine overlap predicate (one or zero). "
                                "hazard_ticks = resolve_tick - current tick. Offsets are relative to start; "
                                "missing features or invalid offsets fall back to stock."}
    if previous is not None:
        packet["closed_own_feedback"] = previous
    def validate(proposal):
        validate_proposal(proposal, set(adapter.BINDINGS), allow_binding_changes=True)
        diagnosis = proposal.get("diagnosis")
        if (not isinstance(diagnosis, dict) or diagnosis.get("receipt_id") not in ids
                or diagnosis.get("stage") not in ("input", "action_start", "target_effect", "settlement")
                or not isinstance(diagnosis.get("explanation"), str) or not diagnosis["explanation"].strip()):
            raise ValueError("Diagnose one inspected receipt and state the affected execution stage.")
        segment = cases[diagnosis["receipt_id"]][1]
        ticks = diagnosis.get("evidence_ticks")
        measured = {row["tick"] for row in segment["frames"]} | {segment["before"]["tick"]}
        opening, _, index = cases[diagnosis["receipt_id"]]
        trail = followthrough(segment, opening_rows[opening], index)
        measured.update(frame["tick"] for row in trail["trail"] for frame in row["settlement_frames"])
        measured.update(event["tick"] for event in trail["prior_events"])
        if (not isinstance(ticks, list) or not ticks
                or any(type(tick) is not int or tick not in measured for tick in ticks)):
            raise ValueError("Cite engine ticks present in that inspected receipt.")
        rule = proposal["rule"]
        if rule is not None:
            action = segment["action"]
            edit, reason = requested_binding(rule, action, segment["before"], adapter.binding(action))
            if edit is None:
                raise ValueError(f"The diagnosed receipt submits {action}. The rule changes no binding there ({reason}). "
                                 "Both arms submit that same action. Propose a real binding edit or return rule null.")

    result = propose_candidate(packet, learner, record, validate, DIAGNOSE)
    if result["rule"] is None:
        write_json(output / "no_candidate.json", result)
        return
    write_json(output / "candidate.json", {"candidate_sha256": digest(result), "criteria": CRITERIA,
               "development": directory.name, "origin": "learner-current-clean-native-evidence",
               "initial_external_knowledge": [], "previously_seen_seeds": previous["seen_seeds"] if previous else []})
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("development", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--closed-own-trial", type=Path, nargs=2, metavar=("CANDIDATE", "COHORT"))
    args = parser.parse_args()
    key = os.environ.get("GAMEAGENT_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        parser.error("Set GAMEAGENT_API_KEY or DEEPSEEK_API_KEY.")
    model = os.environ.get("LEARNING_MODEL", "deepseek-v4-pro")
    prior = (closed_feedback(adapter_for("cairnfall"), *(inside(PROJECT, p) for p in args.closed_own_trial))
             if args.closed_own_trial else None)
    develop(inside(PROJECT, args.development), inside(PROJECT, args.output),
            partial(ask_model, model, key), prior)
