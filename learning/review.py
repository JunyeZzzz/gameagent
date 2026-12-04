"""Experiment selection and feedback, independent of the game and model provider."""

import json
import time

from .evidence import check_comparison, validated_proposal


INSTRUCTIONS = """You are the learning layer reviewing a new GameAgent episode. Use the observations and
linked receipts as evidence. Infer what to check and decide how to check it yourself.
Return a JSON object with finding {action, completed_receipts} and decision.
In completed_receipts, cite the native string IDs found at commands[].receipt.id.
Use an empty array if no receipt confirms the action was completed.
If a controlled check can resolve an uncertainty, set decision to "compare" and add
experiment {question, observation_event, control_action, candidate_action, fact, prediction}.
Choose a forkable observation, an action ID from its menu in each arm (or null for an observation-only
control), a top-level observed fact, and its distinct expected values in prediction {control, candidate}.
Use exact IDs. A completed receipt establishes execution, not what would have happened in the control.
If no justified comparison can be run, set decision to "keep" and give a reason.
"""

RECALL_INSTRUCTIONS = """A catalog of your own previously measured checks is available. If useful, first return
a JSON object with a single lookup field containing the case ID. You will get its measured evidence
and can then propose a check for this episode. Otherwise submit the proposal directly.
"""


def measured_experience(result):
    if result["status"] not in ("supported", "refuted"):
        raise ValueError("Experience retrieval needs a measured result.")
    return {"experiment": result["experiment"], "status": result["status"], "measured": result["measured"]}


def review_episode(evidence, forkable, propose, run_arm, record, experience=None):
    """Get a learner decision, run its selected arms, and return measured feedback.

    The caller supplies new-episode evidence, a model client, a way to fork and execute
    a selected observation, and an artifact sink. Optional cases must come from this learner's
    own measured trials in the active series.
    """
    packet = {"initial_knowledge": [], "forkable_observations": forkable, "evidence": evidence}
    instructions = INSTRUCTIONS
    if experience:
        packet["experience_catalog"] = [{"id": identifier, "fact": case["experiment"]["fact"]}
                                        for identifier, case in experience.items()]
        instructions = RECALL_INSTRUCTIONS + "\n" + INSTRUCTIONS
    record("input.json", packet)
    messages = []
    started = time.monotonic()
    raw = propose(instructions, packet, messages)
    recalled = None
    try:
        lookup = json.loads(raw)
    except ValueError:
        lookup = None
    if experience and isinstance(lookup, dict) and set(lookup) == {"lookup"}:
        identifier = lookup["lookup"]
        prior = experience.get(identifier) if isinstance(identifier, str) else None
        if prior:
            recalled = identifier
        response = {"id": identifier, "case": prior} if prior else {"error": "Case not found."}
        record("lookup.json", response)
        messages.extend([{"role": "assistant", "content": raw},
                         {"role": "user", "content": json.dumps(response) + " Submit your proposal now."}])
        instructions = INSTRUCTIONS
        raw = propose(instructions, packet, messages)
    for attempt in range(1, 3):
        record(f"response-{attempt}.json", {"content": raw})
        try:
            proposal = validated_proposal(evidence, json.loads(raw), forkable)
        except ValueError as error:
            if attempt == 2:
                raise
            messages.extend([{"role": "assistant", "content": raw},
                             {"role": "user", "content": f"{error} Return the complete corrected proposal as a JSON object."}])
            raw = propose(instructions, packet, messages)
        else:
            break
    elapsed = round(time.monotonic() - started, 3)
    record("proposal.json", proposal)
    result = {"proposal_attempts": attempt, "proposal_seconds": elapsed, "status": "kept",
              "finding": proposal["finding"]}
    if recalled is not None:
        result["recalled_experience"] = recalled
    if proposal["decision"] == "keep":
        return {**result, "reason": proposal["reason"]}

    started = time.monotonic()
    test = proposal["experiment"]
    event = test["observation_event"]
    selected = next(item["view"] for item in evidence["observations"] if item["event"] == event)
    control = run_arm(event, "control", test["control_action"])
    candidate = run_arm(event, "candidate", test["candidate_action"])
    return {**result, **check_comparison(test, selected, control, candidate), "experiment": test,
            "comparison_seconds": round(time.monotonic() - started, 3)}
