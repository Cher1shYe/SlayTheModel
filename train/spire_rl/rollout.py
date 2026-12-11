"""Simulator environments and worker processes for PPO sampling.

Each worker process owns several games. Per decision it observes the public state, lets the
driver apply its guards, auto-applies decisions with a single allowed candidate (their reward
carries into the next sample) and ships the encoded input to the trainer, which runs the
network for all games at once on the GPU.

Practice fights (docs/plan.md 6.2): full games save the state just before each combat is entered.
A practice slot restores such a state, replaces only the combat RNG streams and takes the same
entering action, so the normal combat setup re-deals the opening hand and hidden randomness. It
plays that one fight: a loss scores like a death; a win ends the episode and the trainer adds the
discounted value of the post-combat state. The policy input carries no practice marker.

Encoded inputs are ~98% zeros, so they travel and are stored sparse (``pack`` / ``unpack``).
"""
from __future__ import annotations

import base64
import os
import random
import signal
import traceback
import zlib
from collections import deque
from dataclasses import dataclass

import numpy as np

_DENSE = ("num", "global_row", "player_row", "cand_num")
_PLAIN = ("kind", "id", "edges", "cand_type", "cand_index", "cand_t1", "cand_t2")

HIDDEN_CARDS = 10       # top of the draw pile shown to the training-only value input
HIDDEN_VOCAB = 1200     # 0 = none, else 1 + 2 * card id + upgraded


def pack(o) -> dict:
    out = {k: getattr(o, k) for k in _PLAIN}
    for k in _DENSE:
        a = np.asarray(getattr(o, k), np.float32)
        flat = a.reshape(-1)
        idx = np.flatnonzero(flat).astype(np.int32)
        out[k] = (a.shape, idx, flat[idx])
    out["in_combat"], out["n_ctx"], out["schema_id"] = o.in_combat, o.n_ctx, o.schema_id
    out["cand_eff"] = getattr(o, "cand_eff", None)
    return out


def unpack(d):
    from .obs import UObs
    kw = {k: d[k] for k in _PLAIN}
    for k in _DENSE:
        shape, idx, vals = d[k]
        a = np.zeros(int(np.prod(shape)), np.float32)
        a[idx] = vals
        kw[k] = a.reshape(shape)
    o = UObs(**kw, in_combat=d["in_combat"], n_ctx=d["n_ctx"], cand_eff=d.get("cand_eff"))
    o.schema_id = d["schema_id"]
    return o


@dataclass
class Step:
    """What the trainer receives for one game after the previous action."""
    obs: dict | None        # packed input of the next decision
    allowed: np.ndarray | None
    reward: float           # reward since the previous sample (auto-applied steps included)
    done: bool              # the previous sample ended the game (obs is then the new game's)
    info: dict | None       # finished-game summary when done
    boot: dict | None = None        # practice win: packed post-combat input to bootstrap from
    hidden: np.ndarray | None = None  # training-only value input (never given to the policy)
    floor: int = 0          # floor of the decision in ``obs`` (time unit of the discount, DEVLOG 52)
    fight: int = 0          # combats entered so far in this game: tells consecutive fights apart
    acts: int = 0           # DEVLOG 88: act 1 / act 2 bosses beaten when ``obs`` was taken (outcome heads)
    stage: int = 0          # DEVLOG 88: stage of ``obs`` (stage_of), for evaluation


def stage_of(act: int, bosses: int) -> int:
    """局面所属的段（DEVLOG 85）：幕号 0/1 各一段；第三幕按是否已击败第三幕第一个 Boss（累计 Boss 胜场 >= 3）分两段。"""
    if act <= 0:
        return 0
    if act == 1:
        return 1
    return 2 if bosses < 3 else 3


