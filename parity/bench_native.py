#!/usr/bin/env python3
"""固定动作原生宿主测速；需要用户另外启动宿主，不启动训练或修改原版游戏。

每一步先核对现有公开状态子集与合法动作，再计时 POST 到稳定 ready。
这项时间包含原生结算、宿主观察导出、HTTP 和轮询等待，不是纯 DLL 耗时。
新观察字段没有完整对拍；测速成功也不代表整局规则一致。
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import importlib
import hashlib
import json
import math
from pathlib import Path
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from parity.compare import (
    HostClient, HostError, SimulatorError, compare_decision, initialize_simulator,
    load_actions, verify_native_identity, wait_for_ready,
)
from parity.semantic import (
    ParityMismatch, SimulatorCatalog, UNCOVERED_STATE, UnsupportedSemanticState,
    native_request_for_candidate,
)

DEFAULT_ACTIONS = ROOT / "parity/fixtures/native-public-first-combat-rewards-parity0001-a10/actions.json"
TIMING_NOTES = {
    "native_roundtrip_s": "POST /api/action to changed, twice-identical ready state; includes HTTP, host capture, cooldown and polling; excludes comparison, Python encoding and report writes",
    "sim_step_s": "simulator step only; no observation, comparison or report writes",
    "sim_observation_s": "simulator public-state export plus shared model encoder at each decision; not included in sim_step_s",
    "comparison_s": "supported public-state subset and complete semantic legal-action set comparison; excluded from action latency",
    "new_run_s": "optional POST /api/new to first stable ready; separate from action latency and excludes process startup",
    "host_capture_delta": "host cumulative capture statistics between health snapshots; includes new-run and captures during waiting, comparison and report writes; not per-action latency or a disjoint component of native_roundtrip",
}


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def latency_summary(values: list[float]) -> dict:
    """线性插值分位数；空样本明确给 null，不产生虚假的每秒决策数。"""
    if not values:
        return {"count": 0, "total_s": 0.0, "mean_ms": None, "p50_ms": None,
                "p95_ms": None, "max_ms": None}
    ordered = sorted(values)

    def percentile(q):
        position = (len(ordered) - 1) * q
        lo = math.floor(position)
        hi = math.ceil(position)
        return (ordered[lo] + (ordered[hi] - ordered[lo]) * (position - lo)) * 1000

    return {"count": len(values), "total_s": sum(values),
            "mean_ms": sum(values) / len(values) * 1000,
            "p50_ms": percentile(0.5), "p95_ms": percentile(0.95),
            "max_ms": ordered[-1] * 1000}


def encode_simulator(rc):
    # 导入和首次初始化在计时前完成；正常动作循环才量观察成本。
    from spire_rl import public_obs
    return public_obs.encode(public_obs.from_simulator(rc))


def capture_delta(before, after):
    """仅对同一个宿主的有效累积计数求差；缺失或重启不伪造零耗时。"""
    unavailable = {"available": False, "captureCount": None, "captureElapsedMs": None,
                   "meanCaptureMs": None}
    if not isinstance(before, dict) or not isinstance(after, dict):
        return dict(unavailable, reason="health snapshot unavailable")
    if before.get("pid") is None or before.get("pid") != after.get("pid"):
        return dict(unavailable, reason="host process identity missing or changed")
    for snapshot in (before, after):
        count, elapsed = snapshot.get("captureCount"), snapshot.get("captureElapsedMs")
        if (isinstance(count, bool) or not isinstance(count, int) or count < 0
            or isinstance(elapsed, bool) or not isinstance(elapsed, (float, int))
            or not math.isfinite(elapsed) or elapsed < 0):
            return dict(unavailable, reason="capture counters missing or invalid")
    count = after["captureCount"] - before["captureCount"]
    elapsed = after["captureElapsedMs"] - before["captureElapsedMs"]
    if count < 0 or elapsed < 0:
        return dict(unavailable, reason="capture counters decreased")
    return {"available": True, "captureCount": count, "captureElapsedMs": elapsed,
            "meanCaptureMs": elapsed / count if count else None}


def post_with_error_snapshot(client, path, payload, report_dir, summary):
    """POST 失败后只读一次最新状态留证；绝不重试动作或覆盖原始错误。"""
    try:
        return client.request("POST", path, payload)
    except HostError:
        try:
            latest = client.state()
            name = "latest-native-after-error.json"
            write_json(report_dir / name, latest)
            summary["latest_native_after_error"] = name
        except (HostError, OSError, ValueError, RuntimeError) as exc:
            summary["state_after_post_error"] = str(exc)
        raise


def run_benchmark(client, rc, sim, report_dir: Path, *, actions,
                  new_run=None, expected_identity=None, expected_mode=None,
                  ready_timeout=30.0, poll_interval=0.15,
                  measure_observation=None, clock=time.perf_counter) -> dict:
    """只推进明确给定的动作；任何不一致或请求错误都停止且不重试。"""
    catalog = SimulatorCatalog.from_repo()
    summary = {
        "status": "starting", "complete": False, "planned_actions": len(actions),
        "actions_submitted": 0, "actions_completed": 0, "aligned_decisions": 0,
        "report_dir": str(report_dir), "trained_policy": False,
        "coverage": "supported public-state subset and semantic legal actions only; not full model observation or whole-game parity",
        "uncovered_state": UNCOVERED_STATE, "timing_notes": TIMING_NOTES,
        "poll_interval_s": poll_interval, "stable_reads": 2,
    }
    rows = []
    observations, comparisons = [], []
    frame = None
    index = 0
    started = clock()
    try:
        if not actions:
            raise ValueError("benchmark requires at least one explicit action")
        health = client.request("GET", "/api/health")
        summary["host_health"] = health
        if expected_mode is not None and str(health.get("fastMode", "")).lower() != expected_mode.lower():
            raise HostError(f"expected fastMode {expected_mode!r}, got {health.get('fastMode')!r}")
        after_revision = None
        if new_run is not None:
            after_revision = client.state().get("revision")
            write_json(report_dir / "new-run-request.json", new_run)
            t0 = clock()
            response = post_with_error_snapshot(client, "/api/new", new_run, report_dir, summary)
            frame = wait_for_ready(client, after_revision=after_revision, timeout=ready_timeout,
                                   poll_interval=poll_interval, stable_reads=2)
            summary["new_run_s"] = clock() - t0
            write_json(report_dir / "new-run-response.json", response)
        else:
            frame = wait_for_ready(client, timeout=ready_timeout,
                                   poll_interval=poll_interval, stable_reads=2)

        for index in range(len(actions) + 1):
            prefix = f"decision-{index:04d}"
            write_json(report_dir / f"{prefix}-native.json", frame)
            if expected_identity is not None:
                verify_native_identity(frame, expected_identity)
            t0 = clock()
            result, simulated, native = compare_decision(frame, rc, sim, catalog, observation_schema="subset")
            comparisons.append(clock() - t0)
            write_json(report_dir / f"{prefix}-comparison.json", result)
            if result["status"] != "aligned_supported_subset":
                summary.update(status=result["status"], stopped_at=index)
                break
            summary["aligned_decisions"] += 1
            if measure_observation is not None:
                t0 = clock()
                measure_observation(rc)
                observations.append(clock() - t0)
            if index == len(actions):
                # 必须核对最后一个动作的结果，才算完整测速。
                summary.update(status="sequence_complete", complete=True, stopped_at=index,
                               final_public_state=native.public_state, final_screen=native.screen)
                break
            desired = actions[index]
            matches = [i for i, action in enumerate(simulated.actions) if action.key == desired]
            if len(matches) != 1:
                raise UnsupportedSemanticState(f"action {desired!r} is not uniquely legal at decision {index}")
            selected = simulated.actions[matches[0]]
            request = native_request_for_candidate(simulated, native, matches[0])
            row = {"index": index, "screen": native.screen, "action": asdict(desired),
                   "native_request": request, "status": "submitting"}
            rows.append(row)
            write_json(report_dir / f"{prefix}-action.json", row)
            t0 = clock()
            response = post_with_error_snapshot(client, "/api/action", request, report_dir, summary)
            summary["actions_submitted"] += 1
            frame = wait_for_ready(client, after_revision=native.revision, timeout=ready_timeout,
                                   poll_interval=poll_interval, stable_reads=2)
            row["native_roundtrip_s"] = clock() - t0
            # 到稳定原生结果后，才推进模拟器。两段计时互不重叠。
            t0 = clock()
            try:
                accepted = (rc.step_combat(*selected.handle) if simulated.screen in ("combat", "combat_selection")
                            else rc.step(*selected.handle))
            except (RuntimeError, ValueError) as exc:
                raise SimulatorError(f"simulator failed action {desired!r}: {exc}") from exc
            row["sim_step_s"] = clock() - t0
            if not accepted:
                raise SimulatorError(f"simulator refused action {desired!r}")
            row["status"] = "executed_pending_comparison"
            summary["actions_completed"] += 1
            write_json(report_dir / f"{prefix}-response.json", response)
            write_json(report_dir / f"{prefix}-action.json", row)
            print(f"[{index + 1}/{len(actions)}] {desired.kind}: native {row['native_roundtrip_s'] * 1000:.1f} ms; sim {row['sim_step_s'] * 1000:.3f} ms", flush=True)
    except (HostError, SimulatorError, UnsupportedSemanticState, ParityMismatch, ValueError, RuntimeError) as exc:
        summary.update(status="host_error" if isinstance(exc, HostError) else
                       "simulator_error" if isinstance(exc, SimulatorError) else "unsupported",
                       stopped_at=index, error=str(exc))
        if isinstance(exc, HostError):
            summary["error_details"] = exc.details
            if exc.last_state is not None:
                write_json(report_dir / "native-error.json", exc.last_state)
        if frame is not None:
            write_json(report_dir / "last-native.json", frame)
    finally:
        for row in rows:
            if row["index"] + 1 < summary["aligned_decisions"]:
                row["status"] = "result_verified"
        # 独立保留结束统计错误：不能覆盖真正的动作/对照失败，也不能补假计数。
        try:
            summary["host_health_after"] = client.request("GET", "/api/health")
        except (HostError, OSError, ValueError, RuntimeError) as exc:
            summary["host_health_after"] = None
            summary["health_after_error"] = str(exc)
        summary["host_capture_delta"] = capture_delta(summary.get("host_health"), summary.get("host_health_after"))
        summary["wall_s"] = clock() - started
        summary["latencies"] = {
            "native_roundtrip": latency_summary([r["native_roundtrip_s"] for r in rows if "native_roundtrip_s" in r]),
            "sim_step": latency_summary([r["sim_step_s"] for r in rows if "sim_step_s" in r]),
            "sim_observation": latency_summary(observations),
            "comparison": latency_summary(comparisons),
        }
        native_total = summary["latencies"]["native_roundtrip"]["total_s"]
        summary["native_host_actions_per_s"] = len(actions) / native_total if summary["complete"] and native_total > 0 else None
        summary["steps"] = rows
        write_json(report_dir / "summary.json", summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:18779")
    parser.add_argument("--seed", default="PARITY0001")
    parser.add_argument("--ascension", type=int, choices=range(11), default=10)
    parser.add_argument("--actions", type=Path, default=DEFAULT_ACTIONS)
    parser.add_argument("--new-run", action="store_true", help="explicitly start a native diagnostic run")
    parser.add_argument("--expect-mode", choices=("fast", "instant"))
    parser.add_argument("--poll-interval", type=float, default=0.15,
                        help="ready polling interval; default 0.15 s matches current host capture interval")
    parser.add_argument("--ready-timeout", type=float, default=30)
    parser.add_argument("--sim-dir", type=Path, default=ROOT / "sim/build")
    parser.add_argument("--skip-sim-observation", action="store_true")
    parser.add_argument("--reports", type=Path, default=ROOT / "parity/stage/benchmarks")
    args = parser.parse_args(argv)
    try:
        if not all(math.isfinite(v) and v > 0 for v in (args.poll_interval, args.ready_timeout)):
            raise ValueError("timeouts and poll interval must be finite and positive")
        actions = load_actions(args.actions)
        if not actions:
            raise ValueError("actions file must not be empty")
        sys.path.insert(0, str(args.sim_dir.resolve()))
        sys.path.insert(0, str(ROOT / "train"))
        sim = importlib.import_module("sts2_sim")
        rc, initialization = initialize_simulator(sim, args.seed, args.ascension, "fresh-unlocked-host")
        if not args.skip_sim_observation:
            # 首次导入、词表与 NumPy 初始化不算入逐决策的观察耗时。
            encode_simulator(rc)
        client = HostClient(args.url)
    except (OSError, ImportError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    report_dir = args.reports.resolve() / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6])
    report_dir.mkdir(parents=True, exist_ok=False)
    config = dict(vars(args))
    config.update(actions=[asdict(action) for action in actions],
                  actions_source=str(args.actions.resolve()),
                  actions_sha256=hashlib.sha256(args.actions.read_bytes()).hexdigest(),
                  simulator_initialization=initialization, ruleset=sim.ENGINE_RULESET_ID,
                  target_dll_sha256=sim.TARGET_GAME_DLL_SHA256, observation_schema="subset")
    write_json(report_dir / "config.json", {key: str(value) if isinstance(value, Path) else value for key, value in config.items()})
    expected = {"seed": args.seed.upper().replace("O", "0").replace("I", "1").strip(),
                "character": "IRONCLAD", "ascension": args.ascension,
                "gameVersion": "v0.111.0", "gameCommit": "41cef1ea",
                "gameDllSha256": sim.TARGET_GAME_DLL_SHA256}
    summary = run_benchmark(client, rc, sim, report_dir, actions=actions,
        new_run={"character": "IRONCLAD", "ascension": args.ascension, "seed": args.seed, "language": "eng"} if args.new_run else None,
        expected_identity=expected, expected_mode=args.expect_mode,
        ready_timeout=args.ready_timeout, poll_interval=args.poll_interval,
        measure_observation=None if args.skip_sim_observation else encode_simulator)
    print(json.dumps({key: value for key, value in summary.items() if key != "steps"}, ensure_ascii=False, indent=2))
    return 0 if summary["complete"] else {"mismatch": 2, "unsupported": 3, "host_error": 4, "simulator_error": 5}.get(summary["status"], 1)


if __name__ == "__main__":
    raise SystemExit(main())
