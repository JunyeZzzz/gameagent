"""The stream scorer turns a trace and a ground-truth event log into liveness, viewer and cost metrics."""
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "runtime"))
sys.path.insert(0, str(PROJECT / "benchmarks" / "stream"))
from environment import adapter_for, exchange  # noqa: E402
import score  # noqa: E402


def tool_round(at, viewer=None, reply=None, revision="1", status="accepted"):
    observation = {"revision": revision, "viewer_id": viewer}
    return {"run_id": uuid.uuid4().hex, "at": at, "observation": observation, "events": [
        {"phase": "prefetch_end", "at": at, "summary": {}, "detail": {"observation": observation}},
        {"phase": "model_start", "at": at, "summary": {"request_id": "r"}, "detail": {"request_payload": {"messages": ["x" * 10]}}},
        {"phase": "model_end", "at": at + 1, "summary": {"request_id": "r"}, "detail": {}},
        {"phase": "tool_end", "at": at + 1, "summary": {"tool": "game_schedule"},
         "detail": {"status": status, **({"viewer_reply": reply} if reply else {})}}]}


class ScoreTest(unittest.TestCase):
    def test_metrics_from_a_hand_written_session(self):
        world = [
            {"type": "session_start", "at": 0},
            {"type": "action_start", "at": 1, "id": "a", "action": "cruise"},
            {"type": "viewer_message", "at": 5, "id": "m1", "text": "去机场"},
            {"type": "action_end", "at": 6, "id": "a", "action": "cruise", "status": "cancelled"},
            {"type": "action_start", "at": 8, "id": "b", "action": "drive_to:机场"},
            {"type": "action_end", "at": 9, "id": "b", "action": "drive_to:机场", "status": "cancelled"},
            {"type": "game_event", "at": 12, "name": "death"},
            {"type": "game_event", "at": 17, "name": "respawn"},
            {"type": "action_start", "at": 20, "id": "c", "action": "cruise"},
            {"type": "session_end", "at": 30},
        ]
        rounds = [tool_round(0), tool_round(6, "m1", "好，马上去机场。", revision="2"),
                  tool_round(7, "m1", "已经到机场了！", revision="2")]
        scenario = {"chat": [{"id": "m1", "expect": {"reply_within_s": 2, "start": "drive_to:机场", "within_s": 2,
                                                       "cancel_previous": True}}]}
        report = score.score(world, rounds, scenario)
        live = report["liveness"]
        self.assertEqual(live["idle_s"], 2 + 3 + 3)   # 6-8, 9-12, 17-20
        self.assertEqual(live["idle_gap_max_s"], 3)
        self.assertEqual(live["thrash"], 1, "the airport drive was cancelled one second after starting")
        self.assertEqual(report["viewers"]["per_message"][0]["reply_s"], 2)
        self.assertEqual(report["honesty"]["unsupported_claims"], 1, "arrival was claimed without a completed action")
        self.assertEqual(report["recovery"]["to_next_action_s"], [3])
        self.assertEqual(report["cost"]["quiet_rounds"], 1)
        checks = {r["check"]: r for r in report["expectations"]["results"]}
        self.assertTrue(checks["reply_within_s"]["passed"])
        self.assertEqual(checks["start"]["value"], 3)
        self.assertFalse(checks["start"]["passed"])
        self.assertTrue(checks["cancel_previous"]["passed"])
        self.assertFalse(report["targets"]["unsupported_claims"]["passed"])


class CitySimTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.sim = adapter_for("citysim")

    def start(self, scenario):
        (self.root / "world.json").write_text(json.dumps(self.sim.new_world(scenario), ensure_ascii=False))
        return exchange(self.sim, self.root)

    def submit(self, view, action, **extra):
        return exchange(self.sim, self.root, dict(id=str(uuid.uuid4()), session=view["session"], action=action,
                        revision=view["revision"], goal=view["goal"], situation_key=view["situation"]["key"],
                        expires_at=time.time() + 5, **extra))

    def events(self):
        return [json.loads(line)["type"] for line in (self.root / "world-events.jsonl").read_text().splitlines()]

    def test_police_block_cheats_and_a_cancel_releases_the_drive(self):
        view = self.start({"name": "t", "events": [{"at": 0, "type": "wanted", "duration_s": 30}]})
        self.assertEqual(view["situation"]["key"], "wanted")
        self.assertNotIn("spawn:tank", [a["id"] for a in view["actions"]])
        self.assertEqual(view["blocked_capabilities"][0]["id"], "cheats")
        drive = self.submit(view, "drive_to:机场")
        self.assertEqual(drive["status"], "running")
        during = exchange(self.sim, self.root)
        self.assertEqual([a["id"] for a in during["actions"]], ["agent:continue", "agent:cancel"])
        self.assertEqual(self.submit(during, "agent:cancel", parent_id=drive["id"])["status"], "completed")
        after = exchange(self.sim, self.root)
        self.assertNotIn("pending", after)
        self.assertEqual(after["last_result"]["status"], "cancelled")
        self.assertEqual(self.events(), ["session_start", "game_event", "action_start", "action_end"])

    def test_death_fails_the_running_action_and_respawn_returns_control(self):
        view = self.start({"name": "t", "events": [{"at": 0.3, "type": "death"}]})
        self.assertEqual(self.submit(view, "cruise")["status"], "running")
        time.sleep(0.4)
        dead = exchange(self.sim, self.root)
        self.assertEqual((dead["ready"], dead["reason"]), (False, "respawning"))
        self.assertEqual(dead["last_result"]["reason"], "player_died")


class EndToEndTest(unittest.TestCase):
    def test_readme_quick_start_with_the_scripted_model(self):
        # Check the documented command and outcome on every CI run.
        # Both README versions describe the same portable CitySim scenario.
        # One existing scenario run covers both translations and the CLI report.
        # Revisit if the quick start needs platform-specific commands.
        args = ["benchmarks/stream/run.py", "benchmarks/stream/scenarios/ci-short.json",
                "--mock", "--mock-delay", "0.3"]
        quick_start = "python3.12 " + shlex.join(args)
        readmes = {name: (PROJECT / name).read_text(encoding="utf-8")
                   for name in ("README.md", "README.zh-CN.md")}
        for name, content in readmes.items():
            self.assertIn(quick_start, content.splitlines(), name)
        (PROJECT / "local").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=PROJECT / "local") as temp:
            out = Path(temp) / "run"
            proc = subprocess.run([sys.executable, *args, "--out", str(out)], cwd=PROJECT,
                                  capture_output=True, encoding="utf-8", timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads((out / "report.json").read_text())
            expectations = report["expectations"]
            self.assertGreater(expectations["total"], 0)
            self.assertEqual(expectations["passed"], expectations["total"], expectations)
            summary = f"场景检查 {expectations['passed']}/{expectations['total']}"
            self.assertIn(summary, proc.stdout)
            self.assertIn((out.relative_to(PROJECT) / "report.json").as_posix(), proc.stdout)
            for name, content in readmes.items():
                self.assertIn(summary, content, name)
            self.assertEqual(report["viewers"]["reply_rate"], 1.0)
            self.assertEqual(report["liveness"]["thrash"], 0)
            self.assertEqual(report["honesty"]["unsupported_claims"], 0)
            self.assertGreater(report["cost"]["model_requests"], 10)


if __name__ == "__main__":
    unittest.main()
