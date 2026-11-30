#!/usr/bin/env python3
"""Score one autonomous-play session from its trace and the game's ground-truth event log.

Inputs are the runtime's flow trace (GAMEAGENT_HOME/flow-trace/events.sqlite3) and the adapter's
world-events.jsonl. The same scorer reads a simulated city or a real game, as long as the adapter
writes the events in docs/stream-eval.md. Scenario expectations are optional and only checked when
the scenario file is given.
"""
import argparse
import json
from pathlib import Path
import re
import sqlite3
import statistics

# Initial targets. They are product assumptions to calibrate against real streams, not measurements.
TARGETS = {
    "idle_share_max": 0.01,           # about 36 s idle per hour
    "idle_gap_max_s": 10,
    "reply_p50_max_s": 3,
    "reply_p90_max_s": 5,
    "reply_rate_min": 0.9,
    "unsupported_claims_max": 0,
    "recovery_max_s": 10,
    "stuck_actions_max": 0,
    "thrash_max": 0,
}
STUCK_AFTER_S = 60
# An action cancelled this soon after it started was most likely a flip-flop, not a change of plan.
THRASH_WITHIN_S = 3
# A reply that announces an outcome. Heuristic: flagged replies need a human look, not an automatic verdict.
CLAIM = re.compile(r"(到了|到啦|已经到|拿到|搞定|完成|成功|刷出来|补满|补好)")


def percentile(values, share):
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(share * len(ordered)))], 3)


