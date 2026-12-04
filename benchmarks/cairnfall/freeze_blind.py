"""Ask the clean learner to freeze a candidate using one verified clean case."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

PROJECT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(PROJECT), str(PROJECT / "runtime")]
from benchmarks.learning_sandbox import ask_model
from blind_rule import FIELDS, METRICS, live_fields, validate_proposal
from environment import adapter_for, inside, write_json
from learning.control_candidate import propose_candidate


def digest(proposal):
    return hashlib.sha256(json.dumps(proposal, sort_keys=True, allow_nan=False).encode()).hexdigest()


def freeze(development, output, model, key):
    adapter = adapter_for("cairnfall")
    baseline = adapter.read(development / "baseline-result.json")
    feedback = adapter.read(development / "learning/feedback.json")
    intake = adapter.read(development / "learning/selection-input.json")
    if baseline["initial_experience"] != [] or intake["initial_knowledge"] != [] or feedback["status"] != "supported":
        raise ValueError("Use this experiment's clean, measured development case.")
    if (feedback["control"]["before"] != feedback["candidate"]["before"]
            or not feedback["control"]["original_window_matches"]):
        raise ValueError("The development case did not reproduce under the stock binding.")

    # Project only the one selected clean intervention and native effects. Paths, model
    # transcripts, held-out seeds and independent comparator archives stay out of the packet.
    case = {}
    for label in ("control", "candidate"):
        arm = feedback[label]
        timeline = arm["timeline"]
        columns = {name: i for i, name in enumerate(timeline["columns"])}
        case[label] = {"before": arm["before"], "after": arm["after"], "metrics": arm["metrics"],
                       "events": timeline["events"], "hazards": timeline["hazards"], "input_and_iframes": [
                           [row[0], row[columns["latched"]], row[columns["dodge_ticks"]], row[columns["iframe_ticks"]]]
                           for row in timeline["frames"]]}
    first = feedback["control"]["before"]
    packet = {"initial_external_knowledge": [], "own_development_case": {
        "learner_proposal": feedback["proposal"], "measured": feedback["measured"], "arms": case},
        "action_bindings": {name: adapter.binding(name) for name in adapter.BINDINGS},
        "available_features": list(FIELDS), "example_live_feature_values": live_fields(first),
        "feature_notes": "Hazard fields describe the nearest unresolved observed hazard, or are absent. "
                         "hazard_ticks is resolve tick minus current tick. Offsets are relative to command "
                         "start and preserve the stock hold. Missing or out-of-bounds values use stock timing.",
        "rule_schema": {"actions": ["exact available action IDs"], "guards": [
            {"field": "available feature", "op": "lte, gte or eq", "value": "number"}],
            "offset": {"field": "available feature or null for constant", "add": "signed integer ticks"}},
        "measured_metrics": list(METRICS)}
    output.mkdir()
    proposal = propose_candidate(packet, lambda instructions, data, messages: ask_model(
        model, key, instructions, data, messages), lambda name, data: write_json(output / name, data),
        lambda value: validate_proposal(value, set(adapter.BINDINGS)))
    manifest = {"rule_sha256": digest(proposal), "model": model, "development_case": development.name,
                "initial_external_knowledge": [], "test_feedback_available_to_learner": False}
    write_json(output / "frozen.json", manifest)
    print(json.dumps({"freeze": manifest, "proposal": proposal}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("development", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    key = os.environ.get("GAMEAGENT_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        parser.error("Set GAMEAGENT_API_KEY or DEEPSEEK_API_KEY.")
    freeze(inside(PROJECT, args.development), inside(PROJECT, args.output),
           os.environ.get("LEARNING_MODEL", "deepseek-v4-pro"), key)
