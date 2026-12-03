"""Run a command under a macOS sandbox profile that limits user-data reads to the workspace and the original game.

Before the command starts, a probe proves that every --deny-probe file is unreadable and that the original game is
not writable; the profile and probe results are written to --evidence. With --official-flash the GameAgent
DeepSeek credential is read here, outside the sandbox, and passed to the command through its environment only.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


SANDBOX = "/usr/bin/sandbox-exec"
PROBE = """
from pathlib import Path
import sys

readable, inaccessible = map(int, sys.argv[1:3])
allowed = sys.argv[3:3 + readable]
denied = sys.argv[3 + readable:3 + readable + inaccessible]
for name in allowed:
    with Path(name).open("rb") as file:
        file.read(1)
for name in denied:
    try:
        with Path(name).open("rb") as file:
            file.read(1)
    except PermissionError:
        continue
    raise RuntimeError("Historical input is readable: " + name)
try:
    with Path(allowed[0]).open("r+b"):
        pass
except PermissionError:
    pass
else:
    raise RuntimeError("Original game is writable")
"""


def within(path, parent):
    return path == parent or parent in path.parents


def profile(workspace, game):
    if within(workspace, game) or within(game, workspace):
        raise ValueError("Use separate workspace and original game roots")
    private_roots = {Path.home().resolve(), Path("/private/tmp").resolve(), Path(tempfile.gettempdir()).resolve()}
    read_allow = (workspace, game)
    ancestors = {parent for allowed in read_allow for parent in allowed.parents
                 if any(within(parent, private) for private in private_roots)}
    rules = ["(version 1)", "(allow default)"]
    for private in sorted(private_roots):
        for operations, allowed in (("file-read*", read_allow), ("file-write*", (workspace,))):
            exceptions = [
                f"(require-not (subpath {json.dumps(str(path))}))"
                for path in allowed if within(path, private)
            ]
            if operations == "file-read*":
                exceptions.extend(f"(require-not (literal {json.dumps(str(path))}))"
                                  for path in sorted(ancestors) if within(path, private))
            rules.append(f"(deny {operations} (require-all (subpath {json.dumps(str(private))}) "
                         + " ".join(exceptions) + "))")
    # Dynamic runtimes need lstat on the parents of an allowed path; directory contents remain private.
    rules.extend(f"(deny file-read-data (literal {json.dumps(str(path))}))" for path in sorted(ancestors))
    rules.append(f"(deny file-write* (subpath {json.dumps(str(game))}))")
    rules.append(f"(deny file-read* (subpath {json.dumps(str(workspace / '.git'))}))")
    return "\n".join(rules) + "\n"


def official_model():
    config = Path(os.environ.get("GAMEAGENT_PI_CONFIG", Path.home() / ".pi" / "agent"))
    provider_id = "deepseek-official"
    definition = json.loads((config / "models.json").read_text())["providers"][provider_id]
    credential = json.loads((config / "auth.json").read_text())[provider_id]
    if isinstance(credential, list):
        credential = next(item for item in credential if item.get("type") == "api_key")
    base_url = definition["baseUrl"].rstrip("/")
    url = urlsplit(base_url)
    if ((url.scheme, url.netloc, url.path, url.query, url.fragment)
            not in {("https", "api.deepseek.com", "", "", ""), ("https", "api.deepseek.com", "/v1", "", "")}
            or "deepseek-flash" not in {model["id"] for model in definition["models"]}
            or credential.get("type") != "api_key" or not credential.get("key")):
        raise ValueError("Expected configured official Flash credentials")
    return {
        "GAMEAGENT_MODEL": "deepseek-flash", "GAMEAGENT_MODEL_URL": base_url,
        "GAMEAGENT_API_KEY": credential["key"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--game", required=True, type=Path)
    parser.add_argument("--deny-probe", required=True, action="append", type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--official-flash", action="store_true")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    workspace, game = (p.resolve(strict=True) for p in (options.workspace, options.game))
    denied = [path.resolve(strict=True) for path in options.deny_probe]
    readable = [game / "project.godot", workspace / "run.py"]
    applied = profile(workspace, game)
    boundary = [SANDBOX, "-p", applied]
    allowed_tmp = workspace / ".isolated-tmp"
    allowed_tmp.mkdir(exist_ok=True)
    env = {**os.environ, "TMPDIR": str(allowed_tmp), "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("GAMEAGENT_API_KEY", None)
    env.pop("DEEPSEEK_API_KEY", None)
    subprocess.run(
        [*boundary, sys.executable, "-B", "-c", PROBE, str(len(readable)),
         str(len(denied)), *map(str, readable), *map(str, denied)],
        cwd=workspace, env=env, check=True,
    )
    evidence = {
        "workspace": str(workspace), "original_game": str(game),
        "profile_sha256": sha256(applied.encode()).hexdigest(), "profile": applied,
        "probes": {"readable": list(map(str, readable)), "denied": list(map(str, denied)),
                   "original_write_denied": True},
        "decision": {
            "commitment": "A learner process sees only the nominated user data roots and cannot modify the original game.",
            "assumption": "Relevant historical artifacts reside in the denied user workspace or temporary roots.",
            "tradeoff": "The system toolchain remains available. This probe checks filesystem access; provenance must also verify model inputs and the fresh run state.",
            "revisit": "Report and correct any new launcher dependency outside those roots before a measured run.",
        },
    }
    with options.evidence.open("x") as stream:
        json.dump(evidence, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print("Verified learner filesystem boundary:", evidence["profile_sha256"][:16], flush=True)
    command = options.command
    if command and command[0] == "--":
        command = command[1:]
    if command:
        if options.official_flash:
            env.update(official_model())
        raise SystemExit(subprocess.run([*boundary, *command], cwd=workspace, env=env).returncode)


if __name__ == "__main__":
    main()
