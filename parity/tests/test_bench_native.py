"""测速必须验证最后结果，且错误不能被当成有效吞吐量。"""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from parity.bench_native import capture_delta, latency_summary, run_benchmark
from parity.compare import HostError
from parity.run_bench_host import prepare_run
from parity.semantic import ActionKey, BoundAction


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Client:
    def __init__(self, clock, fail=False, fail_health=(), fail_state=False):
        self.clock, self.fail = clock, fail
        self.fail_health = fail_health
        self.health_reads = 0
        self.state_reads = 0
        self.fail_state = fail_state
        self.posts = []

    def request(self, method, path, payload=None):
        if path == "/api/health":
            self.health_reads += 1
            if self.health_reads in self.fail_health:
                raise HostError(f"health read {self.health_reads} failed")
            return {"ok": True, "fastMode": "Instant", "pid": 123,
                    "captureCount": self.health_reads * 10,
                    "captureElapsedMs": self.health_reads * 20.0}
        self.posts.append((method, path, payload))
        self.clock.now += 0.2
        if self.fail:
            raise HostError("POST failed")
        return {"revision": 2, "status": "busy"}

    def state(self):
        self.state_reads += 1
        if self.fail_state:
            raise HostError("GET state failed")
        return {"revision": 3, "status": "ready", "capture": "after failed POST"}


