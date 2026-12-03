#!/usr/bin/env python3
"""Launch an empty-start training campaign, or a frozen-controller acceptance run, inside the sandbox.

  train   start or resume `run.py train` for a named campaign
  accept  play the frozen controller once per seed of a revealed seed file, in order; resumable

The learner key comes from CAIRNFALL_LEARNER_OPENAI_API_KEY or, on macOS, from a Keychain item
(--keychain-service). It is passed only to the child environment and never printed or written to disk.
The GameAgent (DeepSeek) credential is read by sandbox.py from the local pi configuration.
Every --deny path must exist; the sandbox proves before launch that the learner cannot read it.
"""
import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
WORK = ROOT / ".cairnfall"
PATH = os.pathsep.join(dict.fromkeys(["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]))


def stamp():
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def learner_key(service):
    key = os.environ.get("CAIRNFALL_LEARNER_OPENAI_API_KEY", "")
    if not key and service:
        result = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", service, "-w"],
                                capture_output=True, text=True)
        key = result.stdout.strip() if result.returncode == 0 else ""
    if not key.startswith("sk-"):
        raise SystemExit("No learner key: set CAIRNFALL_LEARNER_OPENAI_API_KEY or store it with\n"
                         f"  security add-generic-password -a \"$USER\" -s {service} -w")
    return key


def sandboxed(args, evidence, command):
    game = Path(args.game).expanduser().resolve(strict=True)
    deny = [flag for path in args.deny for flag in ("--deny-probe", str(Path(path).expanduser().resolve(strict=True)))]
    if not deny:
        raise SystemExit("Give at least one --deny path (for example earlier runs or results the learner must not see)")
    return ["/usr/bin/python3", "-B", str(HERE / "sandbox.py"), "--workspace", str(ROOT), "--game", str(game),
            *deny, "--evidence", str(evidence), "--official-flash", "--", *command]


def environment(args, key=None):
    env = {"PATH": PATH, "LANG": "en_US.UTF-8", "HOME": str(Path.home()),
           "CAIRNFALL_GAME": str(Path(args.game).expanduser().resolve())}
    for name in ("CAIRNFALL_GODOT", "GAMEAGENT_PI_CONFIG"):
        if name in os.environ:
            env[name] = os.environ[name]
    if key:
        env["CAIRNFALL_LEARNER_OPENAI_API_KEY"] = key
    return env


def train(args):
    env = environment(args, learner_key(args.keychain_service))
    (WORK / "evidence").mkdir(parents=True, exist_ok=True)
    when = stamp()
    command = sandboxed(args, WORK / "evidence" / f"train-{args.name}-{when}.json",
                        ["/usr/bin/python3", "-B", "experiments/cairnfall/run.py", "train", "--name", args.name,
                         "--train-seed", str(args.train_seed), "--tick-limit", str(args.tick_limit), "--require-injected"])
    log = WORK / f"train-{args.name}-{when}.log"
    print("log:", log, flush=True)
    with log.open("x") as stream:
        return subprocess.run(command, env=env, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT).returncode


def accept(args):
    raw = Path(args.seeds).read_bytes()
    if args.commitment and sha256(raw).hexdigest() != args.commitment:
        raise SystemExit("The seed file does not match the published commitment")
    seeds = json.loads(raw)["seeds"]
    campaign = WORK / "runs" / args.name
    freeze = campaign / "freeze.json"
    if sha256(freeze.read_bytes()).hexdigest() != (campaign / "freeze.sha256").read_text().strip():
        raise SystemExit("freeze.json does not match freeze.sha256")
    ledger = Path(args.ledger or campaign / "acceptance.jsonl")
    done = {json.loads(line)["seed"] for line in ledger.read_text().splitlines()} if ledger.is_file() else set()
    env = environment(args)
    (WORK / "evidence").mkdir(parents=True, exist_ok=True)
    with (WORK / f"accept-{args.name}-{stamp()}.log").open("x") as log:
        for index, seed in enumerate(seeds, 1):
            if seed in done:
                continue
            for attempt in (1, 2):  # one retry on the same seed after a runtime failure; a second failure is a loss
                command = sandboxed(args, WORK / "evidence" / f"accept-{args.name}-s{seed}-a{attempt}.json",
                                    ["/usr/bin/python3", "-B", "experiments/cairnfall/run.py", "evaluate",
                                     "--name", args.name, "--seed", str(seed), "--require-injected"])
                code = subprocess.run(command, env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT).returncode
                directory = campaign / "evaluation" / f"zheryx-s{seed}"
                result = json.loads((directory / "result.json").read_text()) if (directory / "result.json").is_file() else None
                if result and result.get("result") in ("victory", "wipe", "tick_limit"):
                    break
                if directory.exists():
                    target = campaign / "evaluation-failures" / f"zheryx-s{seed}-a{attempt}"
                    target.parent.mkdir(exist_ok=True)
                    shutil.move(str(directory), str(target))
                result = None
            row = {"index": index, "seed": seed, "time": datetime.now(timezone.utc).isoformat(), "exit_code": code,
                   "outcome": result["result"] if result else "runtime_failure", "attempts": attempt}
            if result:
                row.update({key: result.get(key) for key in ("tick", "player_hp", "boss_hp", "boss_hp_fraction",
                                                              "hits", "commands", "controller_stats")})
            with ledger.open("a") as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(json.dumps({key: row[key] for key in ("index", "seed", "outcome", "attempts")}), flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="mode", required=True)
    for mode in ("train", "accept"):
        item = sub.add_parser(mode)
        item.add_argument("--name", required=True, help="Campaign name under .cairnfall/runs")
        item.add_argument("--game", default=os.environ.get("CAIRNFALL_GAME"), required="CAIRNFALL_GAME" not in os.environ,
                          help="Original CAIRNFALL checkout (read-only)")
        item.add_argument("--deny", action="append", default=[], help="A file the learner must not be able to read")
        if mode == "train":
            item.add_argument("--train-seed", required=True, type=int)
            item.add_argument("--tick-limit", type=int, default=11_100)
            item.add_argument("--keychain-service", default="cairnfall-learner-openai")
        else:
            item.add_argument("--seeds", required=True, help='Revealed seed file: {"seeds": [...], "salt": "..."}')
            item.add_argument("--commitment", help="sha256 of the seed file published before the freeze")
            item.add_argument("--ledger", help="Result ledger (default: <campaign>/acceptance.jsonl)")
    args = parser.parse_args()
    return train(args) if args.mode == "train" else accept(args)


if __name__ == "__main__":
    sys.exit(main())
