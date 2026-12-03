# CAIRNFALL learning layer (experimental)

[简体中文](README.zh-CN.md)

This experiment asks whether a learning layer, starting with no knowledge, can make GameAgent win an unfamiliar real-time game using only its own games and experiments. The game is the original CAIRNFALL (Godot 4.7) boss ladder: ten bosses, solo, Warden class, Wayfarer tier, 0.75 speed. It is played through GameAgent's adapter and runtime, unchanged.

Two models take part:

| Role | Model | What it does |
| --- | --- | --- |
| Learning layer | OpenAI `gpt-6.2-astra`, reasoning effort high | Reads the game source, writes the game interface, the per-tick control rules and GameAgent's hints, runs experiments, decides when to advance and when to freeze. |
| GameAgent | DeepSeek `deepseek-flash` | Plays each game in real time through the adapter, about one decision every two seconds. |

## How it works

The harness supplies generic machinery. Everything specific to CAIRNFALL is written by the learning layer.

1. **Interface (binding).** The learner reads excerpts of the original source and writes `experiment_binding.gd`: what GameAgent observes and which actions it can take. A binding must compile, pass a native probe game and a contract check (required fields, no file access, no changes to damage or health). The learner may revise it later; revisions count against a budget.
2. **Per-tick rules.** The learner writes a controller in a small rule language. The host evaluates it every game tick. Conditions may use any snapshot field, a whitelist of math functions, and `for_each` over arrays such as hazards. Rules drive four channels: move, dodge, aim and offense. **Offense (attack, counter, skills) only takes effect while GameAgent holds a reservation** (`reserve_30` / `reserve_90`). GameAgent therefore owns the decision to fight, and the rules own the timing.
3. **Hints and guidance.** Up to six short lines for GameAgent, plus hint rules whose recommended action appears in GameAgent's observation when their condition holds.
4. **Paired replay trials.** The learner picks a finished game and a window of up to 900 ticks. Two branches replay the recorded inputs to the window start, then continue with the current and the candidate rules. Each trial takes about five seconds at fixed 60 fps. Player damage replays exactly. Boss HP can differ by one to four basic hits because of the engine's hit detection, and trial results say so.

After each game the learner may inspect up to three windows of native records, run trials, update the controller, revise the binding, replay the level, or advance. Budgets: 90 games, 260 trials, 8 binding revisions, 16 games per level. On the last level, `advance` ends training. The learner then freezes one version it has actually played (`freeze.json`, read-only, with its sha256 and the hashes of all code). Acceptance plays the frozen version on sealed seeds that the learner never saw.

### What the learner did and what people designed

To read results correctly:

- **Learned from empty:** the binding, every control rule, hint and guidance line, the choice of trials, when to advance and when to freeze. The rule-language description contains no example rules and names no boss moves.
- **Designed by people:** the framework itself. The per-tick rule engine, the reservation gate on offense and the paired trials came from two sources: an earlier version where the learner could only tune five parameters and lost every game, and the structure of an earlier hand-built controller ("GameAgent reserves, an executor strikes"). The framework encodes the idea that a model deciding every two seconds is too slow to dodge. The learner did not invent that idea, but it found and used the tools for it.
- **GameAgent's share:** in practice the trained GameAgent mostly renews `reserve_90`; the learner's rules do the moment-to-moment play. Read a result as "the learner wrote a controller that wins, gated by GameAgent", not as "GameAgent's own judgment improved".

## Isolation

`sandbox.py` runs training under a macOS `sandbox-exec` profile. Reads from user data are limited to this checkout and the original game, and the original game is read-only. Before launch, a probe proves that each `--deny` file cannot be read, and writes the profile and probe results to `.cairnfall/evidence/`. The learner is an API model: it sees only the packets the harness sends, and those contain only the fixed task text and native receipts from its own games.

## Run it

Requirements: macOS, Python 3.9+, Node.js 24 with `runtime/` installed (see the main README), an original CAIRNFALL checkout, and Godot 4.7 copied to `.cairnfall/tools/Godot.app` (or set `CAIRNFALL_GODOT`). Keep your own copy in `.cairnfall/tools`: the build step marks the binary's folder as self-contained.

Credentials: the learner key comes from `CAIRNFALL_LEARNER_OPENAI_API_KEY` or a macOS Keychain item named `cairnfall-learner-openai`. The DeepSeek key for GameAgent comes from the `deepseek-official` entry of the local pi configuration (`~/.pi/agent`, or `GAMEAGENT_PI_CONFIG`). Keys are passed only to child processes and are never written to the run folders.

```sh
security add-generic-password -a "$USER" -s cairnfall-learner-openai -w
python3 experiments/cairnfall/launch.py train --name first-run --train-seed 2026120302 \
  --game ~/CAIRNFALL-game-only --deny ~/results-the-learner-must-not-see.json
```

Training resumes from `.cairnfall/runs/<name>/campaign-state.json` if relaunched. To accept a frozen campaign, publish the sha256 of a seed file `{"seeds": [...], "salt": "..."}` before the freeze, then:

```sh
python3 experiments/cairnfall/launch.py accept --name first-run --game ~/CAIRNFALL-game-only \
  --deny ~/results-the-learner-must-not-see.json --seeds round1.json --commitment <sha256>
```

Each seed is played once. A runtime failure is retried once on the same seed, and a second failure counts as a loss. Results go to `.cairnfall/runs/<name>/acceptance.jsonl`. `run.py trial` and `run.py replay` reproduce a single trial or game from its recorded inputs.

## Files

| File | Purpose |
| --- | --- |
| `launch.py` | Sandboxed training and acceptance launcher |
| `sandbox.py` | macOS sandbox profile, deny probes and credential handoff |
| `run.py` | Game driver, learner client, input audit, replay and trials |
| `campaign.py` | Campaign loop, rule-language validator, budgets, freeze |
| `discover.py` | Source reading and binding generation or revision |
| `prepare.py` | Builds an isolated copy of the original game |
| `host.gd` | Native host: mailbox, rule engine, reservations, hints, replay |

## Results

Results and run data from the first empty-start run will be published separately. Earlier hand-built controllers were evaluated on a modified duel build of the game (boss HP and damage rules changed), not on the original. Their scores are therefore not directly comparable with results from this experiment.

## Credits

GameAgent's conversation loop runs on [pi](https://github.com/earendil-works/pi) (`@earendil-works/pi-coding-agent`, MIT, by Mario Zechner), installed from npm. See the [third-party notice](../../docs/licenses/pi-coding-agent.md).
