"""Protocol for freezing a learned controller rule before a blind evaluation."""

import json


INSTRUCTIONS = """Derive a candidate controller rule from this learner's own measured development case.
Use the available live controller fields and actions. You choose the rule, its scope and the expected
effect. Do not assume the original case's timestamp or its intervention transfers to later games.
In unseen games, the runner will record what the controller submits, what the engine latches, and
what actually settles. Missing receipts or unreproducible starts do not establish a gameplay effect.
You may revise from those records only after blind scoring. Reserve separate unseen games for a
revised rule. Return a JSON object with rule, rationale, and monitoring. Set rule to null if a
defensible candidate cannot be expressed. For a rule use the exact schema in the packet.
For monitoring use {metric, direction, inspect, revise_if}, where metric and direction are the
primary measured outcome and how it should change, and inspect and revise_if are concise strings.
A run where the rule never changes a binding is unexposed. Make the monitoring plan useful even
when input succeeds and the intended effect fails, and account for adverse effects.
"""


def propose_candidate(packet, propose, record, validate, instructions=INSTRUCTIONS):
    record("learner-input.json", packet)
    messages = []
    for attempt in range(1, 3):
        raw = propose(instructions, packet, messages)
        try:
            result = json.loads(raw)
            validate(result)
        except ValueError as error:
            record(f"rejected-proposal-{attempt}.json", {"response": raw, "validation": str(error)})
            messages.extend([{"role": "assistant", "content": raw},
                             {"role": "user", "content": f"{error} Return the complete corrected JSON object."}])
        else:
            record("learner-proposal.json", result)
            return result
    record("invalid-proposal.json", {"response": raw, "validation": messages[-1]["content"]})
    raise ValueError(messages[-1]["content"])


def review_outcome(packet, propose):
    prompt = """The blind cohort is closed. Review your frozen rule and its measured results. Separate
rule exposure, native input, engine settlement, and adverse effects. Cases with an unknown result or
no exposure do not measure benefit. Restrict the conclusion to the measured horizons. Return JSON
{decision, reason, monitoring, next_change}, with decision one of keep_for_test, revise, collect,
discard. Give a specific trigger for revising in monitoring. Put a proposed revision or additional
evidence to collect in next_change. A revision can only be tested on a new unseen cohort.
Check the exposure funnel before proposing a parameter change. An unmatched action and a rejected
guard have different denominators. Do not attribute a failure to a stage with zero rejections.
State what the measured native timelines show and label mechanisms needing another test as hypotheses.
If a previous review is present, check its claims against those facts before deciding."""
    result = json.loads(propose(prompt, packet, []))
    if (not isinstance(result, dict) or result.get("decision") not in ("keep_for_test", "revise", "collect", "discard")
            or any(not isinstance(result.get(name), str) or not result[name].strip()
                   for name in ("reason", "monitoring", "next_change"))):
        raise ValueError("The review must provide a decision, its evidence and a concrete next check.")
    return result
