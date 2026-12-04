# Learning from measured game effects

GameAgent's `run.py` works independently. The learning loop reviews a completed episode, then asks a separate model to choose an observation it can reproduce, a pair of actions, a measurable fact, and a prediction. The game runner returns both arms' state and receipts. The reviewer records `supported`, `refuted`, or `unknown` from those results.

The loop takes a model client and a fork-and-execute callback. It only receives the episode's GameAgent observations and action receipts plus, when enabled, a catalog of its own measured checks. Model prompts, model reasoning and archived games are outside the evidence input. A catalog entry exposes the case ID and measured field. The learner chooses whether to retrieve its experiment and result.

## Run the Sandbox benchmark

Install the GameAgent runtime dependencies and set `GAMEAGENT_API_KEY` or `DEEPSEEK_API_KEY`. From the checkout root, run these commands with new output paths.

```sh
python3.12 benchmarks/learning_sandbox.py local/check-a --fresh 2 -1
python3.12 benchmarks/learning_sandbox.py local/check-b --fresh -2 1 --reuse-from local/check-a
```

Each run starts a new GameAgent game, saves its initial fixture and collects the SQLite trace. The benchmark runs the learner's chosen comparison in two cloned worlds. The learner's second run can request the first run's measured check if it exists. Inspect `learning/input.json`, `learning/proposal.json`, `learning/feedback.json` and, when requested, `learning/lookup.json` inside each run directory.

The Sandbox measures a single action in a world with no background movement. For a game that moves between observations, the adapter must supply a reproducible start and define when both arms are observed. An action accepted by the engine stays unverified until the matching completion appears in the observation.
