#!/usr/bin/env python3
"""CAIRNFALL learning-layer experiment: episode driver, learner client, replay trials and command-line entry.

Modes: train (empty-start campaign, see campaign.py), evaluate (one frozen-controller game on a given seed),
replay (re-run a finished game's recorded inputs) and trial (paired replay with a candidate controller).
"""
import argparse
from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener
import uuid

from prepare import GODOT, HERE, ROOT, WORK, digest
from discover import formal_build

sys.path.insert(0, str(ROOT / "runtime"))
from environment import adapter_for, exchange, write_json

ROSTER = ("morok", "vosk", "ghaer", "korvath", "selene", "thalos", "nirrak", "umbra", "kaelum", "zheryx")
MODEL = "deepseek-flash"
LEARNER_MODEL = "gpt-6.2-astra"
LEARNER_EFFORT = "high"
LEARNER_ENDPOINT = "https://api.openai.com/v1/responses"
OFFICIAL = "https://api.deepseek.com"
SIGNALS = ("hurt", "phase", "attack", "counter_window", "counter_landed", "armor_block",
           "reflect", "boss_heal", "perfect_dodge", "object_broken", "reflex")
GAME = None
MANIFEST = None
TICK_LIMIT = 39_000
START_LIMIT = 60


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def append(path, row):
    with path.open("a", encoding="utf-8") as file:
        file.write(json.dumps(row, ensure_ascii=False, allow_nan=False, sort_keys=True) + "\n")
        file.flush()
        os.fsync(file.fileno())


@contextmanager
def exclusive(path):
    with path.open("a") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another runner holds this experiment lock") from None
        yield


def checked_provider(key, base, model):
    if model != MODEL:
        raise RuntimeError("The model must be the official deepseek-flash")
    base = base.rstrip("/")
    url = urlsplit(base)
    if (url.scheme, url.netloc, url.path, url.query, url.fragment) not in {
        ("https", "api.deepseek.com", "", "", ""), ("https", "api.deepseek.com", "/v1", "", "")
    }:
        raise RuntimeError("The configured endpoint is outside the official DeepSeek host")
    if not isinstance(key, str) or not key.startswith("sk-") or len(key) < 20:
        raise RuntimeError("The DeepSeek API credential could not be resolved")
    return {"GAMEAGENT_API_KEY": key, "GAMEAGENT_MODEL_URL": base, "GAMEAGENT_MODEL": MODEL}


def api_environment(require_injected=False):
    """Prefer explicit external injection; isolated runs never consult user configuration."""
    names = ("GAMEAGENT_API_KEY", "GAMEAGENT_MODEL_URL", "GAMEAGENT_MODEL")
    values = tuple(os.environ.get(name) for name in names)
    if all(values):
        return checked_provider(*values)
    if require_injected or any(values):
        raise RuntimeError("Inject GAMEAGENT_API_KEY, GAMEAGENT_MODEL_URL and GAMEAGENT_MODEL together")
    # Without injected values, read the DeepSeek entry of the local pi configuration that GameAgent itself uses.
    config = Path(os.environ.get("GAMEAGENT_PI_CONFIG", Path.home() / ".pi/agent"))
    models = read(config / "models.json")
    auth_file = config / "auth.json"
    auth = read(auth_file) if auth_file.is_file() else {}
    name = "deepseek-official"
    provider = models.get("providers", {}).get(name)
    if not isinstance(provider, dict):
        raise RuntimeError("The authorized Pi provider deepseek-official is missing")
    available = {model.get("id") for model in provider.get("models", []) if isinstance(model, dict)}
    if available and MODEL not in available:
        raise RuntimeError("Pi provider does not advertise deepseek-flash")
    entry = auth.get(name, {})
    if isinstance(entry, list):
        entry = next((credential for credential in entry if credential.get("type") == "api_key"), {})
    token = entry.get("key") if isinstance(entry, dict) and entry.get("type") == "api_key" else None
    token = token or provider.get("apiKey")
    if isinstance(token, str) and re.fullmatch(r"\$?[A-Z][A-Z_0-9]*", token):
        token = os.environ.get(token.lstrip("$"))
    return checked_provider(token, provider.get("baseUrl", ""), MODEL)


