"""Review GameAgent's public trace and check a learner's paired proposal.

Commitment: an action claim needs a matching recorded completion.
Assumption: the adapter owns observations and execution receipts.
Trade-off: incomplete evidence remains unknown and carries no positive result.
Reconsider: an adapter cannot preserve all state relevant to a paired start.
"""

import json
import sqlite3
from contextlib import closing


def read_trace(trace):
    """Use observations and action-tool events only, never model prompts."""
    observations = {}
    pending = {}
    commands = []
    with closing(sqlite3.connect(trace.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        events = db.execute(
            "SELECT seq, run_id, phase, summary, detail FROM events "
            "WHERE phase IN ('prefetch_end', 'tool_start', 'tool_end', 'round_end') ORDER BY seq"
        )
        for seq, run_id, phase, raw_summary, raw_detail in events:
            summary, detail = json.loads(raw_summary), json.loads(raw_detail) or {}
            if phase == "prefetch_end":
                observations[run_id] = {"event": seq, "view": detail["observation"]}
                continue
            if phase == "round_end" and run_id in observations:
                observations[run_id]["ended"] = True
                continue
            if summary.get("tool") != "game_schedule" or not summary.get("call_id"):
                continue
            key = (run_id, summary["call_id"])
            if phase == "tool_start":
                basis = observations.get(run_id, {})
                arguments = detail.get("arguments", {})
                pending[key] = {"submission_event": seq, "observation_event": basis.get("event"),
                                "selection": {key: arguments[key] for key in ("action", "choice") if key in arguments}}
            elif phase == "tool_end" and key in pending:
                request = pending.pop(key)
                receipt = {name: value for name, value in detail.items() if name != "task"}
                commands.append({**request, "receipt_event": seq, "receipt": receipt})
    return {"observations": list(observations.values()), "commands": commands,
            "unconfirmed_submissions": list(pending.values())}


def validated_proposal(evidence, proposal, forkable):
    """Accept only observed claims and executable, predeclared comparisons."""
    if not isinstance(proposal, dict):
        raise ValueError("Return a JSON object.")
    finding = proposal.get("finding")
    if not isinstance(finding, dict) or not isinstance(finding.get("action"), str):
        raise ValueError("Describe one action and cite its completed receipt events.")
    cited = finding.get("completed_receipts")
    if not isinstance(cited, list) or any(not isinstance(identifier, str) or not identifier for identifier in cited):
        raise ValueError("Cite native string IDs from commands[].receipt.id or return an empty array.")
    observed_actions = {option["id"] for item in evidence["observations"] for option in item["view"].get("actions", [])}
    observed_actions.update(cmd["receipt"].get("action") for cmd in evidence["commands"])
    if finding["action"] not in observed_actions:
        raise ValueError("Select an action observed in this episode.")
    completed = {cmd["receipt"]["id"] for cmd in evidence["commands"]
                 if cmd["receipt"].get("status") == "completed"
                 and cmd["receipt"].get("action") == finding["action"]
                 and cmd["receipt"].get("id") and cmd["observation_event"] is not None}
    if len(set(cited)) != len(cited) or not set(cited) <= completed:
        raise ValueError("A cited receipt does not confirm completion of the stated action.")
    if completed and not cited:
        raise ValueError("Cite a recorded completion for the stated action.")

    if proposal.get("decision") == "keep":
        if not isinstance(proposal.get("reason"), str) or not proposal["reason"].strip():
            raise ValueError("State why you chose to keep the current behavior.")
        return proposal
    if proposal.get("decision") != "compare":
        raise ValueError("Choose either compare or keep.")
    test = proposal.get("experiment")
    if not isinstance(test, dict) or not isinstance(test.get("question"), str) or not test["question"].strip():
        raise ValueError("Describe the proposed experiment.")
    event = test.get("observation_event")
    if type(event) is not int or event not in forkable:
        raise ValueError("Select an observation event the adapter can reproduce.")
    observation = next(item["view"] for item in evidence["observations"] if item["event"] == event)
    actions = {option["id"] for option in observation["actions"]}
    control, candidate = test.get("control_action"), test.get("candidate_action")
    if ("control_action" not in test or not isinstance(candidate, str) or candidate not in actions or candidate == control
            or (control is not None and (not isinstance(control, str) or control not in actions))):
        raise ValueError("Select two different arms using available action IDs or a null control.")
    fact = test.get("fact")
    if not isinstance(fact, str) or fact not in observation["facts"]:
        raise ValueError("Choose a top-level observed fact to measure.")
    prediction = test.get("prediction")
    if (not isinstance(prediction, dict) or set(prediction) != {"control", "candidate"}
            or equal_values(prediction["control"], prediction["candidate"])):
        raise ValueError("Predeclare different expected values for the selected fact in both arms.")
    return proposal


def equal_values(first, second):
    return json.dumps(first, sort_keys=True, allow_nan=False) == json.dumps(second, sort_keys=True, allow_nan=False)


def public_start(view):
    return {field: view.get(field) for field in ("goal", "facts", "actions")}


def check_comparison(test, selected, control, candidate):
    arms = {"control": control, "candidate": candidate}
    expected_start = public_start(selected)
    comparable = (bool(control.get("initial_state_sha256"))
                  and control["initial_state_sha256"] == candidate.get("initial_state_sha256")
                  and all(equal_values(public_start(arm["before"]), expected_start) for arm in arms.values()))
    result = {"arms": arms, "same_start": comparable}
    if not comparable:
        return {**result, "status": "unknown", "reason": "initial_state_mismatch"}
    values = {}
    for label, arm in arms.items():
        action = test[f"{label}_action"]
        receipt = arm.get("receipt") or {}
        command = arm.get("command") or {}
        if not arm["before"].get("session") or arm["after"].get("session") != arm["before"]["session"]:
            return {**result, "status": "unknown", "reason": f"{label}_session_changed"}
        if action is not None:
            observed_receipt = arm["after"].get("last_result") or {}
            if (command.get("action") != action or not command.get("id")
                    or receipt.get("id") != command["id"] or receipt.get("status") != "completed"
                    or receipt.get("action", action) != action
                    or receipt.get("session") != command.get("session")
                    or command.get("session") != arm["before"].get("session")
                    or command.get("revision") != arm["before"].get("revision")
                    or any(observed_receipt.get(field) != receipt.get(field)
                           for field in ("id", "session", "status"))):
                return {**result, "status": "unknown", "reason": f"{label}_action_unconfirmed"}
        if action is None and (arm.get("command") is not None or arm.get("receipt") is not None):
            return {**result, "status": "unknown", "reason": f"{label}_observation_only_arm_executed"}
        facts = arm["after"].get("facts", {})
        if test["fact"] not in facts:
            return {**result, "status": "unknown", "reason": f"{label}_fact_unavailable"}
        values[label] = facts[test["fact"]]
    verdict = "supported" if equal_values(values, test["prediction"]) else "refuted"
    return {**result, "status": verdict, "measured": values, "predicted": test["prediction"]}
