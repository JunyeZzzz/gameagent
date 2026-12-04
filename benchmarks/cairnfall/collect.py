"""Collect one first-party GameAgent trace from a fresh CAIRNFALL encounter."""
import argparse
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT / "runtime"))
from environment import dispatch, adapter_for, inside, write_json
from engine import encounter


def prepare(godot, source, campaign):
    campaign.mkdir(parents=True)
    project = campaign / "game"
    project.mkdir()
    for folder in ("assets", "scenes", "scripts"):
        shutil.copytree(source / folder, project / folder)
    original = (source / "project.godot").read_text(encoding="utf-8")
    before, application, after = original.partition("[application]\n")
    if not application or "config/custom_user_dir_name" in original:
        raise ValueError("Supply an original CAIRNFALL game project without a custom profile directory.")
    profile = f'config/use_custom_user_dir=true\nconfig/custom_user_dir_name="CAIRNFALL-lab-native-{uuid4().hex}"\n'
    (project / "project.godot").write_text(before + application + profile + after, encoding="utf-8")
    shutil.copy2(Path(__file__).with_name("bridge.gd"), project / "experiment_bridge.gd")
    command = [str(godot), "--headless", "--path", str(project), "--editor", "--import", "--quit"]
    with (campaign / "import.log").open("w", encoding="utf-8") as log:
        subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=120)


def collect(godot, campaign, seed, limit, *, tier=None):
    worker_home = campaign / "gameagent"
    adapter = adapter_for("cairnfall")
    with encounter(godot, campaign / "game", campaign / "baseline", seed, limit, write_json, tier=tier) as world:
        start = adapter.read(world / "initial.json")
        if (start["seed"] != seed or start["facts"]["tick"] != 0
                or not Path(start["user_dir"]).name.startswith("CAIRNFALL-lab-native-")
                or (tier is not None and start["tier"] != tier)):
            raise RuntimeError("The encounter did not start with the requested seed and isolated profile.")
        environment = dict(os.environ, GAMEAGENT_HOME=str(worker_home), GAMEAGENT_ROOT=str(world),
                           GAMEAGENT_MODEL="deepseek-flash")
        with (campaign / "gameagent.log").open("w", encoding="utf-8") as log:
            command = [sys.executable, "-B", str(PROJECT / "run.py"), "--adapter", "cairnfall"]
            worker = subprocess.Popen(command, cwd=PROJECT, env=environment, stdout=log, stderr=subprocess.STDOUT)
            started = time.monotonic()
            try:
                while worker.poll() is None and time.monotonic() - started < 240:
                    last = dispatch(adapter, world)
                    if last.get("reason") == "encounter_stopped":
                        # Wait until the public worker has provisioned its final observation.
                        status = worker_home / "status.json"
                        if status.exists() and adapter.read(status).get("reason") == "encounter_stopped":
                            break
                    time.sleep(0.1)
                else:
                    raise RuntimeError(f"CAIRNFALL collection did not reach its bound. See {campaign / 'gameagent.log'}")
            finally:
                if worker.poll() is None:
                    worker.terminate()
                    try:
                        worker.wait(timeout=6)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait()
        result = {"seed": seed, "tier": start["tier"], "tick_limit": limit, "initial_experience": [], "inputs": ["stock-game",
                  "new-GameAgent-observations", "new-native-engine-events"], "final": last["facts"],
                  "seconds": round(time.monotonic() - started, 3)}
        write_json(campaign / "baseline-result.json", result)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--godot", type=Path, required=True)
    parser.add_argument("--game-source", type=Path, help="Prepare a new campaign from the original game project.")
    parser.add_argument("--ticks", type=int, default=864)
    args = parser.parse_args()
    godot = args.godot.resolve(strict=True)
    campaign = inside(PROJECT, args.campaign)
    if args.game_source is not None:
        prepare(godot, args.game_source.resolve(strict=True), campaign)
    result = collect(godot, campaign, secrets.randbelow(999_999_999) + 1, args.ticks)
    print({field: result[field] for field in ("seed", "seconds", "final")})
