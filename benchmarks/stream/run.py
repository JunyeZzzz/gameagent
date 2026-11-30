#!/usr/bin/env python3
"""Run one scripted autonomous-play session in the simulated city and score it.

Uses the real launcher (run.py), runtime and Pi session. With --mock the model is a local scripted
stand-in, which tests the runtime and the harness; without it the session uses GAMEAGENT_API_KEY or
DEEPSEEK_API_KEY and the configured model, which tests model and prompt behaviour.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
sys.path.insert(0, str(PROJECT / "runtime"))
sys.path.insert(0, str(HERE))
from environment import adapter_for, write_json  # noqa: E402
import mock_model  # noqa: E402
import score  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--mock", action="store_true", help="use the scripted local model")
    parser.add_argument("--mock-delay", type=float, default=1.2, help="seconds the mock model takes per request")
    parser.add_argument("--duration", type=float, help="override the scenario duration in seconds")
    parser.add_argument("--out", type=Path, help="run directory inside the project (default local/stream-…)")
    parser.add_argument("--env", action="append", default=[], metavar="NAME=VALUE",
                        help="extra environment for the worker, e.g. GAMEAGENT_INTERVAL=5")
    args = parser.parse_args()
    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    out = (args.out or PROJECT / "local" / f"stream-{scenario['name']}-{time.strftime('%Y%m%d-%H%M%S')}").resolve()
    state, home = out / "state", out / "home"
    state.mkdir(parents=True)
    home.mkdir()
    write_json(state / "world.json", adapter_for("citysim").new_world(scenario))
    env = dict(os.environ, GAMEAGENT_ROOT=str(state), GAMEAGENT_HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
    env.update(item.split("=", 1) for item in args.env)
    server = None
    if args.mock:
        server = mock_model.start(args.mock_delay)
        env.update(GAMEAGENT_API_KEY="mock-token", GAMEAGENT_MODEL="mock-streamer",
                   GAMEAGENT_MODEL_URL=f"http://127.0.0.1:{server.server_port}/v1")
    log = (out / "worker.log").open("w")
    worker = subprocess.Popen([sys.executable, str(PROJECT / "run.py"), "--adapter", "citysim"],
                              cwd=PROJECT, env=env, stdout=log, stderr=subprocess.STDOUT)
    duration = args.duration or scenario["duration_s"]
    try:
        deadline = time.monotonic() + duration
        while time.monotonic() < deadline and worker.poll() is None:
            time.sleep(.2)
        if worker.poll() is not None:
            raise SystemExit(f"worker exited early ({worker.returncode}); see {out / 'worker.log'}")
    finally:
        if worker.poll() is None:
            worker.terminate()
            try:
                worker.wait(timeout=15)
            except subprocess.TimeoutExpired:
                worker.kill()
        log.close()
        with (state / "world-events.jsonl").open("a", encoding="utf-8") as events:
            events.write(json.dumps({"type": "session_end", "at": time.time()}) + "\n")
        if server:
            server.shutdown()
            server.server_close()
    report = score.score(score.read_world(state / "world-events.jsonl"),
                         score.read_trace(home / "flow-trace" / "events.sqlite3"), scenario)
    report["run"] = {"scenario": scenario["name"], "model": "mock" if args.mock else env.get("GAMEAGENT_MODEL", "deepseek-flash"),
                     "extra_env": args.env, "directory": str(out.relative_to(PROJECT))}
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(score.summary(report))
    print(f"完整报告：{out.relative_to(PROJECT) / 'report.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
