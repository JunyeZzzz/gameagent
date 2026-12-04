"""Evaluate a frozen rule on precommitted opportunities in unseen CAIRNFALL openings."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from itertools import groupby
import json
from pathlib import Path
import random
import secrets
import sys
import time

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT), str(PROJECT / "runtime")]
from blind_rule import live_fields, requested_binding, validate_proposal
from blind_run import totals
from coverage import collect_coverage, native_openings
from diagnose_coverage import CRITERIA
from engine import encounter
from environment import adapter_for, dispatch, inside, write_json
from freeze_blind import digest
from review_run import issue


def input_ticks(segment, binding):
    button, skills, move = binding["button"], binding["skills"], binding["move"]
    if not button and not skills and not any(move):
        return []
    ticks = []
    for frame in segment["frames"]:
        latched = frame["latched"]
        vector = (latched["move"][0], latched["move"][2])
        if any(abs(a - b) > 0.00051 for a, b in zip(move, vector)):
            continue
        if button and not latched[button] or skills and (latched["skills"] & skills) != skills:
            continue
        ticks.append(frame["tick"])
    return ticks


def scheduled_ticks(tick, binding):
    if not binding["button"] and not binding["skills"] and not any(binding["move"]):
        return []
    first = tick + binding["offset"] + 1
    return list(range(first, first + binding["hold"]))


def select_opportunities(adapter, rule, plan, rows, trailing, maximum, *,
                         observed_frames=False, spread_eligible_frames=False):
    # Eligibility and sampling use stock observations at decision time.
    actions = list(rule["actions"])
    random.Random(plan["seed"]).shuffle(actions)
    horizon = adapter.FRAMES * (1 + trailing)

    def eligible():
        for index in range(len(rows) - trailing):
            stock = rows[index]
            states = [stock["before"]]
            if observed_frames:
                # The final frame is the next receipt's opening.
                states.extend(frame["state"] for frame in stock["frames"][:-1])
            for start in states:
                tick = start["tick"]
                if observed_frames and tick + horizon > rows[-1]["after"]["tick"]:
                    return
                for action in actions:
                    changes, _ = requested_binding(rule, action, start, adapter.binding(action))
                    if changes is None:
                        continue
                    result = {"index": index, "tick": tick, "action": action, "changes": changes,
                              "features": live_fields(start),
                              "followup": plan["inputs"][index + 1:index + trailing + 1]}
                    if observed_frames:
                        result["prefix_frames"] = tick - stock["before"]["tick"]
                    yield result
                    break

    if spread_eligible_frames:
        rng = random.Random(f"{plan['seed']}:opportunity-frames")
        runs = groupby(enumerate(eligible()), key=lambda entry: entry[1]["tick"] - entry[0])
        windows = (tuple(entry[1] for entry in run) for _, run in runs)
    else:
        windows = ((opportunity,) for opportunity in eligible())
    opportunities = []
    next_tick = 0
    for window in windows:
        available = [opportunity for opportunity in window if opportunity["tick"] >= next_tick]
        if not available:
            continue
        chosen = rng.choice(available) if spread_eligible_frames else available[0]
        opportunities.append(chosen)
        if len(opportunities) == maximum:
            break
        next_tick = chosen["tick"] + horizon
    return opportunities


def replay_prefix(adapter, root, expected, partial_stock=None, prefix_frames=0):
    receipts = [issue(adapter, root, stock["action"]) for stock in expected]
    if prefix_frames:
        write_json(root / "controller-override.json",
                   {"tick": partial_stock["before"]["tick"], "action": partial_stock["action"],
                    "changes": {"frames": prefix_frames}})
        receipts.append(issue(adapter, root, partial_stock["action"]))
    return receipts


def pair_prefix_equal(left, right):
    return all(all(a[k] == b[k] for k in ("before", "after", "rng_before", "rng_after", "frames", "events"))
               for a, b in zip(left, right, strict=True))


def run_arm(adapter, root, opportunity, changes):
    action = opportunity["action"]
    if changes:
        write_json(root / "controller-override.json",
                   {"tick": opportunity["tick"], "action": action, "changes": changes})
    rows = [issue(adapter, root, action)]
    for next_action in opportunity["followup"]:
        if not dispatch(adapter, root)["ready"]:
            break
        rows.append(issue(adapter, root, next_action))
    return rows


def compare(adapter, directory, godot, plan, initial, rows, opportunity, criteria, monitor,
            *, arm_prefix="evaluation", rule=None, request_clock=False):
    identity = {"opening": plan["session"], "seed": plan["seed"], "tier": plan["tier"]}
    if opportunity is None:
        return {**identity, "status": "no_exposure"}
    work = directory / plan["session"]
    index = opportunity["index"]
    stock = rows[index]
    prefix_frames = opportunity.get("prefix_frames", 0)
    if not 0 <= prefix_frames < len(stock["frames"]):
        raise ValueError("The precommitted decision must occur before the stock receipt ends.")
    prior_frame = stock["frames"][prefix_frames - 1] if prefix_frames else None
    expected = prior_frame["state"] if prior_frame else stock["before"]
    expected_rng = prior_frame["rng_state"] if prior_frame else stock["rng_before"]
    command = adapter.binding(opportunity["action"])
    effective = {**command, **opportunity["changes"]}
    with ExitStack() as exits:
        def open_arm(label):
            return exits.enter_context(encounter(godot, directory / "game", work / label,
                                       plan["seed"], plan["tick_limit"], write_json,
                                       tier=plan["tier"], request_clock=request_clock))

        control, candidate = open_arm(f"{arm_prefix}-control"), open_arm(f"{arm_prefix}-candidate")
        for world in (control, candidate):
            captured = adapter.read(world / "initial.json")
            if any(captured[k] != initial[k] for k in ("seed", "boss", "tier", "class", "facts")):
                return {**identity, "status": "unknown", "reason": "opening_mismatch", "opportunity": opportunity}
            if request_clock and captured.get("replay_clock") != "request":
                return {**identity, "status": "unknown", "reason": "replay_clock_mismatch",
                        "opportunity": opportunity}
        time.sleep(0.35)
        with ThreadPoolExecutor(max_workers=2) as pair:
            prefixes = [pair.submit(replay_prefix, adapter, world, rows[:index], stock, prefix_frames)
                        for world in (control, candidate)]
            left_prefix, right_prefix = [job.result() for job in prefixes]
            if not pair_prefix_equal(left_prefix, right_prefix):
                return {**identity, "status": "unknown", "reason": "prefix_mismatch", "opportunity": opportunity}
            start, other = (dispatch(adapter, world)["facts"] for world in (control, candidate))
            if start != other or start["tick"] != expected["tick"] or (request_clock and start != expected):
                return {**identity, "status": "unknown", "reason": "branch_state_mismatch", "opportunity": opportunity}
            # A separate coverage run locates opportunities, and both live arms must then
            # match each other exactly. Verify that the frozen rule makes the same decision
            # in the shared live state before submitting either intervention.
            if rule is not None:
                actual, _ = requested_binding(rule, opportunity["action"], start, command)
                if actual != opportunity["changes"]:
                    return {**identity, "status": "unknown", "reason": "live_eligibility_mismatch",
                            "opportunity": opportunity}
            trials = [pair.submit(run_arm, adapter, world, opportunity, changes)
                      for world, changes in ((control, {}), (candidate, opportunity["changes"]))]
            left, right = [job.result() for job in trials]
    a, b = left[0], right[0]
    native_control = input_ticks(a, command)
    native_candidate = input_ticks(b, effective)
    expected_control = scheduled_ticks(opportunity["tick"], command)
    expected_candidate = scheduled_ticks(opportunity["tick"], effective)
    pair_state = {"same_start": a["before"] == b["before"] == start,
                  "same_rng_state": a["rng_before"] == b["rng_before"],
                  "matches_coverage_observation": start == expected,
                  "matches_coverage_rng": a["rng_before"] == expected_rng,
                  "live_features": live_fields(start),
                  "native_control_ticks": native_control, "native_candidate_ticks": native_candidate,
                  "control_receipt": a["id"], "candidate_receipt": b["id"]}
    changes_traced = native_control == expected_control and native_candidate == expected_candidate
    if request_clock and not pair_state["matches_coverage_rng"]:
        return {**identity, "status": "unknown", "reason": "native_rng_mismatch",
                "opportunity": opportunity, "pair_state": pair_state}
    if not (pair_state["same_start"] and pair_state["same_rng_state"] and changes_traced):
        return {**identity, "status": "unknown", "reason": "native_binding_unconfirmed",
                "opportunity": opportunity, "pair_state": pair_state}

    control_totals, candidate_totals = totals(left), totals(right)
    last_control, last_candidate = left[-1]["after"], right[-1]["after"]
    side_effects = {
        "increase_health_loss": candidate_totals["health_loss"] - control_totals["health_loss"],
        "increase_player_hits": candidate_totals["player_hit_events"] - control_totals["player_hit_events"],
        "decrease_player_damage": (control_totals["damage_basic"] + control_totals["damage_skill"]
                                   - candidate_totals["damage_basic"] - candidate_totals["damage_skill"]),
        "additional_death": int(last_candidate["dead"]) - int(last_control["dead"]),
        "lost_action_latch": int(bool(native_control) and not native_candidate),
    }
    violations = [name for name, delta in side_effects.items()
                  if delta > criteria["side_effects"][name] + 0.000001]
    metric = monitor["metric"]
    sign = 1 if monitor["direction"] == "increase" else -1
    effect = round(sign * (candidate_totals[metric] - control_totals[metric]), 3)
    same_horizon = last_control["tick"] == last_candidate["tick"] == (
        opportunity["tick"] + adapter.FRAMES * (1 + len(opportunity["followup"])))
    status = ("guard_regression" if violations else "unknown" if not same_horizon
              else "improved" if effect >= criteria["min_primary_improvement"]
              else "regressed" if effect < 0 else "no_change")
    return {**identity, "status": status, "opportunity": opportunity, "pair_state": pair_state,
            "same_horizon": same_horizon, "effect": effect, "metric": metric,
            "control": control_totals, "candidate": candidate_totals,
            "control_events": [event for row in left for event in row["events"]],
            "candidate_events": [event for row in right for event in row["events"]],
            "side_effects": side_effects, "violations": violations,
            "horizon": {"control": last_control["tick"], "candidate": last_candidate["tick"]}}


def run(godot, source, development, candidate, output, *, previous_cohort=None,
        observed_frames=False, request_clock=False, spread_eligible_frames=False, replication_blocks=1):
    adapter = adapter_for("cairnfall")
    manifest = adapter.read(candidate / "candidate.json")
    proposal = adapter.read(candidate / "learner-proposal.json")
    validate_proposal(proposal, set(adapter.BINDINGS), allow_binding_changes=True)
    if (digest(proposal) != manifest["candidate_sha256"] or manifest["development"] != development.name
            or manifest["initial_external_knowledge"] != [] or manifest["criteria"] != CRITERIA
            or manifest["origin"] != "learner-current-clean-native-evidence"):
        raise ValueError("The holdout requires a hashed candidate and predeclared clean criteria.")
    criteria = manifest["criteria"]
    previous = {plan["seed"] for plan, _, _ in native_openings(adapter, development)}
    previous.update(manifest.get("previously_seen_seeds", []))
    observed_frames = observed_frames or previous_cohort is not None
    if spread_eligible_frames and not observed_frames:
        raise ValueError("Sampling within eligible runs requires observed decision frames.")
    if replication_blocks < 1 or (replication_blocks > 1 and previous_cohort is None):
        raise ValueError("Use one block for an initial cohort and a fixed positive block count for replication.")
    design = {"frozen_candidate": manifest["candidate_sha256"], "criteria": criteria,
              "decision_clock": "observed_frames" if observed_frames else "stock_boundaries",
              "replay_clock": "request" if request_clock else "wall",
              "opportunity_timing": "uniform_eligible_run" if spread_eligible_frames else "first_eligible",
              "replication_blocks": replication_blocks}
    if previous_cohort is not None:
        prior = adapter.read(previous_cohort / "score.json")
        if prior["frozen_candidate"] != manifest["candidate_sha256"] or prior["criteria"] != criteria:
            raise ValueError("The frame-sampled replication requires a closed cohort of this frozen candidate.")
        prior_design = adapter.read(previous_cohort / "coverage-plan.json")["trial_design"]
        clock_fields = ("decision_clock", "replay_clock", "opportunity_timing")
        if replication_blocks > 1 and any(prior_design.get(field) != design[field] for field in clock_fields):
            raise ValueError("A multi-block replication must use the same protocol as its closed source.")
        previous.update(prior_design["excluded_seen_seeds"])
        previous.update(plan["seed"] for plan, _, _ in native_openings(adapter, previous_cohort))
        design["closed_replication_source"] = previous_cohort.name
    design["excluded_seen_seeds"] = sorted(previous)
    sampler = secrets.SystemRandom()
    seeds = []
    while len(seeds) < replication_blocks * criteria["openings_per_cohort"]:
        seed = sampler.randrange(1, 1_000_000_000)
        if seed not in previous and seed not in seeds:
            seeds.append(seed)
    tiers = [("adept", "veteran", "wayfarer")[i % 3] for i in range(len(seeds))]
    clock = time.monotonic()
    collect_coverage(godot, source, output, seeds, tiers, 1440, trial_design=design, request_clock=request_clock)
    openings = list(native_openings(adapter, output))
    planned = [select_opportunities(adapter, proposal["rule"], p, rows, criteria["followup_segments"],
                                    criteria["opportunities_per_opening"], observed_frames=observed_frames,
                                    spread_eligible_frames=spread_eligible_frames)
               for p, _, rows in openings]
    write_json(output / "evaluation-plan.json", {"frozen_candidate": manifest["candidate_sha256"],
               "openings": [{"seed": p["seed"], "opportunities": windows}
                            for (p, _, _), windows in zip(openings, planned, strict=True)]})
    # Two concurrently active engine instances in each of at most two matched pairs.
    with ThreadPoolExecutor(max_workers=2) as pool:
        def score(opening, number, opportunity):
            plan, initial, rows = opening
            try:
                history = []
                for attempt in range(1, criteria["pre_intervention_replay_attempts"] + 1):
                    prefix = f"evaluation-window-{number}-{attempt}"
                    row = compare(adapter, output, godot, plan, initial, rows, opportunity, criteria,
                                  proposal["monitoring"], rule=proposal["rule"], arm_prefix=prefix,
                                  request_clock=request_clock)
                    if row.get("reason") not in ("prefix_mismatch", "branch_state_mismatch"):
                        break
                    history.append({"attempt": attempt, "reason": row["reason"]})
                row.update(replay_checks=history, scored_arm_prefix=prefix)
            except (OSError, RuntimeError, ValueError) as error:
                row = {"seed": plan["seed"], "tier": plan["tier"], "opening": plan["session"],
                       "status": "unknown", "reason": str(error), "opportunity": opportunity}
            row["opportunity_number"] = number
            write_json(output / plan["session"] / f"paired-result-{number:02}.json", row)
            return row

        jobs = [pool.submit(score, opening, number, opportunity)
                for opening, windows in zip(openings, planned, strict=True)
                for number, opportunity in enumerate(windows or [None], 1)]
        results = [job.result() for job in jobs]
    if digest(adapter.read(candidate / "learner-proposal.json")) != manifest["candidate_sha256"]:
        raise ValueError("The candidate changed during blind scoring.")
    improved = len({row["seed"] for row in results if row["status"] == "improved"})
    failed = any(row["status"] in ("regressed", "guard_regression", "unknown") for row in results)
    score = {"status": "passed" if improved >= criteria["min_independent_improving_seeds"] and not failed
             else "not_established", "frozen_candidate": manifest["candidate_sha256"], "criteria": criteria,
             "decision_clock": design["decision_clock"], "replay_clock": design["replay_clock"],
             "opportunity_timing": design["opportunity_timing"], "replication_blocks": replication_blocks,
             "independent_improved": improved, "results": results, "wall_seconds": round(time.monotonic() - clock, 3)}
    write_json(output / "score.json", score)
    print(json.dumps({**{k: v for k, v in score.items() if k != "results"}, "openings": [
        {k: v for k, v in row.items() if k in ("seed", "tier", "status", "reason", "effect", "violations")}
        for row in results]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("development", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--game-source", type=Path, required=True)
    parser.add_argument("--frame-replication-of", type=Path)
    parser.add_argument("--replication-blocks", type=int, default=1,
                        help="Predeclare this many fresh blocks at the original size and score them together.")
    parser.add_argument("--observed-frames", action="store_true",
                        help="Predeclare every observed frame as a possible decision state.")
    parser.add_argument("--spread-eligible-frames", action="store_true",
                        help="Use one seeded draw within each run of consecutive eligible decision frames.")
    parser.add_argument("--request-clock", action="store_true",
                        help="Advance the headless engine on a fixed clock only while processing input.")
    args = parser.parse_args()
    run(args.godot.resolve(strict=True), args.game_source.resolve(strict=True),
        inside(PROJECT, args.development), inside(PROJECT, args.candidate), inside(PROJECT, args.output),
        previous_cohort=inside(PROJECT, args.frame_replication_of) if args.frame_replication_of else None,
        observed_frames=args.observed_frames, request_clock=args.request_clock,
        spread_eligible_frames=args.spread_eligible_frames, replication_blocks=args.replication_blocks)
