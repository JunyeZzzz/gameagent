extends SceneTree
## Commitment: run stock SimCore ticks and record what actually reached InputBuffer.
## Assumption: deterministic fresh starts are identified by seed and replayed input.
## Trade-off: headless segments pause simulation between requests.
## Reconsider: two exact replays diverge before the selected intervention.

const DT := 1.0 / 60.0
const HazardShape := preload("res://scripts/bosses/telegraph_shape.gd")
var mailbox: String
var session: String
var skill_resource_costs: Array = []
var game
var sim
var input
var run_state
var bus
var rng
var events: Array = []
var result := ""
var start_seed: int
var tick_limit: int
var request_clock: bool

func _initialize() -> void:
	mailbox = OS.get_environment("CAIRNFALL_MAILBOX")
	session = OS.get_environment("CAIRNFALL_SESSION")
	start_seed = int(OS.get_environment("CAIRNFALL_SEED"))
	tick_limit = int(OS.get_environment("CAIRNFALL_TICK_LIMIT"))
	request_clock = OS.get_environment("CAIRNFALL_REQUEST_CLOCK") == "1"
	call_deferred("_drive")

func _vec(v: Vector3) -> Array:
	return [snappedf(v.x, 0.001), snappedf(v.y, 0.001), snappedf(v.z, 0.001)]

func _event(kind: String, data: Dictionary = {}) -> void:
	events.append({"tick": sim.tick_id, "kind": kind, "data": data})

func _facts() -> Dictionary:
	var p = game._player_sim
	var b = game._boss
	var hazards: Array = []
	for h in game._telegraphs._active:
		hazards.append({"start_tick": h.spawn_tick, "resolve_tick": h.resolve_tick,
			"resolved": h.resolved, "danger": h.def.danger, "shape": h.def.shape,
			"origin": _vec(h.origin), "facing": _vec(h.facing),
			"contains_player": HazardShape.overlaps(h.def, h.origin, h.facing, game._player.global_position, 0.5)})
	return {"tick": sim.tick_id, "player_hp": snappedf(p.hp, 0.001), "boss_hp": snappedf(b.hp, 0.001),
		"stamina": snappedf(p.stamina, 0.001), "player_pos": _vec(game._player.global_position),
		"boss_pos": _vec(b.global_position), "facing": _vec(p.facing), "phase": b.phase_idx,
		"signature_value": snappedf(p.sig_value, 0.001), "signature_max": p.sig_max(),
		"skill_resource_costs": skill_resource_costs,
		"skill_cooldowns": p._skill_cd.map(func(t): return snappedf(t, 0.001)),
		"attack_cd_ticks": p._attack_cd_t, "counter_lock_ticks": p._counter_lock_t,
		"stun_ticks": p._stun_t, "dodge_ticks": p._dodge_t, "iframe_ticks": p._iframe_t,
		"rally_seconds": snappedf(run_state.rally_t, 0.001), "hits_taken": run_state.hits_taken,
		"damage_basic": snappedf(run_state.dmg_basic, 0.001), "damage_skill": snappedf(run_state.dmg_skill, 0.001),
		"damage_ally": snappedf(run_state.dmg_ally, 0.001), "hazards": hazards,
		"dead": p.is_dead, "result": result}

func _write(name: String, value: Dictionary) -> void:
	var path := mailbox.path_join(name)
	var file := FileAccess.open(path + ".tmp", FileAccess.WRITE)
	if file == null:
		push_error("Cannot write benchmark mailbox")
		quit(2)
		return
	file.store_string(JSON.stringify(value))
	file.close()
	if DirAccess.rename_absolute(path + ".tmp", path) != OK:
		push_error("Cannot publish benchmark mailbox")
		quit(2)

