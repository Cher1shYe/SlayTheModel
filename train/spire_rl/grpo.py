"""整局 PPO + 分叉 GRPO 联合训练（DEVLOG 85，方案见 docs/plan.md 第 8 节）：与 ppo.py 并列。

    python -m spire_rl.grpo --run runs/5090-grpo1 --size medium --machine 5090 --hours 11.5
    python -m spire_rl.grpo --run runs/5090-grpo1 ... --fork-alpha 0.1   # 手动改 α（续训时生效并记录）
    python -m spire_rl.grpo --run runs/5090-ppo1 ... --no-fork           # 同样奖励与设置的纯 PPO 对照

整局 PPO 负责学通关，分叉 GRPO 负责比较同一局面的不同选项，两者共用一个网络：
1. 整局：ppo.Trainer 的采样、两层 GAE、PPO 损失全部不变。默认 ``--gamma-floor 1``，V 是不打折的期望回报。
   奖励见 rewards.py：DEVLOG 85 只有通关 1；DEVLOG 87 加过幕、每层、遗物与战斗掉血；DEVLOG 90 起只奖结果
   （过幕、通关、每层）加血量势函数，遗物和战斗掉血为 0。
2. 分叉（fork_rollout.py）：每轮整局采样结束后，用同一份采样网络把本轮挑出的分叉点各复制
   M × 允许动作数 份，首步各执行一个动作，续玩到本段终点；记得分 C 和长期评分 Y（终点局面的通关概率，
   DEVLOG 88 起取 outcome 头；死 0、通关 1）。DEVLOG 90 起 C = 分支按整局奖励的累计得分，到终点时再加终点
   局面的 V，即"选这个动作后的期望回报"（原来是撑到终点 1、死 0，模型打不到 Boss 时永远同分、没有信号）。
3. 优势：每个动作 M 次取均值得 s_C、s_Y；各自用旧策略概率 p 加权求均值 b、标准差 σ，A = (s − b) / σ，
   σ 为 0（同分）时这一路优势为 0。C 的 σ 至少取 ``--fork-min-std``（默认 0.01，一层的分），不把不到
   一层的差别放大成满幅度的更新（DEVLOG 90）。缺分支（超时、异常）的组整组不用，不按死亡算。
4. 损失：每个分叉点 L_s = −Σ_a p_a · min(r_a A_a, clip(r_a) A_a)，r_a = π_new(a) / p_a；
   L_g = (1 − α) L_C + α L_Y；总损失 = PPO 损失 + β × Σ_g w_g L_g / Σ_g w_g（每个 minibatch 分到一份分叉点，
   w 按段为 1.0 / 1.5 / 2.0 / 2.5）。
α 只能手动改：``--fork-alpha`` 显式给值就用它（包括 0）；不给就沿用检查点里的值，新训练或旧检查点为 0。
实际值写进检查点和 log.jsonl，改动时记 (更新次数, 旧值, 新值)。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter

import numpy as np
import torch

from . import net as N
from . import ppo
from .fork_rollout import STAGE_NAMES, STAGE_WEIGHTS, ForkPool


def parse(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    f = argparse.ArgumentParser(add_help=False)
    f.add_argument("--fork-alpha", type=float, default=None,
                   help="分叉损失里长期评分 Y 的权重 α ∈ [0, 1]；省略 = 沿用检查点（新训练为 0），显式给 0 也算改")
    f.add_argument("--fork-beta", type=float, default=0.25, help="分叉损失的总强度 β")
    f.add_argument("--fork-m", type=int, default=4, help="每个允许动作试几次（M）")
    f.add_argument("--fork-roots", type=int, default=2, help="每个采样进程每轮取几个分叉点（按段均匀抽）")
    f.add_argument("--fork-slots", type=int, default=16, help="每个采样进程同时推进几个分支")
    f.add_argument("--fork-max-decisions", type=int, default=3000,
                   help="单个分支最多多少个网络决策，超过记为缺失（不按死亡算）")
    f.add_argument("--fork-min-std", type=float, default=0.01,
                   help="分叉得分 C 组内标准化时 σ 的下限（默认 0.01 = 一层的奖励），差别小于它时优势按比例缩小")
    f.add_argument("--no-fork", dest="fork", action="store_false", help="关闭分叉：同样奖励和设置下的纯 PPO 对照")
    fork_args, rest = f.parse_known_args(argv)
    if "-h" in rest or "--help" in rest:
        f.print_help()
    if fork_args.fork_alpha is not None and not 0.0 <= fork_args.fork_alpha <= 1.0:
        raise SystemExit(f"--fork-alpha must be in [0, 1], got {fork_args.fork_alpha}")
    if fork_args.fork_m < 1 or fork_args.fork_roots < 0 or fork_args.fork_slots < 1 or fork_args.fork_beta < 0 \
            or fork_args.fork_min_std < 0:
        raise SystemExit("--fork-m and --fork-slots must be >= 1, --fork-roots, --fork-beta and --fork-min-std >= 0")
    if not any(x == "--gamma-floor" or x.startswith("--gamma-floor=") for x in rest):
        rest += ["--gamma-floor", "1"]          # 方案：V 不打折（DEVLOG 87 起含过幕、每层、遗物与掉血）
    args = ppo.parse(rest)
    if args.credit != "two-level":
        raise SystemExit("grpo uses --credit two-level (the plan's PPO setting)")
    for k, v in vars(fork_args).items():
        setattr(args, k, v)
    return args


def _pad_rows(rows, width, dtype=np.float32):
    out = np.zeros((len(rows), width), dtype)
    for i, r in enumerate(rows):
        out[i, :len(r)] = r
    return out


def fork_advantage(scores: np.ndarray, p: np.ndarray, min_sd: float = 0.0) -> np.ndarray:
    """按旧策略概率 p 加权的组内标准化：(s − Σp s) / max(σ, min_sd)，σ = sqrt(Σp (s − b)²)；同分（σ≈0）时全 0。
    ``scores``、``p`` 只含本组的允许动作，p 已归一。``min_sd``：差别小于它时不放大到单位标准差（DEVLOG 90）。"""
    b = float((p * scores).sum())
    sd = float(np.sqrt((p * (scores - b) ** 2).sum()))
    if sd < 1e-6:
        return np.zeros_like(scores, dtype=np.float32)
    return ((scores - b) / max(sd, min_sd)).astype(np.float32)


class GRPOTrainer(ppo.Trainer):
    def __init__(self, args):
        self._ck_extra = {}
        super().__init__(args)          # 末尾 resume() 会经 load_extra 填 _ck_extra
        self._resolve_alpha()
        self._fork = None

    # ---------------------------------------------------------------- α 与检查点
    def load_extra(self, ck):
        self._ck_extra = {k: ck[k] for k in ("fork_alpha", "fork_alpha_history") if k in ck}

    def extra_state(self):
        return {"fork_alpha": self.alpha, "fork_alpha_history": self.alpha_history}

    def _resolve_alpha(self):
        a = self.args
        saved = self._ck_extra.get("fork_alpha")
        self.alpha_history = list(self._ck_extra.get("fork_alpha_history", []))
        self.alpha = float(a.fork_alpha) if a.fork_alpha is not None else (float(saved) if saved is not None else 0.0)
        if saved is None or self.alpha != float(saved):
            change = {"update": self.update, "old": saved, "new": self.alpha,
                      "time": time.strftime("%Y-%m-%d %H:%M:%S")}
            self.alpha_history.append(change)
            if not a.bench:
                with open(a.run / "log.jsonl", "a") as log:
                    log.write(json.dumps({"fork_alpha_change": change}) + "\n")
        print(f"fork alpha {self.alpha} ({'given' if a.fork_alpha is not None else 'from checkpoint' if saved is not None else 'default'})")

    def make_pool(self, seed):
        if not self.args.fork:
            return super().make_pool(seed)
        a = self.args
        return ForkPool(a.workers, a.games, seed, a.ascension, a.reward or None, a.practice, a.value_hidden)

    # ---------------------------------------------------------------- 采样：整局 + 分叉
    def collect(self, pool, steps):
        batch, finished, steps, dt = super().collect(pool, steps)
        if self.args.fork and isinstance(pool, ForkPool) and self.args.fork_roots > 0:
            t0 = time.time()
            batch["fork"], stats = self._fork_phase(pool)
            stats["seconds"] = time.time() - t0
            batch["diag"]["fork"] = stats
            dt += stats["seconds"]
        return batch, finished, steps, dt

    @torch.no_grad()
    def _probs(self, packed, allowed):
        """根局面上旧策略（本轮采样网络）对全部候选的概率，[n] 个数组。"""
        model = self.actor if self.actor is not None else self.net
        model.eval()
        pad_to = ppo.PAD_ALIGN if self.dev.type == "cuda" else 1
        out = []
        for s in range(0, len(packed), max(1, self.args.infer_batch)):
            chunk = packed[s:s + self.args.infer_batch]
            b = self._collate(chunk, pad_to, False).to(self.dev)
            allow = ppo._allowed_tensor(allowed[s:s + len(chunk)], b.cmask.shape[1]).to(self.dev)
            with torch.autocast("cuda", dtype=torch.bfloat16, enabled=self.amp):
                o = model(b, need_aux=False)
            pr = ppo._masked_logp({"logp": o["logp"].float()}, allow).exp().cpu().numpy()
            out += [pr[i, :len(allowed[s + i])] for i in range(len(chunk))]
        return out

    def _fork_phase(self, pool):
        a = self.args
        replies = pool.fork_begin(a.fork_roots, a.fork_m, a.fork_slots, a.fork_max_decisions)
        roots, results, pending, done = {}, [], {}, {}
        seen = np.zeros(len(STAGE_NAMES), np.int64)
        for w, (info, seen_w, pend, res, dn) in enumerate(replies):
            seen += np.asarray(seen_w)
            for r in info:
                roots[(w, r["root"])] = r
            pending[w], done[w] = pend, dn
            results += [(w, x) for x in res]
        decisions = 0
        while True:
            active = [(w, i, x) for w in pending if not done[w] for i, x in enumerate(pending[w]) if x is not None]
            if not active:
                if all(done.values()):
                    break
                raise RuntimeError("fork phase: a worker has queued branches but no pending decision")
            acts, _, _ = self.policy([x[2][0] for x in active], [x[2][1] for x in active])
            per_w = {}
            for (w, i, _), act in zip(active, acts):
                per_w.setdefault(w, [-1] * a.fork_slots)[i] = int(act)
            for w, (pend, res, dn) in pool.fork_act(per_w).items():
                pending[w], done[w] = pend, dn
                results += [(w, x) for x in res]
            decisions += len(active)
        # DEVLOG 88：终点局面的通关概率（本轮采样网络的 outcome 头）作为 Y，回到方案"Y = 通关概率"的本意
        # （DEVLOG 87 起 V 含过幕、层数等奖励，不再是通关概率）。DEVLOG 90：同一局面的 V 加进 C。
        boots = [(k, x["boot"]) for k, (_, x) in enumerate(results) if x["boot"] is not None]
        y, v = {}, {}
        if boots:
            _, _, vals, q = self.policy([b for _, b in boots], [np.ones(len(b["cand_type"]), bool) for _, b in boots],
                                        outcome=True)
            y = {k: float(p_win) for (k, _), p_win in zip(boots, q[:, 2])}
            v = {k: float(val) for (k, _), val in zip(boots, vals)}
        groups = {}
        missing = Counter()
        for k, (w, x) in enumerate(results):
            if x["status"] != "ok":
                missing[x["reason"].split(":")[0]] += 1
            stage = x["stage"]
            Y = y.get(k, 1.0 if x["reason"] == "won" else 0.0 if x["reached"] == 0 else None)
            C = None if x["C"] is None else x["C"] + v.get(k, 0.0)
            groups.setdefault((w, x["root"]), {}).setdefault(x["action"], []).append(
                (x["status"] == "ok", C, Y, stage, x["reached"]))
        keys = sorted(roots)
        probs = self._probs([roots[k]["obs"] for k in keys], [roots[k]["allowed"] for k in keys]) if keys else []
        fork = {"obs": [], "allowed": [], "p": [], "adv_c": [], "adv_y": [], "w": [], "stage": []}
        st = {s: {"offered": int(seen[i]), "roots": 0, "valid": 0, "C": [], "Y": [], "reach": [], "same_C": 0,
                  "same_Y": 0} for i, s in enumerate(STAGE_NAMES)}
        by_screen = {}                      # DEVLOG 88：每种界面的分叉点数、有效组数、同分组数
        rest = {}                           # 篝火：每个选项（rest:HEAL / rest:SMITH ...）的平均得分 C 与过段率
        for key, pr in zip(keys, probs):
            r = roots[key]
            stage = r["stage"]
            s = st[STAGE_NAMES[stage]]
            s["roots"] += 1
            scr = by_screen.setdefault(r.get("screen") or "?", {"roots": 0, "valid": 0, "same_C": 0})
            scr["roots"] += 1
            acts = np.flatnonzero(r["allowed"])
            g = groups.get(key, {})
            if any(len(g.get(int(act), [])) != a.fork_m or not all(ok for ok, *_ in g[int(act)]) for act in acts):
                continue                    # 有分支缺结果：整组不更新
            c = np.array([np.mean([x[1] for x in g[int(act)]]) for act in acts])
            yy = np.array([np.mean([x[2] for x in g[int(act)]]) for act in acts])
            reach = np.array([np.mean([x[4] for x in g[int(act)]]) for act in acts])
            pa = pr[acts] / max(1e-12, pr[acts].sum())
            ac, ay = fork_advantage(c, pa, a.fork_min_std), fork_advantage(yy, pa)
            s["valid"] += 1; s["C"].append(float((pa * c).sum())); s["Y"].append(float((pa * yy).sum()))
            s["reach"].append(float((pa * reach).sum()))
            s["same_C"] += int(not ac.any()); s["same_Y"] += int(not ay.any())
            scr["valid"] += 1; scr["same_C"] += int(not ac.any())
            if r.get("screen") == "rest":
                for act, ci, ri in zip(acts, c, reach):
                    rest.setdefault(r["labels"][int(act)] if r.get("labels") else str(int(act)), []).append(
                        (float(ci), float(ri)))
            full_c = np.zeros(len(r["allowed"]), np.float32); full_c[acts] = ac
            full_y = np.zeros(len(r["allowed"]), np.float32); full_y[acts] = ay
            full_p = np.zeros(len(r["allowed"]), np.float32); full_p[acts] = pa
            fork["obs"].append(r["obs"]); fork["allowed"].append(r["allowed"]); fork["p"].append(full_p)
            fork["adv_c"].append(full_c); fork["adv_y"].append(full_y)
            fork["w"].append(STAGE_WEIGHTS[stage]); fork["stage"].append(stage)
        fork["w"] = np.asarray(fork["w"], np.float32)
        for s in st.values():
            s["C"] = float(np.mean(s["C"])) if s["C"] else None
            s["Y"] = float(np.mean(s["Y"])) if s["Y"] else None
            s["reach"] = float(np.mean(s["reach"])) if s["reach"] else None
        stats = {"alpha": self.alpha, "beta": a.fork_beta, "m": a.fork_m, "stages": st, "screens": by_screen,
                 "rest": {k: {"roots": len(x), "C": float(np.mean([c for c, _ in x])),
                              "reach": float(np.mean([r for _, r in x]))} for k, x in sorted(rest.items())},
                 "branches": len(results), "branch_decisions": decisions, "missing": dict(missing),
                 "valid_groups": len(fork["w"]), "roots": len(keys)}
        return (fork if len(fork["w"]) else None), stats

    # ---------------------------------------------------------------- 更新：PPO + 分叉损失
    def learn(self, batch):
        f = batch.get("fork") if self.args.fork else None
        self._fork = f
        self._fork_perm = {}
        self._fork_acc = None
        st = super().learn(batch)
        if self._fork_acc is not None:
            loss_c, loss_y, ratio_dev, weight = self._fork_acc.cpu().tolist()
            st["fork_learn"] = {"loss_c": loss_c / max(weight, 1e-12), "loss_y": loss_y / max(weight, 1e-12),
                                "ratio_dev": ratio_dev / max(weight, 1e-12), "roots": len(f["w"])}
        self._fork = None
        return st

    def minibatch_extra(self, epoch, mb_index, n_minibatches):
        f, a = self._fork, self.args
        if f is None or a.fork_beta == 0:
            return
        n = len(f["w"])
        perm = self._fork_perm.setdefault(epoch, np.random.permutation(n))
        part = np.array_split(perm, n_minibatches)[mb_index]
        if not len(part):
            return
        total_w = float(f["w"][part].sum())
        pad_to = ppo.PAD_ALIGN if self.dev.type == "cuda" else 1
        if self._fork_acc is None:
            self._fork_acc = torch.zeros(4, dtype=torch.float64, device=self.dev)
        for idx in np.array_split(part, max(1, -(-len(part) // max(1, a.micro)))):
            b = self._collate([f["obs"][i] for i in idx], pad_to, False).to(self.dev)
            width = b.cmask.shape[1]
            allowed = ppo._allowed_tensor([f["allowed"][i] for i in idx], width).to(self.dev)
            P = torch.from_numpy(_pad_rows([f["p"][i] for i in idx], width)).to(self.dev)
            Ac = torch.from_numpy(_pad_rows([f["adv_c"][i] for i in idx], width)).to(self.dev)
            Ay = torch.from_numpy(_pad_rows([f["adv_y"][i] for i in idx], width)).to(self.dev)
            w = torch.from_numpy(f["w"][idx]).to(self.dev)
            with torch.autocast("cuda", dtype=torch.bfloat16, enabled=self.amp):
                out = self.net(b, need_aux=False)
            lp = ppo._masked_logp({"logp": out["logp"].float()}, allowed)
            live = P > 0
            ratio = torch.where(live, torch.exp(lp - torch.log(P.clamp(min=1e-12))), torch.zeros_like(P))

            def surrogate(A):
                s = torch.min(ratio * A, ratio.clamp(1 - a.clip, 1 + a.clip) * A)
                return -(P * torch.where(live, s, torch.zeros_like(s))).sum(-1)
            l_c, l_y = surrogate(Ac), surrogate(Ay)
            l_g = (1 - self.alpha) * l_c + self.alpha * l_y
            loss = a.fork_beta * (w * l_g).sum() / total_w
            loss.backward()
            with torch.no_grad():
                dev = (P * (ratio - 1).abs()).sum(-1)
                self._fork_acc += torch.stack(((w * l_c).sum(), (w * l_y).sum(), (w * dev).sum(), w.sum())).double()


def main(argv=None):
    args = parse(argv)
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    t = GRPOTrainer(args)
    if args.bench:
        t.bench()
    else:
        t.run()


if __name__ == "__main__":
    main()
