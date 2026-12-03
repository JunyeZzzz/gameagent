extends SceneTree
## Reusable real-time mailbox, command authorization and native replay for a generated binding.
## v2: per-tick learner-authored control rules, GameAgent reservations, hints and paired replay trials.

const PROTOCOL := 1
const RULE_FUNCS := ["abs", "min", "max", "sqrt", "clamp", "sign", "floor", "ceil", "atan2", "cos", "sin", "fmod"]
const RULE_WORDS := ["true", "false", "and", "or", "not"]
const HOST_ACTIONS := [
	{"id": "reserve_30", "description": "授权控制规则在接下来 30 帧内代为出手（攻击/反击/技能），期间不另行移动", "kind": "reserve", "ticks": 30},
	{"id": "reserve_90", "description": "授权控制规则在接下来 90 帧内代为出手（攻击/反击/技能），期间不另行移动", "kind": "reserve", "ticks": 90},
]

class Tail extends RefCounted:
	var callback: Callable
	func _init(on_step: Callable) -> void:
		callback = on_step
	func step(_dt: float, tick: int) -> void:
		callback.call(tick)

var game
var directory: String
var config: Dictionary
var policy: Dictionary
var pending: Dictionary = {}
var active: Dictionary = {}
var receipt: Dictionary = {}
var revision := 0
var result := ""
var counts: Dictionary = {}
var recent: Array = []
var journal: FileAccess
var input_hash := HashingContext.new()
var previous_line := ""
var previous_state: Dictionary
var frame: Dictionary
var started := 0
var tail_tick := 0
var replay: Array = []
var replay_index := 0
var playback_frame: Dictionary
var checksum := ""
var rules: Array = []
var hints: Array = []
var held: Dictionary = {}
var reserve_until := 0
var last_dodge := -100000
var last_offense := -100000
var rule_counts: Dictionary = {}
var rule_errors: Dictionary = {}
var missing_names: Dictionary = {}
var last_vars: Dictionary = {}
var last_lists: Dictionary = {}
var trial: Dictionary = {}
var name_regex := RegEx.new()
var string_regex := RegEx.new()


func _initialize() -> void:
	directory = OS.get_environment("CAIRNFALL_MAILBOX")
	call_deferred("boot")


func boot() -> void:
	var binding_script := load("res://experiment_binding.gd") as Script
	if binding_script == null or not binding_script.can_instantiate():
		push_error("Generated game binding failed to compile")
		quit(2)
		return
	game = binding_script.new()
	config = load_json("episode.json")
	policy = config["policy"]
	replay = config.get("replay", [])
	trial = config.get("trial", {})
	name_regex.compile("[A-Za-z_][A-Za-z0-9_]*")
	string_regex.compile("\"[^\"]*\"")
	var controller: Dictionary = config.get("controller", {})
	if trial.has("controller"):
		controller = trial["controller"]
	for spec in controller.get("rules", []):
		var compiled := compile_rule(spec)
		if compiled.is_empty():
			push_error("Control rule failed to compile: " + str(spec.get("id", "")))
			quit(5)
			return
		rules.append(compiled)
	rules.sort_custom(func(a, b): return a["priority"] > b["priority"])
	for spec in controller.get("hints", []):
		var compiled := compile_rule(spec)
		if compiled.is_empty():
			push_error("Hint failed to compile: " + str(spec.get("id", "")))
			quit(5)
			return
		hints.append(compiled)
	Engine.physics_ticks_per_second = 45
	Engine.time_scale = 0.75
	journal = FileAccess.open(directory.path_join("native.jsonl"), FileAccess.WRITE)
	input_hash.start(HashingContext.HASH_SHA256)
	game.bind(self, Tail.new(after_tick), native_event)
	game.halt()
	previous_state = game.snapshot()
	physics_frame.connect(before_tick)
	process_frame.connect(poll)
	publish()
	if not replay.is_empty():
		begin()


func begin() -> void:
	started = Time.get_ticks_usec()
	game.begin()


func load_json(name: String) -> Dictionary:
	var path := directory.path_join(name)
	if not FileAccess.file_exists(path):
		return {}
	var value = JSON.parse_string(FileAccess.get_file_as_string(path))
	return value if value is Dictionary else {}


