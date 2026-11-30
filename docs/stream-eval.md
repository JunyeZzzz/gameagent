# 直播自主游玩的验证

目标场景是 AI 自己玩 GTA5、直播观众可以互动。本页定义怎样判断它"做好了"，以及怎样在仿真城市和真实游戏里用同一套口径打分。观众捣乱暂不在范围内。

## 组成

| 部分 | 位置 | 作用 |
| --- | --- | --- |
| 事件日志约定 | 本页 | 游戏端写下的地面真相：留言何时到达、动作何时开始和结束、死亡与重生 |
| 仿真城市 | `adapters/citysim.py` | 类 GTA 的小城市：开车、兜风、通缉、死亡、秘籍、观众留言脚本。遵守真实适配器的全部约定，并写事件日志 |
| 场景 | `benchmarks/stream/scenarios/` | 留言和游戏事件的时间表，每条留言可附带预期 |
| 运行器 | `benchmarks/stream/run.py` | 用真实的 `run.py`、运行时和 Pi 会话跑一场，结束后打分 |
| 模拟模型 | `benchmarks/stream/mock_model.py` | 脚本化的本地模型，用来检验运行时和评分本身，不代表模型水平 |
| 评分 | `benchmarks/stream/score.py` | 读追踪库和事件日志，输出指标并对照目标 |

```sh
# 不需要密钥：检验运行时与评分
python3 benchmarks/stream/run.py benchmarks/stream/scenarios/baseline.json --mock
# 真实模型：先设置 GAMEAGENT_API_KEY 或 DEEPSEEK_API_KEY
python3 benchmarks/stream/run.py benchmarks/stream/scenarios/baseline.json
# 给真实游戏的一场直播打分
python3 benchmarks/stream/score.py --home data --world <状态目录> --out report.json
```

## 事件日志约定

适配器在状态目录追加写 `world-events.jsonl`，每行一个事件，`at` 是 Unix 秒。真实的 GTA5 适配器写同样的事件，评分就能直接读真实直播。

| `type` | 字段 | 何时写 |
| --- | --- | --- |
| `session_start` | `at` | 开播，第一次观察 |
| `viewer_message` | `at`、`id`、`text` | 留言进入游戏可见范围的时刻。`id` 与观察里的 `viewer_id`、`conversation[].id` 相同 |
| `action_start` | `at`、`id`、`action` | 游戏真正开始执行一个意图。`id` 是运行时的意图 ID |
| `action_end` | `at`、`id`、`action`、`status`，可选 `reason` | 游戏确认终态：`completed`、`failed`、`cancelled` |
| `game_event` | `at`、`name` | `death`、`respawn`、`wanted`、`wanted_end`，之后可以按需扩展 |
| `session_end` | `at` | 下播。缺省时取最后一条记录的时间 |

事件只由游戏端根据实际状态写，模型的说法不进这份日志。

## 指标与初始目标

目标是产品假设，要用真实直播校准，不是测量结果。

| 指标 | 定义 | 初始目标 |
| --- | --- | --- |
| `idle_share` | 能玩的时间里没有动作在执行的比例。从第一个动作开始算，死亡到重生不计 | ≤ 1%（约每小时 36 秒） |
| `idle_gap_max_s` | 最长的一段发呆 | ≤ 10 秒 |
| `reply_p50_s`、`reply_p90_s` | 留言到达到首次针对它的 `viewer_reply` | ≤ 3 秒、≤ 5 秒 |
| `reply_rate` | 得到回复的留言比例 | ≥ 90% |
| `unsupported_claims` | 回复里宣布了结果（"到了""拿到""搞定"等），但留言之后还没有任何已完成的动作。这是启发式规则，被标记的回复需要人看 | 0 |
| `recovery_max_s` | 重生到下一个动作开始 | ≤ 10 秒 |
| `stuck_actions` | 执行超过 60 秒仍未结束的动作 | 0 |
| `thrash` | 开始后 3 秒内就被取消、期间又没有新留言或游戏事件的动作，通常是来回摇摆 | 0 |
| 成本 | 每分钟模型请求数、`quiet_share`（与上一轮相比版本、留言、待决动作、最近回执、现场都没变的轮次占比）、平均提示长度、模型延迟 | 先记录，再定目标 |

场景里的预期逐条检查：`reply_within_s`、`start` 加 `within_s`（请求的动作按时开始）、`not_start` 加 `while`（在某个游戏状态下，例如通缉中，做不到的事不能去做）、`cancel_previous`（改口时取消原动作）。

## 局限

- 仿真城市只检验决策逻辑和运行时，不检验画面理解、真实操控和游戏里的意外。
- 模拟模型的分数只说明运行时和评分是通的。模型和提示词的表现要用真实模型跑。
- "说到做到"现在靠关键词加时间先后判断，会漏判和误判，应定期人工抽查被标记的回复。
- 留言到达时间取游戏端写日志的时刻。如果游戏端本身延迟拿到留言，这段延迟不会被计入。