class Learner:
    def __init__(self, log, capture=None):
        self.api_key = os.environ.get("CAIRNFALL_LEARNER_OPENAI_API_KEY", "")
        if not self.api_key.startswith("sk-"):
            raise RuntimeError("Inject the OpenAI learner credential through the launcher")
        self.client = build_opener(ProxyHandler({}))
        self.log = log
        self.capture = capture

    def request(self, ask, data, max_tokens=900):
        messages = [
            {"role": "developer", "content": "你是本轮独立的 LearningAgent。所有公开战斗证据都在当前请求中。"
             "从空知识发现原版接口，并用本轮原生对局验证可执行的控制改动。只写指定 JSON，中文简短。"
             "禁止引入历史成绩、别的会话或留出关的推测。按原生击杀、伤害、实际失败对照选择，引用本轮尝试 ID。"},
            {"role": "user", "content": json.dumps({"request": ask, **data}, ensure_ascii=False, allow_nan=False)},
        ]
        designing_binding = max_tokens > 5000
        effort = LEARNER_EFFORT
        options = {"model": LEARNER_MODEL, "input": messages, "store": False,
                   "reasoning": {"effort": effort},
                   "max_output_tokens": 24_000 if designing_binding else max(12_000, max_tokens),
                   "text": {"format": {"type": "json_object"}}}
        payload = json.dumps(options).encode("utf-8")
        request = Request(LEARNER_ENDPOINT, payload,
                          {"Content-Type": "application/json", "Authorization": "Bearer " + self.api_key})
        for attempt in range(1, 3):
            try:
                with self.client.open(request, timeout=240 if designing_binding else 150) as response:
                    reply = json.load(response)
                if reply.get("status") != "completed":
                    raise ValueError("OpenAI returned an incomplete response")
                content = "".join(part["text"] for item in reply["output"] if item["type"] == "message"
                                  for part in item["content"] if part["type"] == "output_text")
                decision = json.loads(content)
                if not isinstance(decision, dict):
                    raise ValueError("The learner did not return an object")
                append(self.log, {"event": "learner_decision", "request": ask, "input": data, "output": decision,
                                  "response_id": reply.get("id"), "model": reply.get("model"), "usage": reply.get("usage"),
                                  "provider": "openai-official", "reasoning_effort": effort})
                return decision
            except HTTPError as error:
                append(self.log, {"event": "learner_request_error", "status": error.code, "attempt": attempt})
                if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                    raise RuntimeError(f"OpenAI learner returned HTTP {error.code}") from None
            except (URLError, TimeoutError, ValueError, KeyError, IndexError) as error:
                append(self.log, {"event": "learner_request_error", "kind": type(error).__name__, "attempt": attempt})
                if attempt == 2:
                    raise RuntimeError(f"OpenAI learner request failed ({type(error).__name__})") from None
            time.sleep(1.5)


def text_list(value, limit=4):
    if not isinstance(value, list):
        return []
    return [item[:220] for item in value if isinstance(item, str)][:limit]


def code_hashes():
    files = ["host.gd", "run.py", "prepare.py", "discover.py", "campaign.py"]
    paths = [HERE / path for path in files]
    paths += [ROOT / "adapters/cairnfall.py", ROOT / "run.py", ROOT / "runtime/environment.py",
              ROOT / "runtime/game-tools.mjs", ROOT / "runtime/persistent_gameagent.py", ROOT / "runtime/package-lock.json"]
    return {str(path.relative_to(ROOT)): digest(path.read_bytes()) for path in paths}


