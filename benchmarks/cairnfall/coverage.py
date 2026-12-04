"""Collect action coverage through the public GameAgent adapter in fresh encounters.

Commitment. Choose seed and the shuffled input schedule before collecting any outcomes.
Assumption. Stock CAIRNFALL and its engine receipts are the source of game evidence.
Trade-off. Sampled control inputs measure opportunities, not the player's overall strategy.
Reconsider. Replaying an unchanged prefix fails or sampled actions miss an applicable window.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import random
import secrets
from pathlib import Path
import sys
import time

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT), str(PROJECT / "runtime")]
from collect import prepare
from engine import encounter
from environment import adapter_for, dispatch, inside, write_json
from review_run import issue


def schedule(adapter, seed, steps):
    rng = random.Random(seed)
    actions = list(adapter.BINDINGS)
    result = []
    while len(result) < steps:
        rng.shuffle(actions)
        result.extend(actions)
    return result[:steps]


def collect_coverage(godot, source, directory, seeds, tiers, limit, *, trial_design=None, request_clock=False):
    adapter = adapter_for("cairnfall")
    prepare(godot, source, directory)
    plan = [{"session": f"opening-{i+1:02}", "seed": seed, "tier": tier, "tick_limit": limit,
             "inputs": schedule(adapter, seed, (limit + adapter.FRAMES - 1) // adapter.FRAMES)}
            for i, (seed, tier) in enumerate(zip(seeds, tiers))]
    manifest = {"lineage": "stock-game-new-coverage", "initial_external_knowledge": [], "openings": plan}
    if trial_design is not None:
        manifest["trial_design"] = trial_design
    write_json(directory / "coverage-plan.json", manifest)
    return collect_plan(godot, directory, adapter, plan, request_clock=request_clock)


def collect_plan(godot, directory, adapter, plan, *, request_clock=False):
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(collect_opening, godot, directory, adapter, item, request_clock=request_clock)
                for item in plan]
        results = [job.result() for job in jobs]
    write_json(directory / "coverage-results.json", results)
    return results


def collect_opening(godot, directory, adapter, plan, *, request_clock=False):
    root = directory / plan["session"]
    with encounter(godot, directory / "game", root, plan["seed"], plan["tick_limit"], write_json,
                   tier=plan["tier"], request_clock=request_clock) as world:
        initial = adapter.read(world / "initial.json")
        if (initial["seed"] != plan["seed"] or initial["tier"] != plan["tier"]
                or initial["facts"]["tick"] != 0
                or (request_clock and initial.get("replay_clock") != "request")
                or not Path(initial["user_dir"]).name.startswith("CAIRNFALL-lab-native-")):
            raise RuntimeError("Coverage must start in a fresh isolated encounter.")
        time.sleep(0.35)
        ids = []
        for action in plan["inputs"]:
            if not dispatch(adapter, world)["ready"]:
                break
            ids.append(issue(adapter, world, action)["id"])
        result = {"session": plan["session"], "seed": plan["seed"], "tier": plan["tier"],
                  "receipts": ids, "final": dispatch(adapter, world)["facts"]}
        write_json(world / "coverage-result.json", result)
        return result


def native_openings(adapter, directory):
    manifest = adapter.read(directory / "coverage-plan.json")
    if manifest["lineage"] != "stock-game-new-coverage" or manifest["initial_external_knowledge"] != []:
        raise ValueError("Use the current clean experiment's coverage data.")
    for planned, result in zip(manifest["openings"], adapter.read(directory / "coverage-results.json"), strict=True):
        world = directory / planned["session"]
        items = [adapter.read(path) for path in sorted((world / "native").glob("*.json"))]
        initial = adapter.read(world / "initial.json")
        if (result["session"] != planned["session"] or result["seed"] != planned["seed"]
                or [item["id"] for item in items] != result["receipts"]
                or any(item["session"] != initial["session"] for item in items)
                or [item["action"] for item in items] != planned["inputs"][:len(items)]):
            raise ValueError("The native data does not match this opening's predeclared coverage plan.")
        yield planned, initial, items


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--game-source", type=Path, required=True)
    args = parser.parse_args()
    tiers = ("adept", "veteran", "wayfarer")
    results = collect_coverage(args.godot.resolve(strict=True), args.game_source.resolve(strict=True),
                              inside(PROJECT, args.directory), secrets.SystemRandom().sample(
                                  range(1, 1_000_000_000), len(tiers)), tiers, 1440)
    print([(row["session"], row["tier"], len(row["receipts"]), row["final"]["tick"]) for row in results])
