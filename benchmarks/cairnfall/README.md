# CAIRNFALL controller investigation

Use the original CAIRNFALL project, Godot 4.7, and a configured GameAgent model key. Start from a new output path.

```sh
python3.12 benchmarks/cairnfall/collect.py local/cairnfall-trial \
  --godot /path/to/Godot --game-source /path/to/CAIRNFALL
python3.12 benchmarks/cairnfall/review_run.py local/cairnfall-trial --godot /path/to/Godot
```

The encounter starts with a new seed and an isolated, fresh profile. GameAgent plays through its ordinary adapter entry point. The learner starts with an empty history, selects native receipts from that encounter, then gets their engine timelines. A completed input segment says that the engine reached the end of the segment. Inspect action sequence, cooldowns, state changes, and settlement events to establish the gameplay effect.

The learner can alter the binding's timing, movement, or the condition at which it releases a pulse. The actual runtime executes the change. Both arms replay the same actions up to the selected receipt and then submit the same high-level action. If the learner declares a longer observation horizon, the baseline binding runs for its normal duration followed by neutral ticks. The result is unknown when the baseline state or its original measurement window fails to reproduce.

- Commitment. Store the proposal before engine execution and retain the native timelines from both arms.
- Assumption. Stock simulation and Godot's global RNG can be replayed from the same seed when presentation consumes no gameplay randomness.
- Trade-off. The benchmark pauses simulation in between GameAgent requests and measures a bounded intervention in a headless encounter.
- Reconsider when an unchanged replay diverges or when the proposed effect depends on later GameAgent decisions outside the declared observation window.

## Blind evaluation of a learned controller rule

Freeze a rule from a supported development case in the current clean experiment. The model chooses the rule's scope, outcome metric and revision criteria. Use an unused cohort directory.

```sh
python3.12 benchmarks/cairnfall/freeze_blind.py local/development local/cairnfall-cohort
python3.12 benchmarks/cairnfall/blind_run.py local/cairnfall-cohort \
  --godot /path/to/Godot --game-source /path/to/CAIRNFALL
python3.12 benchmarks/cairnfall/check_blind.py local/cairnfall-cohort
```

The runner draws fresh seeds after the freeze and uses two unobserved difficulty settings. Each stock GameAgent run supplies the high-level action stream, which the candidate replays in a separate engine. This measures differences caused by the controller over a bounded opening. Log rule exposure, actual input, engine settlement, and health loss before interpreting the learner's primary metric. The learner receives the completed cohort for revision review after the score is saved.

- Commitment. Both arms receive the same high-level intents and the candidate stays fixed until scoring ends.
- Assumption. An observed difference after a confirmed intervention is attributable to the controller in the measured action stream.
- Trade-off. Keeping the intent stream fixed limits conclusions about adaptive play and whole-game outcomes.
- Reconsider when the candidate never changes a binding, an operating point fails to reproduce, or losses move in the wrong direction. Any revised rule needs fresh holdouts.

## Native action coverage for the monitoring goal

The regular GameAgent evaluation measures the action stream that GameAgent happens to select. A low-frequency action can leave that evaluation unexposed. The coverage experiment instead uses a shuffled balanced stock menu through the same GameAgent runtime adapter. The learner inspects these new receipts, names the execution stage that failed, cites measured ticks, and proposes a bounded live binding edit.

```sh
python3.12 benchmarks/cairnfall/coverage.py local/current-development \
  --godot /path/to/Godot --game-source /path/to/CAIRNFALL
python3.12 benchmarks/cairnfall/diagnose_coverage.py local/current-development local/current-candidate
python3.12 benchmarks/cairnfall/coverage_trials.py local/current-development local/current-candidate local/current-holdout \
  --godot /path/to/Godot --game-source /path/to/CAIRNFALL
```

Each held-out seed contributes its first qualifying, non-overlapping decision-time windows, up to the count registered before scoring. The rule, seed allocation, window selections and candidate-independent scoring criteria are recorded before either intervention is evaluated. The arms replay the same native prefix and then submit the same intent and two following intents. The runner checks both engine starts, actual latch ticks, target outcomes, health loss, hit count, player damage and deaths. A seed contributes at most one independent improvement, and any registered side-effect regression prevents a pass. This horizon estimates the control change under the declared opportunity sampling. Live-policy win rate requires its own experiment.

Use `--closed-own-trial CANDIDATE COHORT` on the development command after a completed clean trial to add its verified feedback to the learner's next development pass. The next holdout excludes every seed already consumed by that chain. Prefix retries are bounded and occur only before either intervention was issued. Retry history remains in the paired report.

