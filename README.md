# GameAgent

[简体中文](README.zh-CN.md)

GameAgent is a local runtime that lets an LLM play games through structured adapters. The model chooses from the actions the adapter exposes. The game validates and confirms each action, and you can inspect the decision, the receipt, and the resulting state.

## Quick start

Use macOS or Linux with **Python 3.12**, **Node.js 24**, and npm. Check out the branch or tag for this README. On GitHub, you can also download it from the **Code** menu. Run the short CitySim demo from the repository root:

```sh
(cd runtime && npm ci --ignore-scripts --no-audit --no-fund)
python3.12 benchmarks/stream/run.py benchmarks/stream/scenarios/ci-short.json --mock --mock-delay 0.3
```

The scenario runs for 26 seconds and uses a local scripted model without an API key. The agent drives, replies to viewer messages, and resumes play after respawning. Look for `场景检查 6/6` (six scenario checks passed) and the path to `local/stream-*/report.json`. The report also shows targets for idle time and response latency. [CitySim scenarios and scoring](docs/stream-eval.md)

![Taxi picks up and drops off a passenger under GameAgent control](docs/media/taxi-demo.gif)

*Archived Taxi-v4 run with DeepSeek Flash. The taxi dropped off its passenger on native step 11 after 13 model requests. See episode `demo/live` in the [archive](benchmarks/data/episodes.json). Gymnasium rendered the recording. [Gymnasium license](docs/licenses/gymnasium.txt)*

## Run a game with a model

Set `GAMEAGENT_API_KEY` or `DEEPSEEK_API_KEY` in your shell. By default, GameAgent uses `deepseek-flash` at `https://api.deepseek.com`. Set `GAMEAGENT_MODEL_URL` and `GAMEAGENT_MODEL` for another endpoint that supports streaming Chat Completions and tool calls.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r examples/minigrid/requirements.txt
mkdir -p local
world=$(mktemp -d "$PWD/local/taxi.XXXXXX")
cp examples/taxi/episode.json "$world/episode.json"
GAMEAGENT_ROOT="$world" .venv/bin/python run.py --adapter taxi
```

The taxi starts on seed 11 and aims to pick up and drop off the passenger. Open a second terminal in the repository and run `python3.12 monitor.py` to inspect observations, tool calls, and game receipts at the local address it prints. Press Ctrl+C to stop each process.

| Environment | What to try |
| --- | --- |
| Taxi-v4 | Set `is_rainy` or `fickle_passenger` in a new run's [episode file](examples/taxi/episode.json) to test slips or destination changes. |
| MiniGrid | Use `--adapter doorworld` with a [world file](examples/minigrid/worlds/) copied to the fresh state directory as `episode.json`. The agent sees the full map, orientation, inventory, and available actions. |
| Sandbox | Use `--adapter sandbox` with [fixture.json](state/fixture.json) copied into a fresh state directory. The goal is to move from position 0 to 3. |
| CitySim | Run the [stream scenarios](docs/stream-eval.md) with the configured model to measure viewer interaction and recovery in simulation. |

`GAMEAGENT_ROOT` selects the game state directory. `GAMEAGENT_HOME` selects the runtime state and traces, and defaults to `data/`. Set the same `GAMEAGENT_HOME` for the runner and monitor when using a custom path. Keep the two directories separate and inside the checkout.

## Replay a run

After installing the game dependencies above, replay the Taxi episode in which the passenger changes destination:

```sh
.venv/bin/python benchmarks/replay.py --episode live-20261126/taxi-redirect-42
```

Look for `Verified 1 episodes, 10 native steps.` Omit `--episode` to verify all **62 archived episodes and 1,050 native steps**. Replay checks recorded actions against the game engine without calling a model.

In the November 26 sample, DeepSeek Flash completed all four Taxi and five MiniGrid runs. Each scenario was run once. The archive also includes earlier failures and runs that reached the step limit. [Method and results](docs/experiments.md) · [Episode index](benchmarks/data/episodes.json) · [Native transitions](benchmarks/data/native-steps.jsonl)

## Integrate a game

1. The adapter implements `observe(root)` and `act(root, intent)`, exposing the current goal, structured state, a revision, and selectable actions.
2. A [pi](https://github.com/earendil-works/pi) coding-agent session asks the model what to do. The runtime rechecks the observation, persists the intent, and dispatches it to the adapter.
3. The game supplies a receipt. A receipt can confirm success or failure, or leave the action pending until the adapter can reconcile it. An independent observer tracks changes during model calls, and per-turn traces go to SQLite.

Start with the [adapter contract](docs/adapters.md) and the [minimal sandbox adapter](adapters/sandbox.py). The [design notes](DESIGN.md) cover action ownership, recovery, and scheduling. The guides and [learning roadmap](NEXTLEVEL.md) are in Chinese.

The examples use structured state and discrete actions. CitySim is a simulation. GTA V integration is planned.

## Learning layer (experimental)

The [CAIRNFALL learning layer](experiments/cairnfall/README.md) starts with no knowledge of a real-time Godot game. It reads the source, writes GameAgent's interface and per-tick control rules, tests changes with paired replays of its own games, and freezes a version for acceptance on sealed seeds. The page explains which parts the learner wrote and which parts of the framework were designed by people. Results and run data will be published separately.

## Verify changes

Run these commands from the repository root after installing both sets of dependencies:

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/test_*.mjs
.venv/bin/python benchmarks/replay.py
```

[GitHub Actions](https://github.com/JunyeZzzz/gameagent/actions/workflows/verify.yml) checks the quick start with the local CitySim fixture, runs both test suites, and verifies the native replay on Ubuntu.

See [Contributing](CONTRIBUTING.md) for reproducible bug reports and pull requests, and [Security](SECURITY.md) for vulnerability reporting.

## License

GameAgent is licensed under the [Apache License 2.0](LICENSE). Its conversation loop runs on pi (`@earendil-works/pi-coding-agent`, MIT, by Mario Zechner), installed from npm. See the [third-party notice](docs/licenses/pi-coding-agent.md). The recorded Taxi demo uses Gymnasium, whose [license notice](docs/licenses/gymnasium.txt) is included separately.
