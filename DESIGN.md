# Runtime boundaries

[简体中文](DESIGN.zh-CN.md)

Each section states what the runtime promises, what it assumes, what that costs, and the signals that mean the decision should be revisited.

## Decision pacing and spatial information

- The runtime samples continuously. Each physical action owns its executor exclusively, and the model can evaluate the latest scene at the same time. A confirmed completion, a loss of control or a change in a key precondition invalidates the earlier judgment.
- A local game session is assumed to have one action writer. The adapter submits intents quickly, confirms results with game receipts that can be correlated, and distinguishes continuous position updates from events that change the available actions.
- The current observation is sampled every 250 ms by default. Only the latest snapshot is kept, together with confirmed results and the most recent in-flight judgment. While an action continues, each turn is followed by a judgment on the next fresh sample. A key state change can preempt a stale judgment.
- If model review stalls the character, a completion event queues behind a stale answer, or plain position changes keep interrupting reasoning, check the intent boundaries, the observation revision and the execution evidence.

## Model and environment

- **Promise.** The runtime owns turns, the model session, restricted tools and tracing. The adapter owns gameplay, goals, candidates and the judgment of results.
- **Assumption.** One local user supplies a trusted adapter that can describe a consistent scene by session, revision and time.
- **Cost.** The first version uses enumerable action IDs. Large continuous parameters need the adapter to provide candidates first.
- **Revisit when** a new game requires changing the main loop, or the candidate list grows too large or misses reasonable choices.

**Directory matches in user instructions**

- Directory matches that can be submitted now are listed before the entry actions and, like any other action, can be submitted by that turn's number.
- Matches use the names and aliases the adapter provides. The executor validates the action against the latest scene.
- The directory still shows the matched places and their distances. At most four text hits per directory go into the first frame; other items can be looked up by name.
- If the model keeps holding an old action while the directory already has a match, check the numbered candidates the model saw, the ID it actually submitted and the game receipt.

## Continuous routes

- **Promise.** When the adapter enables `travel`, the model can walk to a landmark with one decision. The runtime executes step by step, each step a separate intent and receipt, and recomputes the route after every step from the new observation. It hands control back to the model as soon as the goal, the scene or a pending state changes, or the route becomes invalid.
- **Assumption.** A route only moves the character, and the observations the adapter exposes are enough to notice events on the way that deserve a new decision.
- **Cost.** The model is not called on the way, so only changes the adapter exposes can stop a route. Routes are not persisted; after an interruption the model decides again.
- **Revisit when** routes often stop with `no_progress` or `route_lost`, or an event that needed the model's judgment was missed on the way.

## Tool-call channel

- **Promise.** The model's tool calls are handled in order by one resident environment process, one request and one receipt per line. Intents are still persisted before the adapter is called, and reconciliation after a process interruption is unchanged.
- **Assumption.** The adapter reads the scene from `root` or from the game itself; module variables do not hold game state.
- **Cost.** On an error, a timeout, extra output or a change to the adapter file, the process is discarded and the next call starts a new one, adding about 150 ms to that first call.
- **Revisit when** an adapter needs to keep a session in memory, needs concurrent tool calls, or the resident process keeps growing in memory.

## Actions and recovery

- **Promise.** The runtime holds exclusive locks on the environment and the run directory, records the intent before submitting, and makes accepted, completed and unknown outcomes visible separately.
- **Assumption.** The executor rechecks preconditions at the last moment, can correlate the original intent and keeps the receipt.
- **Cost.** If the executor loses a result, the environment waits for verification. Model waits and periodic rechecks also add latency.
- **Revisit when** effects are duplicated, pending intents never converge, or several executors need to share control.

**Cancellation receipts that add a proof of stop**

- When the same cancellation receipt later carries a proof of stop, the runtime decides again whether the current goal is complete.
- The adapter verifies that the game actually stopped and writes the proof into the original receipt.
- Only whether the proof holds is compared. Position and speed keep updating as ordinary observations.
- If the proof is complete but the goal keeps waiting, check the observation snapshot and the trigger record of the next turn.

## Sessions and records

- **Promise.** Each turn reads a fresh observation, and model decisions and tool results can be queried per turn. The session rotates when it grows too large.
- **Assumption.** Goals, progress and environment evidence can be recovered from the adapter. Model and interface errors are met with bounded waits and backoff.
- **Cost.** Older conversation is not all sent to the next turn. SQLite and past sessions use local storage.
- **Revisit when** the model loses goals across turns, observations stay stale, or tracing affects disk use or decision latency.

## Model network stalls

- **Promise.** A model request is aborted when the response headers, or data on a streaming response, take more than 12 seconds. After a backoff the runtime judges again from the latest observation, while the adapter keeps advancing and verifying game actions.
- **Assumption.** Common models return headers within 12 seconds and keep streaming data. One local runtime instance holds the configuration and the game execution lease exclusively.
- **Cost.** Repeated failures use a backoff that starts at 1 second. When a response occasionally pauses for more than 12 seconds, the late model output is discarded; actions already submitted are still confirmed by their original receipts.
- **Revisit when** normal models time out often, the same request is retried at several layers, observations stall along with the network, or a submitted action is replayed after recovery.

## Task judgments

