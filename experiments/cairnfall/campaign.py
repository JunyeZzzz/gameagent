"""Empty-start learning campaign: the learner authors per-tick control rules, GameAgent hints and guidance,
runs paired replay trials and may revise its own native binding. The harness supplies only generic execution."""
from datetime import datetime, timezone
import json
import random
import re
import shutil

import run as core
from discover import formal_build

EPISODE_BUDGET = 90
TRIAL_BUDGET = 260
BINDING_BUDGET = 8
LEVEL_CAP = 16
SESSION_STEPS = 10
INSPECT_LIMIT = 3
FUNCS = {"abs", "min", "max", "sqrt", "clamp", "sign", "floor", "ceil", "atan2", "cos", "sin", "fmod"}
WORDS = {"true", "false", "and", "or", "not"}
HOST_VARS = {"tick": "当前游戏帧", "reserve_left": "GameAgent 预约授权剩余帧数", "since_dodge": "距上次规则翻滚的帧数",
             "since_offense": "距上次规则出手的帧数", "agent_kind": "GameAgent 当前指令类型字符串"}
TOKEN = re.compile(r'\s*(?:(?P<num>\d+\.\d*|\.\d+|\d+)|(?P<str>"[A-Za-z0-9_ .:-]{0,40}")|'
                   r'(?P<name>[A-Za-z_][A-Za-z0-9_]*)|(?P<op>==|!=|<=|>=|&&|\|\||[-+*/<>!(),]))')
TELEMETRY = {"sample_ticks": 30, "collect": []}
LANGUAGE = """
控制器 JSON：{rules:[规则], hints:[提示], guidance:[给 GameAgent 的短句，最多6条], telemetry:{sample_ticks:15..120, collect:[事件名，最多6个]}}。
规则：{id, when:条件表达式, do:{...}, priority:-100..100, hold:1..60 帧, cooldown:0..600 帧, for_each:可选的数组字段名}。
宿主每个游戏帧（60/秒）按 priority 从高到低求值所有规则。每个通道（move、dodge、aim、offense）由本帧优先级最高的触发规则占用；
move 和 aim 的输出会保持 hold 帧，除非更高优先级的规则改写。
do 可含：toward:[x表达式,z表达式]（朝该世界点移动）、away:[x,z]（背离该点）、direction:[dx,dz]（世界方向）、
dodge:true（本帧翻滚，方向取本规则的移动方向或当前移动）、aim:[x,z]（瞄准世界点）、
attack:true / counter:true / skill:0..3（出手，只在 GameAgent 选择了 reserve_30/reserve_90 预约且仍在有效期内才会生效）。
规则输出覆盖 GameAgent 当前指令在相应通道的输入；出手以外的通道随时可用。
表达式：数字、"短字符串"、变量、+ - * / 、比较 < <= > >= == !=、and/or/not（或 && || !）、括号，
函数 abs min max sqrt clamp sign floor ceil atan2 cos sin fmod。不能用 . [] 或其他函数；取模用 fmod(a,b)。
变量：快照（snapshot）的每个字段展开为变量，嵌套键用 _ 连接（如 player_hp、player_position_x）；三元数组另有 _x/_y/_z；
字典数组字段 F 提供 F_count，并可用 for_each:"F" 逐项求值，此时当前项字段前缀为 it_（如 it_position_x）。
另有宿主变量 tick、reserve_left、since_dodge、since_offense、agent_kind。未定义的变量按 0 计并在统计中报告。
提示：{id, when, for_each?, recommend:动作ID, note:短说明}，条件成立时显示在 GameAgent 的观测 hints 中。
"""


def now():
    return datetime.now(timezone.utc).isoformat()


