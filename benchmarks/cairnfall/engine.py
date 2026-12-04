"""Start and stop only engines owned by the current benchmark."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4


@contextmanager
def encounter(godot, project, root, seed, tick_limit, write_json, *, tier=None, request_clock=False):
    root = root.resolve()
    root.mkdir()
    (root / "native").mkdir()
    write_json(root / "config.json", {"seed": seed, "tick_limit": tick_limit})
    environment = {key: value for key, value in os.environ.items() if not key.startswith("CAIRNFALL_")}
    environment.update(CAIRNFALL_MAILBOX=str(root), CAIRNFALL_SESSION=uuid4().hex,
                       CAIRNFALL_SEED=str(seed), CAIRNFALL_TICK_LIMIT=str(tick_limit))
    if tier is not None:
        environment["CAIRNFALL_TIER"] = tier
    command = [str(godot), "--headless", "--path", str(project), "--max-fps", "120"]
    if request_clock:
        environment["CAIRNFALL_REQUEST_CLOCK"] = "1"
        command += ["--fixed-fps", "60"]
    command += ["--script", "res://experiment_bridge.gd", "--", "--fresh", f"--seed={seed}"]
    with (root / "engine.log").open("w", encoding="utf-8") as log:
        worker = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                  env=environment)
        try:
            deadline = time.monotonic() + 20
            while not (root / "initial.json").exists():
                if worker.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f"CAIRNFALL did not start. See {root / 'engine.log'}")
                time.sleep(0.05)
            yield root
        finally:
            if worker.poll() is None:
                if not (root / "request.json").exists():
                    write_json(root / "request.json", {"stop": True})
                try:
                    worker.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    worker.terminate()
                    try:
                        worker.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait()