Use `lab_coverage.py DEV CANDIDATE --godot /path/to/Godot` in place of `diagnose_coverage.py` to require a development result before freezing. The learner can inspect native receipts, select and execute binding variants, and freeze a rule only after its selected probe improves the metric at the original recorded state with the same side-effect guards. Both arms must show the intended latch sequence. Each learner request, tool result, and rejected proposal is recorded in the candidate directory. Development probes are outside the held-out cohort.

After a closed cohort, `lab_coverage.py` can combine `--closed-own-trial PREVIOUS_CANDIDATE PREVIOUS_COHORT` with `--reuse-verified-probes PREVIOUS_CANDIDATE`. It admits only improvements from the same development catalog with both raw engine receipts present. Closed blind results inform revision, while the revised candidate still needs its own unseen cohort.

Repeat `--closed-own-trial` to compare several closed cohorts of one frozen rule. The learner can request paired frame timelines using their listed closed case references.

- Commitment. Supply only closed, attributable trials from this learner's experiment. Keep development and closed case references separate at execution.
- Assumption. Each measured pair's scored receipt IDs still identify the stored engine traces.
- Trade-off. List the closed outcomes up front and send their frame timelines when the learner selects a case. Both successful and unsuccessful outcomes remain visible.
- Reconsider if a measured receipt is missing, the model cannot resolve the outcome from the available frames, or the same evidence reaches the next holdout.

The standard cohort visits stock input boundaries. Pass `--observed-frames` for a new frozen candidate to predeclare that every observed frame can be a decision state. For an unchanged candidate, pass `--frame-replication-of PREVIOUS_COHORT` to additionally record the earlier closed cohort and exclude its seeds. The acceptance thresholds and per-opening cap carry over. At an interior decision, both control arms run the same shortened stock prefix and then issue the same high-level intent. The runner compares their native states and guards at that actual decision before either intervention.

- Commitment. Sample the first non-overlapping eligible decisions without consulting either arm's outcome. Record the decision clock and excluded seeds before collecting the cohort.
- Assumption. The stock bridge can end a request at a specified prefix frame while preserving that input up to the decision.
- Trade-off. The frame replication measures a control issued at an observed combat frame, with additional replay cost. Stock-boundary and frame-sampled cohorts remain separate results.
- Reconsider when the shortened prefixes differ, the frozen rule changes its live decision, or the full follow-up horizon cannot be verified.

With observed frames, pass `--spread-eligible-frames` to draw one decision uniformly from each consecutive run of eligible ticks. The opening seed fixes the draw. Runs are visited in order and selections respect the same non-overlap and per-opening limits.

- Commitment. Register the sampling mode before collecting openings. Use only the same frozen rule's eligibility inputs for both sampling modes.
- Assumption. A continuous run of eligible ticks can contain distinct execution timings that should be represented.
- Trade-off. Each run contributes at most one representative. A sampled tick remains fixed once the evaluation plan is written.
- Reconsider if only one effective timing is represented or sampling depends on an outcome from either comparison arm.

Use `--replication-blocks N` with a closed source to lock a larger confirmation run before collection. Each block has the original number of fresh openings and the same tier balance. All new blocks are scored together, and a regression or unknown in any block prevents a pass.

- Commitment. Fix the number of blocks and every new seed before outcomes. Retain all scheduled comparisons and exclude the closed source and its predecessors.
- Assumption. The original eligibility and measurement protocol can be replicated in additional opening seeds.
- Trade-off. Additional blocks increase exposure and the chance of detecting a rare regression. Earlier results stay recorded as separate cohorts.
- Reconsider if active windows remain sparse, a guard fails, or the frozen candidate or sampling protocol differs from the closed source.

Pass `--request-clock` to freeze the headless engine between mailbox requests and run active input frames on a fixed 60 Hz clock. Coverage and both replay arms use the same clock. The engine reports that clock in its opening receipt, and each replay decision must exactly match the coverage facts and RNG as well as its paired arm.

- Commitment. Preserve raw frame, state, event and latch comparisons under variable host wait time.
- Assumption. The mailbox host runs separately from the headless engine and can issue a request while the engine is stopped at a frame boundary.
- Trade-off. Idle scene time stops with the engine in this cohort. The measured horizon remains in stock simulation ticks, and the earlier cohort retains its own result.
- Reconsider if the engine misses a request, the stock decision cannot be reproduced, or raw prefixes diverge under the fixed clock.

- Commitment. The learner sees current development receipts and the declared controller interface. No held-out outcomes or inherited tactics enter the proposal.
- Assumption. A native prefix with matching frames, events, state and RNG can establish a comparable decision-time state in two fresh engines.
- Trade-off. The coverage driver obtains opportunities without waiting for the regular dialogue model to choose the affected action. Coverage measures effects at those opportunities rather than their unprompted frequency.
- Reconsider if qualifying actions are still rare, a prefix diverges, a change is unconfirmed by native inputs, or a primary gain violates a predeclared guard.