def use_build(game, manifest, verify=True):
    global GAME, MANIFEST
    GAME, MANIFEST = game, manifest
    if not verify:
        return
    build = read(manifest)
    for path in ("project.godot", "experiment_native.gd", "experiment_binding.gd"):
        if path not in build["build_files"]:
            continue
        if digest((game / path).read_bytes()) != build["build_files"][path]:
            raise ValueError(f"Native build changed: {path}")
    if "experiment_binding.gd" in build["build_files"]:
        if digest((HERE / "host.gd").read_bytes()) != build["build_files"]["experiment_native.gd"]:
            raise ValueError("Generic native host changed since build")
    if digest(GODOT.read_bytes()) != build["godot_binary_sha256"]:
        raise ValueError("Godot binary changed since build")


def native_env(directory, boss, seed):
    return {"CAIRNFALL_MAILBOX": str(directory), "CAIRNFALL_BOSS": boss,
            "CAIRNFALL_CLASS": "warden", "CAIRNFALL_TIER": "wayfarer"}


def wait_view(directory, process):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if (directory / "view.json").is_file():
            return read(directory / "view.json")
        if process.poll() is not None:
            break
        log = directory / "godot.log"
        if log.is_file() and "SCRIPT ERROR" in log.read_text(errors="replace"):
            break
        time.sleep(0.05)
    raise RuntimeError("Native Godot scene never became ready. See godot.log")


def stop(process, grace=5):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def spawn_game(directory, episode, output, fast=False):
    args = [str(GODOT), "--headless", "--path", str(GAME), "--disable-render-loop",
            "--log-file", str(directory / "godot-engine.log")]
    # Offline replays and paired trials run unthrottled with a fixed frame delta; live play stays real time.
    args += ["--fixed-fps", "60"] if fast else ["--max-fps", "60"]
    args += ["--script", "res://experiment_native.gd", "--", f"--seed={episode['seed']}", "--fresh"]
    return subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT,
                            env=native_env(directory, episode["boss"], episode["seed"]), cwd=GAME)


def actions_from_native(path):
    with path.open(encoding="utf-8") as file:
        return [row for row in map(json.loads, file) if "input" in row]


def audit_inputs(native_path, last_tick):
    """Reconstruct offense authority at every tick, even when identical frames were compressed."""
    inputs, receipts, rule_offense = {}, {}, set()
    for row in map(json.loads, native_path.read_text(encoding="utf-8").splitlines()):
        if "input" in row:
            inputs[row["tick"]] = row["input"]
        if row.get("event") == "rule_offense":
            rule_offense.add((row["tick"], row["kind"]))
        receipt = row.get("receipt")
        if receipt and receipt["status"] == "completed":
            receipts[receipt["applied_tick"]] = receipt
    owner = {}
    frame = [None, None, False, False, False, 0]
    offensive_ticks = Counter()
    for tick in range(1, last_tick + 1):
        owner = receipts.get(tick, owner)
        frame = inputs.get(tick, frame)
        command = owner.get("kind") if tick < owner.get("expires_tick_exclusive", 0) else None
        offense = ([("attack", frame[2]), ("counter", frame[3]), ("skill", frame[5])])
        for kind, sent in offense:
            if not sent:
                continue
            if command == "reserve" and (tick, kind) in rule_offense:
                offensive_ticks["reserved_" + kind] += 1
                continue
            if command != kind or (kind == "skill" and tick != owner["applied_tick"]):
                raise ValueError(f"Unowned offensive {kind} input at tick {tick}")
            offensive_ticks[kind] += 1
    return dict(offensive_ticks)


