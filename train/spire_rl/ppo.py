"""整局从零纯 PPO 训练入口（见 docs/plan.md 与训练手册 docs/runbook.md）。

    python -m spire_rl.ppo --run runs/5090-medium --size medium --machine 5090 --hours 11.5
    python -m spire_rl.ppo --run runs/bench --size medium --machine 5090 --bench

核心流程（同步 PPO）：
1. ``workers`` 个子进程 × 每个进程 ``games`` 局模拟器同步推进；主进程在 GPU 上集中做策略推理。
2. 采满约 ``--samples`` 个决策后，按两层时间尺度（局内每步 + 局外按层半马尔可夫 GAE）计算优势与回报目标。
3. 对整批样本训练 ``--epochs`` 遍，每次优化器更新使用 ``--minibatch`` 行（内部按序列长度分桶切成 ``--micro`` 小块做梯度累积，切块大小不影响总梯度）。
4. 在 CPU 内存中维护一份按更新步数平滑的 EMA 权重（``ema.pt``）专供评估，不受机器快慢或休眠影响。
5. ``--hours`` 到点或收到 Ctrl-C / SIGTERM 时，会在当前这次更新完整结束后安全存盘退出；同一目录原样再跑即自动续训。
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import copy
import json
import math
import os
import signal
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# 必须在 import torch 之前设置：开启 CUDA 可扩展虚拟显存段（Linux 与 WSL2 均支持），
# 让 PyTorch 能动态拼接不同长度小批释放出的显存块，避免产生十多 GB 的缓存池碎片。
if sys.platform == "linux":
    os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

import numpy as np
import torch
import torch.nn.functional as F

from . import net as N
from .rollout import HIDDEN_CARDS, Pool, pack, unpack

PAD_ALIGN = 16  # GPU 上把序列长度向上对齐到 16 的倍数，既消除分配器碎片，又满足高效注意力内核对齐要求


def _cpus() -> int:
    """检测当前进程真正可用的 CPU 核数。
    同时检查进程亲和性与 Linux Docker/K8s 容器的 cgroup 配额，防止在租用的云端 A100 容器里误读宿主机 128 核而开爆进程。"""
    try:
        count = len(os.sched_getaffinity(0))
    except AttributeError:
        count = os.cpu_count() or 4
    try:  # cgroup v2
        raw = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if len(raw) >= 2 and raw[0] != "max":
            quota, period = int(raw[0]), int(raw[1])
            if quota > 0 and period > 0:
                count = min(count, max(1, math.ceil(quota / period)))
    except (OSError, ValueError):
        pass
    try:  # cgroup v1
        quota = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text().strip())
        period = int(Path("/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text().strip())
        if quota > 0 and period > 0:
            count = min(count, max(1, math.ceil(quota / period)))
    except (OSError, ValueError):
        pass
    return max(1, count)


# --------------------------------------------------------------------------- 预设配置（docs/runbook.md）
# --size 决定网络结构与学习率（按宽度反比缩放：3e-5 * 768 / 宽度），同一个训练目录 (--run) 中途不能改。
# 当前主力规格为 medium（69M）：兼顾策略容量与 3 天 A100 内可完成的更新次数（约 3,000+ 次）；large（218M）保留备查。
SIZES = {
    "large":  dict(dim=768, ctx_layers=12, combat_layers=12, heads=12, lr=3e-5),    # 218.1M（保留大网络配置）
    "medium": dict(dim=512, ctx_layers=8,  combat_layers=8,  heads=8,  lr=4.5e-5),  #  69.4M（当前主力推荐）
    "small":  dict(dim=384, ctx_layers=6,  combat_layers=6,  heads=6,  lr=6e-5),    #  31.8M（轻量快速对照）
    "tiny":   dict(dim=256, ctx_layers=4,  combat_layers=4,  heads=4,  lr=9e-5),    #  11.4M（冒烟/极速测试）
}

# --machine 只调采样并发度与单次进显卡的分块上限，中途换机器（如从 5090 拷到 L4 续跑）可直接切换：
# - 5090：24 GB 笔记本 5090 + WSL2 8 线程。DEVLOG 77 起 micro=256 + micro_tokens=32000（原 128 / 16000 时
#   第五轮峰值只占约 4.4 GiB / 24 GiB，显卡每块算得太小）；梯度累积在数学上不变，显存上限保护仍生效。
# - l4：Colab 24 GB L4（通常配 12 vCPU）；自动用 min(12, CPU-2) 个采样进程，显存分块与 24 GB 5090 一致。
# - a100：保留给 40/80 GB A100 备查。
MACHINES = {
    "5090": dict(workers=6, games=16, micro=256, micro_tokens=32000, infer_batch=256, infer_tokens=32000),
    "l4":   dict(workers=min(12, max(1, _cpus() - 2)), games=16, micro=256, micro_tokens=32000,
                 infer_batch=256, infer_tokens=32000),
    "a100": dict(workers=min(16, max(1, _cpus() - 2)), games=16, micro=256, micro_tokens=24000,
                 infer_batch=512, infer_tokens=48000),
}


def parse(argv=None):
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--size", choices=sorted(SIZES))
    pre.add_argument("--machine", choices=sorted(MACHINES))
    known, _ = pre.parse_known_args(argv)
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--size", choices=sorted(SIZES), help="网络规格预设: " + ", ".join(
        f"{k} (宽 {v['dim']}, {v['ctx_layers']}+{v['combat_layers']} 层, lr {v['lr']:g})" for k, v in SIZES.items()))
    a.add_argument("--machine", choices=sorted(MACHINES), help="机器速度/显存预设 (5090 / l4 / a100)")
    a.add_argument("--run", required=True, type=Path, help="训练输出目录（存检查点、log.jsonl、sessions.jsonl）")
    a.add_argument("--hours", type=float, default=0.0, help="本次运行满多少小时后在当前更新末尾存盘退出（0=不限）")
    a.add_argument("--max-updates", type=int, default=0, help="累计达到多少次更新后退出（0=不限）")
    a.add_argument("--ascension", type=int, default=10)
    a.add_argument("--workers", type=int, default=min(16, max(1, _cpus() - 2)), help="并行模拟器子进程数")
    a.add_argument("--games", type=int, default=32, help="每个子进程同时推进的对局数")
    a.add_argument("--seed", type=int, default=1)
    # 网络结构（不传 --size 时保持历史默认 large）
    a.add_argument("--dim", type=int, default=768)
    a.add_argument("--ctx-layers", type=int, default=12)
    a.add_argument("--combat-layers", type=int, default=12)
    a.add_argument("--heads", type=int, default=12)
    # PPO 超参数
    # DEVLOG 77：更小、更频繁的更新。原 65,536 样本 / 4,096 行一步；AlphaDefect 三天 2.6 万到 5.4 万次更新，
    # 我们 58 小时只有 813 次。改为 16,384 样本 / 2,048 行一步：更新频率 4 倍，每个样本对应的优化器步数 2 倍。
    # 熵衰减、EMA、价值归一化统一按样本数计（见下），改批大小不会再牵连这些计划。
    a.add_argument("--samples", type=int, default=16384, help="每次策略更新收集的决策样本数")
    a.add_argument("--epochs", type=int, default=2, help="每批样本重复训练几遍")
    a.add_argument("--minibatch", type=int, default=2048, help="每次优化器 step 的样本行数")
    a.add_argument("--micro", type=int, default=256, help="单次前向/反向送入 GPU 的最大行数（梯度累积）")
    a.add_argument("--infer-batch", type=int, default=512, help="采样推理时单次送入 GPU 的最大行数")
    a.add_argument("--infer-tokens", type=int, default=0, help="采样推理时单块的行数×序列宽度上限（0=不限）")
    a.add_argument("--no-sort-micro", dest="sort_micro", action="store_false",
                   help="关闭按序列长度分桶排序（梯度完全等价，默认开启以省显存和补齐开销）")
    a.add_argument("--micro-tokens", type=int, default=0,
                   help="训练时单块的行数×(实体+候选)宽度上限（0=只限行数）；后期大牌组或水晶球时自动缩小块行数防 OOM")
    a.add_argument("--no-async", dest="async_collect", action="store_false",
                   help="关闭采样与更新并行（DEVLOG 77）：回到采完一批、更新一次、再采下一批的旧做法")
    a.add_argument("--no-overlap", dest="overlap", action="store_false",
                   help="关闭采样重叠（DEVLOG 77）：回到所有对局一起等显卡、再一起等模拟器的旧做法")
    a.add_argument("--collate", choices=("packed", "unpack"), default="packed",
                   help="packed（默认，DEVLOG 77）：从稀疏格式直接拼批；unpack：旧路径（先展开成稠密再拼），结果逐位相同，留作退路")
    a.add_argument("--max-vram-frac", type=float, default=0.92,
                   help="单进程允许占用的物理显存比例上限（默认 0.92）：强迫 PyTorch 触顶时清缓存，防止 Windows/WSL2 偷偷溢出到系统内存")
    a.add_argument("--bench-micro", default="", help="--bench 测速时顺带对比的 micro 列表，如 64,128,256")
    a.add_argument("--lr", type=float, default=3e-5)
    a.add_argument("--warmup-steps", type=int, default=100, help="前多少个优化器步做线性学习率预热（DEVLOG 77 起约 6 次更新）")
    a.add_argument("--clip", type=float, default=0.2)
    a.add_argument("--target-kl", type=float, default=0.03, help="minibatch 的近似 KL 超过该阈值时提前结束本次更新")
    a.add_argument("--kl-lag-cap", type=float, default=0.03,
                   help="早停时最多扣掉多少采样滞后造成的 KL（DEVLOG 90）：阈值 = min(滞后, 本值) + target-kl，"
                        "防止上一次大更新抬高下一次的阈值、连续几次步子过大")
    a.add_argument("--credit", choices=("two-level", "flat"), default="two-level",
                   help="two-level：局内每步 GAE + 局外跨层半马尔可夫 GAE，按爬楼层数打折；flat：旧版每步固定折扣")
    a.add_argument("--gamma-floor", type=float, default=0.99, help="two-level 模式下每爬一层的折扣因子")
    a.add_argument("--lam-combat", type=float, default=0.95, help="two-level 模式下单场战斗内每步 GAE lambda")
    a.add_argument("--lam-macro", type=float, default=0.9, help="two-level 模式下局外决策之间每层的 GAE lambda")
    a.add_argument("--gamma", type=float, default=0.999, help="flat 模式下每步折扣")
    a.add_argument("--lam", type=float, default=0.95, help="flat 模式下每步 GAE lambda")
    a.add_argument("--vf-coef", type=float, default=0.5)
    a.add_argument("--outcome-coef", type=float, default=0.25,
                   help="DEVLOG 88：过第一幕 / 过第二幕 / 通关三个概率头的损失系数（0 = 不训练，仍输出）")
    a.add_argument("--outcome-lam", type=float, default=1.0,
                   help="DEVLOG 88：概率头目标的 lambda（1 = 用整局实际结果，只在本批末尾用旧预测接上）")
    a.add_argument("--no-value-norm", dest="value_norm", action="store_false",
                   help="关闭价值目标归一化（默认开启并带 PopArt 输出层平滑缩放）")
    # 熵正则衰减（DEVLOG 64）：原 0.01 -> 0.001 / 3000 轮按 3 天 A100 估算，在 5090 跑 482 轮后仍高达 0.0086，
    # 导致进入第 2 幕微优势区间后策略熵从 0.65 反弹到 0.80；调为 0.006 -> 0.001 / 1500 轮（续训 u500 处约 0.0043）。
    a.add_argument("--ent-start", type=float, default=0.006)
    a.add_argument("--ent-end", type=float, default=0.001)
    a.add_argument("--ent-samples", type=float, default=1500 * 65536,
                   help="熵正则系数从 ent-start 线性衰减到 ent-end 所经过的样本数（默认 9,830 万 = 旧 1500 次 × 65,536）")
    a.add_argument("--ent-updates", type=int, default=None, help="已废弃（旧按更新次数计）；给了会换算成 × --samples 的样本数")
    a.add_argument("--grad-clip", type=float, default=1.0)
    a.add_argument("--ema-samples", type=float, default=50 * 65536,
                   help="EMA 评估权重的指数平均窗口（按样本数计，默认 328 万 = 旧 50 次 × 65,536，与批大小和机器快慢无关）")
    a.add_argument("--ema-updates", type=float, default=None, help="已废弃（旧按更新次数计）；给了会换算成 × --samples 的样本数")
    a.add_argument("--value-norm-samples", type=float, default=-65536 / math.log(0.9),
                   help="价值归一化滑动均值的时间常数（样本数；默认等价于旧的每 65,536 样本衰减 0.9）")
    a.add_argument("--ema-hours", type=float, default=None,
                   help="已废弃的旧参数（保留仅防旧命令报错；EMA 现统一按 --ema-updates 步数衰减）")
    a.add_argument("--save-minutes", type=float, default=30.0, help="每隔多少分钟存盘一次检查点")
    a.add_argument("--reward", type=json.loads, default={}, help='覆盖单项奖励权重，如 \'{"floor": 0.02}\'')
    a.add_argument("--practice", type=float, default=0.4, help="只打单场练习战的环境占比")
    a.add_argument("--value-hidden", action="store_true", help="允许价值头在训练时查看抽牌堆顶真实顺序（策略头绝不可见）")
    a.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    a.add_argument("--bench", action="store_true", help="只测采样与更新速度（含后期大牌组显存压力测试），不写检查点")
    if known.size:
        a.set_defaults(**SIZES[known.size])
    if known.machine:
        a.set_defaults(**MACHINES[known.machine])
    args = a.parse_args(argv)
    if args.ent_updates is not None:
        args.ent_samples = float(args.ent_updates) * args.samples
    if args.ema_updates is not None:
        args.ema_samples = float(args.ema_updates) * args.samples
    return args


def _masked_logp(out, allowed):
    return torch.log_softmax(out["logp"].masked_fill(~allowed, float("-inf")), -1)


def _allowed_tensor(rows, width):
    t = torch.zeros(len(rows), width, dtype=torch.bool)
    for i, a in enumerate(rows):
        t[i, :len(a)] = torch.from_numpy(a)
    return t


def minibatches(order, size):
    """将样本下标均分成若干个不少于 size 行的 minibatch，避免末尾剩几十行产生高噪声 KL 误触发早停。"""
    return np.array_split(order, max(1, len(order) // size))


def entity_lengths(packed) -> np.ndarray:
    """提取每条压缩观察的 [局外实体数 M, 战斗实体数 K, 候选动作数 C]，形状 [N, 3]。"""
    return np.array([(d["n_ctx"], len(d["kind"]) - d["n_ctx"], len(d["cand_type"])) for d in packed],
                    np.int64).reshape(-1, 3)


def microbatches(minibatch, size, lengths=None, tokens=0):
    """把一个 minibatch 切成若干个送进显卡的小块（每块最多 size 行）。
    - 若传入 [N, 3] 长度（局外 M、战斗 K、候选 C）：
      1) 先将局外决策（K=0）与战斗决策分开，战斗内按 K // 16 分桶、桶内按 M 排序，
         避免只有 1 个 summary token 的局外样本跟着跑 50 token 的战斗解码器；
      2) tokens > 0 时，同时限制 行数 × (对齐后 M + 对齐后 K + 候选数 C) <= tokens，
         遇到后期大牌组或水晶球（200+ 个候选动作）时自动减半/缩小块行数，防止显存突刺。
    - 兼容旧单测传入 [N, 2] 形状的数组。
    每块损失乘以 len(idx) / len(mb)，累加后的梯度与切块方式完全无关。"""
    if lengths is None or len(minibatch) <= 1:
        return np.array_split(minibatch, max(1, math.ceil(len(minibatch) / max(1, size))))
    if lengths.shape[1] == 2:  # 兼容旧测试的二列输入
        minibatch = minibatch[np.lexsort((lengths[minibatch, 1], lengths[minibatch, 0]))]
        if tokens <= 0:
            return np.array_split(minibatch, math.ceil(len(minibatch) / size))
        chunks, start, ctx_max, cmb_max = [], 0, 0, 0
        for i, row in enumerate(minibatch):
            c, k = max(ctx_max, int(lengths[row, 0])), max(cmb_max, int(lengths[row, 1]))
            if i > start and ((i - start + 1) * (c + k + 1) > tokens or i - start >= size):
                chunks.append(minibatch[start:i])
                start, c, k = i, int(lengths[row, 0]), int(lengths[row, 1])
            ctx_max, cmb_max = c, k
        chunks.append(minibatch[start:])
        return chunks

    sub = lengths[minibatch]
    in_cmb = (sub[:, 1] > 0).astype(np.int64)
    cmb_bucket = sub[:, 1] // PAD_ALIGN
    # 排序优先级：是否战斗 -> 战斗长度分桶 -> 局外长度 -> 候选动作数
    minibatch = minibatch[np.lexsort((sub[:, 2], sub[:, 0], cmb_bucket, in_cmb))]
    if tokens <= 0:
        return np.array_split(minibatch, math.ceil(len(minibatch) / size))
    chunks, start, ctx_max, cmb_max, cand_max = [], 0, 0, 0, 0
    for i, row in enumerate(minibatch):
        c = max(ctx_max, int(lengths[row, 0]))
        k = max(cmb_max, int(lengths[row, 1]))
        q = max(cand_max, int(lengths[row, 2]))
        m_pad = N._align_up(max(1, c), PAD_ALIGN)
        k_pad = 8 if k == 0 else N._align_up(k + 1, PAD_ALIGN)
        width = m_pad + k_pad + q
        if i > start and ((i - start + 1) * width > tokens or i - start >= size):
            chunks.append(minibatch[start:i])
            start = i
            c, k, q = int(lengths[row, 0]), int(lengths[row, 1]), int(lengths[row, 2])
        ctx_max, cmb_max, cand_max = c, k, q
    chunks.append(minibatch[start:])
    return chunks


class ValueNorm:
    """价值目标的去偏滑动均值与标准差归一化（DEVLOG 51）。
    原始回报标准差只有约 0.03，若不归一化，价值头给共享主干的梯度只有策略头的千分之一；
    归一化后网络内部预测标准单位，对外（GAE、练习战胜利自举、日志）一律经 denormalize 还原成真实奖励单位。"""

    def __init__(self, beta: float = 0.9, min_std: float = 1e-4):
        self.beta, self.min_std = beta, min_std
        self.m1 = self.m2 = self.weight = 0.0

    @property
    def mean(self) -> float:
        return self.m1 / self.weight if self.weight else 0.0

    @property
    def std(self) -> float:
        if not self.weight:
            return 1.0
        return max(self.min_std, math.sqrt(max(0.0, self.m2 / self.weight - self.mean ** 2)))

    def update(self, x, beta=None) -> None:
        x = np.asarray(x, np.float64)
        b = self.beta if beta is None else beta
        self.m1 = b * self.m1 + (1 - b) * float(x.mean())
        self.m2 = b * self.m2 + (1 - b) * float((x * x).mean())
        self.weight = b * self.weight + (1 - b)

    def normalize(self, x):
        return (x - self.mean) / self.std

    def denormalize(self, x):
        return x * self.std + self.mean

    def state_dict(self) -> dict:
        return {"beta": self.beta, "m1": self.m1, "m2": self.m2, "weight": self.weight}

    def load_state_dict(self, d: dict) -> None:
        self.beta, self.m1, self.m2, self.weight = d["beta"], d["m1"], d["m2"], d["weight"]


def two_level_gae(rew, done, val, combat, floor, fight, last_val, last_combat, last_floor, last_fight,
                  gamma_floor=0.99, lam_combat=0.95, lam_macro=0.9):
    """两层时间尺度的广义优势估计（DEVLOG 52）：
    1. 折扣只按爬楼层数计算：从 f 层到 f' 层乘 gamma_floor ** (f' - f)，同一层里点多少次牌都不打折。
    2. 战斗内决策：只在同一场战斗内部按每步 lam_combat 传递，战斗最后一步用战后状态的价值收尾。
    3. 局外决策（选牌、选路、商店、事件）：跳过中间整场战斗的操作步数，直接把整场战斗的总收益归给前一个局外决策，
       并按层数衰减 lam_macro，防止选牌功劳被一场 45 步的战斗稀释殆尽。"""
    T, n = rew.shape
    adv = np.zeros((T, n), np.float32)
    mc = np.zeros((T, n), np.float32)
    gae_c = np.zeros(n)
    y_next = np.zeros(n); z_next = np.zeros(n); am_next = np.zeros(n)
    g_mc = np.asarray(last_val, np.float64).copy()
    for t in reversed(range(T)):
        last = t == T - 1
        nv = np.asarray(last_val if last else val[t + 1], np.float64)
        nc = np.asarray(last_combat if last else combat[t + 1], bool)
        nf = np.asarray(last_floor if last else floor[t + 1])
        nfi = np.asarray(last_fight if last else fight[t + 1])
        nonterm = ~np.asarray(done[t], bool)
        steps = np.where(nonterm, np.maximum(nf - floor[t], 0), 0)
        disc = gamma_floor ** steps
        r, v = rew[t].astype(np.float64), val[t].astype(np.float64)
        same_fight = nonterm & combat[t] & nc & (fight[t] == nfi) & (not last)
        delta_c = r + nonterm * disc * nv - v
        gae_c = delta_c + same_fight * lam_combat * disc * gae_c
        if last:
            y_t = r + nonterm * disc * nv
            z_t = np.zeros(n)
        else:
            macro_next = ~nc
            y_t = r + nonterm * disc * np.where(macro_next, nv, y_next)
            z_t = nonterm * disc * lam_macro ** steps * np.where(macro_next, am_next, z_next)
        am_t = y_t + z_t - v
        adv[t] = np.where(combat[t], gae_c, am_t)
        y_next, z_next, am_next = y_t, z_t, am_t
        g_mc = r + nonterm * disc * g_mc
        mc[t] = g_mc
    return adv, adv + val, mc


OUTCOME_NAMES = ("act1", "act2", "win")
_OUTCOME_ACTS = np.array([1, 2, 1 << 30])       # 里程碑 k 在 acts >= 这个数时已达成；通关在决策时永远未达成


def outcome_achieved(acts) -> np.ndarray:
    """[...] 已过幕数 -> [..., 3] 布尔：过第一幕、过第二幕、通关这三个里程碑在该局面是否已经达成。"""
    return np.asarray(acts)[..., None] >= _OUTCOME_ACTS


def outcome_targets(prob, acts, done, end, last_prob, last_acts, lam=1.0):
    """DEVLOG 88：三个概率头的训练目标（与奖励无关）。
    y_k(s) = 这一局从 s 出发最终达成里程碑 k（过第一幕、过第二幕、通关）的概率；s 时已达成的记 1。
    目标是 lambda 回报：G[t] = (1 - lam) * ŷ[t+1] + lam * G[t+1]，ŷ = 已达成 ? 1 : 旧预测；
    局在 t 结束时 G[t] = end[t]（死亡 / 判负 = 是否已达成；通关 = 全 1；练习战赢 = 已达成 ? 1 : 战后局面的旧预测）；
    本批最后一步之后用下一个局面的旧预测接上。
    prob [T, n, 3] 采样时的旧预测（概率）；acts [T, n]；done [T, n]；end [T, n, 3]（只读 done 的行）；
    last_prob [n, 3]、last_acts [n]：本批之后的局面。返回 (目标 [T, n, 3]，掩码 [T, n, 3] = 尚未达成)。"""
    prob = np.asarray(prob, np.float64)
    T = prob.shape[0]
    reached = outcome_achieved(acts)
    hat_last = np.where(outcome_achieved(last_acts), 1.0, np.asarray(last_prob, np.float64))
    tgt = np.zeros(prob.shape, np.float32)
    g_next, hat_next = hat_last, hat_last
    for t in reversed(range(T)):
        g = (1.0 - lam) * hat_next + lam * g_next
        g = np.where(np.asarray(done[t], bool)[:, None], np.asarray(end[t], np.float64), g)
        g = np.where(reached[t], 1.0, g)
        tgt[t] = g
        g_next, hat_next = g, np.where(reached[t], 1.0, prob[t])
    return tgt, ~reached


def outcome_end(step, boot_prob=None) -> np.ndarray:
    """一局在这一步结束时三个里程碑的结果；练习战赢了（有 boot）时未达成的用战后局面的旧预测。"""
    info = step.info or {}
    base = outcome_achieved(int(info.get("acts", 0))).astype(np.float64)
    base[2] = float(bool(info.get("won")))
    if boot_prob is not None:
        base = np.where(base > 0, 1.0, np.asarray(boot_prob, np.float64))
    return base.astype(np.float32)


def normalize_by_group(adv, groups):
    """将战斗决策和局外决策分别标准化到均值为 0、标准差为 1，防止某一方因样本占比或数值幅度盖过另一方。"""
    out = np.empty_like(adv, dtype=np.float32)
    for g in np.unique(groups):
        m = groups == g
        x = adv[m]
        out[m] = (x - x.mean()) / (x.std() + 1e-8) if m.sum() > 1 else 0.0
    return out


def explained_variance(target, prediction) -> float:
    """价值解释方差：1 代表完美预测，0 代表不比猜常数均值更好，< 0 代表预测反了或噪声比信号大。"""
    variance = float(np.var(target))
    return float(1 - np.var(target - prediction) / variance) if variance > 0 else 0.0


def encounter_name(encounter) -> str:
    from .sim import sim
    try:
        return sim.Encounter(int(encounter)).name
    except Exception:
        return str(encounter)


def run_metrics(finished) -> dict:
    """汇总本轮已结束整局的死亡楼层、房间类型、精英/Boss 进场与胜场统计。"""
    lost = [f for f in finished if not f["won"]]
    fights = {k: {"entered": sum(f["fought"][k] for f in finished)} for k in ("normal", "elite", "boss")}
    fights["elite"]["won"] = sum(f["elites"] for f in finished)
    fights["boss"]["won"] = sum(f["bosses"] for f in finished)
    in_fight = [f for f in lost if f["death_room"] != "noncombat" and f["encounter"] is not None]
    return {"death_floors": {str(k): v for k, v in sorted(Counter(f["floor"] for f in lost).items())},
            "deaths_by_room": dict(Counter(f["death_room"] for f in lost)), "fights": fights,
            "deaths_by_encounter": {encounter_name(k): v for k, v in
                                    Counter(f["encounter"] for f in in_fight).most_common(8)}}


def error_line(f) -> str:
    return (f'{f["error"]} [seed={f["seed"]} floor={f["floor"]} encounter={encounter_name(f["encounter"])} '
            f'room={f["death_room"]} decisions={f["decisions"]}]')


def anomaly_line(f, run: Path, update: int) -> dict:
    """非正常结束的局（no_actions / stall / cap）记一行；no_actions 另把现场快照写到 ``<run>/anomalies/``，
    之后可用 ``rc.restore(zlib.decompress(open(path, "rb").read()))`` 重看。"""
    line = {"reason": f["reason"], "mode": f["mode"], "seed": f["seed"], "floor": f["floor"],
            "encounter": encounter_name(f["encounter"]), "decisions": f["decisions"]}
    x = f.get("anomaly")
    if x:
        line["screen"] = x["screen"]
        try:
            blob = base64.b64decode(x["snapshot_zlib_b64"], validate=True)
            path = run / "anomalies" / f'u{update}_{f["reason"]}_{f["seed"]}.snap'
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(blob)
            line["snapshot"] = str(path)
        except Exception as exc:      # 写不了快照也不能打断训练
            line["snapshot"] = f"not saved: {x['snapshot_zlib_b64'][:80]} / {exc}"[:200]
    return line


def _make_late_game_stress_obs(packed_sample: dict, target_ctx: int = 192,
                               target_cmb: int = 64, target_cand: int = 64) -> dict:
    """用一条真实观察构造第三幕大牌组/水晶球级别的压力测试样本（约 256 个实体 + 64 个候选动作），
    供 --bench 提前检验后期高负载下会不会爆显存。"""
    o = unpack(packed_sample)
    ctx_idx = np.resize(np.arange(max(1, o.n_ctx)), target_ctx)
    if len(o.kind) > o.n_ctx:
        cmb_src = np.arange(o.n_ctx, len(o.kind))
        cmb_idx = np.resize(cmb_src, target_cmb)
        kind = np.concatenate([o.kind[ctx_idx], o.kind[cmb_idx]])
        ids = np.concatenate([o.id[ctx_idx], o.id[cmb_idx]])
        num = np.concatenate([o.num[ctx_idx], o.num[cmb_idx]], axis=0)
    else:
        # 原本是局外样本时，用合法的手牌类型（kind=16, id=1）填充战斗槽做纯显存压力测试
        kind = np.concatenate([o.kind[ctx_idx], np.full(target_cmb, 16, np.int64)])
        ids = np.concatenate([o.id[ctx_idx], np.ones(target_cmb, np.int64)])
        num = np.concatenate([o.num[ctx_idx], np.zeros((target_cmb, o.num.shape[1]), np.float32)], axis=0)
    c_idx = np.resize(np.arange(len(o.cand_type)), target_cand)
    t1 = np.where(o.cand_t1[c_idx] < o.n_ctx, o.cand_t1[c_idx], -1)
    t2 = np.where(o.cand_t2[c_idx] < o.n_ctx, o.cand_t2[c_idx], -1)
    from .obs import UObs
    stressed = UObs(kind, ids, num, o.edges, o.global_row.copy(), o.player_row.copy(),
                    o.cand_type[c_idx], np.arange(target_cand, dtype=np.int64),
                    t1, t2, o.cand_num[c_idx], True, target_ctx)
    stressed.schema_id = o.schema_id
    return pack(stressed)


class Trainer:
    def __init__(self, args):
        self.args = args
        self.dev = torch.device(args.device)
        if self.dev.type == "cuda" and self.dev.index is None:
            # 默认 "--device cuda" 没有索引（index=None），PyTorch 的 set_per_process_memory_fraction 必须接收具体整数索引（如 cuda:0）
            self.dev = torch.device("cuda", torch.cuda.current_device())
        self.amp = self.dev.type == "cuda"
        if self.dev.type == "cuda":
            # 开启 TensorFloat-32：让所有保留为 FP32 的小层也能跑在 GPU Tensor Core 上，提速数倍且不丢动态范围
            torch.set_float32_matmul_precision("high")
            torch.backends.cuda.matmul.allow_tf32 = True
            torch.backends.cudnn.allow_tf32 = True
            if 0.0 < args.max_vram_frac < 1.0:
                # 限制单进程最多使用物理显存的 92%：触顶时逼迫 PyTorch 立刻回收自身缓存碎片，
                # 绝不让 Windows/WSL2 偷偷借用慢速系统内存导致训练慢几倍。
                try:
                    torch.cuda.set_per_process_memory_fraction(float(args.max_vram_frac), int(self.dev.index))
                except (RuntimeError, ValueError):
                    pass
        if not args.bench:
            args.run.mkdir(parents=True, exist_ok=True)
        cfg = N.UnifiedNetConfig(dim=args.dim, ctx_layers=args.ctx_layers, combat_layers=args.combat_layers,
                                 heads=args.heads, observation_schema="spire.public/1",
                                 value_hidden=args.value_hidden)
        self.net = N.UnifiedNet(cfg).to(self.dev)
        self.opt = torch.optim.AdamW(self.net.parameters(), lr=args.lr, weight_decay=0.0, betas=(0.9, 0.999))
        # EMA 评估模型常驻 CPU 内存：它不参与采样和反向传播，放在 CPU 可直接省下 0.3～0.8 GB 宝贵显存
        self.ema = N.UnifiedNet(cfg).eval()
        self.ema.load_state_dict(self.net.state_dict())
        for prm in self.ema.parameters():
            prm.requires_grad_(False)
        self.update = 0
        self.opt_steps = 0      # 跨分段累计优化器步数（用于学习率预热）
        self.vnorm = ValueNorm()
        self.samples_total = 0
        self.wall = 0.0          # 跨分段累计训练总秒数
        self.timing = defaultdict(float)    # 当前这次更新各阶段的耗时统计（网络更新部分）
        self.ctiming = defaultdict(float)   # 采样部分的耗时（并行时由采样线程单独写，DEVLOG 77）
        # 采样与更新并行（DEVLOG 77）：采样线程用一份单独的"采样网络"和它自己的价值归一化快照，
        # 每次更新结束后从训练网络整体拷一次；训练线程同时在 self.net 上更新，两边互不干扰。
        self.actor = None
        self.actor_vnorm = None
        self.actor_stream = None
        self.resume()

    # ---------------------------------------------------------------- 检查点存取
    def _paths(self):
        return self.args.run / "latest.pt", self.args.run / "ema.pt"

    def resume(self):
        latest, _ = self._paths()
        if not latest.exists():
            return
        ck = torch.load(latest, map_location="cpu", weights_only=False)
        from . import public_obs
        if ck["public_feature_version"] != public_obs.FEATURE_VERSION or ck["public_catalog_sha256"] != public_obs.CATALOG_SHA256:
            raise SystemExit(f"{latest}: observation version differs from the code; start a new --run")
        if {"value_hidden": False, **ck["config"]} != N.asdict(self.net.cfg):
            raise SystemExit(f"{latest}: network config {ck['config']} differs from the arguments "
                             f"(was --size different from the first start? see sessions.jsonl in the run directory)")
        self.net.load_state_dict(ck["state"])
        self.ema.load_state_dict(ck["ema"])
        self.load_extra(ck)
        self.opt.load_state_dict(ck["opt"])
        self.update, self.samples_total, self.wall = ck["update"], ck["samples_total"], ck["wall"]
        self.opt_steps = ck.get("optimizer_steps_total", self._adam_steps())
        if "value_norm" in ck:
            self.vnorm.load_state_dict(ck["value_norm"])
        print(f"resumed {latest}: update {self.update}, {self.samples_total} samples, {self.wall / 3600:.2f} h")

    # ---- 给 grpo.py（DEVLOG 85）留的钩子；纯 PPO 下全部什么都不做
    def load_extra(self, ck: dict) -> None:
        """续训时读检查点里子类自己的字段。"""

    def extra_state(self) -> dict:
        """存盘时附加到 latest.pt 的子类字段。"""
        return {}

    def make_pool(self, seed: int):
        """建采样进程池。"""
        a = self.args
        return Pool(a.workers, a.games, seed, a.ascension, a.reward or None, a.practice, a.value_hidden)

    def minibatch_extra(self, epoch: int, mb_index: int, n_minibatches: int):
        """每个 minibatch 在 PPO 损失反传之后、梯度裁剪之前调用：子类可以再反传一项损失。"""

    def _adam_steps(self) -> int:
        """从 AdamW 自身状态读取已走步数（用于兼容没有记录 optimizer_steps_total 的早期检查点）。"""
        for st in self.opt.state.values():
            if "step" in st:
                return int(st["step"])
        return 0

    def lr_at(self, step: int) -> float:
        """前 --warmup-steps 步线性预热学习率，之后保持恒定。"""
        return self.args.lr * min(1.0, (step + 1) / max(1, self.args.warmup_steps))

    def save(self):
        from . import public_obs
        from .sim import sim
        self.args.run.mkdir(parents=True, exist_ok=True)
        latest, ema = self._paths()
        meta = {"format": "spire_rl.unified/1", "config": N.asdict(self.net.cfg),
                "public_catalog_sha256": public_obs.CATALOG_SHA256, "public_feature_version": public_obs.FEATURE_VERSION,
                "macro_obs_version": int(sim.MACRO_OBS_VERSION), "combat_obs_version": int(sim.COMBAT_OBS_VERSION),
                "ruleset": sim.ENGINE_RULESET_ID}
        full = dict(meta, state=self.net.state_dict(), ema=self.ema.state_dict(), opt=self.opt.state_dict(),
                    update=self.update, optimizer_steps_total=self.opt_steps, value_norm=self.vnorm.state_dict(),
                    samples_total=self.samples_total, wall=self.wall,
                    args=vars(self.args) | {"run": str(self.args.run)}, **self.extra_state())
        for path, payload in ((latest, full), (ema, dict(meta, state=self.ema.state_dict(), value_norm=self.vnorm.state_dict(),
                                                          extra={"update": self.update}))):
            tmp = path.with_suffix(".tmp")
            torch.save(payload, tmp)
            os.replace(tmp, path)          # 原子替换，绝不留下写了一半的损坏检查点

    # ---------------------------------------------------------------- 策略推理
    @torch.no_grad()
    def policy(self, packed, allowed, hidden=None, outcome=False):
        """对一批待决策局面跑网络推理，返回与输入顺序一一对应的 (采样动作, log概率, 真实单位价值估计)；
        ``outcome=True`` 时再多返回 [n, 3] 的过第一幕 / 过第二幕 / 通关概率（DEVLOG 88）。
        内部同样按序列长度分桶并受 infer_tokens 上限保护，防止大牌组或水晶球撑爆推理显存。"""
        model = self.actor if self.actor is not None else self.net
        if self.actor is None:
            self.net.eval()
        n = len(packed)
        acts_out = np.empty(n, np.int64)
        logps_out = np.empty(n, np.float32)
        vals_out = np.empty(n, np.float32)
        out_prob = np.empty((n, 3), np.float32)
        pad_to = PAD_ALIGN if self.dev.type == "cuda" else 1
        use_pin = self.dev.type == "cuda"
        lengths = entity_lengths(packed) if n > 1 else None
        for idx in microbatches(np.arange(n), self.args.infer_batch, lengths, self.args.infer_tokens):
            t0 = time.perf_counter()
            b = self._collate([packed[j] for j in idx], pad_to, use_pin)
            if hidden is not None:
                h = torch.from_numpy(np.stack([hidden[j] for j in idx])).long()
                b.hidden = h.pin_memory() if use_pin else h
            b = b.to(self.dev, non_blocking=use_pin)
            allow_cpu = _allowed_tensor([allowed[j] for j in idx], b.cmask.shape[1])
            if use_pin:
                allow_cpu = allow_cpu.pin_memory()
            allow_dev = allow_cpu.to(self.dev, non_blocking=use_pin)
            t1 = time.perf_counter()
            with torch.autocast("cuda", dtype=torch.bfloat16, enabled=self.amp):
                out = model(b, need_aux=False)
            lp = _masked_logp({"logp": out["logp"].float()}, allow_dev)
            a = torch.distributions.Categorical(logits=lp).sample()
            acts_out[idx] = a.cpu().numpy()
            logps_out[idx] = lp.gather(1, a[:, None])[:, 0].cpu().numpy()
            vals_out[idx] = self._value_out(out["value"].float(), self.actor_vnorm).cpu().numpy()
            if outcome:
                out_prob[idx] = torch.sigmoid(out["outcome"].float()).cpu().numpy()
            t2 = time.perf_counter()        # .cpu() 等待本块 GPU 完成
            self.ctiming["collect_prepare"] += t1 - t0
            self.ctiming["collect_network"] += t2 - t1
        if outcome:
            return acts_out, logps_out, vals_out, out_prob
        return acts_out, logps_out, vals_out

    def _collate(self, packed, pad_to, pin):
        """拼批（DEVLOG 77）：默认直接从稀疏格式拼，--collate unpack 回到旧的先展开再拼。"""
        if self.args.collate == "unpack":
            return N.collate([unpack(x) for x in packed], pad_to=pad_to, pin_memory=pin)
        return N.collate_packed(packed, pad_to=pad_to, pin_memory=pin)

    def _value_out(self, v, vnorm=None):
        """把网络输出的归一化价值转换回真实奖励尺度（并行采样时用采样网络对应的统计快照）。"""
        vn = self.vnorm if vnorm is None else vnorm
        return vn.denormalize(v) if self.args.value_norm else v

    # ---------------------------------------------------------------- 采样与更新并行（DEVLOG 77）
    def _setup_actor(self):
        """建一份只做推理的采样网络（约 0.3 GB 显存），GPU 上给它单独一条 CUDA 流，
        这样它的 .cpu() 只等自己的推理，不会排在训练的计算后面。"""
        self.actor = copy.deepcopy(self.net).eval()
        for prm in self.actor.parameters():
            prm.requires_grad_(False)
        self.actor_vnorm = ValueNorm()
        if self.dev.type == "cuda":
            self.actor_stream = torch.cuda.Stream(self.dev)
        self._sync_actor()

    @torch.no_grad()
    def _sync_actor(self):
        """把训练网络的当前权重和价值归一化统计拷给采样网络。只在采样线程空闲时调用。"""
        for x, y in zip(self.actor.parameters(), self.net.parameters()):
            x.copy_(y)
        for x, y in zip(self.actor.buffers(), self.net.buffers()):
            x.copy_(y)
        self.actor_vnorm.load_state_dict(self.vnorm.state_dict())
        if self.dev.type == "cuda":
            torch.cuda.synchronize(self.dev)

    def _collect_bg(self, pool, steps):
        """采样线程的入口：在采样网络自己的 CUDA 流上跑一整批采样。"""
        ctx = torch.cuda.stream(self.actor_stream) if self.actor_stream is not None else contextlib.nullcontext()
        with ctx:
            return self.collect(pool, steps)

    @torch.no_grad()
    def _update_value_norm(self, targets) -> np.ndarray:
        """更新价值目标的均值/标准差，并用 PopArt 同步调整价值头最后一层的线性权重与偏置：
        保证统计量更新前后，同一个局面还原出的真实价值预测 V_real 严格连续、不发生跳变。
        注：第 1 次更新前（weight == 0）网络还是随机初始状态，不做反向缩放以免放大随机初始噪声。"""
        had_stats = self.vnorm.weight > 0.0
        old_mean, old_std = self.vnorm.mean, self.vnorm.std
        # 每批的衰减按样本数换算（DEVLOG 77）：小批多次与原来大批少次的平均速度一致。
        self.vnorm.update(targets, beta=math.exp(-len(targets) / max(1.0, self.args.value_norm_samples)))
        if had_stats:
            new_mean, new_std = self.vnorm.mean, self.vnorm.std
            scale = old_std / new_std
            shift = (old_mean - new_mean) / new_std
            for model in (self.net, self.ema):
                last = model.value_head[-1]
                last.weight.mul_(scale)
                last.bias.mul_(scale).add_(shift)
                if model.cfg.value_hidden:
                    hlast = model.hidden_value[-1]
                    hlast.weight.mul_(scale)
                    hlast.bias.mul_(scale)
        return self.vnorm.normalize(targets).astype(np.float32)

    # ---------------------------------------------------------------- 同步采样
    def _record_before(self, buf, prev, act, logp, val, use_hidden, oprob=None):
        """一步决策中"出动作之前"就能确定的部分：观察、合法动作、动作、log 概率、价值、战斗/层数/场次。"""
        packed = [s.obs for s in prev]
        buf["obs"].append(packed); buf["allowed"].append([s.allowed for s in prev])
        if use_hidden:
            buf["hidden"].append([s.hidden for s in prev])
        buf["act"].append(act); buf["logp"].append(logp); buf["val"].append(val)
        buf["combat"].append(np.array([bool(x["in_combat"]) for x in packed]))
        buf["floor"].append(np.array([s.floor for s in prev], np.int64))
        buf["fight"].append(np.array([s.fight for s in prev], np.int64))
        buf["acts"].append(np.array([s.acts for s in prev], np.int64))
        buf["oprob"].append(oprob if oprob is not None else np.zeros((len(prev), 3), np.float32))

    def _record_after(self, buf, steps, finished, use_hidden, two_level):
        """模拟器执行完这一步后：奖励（含练习战胜利的价值自举）、是否结束、结束局的信息。"""
        rew_t = np.array([s.reward for s in steps], np.float32)
        boots = [(i, s.boot) for i, s in enumerate(steps) if s.boot is not None]
        q_boot = {}
        if boots:       # 练习战胜利：用战后奖励界面的价值估计做收尾结算（同层不额外打折）
            obs_b = [x for _, x in boots]
            _, _, v_b, q_b = self.policy(obs_b, [np.ones(len(x["cand_type"]), bool) for x in obs_b],
                                         [np.zeros(HIDDEN_CARDS, np.int32) for _ in obs_b] if use_hidden else None,
                                         outcome=True)
            rew_t[[i for i, _ in boots]] += (1.0 if two_level else self.args.gamma) * v_b
            q_boot = {i: q for (i, _), q in zip(boots, q_b)}
        end = np.zeros((len(steps), 3), np.float32)
        for i, s in enumerate(steps):
            if s.done:
                end[i] = outcome_end(s, q_boot.get(i))
        buf["oend"].append(end)
        buf["rew"].append(rew_t)
        buf["done"].append(np.array([s.done for s in steps], bool))
        finished += [s.info for s in steps if s.info]

    def _policy_on(self, steps, use_hidden):
        return self.policy([s.obs for s in steps], [s.allowed for s in steps],
                           [s.hidden for s in steps] if use_hidden else None, outcome=True)

    def _rollout_lockstep(self, pool, steps, per_game, use_hidden, two_level):
        """旧做法（--no-overlap）：所有对局一起等显卡，再一起等模拟器。"""
        buf = {k: [] for k in ("obs", "allowed", "hidden", "act", "logp", "val", "rew", "done", "combat", "floor", "fight",
                               "acts", "oprob", "oend")}
        finished = []
        for _ in range(per_game):
            act, logp, val, oprob = self._policy_on(steps, use_hidden)
            self._record_before(buf, steps, act, logp, val, use_hidden, oprob)
            t_env = time.perf_counter()
            steps = pool.act(act.tolist())
            self.ctiming["collect_simulator"] += time.perf_counter() - t_env
            self._record_after(buf, steps, finished, use_hidden, two_level)
        _, _, last_val, buf["last_q"] = self._policy_on(steps, use_hidden)
        return buf, finished, steps, last_val

    def _rollout_overlap(self, pool, groups, steps, per_game, use_hidden, two_level):
        """DEVLOG 77：两组模拟进程轮流——显卡给一组出动作时，另一组在模拟器里执行上一步。
        每组仍是同一版网络、同策略采样，学习过程与锁步完全相同，只是不再互相干等。
        各组单独记录，最后按原来的对局顺序（先第 0 组的进程，再第 1 组）拼回 [时间, 对局]。"""
        keys = ("obs", "allowed", "hidden", "act", "logp", "val", "rew", "done", "combat", "floor", "fight",
                "acts", "oprob", "oend")
        g = pool.games
        cur = [[s for w in ws for s in steps[w * g:(w + 1) * g]] for ws in groups]
        bufs = [{k: [] for k in keys} for _ in groups]
        finished = []
        in_flight = [False] * len(groups)
        for _ in range(per_game):
            for k, ws in enumerate(groups):
                if in_flight[k]:
                    t_env = time.perf_counter()
                    cur[k] = pool.recv(ws)              # 通常早已算完，几乎不等
                    self.ctiming["collect_simulator"] += time.perf_counter() - t_env
                    self._record_after(bufs[k], cur[k], finished, use_hidden, two_level)
                act, logp, val, oprob = self._policy_on(cur[k], use_hidden)
                self._record_before(bufs[k], cur[k], act, logp, val, use_hidden, oprob)
                pool.send(ws, act.tolist())             # 不等结果，转去给另一组算
                in_flight[k] = True
        for k, ws in enumerate(groups):
            t_env = time.perf_counter()
            cur[k] = pool.recv(ws)
            self.ctiming["collect_simulator"] += time.perf_counter() - t_env
            self._record_after(bufs[k], cur[k], finished, use_hidden, two_level)
        lasts = [self._policy_on(cur[k], use_hidden) for k in range(len(groups))]
        last_vals = [x[2] for x in lasts]
        buf = {k: [] for k in keys}
        for t in range(per_game):
            for key in ("obs", "allowed", "hidden"):
                if bufs[0][key]:
                    buf[key].append([x for b in bufs for x in b[key][t]])
            for key in ("act", "logp", "val", "rew", "done", "combat", "floor", "fight", "acts", "oprob", "oend"):
                buf[key].append(np.concatenate([b[key][t] for b in bufs]))
        buf["last_q"] = np.concatenate([x[3] for x in lasts])
        return buf, finished, [s for c in cur for s in c], np.concatenate(last_vals)

    def collect(self, pool, steps):
        """多环境锁步推进直到采满 --samples 个决策，并计算优势与价值目标。"""
        n = len(steps)
        per_game = math.ceil(self.args.samples / n)
        two_level = self.args.credit == "two-level"
        use_hidden = self.args.value_hidden
        self.ctiming.clear()
        finished, t0 = [], time.time()
        groups = pool.halves() if getattr(self.args, "overlap", True) and hasattr(pool, "halves") else None
        if groups and len(groups) > 1:
            buf, finished, steps, last_val = self._rollout_overlap(pool, groups, steps, per_game, use_hidden, two_level)
        else:
            buf, finished, steps, last_val = self._rollout_lockstep(pool, steps, per_game, use_hidden, two_level)
        T = per_game
        rew, done, val = np.stack(buf["rew"]), np.stack(buf["done"]), np.stack(buf["val"])
        combat = np.stack(buf["combat"])
        if two_level:
            a = self.args
            adv, ret, full_return = two_level_gae(
                rew, done, val, combat, np.stack(buf["floor"]), np.stack(buf["fight"]), last_val,
                np.array([bool(s.obs["in_combat"]) for s in steps]), np.array([s.floor for s in steps]),
                np.array([s.fight for s in steps]), a.gamma_floor, a.lam_combat, a.lam_macro)
        else:
            adv = np.zeros((T, n), np.float32); gae = np.zeros(n, np.float32)
            g, lam = self.args.gamma, self.args.lam
            for t in reversed(range(T)):
                nxt = last_val if t == T - 1 else val[t + 1]
                nonterm = 1.0 - done[t]
                delta = rew[t] + g * nxt * nonterm - val[t]
                gae = delta + g * lam * nonterm * gae
                adv[t] = gae
            ret = adv + val
            full_return = np.zeros((T, n), np.float32); following = last_val.copy()
            for t in reversed(range(T)):
                following = rew[t] + g * (1.0 - done[t]) * following
                full_return[t] = following
        c, m = combat.reshape(-1), ~combat.reshape(-1)
        rf, vf = ret.reshape(-1), val.reshape(-1)
        diag = {"value_ev": explained_variance(rf, vf),
                "value_ev_full_return": explained_variance(full_return.reshape(-1), vf),
                "value_ev_combat": explained_variance(rf[c], vf[c]) if c.any() else None,
                "value_ev_macro": explained_variance(rf[m], vf[m]) if m.any() else None,
                "macro_share": float(m.mean()),
                "advantage_std_combat": float(adv.reshape(-1)[c].std()) if c.any() else None,
                "advantage_std_macro": float(adv.reshape(-1)[m].std()) if m.any() else None,
                "value_mean": float(val.mean()), "value_std": float(val.std()),
                "return_std": float(full_return.std()), "advantage_std": float(adv.std())}
        flat = lambda x: [y for row in x for y in row]
        o_t, o_m = outcome_targets(np.stack(buf["oprob"]), np.stack(buf["acts"]), done, np.stack(buf["oend"]),
                                   buf["last_q"], np.array([s.acts for s in steps]), self.args.outcome_lam)
        o_t, o_m, o_p = o_t.reshape(-1, 3), o_m.reshape(-1, 3), np.stack(buf["oprob"]).reshape(-1, 3)
        diag["outcome"] = {name: {"pred": float(o_p[o_m[:, k], k].mean()) if o_m[:, k].any() else None,
                                  "target": float(o_t[o_m[:, k], k].mean()) if o_m[:, k].any() else None,
                                  "samples": int(o_m[:, k].sum())} for k, name in enumerate(OUTCOME_NAMES)}
        batch = {"obs": flat(buf["obs"]), "allowed": flat(buf["allowed"]), "act": np.concatenate(buf["act"]),
                 "logp": np.concatenate(buf["logp"]), "adv": adv.reshape(-1), "ret": ret.reshape(-1),
                 "val": val.reshape(-1), "combat": combat.reshape(-1), "out_t": o_t, "out_m": o_m, "diag": diag}
        if use_hidden:
            batch["hidden"] = np.stack(flat(buf["hidden"]))
        return batch, finished, steps, time.time() - t0

    # ---------------------------------------------------------------- PPO 网络更新
    def learn(self, batch):
        a = self.args
        frac = min(1.0, self.samples_total / max(1.0, a.ent_samples))    # 按样本数，与批大小无关
        ent_coef = a.ent_start + (a.ent_end - a.ent_start) * frac
        n = len(batch["act"])
        adv = batch["adv"]
        if a.credit == "two-level" and "combat" in batch:
            adv = normalize_by_group(adv, batch["combat"])
        else:
            adv = (adv - adv.mean()) / (adv.std() + 1e-8)
        if a.value_norm:
            ret_target = self._update_value_norm(batch["ret"])
        else:
            ret_target = batch["ret"]
        stats = {"policy_loss": [], "value_loss": [], "entropy": [], "kl": [], "clipfrac": [], "outcome_loss": []}
        has_out = "out_t" in batch
        self.net.train()
        stop = False
        optimizer_steps, kl_max, kl_stop_at, kl_lag = 0, float("-inf"), None, None
        lengths = entity_lengths(batch["obs"]) if a.sort_micro else None
        real_tokens = padded_tokens = max_tokens = rows_done = 0
        pad_to = PAD_ALIGN if self.dev.type == "cuda" else 1
        use_pin = self.dev.type == "cuda"
        if self.dev.type == "cuda":
            torch.cuda.reset_peak_memory_stats(self.dev)
        for epoch in range(a.epochs):
            order = np.random.permutation(n)
            mbs = minibatches(order, a.minibatch)
            for mb_index, mb in enumerate(mbs):
                self.opt.zero_grad(set_to_none=True)
                # 在 GPU 上按每块真实样本占比加权累加统计量：
                # 1) 避免每个 microbatch 调 5 次 .item() 把 CPU/GPU 流水线卡死；
                # 2) 防止末尾小块（如长序列切出的十几行）在 KL 早停判断里占比过大。
                mb_metrics = torch.zeros(6, dtype=torch.float64, device=self.dev)
                for idx in microbatches(mb, a.micro, lengths, a.micro_tokens if a.sort_micro else 0):
                    t0 = time.perf_counter()
                    b = self._collate([batch["obs"][i] for i in idx], pad_to, use_pin)
                    rows = b.mask.shape[0]; rows_done += rows
                    real_tokens += int(b.mask.sum()) + int(b.c_mask.sum())
                    padded_tokens += rows * (b.mask.shape[1] + b.c_mask.shape[1])
                    max_tokens = max(max_tokens, int((b.mask.sum(1) + b.c_mask.sum(1)).max()))
                    if "hidden" in batch:
                        h = torch.from_numpy(batch["hidden"][idx]).long()
                        b.hidden = h.pin_memory() if use_pin else h
                    b = b.to(self.dev, non_blocking=use_pin)
                    allow_cpu = _allowed_tensor([batch["allowed"][i] for i in idx], b.cmask.shape[1])
                    act_cpu = torch.from_numpy(batch["act"][idx])
                    old_cpu = torch.from_numpy(batch["logp"][idx])
                    adv_cpu = torch.from_numpy(adv[idx])
                    ret_cpu = torch.from_numpy(ret_target[idx])
                    if use_pin:
                        allow_cpu = allow_cpu.pin_memory()
                        act_cpu = act_cpu.pin_memory()
                        old_cpu = old_cpu.pin_memory()
                        adv_cpu = adv_cpu.pin_memory()
                        ret_cpu = ret_cpu.pin_memory()
                    allowed = allow_cpu.to(self.dev, non_blocking=use_pin)
                    act = act_cpu.to(self.dev, non_blocking=use_pin)
                    old = old_cpu.to(self.dev, non_blocking=use_pin)
                    A = adv_cpu.to(self.dev, non_blocking=use_pin)
                    R = ret_cpu.to(self.dev, non_blocking=use_pin)
                    t1 = time.perf_counter()
                    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=self.amp):
                        out = self.net(b, need_aux=False)
                    lp_all = _masked_logp({"logp": out["logp"].float()}, allowed)
                    lp = lp_all.gather(1, act[:, None])[:, 0]
                    ratio = torch.exp(lp - old)
                    pl = -torch.min(ratio * A, ratio.clamp(1 - a.clip, 1 + a.clip) * A).mean()
                    vl = (out["value"].float() - R).pow(2).mean()
                    p_all = lp_all.exp()
                    ent = -(p_all * lp_all.masked_fill(~allowed, 0.0)).sum(-1).mean()
                    weight = len(idx) / len(mb)
                    if has_out:     # DEVLOG 88：三个概率头，只在尚未达成的里程碑上算
                        OT = torch.from_numpy(batch["out_t"][idx]).to(self.dev)
                        OM = torch.from_numpy(batch["out_m"][idx].astype(np.float32)).to(self.dev)
                        ol = (F.binary_cross_entropy_with_logits(out["outcome"].float(), OT, reduction="none")
                              * OM).sum() / OM.sum().clamp(min=1.0)
                    else:
                        ol = torch.zeros((), device=self.dev)
                    loss = (pl + a.vf_coef * vl - ent_coef * ent + a.outcome_coef * ol) * weight
                    loss.backward()
                    with torch.no_grad():
                        kl_chunk = (old - lp).mean()
                        clip_chunk = ((ratio - 1).abs() > a.clip).float().mean()
                        mb_metrics += weight * torch.stack(
                            (pl.detach(), vl.detach(), ent.detach(), kl_chunk, clip_chunk, ol.detach())
                        ).double()
                    t2 = time.perf_counter()
                    self.timing["learn_prepare"] += t1 - t0
                    self.timing["learn_network"] += t2 - t1
                self.minibatch_extra(epoch, mb_index, len(mbs))
                t3 = time.perf_counter()
                torch.nn.utils.clip_grad_norm_(self.net.parameters(), a.grad_clip)
                lr = self.lr_at(self.opt_steps)
                for gr in self.opt.param_groups:
                    gr["lr"] = lr
                self.opt.step()
                self.opt_steps += 1
                # 每个 minibatch 结束时只同步 1 次标量（每次更新共 32 次，替代原先的 1,000+ 次）
                pl_v, vl_v, ent_v, mb_kl, clip_v, ol_v = mb_metrics.cpu().tolist()
                self.timing["learn_optimizer"] += time.perf_counter() - t3
                optimizer_steps += 1
                stats["policy_loss"].append(pl_v); stats["value_loss"].append(vl_v)
                stats["entropy"].append(ent_v); stats["kl"].append(mb_kl); stats["clipfrac"].append(clip_v)
                stats["outcome_loss"].append(ol_v)
                kl_max = max(kl_max, mb_kl)
                if kl_lag is None:
                    # 并行采样时这批数据来自上一版网络，第一个 minibatch（还没走任何一步）量到的 KL
                    # 就是这一版滞后造成的差距；早停只管"本次更新自己走了多远"，所以从这里起算。
                    kl_lag = mb_kl if self.actor is not None else 0.0
                # DEVLOG 90：滞后最多扣 kl_lag_cap。`runs/5090-grpo2` 第 11–12、36–38 次更新滞后 0.23–0.44，
                # 阈值跟着抬到 0.26–0.47，一次更新走得太远（裁剪比例 75–88%），之后几乎每局第一场就死。
                if mb_kl > min(kl_lag, a.kl_lag_cap) + a.target_kl:
                    stop = True
                    kl_stop_at = {"epoch": epoch + 1, "minibatch": mb_index + 1, "rows": len(mb), "kl": mb_kl}
                    break
            if stop:
                break
        out = {k: float(np.mean(v)) if v else None for k, v in stats.items()}
        out.update(lr=lr, ent_coef=ent_coef, kl_stop=stop, epochs_done=epoch + 1, optimizer_steps=optimizer_steps,
                   value_norm={"mean": self.vnorm.mean, "std": self.vnorm.std, "on": bool(a.value_norm)},
                   optimizer_steps_total=self.opt_steps,
                   kl_max=kl_max, kl_stop_at=kl_stop_at, kl_lag=kl_lag,
                   learn_tokens={"padded_over_real": padded_tokens / max(1, real_tokens),
                                 "real_per_row": real_tokens / max(1, rows_done), "max_per_row": max_tokens})
        if self.dev.type == "cuda":
            free, total = torch.cuda.mem_get_info(self.dev)
            out["gpu_memory_gib"] = {"peak_allocated": torch.cuda.max_memory_allocated(self.dev) / 2**30,
                                     "peak_reserved": torch.cuda.max_memory_reserved(self.dev) / 2**30,
                                     "free_after": free / 2**30, "total": total / 2**30}
        return out

    @torch.no_grad()
    def ema_step(self, dt=None, batch_samples=None):
        """按样本数（而非墙钟秒数或更新次数）平滑更新 CPU 上的 EMA 权重：
        - 第 1 次更新时 decay=0，直接用第 1 次更新后的权重覆盖初始随机噪声；
        - 早期按 (update - 1) / update 平滑过渡，稳定后每次按 exp(-本批样本数 / ema_samples) 衰减；
        - 不受批大小、显卡卡顿、笔记本休眠或换机器影响（DEVLOG 77 起）。"""
        u = max(1, self.update)
        n = float(batch_samples or self.args.samples)
        target_decay = math.exp(-n / max(1.0, self.args.ema_samples))
        decay = 0.0 if u <= 1 else min(target_decay, (u - 1) / u)
        for e, p_ in zip(self.ema.parameters(), self.net.parameters()):
            e.mul_(decay).add_(p_.detach().to(device=e.device, dtype=e.dtype), alpha=1.0 - decay)
        for e, b in zip(self.ema.buffers(), self.net.buffers()):
            e.copy_(b.to(device=e.device, dtype=e.dtype))

    # ---------------------------------------------------------------- 训练主循环
    def run(self):
        a = self.args
        stop = {"flag": False}
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: stop.__setitem__("flag", True))
        pool = self.make_pool(a.seed + 7919 * self.update)
        print(f"net {N.count_params(self.net) / 1e6:.1f}M params on {self.dev}; {a.workers} workers x {a.games} games")
        from .sim import sim
        with open(a.run / "sessions.jsonl", "a") as f:
            f.write(json.dumps({"start": time.strftime("%Y-%m-%d %H:%M:%S"), "update": self.update,
                                "ruleset": sim.ENGINE_RULESET_ID, "params_m": round(N.count_params(self.net) / 1e6, 1),
                                "args": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(a).items()}}) + "\n")
        session0, last_save = time.time(), time.time()
        log = open(a.run / "log.jsonl", "a")
        # 采样与更新并行（DEVLOG 77）：后台线程采第 k+1 批的同时，主线程用第 k 批更新网络。
        # 第 k+1 批用的是第 k 次更新之前的网络（滞后一个版本，标准的异步 PPO：比率仍用采样时记下的
        # log 概率，KL 早停从滞后的起点算，见 learn）。--no-async 回到串行。
        executor, fut = (ThreadPoolExecutor(max_workers=1, thread_name_prefix="collect") if a.async_collect else None), None

        def last_batch() -> bool:
            """这一批是不是本次运行的最后一批（是的话就不再提前开始采下一批）。"""
            return (stop["flag"] or bool(a.hours and time.time() - session0 > a.hours * 3600)
                    or bool(a.max_updates and self.update + 1 >= a.max_updates))
        try:
            steps = pool.reset()
            if executor:
                self._setup_actor()
                fut = executor.submit(self._collect_bg, pool, steps)
            while not stop["flag"]:
                t0 = time.time()
                self.timing.clear()
                if executor:
                    if fut is None:
                        break
                    batch, all_finished, steps, t_collect = fut.result()
                    fut = None
                    ctiming = dict(self.ctiming)
                    collect_wait = time.time() - t0          # 主线程真正停下来等采样的时间
                    self._sync_actor()                       # 下一批用刚才更新完的网络
                    if not last_batch():
                        fut = executor.submit(self._collect_bg, pool, steps)
                else:
                    batch, all_finished, steps, t_collect = self.collect(pool, steps)
                    ctiming = dict(self.ctiming)
                    collect_wait = t_collect
                finished = [f for f in all_finished if f["mode"] == "full"]
                practice = [f for f in all_finished if f["mode"] == "practice"]
                t1 = time.time()
                st = self.learn(batch)
                t2 = time.time()
                self.update += 1
                self.samples_total += len(batch["act"])
                self.wall += t2 - t0
                self.ema_step(batch_samples=len(batch["act"]))
                rec = {"update": self.update, "time": time.strftime("%Y-%m-%d %H:%M:%S"), "wall_h": self.wall / 3600,
                       "samples": self.samples_total, "decisions_per_s": len(batch["act"]) / t_collect,
                       # 端到端：每秒真正进训练的样本数（并行时采样与更新重叠，它才是总速度）
                       "samples_per_s": len(batch["act"]) / max(1e-9, t2 - t0),
                       "collect_s": t_collect, "collect_wait_s": collect_wait, "learn_s": t2 - t1,
                       "async": bool(executor), **st, **batch["diag"], "games": len(finished),
                       "timing_s": {k: round(v, 2) for k, v in sorted({**ctiming, **self.timing}.items())}}
                if finished:
                    rec.update(return_mean=float(np.mean([f["return"] for f in finished])),
                               floor_mean=float(np.mean([f["floor"] for f in finished])),
                               win_rate=float(np.mean([f["won"] for f in finished])),
                               act_reached=[int(np.sum([f["act"] >= k for f in finished])) for k in (1, 2)],
                               reasons={r: sum(f["reason"] == r for f in finished) for r in {f["reason"] for f in finished}},
                               errors=[error_line(f) for f in finished if "error" in f][:3],
                               **run_metrics(finished))
                if practice:
                    rec["practice"] = {k: {"fights": len(x), "win_rate": float(np.mean([f["reason"] in ("practice_win", "won") for f in x]))}
                                       for k in ("normal", "elite", "boss") if (x := [f for f in practice if f["fight"] == k])}
                    rec["practice_by_act"] = {
                        f"act{act_idx + 1}": {
                            k: {"fights": len(x), "win_rate": float(np.mean([f["reason"] in ("practice_win", "won") for f in x]))}
                            for k in ("normal", "elite", "boss")
                            if (x := [f for f in practice if f.get("fight_act") == act_idx and f["fight"] == k])
                        }
                        for act_idx in (0, 1, 2)
                        if any(f.get("fight_act") == act_idx for f in practice)
                    }
                    rec["practice_errors"] = [error_line(f) for f in practice if "error" in f][:3]
                if odd := [f for f in all_finished if f["reason"] in ("no_actions", "stall", "cap")]:
                    rec["anomalies"] = [anomaly_line(f, a.run, self.update) for f in odd[:5]]
                log.write(json.dumps(rec) + "\n"); log.flush()
                print(f"u{self.update} {rec['samples_per_s']:.0f} samples/s collect {t_collect:.0f}s "
                      f"(waited {collect_wait:.0f}s) learn {t2 - t1:.0f}s "
                      f"games {len(finished)} floor {rec.get('floor_mean', float('nan')):.1f} "
                      f"win {rec.get('win_rate', float('nan')):.3f} kl {st['kl']:.4f} ent {st['entropy']:.3f}", flush=True)
                if time.time() - last_save > a.save_minutes * 60:
                    self.save(); last_save = time.time()
                if a.hours and time.time() - session0 > a.hours * 3600:
                    break
                if a.max_updates and self.update >= a.max_updates:
                    break
        finally:
            if fut is not None:
                # 停止时后台还在采的那一批：等它采完（不超过一批的时间）再关进程，数据丢弃。
                print("waiting for the batch being collected in the background...", flush=True)
                try:
                    fut.result()
                except Exception:
                    pass
            if executor:
                executor.shutdown(wait=True)
            self.save()
            log.close()
            pool.close()
            print(f"saved {a.run} at update {self.update}")

    # ---------------------------------------------------------------- 测速与高压显存检查
    def _bench_sample(self, pool, steps, groups, should_stop, keep_obs=None, keep_allowed=None):
        """按正式训练的采样路径反复推进 8 步，直到 should_stop()；返回 (决策数, 最新局面)。"""
        two_level = self.args.credit == "two-level"
        n = 0
        while not should_stop():
            if len(groups) > 1:
                buf, _, steps, _ = self._rollout_overlap(pool, groups, steps, 8, self.args.value_hidden, two_level)
            else:
                buf, _, steps, _ = self._rollout_lockstep(pool, steps, 8, self.args.value_hidden, two_level)
            for packed, allowed in zip(buf["obs"], buf["allowed"]):
                n += len(packed)
                if keep_obs is not None:
                    keep_obs += packed; keep_allowed += [x.copy() for x in allowed]
        return n, steps

    def _bench_sample_bg(self, pool, steps, groups, done):
        ctx = torch.cuda.stream(self.actor_stream) if self.actor_stream is not None else contextlib.nullcontext()
        with ctx:
            return self._bench_sample(pool, steps, groups, done.is_set)

    def bench(self, seconds=60):
        """实测当前机器与规格下的采样速度、训练更新速度，并额外合成第三幕大局面检验后期显存是否安全。
        全程只按真实训练配置（开启排序与 micro_tokens）运行，不写任何检查点文件。"""
        a = self.args
        pool = self.make_pool(a.seed)
        print(f"net {N.count_params(self.net) / 1e6:.1f}M params on {self.dev}; {a.workers} workers x {a.games} games")
        try:
            steps = pool.reset()
            n, t0 = 0, time.time()
            batch_obs, batch_allowed = [], []
            # 与正式训练同一条采样路径（DEVLOG 77：默认两组模拟进程轮流，--no-overlap 回到锁步）
            groups = pool.halves() if a.overlap else [list(range(a.workers))]
            self.ctiming.clear()
            n, steps = self._bench_sample(pool, steps, groups, lambda: time.time() - t0 >= seconds,
                                          batch_obs, batch_allowed)
            dt = time.time() - t0
            tm = dict(self.ctiming)
            print(f"sampling: {n / dt:.0f} decisions/s ({n} in {dt:.0f}s; overlap={'on' if len(groups) > 1 else 'off'}, "
                  f"collate={a.collate}); main-thread seconds: wait for simulator {tm.get('collect_simulator', 0):.1f}, "
                  f"prepare batches {tm.get('collect_prepare', 0):.1f}, network {tm.get('collect_network', 0):.1f}")
            m = min(len(batch_obs), a.minibatch)
            rng = np.random.default_rng(0)
            fake = {"obs": batch_obs[:m], "allowed": batch_allowed[:m],
                    "act": np.zeros(m, np.int64), "logp": np.full(m, -1.0, np.float32),
                    "adv": rng.standard_normal(m).astype(np.float32),
                    "ret": rng.normal(-0.1, 0.03, m).astype(np.float32),
                    "val": np.zeros(m, np.float32),
                    "combat": np.array([bool(x["in_combat"]) for x in batch_obs[:m]])}
            if a.value_hidden:
                fake["hidden"] = np.zeros((m, HIDDEN_CARDS), np.int32)
            for row in fake["allowed"]:
                row[0] = True
            saved = (a.epochs, a.target_kl, a.micro)
            a.epochs, a.target_kl = 1, float("inf")
            lengths = entity_lengths(fake["obs"])
            print(f"entities per row: run context mean {lengths[:, 0].mean():.0f} max {lengths[:, 0].max()}, "
                  f"combat mean {lengths[:, 1].mean():.0f} max {lengths[:, 1].max()}, "
                  f"candidates mean {lengths[:, 2].mean():.1f} max {lengths[:, 2].max()}")
            sweep = [int(x) for x in a.bench_micro.split(",") if x] or [a.micro]
            w_n = min(m, 512)
            warm = {k: (v[:w_n] if isinstance(v, (list, np.ndarray)) else v) for k, v in fake.items()}
            self.learn(warm)
            dt2 = 1.0
            for micro in sweep:
                a.micro = micro
                if self.dev.type == "cuda":
                    torch.cuda.empty_cache()
                self.timing.clear()
                t1 = time.time(); st = self.learn(fake); dt2 = time.time() - t1
                mem = st.get("gpu_memory_gib", {})
                lt = dict(self.timing)
                print(f"  learn seconds: prepare batches {lt.get('learn_prepare', 0):.1f}, network {lt.get('learn_network', 0):.1f}, "
                      f"optimizer {lt.get('learn_optimizer', 0):.1f}")
                print(f"update micro {micro} (tokens_cap={a.micro_tokens}): {m / dt2:.0f} samples/s per epoch "
                      f"({m} in {dt2:.1f}s; padded/real {st['learn_tokens']['padded_over_real']:.2f}; "
                      f"peak alloc {mem.get('peak_allocated', float('nan')):.2f} GiB, "
                      f"peak reserved {mem.get('peak_reserved', float('nan')):.2f} / {mem.get('total', float('nan')):.1f} GiB)")
            # 合成第三幕大牌组/多候选高压测试（192 局外 + 64 战斗实体 + 64 候选动作），提前暴露后期 OOM 风险
            stress_n = min(m, max(256, a.micro * 2))
            stress_obs = [_make_late_game_stress_obs(fake["obs"][i % len(fake["obs"])]) for i in range(stress_n)]
            stress_batch = {
                "obs": stress_obs,
                "allowed": [np.ones(64, bool) for _ in range(stress_n)],
                "act": np.zeros(stress_n, np.int64),
                "logp": np.full(stress_n, -1.0, np.float32),
                "adv": rng.standard_normal(stress_n).astype(np.float32),
                "ret": rng.normal(-0.1, 0.03, stress_n).astype(np.float32),
                "val": np.zeros(stress_n, np.float32),
                "combat": np.ones(stress_n, bool),
            }
            if a.value_hidden:
                stress_batch["hidden"] = np.zeros((stress_n, HIDDEN_CARDS), np.int32)
            if self.dev.type == "cuda":
                torch.cuda.empty_cache()
            st_stress = self.learn(stress_batch)
            smem = st_stress.get("gpu_memory_gib", {})
            print(f"late-game stress (M=192, K=64, C=64): "
                  f"peak alloc {smem.get('peak_allocated', float('nan')):.2f} GiB, "
                  f"peak reserved {smem.get('peak_reserved', float('nan')):.2f} / {smem.get('total', float('nan')):.1f} GiB")
            a.micro = saved[2]
            per_update = a.samples / (n / dt) + a.epochs * a.samples / (m / dt2)
            print(f"serial estimate per update of {a.samples} samples x {a.epochs} epochs: {per_update:.0f} s "
                  f"({3600 * a.samples / per_update / 1e6:.2f}M samples/hour)")
            if a.async_collect:
                # 实测并行（DEVLOG 77）：后台线程采样的同时，主线程做一遍网络更新，两边都按"同时在跑"的速度计。
                self._setup_actor()
                done = threading.Event()
                ex = ThreadPoolExecutor(max_workers=1)
                fut = ex.submit(lambda: self._bench_sample_bg(pool, steps, groups, done))
                try:
                    if self.dev.type == "cuda":
                        torch.cuda.empty_cache()
                    t1 = time.time(); self.learn(fake); dt3 = time.time() - t1
                finally:
                    done.set()
                    n3, steps = fut.result()
                    dt_c = time.time() - t1          # 采样线程把手上那 8 步走完才停，按它实际跑的时长算
                    ex.shutdown(wait=True)
                    self.actor = self.actor_vnorm = self.actor_stream = None
                rate_c, rate_l = n3 / dt_c, m / dt3
                t_c, t_l = a.samples / rate_c, a.epochs * a.samples / rate_l
                per_async = max(t_c, t_l)
                print(f"parallel (sampling while updating): sampling {rate_c:.0f} decisions/s, update {rate_l:.0f} samples/s "
                      f"per epoch -> per update: collect {t_c:.0f} s, learn {t_l:.0f} s, about {per_async:.0f} s "
                      f"({3600 * a.samples / per_async / 1e6:.2f}M samples/hour, {per_update / per_async:.2f}x the serial estimate; "
                      f"bottleneck: {'simulator/sampling' if t_c > t_l else 'GPU update'})")
            a.epochs, a.target_kl = saved[0], saved[1]
        finally:
            pool.close()


def main(argv=None):
    args = parse(argv)
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    t = Trainer(args)
    if args.bench:
        t.bench()
    else:
        t.run()


if __name__ == "__main__":
    main()
