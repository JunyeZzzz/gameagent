"""Let the learner propose a controlled experiment from a fresh Sandbox campaign."""

import argparse
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT), str(PROJECT / "runtime")]

from environment import adapter_for, dispatch, inside, write_json
from learning.evidence import read_trace
from learning.review import measured_experience, review_episode


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def ask_model(model, key, instructions, packet, messages):
    endpoint = os.environ.get("LEARNING_MODEL_URL", "https://api.deepseek.com").rstrip("/")
    request = Request(endpoint + "/chat/completions", data=json.dumps({
        "model": model, "messages": [{"role": "system", "content": instructions},
                                     {"role": "user", "content": json.dumps(packet, ensure_ascii=False)},
                                     *messages],
        "response_format": {"type": "json_object"}, "max_tokens": 8192,
        "reasoning_effort": os.environ.get("LEARNING_REASONING_EFFORT", "low"),
    }).encode(), headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urlopen(request, timeout=150) as response:
            result = json.load(response)
    except HTTPError as error:
        raise RuntimeError(f"Learner model request failed with HTTP {error.code}.") from None
    choice = result["choices"][0]
    content = choice["message"].get("content") or ""
    if choice["finish_reason"] != "stop" or not content.strip():
        raise RuntimeError(f"Learner returned no complete proposal ({choice['finish_reason']}).")
    return content


def run_arm(adapter, world, initial, action):
    world.mkdir()
    write_json(world / "fixture.json", {**initial, "session": uuid4().hex})
    state = read_json(world / "fixture.json")
    state.pop("session")
    digest = hashlib.sha256(json.dumps(state, sort_keys=True, allow_nan=False).encode()).hexdigest()
    before = dispatch(adapter, world)
    command, receipt = None, None
    if action is not None:
        command = {"id": uuid4().hex, "session": before["session"], "revision": before["revision"],
                   "goal": before["goal"], "action": action,
                   "expires_at": before["observed_at"] + before["valid_for"]}
        receipt = dispatch(adapter, world, command)
    return {"initial_state_sha256": digest, "before": before, "command": command, "receipt": receipt,
            "after": dispatch(adapter, world)}


def create_campaign(campaign, start):
    campaign.mkdir(parents=True)
    world = campaign / "baseline-world"
    world.mkdir()
    initial = read_json(PROJECT / "state/fixture.json")
    initial.update(session=uuid4().hex, position=start[0], destination=start[1])
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=PROJECT, text=True).strip()
    write_json(campaign / "campaign.json", {"format": 1, "gameagent_revision": revision,
               "initial_knowledge": [], "adapter": "sandbox", "baseline": "with-learning-disabled"})
    write_json(campaign / "baseline-initial.json", initial)
    write_json(world / "fixture.json", initial)
    env = dict(os.environ, GAMEAGENT_ROOT=str(world), GAMEAGENT_HOME=str(campaign / "baseline-runtime"))
    started = time.monotonic()
    status_path = campaign / "baseline-runtime/status.json"
    with (campaign / "baseline.log").open("w", encoding="utf-8") as log, subprocess.Popen(
            [sys.executable, "-B", "run.py", "--adapter", "sandbox"], cwd=PROJECT, env=env,
            stdout=log, stderr=subprocess.STDOUT) as worker:
        try:
            while worker.poll() is None:
                if status_path.exists() and read_json(status_path).get("reason") == "goal_completed":
                    break
                if time.monotonic() - started >= 120:
                    raise TimeoutError("GameAgent did not reach the Sandbox goal within 120 seconds.")
                time.sleep(0.1)
            else:
                raise RuntimeError(f"GameAgent exited before reaching the goal (code {worker.returncode}).")
        finally:
            if worker.poll() is None:
                worker.terminate()
                try:
                    worker.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()
    end = read_json(world / "fixture.json")
    write_json(campaign / "baseline-result.json", {"goal_reached": end["position"] == end["destination"],
               "engine_state": end, "elapsed_seconds": round(time.monotonic() - started, 3)})


def run(campaign, model, key, experience=None):
    manifest = read_json(campaign / "campaign.json")
    if manifest.get("adapter") != "sandbox" or manifest.get("initial_knowledge") != []:
        raise ValueError("Supply a fresh Sandbox campaign with empty initial knowledge.")
    initial = read_json(campaign / "baseline-initial.json")
    evidence = read_trace(campaign / "baseline-runtime/flow-trace/events.sqlite3")
    if not evidence["observations"]:
        raise ValueError("The campaign has no observations.")
    selected = evidence["observations"][0]
    if initial.get("session") != selected["view"].get("session"):
        raise ValueError("The saved start does not belong to this episode.")
    output = campaign / "learning"
    output.mkdir()
    adapter = adapter_for("sandbox")

    def execute(event, label, action):
        if event != selected["event"]:
            raise ValueError("Only the recorded start can be forked.")
        return run_arm(adapter, output / f"{label}-world", initial, action)

    result = review_episode(evidence, [selected["event"]], partial(ask_model, model, key), execute,
                            lambda name, data: write_json(output / name, data), experience)
    result["model"] = model
    write_json(output / "feedback.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--fresh", nargs=2, type=int, metavar=("POSITION", "DESTINATION"),
                        help="Create a new campaign and collect its GameAgent baseline before review.")
    parser.add_argument("--reuse-from", type=Path, metavar="CAMPAIGN",
                        help="Let the learner look up a measured check from an earlier fresh Sandbox campaign.")
    args = parser.parse_args()
    api_key = os.environ.get("GAMEAGENT_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not api_key:
        parser.error("Set GAMEAGENT_API_KEY or DEEPSEEK_API_KEY.")
    campaign = inside(PROJECT, args.campaign)
    model = os.environ.get("LEARNING_MODEL", "deepseek-v4-pro")
    experience = None
    if args.reuse_from is not None:
        prior = inside(PROJECT, args.reuse_from)
        manifest = read_json(prior / "campaign.json")
        current_revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=PROJECT, text=True).strip()
        if (args.fresh is None or manifest.get("format") != 1 or manifest.get("adapter") != "sandbox"
                or manifest.get("baseline") != "with-learning-disabled" or manifest.get("initial_knowledge") != []
                or manifest.get("gameagent_revision") != current_revision):
            parser.error("Reuse requires a fresh run and a measured Sandbox check from this checkout's baseline.")
        prior_result = read_json(prior / "learning/feedback.json")
        prior_session = read_json(prior / "baseline-initial.json")["session"]
        experience = {prior_session: measured_experience(prior_result)}
    if args.fresh is not None:
        if args.fresh[0] == args.fresh[1]:
            parser.error("Choose an initial position different from the destination.")
        create_campaign(campaign, args.fresh)
    result = run(campaign, model, api_key, experience)
    print(json.dumps({name: value for name, value in result.items() if name != "arms"}, ensure_ascii=False))