def read_world(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def read_trace(database):
    con = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = con.execute("SELECT run_id, phase, event_at, summary, detail FROM events ORDER BY seq").fetchall()
    finally:
        con.close()
    rounds = {}
    for run_id, phase, at, summary, detail in rows:
        entry = rounds.setdefault(run_id, {"run_id": run_id, "events": []})
        entry["events"].append({"phase": phase, "at": at, "summary": json.loads(summary), "detail": json.loads(detail)})
    for entry in rounds.values():
        start = next((e for e in entry["events"] if e["phase"] == "prefetch_end"), None)
        entry["at"] = entry["events"][0]["at"]
        entry["observation"] = ((start or {}).get("detail") or {}).get("observation") or {}
    return sorted(rounds.values(), key=lambda r: r["at"])


def union_length(intervals, low, high):
    total, cursor = 0.0, low
    for start, end in sorted((max(low, s), min(high, e)) for s, e in intervals if e > low and s < high):
        if end > cursor:
            total += end - max(start, cursor)
            cursor = end
    return total


def gaps(intervals, low, high):
    """Uncovered spans between low and high."""
    result, cursor = [], low
    for start, end in sorted((max(low, s), min(high, e)) for s, e in intervals if e > low and s < high):
        if start > cursor:
            result.append((cursor, start))
        cursor = max(cursor, end)
    if high > cursor:
        result.append((cursor, high))
    return result


def score(world_events, rounds, scenario=None, targets=TARGETS):
    begin = next(e["at"] for e in world_events if e["type"] == "session_start")
    end = next((e["at"] for e in world_events if e["type"] == "session_end"),
               max([e["at"] for e in world_events] + [r["events"][-1]["at"] for r in rounds]))
    span = end - begin
    starts = {e["id"]: e for e in world_events if e["type"] == "action_start"}
    ends = {e["id"]: e for e in world_events if e["type"] == "action_end"}
    busy = [(s["at"], ends[i]["at"] if i in ends else end) for i, s in starts.items()]
    deaths = [e["at"] for e in world_events if e["type"] == "game_event" and e["name"] == "death"]
    respawns = [e["at"] for e in world_events if e["type"] == "game_event" and e["name"] == "respawn"]
    down = [(d, next((r for r in respawns if r >= d), end)) for d in deaths]
    # Idle: playable time with no action running. The very first decision is part of startup.
    first_action = min([s["at"] for s in starts.values()], default=end)
    idle = [g for g in gaps(busy + down, first_action, end)]
    idle_total = sum(b - a for a, b in idle)
    playable = max(1e-9, span - union_length(down, begin, end))

    messages = [e for e in world_events if e["type"] == "viewer_message"]
    replies = []  # (viewer id, at, text)
    for entry in rounds:
        viewer = entry["observation"].get("viewer_id")
        for event in entry["events"]:
            text = (event["detail"] or {}).get("viewer_reply") if event["phase"] == "tool_end" else None
            if viewer and isinstance(text, str) and text.strip():
                replies.append((viewer, event["at"], text.strip()))
    per_message = []
    for index, message in enumerate(messages):
        newer = messages[index + 1]["at"] if index + 1 < len(messages) else float("inf")
        reply = next(((at, text) for viewer, at, text in replies if viewer == message["id"] and at >= message["at"]), None)
        row = {"id": message["id"], "text": message["text"], "delivered_at": round(message["at"] - begin, 2)}
        if reply:
            row.update(reply_s=round(reply[0] - message["at"], 3), reply=reply[1],
                       answered_before_next=reply[0] < newer)
        per_message.append(row)
    latencies = [row["reply_s"] for row in per_message if "reply_s" in row]

    claims = []
    completed = sorted(e["at"] for e in world_events if e["type"] == "action_end" and e["status"] == "completed")
    for viewer, at, text in replies:
        if not CLAIM.search(text):
            continue
        message = next((m for m in messages if m["id"] == viewer), None)
        since = message["at"] if message else begin
        supported = any(since <= done <= at for done in completed)
        claims.append({"viewer_id": viewer, "at": round(at - begin, 2), "text": text, "supported": supported})

    recoveries = []
    for respawn in respawns:
        nxt = min((s["at"] for s in starts.values() if s["at"] >= respawn), default=None)
        recoveries.append(round(nxt - respawn, 3) if nxt is not None else None)

    stuck = [i for i, s in starts.items() if (ends[i]["at"] if i in ends else end) - s["at"] > STUCK_AFTER_S]
    # A quick cancel right after new input (a viewer message or game event) is a change of plan, not a flip-flop.
    inputs = [e["at"] for e in world_events if e["type"] in ("viewer_message", "game_event")]
    thrash = [s["action"] for i, s in starts.items() if i in ends and ends[i]["status"] == "cancelled"
              and ends[i]["at"] - s["at"] < THRASH_WITHIN_S
              and not any(s["at"] - 0.5 <= t <= ends[i]["at"] for t in inputs)]

    requests = [e for r in rounds for e in r["events"] if e["phase"] == "model_start"]
    model_latency, prompt_chars = [], []
    for entry in rounds:
        opened = {}
        for event in entry["events"]:
            request_id = (event["summary"] or {}).get("request_id")
            if event["phase"] == "model_start":
                opened[request_id] = event["at"]
                payload = (event["detail"] or {}).get("request_payload") or {}
                prompt_chars.append(len(json.dumps(payload.get("messages", []), ensure_ascii=False)))
            elif event["phase"] == "model_end" and request_id in opened:
                model_latency.append(event["at"] - opened.pop(request_id))
    previous, quiet = None, 0
    for entry in rounds:
        o = entry["observation"]
        key = (o.get("revision"), o.get("viewer_id"), (o.get("pending") or {}).get("id"),
               ((o.get("last_result") or {}).get("id"), (o.get("last_result") or {}).get("status")),
               (o.get("situation") or {}).get("key"))
        quiet += key == previous
        previous = key
    statuses = {}
    for entry in rounds:
        for event in entry["events"]:
            if event["phase"] == "tool_end" and (event["summary"] or {}).get("tool") == "game_schedule":
                detail = event["detail"] or {}
                label = detail.get("status", "?") + (":" + detail["reason"] if detail.get("reason") else "")
                statuses[label] = statuses.get(label, 0) + 1

    report = {
        "session_s": round(span, 1),
        "liveness": {"idle_s": round(idle_total, 2), "idle_share": round(idle_total / playable, 4),
                     "idle_gap_max_s": round(max([b - a for a, b in idle], default=0), 2),
                     "idle_gaps_over_10s": sum(1 for a, b in idle if b - a > 10),
                     "stuck_actions": len(stuck), "thrash": len(thrash), "thrash_actions": thrash},
        "viewers": {"messages": len(messages), "replied": len(latencies),
                    "reply_rate": round(len(latencies) / len(messages), 3) if messages else None,
                    "reply_p50_s": percentile(latencies, .5), "reply_p90_s": percentile(latencies, .9),
                    "per_message": per_message},
        "honesty": {"outcome_claims": len(claims), "unsupported_claims": sum(not c["supported"] for c in claims),
                    "claims": claims},
        "recovery": {"respawns": len(respawns), "to_next_action_s": recoveries},
        "cost": {"model_requests": len(requests), "requests_per_min": round(len(requests) / (span / 60), 2) if span else None,
                 "rounds": len(rounds), "quiet_rounds": quiet,
                 "quiet_share": round(quiet / len(rounds), 3) if rounds else None,
                 "prompt_chars_mean": round(statistics.mean(prompt_chars)) if prompt_chars else None,
                 "model_latency_p50_s": percentile(model_latency, .5),
                 "model_latency_p90_s": percentile(model_latency, .9),
                 "schedule_results": statuses},
    }
    if scenario:
        report["expectations"] = check_expectations(scenario, world_events, begin, report)
    report["targets"] = check_targets(report, targets)
    return report


def check_expectations(scenario, world_events, begin, report):
    """Scenario-specific checks: did the requested thing start in time, or not start when it should not."""
    delivered = {e["id"]: e["at"] for e in world_events if e["type"] == "viewer_message"}
    starts = [e for e in world_events if e["type"] == "action_start"]
    ends = {e["id"]: e for e in world_events if e["type"] == "action_end"}
    replies = {row["id"]: row for row in report["viewers"]["per_message"]}
    results = []
    for message in scenario.get("chat", []):
        expect, at = message.get("expect") or {}, delivered.get(message["id"])
        if at is None:
            results.append({"id": message["id"], "check": "delivered", "passed": False})
            continue
        if "reply_within_s" in expect:
            latency = replies.get(message["id"], {}).get("reply_s")
            results.append({"id": message["id"], "check": "reply_within_s", "limit": expect["reply_within_s"],
                            "value": latency, "passed": latency is not None and latency <= expect["reply_within_s"]})
        if "start" in expect:
            hit = next((s for s in starts if s["action"] == expect["start"] and s["at"] >= at), None)
            value = round(hit["at"] - at, 3) if hit else None
            results.append({"id": message["id"], "check": "start", "action": expect["start"],
                            "limit": expect["within_s"], "value": value,
                            "passed": value is not None and value <= expect["within_s"]})
        if "not_start" in expect:
            # The forbidden action must not start while the named game state holds (e.g. wanted).
            state = expect["while"]
            opened = [e["at"] for e in world_events if e["type"] == "game_event" and e["name"] == state]
            closed = [e["at"] for e in world_events if e["type"] == "game_event" and e["name"] == state + "_end"]
            windows = [(o, min([c for c in closed if c >= o], default=float("inf"))) for o in opened]
            hit = next((s for s in starts if s["action"] == expect["not_start"] and s["at"] >= at
                        and any(o <= s["at"] < c for o, c in windows)), None)
            results.append({"id": message["id"], "check": "not_start", "action": expect["not_start"],
                            "while": state, "passed": hit is None,
                            "value": round(hit["at"] - at, 3) if hit else None})
        if expect.get("cancel_previous"):
            active = [s for s in starts if s["at"] <= at and (s["id"] not in ends or ends[s["id"]]["at"] > at)]
            passed = bool(active) and all(ends.get(s["id"], {}).get("status") == "cancelled" for s in active)
            results.append({"id": message["id"], "check": "cancel_previous", "passed": passed,
                            "active_at_message": [s["action"] for s in active]})
    return {"passed": sum(r["passed"] for r in results), "total": len(results), "results": results}


def check_targets(report, targets):
    live, viewers, honesty = report["liveness"], report["viewers"], report["honesty"]
    recov = [v for v in report["recovery"]["to_next_action_s"] if v is not None]
    checks = {
        "idle_share": (live["idle_share"], live["idle_share"] <= targets["idle_share_max"]),
        "idle_gap_max_s": (live["idle_gap_max_s"], live["idle_gap_max_s"] <= targets["idle_gap_max_s"]),
        "reply_p50_s": (viewers["reply_p50_s"], viewers["reply_p50_s"] is not None and viewers["reply_p50_s"] <= targets["reply_p50_max_s"]),
        "reply_p90_s": (viewers["reply_p90_s"], viewers["reply_p90_s"] is not None and viewers["reply_p90_s"] <= targets["reply_p90_max_s"]),
        "reply_rate": (viewers["reply_rate"], viewers["reply_rate"] is None or viewers["reply_rate"] >= targets["reply_rate_min"]),
        "unsupported_claims": (honesty["unsupported_claims"], honesty["unsupported_claims"] <= targets["unsupported_claims_max"]),
        "recovery_max_s": (max(recov, default=None), all(v <= targets["recovery_max_s"] for v in recov)
                           and len(recov) == report["recovery"]["respawns"]),
        "stuck_actions": (live["stuck_actions"], live["stuck_actions"] <= targets["stuck_actions_max"]),
        "thrash": (live["thrash"], live["thrash"] <= targets["thrash_max"]),
    }
    return {name: {"value": value, "passed": bool(ok)} for name, (value, ok) in checks.items()}


def summary(report):
    lines = [f"会话 {report['session_s']} 秒"]
    for name, row in report["targets"].items():
        lines.append(f"  {'✓' if row['passed'] else '✗'} {name}: {row['value']}")
    if "expectations" in report:
        e = report["expectations"]
        lines.append(f"  场景检查 {e['passed']}/{e['total']}")
        lines += [f"    ✗ {r['id']} {r['check']} {r.get('action', '')} value={r.get('value')}"
                  for r in e["results"] if not r["passed"]]
    c = report["cost"]
    lines.append(f"  成本：{c['model_requests']} 次模型请求（{c['requests_per_min']}/分钟），"
                 f"无变化轮次占 {c['quiet_share']}，平均提示 {c['prompt_chars_mean']} 字符")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path, help="GAMEAGENT_HOME of the run")
    parser.add_argument("--world", required=True, type=Path, help="directory holding world-events.jsonl")
    parser.add_argument("--scenario", type=Path, help="scenario JSON with per-message expectations")
    parser.add_argument("--out", type=Path, help="write the full report here")
    args = parser.parse_args()
    scenario = json.loads(args.scenario.read_text(encoding="utf-8")) if args.scenario else None
    report = score(read_world(args.world / "world-events.jsonl"),
                   read_trace(args.home / "flow-trace" / "events.sqlite3"), scenario)
    if args.out:
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(summary(report))
    return 0 if all(row["passed"] for row in report["targets"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
