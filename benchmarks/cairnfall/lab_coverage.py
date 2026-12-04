"""Learner-directed native experiments before a candidate can enter blind scoring.

Commitment. Only the learner chooses current receipts, interventions and a general rule.
Assumption. Matching native prefixes establish a comparable independent control pair.
Trade-off. Development trials use bounded native continuations rather than full encounters.
Reconsider. The engine cannot reproduce the prefix or the selected effect is outside the horizon.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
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
from coverage_trials import compare, input_ticks
from diagnose_coverage import CRITERIA, closed_feedback, followthrough
from environment import adapter_for, inside, write_json
from freeze_blind import digest
from review_run import values


LAB = """You are the clean learning layer investigating CAIRNFALL control execution. The catalog consists
only of verified current-stock native receipts. You must pick the problem, diagnosis and binding edits.
A sample includes what the engine latched, what the action actually did, and what finally settled.
Do not infer failure from an absent outcome when the outcome was never due. Prioritize cases with
an adverse outcome that the chosen action would plausibly affect. The catalogue starts with observed
effects for easier review. You choose the actual incidence and can inspect any ID. Use inspect before
probing. Name one falsifiable hypothesis per probe and predict a metric relevant to the stock intent.
If a measured edit did not help, do not reuse it on a different receipt without a new reason based
on the engine data. You can request distinct variants together for a well-supported diagnosis.
The action for each comparison is fixed to the stock intent in the chosen receipt. Do not replace it.
Available actions:
{"command":"inspect", "receipts":["<catalog receipt>"]} gives decision-time features plus raw native evidence.
{"command":"inspect_closed", "receipts":["<closed-case ref>"]} gives the paired engine timelines from
your already closed evaluation. References from closed cases can inform your diagnosis, but they are
not development receipts and cannot be probed or used as the source for freezing.
{"command":"probe", "tests":[{"receipt":"<inspected receipt>", "changes":{"offset":number,"hold":number,"move":[x,z]},
  "metric":"one measured metric", "direction":"increase or decrease", "hypothesis":"your prediction and basis"}]} runs 1-4 variants in native
Godot. Include only changed keys. Use integer offsets and hold ticks, offset plus hold at most 36.
Movement vector norm at most one. A probe is development evidence only.
{"command":"freeze","probe":"<returned probe>","candidate":{"diagnosis":{"receipt_id":"<source receipt>","evidence_ticks":[...],
  "stage":"input or action_start or target_effect or settlement","explanation":"..."}, "rule":{...},
  "rationale":"...", "monitoring":{"metric":"...","direction":"...","inspect":"...","revise_if":"..."}}}
