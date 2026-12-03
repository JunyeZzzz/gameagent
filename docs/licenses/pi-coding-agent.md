# Third-party notice: pi

GameAgent's conversation loop runs on the pi coding agent:

- Package: `@earendil-works/pi-coding-agent` (pinned in [runtime/package-lock.json](../../runtime/package-lock.json))
- Source: https://github.com/earendil-works/pi (`packages/coding-agent`)
- Author: Mario Zechner
- License: MIT, as declared in the package metadata

The package is installed from npm into `runtime/node_modules` and is not copied into this repository. GameAgent starts it as an RPC session (`runtime/persistent_gameagent.py`) and registers its game tools as a pi extension (`runtime/game-tools.mjs`). The license text and copyright notice are in the upstream repository.