func _drive() -> void:
	sim = root.get_node("SimCore")
	input = root.get_node("InputBuffer")
	run_state = root.get_node("RunState")
	bus = root.get_node("EventBus")
	rng = root.get_node("Rng")
	# CAIRNFALL has both a simulation RNG and Godot's global RNG. Seed the latter
	# for gameplay calls that use it and disable its wall-clock-dependent camera consumer.
	seed(start_seed)
	root.get_node("Settings").screenshake = false
	bus.boss_attack_announced.connect(func(title, counterable, windup): _event("boss_attack_announced", {
		"title": title, "counterable": counterable, "windup_seconds": windup}))
	bus.counter_window_opened.connect(func(duration): _event("counter_window_opened", {"seconds": duration}))
	bus.punish_window_opened.connect(func(duration): _event("punish_window_opened", {"seconds": duration}))
	bus.telegraph_spawned.connect(func(danger): _event("telegraph_spawned", {"danger": danger}))
	bus.player_hurt.connect(func(frac): _event("player_hurt", {"hp_fraction": frac}))
	bus.perfect_dodge.connect(func(): _event("perfect_dodge"))
	bus.root_broken.connect(func(): _event("root_broken"))
	bus.rally_started.connect(func(duration): _event("rally_started", {"seconds": duration}))
	bus.encounter_ended.connect(func(outcome): result = str(outcome); _event("encounter_ended", {"outcome": result}))
	var scene = load("res://scenes/encounter.tscn").instantiate()
	root.add_child(scene)
	current_scene = scene
	game = scene
	sim.stop()
	for slot in range(4):
		var skill = game._player_sim._skill_for_slot(slot)
		skill_resource_costs.append(skill.requires_resource if skill != null else null)
	_write("initial.json", {"session": session, "seed": run_state.seed, "boss": str(game._boss.def.id),
		"tier": str(run_state.tier_id), "class": str(run_state.selected_class_id),
		"user_dir": OS.get_user_data_dir(), "facts": _facts(),
		"replay_clock": "request" if request_clock else "wall"})
	var path := mailbox.path_join("request.json")
	while true:
		if request_clock:
			# The host owns the mailbox. Keep the whole engine at the current
			# boundary while it waits, including physics and idle scene processing.
			while not FileAccess.file_exists(path):
				OS.delay_msec(2)
		else:
			await process_frame
			if not FileAccess.file_exists(path):
				continue
		var request = JSON.parse_string(FileAccess.get_file_as_string(path))
		DirAccess.remove_absolute(path)
		if request.get("stop", false):
			quit()
			return
		await _execute(request)

func _execute(request: Dictionary) -> void:
	var frames: Array = []
	events.clear()
	var before := _facts()
	var rng_before: int = rng.state
	var action_seq_before: int = game._player_sim.action_seq
	var frames_to_run := mini(int(request["frames"]), tick_limit - sim.tick_id)
	var begin := -1
	var condition: Dictionary = request.get("condition", {})
	for i in frames_to_run:
		if result != "" or game._player_sim.is_dead:
			break
		await physics_frame
		if begin < 0 and i >= int(request["offset"]) and _condition_met(condition):
			begin = i
		var enabled: bool = begin >= 0 and i < begin + int(request["hold"])
		var movement := Vector3.ZERO
		var coords: Array = request["move"]
		if enabled:
			movement = Vector3(float(coords[0]), 0.0, float(coords[1]))
		var move_frame := {"move_dir": movement, "aim_point": game._boss.global_position,
			"attack": enabled and request["button"] == "attack",
			"counter": enabled and request["button"] == "counter",
			"dodge": enabled and request["button"] == "dodge",
			"skills": int(request["skills"]) if enabled else 0}
		input.qa_drive = move_frame
		sim.active = true
		sim._physics_process(DT)
		sim.stop()
		var p = game._player_sim
		frames.append({"tick": sim.tick_id, "issued": enabled, "latched": {"move": _vec(input.move_dir),
			"attack": input.attack, "counter": input.counter, "dodge": input.dodge, "skills": input.skills},
			"action_seq": p.action_seq, "animation": p.action_anim, "state": _facts(), "rng_state": rng.state})
	input.qa_drive = {}
	_write("response.json", {"id": request["id"], "session": session, "action": request["action"],
		"status": "completed" if not frames.is_empty() else "rejected",
		"before": before, "after": _facts(), "frames": frames, "events": events,
		"action_seq_before": action_seq_before, "rng_before": rng_before, "rng_after": rng.state})

func _condition_met(condition: Dictionary) -> bool:
	if condition.is_empty():
		return true
	var value = _facts()[condition["field"]]
	if condition.has("index"):
		value = value[int(condition["index"])]
	if condition["op"] == "lte":
		return float(value) <= float(condition["value"])
	return float(value) >= float(condition["value"])