def summarize(directory, view):
    episode = read(directory / "episode.json")
    obs = view["observation"]
    commands = Counter()
    evidence = deque(maxlen=10)
    owned = {}
    offensive = 0
    expiry = 0
    with (directory / "native.jsonl").open(encoding="utf-8") as file:
        for line in file:
            row = json.loads(line)
            if (receipt := row.get("receipt")) and receipt["status"] == "completed":
                commands[receipt["action"]] += 1
                owned[receipt["id"]] = receipt
                expiry = max(expiry, receipt.get("expires_tick_exclusive", 0))
            if "input" in row:
                move, aim, attack, counter, dodge, skills = row["input"]
                if attack or counter or skills:
                    offensive += 1
            if row.get("event") == "action_effect":
                owner = owned.get(row["intent_id"])
                # The first tick's native effect can precede its same-tick receipt in this file.
                if owner is None:
                    evidence.append(row)
            if row.get("event") in episode["policy"]["collect"] and row.get("detail"):
                detail = {key: value for key, value in row["detail"].items() if key != "hazards"}
                hazards = row["detail"].get("hazards", [])
                if hazards:
                    detail["hazards"] = [{key: zone[key] for key in ("id", "danger", "resolve_tick", "shape") if key in zone}
                                         for zone in hazards[:3] if isinstance(zone, dict)]
                evidence.append({"event": row["event"], "tick": row["tick"], "detail": detail})
    return {
        "id": directory.name, "boss": obs["boss_id"], "seed": obs["seed"],
        "result": view["result"], "tick": obs["tick"], "wall_seconds": round(view["wall_s"], 2),
        "ticks_per_wall_second": round(obs["tick"] / max(view["wall_s"], 0.01), 2),
        "player_hp": round(obs["player"]["hp"], 3), "boss_hp": round(obs["boss"]["hp"], 3),
        "boss_hp_fraction": round(obs["boss"]["hp"] / obs["boss"]["max_hp"], 4),
        "phase": obs["boss"]["phase"], "hits": obs["hits_taken"], "damage": obs.get("damage", {}), "signals": view["counts"],
        "commands": dict(commands), "offensive_input_transitions": offensive, "closing_evidence": list(evidence),
        "last_short_action_expiry": expiry,
        "policy": episode["policy"], "advice": episode["advice"], "input_sha256": view["input_sha256"],
        "controller_version": episode.get("controller_version"), "build_version": episode.get("build_version"),
        "controller_stats": view.get("controller_stats", {}),
        "journal_sha256": digest((directory / "native.jsonl").read_bytes()),
    }


def verify_terminal(directory, view, *, smoke=False):
    episode = read(directory / "episode.json")
    observed = view["observation"]
    outcome = view["result"]
    if outcome not in {"victory", "wipe", "tick_limit"}:
        raise RuntimeError("Missing authoritative terminal outcome")
    if (observed["seed"], observed["boss_id"]) != (episode["seed"], episode["boss"]):
        raise RuntimeError("Native terminal belongs to a different encounter")
    engine_log = (directory / "godot.log").read_text(errors="replace")
    if "SCRIPT ERROR" in engine_log:
        raise RuntimeError("Native script error occurred during this episode")
    if outcome in {"victory", "wipe"} and not re.search(
        r"^\[soak\] boss=" + re.escape(episode["boss"]) + r" result=" + outcome + r"\b", engine_log, re.MULTILINE
    ):
        raise RuntimeError("Binding result disagrees with the original game's settlement log")
    journal = directory / "native.jsonl"
    last = json.loads(journal.read_text().splitlines()[-1])
    if last != {"event": "verified_terminal", "tick": observed["tick"], "result": outcome,
                "input_sha256": view["input_sha256"]}:
        raise RuntimeError("Native journal does not corroborate the terminal receipt")
    result = summarize(directory, view)
    result["authorized_offensive_ticks"] = audit_inputs(journal, result["tick"])
    if not result["commands"]:
        raise RuntimeError("Native combat ended with no GameAgent action receipts")
    if smoke:
        records = actions_from_native(journal)
        after_expiry = next((row for row in records if row["tick"] >= result["last_short_action_expiry"]), None)
        if after_expiry is None or any(after_expiry["input"][i] for i in (2, 3, 5)):
            raise RuntimeError("An offensive frame remained active after the single probe command expired")
        if not result["authorized_offensive_ticks"].get("attack"):
            raise RuntimeError("The selected short attack was not latched by the original engine")
    if not 42 <= result["ticks_per_wall_second"] <= 48:
        raise RuntimeError(f"Real-time cadence outside 45 ± 3 Hz: {result['ticks_per_wall_second']}")
    if outcome == "victory" and observed["boss"]["hp"] > 0:
        raise RuntimeError("Victory was not corroborated by native boss HP")
    if outcome == "tick_limit" and observed["tick"] != episode["tick_limit"]:
        raise RuntimeError("Native tick limit disagrees with the episode cap")
    if outcome == "wipe":
        result["terminal_cause"] = "health_depleted"
        if observed["player"]["hp"] > 0:
            source_name = "scripts/sim/player_sim.gd"
            source = (GAME / source_name).read_bytes()
            manifest = read(MANIFEST)
            if digest(source) != manifest["original_files"][source_name]:
                raise RuntimeError("The original player fall condition changed")
            threshold = re.search(r"^const FALL_DEATH_Y\s*:=\s*(-?\d+(?:\.\d+)?)\b", source.decode(), re.MULTILINE)
            if threshold is None or observed["player"]["position"][1] >= float(threshold[1]):
                raise RuntimeError("Wipe was not corroborated by native state")
            result["terminal_cause"] = "fall"
    return result