def check_expression(text):
    if not isinstance(text, str) or not 1 <= len(text) <= 300:
        raise ValueError("Each expression must be a string of 1–300 characters")
    tokens, position, depth = [], 0, 0
    while position < len(text):
        match = TOKEN.match(text, position)
        if match is None or match.end() == position:
            if text[position:].strip() == "":
                break
            raise ValueError(f"Unsupported syntax in expression near: {text[position:position+20]!r}")
        tokens.append((match.lastgroup, match[match.lastgroup]))
        position = match.end()
    for i, (kind, value) in enumerate(tokens):
        following = tokens[i + 1][1] if i + 1 < len(tokens) else ""
        if kind == "name" and following == "(" and value not in FUNCS:
            raise ValueError(f"Function {value} is not available")
        if kind == "name" and value in FUNCS and following != "(":
            raise ValueError(f"Function {value} must be called")
        if value == "(":
            depth += 1
        elif value == ")":
            depth -= 1
            if depth < 0:
                raise ValueError("Unbalanced parentheses")
    if depth:
        raise ValueError("Unbalanced parentheses")
    return {value for kind, value in tokens if kind == "name" and value not in FUNCS | WORDS}


def bounded_int(value, low, high, default, field):
    value = default if value is None else value
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{field} must be an integer in {low}..{high}")
    return value