func publish() -> void:
	var path := directory.path_join("view.json")
	var file := FileAccess.open(path + ".tmp", FileAccess.WRITE)
	var elapsed := 0.0 if started == 0 else float(Time.get_ticks_usec() - started) / 1000000.0
	var choice: Dictionary = active.get("choice", {})
	file.store_string(JSON.stringify({"protocol": PROTOCOL, "revision": revision, "observation": game.snapshot(),
		"receipt": receipt, "result": result, "counts": counts, "wall_s": elapsed,
		"active_action": choice.get("id", ""), "active_until": active.get("until", 0),
		"input_sha256": checksum, "time_scale": Engine.time_scale, "wall_physics_hz": Engine.physics_ticks_per_second,
		"actions": all_actions() if result == "" else [], "hints": matched_hints(),
		"controller_stats": {"fires": rule_counts, "errors": rule_errors, "missing_names": missing_names,
			"reserve_until": reserve_until}}))
	file.close()
	if DirAccess.rename_absolute(path + ".tmp", path) != OK:
		push_error("Native mailbox publication failed")
		quit(3)


func write_row(row: Dictionary) -> void:
	journal.store_line(JSON.stringify(row, "", true, true))


func poll() -> void:
	if FileAccess.file_exists(directory.path_join("stop")):
		quit()
		return
	if started != 0 and result == "" and game.tick() - tail_tick > 10:
		push_error("Binding did not register the supplied Tail after the original simulation systems")
		quit(4)
		return
	if not pending.is_empty() or result != "" or not replay.is_empty() or game.terminal():
		return
	var command := load_json("command.json")
	if command.is_empty() or int(command["revision"]) != revision or command["session"] != config["session"]:
		return
	var choice: Dictionary = {}
	for candidate in all_actions():
		if candidate["id"] == command["action"]:
			choice = candidate
			break
	var bounds := {"move": 90, "attack": 108, "counter": 60, "skill": 1, "dodge": 1, "aim": 60, "reserve": 108}
	if choice.is_empty() or not bounds.has(choice.get("kind")) or int(choice.get("ticks", 0)) < 1 			or int(choice["ticks"]) > bounds[choice["kind"]]:
		receipt = {"id": command["id"], "session": command["session"], "action": command["action"],
			"status": "rejected", "reason": "native_candidate_unavailable"}
		revision += 1
		write_row({"receipt": receipt})
		publish()
		return
	pending = {"command": command, "choice": choice}
	if started == 0:
		begin()


func neutral() -> Dictionary:
	return {"move": Vector3.ZERO, "aim": game.default_aim(), "attack": false, "counter": false,
		"dodge": false, "skills": 0}


func before_tick() -> void:
	if started == 0 or result != "":
		return
	if not game.running():
		return
	var tick: int = game.tick() + 1
	previous_state = game.snapshot()
	if not replay.is_empty():
		if replay_index < replay.size() and int(replay[replay_index]["tick"]) == tick:
			var item: Array = replay[replay_index]["input"]
			var move: Array = item[0]
			var aim: Array = item[1]
			playback_frame = {"move": Vector3(move[0], move[1], move[2]), "aim": Vector3(aim[0], aim[1], aim[2]),
				"attack": item[2], "counter": item[3], "dodge": item[4], "skills": int(item[5])}
			replay_index += 1
		frame = playback_frame.duplicate()
		if not trial.is_empty() and tick >= int(trial["from_tick"]) and tick <= int(trial["to_tick"]):
			overlay(tick, in_windows(tick, trial.get("reserve_windows", [])))
		game.apply(frame)
		return
	if not pending.is_empty():
		active = pending.duplicate()
		active["from"] = tick
		active["until"] = tick + int(active["choice"]["ticks"])
		# A new GameAgent command replaces the previous one, including any reservation.
		reserve_until = 0
	elif tick >= int(active.get("until", 0)):
		active = {}
	frame = neutral()
	if not active.is_empty():
		var choice: Dictionary = active["choice"]
		var kind: String = choice["kind"]
		var selected: Dictionary = {}
		if kind == "reserve":
			reserve_until = int(active["until"])
		else:
			selected = game.execute(choice, tick == int(active["from"]))
		frame["move"] = selected.get("move", Vector3.ZERO)
		frame["aim"] = selected.get("aim", frame["aim"])
		frame["attack"] = kind == "attack" and bool(selected.get("attack", false))
		frame["counter"] = kind == "counter" and bool(selected.get("counter", false))
		frame["dodge"] = kind == "dodge" and bool(selected.get("dodge", false))
		if kind == "skill" and tick == int(active["from"]) and choice.has("slot"):
			frame["skills"] = 1 << int(choice["slot"])
	overlay(tick, tick < reserve_until)
	var move: Vector3 = frame["move"]
	frame["move"] = Vector3(move.x, 0.0, move.z).limit_length()
	game.apply(frame)


