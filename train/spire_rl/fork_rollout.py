"""分叉采样（DEVLOG 85，方案见 docs/plan.md 第 8 节）：与 rollout.py 并列。

整局照常推进，产生 PPO 样本（rollout.Game 的全部逻辑不变）；另外在整局里挑"分叉点"，每轮采样
结束后从这些局面各复制多份，逐个试遍允许的动作，看各自能不能撑到本段终点，结果只用来训练分叉点
那一个动作（grpo.py）。正式评估不用这个文件（evaluate.py 仍用 rollout.Pool），即评估时关闭分叉。

分段与终点（``stage_of``）：
  0 第一幕       -> 进入第二幕后的首个局面
  1 第二幕       -> 进入第三幕后的首个局面
  2 第三幕前段   -> 击败第三幕第一个 Boss 后的首个局面（A10 双 Boss）
  3 第三幕后段   -> 模拟器确认整局通关
分支的得分 C（DEVLOG 90）：从分叉点（含首步）起按整局同一套奖励（rewards.py）累计，死亡 / 判负 / 通关
时就是这个累计值；到达终点时训练端再加上终点局面的价值估计 V，即 C 是"选这个动作后的期望回报"。
另记是否到达终点 ``reached``（DEVLOG 85 原来的 C：到终点 1、死 0，只用于日志）。Y = 终点局面的通关概率
（outcome 头，DEVLOG 88；死亡 0、通关 1，由训练端算）。

分叉点（``ForkGame``）：整局（非练习战）里屏幕是选牌、事件、先古、地图或篝火（DEVLOG 88），且允许的动作有 2 至 4 个的
决策；第 3 段另外允许最终 Boss 战第一个这样的决策（方案："两场 Boss 间没有局外选择时"）。每个进程
每段一个蓄水池，本轮结束时按段均匀挑 ``n_roots`` 个（后面的段不至于因为局面少而永远抽不到）。

复制（``Root``）：模拟器快照（含全部随机数状态）、驱动层（防循环 / 判负计数）做决策之前的状态、精英与
Boss 胜场、已过幕数、本场战斗进场血量（DEVLOG 90 打分用）、本段、幕。分支恢复后重新观察，网络输入哈希与允许动作必须与原局面逐位相同，否则这个分支
记为缺失（不是死亡）。同一快照的各分支只有策略采样不同：模拟器随机数从同一状态继续。

分支（``Branch``）：首步强制执行指定动作，之后由训练端用本轮固定的采样网络出动作，强制步自动执行；
每步按整局同一套奖励打分（与 rollout.Game 一致）；不调用 _new_game，不写练习战题库，不进整局统计。超时（``max_decisions``）、模拟器异常、无合法动作
记为缺失；驱动层判负（stall / cap）与正式对局一样按死亡记。
"""
from __future__ import annotations

import copy
import dataclasses
import os
import random
import signal
import traceback
import zlib
from collections import deque
from dataclasses import dataclass

import numpy as np

from .rollout import Game, PracticePool, Pool, pack, stage_of

# DEVLOG 88：加上篝火（rest：休息 / 锻造 / 遗物给的其他选项），比较这一幕里睡觉和敲牌的价值。
FORK_SCREENS = ("card_reward", "event", "neow", "map", "rest")
STAGE_NAMES = ("act1", "act2", "act3_first_boss", "act3_final_boss")
STAGE_WEIGHTS = (1.0, 1.5, 2.0, 2.5)        # 方案表里的 w
MIN_ALLOWED, MAX_ALLOWED = 2, 4
RESERVOIR = 8                               # 每段蓄水池容量（每进程、每轮）


def action_label(action) -> str:
    """候选的简短名字：动作种类，第一个参数是字符串时带上它（rest:HEAL、rest:SMITH、event_option:...）。"""
    key = action.key
    first = key.args[0] if key.args else None
    return f"{key.kind}:{first}" if isinstance(first, str) else key.kind


def driver_state(driver) -> dict:
    """驱动层可复制的状态（只取数据字段，不带 ForkGame 挂上去的钩子）。"""
    return copy.deepcopy({f.name: getattr(driver, f.name) for f in dataclasses.fields(driver)})


@dataclass
class Root:
    snapshot: bytes             # zlib 压缩的模拟器快照（决策时刻）
    driver: dict                # 驱动层在这次决策之前的状态
    elites: int
    bosses: int
    stage: int
    act: int
    obs: dict                   # 打包的网络输入（训练端在根局面上算新旧概率）
    allowed: np.ndarray         # [C] bool
    digest: bytes               # 网络输入哈希：恢复后核对用
    screen: str = ""            # DEVLOG 88：分叉点所在界面（日志按界面统计）
    labels: tuple = ()          # DEVLOG 88：每个候选的简短名字（如 rest:HEAL / rest:SMITH），只用于日志
    acts: int = 0               # DEVLOG 90：已打赢的第一、二幕 Boss 数（分支打分的 act 项）
    fight_hp: int = 0           # DEVLOG 90：分叉点在战斗中时，这场战斗的进场血量（combat_hp 项）