class BenchmarkTests(unittest.TestCase):
    def run_fake(self, statuses, *, fail_post=False, expected_mode="instant", fail_health=(), fail_state=False):
        clock = Clock()
        client = Client(clock, fail_post, fail_health, fail_state)
        steps = []

        def step(*args):
            clock.now += 0.001
            steps.append(args)
            return True

        rc = SimpleNamespace(step=step)
        key = ActionKey("move", (0, 1))
        projection = SimpleNamespace(actions=[BoundAction(key, (4, 0, 1))], screen="map",
                                     revision=1, public_state={"hp": 80})
        results = iter(statuses)

        def compare(*args, **kwargs):
            # 故意让核对很慢，验证它没有被算进 native roundtrip。
            clock.now += 2.0
            return {"status": next(results)}, projection, projection

        waits = []

        def ready(*args, **kwargs):
            waits.append(kwargs)
            clock.now += 0.3
            return {"status": "ready", "revision": len(waits)}

        with tempfile.TemporaryDirectory() as directory, \
             patch("parity.bench_native.compare_decision", side_effect=compare), \
             patch("parity.bench_native.wait_for_ready", side_effect=ready), \
             patch("parity.bench_native.native_request_for_candidate", return_value={"revision": 1, "actionId": "a0"}):
            summary = run_benchmark(client, rc, object(), Path(directory), actions=[key],
                                    expected_mode=expected_mode, clock=clock)
            saved = json.loads((Path(directory) / "summary.json").read_text())
            frames = [p.name for p in Path(directory).glob("*.json")]
        return summary, saved, client, steps, waits, frames

    def test_complete_requires_final_check_and_excludes_comparison_time(self):
        summary, saved, client, steps, waits, frames = self.run_fake([
            "aligned_supported_subset", "aligned_supported_subset"])
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["aligned_decisions"], 2)
        self.assertEqual(summary["actions_completed"], 1)
        self.assertEqual(len(steps), 1)
        self.assertEqual(len(client.posts), 1)
        self.assertEqual(saved["steps"][0]["status"], "result_verified")
        self.assertAlmostEqual(summary["latencies"]["native_roundtrip"]["total_s"], 0.5)
        self.assertAlmostEqual(summary["latencies"]["sim_step"]["total_s"], 0.001)
        self.assertAlmostEqual(summary["latencies"]["comparison"]["total_s"], 4.0)
        self.assertAlmostEqual(summary["native_host_actions_per_s"], 2.0)
        self.assertTrue(all(wait["stable_reads"] == 2 for wait in waits))
        self.assertIn("decision-0001-native.json", frames)
        self.assertEqual(summary["host_capture_delta"], {
            "available": True, "captureCount": 10, "captureElapsedMs": 20.0, "meanCaptureMs": 2.0})

    def test_final_mismatch_invalidates_completed_sequence_throughput(self):
        summary, saved, client, steps, waits, frames = self.run_fake([
            "aligned_supported_subset", "mismatch"])
        self.assertFalse(summary["complete"])
        self.assertEqual(summary["status"], "mismatch")
        self.assertEqual(summary["actions_completed"], 1)
        self.assertEqual(summary["aligned_decisions"], 1)
        self.assertIsNone(summary["native_host_actions_per_s"])
        self.assertEqual(saved["steps"][0]["status"], "executed_pending_comparison")

    def test_failed_post_snapshot_read_does_not_mask_original_failure(self):
        summary, saved, client, steps, waits, frames = self.run_fake([
            "aligned_supported_subset"], fail_post=True, fail_state=True)
        self.assertEqual(summary["error"], "POST failed")
        self.assertEqual(summary["state_after_post_error"], "GET state failed")
        self.assertEqual(client.state_reads, 1)
        self.assertEqual(len(client.posts), 1)
        self.assertEqual(steps, [])

    def test_initial_mismatch_does_not_mutate_either_backend(self):
        summary, saved, client, steps, waits, frames = self.run_fake(["mismatch"])
        self.assertEqual(summary["status"], "mismatch")
        self.assertEqual(client.posts, [])
        self.assertEqual(steps, [])
        self.assertEqual(summary["latencies"]["native_roundtrip"]["count"], 0)
        self.assertIn("decision-0000-native.json", frames)

    def test_failed_post_is_not_retried_or_counted_as_sample(self):
        summary, saved, client, steps, waits, frames = self.run_fake([
            "aligned_supported_subset"], fail_post=True)
        self.assertEqual(summary["status"], "host_error")
        self.assertEqual(len(client.posts), 1)
        self.assertEqual(steps, [])
        self.assertEqual(summary["actions_submitted"], 0)
        self.assertEqual(summary["latencies"]["native_roundtrip"]["count"], 0)
        self.assertIsNone(summary["native_host_actions_per_s"])
        self.assertEqual(client.state_reads, 1)
        self.assertIn("latest-native-after-error.json", frames)

    def test_wrong_host_mode_stops_before_game_action(self):
        summary, saved, client, steps, waits, frames = self.run_fake([], expected_mode="fast")
        self.assertEqual(summary["status"], "host_error")
        self.assertEqual(client.posts, [])
        self.assertEqual(steps, [])
        self.assertIn("fastMode", summary["error"])

    def test_latency_summary_empty_and_small_samples(self):
        self.assertIsNone(latency_summary([])["p95_ms"])
        self.assertEqual(latency_summary([0.1])["p95_ms"], 100)
        self.assertAlmostEqual(latency_summary([0.1, 0.3])["p50_ms"], 200)

    def test_final_health_failure_preserves_original_action_error(self):
        summary, saved, client, steps, waits, frames = self.run_fake([
            "aligned_supported_subset"], fail_post=True, fail_health=(2,))
        self.assertEqual(summary["error"], "POST failed")
        self.assertEqual(summary["health_after_error"], "health read 2 failed")
        self.assertFalse(summary["host_capture_delta"]["available"])
        self.assertIsNone(summary["native_host_actions_per_s"])

    def test_both_health_failures_keep_first_error_and_do_not_advance(self):
        summary, saved, client, steps, waits, frames = self.run_fake([], fail_health=(1, 2))
        self.assertEqual(summary["error"], "health read 1 failed")
        self.assertEqual(summary["health_after_error"], "health read 2 failed")
        self.assertEqual(client.posts, [])
        self.assertIsNone(summary["native_host_actions_per_s"])
        self.assertFalse(summary["host_capture_delta"]["available"])

    def test_health_stats_do_not_invalidate_verified_action_latency(self):
        summary, saved, client, steps, waits, frames = self.run_fake([
            "aligned_supported_subset", "aligned_supported_subset"], fail_health=(2,))
        self.assertTrue(summary["complete"])
        self.assertAlmostEqual(summary["native_host_actions_per_s"], 2.0)
        self.assertFalse(summary["host_capture_delta"]["available"])

    def test_capture_delta_rejects_restart_missing_and_decreasing_counters(self):
        before = {"pid": 123, "captureCount": 10, "captureElapsedMs": 25.0}
        for after in ({}, dict(before, pid=124), dict(before, captureCount=9),
                      dict(before, captureElapsedMs=24), dict(before, captureElapsedMs=float("nan"))):
            with self.subTest(after=after):
                result = capture_delta(before, after)
                self.assertFalse(result["available"])
                self.assertIsNone(result["captureElapsedMs"])


class LauncherIsolationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.stage, self.game = self.root / "stage", self.root / "Game.app"
        self.source = self.stage / "project"
        self.executable = self.stage / "HeadlessHost.app/Contents/MacOS/HeadlessHost"
        managed = self.stage / "HeadlessHost.app/Contents/Resources/data_HeadlessHost_macos_arm64"
        for path in (self.game / "Contents/Resources/Slay the Spire 2.pck", self.executable,
                     self.game / "Contents/Resources/data_sts2_macos_arm64/sts2.dll",
                     self.source / "Host.tscn", self.source / "native_fmod.gdextension",
                     self.source / "native_spine.gdextension", managed / "HeadlessHost.dll",
                     managed / "HeadlessHost.runtimeconfig.json", managed / "HeadlessHost.deps.json",
                     managed / "sts2.dll"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fixture")
        self.executable.chmod(0o700)
        self.known_hash = "9cb4f1ad8c9f284aa8fec3122ffd6d780bbf543d875c817abdd12ff63fbf12b4"
        # 小型虚构 DLL 只用于启动器测试；不读取真实游戏、不弱化生产校验。
        self.hash_patch = patch("parity.run_bench_host.hashlib.sha256",
                                return_value=SimpleNamespace(hexdigest=lambda: self.known_hash))
        self.hash_mock = self.hash_patch.start()
        self.addCleanup(self.hash_patch.stop)
        self.config = 'config_version=5\n[application]\nconfig/use_custom_user_dir=false\nconfig/custom_user_dir_name="REAL_SAVE"\n'
        (self.source / "project.godot").write_text(self.config)
        self.args = SimpleNamespace(game=self.game, run_dir=self.root / "run", mode="instant", port=18779)

    def test_existing_run_directory_is_not_reused(self):
        with patch("parity.run_bench_host.Path.home", return_value=self.root / "home"):
            run, command, env = prepare_run(self.args, self.stage)
            with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
                prepare_run(self.args, self.stage)
        self.assertTrue((run / "launch.json").is_file())

    def test_different_source_and_staged_dll_are_rejected_before_writes(self):
        self.hash_mock.side_effect = [SimpleNamespace(hexdigest=lambda: self.known_hash),
                                      SimpleNamespace(hexdigest=lambda: "different-dll")]
        with self.assertRaisesRegex(ValueError, "DLL 必须同为"):
            prepare_run(self.args, self.stage)
        self.assertFalse(self.args.run_dir.exists())

    def test_matching_but_unrecognized_dll_are_also_rejected(self):
        self.hash_mock.return_value = SimpleNamespace(hexdigest=lambda: "same-but-wrong-version")
        with self.assertRaisesRegex(ValueError, "DLL 必须同为"):
            prepare_run(self.args, self.stage)
        self.assertFalse(self.args.run_dir.exists())

    def test_save_name_is_unique_basename_and_source_project_unchanged(self):
        with patch("parity.run_bench_host.Path.home", return_value=self.root / "home"):
            run, command, env = prepare_run(self.args, self.stage)
        config = (run / "project/project.godot").read_text()
        line = next(line for line in config.splitlines() if line.startswith("config/custom_user_dir_name="))
        name = json.loads(line.split("=", 1)[1])
        self.assertTrue(name.startswith("SlayTheModelParityBench-"))
        self.assertNotIn("/", name)
        self.assertNotIn("\\", name)
        self.assertEqual(env["STS2_HEADLESS_USER_DIR"], str(self.root / "home/Library/Application Support" / name))
        self.assertEqual((self.source / "project.godot").read_text(), self.config)
        self.assertIn("config/use_custom_user_dir=true", config)
        self.assertEqual(command[command.index("--path") + 1], str(run / "project"))

    def test_inherited_scenario_and_export_environment_is_removed(self):
        excluded = {"STS2_HEADLESS_SCENARIO", "STS2_MONSTER_NUMBERS_OUTPUT", "STS2_MONSTER_NUMBERS_ASCENSION",
                    "STS2_REGISTRY_OUTPUT", "SENTRY_GODOT_LIB_PATH", "SENTRY_DSN"}
        stale = dict.fromkeys(excluded, "must-not-leak")
        stale.update(STS2_GAME_PACK="old-pack", STS2_HEADLESS_USER_DIR="real-save",
                     STS2_HEADLESS_PORT="1234", STS2_HEADLESS_FAST_MODE="fast")
        with patch.dict(os.environ, stale), patch("parity.run_bench_host.Path.home", return_value=self.root / "home"):
            run, command, env = prepare_run(self.args, self.stage)
        self.assertTrue(excluded.isdisjoint(env))
        self.assertEqual(env["STS2_HEADLESS_FAST_MODE"], "instant")
        self.assertEqual(env["STS2_HEADLESS_PORT"], "18779")
        self.assertNotEqual(env["STS2_HEADLESS_USER_DIR"], "real-save")
        self.assertEqual(env["STS2_GAME_PACK"], str(self.game / "Contents/Resources/Slay the Spire 2.pck"))


if __name__ == "__main__":
    unittest.main()