class PracticePool:
    """单个采样进程的赛前快照题库：按 (第几幕, 房间槽位) 拆成 10 个独立环形桶，总容量 1,584 个压缩快照。

    内存解耦与课程设计（DEVLOG 64，选桶权重 DEVLOG 65 改为固定配比）：
    1. 容量与抽样占比解耦：实测单个 RunContext 经 zlib 压缩后仅约 10～14 KB（纯 CPU 内存、0 显存），
       每进程扩至 1,584 个快照（6 进程共 9,504 套残局仅占约 115 MB 系统内存）以保留充足的牌组构筑多样性；
       抽样“先按固定配比选桶，再在桶内按遭遇难度抽残局”，大缓冲区只增加牌组多样性，不改变各桶占比。
    2. 不截断整局：60% 整局始终打完整 A10 三幕，避免局外选牌变成“只顾第一幕”的短视构筑。
    3. 40% 练习战的选桶权重 = ``BUCKET_WEIGHT[桶] × 渐进系数 min(1, (桶内数量 + 1) / 8)``，各桶都有快照时就是表里的百分比。
       DEVLOG 64 原来用“死亡率越高权重越大”选桶，结果第 3 幕 Boss（胜率 5～7%，几乎学不动）吃掉约 39% 练习，
       而整局里第 2 幕死亡约占 46%、第 1 幕 Boss 约 31%，第 3 幕不到 10%（DEVLOG 65，u713–u813）。
       现改为固定配比：第 2 幕精英与 Boss 各 25%（主力）、第 1 幕 Boss 12%、第 3 幕合计 23%（保底，不让后期失忆），
       其余为防遗忘的小份额。桶内仍按单场难度 ``0.05 + 2.0×近期死亡率 + 1.0×近期掉血比`` 抽，
       所以同一桶里更难的遭遇（如第 2 幕的 Decimillipede）抽得更多。
    """
    BUCKET_CAPACITY = {
        (0, "normal"): 240, (0, "elite"): 160, (0, "boss"):  96,
        (1, "normal"): 240, (1, "elite"): 200, (1, "boss"):  96,
        (2, "normal"): 200, (2, "elite"): 160, (2, "boss"):  96, (2, "boss2"): 96,
    }
    CAPACITY = {"normal": 680, "elite": 520, "boss": 384}    # 各大类总容量（合计 1,584/进程，约 20 MB CPU 内存）
    # 选桶配比（合计 100，各桶都有快照时即为练习战占比 %；DEVLOG 65）
    BUCKET_WEIGHT = {
        (0, "normal"): 3.0, (0, "elite"): 6.0, (0, "boss"): 12.0,
        (1, "normal"): 6.0, (1, "elite"): 25.0, (1, "boss"): 25.0,
        (2, "normal"): 3.0, (2, "elite"): 8.0, (2, "boss"): 6.0, (2, "boss2"): 6.0,
    }
    # 以下两项只供 weight() 给出单个快照的旧版参考分数（单测在用），抽样不再使用
    TYPE_WEIGHT = {"normal": 1.0, "elite": 3.5, "boss": 5.0}
    ACT_WEIGHT = (1.0, 1.2, 1.4)
    RAMP_COUNT = 8.0
    EMA = 0.05

    def __init__(self, seed: int):
        self.rng = random.Random(seed)
        self.entries = {k: deque(maxlen=n) for k, n in self.BUCKET_CAPACITY.items()}
        self.stats = {}         # encounter -> [death rate, HP lost / max HP]

    def add(self, kind: str, encounter: int, snapshot: bytes, handle: tuple,
            act: int = 0, final_boss: bool = False):
        act_idx = min(max(int(act), 0), 2)
        slot = "boss2" if (kind == "boss" and act_idx == 2 and final_boss) else kind
        self.entries[(act_idx, slot)].append((kind, act_idx, encounter, zlib.compress(snapshot, 1), handle))

    def observe(self, encounter: int, died: bool, hp_lost: float):
        x = self.stats.setdefault(encounter, [float(died), hp_lost])
        x[0] += self.EMA * (float(died) - x[0])
        x[1] += self.EMA * (hp_lost - x[1])

    def difficulty(self, encounter: int) -> float:
        death, lost = self.stats.get(encounter, (0.5, 0.5))
        return 0.05 + 2.0 * death + lost

    def weight(self, entry) -> float:
        """旧版（DEVLOG 64）单个快照的参考分数；sample() 不用它。"""
        kind, act_idx, encounter = entry[0], entry[1], entry[2]
        return self.TYPE_WEIGHT[kind] * self.ACT_WEIGHT[act_idx] * self.difficulty(encounter)

    def sample(self):
        nonempty = [(key, q) for key, q in self.entries.items() if q]
        if not nonempty:
            return None
        bucket_weights = []
        item_diffs = []
        for key, q in nonempty:
            ramp = min(1.0, (len(q) + 1) / self.RAMP_COUNT)
            bucket_weights.append(self.BUCKET_WEIGHT[key] * ramp)
            item_diffs.append([self.difficulty(e[2]) for e in q])
        idx = self.rng.choices(range(len(nonempty)), bucket_weights)[0]
        _, chosen_q = nonempty[idx]
        return self.rng.choices(list(chosen_q), item_diffs[idx])[0]