freezes a general live rule after a measured favorable native probe. It must reproduce that same
binding on the source receipt and the probe's metric and direction. Use the declared rule fields.
You cannot use receipt IDs, future frames, test-sample selection or absolute encounter timestamps as
live features. The probe results tell you if the controls worked; unknown is not evidence of benefit.
If independently verified earlier development probes are supplied, you may freeze from one of those
without spending another probe. Regard already closed blind outcomes as feedback, not development probes.
{"command":"stop","reason":"..."} is appropriate when there is no evidence-backed native improvement.
Return exactly one JSON object per message. There are up to 8 probes and 12 messages. Study measured
difference and possible side effects before freezing. No past or held-out evidence is available
unless explicitly present as already closed clean feedback. Blind scoring is separate."""


def catalog_entry(adapter, key, segments, index):
    segment = segments[index]
    before = segment["before"]
    action = segment["action"]
    result = measure(segment)
    lookup = values(segment)
    trajectory = followthrough(segment, segments, index)
    return [key, before["tick"], action, len(input_ticks(segment, adapter.binding(action))),
            *(live_fields(before)[k] for k in ("hazard_ticks", "hazard_danger", "hazard_contains_player",
                "boss_distance_xz", "stamina", "signature_value")),
            result["health_loss"], result["damage_basic"], result["damage_skill"], lookup["dodge_starts"],
            lookup.get(f"{action}_starts"), [event["kind"] for event in segment["events"]],
            [event["kind"] for row in trajectory["trail"][1:] for event in row["events"]],
            trajectory["unobserved_hazard_ticks"]]


def inspect_receipt(adapter, key, segments, index):
    segment = segments[index]
    start = segment["before"]
    timeline = []
    prior = None
    event_ticks = {event["tick"] for event in segment["events"]}
    event_ticks.update(hazard["resolve_tick"] for hazard in start["hazards"])
    for frame in segment["frames"]:
        state = frame["state"]
        snapshot = [frame["latched"], frame["action_seq"], frame["animation"], state["player_hp"], state["boss_hp"],
                    bool(state["dodge_ticks"]), bool(state["iframe_ticks"])]
        if snapshot != prior or frame["tick"] % 6 == 0 or frame["tick"] in event_ticks:
            timeline.append([frame["tick"], *snapshot, state["player_pos"], state["stamina"],
                             state["skill_cooldowns"], state["signature_value"],
                             state["dodge_ticks"], state["iframe_ticks"]])
        prior = snapshot
    return {"receipt": key, "intent": segment["action"], "actual_receipt_id": segment["id"],
            "decision_features": live_fields(start), "stock_binding": adapter.binding(segment["action"]),
            "before": start, "after": segment["after"], "events": segment["events"],
            "frame_columns": ["tick","latched","action_seq","animation","hp","boss_hp","dodge_active",
                              "iframe_active","position","stamina","skill_cooldowns","signature",
                              "dodge_ticks","iframe_ticks"],
            "frames": timeline, "followthrough": followthrough(segment, segments, index)}


def prepare_probe(adapter, test, inspected, cases):
    if not isinstance(test, dict) or set(test) != {"receipt", "changes", "metric", "direction", "hypothesis"}:
        raise ValueError("Each test needs receipt, changes, metric, direction, and hypothesis.")
    if not isinstance(test["hypothesis"], str) or not test["hypothesis"].strip():
        raise ValueError("State the concrete native evidence and predicted effect of this edit.")
    key, edits = test["receipt"], test["changes"]
    if not isinstance(key, str) or key not in inspected:
        raise ValueError("Probe an inspected receipt.")
    if (not isinstance(edits, dict) or not edits or not edits.keys() <= {"offset","hold","move"}
            or test["metric"] not in METRICS or test["direction"] not in ("increase","decrease")):
        raise ValueError("Use at least one supported binding change and a supported metric and direction.")
    plan, _, rows, index = cases[key]
    if index + CRITERIA["followup_segments"] >= len(rows):
        raise ValueError("This receipt lacks the predeclared follow-up horizon.")
    row = rows[index]
    rule = {"actions": [row["action"]], "guards": [], "offset": {
        "field": None, "add": edits.get("offset", 0)},
        "changes": {k: v for k, v in edits.items() if k != "offset"}}
    monitor = {"metric": test["metric"], "direction": test["direction"], "inspect": "native", "revise_if": "native"}
    validate_proposal({"rule": rule, "rationale": "development", "monitoring": monitor},
                      set(adapter.BINDINGS), allow_binding_changes=True)
    changed, reason = requested_binding(rule, row["action"], row["before"], adapter.binding(row["action"]))
    if changed is None:
        raise ValueError(f"The proposed native edit cannot execute on {key} ({reason}).")
    return rule, monitor, {"index": index,"tick":row["before"]["tick"], "action":row["action"], "changes":changed,
                           "features": live_fields(row["before"]),
                           "followup": plan["inputs"][index + 1:index + 1 + CRITERIA["followup_segments"]],
                           "learner_hypothesis": test["hypothesis"]}


def probe_summary(adapter, development, plan, prefix, result):
    if "pair_state" not in result or "control" not in result:
        return result
    tick = int(result["opportunity"]["tick"])
    for arm in ("control", "candidate"):
        base = development / plan["session"] / f"{prefix}-{arm}/native"
        row = adapter.read(base / f"{tick:06}.json")
        if row["id"] != result["pair_state"][f"{arm}_receipt"]:
            raise ValueError("The raw probe trace does not match the recorded arm receipt.")
        moments = {event["tick"] for event in row["events"]}
        moments.update(hazard["resolve_tick"] for hazard in row["before"]["hazards"])
        moments.update(result["pair_state"][f"native_{arm}_ticks"][:1])
        interesting = {frame_tick + delta for frame_tick in moments for delta in (-1, 0, 1)}
        result[f"{arm}_first_action"] = {
            "before": {key: row["before"][key] for key in ("hazards", "stamina", "player_pos", "player_hp")},
            "after": {key: row["after"][key] for key in ("hazards", "stamina", "player_pos", "player_hp")},
            "events": row["events"], "measured": values(row),
            "settlement_frames": [{"tick": frame["tick"], "latched": frame["latched"],
                **{key: frame["state"][key] for key in ("dodge_ticks", "iframe_ticks", "player_hp", "player_pos")}}
                for frame in row["frames"] if frame["tick"] in interesting],
        }
    return result


def execute_probe(godot, adapter, development, key, case, spec, identifier, directory):
    plan, initial, rows, _ = case
    rule, monitor, opportunity = spec
    for attempt in range(1, CRITERIA["pre_intervention_replay_attempts"] + 1):
        prefix = f"{directory.name}-{identifier}-{attempt}"
        try:
            result = compare(adapter, development, godot, plan, initial, rows, opportunity, CRITERIA, monitor,
                             arm_prefix=prefix, rule=rule)
        except (OSError, RuntimeError, ValueError) as error:
            result = {"status": "unknown", "reason": str(error)}
        if result.get("reason") not in ("prefix_mismatch", "branch_state_mismatch"):
            break
    record = {"probe": identifier, "receipt": key, "monitoring": monitor, "actual_trial": probe_summary(
        adapter, development, plan, prefix, result)}
    write_json(directory / f"{identifier}.json", record)
    return record


def freeze(adapter, cases, response, probes, development, directory, prior):
    identifier = response.get("probe")
    if not isinstance(identifier, str) or identifier not in probes:
        raise ValueError("Freeze from an actual measured probe ID.")
    item = probes[identifier]
    outcome = item["actual_trial"]
    if outcome["status"] != "improved" or not outcome["pair_state"]["matches_coverage_observation"]:
        raise ValueError("Freeze requires an improved native development probe at the original recorded state.")
    proposal = response.get("candidate")
    validate_proposal(proposal, set(adapter.BINDINGS), allow_binding_changes=True)
    diagnosis = proposal.get("diagnosis")
    key = item["receipt"]
    if (not isinstance(diagnosis, dict) or diagnosis.get("receipt_id") != key
            or diagnosis.get("stage") not in ("input","action_start","target_effect","settlement")
            or not isinstance(diagnosis.get("explanation"), str) or not diagnosis["explanation"].strip()):
        raise ValueError("Cite the native failure stage and diagnosis for the source probe receipt.")
    _, _, rows, index = cases[key]
    segment = rows[index]
    observed = {segment["before"]["tick"], *(frame["tick"] for frame in segment["frames"])}
    trail = followthrough(segment, rows, index)
    observed.update(e["tick"] for e in trail["prior_events"])
    observed.update(f["tick"] for window in trail["trail"] for f in window["settlement_frames"])
    ticks = diagnosis.get("evidence_ticks")
    if not isinstance(ticks,list) or not ticks or any(type(t) is not int or t not in observed for t in ticks):
        raise ValueError("Diagnosis must cite measured ticks in the original native evidence.")
    if proposal["rule"] is None:
        raise ValueError("Use the stop command to decline a rule.")
    action = segment["action"]
    edit, reason = requested_binding(proposal["rule"], action, segment["before"], adapter.binding(action))
    if edit != outcome["opportunity"]["changes"]:
        raise ValueError(f"The rule must reproduce the measured binding on its own source receipt ({reason}).")
    if any(proposal["monitoring"][field] != item["monitoring"][field] for field in ("metric","direction")):
        raise ValueError("Freeze with the measured probe's metric and expected direction.")
    diagnosis["receipt_id"] = segment["id"]
    write_json(directory / "learner-proposal.json", proposal)
    write_json(directory / "candidate.json", {"candidate_sha256": digest(proposal), "criteria": CRITERIA,
        "development": development.name, "origin": "learner-current-clean-native-evidence",
        "initial_external_knowledge": [], "development_probe": identifier,
        "previously_seen_seeds": prior["seen_seeds"] if prior else []})
    return proposal


def verified_probes(adapter, development, source_lab, cases, prior):
    manifest = adapter.read(source_lab / "candidate.json")
    if (prior is None or prior["previous_candidate_sha256"] != manifest["candidate_sha256"]
            or manifest["development"] != development.name or manifest["initial_external_knowledge"] != []):
        raise ValueError("Reuse requires the completed cohort belonging to these own development trials.")
    earlier = adapter.read(source_lab / "learner-input.json")
    old_catalogue = {row[0]: tuple(row[:3]) for row in earlier["catalog"]}
    probes = {}
    for path in sorted(source_lab.glob("p*.json")):
        item = adapter.read(path)
        outcome = item["actual_trial"]
        if outcome["status"] != "improved" or not outcome["pair_state"]["matches_coverage_observation"]:
            continue
        origin = item.get("source_lab", source_lab.name)
        if not isinstance(origin, str) or origin in ("", ".", "..") or Path(origin).name != origin:
            raise ValueError("The native proof must refer to a sibling development lab.")
        if origin != source_lab.name:
            original_lab = source_lab.parent / origin
            original = adapter.read(original_lab / path.name)
            original_manifest = adapter.read(original_lab / "candidate.json")
            if (original != {k: v for k, v in item.items() if k != "source_lab"}
                    or original_manifest["development"] != development.name
                    or original_manifest["initial_external_knowledge"] != []):
                raise ValueError("The reused probe does not match its original clean record.")
        key = item["receipt"]
        plan, _, rows, index = cases[key]
        base = rows[index]
        if old_catalogue[key] != (key, base["before"]["tick"], base["action"]):
            raise ValueError("The previous probe receipt does not refer to this stock catalogue.")
        tick = int(base["before"]["tick"])
        for arm in ("control", "candidate"):
            match = [adapter.read(native) for native in
                     (development / plan["session"]).glob(f"{origin}-{item['probe']}-*-{arm}/native/{tick:06}.json")]
            if not any(x["id"] == outcome["pair_state"][f"{arm}_receipt"] and x["before"] == base["before"] for x in match):
                raise ValueError("The previous development probe has no matching raw native receipt.")
        probes[item["probe"]] = {**item, "source_lab": origin}
    return probes


def run(godot, development, directory, propose, prior=None, source_lab=None):
    adapter = adapter_for("cairnfall")
    cases, catalog = {}, []
    for plan, initial, rows in native_openings(adapter, development):
        for index in range(len(rows)):
            key = f"r{len(cases)+1}"
            cases[key] = plan, initial, rows, index
            catalog.append(catalog_entry(adapter, key, rows, index))
    columns = [
        "receipt","tick","intent","latched_ticks","hazard_ticks","hazard_danger","hazard_contains_player",
        "boss_distance_xz","stamina","signature","hp_loss","basic_damage","skill_damage","dodge_starts",
        "matching_skill_starts","events","later_events","unobserved_resolutions"]
    indices = {field: columns.index(field) for field in ("hp_loss", "events", "later_events", "latched_ticks")}
    catalog.sort(key=lambda row: (row[indices["hp_loss"]] == 0,
                 "player_hurt" not in row[indices["events"]] + row[indices["later_events"]],
                 not row[indices["latched_ticks"]]))
    packet = {"initial_external_knowledge": [], "columns": columns,
        "catalog":catalog,"metric_options":list(METRICS),"available_features":list(FIELDS),
        "rule_schema":{"actions":["original action IDs"], "guards":[{"field":"live feature","op":"eq/lte/gte",
          "value":"number"}], "offset":{"field":"live feature or null","add":"signed integer"},
          "changes":{"hold":"optional ticks","move":"optional 2D world vector"}}, "criteria":CRITERIA}
    closed_cases = {}
    if prior:
        summary = []
        for number, row in enumerate(prior["closed_scores"], 1):
            state = row.get("opportunity") or {}
            case = {"cohort": row["cohort"], "status": row["status"], "action": state.get("action"),
                    "features": state.get("features"), "effect": row.get("effect"),
                    "control": row.get("control"), "candidate": row.get("candidate"),
                    "violations": row.get("violations"), "reason": row.get("reason")}
            if all(f"{arm}_native_window" in row for arm in ("control", "candidate")):
                identifier = f"c{number}"
                case["ref"] = identifier
                closed_cases[identifier] = {**case, "decision_tick": state["tick"],
                    "binding_changes": state["changes"],
                    **{f"{arm}_native_window": row[f"{arm}_native_window"] for arm in ("control", "candidate")}}
            summary.append(case)
        packet["previous_closed_clean_trial"] = {"rule": prior["previous_candidate"]["rule"], "summary": summary}
    probes = verified_probes(adapter, development, source_lab, cases, prior) if source_lab else {}
    if probes:
        packet["verified_development_probes"] = list(probes.values())
    directory.mkdir()
    write_json(directory / "learner-input.json", packet)
    for name, record in probes.items():
        write_json(directory / f"{name}.json", record)
    messages = []
    inspected = {item["receipt"] for item in probes.values()}
    for index in range(1, 13):
        raw = propose(LAB, packet, messages)
        write_json(directory / f"step-{index:02}-response.json", {"raw":raw})
        try:
            response = json.loads(raw)
            if not isinstance(response, dict):
                raise ValueError("Return exactly one command object.")
            command = response.get("command")
            if command == "inspect":
                keys = response.get("receipts")
                if (not isinstance(keys,list) or not 1 <= len(keys) <= 4
                        or any(not isinstance(k,str) or k not in cases for k in keys)):
                    raise ValueError("Inspect 1-4 actual receipt IDs.")
                inspected.update(keys)
                evidence = [inspect_receipt(adapter, key, cases[key][2], cases[key][3]) for key in keys]
                feedback = {"inspected":evidence}
            elif command == "inspect_closed":
                keys = response.get("receipts")
                if (not isinstance(keys, list) or not 1 <= len(keys) <= 2
                        or any(not isinstance(key, str) or key not in closed_cases for key in keys)):
                    raise ValueError("Inspect 1-2 confirmed closed case references.")
                feedback = {"inspected_closed": [closed_cases[key] for key in keys]}
            elif command == "probe":
                requests = response.get("tests")
                if not isinstance(requests,list) or not 1 <= len(requests) <= min(4,8-len(probes)):
                    raise ValueError("Run 1-4 probes at a time, with at most eight overall.")
                specs = [prepare_probe(adapter,test,inspected,cases) for test in requests]
                last_probe = max((int(name[1:]) for name in probes), default=0)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    jobs = [pool.submit(execute_probe,godot,adapter,development,test["receipt"],
                          cases[test["receipt"]], spec,f"p{last_probe+n}",directory)
                            for n,(test,spec) in enumerate(zip(requests,specs),1)]
                    trials = [job.result() for job in jobs]
                probes.update({trial["probe"]:trial for trial in trials})
                feedback = {"probes":trials}
            elif command == "freeze":
                finished = freeze(adapter,cases,response,probes,development,directory,prior)
                print(json.dumps(finished,ensure_ascii=False),flush=True)
                return
            elif command == "stop":
                write_json(directory / "no_candidate.json", response)
                return
            else:
                raise ValueError("Available commands are inspect, inspect_closed, probe, freeze and stop.")
        except ValueError as error:
            feedback = {"validation_error":str(error)}
        write_json(directory / f"step-{index:02}-feedback.json",feedback)
        messages.extend([{"role":"assistant","content":raw},
                         {"role":"user","content":json.dumps(feedback,ensure_ascii=False)}])
    write_json(directory / "no_candidate.json",{"reason":"Learner reached its bounded development limit.",
               "probes":{k:v["actual_trial"]["status"] for k,v in probes.items()}})


def load_closed_trials(adapter, pairs):
    trials = [closed_feedback(adapter, candidate, cohort, full_native=True) for candidate, cohort in pairs]
    if not trials:
        return None
    first = trials[0]
    if any(row["previous_candidate_sha256"] != first["previous_candidate_sha256"] for row in trials):
        raise ValueError("A combined learner review requires closed cohorts of the same frozen rule.")
    return {**first, "closed_scores": [row for trial in trials for row in trial["closed_scores"]],
            "seen_seeds": sorted({seed for trial in trials for seed in trial["seen_seeds"]})}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("development", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--closed-own-trial", type=Path, nargs=2, action="append", default=[])
    parser.add_argument("--reuse-verified-probes", type=Path)
    args = parser.parse_args()
    key = os.environ.get("GAMEAGENT_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        parser.error("Set GAMEAGENT_API_KEY or DEEPSEEK_API_KEY.")
    prior = load_closed_trials(adapter_for("cairnfall"),
                               [tuple(inside(PROJECT, p) for p in pair) for pair in args.closed_own_trial])
    source_lab = inside(PROJECT, args.reuse_verified_probes) if args.reuse_verified_probes else None
    run(args.godot.resolve(strict=True),inside(PROJECT,args.development),inside(PROJECT,args.candidate),
        partial(ask_model, os.environ.get("LEARNING_MODEL","deepseek-v4-pro"),key),prior,source_lab)