func vec(v: Vector3) -> Array:
	return [v.x, v.y, v.z]


func after_tick(tick: int) -> void:
	tail_tick = tick
	if started == 0 or frame.is_empty():
		push_error("Native simulation advanced before command or input latch. The binding must halt and start the authoritative tick orchestrator, not just the encounter node.")
		quit(4)
		return
	if game.has_method("latched"):
		var actual: Dictionary = game.latched()
		for field in ["attack", "counter", "dodge", "skills"]:
			if actual.get(field) != frame[field]:
				push_error("Original input latch disagrees with the selected frame for " + field +
					" (submitted=" + str(frame[field]) + ", observed=" + str(actual.get(field)) + ")")
				quit(4)
				return
	var values := [vec(frame["move"]), vec(frame["aim"]), frame["attack"], frame["counter"],
		frame["dodge"], frame["skills"]]
	var encoded := JSON.stringify(values, "", true, true)
	input_hash.update((encoded + "\n").to_utf8_buffer())
	if encoded != previous_line:
		write_row({"tick": tick, "input": values})
		previous_line = encoded
	if not pending.is_empty():
		var command: Dictionary = pending["command"]
		receipt = {"id": command["id"], "session": command["session"], "action": command["action"],
			"subgoal": command.get("subgoal", ""), "status": "completed", "applied_tick": tick,
			"expires_tick_exclusive": active["until"], "target": pending["choice"].get("target", ""),
			"kind": pending["choice"]["kind"], "first_input": values,
			"recent_events": recent.slice(maxi(0, recent.size() - 4))}
		write_row({"receipt": receipt})
		journal.flush()
		pending = {}
		revision += 1
		publish()
	var snapshot: Dictionary = game.snapshot()
	var damage: Dictionary = snapshot.get("damage", {})
	var prior: Dictionary = previous_state.get("damage", {})
	var basic_delta: float = damage.get("basic", 0.0) - prior.get("basic", 0.0)
	var skill_delta: float = damage.get("skill", 0.0) - prior.get("skill", 0.0)
	var enemy_hp_delta: float = snapshot["boss"]["hp"] - previous_state["boss"]["hp"]
	if (basic_delta > 0.0 or skill_delta > 0.0 or enemy_hp_delta != 0.0 or frame["skills"] != 0) 			and replay.is_empty():
		write_row({"event": "action_effect", "tick": tick, "intent_id": active.get("command", {}).get("id", ""),
			"action": active.get("choice", {}).get("id", ""), "basic_damage": basic_delta,
			"skill_damage": skill_delta, "boss_hp_delta": enemy_hp_delta, "skill_mask": frame["skills"]})
	if tick % int(policy["sample_ticks"]) == 0 or game.terminal():
		write_row({"tick": tick, "sample": snapshot})
	if game.terminal():
		game.halt()
		return
	if not trial.is_empty() and tick >= int(trial["to_tick"]):
		game.halt()
		end_round("trial_window")
	elif tick >= int(config["tick_limit"]):
		game.halt()
		end_round("tick_limit")
	elif tick % 15 == 0:
		publish()


func native_event(kind: String, detail: Dictionary) -> void:
	var row := {"event": kind, "tick": game.tick(), "detail": detail if kind in policy["collect"] else {},
		"intent_id": active.get("command", {}).get("id", "")}
	counts[kind] = int(counts.get(kind, 0)) + 1
	if kind in policy["collect"]:
		recent.append(row)
		if recent.size() > 12:
			recent.pop_front()
	write_row(row)
	if kind == "encounter_ended":
		end_round(detail["result"])


func end_round(outcome: String) -> void:
	if result != "":
		return
	result = outcome
	checksum = input_hash.finish().hex_encode()
	write_row({"event": "verified_terminal", "tick": game.tick(), "result": result, "input_sha256": checksum})
	journal.flush()
	publish()


# ---------------------------------------------------------------- v2 control rules

func all_actions() -> Array:
	return game.actions() + HOST_ACTIONS