class RootSampler:
    """每段一个蓄水池（Algorithm R），本轮结束时按段均匀取出。"""

    def __init__(self, seed: int, capacity: int = RESERVOIR):
        self.rng = random.Random(seed)
        self.capacity = capacity
        self.clear()

    def clear(self):
        self.res = [[] for _ in STAGE_NAMES]
        self.seen = [0] * len(STAGE_NAMES)

    def offer(self, stage: int, make) -> None:
        """``make()`` 只在入选时调用（快照有成本）。"""
        self.seen[stage] += 1
        res = self.res[stage]
        if len(res) < self.capacity:
            res.append(make())
        else:
            j = self.rng.randrange(self.seen[stage])
            if j < self.capacity:
                res[j] = make()

    def take(self, n: int) -> list[Root]:
        out = []
        for _ in range(n):
            stages = [s for s, r in enumerate(self.res) if r]
            if not stages:
                break
            r = self.res[self.rng.choice(stages)]
            out.append(r.pop(self.rng.randrange(len(r))))
        self.clear()
        return out


class ForkGame(Game):
    """rollout.Game 加上"记录分叉点"：在驱动层做决策前后各看一眼，其余行为完全不变。"""

    def __init__(self, *args, sampler: RootSampler | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.sampler = sampler
        self._final_boss_fight = None       # 第 3 段兜底：最终 Boss 战里已经取过分叉点的那场
        if sampler is not None:
            inner = self.driver.decide

            def decide(state):
                pre = self._pre_root(state)
                d = inner(state)
                if pre is not None and d.verdict is None and d.forced is None \
                        and MIN_ALLOWED <= int(d.allowed.sum()) <= MAX_ALLOWED:
                    self._offer(state, d, pre)
                return d
            self.driver.decide = decide     # 实例属性：driver.reset() 后仍在；Branch 用干净的 Driver

    def _pre_root(self, state):
        """可能成为分叉点时，先存下驱动层决策前的状态（决策会改动它的计数）。"""
        if self.mode != "full" or len(state.actions) < MIN_ALLOWED:
            return None
        f = state.facts
        if f["screen"] in FORK_SCREENS:
            return driver_state(self.driver)
        if f["combat"] is not None and stage_of(int(self.rc.act), self.bosses) == 3 and self.rc.combat_is_boss:
            key = (f["run"]["floor"], f["run"]["combatsFought"])
            if self._final_boss_fight != key:
                return driver_state(self.driver)
        return None

    def _offer(self, state, d, pre):
        from .driver import decision_hash
        rc = self.rc
        stage = stage_of(int(rc.act), self.bosses)
        if state.facts["combat"] is not None:
            self._final_boss_fight = (state.facts["run"]["floor"], state.facts["run"]["combatsFought"])
        elites, bosses, act, acts, fight_hp = self.elites, self.bosses, int(rc.act), self.acts, self.fight_hp
        screen = "boss_fight" if state.facts["combat"] is not None else state.facts["screen"]
        self.sampler.offer(stage, lambda: Root(zlib.compress(rc.snapshot(), 1), pre, elites, bosses, stage, act,
                                               pack(d.obs), d.allowed.copy(), decision_hash(d.obs),
                                               screen, tuple(action_label(x) for x in state.actions),
                                               acts, fight_hp))


class Branch:
    """从一个分叉点出发的一条续玩：首步强制执行 ``action``，之后每个需要网络的局面交给训练端。"""

    def __init__(self, root: Root, root_id: int, action: int, max_decisions: int, reward_weights=None):
        from .rewards import Reward
        self.root, self.root_id, self.action = root, root_id, action
        self.max_decisions = max_decisions
        self.decisions = 0
        self.rc = self.driver = self._state = None
        self.elites, self.bosses, self.acts, self.fight_hp = root.elites, root.bosses, root.acts, root.fight_hp
        self.reward = Reward(reward_weights)
        self.prog = None
        self.ret = 0.0

    # ---- 结果
    def _result(self, status, reason, reached=None, boot=None):
        """C：本分支累计奖励（到终点时训练端再加 V(boot)）；缺失的分支 C 为 None。"""
        return {"root": self.root_id, "action": self.action, "stage": self.root.stage, "status": status,
                "reason": reason, "C": self.ret if status == "ok" else None, "reached": reached, "boot": boot,
                "won": bool(self.rc is not None and self.rc.won), "decisions": self.decisions}

    def _score(self, new):
        r, _ = self.reward(self.prog, new)
        self.prog = new
        self.ret += r

    def start(self):
        """恢复快照、核对、执行首步；返回 ("decide", obs, allowed) 或 ("done", result)。"""
        from .sim import sim
        from . import public_obs as p
        from .driver import Driver, decision_hash
        try:
            rc = sim.RunContext()
            if not rc.restore(zlib.decompress(self.root.snapshot)):
                return "done", self._result("missing", "restore_failed")
            self.rc = rc
            self.prog = self._progress()
            self.driver = Driver(**copy.deepcopy(self.root.driver))
            state = p.from_simulator(rc)
            d = self.driver.decide(state)
            if decision_hash(d.obs) != self.root.digest or not np.array_equal(d.allowed, self.root.allowed):
                return "done", self._result("missing", "restore_mismatch")
            if not d.allowed[self.action]:
                return "done", self._result("missing", "action_not_allowed")
            self._advance(state, self.action)
        except Exception as exc:
            return "done", self._result("missing", "error: " + _short(exc))
        return self._next()

    def act(self, index: int):
        try:
            self._advance(self._state, index)
        except Exception as exc:
            return "done", self._result("missing", "error: " + _short(exc))
        return self._next()

    def _progress(self):
        from . import rewards
        return rewards.progress(self.rc, self.elites, self.bosses, self.acts, self.fight_hp)

    def _advance(self, state, index):
        """执行一个候选、记 Boss / 精英 / 过幕并按整局奖励打分（与 rollout.Game._advance 一致，不写题库）。"""
        from .sim import sim
        from . import public_obs as p
        rc = self.rc
        in_combat = rc.screen == sim.RunScreen.COMBAT
        elite, boss = in_combat and rc.combat_is_elite, in_combat and rc.combat_is_boss
        act0 = int(rc.act)
        self.driver.chose(index)
        handle = p.candidate_handle(state, index)
        ok = rc.step_combat(*handle) if state.facts["combat"] is not None else rc.step(*handle)
        if not ok:
            raise RuntimeError(f"simulator rejected candidate {state.actions[index].key}")
        if not in_combat and rc.screen == sim.RunScreen.COMBAT:
            self.fight_hp = int(rc.hp)
        if in_combat and rc.screen != sim.RunScreen.COMBAT and rc.hp > 0:
            self.elites += bool(elite)
            self.bosses += bool(boss)
            self.acts += bool(boss and act0 < 2)
        self._score(self._progress())

    def _boundary(self) -> bool:
        st = self.root.stage
        if st in (0, 1):
            return int(self.rc.act) > self.root.act
        if st == 2:
            return self.bosses >= 3
        return False                        # 第 3 段只以通关为终点

    def _next(self):
        from . import public_obs as p
        try:
            while True:
                rc = self.rc
                if rc.is_terminal:
                    if rc.won:              # 只可能在第 3 段（前面各段先到终点）
                        return "done", self._result("ok", "won", reached=1)
                    return "done", self._result("ok", "died", reached=0)
                state = p.from_simulator(rc)
                if self._boundary():        # 终点局面：训练端在这里取 V（加进 C）和通关概率（Y）
                    return "done", self._result("ok", "boundary", reached=1, boot=pack(p.encode(state)))
                if not state.actions:
                    return "done", self._result("missing", "no_actions")
                if self.decisions >= self.max_decisions:
                    return "done", self._result("missing", "timeout")
                d = self.driver.decide(state)
                if d.verdict:               # stall / cap：与正式对局一样按死亡（剩下的血量势函数归 0）
                    self._score(dataclasses.replace(self.prog, over=True, won=False))
                    return "done", self._result("ok", d.verdict, reached=0)
                if d.forced is not None:
                    self._advance(state, d.forced)
                    continue
                self.decisions += 1
                self._state = state
                return "decide", pack(d.obs), d.allowed
        except Exception as exc:
            return "done", self._result("missing", "error: " + _short(exc))


def _short(exc) -> str:
    return "".join(traceback.format_exception_only(type(exc), exc)).strip()[:300]


class ForkPhase:
    """一个进程里的一轮分叉：``slots`` 个并行位置轮流从任务队列取分支，直到队列空、全部分支结束。"""

    def __init__(self, roots: list[Root], m: int, slots: int, max_decisions: int, reward_weights=None):
        self.roots = roots
        self.reward_weights = reward_weights
        self.jobs = deque((rid, int(a), k) for rid, r in enumerate(roots)
                          for a in np.flatnonzero(r.allowed) for k in range(m))
        self.slots: list[Branch | None] = [None] * slots
        self.max_decisions = max_decisions
        self.results = []

    def root_info(self) -> list[dict]:
        return [{"root": rid, "stage": r.stage, "obs": r.obs, "allowed": r.allowed, "screen": r.screen,
                 "labels": r.labels} for rid, r in enumerate(self.roots)]

    def _fill(self, i):
        """位置 i 空着时一直取任务，直到拿到一个需要网络决策的分支或队列空。"""
        while self.slots[i] is None and self.jobs:
            rid, a, _ = self.jobs.popleft()
            b = Branch(self.roots[rid], rid, a, self.max_decisions, self.reward_weights)
            out = b.start()
            if out[0] == "done":
                self.results.append(out[1])
            else:
                self.slots[i] = b
                self._pending[i] = (out[1], out[2])

    def begin(self):
        self._pending = [None] * len(self.slots)
        for i in range(len(self.slots)):
            self._fill(i)
        return self._report()

    def act(self, actions):
        self._pending = [None] * len(self.slots)
        for i, a in enumerate(actions):
            b = self.slots[i]
            if b is None or a < 0:
                continue
            out = b.act(int(a))
            if out[0] == "done":
                self.results.append(out[1])
                self.slots[i] = None
                self._fill(i)
            else:
                self._pending[i] = (out[1], out[2])
        return self._report()

    def _report(self):
        results, self.results = self.results, []
        done = all(b is None for b in self.slots) and not self.jobs
        return self._pending, results, done


def fork_worker_main(conn, seeds, ascension, reward_weights, practice=0.0, hidden=False, fixed_seeds=None):
    """rollout.worker_main 加上分叉消息：fork_begin（本轮挑分叉点、开始分支）/ fork_act（分支走一步）。
    分叉期间整局对局原地暂停，之后的 act 从原处继续。"""
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    queue = deque(fixed_seeds) if fixed_seeds is not None else None
    pool = PracticePool(seeds[0]) if practice > 0 else None
    sampler = RootSampler(seeds[0] ^ 0x5F0C)
    slots = round(practice * len(seeds))
    games = [ForkGame(s, ascension, reward_weights, pool, i < slots, hidden, queue, sampler=sampler)
             for i, s in enumerate(seeds)]
    phase = None
    while True:
        msg = conn.recv()
        if msg[0] == "reset":
            conn.send([g.next_decision() for g in games])
        elif msg[0] == "act":
            conn.send([g.act(int(i)) for g, i in zip(games, msg[1])])
        elif msg[0] == "fork_begin":
            n_roots, m, n_slots, max_decisions = msg[1:]
            seen = list(sampler.seen)        # 本轮各段见过的合格分叉点数（take 会清空）
            phase = ForkPhase(sampler.take(n_roots), m, n_slots, max_decisions, reward_weights)
            conn.send((phase.root_info(), seen) + phase.begin())
        elif msg[0] == "fork_act":
            conn.send(phase.act(msg[1]))
        elif msg[0] == "close":
            conn.close()
            return


class ForkPool(Pool):
    """rollout.Pool 的进程换成 fork_worker_main，多两个分叉消息。整局的 reset / act / halves 与原来完全相同。"""

    def __init__(self, workers: int, games: int, seed: int, ascension: int = 10, reward_weights=None,
                 practice: float = 0.0, hidden: bool = False, fixed_seeds=None):
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        self.conns, self.procs = [], []
        rng = random.Random(seed)
        for w in range(workers):
            a, b = ctx.Pipe()
            fixed = None if fixed_seeds is None else list(fixed_seeds[w::workers])
            proc = ctx.Process(target=fork_worker_main, args=(b, [rng.randrange(1 << 62) for _ in range(games)],
                                                              ascension, reward_weights, practice, hidden, fixed), daemon=True)
            proc.start()
            self.conns.append(a); self.procs.append(proc)
        self.games = games

    def fork_begin(self, n_roots: int, m: int, slots: int, max_decisions: int):
        """每个进程返回 (分叉点信息, 各段见过的分叉点数, 各位置待决策局面, 已结束分支, 是否全部结束)。"""
        for c in self.conns:
            c.send(("fork_begin", n_roots, m, slots, max_decisions))
        return [c.recv() for c in self.conns]

    def fork_act(self, actions_per_worker: dict[int, list[int]]):
        """只给还有分支在跑的进程发；返回 {进程: (待决策局面, 已结束分支, 是否全部结束)}。"""
        for w, acts in actions_per_worker.items():
            self.conns[w].send(("fork_act", acts))
        return {w: self.conns[w].recv() for w in actions_per_worker}
