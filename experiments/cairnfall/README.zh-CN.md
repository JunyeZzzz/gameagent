# CAIRNFALL 学习层（实验）

[English](README.md)

这个实验要回答的问题是：一个从空知识起步的学习层，只靠自己的对局和实验，能否让 GameAgent 打赢一个陌生的实时游戏。游戏是原版 CAIRNFALL（Godot 4.7）的 Boss 阶梯：共十个 Boss，单人，职业 Warden，难度 Wayfarer，0.75 倍速。对局通过 GameAgent 的适配器和运行时进行，游戏本身不做任何改动。

参与的两个模型：

| 角色 | 模型 | 职责 |
| --- | --- | --- |
| 学习层 | OpenAI `gpt-6.2-astra`，推理档位 high | 读游戏源码，写游戏接口、逐帧控制规则和给 GameAgent 的提示；安排实验；决定何时进入下一关、何时冻结 |
| GameAgent | DeepSeek `deepseek-flash` | 通过适配器实时打每一局，大约每 2 秒做一次决定 |

## 工作方式

框架只提供通用的执行机制。所有和 CAIRNFALL 有关的内容都由学习层编写。

1. **接口（绑定）。** 学习层阅读原版源码片段，写出 `experiment_binding.gd`，决定 GameAgent 能看到什么、能做哪些动作。接口要通过三项检查：编译、一局原生试运，以及契约检查（必需字段齐全，不能读写文件，不能改伤害或血量）。之后学习层可以修订接口，修订次数计入预算。
2. **逐帧规则。** 学习层用一种小型规则语言编写控制器，宿主每个游戏帧求值一次。
   - 条件可以引用快照里的任意字段，可以使用白名单内的数学函数，也可以用 `for_each` 逐项遍历危险区这类数组。
   - 规则控制四个通道：移动、翻滚、瞄准和出手。
   - **出手（攻击、反击、技能）只有在 GameAgent 选了预约（`reserve_30` / `reserve_90`）、并且仍在有效期内时才会生效。** 所以打不打由 GameAgent 决定，什么时候打由规则决定。
3. **提示和指引。** 学习层最多可以给 GameAgent 写 6 句指引，还可以写提示规则：条件成立时，推荐的动作会出现在 GameAgent 的观测里。
4. **配对回放试验。** 学习层挑一局已经打完的对局，选一个不超过 900 帧的窗口。两支都先回放原局输入到窗口起点，然后分别用当前规则和候选规则继续打完窗口。
   - 按固定 60 帧加速运行，每次约 5 秒。
   - 玩家受到的伤害可以逐帧复现。
   - Boss 血量会因为引擎的命中判定差 1 到 4 下普通攻击，试验结果里会注明这一点。

**训练流程**
- 每局之后，学习层可以：读取最多 3 个窗口的原生记录、做试验、更新控制器、修订接口、重打本关或进入下一关。
- 预算：对局 90 局，试验 260 次，接口修订 8 次，每关最多 16 局。
- 在最后一关选择「进入下一关」就表示结束训练。之后学习层从实际打过的版本里选一个冻结，写入只读的 `freeze.json`，附带它的 sha256 和全部代码的哈希。
- 验收时，用学习层从未见过的封存种子来打这个冻结版本。

### 哪些是学习层学的，哪些是人设计的

为了正确理解结果，需要分清这一点：

- **学习层从零学会的：** 接口、每一条控制规则、每一句提示和指引、做哪些试验、何时进入下一关、何时冻结。规则语言的说明里没有示例规则，也没有提到任何 Boss 招式。
- **人设计的：** 框架本身。逐帧规则引擎、出手需要预约、配对回放试验，这些设计有两个来源：
  - 早先的一个版本里，学习层只能调 5 个参数，结果一局都没赢；
  - 更早的人工控制器采用了「GameAgent 预约、执行器出手」的结构。

  这个框架里本身就带着一个判断：每 2 秒才做一次决定的模型来不及躲招。这个判断不是学习层发现的，但学习层找到并用好了相应的工具。
