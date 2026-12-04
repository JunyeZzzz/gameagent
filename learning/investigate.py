"""Let the learner select fresh evidence and propose a falsifiable controller trial."""

import json
import time


SELECT = """Investigate a freshly collected game session. The catalog contains native receipts and engine
measurements. A completed segment means its inputs reached the engine timeline. It alone establishes no
gameplay effect. Look for a committed action with a missing or unexpected effect and choose which
receipts to inspect. Return JSON {"inspect": ["native-receipt-id"]} with one to three IDs, or
{"inspect": [], "reason": "..."} if there is no meaningful incident. Select the incident yourself.
"""

PROPOSE = """Diagnose an ineffective action using the selected fresh engine evidence. Separate command,
latched input, game-side action and effect. State which distinction your evidence supports and cite
the engine ticks that support it. A symptom without a supported mechanism may remain unknown.
Propose an executable controller binding change if the evidence suggests one. The runner will replay
the exact same lead-up and high-level action twice. You can only change the editable binding fields.
Both arms run for the same observation horizon. The stock binding is followed by neutral ticks
if the observation horizon exceeds one stock segment. Choose the horizon yourself when needed.
Return JSON with diagnosis (string), receipt_id (one of the inspected receipts), evidence_ticks
(list of integers) and trial. For trial, return null if you cannot propose a justified test, or
return {changes: {...}, metric: "...", observe_frames: integer (optional),
prediction: {control: number, candidate_min: number}}.
Select one measured metric and predeclare a candidate threshold strictly above the expected control.
Use game evidence to choose the changes, and keep the claim within what the experiment would establish.
"""


def investigate(catalog, inspect, editable, propose, record):
    """Read only learner-selected detailed cases and keep a record of every visible input."""
    started = time.monotonic()
    intake = {"initial_knowledge": [], "receipt_catalog": catalog}
    record("selection-input.json", intake)
    selection = json.loads(propose(SELECT, intake, []))
    record("selection.json", selection)
    ids = selection.get("inspect")
    allowed = {row["receipt_id"] for row in catalog}
    if (not isinstance(ids, list) or len(ids) > 3 or any(not isinstance(item, str) for item in ids)
            or len(set(ids)) != len(ids) or not set(ids) <= allowed):
        raise ValueError("The learner selection must identify up to three current receipts.")
    if not ids:
        return {"status": "no_incident_selected", "selection": selection}
    details = [inspect(identifier) for identifier in ids]
    evidence = {"receipt_catalog": [row for row in catalog if row["receipt_id"] in ids],
                "details": details, "editable_controller": editable}
    record("diagnosis-input.json", evidence)
    advice = json.loads(propose(PROPOSE, evidence, []))
    record("proposal.json", advice)
    return decision(ids, advice, started)


def reconsider(evidence, feedback, propose, record):
    started = time.monotonic()
    packet = {**evidence, "previous_attempt": feedback}
    record("diagnosis-input.json", packet)
    prompt = PROPOSE + ("\nYour first attempt and its measured feedback are included. Check every causal claim "
                        "against the new record and revise the diagnosis or trial only if the evidence supports it.")
    advice = json.loads(propose(prompt, packet, []))
    record("proposal.json", advice)
    return decision([row["receipt_id"] for row in evidence["receipt_catalog"]], advice, started)


def decision(ids, advice, started):
    chosen = advice.get("receipt_id")
    if chosen not in ids or not isinstance(advice.get("diagnosis"), str) or not advice["diagnosis"].strip():
        raise ValueError("The proposal must diagnose an inspected receipt.")
    return {"status": "proposed" if advice.get("trial") is not None else "no_trial_proposed",
            "proposal": advice, "diagnosis_seconds": round(time.monotonic() - started, 3)}