class Game:
    def __init__(self, seed: int, ascension: int, reward_weights=None, pool: PracticePool | None = None,
                 practice: bool = False, hidden: bool = False, seed_queue: deque | None = None):
        from .driver import Driver
        from .rewards import Reward
        self.rng = random.Random(seed)
        self.ascension = ascension
        self.driver = Driver()
        self.reward = Reward(reward_weights)
        self.pool, self.practice, self.want_hidden = pool, practice, hidden
        self.seed_queue = seed_queue    # fixed evaluation seeds; the game idles when they run out
        self.idle = False
        self.errors = 0
        self._new_game()

    def _new_game(self):
        from .sim import sim
        from . import rewards
        self.driver.reset()
        self.elites = self.bosses = self.acts = self.fight_hp = 0
        self.ret = 0.0
        self.parts = {}
        self.mode, self.fight_kind, self.fight_act, self.encounter, self._fight = "full", None, None, None, None
        self.room = None                # kind of the combat in progress (kept when the game is lost in it)
        self.fought = {"normal": 0, "elite": 0, "boss": 0}
        if self.practice and self._start_practice():
            self.prog = rewards.progress(self.rc, 0, 0, 0, self.fight_hp)
            return
        if self.seed_queue is not None:
            if not self.seed_queue:
                self.idle = True
                return
            self.seed = self.seed_queue.popleft()
        else:
            self.seed = self.rng.randrange(1 << 62)
        self.rc = sim.RunContext()
        self.rc.init(self.seed, self.ascension)
        self.prog = rewards.progress(self.rc, 0, 0)

    def _start_practice(self) -> bool:
        from .sim import sim
        entry = self.pool.sample() if self.pool is not None else None
        if entry is None:
            return False
        kind, act_idx, encounter, blob, handle = entry
        rc = sim.RunContext()
        try:        # a re-deal that cannot start falls back to a full game; never kill the worker
            if not rc.restore(zlib.decompress(blob)):
                return False
            rc.reseed_combat_streams(self.rng.randrange(1 << 62))
            if not rc.step(*handle) or rc.screen != sim.RunScreen.COMBAT or rc.battle.encounter_id != encounter:
                return False
        except Exception:
            return False
        self.rc, self.seed = rc, rc.seed
        self.acts = min(max(int(rc.act), 0), 2)     # acts already cleared before this fight (outcome labels)
        self.mode, self.fight_kind, self.fight_act, self.encounter = "practice", kind, act_idx, encounter
        self._fight = (encounter, int(rc.hp))
        self.fight_hp = int(rc.hp)
        self.room = kind
        self.fought[kind] += 1
        return True

    def _close_fight(self, died: bool):
        if self._fight is not None and self.pool is not None:
            encounter, hp0 = self._fight
            self.pool.observe(encounter, died, max(0, hp0 - int(self.rc.hp)) / max(1, int(self.rc.max_hp)))
        self._fight = None

    def _advance(self, state, index):
        """Apply a candidate; track elite / boss wins; return the reward of the step."""
        from .sim import sim
        from . import public_obs as p, rewards
        rc = self.rc
        in_combat = rc.screen == sim.RunScreen.COMBAT
        elite, boss = in_combat and rc.combat_is_elite, in_combat and rc.combat_is_boss
        act0 = int(rc.act)
        before = rc.snapshot() if self.pool is not None and self.mode == "full" and not in_combat else None
        self.driver.chose(index)
        handle = p.candidate_handle(state, index)
        ok = rc.step_combat(*handle) if state.facts["combat"] is not None else rc.step(*handle)
        if not ok:
            raise RuntimeError(f"simulator rejected candidate {state.actions[index].key}")
        if not in_combat and rc.screen == sim.RunScreen.COMBAT:
            self.encounter = int(rc.battle.encounter_id)
            act_idx = min(max(int(rc.act), 0), 2)
            kind = "boss" if rc.combat_is_boss else "elite" if rc.combat_is_elite else "normal"
            self.room = kind
            self.fight_act = act_idx
            self.fight_hp = int(rc.hp)
            self.fought[kind] += 1
            if self.pool is not None:
                if before is not None:
                    final_boss = (kind == "boss" and act_idx == 2 and self.bosses >= 3)
                    self.pool.add(kind, self.encounter, before, tuple(handle), act=act_idx, final_boss=final_boss)
                self._fight = (self.encounter, int(rc.hp))
        if in_combat and (rc.screen != sim.RunScreen.COMBAT or rc.is_terminal):
            self._close_fight(rc.hp <= 0)
        if in_combat and rc.screen != sim.RunScreen.COMBAT and rc.hp > 0:
            self.elites += bool(elite)
            self.bosses += bool(boss)
            self.acts += bool(boss and act0 < 2)       # act 1 / act 2 boss beaten (act 3 ends with the win)
            self.room = None
        return self._score(rewards.progress(rc, self.elites, self.bosses, self.acts, self.fight_hp))

    def _score(self, new):
        r, parts = self.reward(self.prog, new)
        self.prog = new
        self.ret += r
        for k, v in parts.items():
            self.parts[k] = self.parts.get(k, 0.0) + v
        return r

    def _finish(self, reason):
        import dataclasses
        r = 0.0
        self._close_fight(True)     # still open only when the game was lost by a guard or an error
        if reason in ("stall", "cap", "error"):        # lost: scored as a death
            x = self.prog
            r = self._score(dataclasses.replace(x, over=True, won=False))
        info = {"return": self.ret, "floor": self.prog.floor, "act": int(self.rc.act), "won": self.prog.won,
                "reason": reason, "decisions": self.driver.decisions, "elites": self.elites,
                "bosses": self.bosses, "acts": self.acts, "parts": self.parts, "mode": self.mode, "fight": self.fight_kind,
                "fight_act": self.fight_act, "encounter": self.encounter, "seed": self.seed,
                "fought": dict(self.fought),
                "death_room": None if reason in ("won", "practice_win") else (self.room or "noncombat")}
        self._new_game()
        return r, info

    def _hidden(self):
        from .sim import sim
        out = np.zeros(HIDDEN_CARDS, np.int32)
        if self.want_hidden and self.rc.screen == sim.RunScreen.COMBAT:
            top = self.rc.battle.hidden_draw_order(HIDDEN_CARDS)
            # 截断保护：防止将来扩展卡牌使编号超出 HIDDEN_VOCAB 触发 CUDA 嵌入越界崩溃
            out[:len(top)] = np.clip(np.asarray(top, np.int32) + 1, 0, HIDDEN_VOCAB - 1)
        return out

    def next_decision(self, carried: float = 0.0) -> Step:
        """推进环境直到出现需要神经网络决策的局面（自动走完只有一个可选动作的强制步）。
        跨局隔离保护：一旦当前这局在本步结束（done 首次变为 True），立刻锁定本局的结算奖励、info 与练习战自举画面 boot；
        紧接着新开的那一局在走到首个多选决策前，哪怕出现强制步掉血甚至开局死亡，也绝不覆盖或污染上一局的数据。"""
        from .sim import sim
        from . import public_obs as p
        reward = carried
        done = False
        final_reward, final_info, final_boot = 0.0, None, None

        def lock_episode(r_end: float, ep_info: dict, ep_boot=None):
            nonlocal done, final_reward, final_info, final_boot
            if not done:
                final_reward, final_info, final_boot = reward + r_end, ep_info, ep_boot
                done = True

        while True:
            if self.idle:
                return Step(None, None, final_reward if done else reward, done, final_info, final_boot)
            try:
                if self.rc.is_terminal:
                    r, info = self._finish("won" if self.rc.won else "died")
                    lock_episode(r, info)
                    continue
                state = p.from_simulator(self.rc)
                if self.mode == "practice" and self.rc.screen != sim.RunScreen.COMBAT:
                    boot = pack(p.encode(state)) if (not done and state.actions) else None
                    r, info = self._finish("practice_win")
                    lock_episode(r, info, boot)
                    continue
                if not state.actions:
                    try:        # 非终局却没有合法动作是模拟器 / 动作导出的 bug：保存现场，供 rc.restore 后重看
                        snap = base64.b64encode(zlib.compress(self.rc.snapshot(), 6)).decode("ascii")
                    except Exception as exc:
                        snap = f"snapshot failed: {exc}"[:200]
                    screen = str(self.rc.screen)
                    r, info = self._finish("no_actions")
                    info["anomaly"] = {"screen": screen, "snapshot_zlib_b64": snap}
                    lock_episode(r, info)
                    continue
                d = self.driver.decide(state)
                if d.verdict:
                    r, info = self._finish(d.verdict)
                    lock_episode(r, info)
                    continue
                if d.forced is not None:
                    r = self._advance(state, d.forced)
                    if not done:                        # 同一局内的自动强制步：奖励归入当前转移
                        reward += r
                    continue
                self._state = state
                return Step(pack(d.obs), d.allowed, final_reward if done else reward, done, final_info, final_boot,
                            self._hidden() if self.want_hidden else None,
                            int(self.rc.floor), sum(self.fought.values()), self.acts,
                            stage_of(int(self.rc.act), self.bosses))
            except Exception as exc:  # 单局异常记入日志并换新局，不中断长程训练
                self.errors += 1
                r, info = self._finish("error")
                info["error"] = "".join(traceback.format_exception_only(type(exc), exc)).strip()[:400]
                lock_episode(r, info)

    def act(self, index: int) -> Step:
        if self.idle:
            return Step(None, None, 0.0, False, None)
        try:
            r = self._advance(self._state, index)
        except Exception as exc:
            self.errors += 1
            r, info = self._finish("error")
            info["error"] = "".join(traceback.format_exception_only(type(exc), exc)).strip()[:400]
            step = self.next_decision()     # 取新局的首个观察，不混入新局开场步的 reward 或 boot
            return Step(step.obs, step.allowed, r, True, info, None, step.hidden, step.floor, step.fight,
                        step.acts, step.stage)
        return self.next_decision(r)