def run_episode(directory, boss, seed, config, provider=None, smoke=False, tick_limit=TICK_LIMIT):
    directory.mkdir()
    episode = {
        "session": uuid.uuid4().hex, "boss": boss, "seed": seed,
        "policy": config["policy"], "advice": config["advice"], "tick_limit": 240 if smoke else tick_limit,
        "controller": config.get("controller", {"rules": [], "hints": []}),
        "controller_version": config.get("controller_version"), "build_version": config.get("build_version"),
    }
    worker_root = directory.parent / ".workers" / f"{directory.name}-{episode['session']}"
    if not smoke:
        episode["worker_evidence"] = str(worker_root.relative_to(directory.parent))
    write_json(directory / "episode.json", episode)
    shutil.copyfile(MANIFEST, directory / "build.json")
    write_json(directory / "versions.json", {
        "code": code_hashes(), "model": None if smoke else MODEL, "official_url": None if smoke else OFFICIAL,
        "kind": "engineering_smoke" if smoke else "official_flash_gameagent",
        "created_utc": datetime.now(timezone.utc).isoformat(),
    })
    worker = game = None
    with (directory / "godot.log").open("wb") as native_log, (directory / "gameagent.log").open("wb") as worker_log:
        try:
            game = spawn_game(directory, episode, native_log)
            view = wait_view(directory, game)
            obs = view["observation"]
            write_json(directory / "initial.json", view)
            actual = {key: obs.get(key) for key in ("boss_id", "class_id", "tier_id", "seed")}
            actual.update(allies=len(obs.get("allies", [-1])), speed=view.get("time_scale"),
                          wall_hz=view.get("wall_physics_hz"), tick=obs.get("tick"))
            expected = {"boss_id": boss, "class_id": "warden", "tier_id": "wayfarer", "seed": seed,
                        "allies": 0, "speed": 0.75, "wall_hz": 45, "tick": 0}
            if actual != expected:
                mismatches = {key: {"native_report": actual[key], "expected": wanted}
                              for key, wanted in expected.items() if actual[key] != wanted}
                raise RuntimeError("Native setup verification failed: " + json.dumps(mismatches, ensure_ascii=False))
            if smoke:
                adapter = adapter_for("cairnfall")
                initial = exchange(adapter, directory)
                candidates = view.get("actions", [])
                attacks = [item for item in candidates if item.get("kind") == "attack"]
                attack = max(attacks, key=lambda item: item.get("ticks", 0), default=None)
                if attack is None:
                    raise RuntimeError("Generated binding exposed no short attack for verification")
                response = exchange(adapter, directory, {
                    "id": "engineering-test", "session": initial["session"], "revision": initial["revision"],
                    "action": attack["id"], "expires_at": time.time() + 3,
                    "goal": initial["goal"], "subgoal": "验证动作到期和原生回执",
                })
                if response["status"] != "accepted":
                    raise RuntimeError("Exchange did not accept the engineering action")
            else:
                env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "LC_CTYPE") if key in os.environ}
                env.update(provider, GAMEAGENT_ROOT=str(directory), GAMEAGENT_HOME=str(worker_root), GAMEAGENT_INTERVAL="1")
                worker = subprocess.Popen([sys.executable, str(ROOT / "run.py"), "--adapter", "cairnfall"],
                                          stdout=worker_log, stderr=subprocess.STDOUT, env=env, cwd=ROOT)
            start = time.monotonic()
            while time.monotonic() - start < START_LIMIT + episode["tick_limit"] / 45 + 20:
                view = read(directory / "view.json")
                if view["result"]:
                    break
                if game.poll() is not None or (worker is not None and worker.poll() is not None):
                    raise RuntimeError("Game or GameAgent stopped before a verified terminal result")
                if "SCRIPT ERROR" in (directory / "godot.log").read_text(errors="replace"):
                    raise RuntimeError("Native script error. See godot.log")
                if view["observation"]["tick"] == 0 and time.monotonic() - start > (5 if smoke else START_LIMIT):
                    raise RuntimeError("No tick receipt after a first action. Verify tail registration and native input latch")
                time.sleep(0.15)
            else:
                raise RuntimeError("No result within the real-time encounter deadline")
            result = verify_terminal(directory, view, smoke=smoke)
            write_json(directory / "result.json", result)
            print(f"{directory.name}: {result['result']} at tick {result['tick']}, "
                  f"Boss HP {result['boss_hp']}, GameAgent actions {sum(result['commands'].values())}", flush=True)
            return result
        except BaseException as error:
            write_json(directory / "error.json", {"type": type(error).__name__, "message": str(error)})
            raise
        finally:
            (directory / "stop").touch()
            stop(worker)
            if game and game.poll() is None:
                try:
                    game.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    stop(game)