- **Promise.** For each game session and user command, the runtime saves the current intent, expected effect, recheck condition and finishing condition that the model proposed after accepting a scene. Actions are still verified by the adapter. Rejected or expired judgments do not update the task.
- **Assumption.** The scope of the current command is set by `session`, `goal` and `goal_id`. The adapter exposes relevant changes in the observation, and the model can schedule a single recheck 1 to 600 seconds later within the same action or observation.
- **Cost.** Only the latest strategic judgment is kept, and the model interprets the wording of conditions. A new command starts from a new scope, and task state is written locally with each valid tool result.
- **Revisit when** stable actions are interrupted repeatedly, the end of an action is mistaken for the whole delegation being done, rechecks expire, or judgments from an old command leak into a new one.

## Action feedback and review

- **Promise.** A change of goal or session, a terminated action, or entering a phase that requires taking over can abort an old judgment. Other scene changes go into the next turn, with before-and-after facts where they apply.
- **Assumption.** The runtime can tell whether a turn is still valid from the current session, goal, action identity, terminal receipt and `ongoing.requires_action`. At execution time, candidates, revision and validity window are checked against the latest scene.
- **Cost.** A scene change during validation can cause a rejection, after which judgment continues on the new snapshot. One extra submission of the same instruction within the original deadline is allowed only if the same candidate and its content still match in the new snapshot.
- **Revisit when** ordinary game feedback keeps aborting model requests, stale judgments get executed, or an old model request survives after the actual action ended.

- **Promise.** While an action is in progress, the adapter can offer parallel operations and execution-mode handovers at the same control entry. Action ownership is kept, and the actual execution mode is updated only after the game confirms it.
- **Assumption.** The adapter can verify compatibility when the game actually executes, and can distinguish a request that was received from one that took effect.
- **Cost.** One operation is submitted per turn. While confirmation is delayed the original action identity is kept, and the model keeps reading the latest scene and choosing from the available candidates.
- **Revisit when** the same player ends up with two competing executors, a failed handover is recorded as a success, or a handover that should be possible has to wait for the old action to finish on its own.

- **Promise.** An action in progress is reviewed again every turn. The adapter can expose a stable `trigger`, `feedback` with a reason, and `depends_on`, a list of the capability IDs the action really depends on, in `ongoing`. The most recent action carries the feedback already observed.
- **Assumption.** The adapter can tell progress, normal waiting and stalling apart, and provides state changes that are stable enough. The model still decides the next step under the task's constraints.
- **Cost.** Actions in progress add model calls. The next turn waits for the current one to end and for a fresh sample, while the game keeps executing actions it already accepted.
- **Revisit when** jitter in unrelated capabilities interrupts actions, extra between-turn timers appear during a stable action, or the same ineffective approach is repeated after the goal changes.

- **Promise.** When the same goal can only keep the original action, control submissions are still bound by the original validity window. The model keeps receiving the execution phase as judged from the game's latest observation.
- **Assumption.** The adapter can correlate in-flight receipts with the original action, and updates the observation when the effect stalls, fails or completes. The runtime checks the session, goal, original action and control ID.
- **Cost.** While an effect is in progress there can be observe-only judgment turns. Candidates reflect the effect's state promptly.
- **Revisit when** the runtime claims an effect is progressing while the game has stalled, a new instruction does not take effect, or the model's judgment is interrupted by gaps that only wait for receipts.

### Correcting a submission when the game requires a next action

- **Promise.** When an action is clearly rejected and the adapter still requires a next step, the runtime corrects from a fresh observation, at most twice in a stable scene. When a candidate number appears together with the current task ID and that ID only refers to the running task, the candidate number is used.
- **Assumption.** The adapter's `requires_action` means it is waiting for a valid, executable next decision. A rejection means the submission had no effect; unknown results are still confirmed by game receipts.
- **Cost.** Scenes that clearly wait for an action can take one extra model turn to correct. Candidate numbers still point to the actions actually offered in that turn, and the goal, current task and candidate validity are checked on submission.
- **Revisit when** the scene has follow-up options but keeps waiting, two genuinely conflicting choices are both accepted, or the game executes the original action during consecutive corrections.

- **Promise.** When an action under the same delegation stops at a phase that clearly needs a next step, an unconditional observation returns feedback saying the action should continue. That turn can choose the next step, using the existing correction rules when needed.
- **Assumption.** The adapter sets `requires_action` when the game has paused execution and the scene already offers follow-up candidates. The delegation identity of the goal and of the running action must match.
- **Cost.** When it must continue, the model has to submit a control; when there is a real reason to wait it can register a recheck time. A new goal from the user is handled by its own intent.
- **Revisit when** correction fires during normal execution or when the user explicitly asked to wait, or an unconditional observation suspends a scene that still has executable actions.

## Recovering from a rejected finish

- **Promise.** The model can use `completed_after: "latest"` to refer to the last receipt it saw. The runtime rechecks the receipt, the goal and the acceptance conditions, and lists the specific missing items when the evidence is not enough.
- **Assumption.** The adapter can correlate game receipts with the current goal, and the model decides from observations whether the whole delegation is complete.
- **Cost.** When the scene or the last receipt changes, the model observes again before finishing. A full receipt ID is still accepted as input.
- **Revisit when** a receipt from a previous goal is wrongly accepted, the model cannot finish after the scene settles, or requests repeat while the scene is unchanged.