func in_windows(tick: int, windows: Array) -> bool:
	for window in windows:
		if tick >= int(window[0]) and tick < int(window[1]):
			return true
	return false


func expression_names(text: String) -> Array:
	var names: Array = []
	var stripped := string_regex.sub(text, "\"\"", true)
	for found in name_regex.search_all(stripped):
		var word := found.get_string()
		if word in RULE_FUNCS or word in RULE_WORDS or word in names:
			continue
		names.append(word)
	return names


func compile_expression(text: String) -> Dictionary:
	var names := expression_names(text)
	var expression := Expression.new()
	if expression.parse(text, PackedStringArray(names)) != OK:
		return {}
	return {"expression": expression, "names": names}


func compile_rule(spec: Dictionary) -> Dictionary:
	var condition := compile_expression(str(spec.get("when", "false")))
	if condition.is_empty():
		return {}
	var act: Dictionary = spec.get("do", {})
	var compiled := {"id": str(spec.get("id", "")), "for_each": str(spec.get("for_each", "")),
		"when": condition, "priority": int(spec.get("priority", 0)), "hold": int(spec.get("hold", 1)),
		"cooldown": int(spec.get("cooldown", 0)), "last": -100000, "act": {},
		"recommend": str(spec.get("recommend", "")), "note": str(spec.get("note", ""))}
	for key in ["toward", "away", "direction", "aim"]:
		if act.has(key):
			var pair: Array = act[key]
			var x := compile_expression(str(pair[0]))
			var z := compile_expression(str(pair[1]))
			if x.is_empty() or z.is_empty():
				return {}
			compiled["act"][key] = [x, z]
	for key in ["dodge", "attack", "counter"]:
		if bool(act.get(key, false)):
			compiled["act"][key] = true
	if act.has("skill"):
		compiled["act"]["skill"] = int(act["skill"])
	return compiled


func flatten(value, prefix: String, out: Dictionary, lists: Dictionary) -> void:
	if value is Dictionary:
		for key in value:
			flatten(value[key], (prefix + "_" if prefix != "" else "") + str(key), out, lists)
	elif value is Array:
		out[prefix + "_count"] = float(value.size())
		if value.is_empty() or value[0] is Dictionary:
			lists[prefix] = value
		elif value.size() <= 8:
			for i in value.size():
				flatten(value[i], prefix + "_" + str(i), out, lists)
			if value.size() == 3 and (value[0] is float or value[0] is int):
				out[prefix + "_x"] = float(value[0])
				out[prefix + "_y"] = float(value[1])
				out[prefix + "_z"] = float(value[2])
	elif value is bool:
		out[prefix] = value
	elif value is int or value is float:
		out[prefix] = float(value)
	elif value is String or value is StringName:
		out[prefix] = str(value)


func evaluate(rule_id: String, compiled: Dictionary, vars: Dictionary):
	var inputs: Array = []
	for name in compiled["names"]:
		if vars.has(name):
			inputs.append(vars[name])
		else:
			inputs.append(0.0)
			missing_names[name] = int(missing_names.get(name, 0)) + 1
	var value = compiled["expression"].execute(inputs, null, false, true)
	if compiled["expression"].has_execute_failed():
		rule_errors[rule_id] = int(rule_errors.get(rule_id, 0)) + 1
		return null
	return value


func rule_bindings(rule: Dictionary, vars: Dictionary, lists: Dictionary):
	if rule["for_each"] == "":
		return vars if evaluate(rule["id"], rule["when"], vars) == true else null
	for item in lists.get(rule["for_each"], []):
		var scoped := vars.duplicate()
		flatten(item, "it", scoped, {})
		if evaluate(rule["id"], rule["when"], scoped) == true:
			return scoped
	return null


func number(rule_id: String, compiled: Dictionary, vars: Dictionary) -> float:
	var value = evaluate(rule_id, compiled, vars)
	return float(value) if value is float or value is int else 0.0


func base_vars(tick: int) -> Array:
	var vars: Dictionary = {}
	var lists: Dictionary = {}
	flatten(previous_state, "", vars, lists)
	vars["tick"] = float(tick)
	vars["reserve_left"] = float(maxi(0, reserve_until - tick))
	vars["since_dodge"] = float(tick - last_dodge)
	vars["since_offense"] = float(tick - last_offense)
	vars["agent_kind"] = str(active.get("choice", {}).get("kind", "")) if trial.is_empty() else "replay"
	return [vars, lists]