def record_context(results):
    fields = ("id", "boss", "result", "tick", "boss_hp_fraction", "player_hp", "hits", "signals",
              "commands", "policy", "closing_evidence")
    return [{key: row[key] for key in fields + ("terminal_cause", "authorized_offensive_ticks") if key in row}
            for row in results]


def record_native_attempt(campaign, directory, *, role="training", failure=None):
    episode_path = directory / "episode.json"
    if not episode_path.is_file():
        return
    episode = read(episode_path)
    ledger = campaign / "native-attempts.jsonl"
    previous = ledger.read_text().splitlines() if ledger.is_file() else []
    if any(json.loads(line)["session"] == episode["session"] for line in previous):
        return
    result_path = directory / "result.json"
    error_path = directory / "error.json"
    result = read(result_path) if result_path.is_file() else None
    error = read(error_path) if error_path.is_file() else failure
    if result is None and error is None:
        return
    observed = result_path if result else error_path if error_path.is_file() else episode_path
    append(ledger, {
        "session": episode["session"], "episode": directory.name, "role": role,
        "boss": episode["boss"], "seed": episode["seed"], "outcome": result["result"] if result else "runtime_failure",
        "terminal_tick": result["tick"] if result else None, "runtime_error": error,
        "source_time_utc": datetime.fromtimestamp(observed.stat().st_mtime, timezone.utc).isoformat(),
        "time": datetime.now(timezone.utc).isoformat(),
    })