def identifier(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", value):
        raise ValueError(f"{field} must be a lowercase identifier")
    return value


def validate_controller(controller, action_ids, signals):
    if not isinstance(controller, dict) or set(controller) - {"rules", "hints", "guidance", "telemetry"}:
        raise ValueError("Controller has only rules, hints, guidance and telemetry")
    rules, hints, seen = [], [], set()
    for spec in controller.get("rules", []) or []:
        if not isinstance(spec, dict) or set(spec) - {"id", "when", "do", "priority", "hold", "cooldown", "for_each"}:
            raise ValueError("Unsupported rule field")
        rid = identifier(spec.get("id"), "rule id")
        if rid in seen:
            raise ValueError(f"Duplicate id {rid}")
        seen.add(rid)
        check_expression(spec.get("when"))
        act = spec.get("do")
        if not isinstance(act, dict) or not act or set(act) - {"toward", "away", "direction", "aim", "dodge",
                                                               "attack", "counter", "skill"}:
            raise ValueError(f"Rule {rid} needs a supported non-empty do")
        if sum(key in act for key in ("toward", "away", "direction")) > 1:
            raise ValueError(f"Rule {rid} may choose only one movement form")
        if sum(key in act for key in ("attack", "counter", "skill")) > 1:
            raise ValueError(f"Rule {rid} may choose only one offensive input")
        for key in ("toward", "away", "direction", "aim"):
            if key in act:
                pair = act[key]
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ValueError(f"Rule {rid} {key} needs [x, z] expressions")
                for item in pair:
                    check_expression(str(item) if isinstance(item, (int, float)) else item)
                act[key] = [str(item) for item in pair]
        for key in ("dodge", "attack", "counter"):
            if key in act and act[key] is not True:
                raise ValueError(f"Rule {rid} {key} must be true when present")
        if "skill" in act:
            bounded_int(act["skill"], 0, 3, None, f"rule {rid} skill")
        rule = {"id": rid, "when": spec["when"], "do": act,
                "priority": bounded_int(spec.get("priority"), -100, 100, 0, "priority"),
                "hold": bounded_int(spec.get("hold"), 1, 60, 1, "hold"),
                "cooldown": bounded_int(spec.get("cooldown"), 0, 600, 0, "cooldown")}
        if spec.get("for_each"):
            rule["for_each"] = identifier(spec["for_each"], "for_each")
        rules.append(rule)
    for spec in controller.get("hints", []) or []:
        if not isinstance(spec, dict) or set(spec) - {"id", "when", "for_each", "recommend", "note"}:
            raise ValueError("Unsupported hint field")
        hid = identifier(spec.get("id"), "hint id")
        if hid in seen:
            raise ValueError(f"Duplicate id {hid}")
        seen.add(hid)
        check_expression(spec.get("when"))
        if spec.get("recommend") not in action_ids:
            raise ValueError(f"Hint {hid} must recommend an available action id")
        hint = {"id": hid, "when": spec["when"], "recommend": spec["recommend"], "note": str(spec.get("note", ""))[:120]}
        if spec.get("for_each"):
            hint["for_each"] = identifier(spec["for_each"], "for_each")
        hints.append(hint)
    if len(rules) > 24 or len(hints) > 12:
        raise ValueError("At most 24 rules and 12 hints")
    guidance = controller.get("guidance", []) or []
    if not isinstance(guidance, list) or len(guidance) > 6 or any(not isinstance(g, str) for g in guidance):
        raise ValueError("Guidance is at most 6 short strings")
    telemetry = {**TELEMETRY, **(controller.get("telemetry") or {})}
    if set(telemetry) != {"sample_ticks", "collect"}:
        raise ValueError("Telemetry has sample_ticks and collect")
    bounded_int(telemetry["sample_ticks"], 15, 120, None, "sample_ticks")
    if not isinstance(telemetry["collect"], list) or len(telemetry["collect"]) > 6 or any(
            item not in signals for item in telemetry["collect"]):
        raise ValueError("Telemetry collect must name up to 6 native signals")
    return {"rules": rules, "hints": hints, "guidance": [g[:120] for g in guidance], "telemetry": telemetry}


def flatten(value, prefix, scalars, lists):
    if isinstance(value, dict):
        for key, item in value.items():
            flatten(item, f"{prefix}_{key}" if prefix else str(key), scalars, lists)
    elif isinstance(value, list):
        scalars[prefix + "_count"] = len(value)
        if not value or isinstance(value[0], dict):
            known = lists.setdefault(prefix, {})
            for item in value[:20]:
                if isinstance(item, dict):
                    inner = {}
                    flatten(item, "it", inner, {})
                    for key, example in inner.items():
                        known.setdefault(key, example)
        elif len(value) <= 8:
            for i, item in enumerate(value):
                flatten(item, f"{prefix}_{i}", scalars, lists)
            if len(value) == 3 and all(isinstance(v, (int, float)) for v in value):
                scalars.update({prefix + "_x": value[0], prefix + "_y": value[1], prefix + "_z": value[2]})
    elif isinstance(value, (bool, int, float, str)):
        scalars[prefix] = value


def variable_catalog(directory):
    scalars, lists = {}, {}
    rows = [json.loads(line) for line in (directory / "native.jsonl").read_text().splitlines()]
    for row in rows:
        if "sample" in row:
            flatten(row["sample"], "", scalars, lists)
    return {"scalars": {key: scalars[key] for key in sorted(scalars)},
            "lists": {key: dict(sorted(value.items())) for key, value in sorted(lists.items())},
            "host": HOST_VARS}


class Campaign:
    def __init__(self, work, training_seed, provider, tick_limit):
        self.work, self.provider, self.tick_limit = work, provider, tick_limit
        self.state_path = work / "campaign-state.json"
        self.log = work / "learning.jsonl"
        if self.state_path.is_file():
            self.state = core.read(self.state_path)
        else:
            self.state = {"format": 2, "training_seed": training_seed, "level": 0, "episodes": [], "trials": [],
                          "builds": [], "controllers": [{"version": 0, "controller": validate_controller(
                              {}, set(), list(core.SIGNALS)), "created": now(), "rationale": "empty start"}],
                          "current_controller": 0, "current_build": None, "notes": [], "seed_cursor": {},
                          "binding_revisions": 0}
        if self.state["training_seed"] != training_seed:
            raise ValueError("Resume requires the recorded training seed")

    def save(self):
        core.write_json(self.state_path, self.state)

    # ------------------------------------------------------------------ builds
    def build_dir(self, version):
        return self.work / "builds" / f"b{version}"

    def activate_build(self, version):
        out = self.build_dir(version)
        core.use_build(out / "game", out / "build.json")
        self.capture = core.read(out / "discovery/capture.json")
        self.signals = tuple(dict.fromkeys(self.capture.get("native_signals", []) + ["reflex"]))
        self.action_ids = {item["id"] for item in core.read(out / "discovery/actions.json")}

    def probe(self, out):
        def run_probe(directory):
            core.use_build(out / "game", out / "build.json")
            return core.run_episode(directory, core.ROSTER[0], self.state["training_seed"],
                                  {"policy": {**TELEMETRY}, "advice": []}, smoke=True)
        return run_probe

    def record_actions(self, out):
        initial = core.read(sorted(out.glob("native-probe-*/initial.json"))[-1])
        core.write_json(out / "discovery/actions.json", initial.get("actions", []))

    def bootstrap(self, learner):
        if self.state["builds"]:
            self.activate_build(self.state["current_build"])
            return
        out = self.build_dir(0)
        formal_build(learner, self.work, self.probe(out), out=out)
        self.record_actions(out)
        self.state["builds"].append({"version": 0, "created": now(), "goal": "initial discovery",
                                     "manifest_sha256": core.digest((out / "build.json").read_bytes())})
        self.state["current_build"] = 0
        self.save()
        self.activate_build(0)

    def revise_binding(self, learner, goal):
        if self.state["binding_revisions"] >= BINDING_BUDGET:
            return {"error": "binding revision budget exhausted"}
        base_dir = self.build_dir(self.state["current_build"]) / "discovery"
        base = {"gdscript": (base_dir / "experiment_binding.gd").read_text(),
                "mode": core.read(base_dir / "mode.json"), "capture": core.read(base_dir / "capture.json"),
                "excerpts": core.read(base_dir / "excerpts.json") if (base_dir / "excerpts.json").is_file() else {}}
        version = len(self.state["builds"])
        out = self.build_dir(version)
        self.state["binding_revisions"] += 1
        self.save()
        try:
            formal_build(learner, self.work, self.probe(out), out=out, base=base, goal=str(goal)[:600])
        except (RuntimeError, ValueError, OSError) as error:
            core.append(self.log, {"event": "binding_revision_failed", "version": version, "error": str(error)[:400]})
            core.use_build(self.build_dir(self.state["current_build"]) / "game",
                         self.build_dir(self.state["current_build"]) / "build.json")
            return {"error": f"revision failed: {str(error)[:300]}"}
        self.record_actions(out)
        self.state["builds"].append({"version": version, "created": now(), "goal": str(goal)[:600],
                                     "manifest_sha256": core.digest((out / "build.json").read_bytes())})
        self.state["current_build"] = version
        self.save()
        self.activate_build(version)
        return {"build_version": version, "actions": sorted(self.action_ids),
                "capture": self.capture}

    # ------------------------------------------------------------------ episodes
    def controller(self, version=None):
        version = self.state["current_controller"] if version is None else version
        return self.state["controllers"][version]

    def next_seed(self, boss, repeat):
        history = [row for row in self.state["episodes"] if row["boss"] == boss]
        if repeat and history:
            return history[-1]["seed"]
        cursor = self.state["seed_cursor"].get(boss, 0)
        self.state["seed_cursor"][boss] = cursor + 1
        if boss == "zheryx":
            cleared = core.read(self.work / "zheryx-training-seeds.json")
            if not cleared.get("auditor_confirmed_disjoint") or cursor >= len(cleared["seeds"]):
                raise RuntimeError("No auditor-cleared Zheryx training seed remains")
            return cleared["seeds"][cursor]
        rng = random.Random(f"{self.state['training_seed']}:{boss}:{cursor}")
        return rng.randrange(1, 2**32)

    def play(self, repeat=False):
        boss = core.ROSTER[self.state["level"]]
        entry = self.controller()
        controller = entry["controller"]
        index = len(self.state["episodes"]) + 1
        directory = self.work / f"e{index:03d}-{boss}"
        seed = self.next_seed(boss, repeat)
        self.save()
        config = {"policy": controller["telemetry"], "advice": controller["guidance"],
                  "controller": {"rules": controller["rules"], "hints": controller["hints"]},
                  "controller_version": entry["version"], "build_version": self.state["current_build"]}
        try:
            result = core.run_episode(directory, boss, seed, config, self.provider, tick_limit=self.tick_limit)
        except BaseException as error:
            core.record_native_attempt(self.work, directory, failure={"type": type(error).__name__, "message": str(error)})
            raise
        core.record_native_attempt(self.work, directory)
        row = {key: result[key] for key in ("id", "boss", "seed", "result", "tick", "boss_hp_fraction", "player_hp",
                                             "hits", "controller_version", "build_version")}
        row["controller_stats"] = result.get("controller_stats", {})
        row["authorized_offensive_ticks"] = result.get("authorized_offensive_ticks", {})
        self.state["episodes"].append(row)
        self.save()
        return directory, result

    # ------------------------------------------------------------------ trials
    def trial(self, op):
        if len(self.state["trials"]) >= TRIAL_BUDGET:
            return {"error": "trial budget exhausted"}
        source = self.work / str(op.get("source", ""))
        if not re.fullmatch(r"e\d{3}-[a-z]+", str(op.get("source", ""))) or not (source / "result.json").is_file():
            return {"error": "source must be a completed training episode id"}
        try:
            candidate = validate_controller(op.get("candidate"), self.action_ids, self.signals)
        except ValueError as error:
            return {"error": f"invalid candidate: {error}"}
        source_build = core.read(source / "episode.json").get("build_version")
        out = self.build_dir(source_build)
        core.use_build(out / "game", out / "build.json")
        number = len(self.state["trials"]) + 1
        (self.work / "trials").mkdir(exist_ok=True)
        arms = {}
        try:
            for arm, controller in (("recorded", {"rules": [], "hints": []}),
                                    ("candidate", {"rules": candidate["rules"], "hints": []})):
                arms[arm] = core.trial_attempt(source, self.work / "trials" / f"t{number:03d}-{arm}",
                                             op.get("start"), op.get("end"), controller)
        except (ValueError, RuntimeError) as error:
            return {"error": str(error)[:300]}
        finally:
            self.activate_build(self.state["current_build"])
        a, b = arms["recorded"], arms["candidate"]
        summary = {"trial": f"t{number:03d}", "source": op["source"], "start": op["start"], "end": op["end"],
                   "recorded": {k: a[k] for k in ("result", "tick", "player_hp", "boss_hp", "hits")},
                   "candidate": {k: b[k] for k in ("result", "tick", "player_hp", "boss_hp", "hits")},
                   "candidate_rule_fires": b["controller_stats"].get("fires", {}),
                   "candidate_rule_errors": b["controller_stats"].get("errors", {}),
                   "missing_names": b["controller_stats"].get("missing_names", {}),
                   "player_hp_delta": round(b["player_hp"] - a["player_hp"], 3),
                   "boss_hp_delta": round(b["boss_hp"] - a["boss_hp"], 3), "hits_delta": b["hits"] - a["hits"],
                   "note": "两支都开环回放原局的 GameAgent 输入；候选支只在窗口内叠加规则。玩家受伤可精确比较，"
                           "Boss 血量因引擎命中判定有约 ±1–4 次普通攻击的噪声。"}
        self.state["trials"].append({**summary, "candidate_controller": candidate, "time": now()})
        self.save()
        return summary

    # ------------------------------------------------------------------ learner session
    def budget(self):
        level = self.state["level"]
        on_level = sum(row["boss"] == core.ROSTER[level] for row in self.state["episodes"])
        return {"episodes_used": len(self.state["episodes"]), "episodes_total": EPISODE_BUDGET,
                "trials_used": len(self.state["trials"]), "trials_total": TRIAL_BUDGET,
                "binding_revisions_used": self.state["binding_revisions"], "binding_revisions_total": BINDING_BUDGET,
                "level_index": level + 1, "level_boss": core.ROSTER[level], "levels_total": len(core.ROSTER),
                "episodes_on_level": on_level, "level_cap": LEVEL_CAP}

    def forced_advance(self):
        level = self.state["level"]
        budget = self.budget()
        remaining_levels = len(core.ROSTER) - level - 1
        left = EPISODE_BUDGET - budget["episodes_used"]
        return budget["episodes_on_level"] >= LEVEL_CAP or (remaining_levels > 0 and left <= remaining_levels)

    def session(self, learner, directory, result):
        rows = [json.loads(line) for line in (directory / "native.jsonl").read_text().splitlines()]
        catalog = []
        for row in rows:
            if "sample" in row:
                state = row["sample"]
                snap = [state["tick"], state["player"]["hp"], state["boss"]["hp"], state["hits_taken"],
                        state["player"]["position"]]
                if not catalog or snap[1:4] != catalog[-1][1:4]:
                    catalog.append(snap)
        packet = {"observed_attempt": core.record_context([result])[0],
                  "controller_stats": result.get("controller_stats", {}),
                  "native_catalog_columns": ["tick", "player_hp", "boss_hp", "hits_taken", "player_position"],
                  "native_catalog": catalog[-60:], "variables": variable_catalog(directory),
                  "available_actions": sorted(self.action_ids), "native_signals": list(self.signals),
                  "binding_capture": self.capture, "rule_language": LANGUAGE,
                  "current_controller": self.controller(), "budget": self.budget(),
                  "recent_episodes": self.state["episodes"][-10:], "recent_notes": self.state["notes"][-6:],
                  "recent_trials": [{k: v for k, v in t.items() if k != "candidate_controller"}
                                    for t in self.state["trials"][-6:]],
                  "steps": []}
        prompt = (
            "你是 LearningAgent。上一局刚结束，现在由你决定改进 GameAgent 的方式。每次只返回一个 JSON 操作：\n"
            "{op:'inspect', start_tick, end_tick}（读本局不超过180帧的原生输入、回执、采样和事件，最多3次）；\n"
            "{op:'trial', source:训练局ID, start, end, candidate:完整控制器}（配对回放：两支回放原局到窗口，候选支在窗口内叠加规则，窗口≤900帧，计入试验预算）；\n"
            "{op:'update', controller:完整控制器, rationale, evidence:[局或试验ID]}（替换当前控制器，下一局生效）；\n"
            "{op:'revise_binding', goal:要补充或修正的观测与动作}（修订原生绑定，计入预算）；\n"
            "{op:'play', repeat_seed:true/false, finding, hypothesis}（结束本次复盘，在当前关再打一局）；\n"
            "{op:'advance', finding, hypothesis}（进入下一关并开打；最后一关时表示结束训练）。\n"
            "规则语言见 rule_language，可用变量见 variables。依据本轮原生证据，区分确认和假设，引用局或试验ID。"
            "禁止引入历史成绩、别的会话或留出种子的推测。")
        inspects = 0
        for step in range(1, SESSION_STEPS + 1):
            if self.forced_advance():
                packet["forced"] = "本关局数或总预算已到上限，本次复盘结束后必须 advance。"
            reply = learner.request(prompt, packet, max_tokens=6000)
            op = reply.get("op")
            outcome = None
            if op == "inspect" and inspects < INSPECT_LIMIT:
                inspects += 1
                start, end = reply.get("start_tick"), reply.get("end_tick")
                if type(start) is int and type(end) is int and 1 <= start <= end <= result["tick"] and end - start < 180:
                    outcome = {"native_rows": [row for row in rows if start <= row.get(
                        "tick", row.get("receipt", {}).get("applied_tick", 0)) <= end]}
                else:
                    outcome = {"error": "Choose up to 180 ticks in the current completed episode."}
            elif op == "trial":
                outcome = self.trial(reply)
            elif op == "update":
                try:
                    controller = validate_controller(reply.get("controller"), self.action_ids, self.signals)
                except ValueError as error:
                    outcome = {"error": f"invalid controller: {error}"}
                else:
                    version = len(self.state["controllers"])
                    self.state["controllers"].append({"version": version, "controller": controller, "created": now(),
                                                      "rationale": str(reply.get("rationale", ""))[:600],
                                                      "evidence": core.text_list(reply.get("evidence"), 8)})
                    self.state["current_controller"] = version
                    self.save()
                    packet["current_controller"] = self.controller()
                    outcome = {"controller_version": version}
            elif op == "revise_binding":
                outcome = self.revise_binding(learner, reply.get("goal", ""))
                packet.update(available_actions=sorted(self.action_ids), native_signals=list(self.signals),
                              binding_capture=self.capture)
            elif op in ("play", "advance"):
                if op == "play" and self.forced_advance():
                    outcome = {"error": "本关或总预算已到上限，必须 advance。"}
                else:
                    self.state["notes"].append({"episode": directory.name, "finding": str(reply.get("finding", ""))[:300],
                                                "hypothesis": str(reply.get("hypothesis", ""))[:300]})
                    self.save()
                    return op, bool(reply.get("repeat_seed"))
            else:
                outcome = {"error": "Unknown or exhausted operation"}
            packet["steps"].append({"step": step, "request": {k: v for k, v in reply.items() if k != "controller"},
                                    "outcome": outcome})
            packet["budget"] = self.budget()
        self.state["notes"].append({"episode": directory.name, "finding": "session step limit reached", "hypothesis": ""})
        self.save()
        return ("advance" if self.forced_advance() else "play"), False

    def train(self, learner):
        self.bootstrap(learner)
        if (self.work / "freeze.json").is_file():
            return
        repeat = False
        while len(self.state["episodes"]) < EPISODE_BUDGET:
            directory, result = self.play(repeat)
            op, repeat = self.session(learner, directory, result)
            if op == "advance":
                repeat = False
                if self.state["level"] == len(core.ROSTER) - 1:
                    break
                self.state["level"] += 1
                self.save()
        self.freeze(learner)

    def freeze(self, learner):
        tested = {}
        for row in self.state["episodes"]:
            tested.setdefault((row["controller_version"], row["build_version"]), []).append(row)
        candidates = [{"controller_version": c, "build_version": b, "episodes": [
            {k: r[k] for k in ("id", "boss", "result", "boss_hp_fraction", "hits")} for r in rows]}
            for (c, b), rows in sorted(tested.items())]
        reply = learner.request(
            "训练结束。从 candidates 中选择一组已实战的 (controller_version, build_version) 冻结为最终方案。"
            "返回 {controller_version, build_version, rationale, evidence:[局ID]}。",
            {"candidates": candidates, "notes": self.state["notes"][-12:],
             "trials": [{k: v for k, v in t.items() if k != "candidate_controller"} for t in self.state["trials"][-12:]]},
            max_tokens=4000)
        pair = (reply.get("controller_version"), reply.get("build_version"))
        if pair not in tested:
            raise ValueError("Freeze must select a controller and build pair used in training")
        out = self.build_dir(pair[1])
        frozen = {"format": 2, "controller_version": pair[0], "build_version": pair[1],
                  "controller": self.controller(pair[0])["controller"], "decision": reply,
                  "training_episodes": len(self.state["episodes"]), "trials": len(self.state["trials"]),
                  "state_sha256": core.digest(self.state_path.read_bytes()), "tick_limit": self.tick_limit,
                  "code": core.code_hashes(), "build_sha256": core.digest((out / "build.json").read_bytes()),
                  "model": core.MODEL, "learner_model": core.LEARNER_MODEL, "learner_reasoning_effort": core.LEARNER_EFFORT}
        path = self.work / "freeze.json"
        core.write_json(path, frozen)
        checksum = core.digest(path.read_bytes())
        (self.work / "freeze.sha256").write_text(checksum + "\n")
        path.chmod(0o444)
        (self.work / "freeze.sha256").chmod(0o444)
        print(f"Frozen controller v{pair[0]} on build b{pair[1]}: sha256 {checksum}", flush=True)


def evaluate(work, seed, provider):
    frozen = core.read(work / "freeze.json")
    checksum = core.digest((work / "freeze.json").read_bytes())
    if checksum != (work / "freeze.sha256").read_text().strip() or frozen["code"] != core.code_hashes():
        raise ValueError("Frozen controller or control code does not match the sealed run")
    out = work / "builds" / f"b{frozen['build_version']}"
    if core.digest((out / "build.json").read_bytes()) != frozen["build_sha256"]:
        raise ValueError("Frozen build changed")
    core.use_build(out / "game", out / "build.json")
    controller = frozen["controller"]
    directory = work / "evaluation" / f"zheryx-s{seed}"
    directory.parent.mkdir(exist_ok=True)
    config = {"policy": controller["telemetry"], "advice": controller["guidance"],
              "controller": {"rules": controller["rules"], "hints": controller["hints"]},
              "controller_version": frozen["controller_version"], "build_version": frozen["build_version"]}
    result = core.run_episode(directory, "zheryx", seed, config, provider, tick_limit=frozen["tick_limit"])
    core.append(work / "evaluations.jsonl", {"seed": seed, "freeze_sha256": checksum, **result})
    return result
