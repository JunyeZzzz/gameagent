# GameAgent

[English](README.md)

GameAgent 是一个通过结构化适配器让 LLM 玩游戏的本地运行时。模型从适配器给出的动作里选择，游戏负责校验并确认结果。你可以逐轮查看模型决策、游戏回执和实际状态变化。

## 快速开始

在 macOS 或 Linux 上准备 **Python 3.12**、**Node.js 24** 和 npm。检出本页所在的分支或标签，也可以从 GitHub 的 **Code** 菜单下载。进入仓库根目录后运行 CitySim 短演示：

```sh
(cd runtime && npm ci --ignore-scripts --no-audit --no-fund)
python3.12 benchmarks/stream/run.py benchmarks/stream/scenarios/ci-short.json --mock --mock-delay 0.3
```

场景运行 26 秒，使用本机脚本模型，无需 API 密钥。Agent 会开车、回复观众留言，并在重生后恢复游玩。终端预期显示 `场景检查 6/6`，并打印 `local/stream-*/report.json` 的实际路径。报告还会列出空闲率、回复延迟等指标及目标。[CitySim 场景与评分](docs/stream-eval.md)

![GameAgent 在 Taxi-v4 中接客并送达](docs/media/taxi-demo.gif)

*归档中的 Taxi-v4 实测。DeepSeek Flash 在第 11 个原生动作送达乘客，全程 13 次模型请求。对应[归档](benchmarks/data/episodes.json)中的 `demo/live`，画面由 Gymnasium 渲染。[Gymnasium 许可](docs/licenses/gymnasium.txt)*

## 使用真实模型游玩

在终端设置 `GAMEAGENT_API_KEY` 或 `DEEPSEEK_API_KEY`。默认服务为 `https://api.deepseek.com`，模型为 `deepseek-flash`。使用其他支持流式 Chat Completions 和工具调用的服务时，可设置 `GAMEAGENT_MODEL_URL` 和 `GAMEAGENT_MODEL`。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r examples/minigrid/requirements.txt
mkdir -p local
world=$(mktemp -d "$PWD/local/taxi.XXXXXX")
cp examples/taxi/episode.json "$world/episode.json"
GAMEAGENT_ROOT="$world" .venv/bin/python run.py --adapter taxi
```

Taxi 从 seed 11 出发，目标是接客并送达。另开终端，在仓库根目录运行 `python3.12 monitor.py`，打开它打印的本机地址，可以查看观察、工具调用和游戏回执。按 Ctrl+C 停止各进程。

| 环境 | 可以尝试 |
| --- | --- |
| Taxi-v4 | 在新一局的[配置](examples/taxi/episode.json)中设置 `is_rainy` 或 `fickle_passenger`，测试打滑或途中改目的地。 |
| MiniGrid | 把[关卡文件](examples/minigrid/worlds/)复制到新状态目录并命名为 `episode.json`，用 `--adapter doorworld` 启动。模型可见全图、朝向、背包和当前候选。 |
| Sandbox | 把 [fixture.json](state/fixture.json) 复制到新状态目录，用 `--adapter sandbox` 启动。目标是从位置 0 走到位置 3。 |
| CitySim | 用配置好的真实模型运行[直播场景](docs/stream-eval.md)，在仿真中测量观众互动和重生恢复。 |

`GAMEAGENT_ROOT` 指定游戏状态目录，`GAMEAGENT_HOME` 指定运行数据和轨迹目录，默认为 `data/`。使用自定义路径时，运行器和监控器要设置相同的 `GAMEAGENT_HOME`。两个目录都在仓库内，且不能互相包含。

## 回放一局

安装上面的游戏依赖后，可以回放 Taxi 乘客途中改目的地的那一局：

```sh
.venv/bin/python benchmarks/replay.py --episode live-20261126/taxi-redirect-42
```

预期末行显示 `Verified 1 episodes, 10 native steps.`。省略 `--episode` 可验证全部 **62 局、1,050 个原生动作**。回放把已记录的动作交给原生游戏引擎逐步核对，无需调用模型。

11 月 26 日的实测中，DeepSeek Flash 完成了 4 局 Taxi 和 5 局 MiniGrid。每个场景各跑一局，归档也保留了早期失败和达到步数上限的记录。[实验方法与结果](docs/experiments.md) · [逐局索引](benchmarks/data/episodes.json) · [原生状态转移](benchmarks/data/native-steps.jsonl)

## 接入新游戏

1. 适配器实现 `observe(root)` 和 `act(root, intent)`，提供目标、结构化现场、观察版本和可提交动作。
2. [pi](https://github.com/earendil-works/pi) 编程代理会话让模型选择下一步。运行时复核现场，持久化意图并交给适配器执行。
3. 由游戏回执确认成功或失败。结果暂时未知时，保留待核实意图，等待适配器对账。模型推理期间，独立观察进程继续采样，每轮轨迹写入 SQLite。

从[适配器接口](docs/adapters.md)和[最小沙盒适配器](adapters/sandbox.py)开始。[架构设计](DESIGN.zh-CN.md)说明动作所有权、恢复和调度，[学习路线图](NEXTLEVEL.md)记录后续实验。

当前示例使用结构化观察和离散动作。CitySim 为仿真环境，GTA V 接入仍在规划阶段。

## 学习层（实验）

[CAIRNFALL 学习层](experiments/cairnfall/README.zh-CN.md)从对一个实时 Godot 游戏一无所知开始：它阅读游戏源码，编写 GameAgent 的接口和逐帧控制规则，用自己对局的配对回放来检验改动，最后冻结一个版本，在封存种子上验收。页面里说明了哪些是学习层自己写的，哪些是人设计的框架。结果和对局数据会另行发布。

## 验证改动

安装上述两组依赖后，在仓库根目录运行：

```sh
.venv/bin/python -m unittest discover -s tests -v
node --test tests/test_*.mjs
.venv/bin/python benchmarks/replay.py
```

[GitHub Actions](https://github.com/JunyeZzzz/gameagent/actions/workflows/verify.yml) 在 Ubuntu 上用本机 CitySim 脚本模型检查快速开始，运行两组测试，并核对原生回放。

[贡献指南](CONTRIBUTING.md)说明如何提交可复现的问题和改动，[安全报告说明](SECURITY.md)提供漏洞报告入口。

## 许可证

GameAgent 采用 [Apache License 2.0](LICENSE)。它的对话循环基于 pi（`@earendil-works/pi-coding-agent`，MIT 许可，作者 Mario Zechner），通过 npm 安装，见[第三方声明](docs/licenses/pi-coding-agent.md)。Taxi 演示使用 Gymnasium，仓库保留了对应的[许可证声明](docs/licenses/gymnasium.txt)。
