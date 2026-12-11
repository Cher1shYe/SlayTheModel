"""Pluggable dense reward terms (docs/plan.md 6.2; Zero-Search values, all parameters).

Each term is one function of the run progress before and after a step plus a weight; add a
term by appending to ``TERMS`` or passing ``weights``. Progress comes from public run facts.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Progress:
    floor: int
    hp: int
    max_hp: int
    elites: int          # elite combats won
    bosses: int          # boss combats won
    over: bool
    won: bool
    in_combat: bool = False   # DEVLOG 86: the step starts inside a fight (screen COMBAT)
    fight_hp: int = 0         # DEVLOG 87: HP when the current fight began (0 outside fights)
    acts: int = 0             # DEVLOG 87: act 1 / act 2 bosses beaten (act 3 is cleared by winning the run)
    relics: int = 0           # DEVLOG 87: relics held
    upgrades: int = 0         # DEVLOG 87: upgraded cards in the deck (permanent upgrades only)


# DEVLOG 85（用户 2026-12-10，docs/plan.md 第 8 节）：整局奖励只剩通关 1，其余各项显式为 0，
# 配合 --credit two-level --gamma-floor 1，价值头 V 估计"当前策略从这里通关的概率"。练习战输了记 0、
# 赢了用战后局面的 V 收尾；stall / cap / 异常按死亡记 0。旧的 Zero-Search 数值仍可用 --reward 覆盖：
# '{"floor": 0.01, "elite": 0.02, "boss": 0.1, "win": 1.6, "death": -0.1, "hp": 0.1}'（DEVLOG 53 及以前）。
# DEVLOG 87（用户 2026-12-10）：以过幕为目标的整局奖励（DEVLOG 90 起 relic、combat_hp 改为 0、hp 改为 0.05，见下）。
# - act：打赢第一幕、第二幕 Boss 各 +1；第三幕打完两个 Boss 即通关，由 win +1 给。
# - floor：每上一层 +0.01（第一幕爬完约 0.17，远小于过幕的 1）。
# - combat_hp：战斗中每掉一点血扣 0.03 × 掉的血 / 进这场战斗时的血量；只算掉血，战斗中回血不抵扣；
#   战斗中死亡或被驱动层判负（stall / cap / 异常）时剩下的血全部算掉，即一场战斗最多扣 0.03。
#   血多时同样的掉血扣得少，所以休息、加血量上限是赚的；战斗外的血量变化本身不计分。
# - relic：每多一件遗物 +0.02（只算增加）。
# - upgrade：永久升级，项保留但权重为 0（用户担心模型拿升级奖励换掉休息，交给 V 和分叉去学）。
# elite / boss / death / hp 为 0，都可用 --reward 打开。DEVLOG 85 的只有通关 1、DEVLOG 86 的
# floor 0.01 + combat_hp −0.1（按最大血量）已弃用。
# DEVLOG 90（用户 2026-12-11）：只奖"结果"，不奖"手段"。
# - 保留 act +1、win +1、floor +0.01：过幕、通关、多走一层都是结果，怎么做到的不管。
# - relic 0：数遗物会让"多拿遗物"本身成了目标（大扭蛋两件遗物白算多分，金币 / 卡牌 / 药水选项没法比），
#   `runs/5090-grpo2` 后期约一半的局开局拿两件遗物后第一场就死，得分反而比随机打法多赢几场还高。
# - combat_hp 0：每场掉血按进场血量算、死了才封顶，活得越久扣得越多；新手多赢一场只多 +0.0007 分，
#   `runs/5090-grpo2` 15 次更新就塌成第一场必死（本机 600 局对照）。
# - hp 0.05：血量势函数 0.05 × 血量 / 最大血量，任何时候的变化都算（战斗内外、休息回血），终局记 0。
#   整局总和对所有局都是同一个常数（−0.05 × 开局血量比例），只让掉血的信号来得早，不改变哪个选择更好；
#   "扣 10 血还是塞诅咒"两个选项最后只按走得多远比。本机 600 局：多赢一场 +0.012 至 +0.027 分。
# 遗物、金币、卡牌、升级、休息的价值都交给价值头和分叉（分叉按同一套奖励打分，DEVLOG 90）去学。
DEFAULT_WEIGHTS = {"floor": 0.01, "elite": 0.0, "boss": 0.0, "win": 1.0, "death": 0.0, "hp": 0.05,
                   "combat_hp": 0.0, "act": 1.0, "relic": 0.0, "upgrade": 0.0}


def _potential(x: Progress) -> float:
    return 0.0 if x.over else x.hp / max(1, x.max_hp)


def _combat_hp_lost(a: Progress, b: Progress) -> float:
    """HP lost in one step of a fight, as a fraction of the HP the fight began with. Only losses count (a heal
    in the fight does not pay back); a fight lost to death or to a driver verdict loses all remaining HP, so
    a lost fight costs the full weight."""
    if not a.in_combat or a.over:
        return 0.0
    after = 0 if (b.over and not b.won) else b.hp
    return max(0, a.hp - after) / max(1, a.fight_hp or a.hp)


TERMS = {
    "floor": lambda a, b: max(0, b.floor - a.floor),
    "elite": lambda a, b: max(0, b.elites - a.elites),
    "boss": lambda a, b: max(0, b.bosses - a.bosses),
    "win": lambda a, b: float(b.won and not a.won),
    "death": lambda a, b: float(b.over and not b.won and not a.over),
    "hp": lambda a, b: _potential(b) - _potential(a),   # potential-based; terminal potential 0
    "combat_hp": _combat_hp_lost,
    "act": lambda a, b: max(0, b.acts - a.acts),
    "relic": lambda a, b: max(0, b.relics - a.relics),
    "upgrade": lambda a, b: max(0, b.upgrades - a.upgrades),
}


class Reward:
    def __init__(self, weights: dict | None = None):
        self.weights = dict(DEFAULT_WEIGHTS, **(weights or {}))
        unknown = set(self.weights) - set(TERMS)
        if unknown:
            raise ValueError(f"no reward term for {sorted(unknown)}")

    def __call__(self, before: Progress, after: Progress) -> tuple[float, dict]:
        parts = {k: w * TERMS[k](before, after) for k, w in self.weights.items() if w}
        return sum(parts.values()), parts


def progress(rc, elites: int, bosses: int, acts: int = 0, fight_hp: int = 0) -> Progress:
    """Run progress from the simulator's public run fields (floor, HP, outcome, in a fight, relics, deck)."""
    from .sim import sim
    in_combat = rc.screen == sim.RunScreen.COMBAT
    return Progress(int(rc.floor), int(rc.hp), int(rc.max_hp), elites, bosses,
                    bool(rc.is_terminal), bool(rc.won), in_combat, fight_hp if in_combat else 0, acts,
                    len(rc.relics), sum(1 for c in rc.deck if c[1]))