- **GameAgent 的角色：** 训练出来的 GameAgent 大部分时间只是在续约 `reserve_90`，具体每一帧怎么打由学习层的规则决定。所以结果应该理解为「学习层写出了一个能赢的控制器，由 GameAgent 授权出手」，而不是「GameAgent 自己的判断变强了」。

## 隔离

`sandbox.py` 用 macOS 的 `sandbox-exec` 运行训练：
- 用户数据里只能读取本仓库和原版游戏，原版游戏只读不可写。
- 启动前先做探测，证明每个 `--deny` 文件都读不到，并把沙箱配置和探测结果写到 `.cairnfall/evidence/`。

学习层是通过 API 调用的模型，只能看到框架发给它的内容：固定的任务说明，以及它自己对局的原生回执。

## 运行

**环境要求**
- macOS，Python 3.9 或更高；
- Node.js 24，并按主 README 装好 `runtime/` 的依赖；
- 一份原版 CAIRNFALL 代码；
- 把 Godot 4.7 复制到 `.cairnfall/tools/Godot.app`，或用 `CAIRNFALL_GODOT` 指定。请放一份自己的副本：构建时会把这个二进制所在的目录标记为自包含。

**凭据**
- 学习层的密钥从 `CAIRNFALL_LEARNER_OPENAI_API_KEY` 读取，或者从名为 `cairnfall-learner-openai` 的 macOS 钥匙串项读取。
- GameAgent 用的 DeepSeek 密钥来自本机 pi 配置里的 `deepseek-official` 一项（`~/.pi/agent`，也可以用 `GAMEAGENT_PI_CONFIG` 指定）。
- 密钥只传给子进程，不会写进运行目录。

```sh
security add-generic-password -a "$USER" -s cairnfall-learner-openai -w
python3 experiments/cairnfall/launch.py train --name first-run --train-seed 2026120302 \
  --game ~/CAIRNFALL-game-only --deny ~/results-the-learner-must-not-see.json
```

再次启动时，训练会从 `.cairnfall/runs/<name>/campaign-state.json` 接着跑。

**验收一个冻结的跑次：** 在冻结之前，先公布种子文件 `{"seeds": [...], "salt": "..."}` 的 sha256，然后运行：

```sh
python3 experiments/cairnfall/launch.py accept --name first-run --game ~/CAIRNFALL-game-only \
  --deny ~/results-the-learner-must-not-see.json --seeds round1.json --commitment <sha256>
```

每个种子只打一局。运行失败的种子可以重跑一次，再失败记为负。结果写在 `.cairnfall/runs/<name>/acceptance.jsonl`。`run.py trial` 和 `run.py replay` 可以根据记录的输入复现单次试验或单局对局。

## 文件

| 文件 | 用途 |
| --- | --- |
| `launch.py` | 在沙箱里启动训练和验收 |
| `sandbox.py` | macOS 沙箱配置、不可读探测和凭据传递 |
| `run.py` | 对局驱动、学习层客户端、输入审计、回放和试验 |
| `campaign.py` | 训练流程、规则语言校验、预算、冻结 |
| `discover.py` | 读源码，生成或修订接口 |
| `prepare.py` | 为原版游戏构建一份隔离的副本 |
| `host.gd` | 原生宿主：信箱、规则引擎、预约、提示、回放 |

## 结果

首次从零运行的结果和对局数据会另行发布。

注意：早先的人工控制器是在一个改过规则的单挑构建上评测的，Boss 血量和伤害规则都和原版不同。所以那些成绩不能直接和本实验的结果比较。

## 致谢

GameAgent 的对话循环基于 [pi](https://github.com/earendil-works/pi)（`@earendil-works/pi-coding-agent`，MIT 许可，作者 Mario Zechner），通过 npm 安装。见[第三方声明](../../docs/licenses/pi-coding-agent.md)。