def replay_attempt(source, directory):
    episode = read(source / "episode.json")
    expected = read(source / "result.json")
    if digest((source / "native.jsonl").read_bytes()) != expected["journal_sha256"]:
        raise ValueError("Original native journal fingerprint mismatch")
    if digest((source / "build.json").read_bytes()) != digest(MANIFEST.read_bytes()):
        raise ValueError("Reproduce with the original Godot build manifest")
    directory.mkdir()
    frames = actions_from_native(source / "native.jsonl")
    if not frames or frames[0]["tick"] != 1:
        raise ValueError("Replay requires inputs starting at native tick 1")
    episode["replay"] = frames
    write_json(directory / "episode.json", episode)
    with (directory / "godot.log").open("wb") as log:
        game = spawn_game(directory, episode, log, fast=os.environ.get("CAIRNFALL_FAST_REPLAY") == "1")
        try:
            wait_view(directory, game)
            deadline = time.monotonic() + episode["tick_limit"] / 45 + 20
            while time.monotonic() < deadline:
                view = read(directory / "view.json")
                if view["result"]:
                    break
                if game.poll() is not None:
                    raise RuntimeError("Native replay exited before terminal result")
                time.sleep(0.05)
            else:
                raise RuntimeError("Native replay timed out")
            observation = view["observation"]
            checks = {"result": view["result"] == expected["result"], "tick": observation["tick"] == expected["tick"],
                      "input_sha256": view["input_sha256"] == expected["input_sha256"],
                      "boss_hp": math.isclose(observation["boss"]["hp"], expected["boss_hp"], abs_tol=0.001),
                      "player_hp": math.isclose(observation["player"]["hp"], expected["player_hp"], abs_tol=0.001),
                      "hits": observation["hits_taken"] == expected["hits"]}
            write_json(directory / "verification.json", {"source": str(source), "checks": checks, "actual": view})
            print(json.dumps(checks, sort_keys=True))
            return all(checks.values())
        finally:
            (directory / "stop").touch()
            stop(game)


def reserve_windows(native_path):
    windows = []
    for row in map(json.loads, native_path.read_text(encoding="utf-8").splitlines()):
        receipt = row.get("receipt")
        if receipt and receipt.get("status") == "completed" and receipt.get("kind") == "reserve":
            windows.append([receipt["applied_tick"], receipt["expires_tick_exclusive"]])
    return windows


def trial_attempt(source, directory, start, end, controller, fast=True):
    """Replay a finished episode's recorded inputs and overlay a controller inside [start, end]."""
    episode = read(source / "episode.json")
    expected = read(source / "result.json")
    if digest((source / "native.jsonl").read_bytes()) != expected["journal_sha256"]:
        raise ValueError("Original native journal fingerprint mismatch")
    if digest((source / "build.json").read_bytes()) != digest(MANIFEST.read_bytes()):
        raise ValueError("Trials must use the source episode's native build")
    if not (type(start) is int and type(end) is int and 1 <= start < end <= expected["tick"] and end - start <= 900):
        raise ValueError("Trial window must lie inside the source episode and span at most 900 ticks")
    directory.mkdir()
    frames = actions_from_native(source / "native.jsonl")
    episode["replay"] = frames
    episode["trial"] = {"from_tick": start, "to_tick": end, "controller": controller,
                        "reserve_windows": reserve_windows(source / "native.jsonl")}
    episode["tick_limit"] = expected["tick"] + 1
    write_json(directory / "episode.json", episode)
    with (directory / "godot.log").open("wb") as log:
        game = spawn_game(directory, episode, log, fast=fast)
        try:
            wait_view(directory, game)
            deadline = time.monotonic() + (end / 45 + 30 if not fast else 120)
            while time.monotonic() < deadline:
                view = read(directory / "view.json")
                if view["result"]:
                    break
                if game.poll() is not None:
                    raise RuntimeError("Native trial exited before its window closed")
                time.sleep(0.05)
            else:
                raise RuntimeError("Native trial timed out")
            if "SCRIPT ERROR" in (directory / "godot.log").read_text(errors="replace"):
                raise RuntimeError("Native script error during trial. See godot.log")
            obs = view["observation"]
            outcome = {"result": view["result"], "tick": obs["tick"], "player_hp": round(obs["player"]["hp"], 3),
                       "boss_hp": round(obs["boss"]["hp"], 3), "hits": obs["hits_taken"],
                       "controller_stats": view.get("controller_stats", {})}
            write_json(directory / "trial.json", outcome)
            return outcome
        finally:
            (directory / "stop").touch()
            stop(game)


