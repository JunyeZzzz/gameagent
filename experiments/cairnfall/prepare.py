"""Build the isolated CAIRNFALL project used by the experiment."""
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
WORK = ROOT / ".cairnfall"
# The original game checkout is never modified; every build is an rsync copy under WORK.
SOURCE = Path(os.environ.get("CAIRNFALL_GAME", ROOT.parent / "CAIRNFALL-game-only")).expanduser()
GODOT = Path(os.environ.get("CAIRNFALL_GODOT", WORK / "tools/Godot.app/Contents/MacOS/Godot")).expanduser()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def game_files(root):
    paths = []
    for entry in sorted(root.iterdir()):
        if entry.name in {".git", ".godot", ".DS_Store"}:
            continue
        paths.extend(sorted(entry.rglob("*")) if entry.is_dir() else [entry])
    return {path.relative_to(root).as_posix(): digest(path.read_bytes()) for path in paths if path.is_file()}


def replace_once(file, old, new):
    text = file.read_text()
    if text.count(old) != 1:
        raise ValueError(f"Unexpected source for the isolated build: {file.name} {old!r}")
    file.write_text(text.replace(old, new))


def prepare(game, manifest, bridge, apply_mode, host):
    game.mkdir(parents=True, exist_ok=True)
    source_files = game_files(SOURCE)
    tool_env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "LC_CTYPE") if key in os.environ}
    subprocess.run(["rsync", "-a", "--delete", "--exclude=.git", "--exclude=.godot", "--exclude=.DS_Store",
                    str(SOURCE) + "/", str(game)], check=True, env=tool_env)
    apply_mode(game)
    shutil.copyfile(bridge, game / "experiment_binding.gd")
    shutil.copyfile(host, game / "experiment_native.gd")
    portable = GODOT.with_name("_sc_")
    if not portable.is_file():
        portable.touch()
    with (manifest.parent / "import.log").open("wb") as output:
        subprocess.run([str(GODOT), "--headless", "--path", str(game), "--log-file",
                        str(manifest.parent / "editor-engine.log"), "--import"], stdout=output, stderr=subprocess.STDOUT,
                       check=True, timeout=180, env=tool_env)
    if not (game / ".godot/global_script_class_cache.cfg").is_file():
        raise RuntimeError("Godot import did not produce the script class cache")
    result = {
        "format": 1, "game_root": str(game.relative_to(ROOT)),
        "original_files": source_files, "build_files": game_files(game),
        "godot_version": subprocess.check_output([str(GODOT), "--version"], text=True, env=tool_env).strip(),
        "godot_binary_sha256": digest(GODOT.read_bytes()),
        "gameagent_baseline": os.environ.get("GAMEAGENT_BASELINE_REVISION"),
        "conditions": {"class": "warden", "real_players": 1, "allied_ai": 0, "time_scale": 0.75,
                       "wall_physics_hz": 45, "game_physics_hz": 60, "tier": "wayfarer"},
    }
    manifest.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(manifest, result["godot_version"], len(source_files), "source inputs", flush=True)