def worker_main(conn, seeds, ascension, reward_weights, practice=0.0, hidden=False, fixed_seeds=None):
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    signal.signal(signal.SIGINT, signal.SIG_IGN)    # Ctrl-C reaches the whole group; the trainer stops us
    queue = deque(fixed_seeds) if fixed_seeds is not None else None
    pool = PracticePool(seeds[0]) if practice > 0 else None
    slots = round(practice * len(seeds))
    games = [Game(s, ascension, reward_weights, pool, i < slots, hidden, queue) for i, s in enumerate(seeds)]
    while True:
        msg = conn.recv()
        if msg[0] == "reset":
            conn.send([g.next_decision() for g in games])
        elif msg[0] == "act":
            conn.send([g.act(int(i)) for g, i in zip(games, msg[1])])
        elif msg[0] == "close":
            conn.close()
            return


class Pool:
    """``workers`` processes x ``games`` games each, stepped in lockstep. ``practice`` is the share
    of games playing practice fights; ``fixed_seeds`` plays exactly those seeds, then idles."""

    def __init__(self, workers: int, games: int, seed: int, ascension: int = 10, reward_weights=None,
                 practice: float = 0.0, hidden: bool = False, fixed_seeds=None):
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        self.conns, self.procs = [], []
        rng = random.Random(seed)
        for w in range(workers):
            a, b = ctx.Pipe()
            fixed = None if fixed_seeds is None else list(fixed_seeds[w::workers])
            proc = ctx.Process(target=worker_main, args=(b, [rng.randrange(1 << 62) for _ in range(games)],
                                                         ascension, reward_weights, practice, hidden, fixed), daemon=True)
            proc.start()
            self.conns.append(a); self.procs.append(proc)
        self.games = games

    def reset(self) -> list[Step]:
        for c in self.conns:
            c.send(("reset",))
        return [s for c in self.conns for s in c.recv()]

    def act(self, actions) -> list[Step]:
        for w, c in enumerate(self.conns):
            c.send(("act", actions[w * self.games:(w + 1) * self.games]))
        return [s for c in self.conns for s in c.recv()]

    # Overlapped sampling (DEVLOG 77): the trainer steps two halves of the workers in turn, so
    # the GPU scores one half while the other half simulates.
    def halves(self) -> list[list[int]]:
        """Worker index lists of the two groups (one group if there is a single worker)."""
        n = len(self.conns)
        return [list(range(n))] if n < 2 else [list(range(n // 2)), list(range(n // 2, n))]

    def send(self, workers, actions) -> None:
        """Send ``actions`` (``len(workers) * games``, in worker order) without waiting."""
        for j, w in enumerate(workers):
            self.conns[w].send(("act", actions[j * self.games:(j + 1) * self.games]))

    def recv(self, workers) -> list[Step]:
        return [s for w in workers for s in self.conns[w].recv()]

    def close(self):
        for c in self.conns:
            try:
                c.send(("close",))
            except (BrokenPipeError, OSError):
                pass
        for proc in self.procs:
            proc.join(timeout=5)