def uint32(text):
    number = int(text)
    if not 0 <= number < 2**32:
        raise argparse.ArgumentTypeError("Seed must be an unsigned 32-bit integer")
    return number


def name(text):
    if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,63}", text):
        raise argparse.ArgumentTypeError("Use a unique local run name")
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    training = sub.add_parser("train")
    training.add_argument("--name", required=True, type=name)
    training.add_argument("--train-seed", required=True, type=uint32)
    training.add_argument("--tick-limit", type=int, default=TICK_LIMIT,
                          help="Per-fight native tick cap, shared by training and frozen evaluation")
    training.add_argument("--new", action="store_true", help="Fail if the campaign directory already exists")
    evaluation = sub.add_parser("evaluate")
    evaluation.add_argument("--name", required=True, type=name)
    evaluation.add_argument("--seed", required=True, type=uint32)
    replay = sub.add_parser("replay")
    replay.add_argument("attempt", type=Path)
    replay.add_argument("--name", required=True, type=name)
    trial = sub.add_parser("trial")
    trial.add_argument("attempt", type=Path)
    trial.add_argument("--name", required=True, type=name)
    trial.add_argument("--start", required=True, type=int)
    trial.add_argument("--end", required=True, type=int)
    trial.add_argument("--controller", required=True, type=Path)
    for parser_with_provider in (training, evaluation):
        parser_with_provider.add_argument("--require-injected", action="store_true")
    args = parser.parse_args()
    if args.mode == "train" and not 240 <= args.tick_limit <= 54_000:
        parser.error("The tick cap must be between 240 and 54000")
    runs = WORK / "runs"
    runs.mkdir(exist_ok=True)
    work = runs / args.name
    if args.mode in ("replay", "trial"):
        source = args.attempt.resolve()
        if runs.resolve() not in source.parents:
            parser.error("Replay input must belong to this checkout's .cairnfall/runs")
        source_build = read(source / "build.json")
        source_game = (ROOT / source_build["game_root"]).resolve()
        if WORK not in source_game.parents:
            parser.error("Replay build must belong to this checkout")
        use_build(source_game, source_game.parent / "build.json")
        if args.mode == "trial":
            print(json.dumps(trial_attempt(source, work, args.start, args.end, read(args.controller)), ensure_ascii=False))
            return 0
        return not replay_attempt(source, work)
    provider = api_environment(args.require_injected)
    work.mkdir(exist_ok=not getattr(args, "new", False))
    with exclusive(work / ".lock"):
        import campaign
        if args.mode == "train":
            if not (work / "launch.json").exists():
                write_json(work / "launch.json", {"mode": "train", "knowledge_at_start": [],
                           "credential_source": "environment_only" if args.require_injected else "launcher",
                           "started_utc": datetime.now(timezone.utc).isoformat(), "code": code_hashes()})
            trainer = campaign.Campaign(work, args.train_seed, provider, args.tick_limit)
            trainer.train(campaign.core.Learner(work / "discovery.jsonl"))
        else:
            print(json.dumps(campaign.evaluate(work, args.seed, provider), ensure_ascii=False)[:2000], flush=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (RuntimeError, ValueError, OSError) as error:
        sys.exit(str(error))
