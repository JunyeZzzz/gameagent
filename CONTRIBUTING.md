# Contributing to GameAgent

Issues and pull requests are welcome in English or Chinese. For a reproducible bug, include the commit, Python and Node versions, the adapter and seed (if applicable), the command, and what the game actually returned. Share a small, sanitized excerpt when a receipt or trace helps explain the issue.

## Build and verify

Follow the [README](README.md) to install the runtime and game dependencies. Run the commands under **Verify changes** before submitting a pull request. CI checks the bilingual quick start against the scripted CitySim run and replays the archived native actions. These checks use local fixtures.

| Area | Start here |
| --- | --- |
| New game or adapter | [Adapter contract](docs/adapters.md) and [sandbox example](adapters/sandbox.py) |
| Scheduling, action ownership, or recovery | [Runtime design](DESIGN.md) |
| Evaluation or a reported play result | [Experiment protocol and replay](docs/experiments.md) |

Describe the behavior change, how you verified it, and any known limits. For adapter or runtime changes, show the game receipt or state that confirms the result. For new evaluation results, include the commit, seed, model or fixture, and a replayable trace when available. Update both README files when changing commands or supported examples.

See [Security](SECURITY.md) for reporting vulnerabilities. Project contributions are governed by the [Apache License 2.0](LICENSE).