func overlay(tick: int, allow_offense: bool) -> void:
	if rules.is_empty():
		return
	var pair := base_vars(tick)
	var vars: Dictionary = pair[0]
	var lists: Dictionary = pair[1]
	last_vars = vars
	last_lists = lists
	var claimed: Dictionary = {}
	for channel in held.keys():
		if int(held[channel]["until"]) > tick:
			claimed[channel] = held[channel]
	for rule in rules:
		if tick - int(rule["last"]) < int(rule["cooldown"]):
			continue
		var act: Dictionary = rule["act"]
		var offense := act.has("attack") or act.has("counter") or act.has("skill")
		if offense and not allow_offense and not (act.has("toward") or act.has("away") or act.has("direction") or act.has("aim") or act.has("dodge")):
			continue
		var scoped = rule_bindings(rule, vars, lists)
		if scoped == null:
			continue
		var outputs: Dictionary = {}
		var px: float = float(vars.get("player_position_x", 0.0))
		var pz: float = float(vars.get("player_position_z", 0.0))
		if act.has("toward") or act.has("away"):
			var target: Array = act["toward"] if act.has("toward") else act["away"]
			var v := Vector3(number(rule["id"], target[0], scoped) - px, 0.0, number(rule["id"], target[1], scoped) - pz)
			if act.has("away"):
				v = -v
			outputs["move"] = v.normalized() if v.length() > 0.001 else Vector3.ZERO
		elif act.has("direction"):
			var d := Vector3(number(rule["id"], act["direction"][0], scoped), 0.0, number(rule["id"], act["direction"][1], scoped))
			outputs["move"] = d.normalized() if d.length() > 0.001 else Vector3.ZERO
		if act.has("dodge"):
			outputs["dodge"] = true
		if act.has("aim"):
			outputs["aim"] = Vector3(number(rule["id"], act["aim"][0], scoped), 0.0, number(rule["id"], act["aim"][1], scoped))
		if offense and allow_offense:
			outputs["offense"] = "attack" if act.has("attack") else "counter" if act.has("counter") else "skill"
		var fired := false
		for channel in outputs:
			var key: String = channel
			if claimed.has(key) and int(claimed[key]["priority"]) >= int(rule["priority"]) and claimed[key]["rule"] != rule["id"]:
				continue
			var entry := {"rule": rule["id"], "priority": rule["priority"], "value": outputs[channel],
				"channel": channel, "until": tick + maxi(1, int(rule["hold"])), "skill": int(act.get("skill", 0))}
			claimed[key] = entry
			if channel == "move" or channel == "aim":
				held[key] = entry
			fired = true
		if fired:
			rule["last"] = tick
			rule_counts[rule["id"]] = int(rule_counts.get(rule["id"], 0)) + 1
	var applied: Array = []
	if claimed.has("move"):
		frame["move"] = claimed["move"]["value"]
		applied.append(claimed["move"]["rule"] + ":move")
	if claimed.has("dodge"):
		frame["dodge"] = true
		last_dodge = tick
		applied.append(claimed["dodge"]["rule"] + ":dodge")
	if claimed.has("aim"):
		frame["aim"] = claimed["aim"]["value"]
	if claimed.has("offense") and allow_offense:
		var entry: Dictionary = claimed["offense"]
		var kind: String = entry["value"]
		if kind == "attack":
			frame["attack"] = true
		elif kind == "counter":
			frame["counter"] = true
		else:
			frame["skills"] = int(frame["skills"]) | (1 << clampi(int(entry["skill"]), 0, 3))
		last_offense = tick
		write_row({"event": "rule_offense", "tick": tick, "rule": entry["rule"], "kind": kind})
	if not applied.is_empty() and (tick % 15 == 0 or claimed.has("dodge")):
		write_row({"event": "rule_fire", "tick": tick, "applied": applied})


func matched_hints() -> Array:
	var found: Array = []
	if hints.is_empty() or previous_state.is_empty():
		return found
	var pair := base_vars(game.tick())
	last_vars = pair[0]
	last_lists = pair[1]
	for hint in hints:
		if rule_bindings(hint, last_vars, last_lists) != null:
			found.append({"id": hint["id"], "recommend": hint["recommend"], "note": hint["note"]})
	return found
