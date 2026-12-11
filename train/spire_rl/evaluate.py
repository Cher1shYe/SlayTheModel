"""固定种子评估入口（见 docs/plan.md 第 5 节与 docs/runbook.md 第 5 步）：不搜索，每个决策只调一次网络。

    python -m spire_rl.evaluate --checkpoint runs/5090-medium/ema.pt --games 1000 --workers 6

默认在 A10 的 1,000 个固定种子上取最大概率动作（``--sample`` 改为按概率采样），使用与训练完全一致的 Driver 防循环/防卡死规则。

DEVLOG 88（方案 docs/plan.md 8.1"看哪些结果再调"）：每局记下进入每一段时第一个决策上网络估的
过第一幕 / 过第二幕 / 通关概率（outcome 头）；汇总里给各段通过率，并对进入第二幕、第三幕、
第三幕后段的局，按进入时的通关概率中位数分成高、低两组，比较两组最终通关数 / 局数。
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections import Counter
from pathlib import Path

if sys.platform == "linux":
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

import numpy as np
import torch

from . import net as N
from .ppo import PAD_ALIGN, _cpus, encounter_name, entity_lengths, microbatches
from .rollout import Pool, unpack


def wilson(wins: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    """计算胜率的 95% Wilson 置信区间。"""
    if n == 0:
        return 0.0, 0.0
    p = wins / n
    d = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, mid - half), min(1.0, mid + half)


def summarize(results: list[dict]) -> dict:
    n = len(results)
    wins = sum(bool(r["won"]) for r in results)
    low, high = wilson(wins, n)
    # 排除问号事件里的非战斗死亡（它们保留的是上一场已获胜战斗的 encounter ID）
    in_fight = [r for r in results if not r["won"] and r.get("death_room") != "noncombat" and r["encounter"] is not None]
    deaths = Counter(encounter_name(r["encounter"]) for r in in_fight)
    return {"games": n, "wins": wins, "win_rate": wins / max(1, n), "win_rate_95ci": [low, high],
            "floor_mean": float(np.mean([r["floor"] for r in results])) if n else 0.0,
            "reached_act2": sum(r["act"] >= 1 for r in results), "reached_act3": sum(r["act"] >= 2 for r in results),
            "reasons": dict(Counter(r["reason"] for r in results)),
            "errors": [r["error"] for r in results if "error" in r][:5],
            "deaths_by_encounter_id": dict(deaths.most_common()),
            "stages": stage_report(results)}


STAGES = ("act1", "act2", "act3_first_boss", "act3_final_boss")


def stage_report(results: list[dict]) -> dict:
    """各段通过率，以及按"通过上一段时（进入这一段的第一个决策）的通关概率"分高低两组的最终通关率。"""
    out = {}
    for s, name in enumerate(STAGES):
        reached = [r for r in results if s in r.get("stage_probs", {})]
        if s < 3:
            passed = [r for r in reached if s + 1 in r["stage_probs"] or r["won"]]
        else:
            passed = [r for r in reached if r["won"]]
        entry = {"reached": len(reached), "passed": len(passed),
                 "pass_rate": len(passed) / len(reached) if reached else None}
        if s > 0 and reached:       # 进入这一段 = 通过上一段；按那时的通关概率分组
            p = np.array([r["stage_probs"][s][2] for r in reached])
            med = float(np.median(p))
            if p.max() - p.min() < 1e-6:
                entry["split"] = "indistinguishable"
            else:
                hi = [r for r, x in zip(reached, p) if x > med]
                lo = [r for r, x in zip(reached, p) if x <= med]
                entry["split"] = {"median_p_win": med,
                                  "high": {"games": len(hi), "wins": sum(r["won"] for r in hi)},
                                  "low": {"games": len(lo), "wins": sum(r["won"] for r in lo)}}
        out[name] = entry
    return out


@torch.no_grad()
def play(net, device, seeds, workers, games, ascension, sample=False, infer_batch=512, infer_tokens=48000):
    amp = device.type == "cuda"
    if amp:
        torch.set_float32_matmul_precision("high")
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
    pad_to = PAD_ALIGN if amp else 1
    pool = Pool(workers, games, 0, ascension, fixed_seeds=seeds)
    results = []
    try:
        steps = pool.reset()
        probs = [{} for _ in steps]     # 每个对局位置：段 -> 进入该段时的 [过第一幕, 过第二幕, 通关] 概率
        while True:
            for i, s in enumerate(steps):
                if s.info:
                    s.info["stage_probs"] = probs[i]
                    probs[i] = {}
                    results.append(s.info)
            live = [i for i, s in enumerate(steps) if s.obs is not None]
            if not live:
                break
            actions = [0] * len(steps)
            live_obs = [steps[i].obs for i in live]
            lengths = entity_lengths(live_obs) if len(live) > 1 else None
            for sub in microbatches(np.arange(len(live)), infer_batch, lengths, infer_tokens if amp else 0):
                idx = [live[int(j)] for j in sub]
                b = N.collate_packed([steps[i].obs for i in idx], pad_to=pad_to, pin_memory=amp).to(device, non_blocking=amp)
                allowed = torch.zeros_like(b.cmask)
                for row, i in enumerate(idx):
                    allowed[row, :len(steps[i].allowed)] = torch.from_numpy(steps[i].allowed).to(device)
                with torch.autocast("cuda", dtype=torch.bfloat16, enabled=amp):
                    out = net(b, need_aux=False)
                logits = out["logp"].float()
                outcome = torch.sigmoid(out["outcome"].float()).cpu().numpy()
                for row, i in enumerate(idx):
                    probs[i].setdefault(steps[i].stage, [float(x) for x in outcome[row]])
                logits = logits.masked_fill(~allowed, float("-inf"))
                chosen = torch.distributions.Categorical(logits=logits).sample() if sample else logits.argmax(-1)
                for i, a in zip(idx, chosen.tolist()):
                    actions[i] = a
            steps = pool.act(actions)
    finally:
        pool.close()
    return sorted(results, key=lambda r: r["seed"])


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--checkpoint", required=True, type=Path)
    a.add_argument("--games", type=int, default=1000)
    a.add_argument("--first-seed", type=int, default=1_000_000)
    a.add_argument("--ascension", type=int, default=10)
    a.add_argument("--workers", type=int, default=min(16, max(1, _cpus() - 2)))
    a.add_argument("--parallel", type=int, default=32, help="每个子进程同时推进的评估局数")
    a.add_argument("--infer-batch", type=int, default=512)
    a.add_argument("--infer-tokens", type=int, default=48000)
    a.add_argument("--sample", action="store_true", help="按策略概率采样（默认取最大概率动作）")
    a.add_argument("--out", type=Path, help="输出 JSON 路径（默认保存在检查点同目录）")
    a.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    args = a.parse_args(argv)
    device = torch.device(args.device)
    if device.type == "cuda" and device.index is None:
        device = torch.device("cuda", torch.cuda.current_device())
    net = N.load(args.checkpoint, device)
    seeds = list(range(args.first_seed, args.first_seed + args.games))
    results = play(net, device, seeds, args.workers, args.parallel, args.ascension,
                   args.sample, args.infer_batch, args.infer_tokens)
    if sorted(r["seed"] for r in results) != seeds:
        raise SystemExit("evaluation did not finish every seed exactly once")
    mode = "sample" if args.sample else "max"
    summary = {"checkpoint": str(args.checkpoint), "mode": mode, "ascension": args.ascension,
               "first_seed": args.first_seed, **summarize(results)}
    out = args.out or args.checkpoint.with_name(f"eval-{args.checkpoint.stem}-{mode}-{args.games}.json")
    keep = ("seed", "won", "floor", "act", "reason", "encounter", "decisions", "stage_probs")
    out.write_text(json.dumps({**summary, "per_seed": [{k: r[k] for k in keep} for r in results]}))
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
