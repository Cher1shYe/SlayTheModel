"""Check spire.effects/1 clauses against the C++ simulator (DEVLOG 75).

Every clause is turned into a counterfactual: the same combat state is run twice, once
with the entry's power on its owner and once without, and the difference must match what
the clause says.  Templates are keyed by (when, do), not by entry, so a new entry is
checked by the existing templates.  A clause with no template is reported as such.

The simulator is driven through sim/tools/effect_probe.cpp (JSON scenarios on stdin).
Build it once, e.g. on a Mac:

    python train/scripts/verify_effects.py --build --cxx /path/to/clang++ --obj sim/build/obj

then run:

    python train/scripts/verify_effects.py [--only POWER.SLIPPERY_POWER] [--json out.json]

Evidence level: agreement with the simulator, which is itself a source-read port and not a
DLL execution diff.  Works with plain Python 3.9 (no numpy / torch).
"""
from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EFFECTS = json.loads((REPO / "train/spire_rl/public_effects.json").read_text())
CATALOG = json.loads((REPO / "train/spire_rl/public_catalog.json").read_text())
POWER_INDEX = {pid: i for i, pid in enumerate(CATALOG["simPowerIds"]) if pid}
SIM_CARD = {pub: sim[len("CARD."):] for sim, pub in CATALOG["simCardIds"].items() if pub}
CARD_VARS = CATALOG["cardVars"]

S = 2                       # default stacks for the "with" run
BASE = "SETUP_CEREMONIAL_BEAST_BOSS"   # does not attack on turn 1
ATTACKER = "SETUP_NIBBITS_WEAK"         # one Nibbit, attacks on turn 1
PAIR = "SETUP_NIBBITS_NORMAL"           # two Nibbits
FILLER = ["DEFEND_IRONCLAD"] * 12

# Powers that live on the player; every other entry is tested on monster 0.
PLAYER_SIDE = {"CHAINS_OF_BINDING", "RINGING", "SMOGGY", "TANGLED", "TAINTED", "TENDER", "CONSTRICT",
               "SURROUNDED", "DAMPEN", "FRAIL", "DEXTERITY", "STRENGTH", "PLATING"}
# ... plus every power a card puts on the player (Ironclad power cards).
PLAYER_SIDE |= {c["ref"][len("POWER."):-len("_POWER")] for i, e in EFFECTS["entries"].items()
                if i.startswith(("CARD.", "RELIC.", "POTION.")) for c in e["clauses"] if c["do"] == "apply_power" and c["to"] == "self"}
# Encounters whose own monster the power belongs to (behaviour may depend on the monster).
HOME = {"STOCK": "SETUP_AXEBOTS_NORMAL", "REATTACH": "SETUP_DECIMILLIPEDE_ELITE",
        "INFESTED": "SETUP_PHROG_PARASITE_ELITE", "ADAPTABLE": "SETUP_TEST_SUBJECT_BOSS",
        "STEAM_ERUPTION": "SETUP_WATERFALL_GIANT_BOSS", "SURPRISE": "SETUP_GREMLIN_MERC_NORMAL",
        "RAMPART": "SETUP_TURRET_OPERATOR_WEAK", "CRAB_RAGE": "SETUP_KAISER_CRAB_BOSS",
        "HATCH": "SETUP_BOWLBUGS_WEAK", "CURL_UP": "SETUP_LOUSE_PROGENITOR_NORMAL",
        "IMBALANCED": "SETUP_BOWLBUGS_WEAK"}
# Hatch belongs to Tough Egg, which only appears when summoned mid-combat.
NEEDS_SUMMON = {"HATCH"}
# Simulator differences from native that the game never reaches (checked by hand).
KNOWN = {("POWER.INFESTED_POWER", "self_died", "summon"):
         "sim summons Amount Wrigglers, native always 4; Phrog Parasite only ever applies 4",
         ("RELIC.BLACK_BLOOD", "combat_won", "heal"):
         "sim heals 12 instead of 12 + 6 when Burning Blood is also held; native heals for both, but Black Blood "
         "only comes from replacing Burning Blood (Touch of Orobas), so the two are never held together"}
# The simulator implements Curl Up only for Louse Progenitor, its only native user.
# Clauses the probe cannot set up faithfully (not a simulator difference): reason.
PROBE_CANNOT = {("POWER.REPTILE_TRINKET_POWER", "turn_end", "apply_power"):
                "sim keeps the temporary Strength in player.tempStrength (the power is a display wrapper); "
                "setting only the power does not create it"}
# Same for the potions' temporary Strength / Dexterity (DEVLOG 80): tempStrength, tempDexterity, tempStrengthLoss.
for _p in ("FLEX_POTION", "SPEED_POTION", "SHACKLING_POTION",            # and the cards' (DEVLOG 81)
           "MANGLE", "SETUP_STRIKE", "FEEDING_FRENZY", "DARK_SHACKLES"):
    for _d in ("apply_power", "remove_self"):
        PROBE_CANNOT[(f"POWER.{_p}_POWER", "turn_end", _d)] = (
            "sim keeps temporary Strength / Dexterity in tempStrength / tempDexterity / tempStrengthLoss; "
            "setting only the wrapper power does not create it")


class Skip(Exception):
    pass


def pid_index(pid):
    if pid not in POWER_INDEX:
        raise Skip(f"{pid} has no simulator power id")
    return str(POWER_INDEX[pid])


def short(pid):
    return pid[len("POWER."):-len("_POWER")]


class Probe:
    def __init__(self, exe):
        self.exe = exe

    def run(self, *scenarios):
        out = subprocess.run([self.exe], input=json.dumps(list(scenarios)), capture_output=True, text=True)
        if out.returncode:
            raise RuntimeError(f"probe exited {out.returncode}: {out.stderr[-500:]}")
        res = json.loads(out.stdout)
        for r in res:
            if "error" in r:
                raise Skip("probe: " + r["error"])
        return [r["steps"] for r in res]


class Case:
    """One entry under test: its power, owner and a counterfactual scenario builder."""

    def __init__(self, probe, ident):
        self.probe, self.ident = probe, ident
        self.name = short(ident)
        self.player = self.name in PLAYER_SIDE
        self.owner = 0

    def scenario(self, stacks, *, encounter=None, owner=0, hand=(), draw=FILLER, discard=(), actions=(),
                 monsters=None, player_powers=None, **kw):
        sc = {"encounter": encounter or HOME.get(self.name, BASE), "player_hp": 80, "energy": 20,
              "hand": list(hand), "draw": list(draw), "discard": list(discard), "actions": list(actions)}
        mons = json.loads(json.dumps(monsters or [{"hp": 200}]))   # deep copy: with/without must not share dicts
        pp = dict(player_powers or {})
        key = pid_index(self.ident)
        if self.player:
            pp[key] = stacks
        else:
            while len(mons) <= owner:
                mons.append({})
            mons[owner].setdefault("powers", {})[key] = stacks
        sc["player_powers"] = pp
        sc["monsters"] = mons
        sc.update(kw)
        return sc

    def pair(self, stacks=S, **kw):
        """Steps with the power and without it."""
        return self.probe.run(self.scenario(stacks, **kw), self.scenario(0, **kw))

    def power(self, snap, monster=None, pid=None):
        key = pid_index(pid or self.ident)
        if monster is None and self.player:
            return snap["player"]["powers"].get(key, 0)
        return snap["monsters"][self.owner if monster is None else monster]["powers"].get(key, 0)


def amount(clause, stacks, card=None):
    a = clause["amount"]
    if "const" in a:
        return a["const"]
    if "stacks" in a:
        return a["stacks"] * stacks
    if card is not None:
        vars0 = CARD_VARS.get(card, [{}])[0]
        if a["var"] in vars0:
            return vars0[a["var"]]
    raise Skip(f"amount comes from live variable {a['var']}")


def expect(ok, detail):
    return ("pass" if ok else "fail"), detail


def last(steps):
    return steps[-1]


def mon(snap, i=0):
    return snap["monsters"][i]


def count(cards, key):
    return sum(c["key"] == key for c in cards)


# ---------------------------------------------------------------- templates
# Each takes (case, clause) and returns (status, detail) or raises Skip.

def t_card_on_play(case, cl):
    card = case.ident
    sim = SIM_CARD[card]
    steps, = case.probe.run({"hand": [sim], "draw": FILLER, "actions": [["play", sim, 0]],
                             "monsters": [{"hp": 200}]})
    if not steps[-1]["ok"]:
        return "fail", "card could not be played"
    want = amount(cl, 1, card)
    key = pid_index(cl["ref"])
    got = steps[-1]["player"]["powers"].get(key, 0) - steps[0]["player"]["powers"].get(key, 0)
    return expect(got == want, f"{short(cl['ref'])} +{got}, card says +{want}")


def _strike(case, **kw):
    return case.pair(hand=["STRIKE_IRONCLAD"], actions=[["play", "STRIKE_IRONCLAD", 0]], **kw)


def _hp_lost(steps, i=0):
    return mon(steps[0], i)["hp"] + mon(steps[0], i)["block"] - mon(last(steps), i)["hp"] - mon(last(steps), i)["block"]


def t_attack_damage_add(case, cl):           # Strength on the player
    w, wo = _strike(case)
    d = _hp_lost(w) - _hp_lost(wo)
    return expect(d == amount(cl, S), f"Strike deals +{d} with {S} stacks")


def t_damage_taken_mult(case, cl):
    if cl.get("if", {}).get("from_behind") or cl.get("if", {}).get("per_card_played_this_turn"):
        raise Skip("needs a positional / multi-card scenario")
    if case.player:
        raise Skip("player-side damage multiplier: needs an attacking monster template")
    w, wo = _strike(case)
    want = int(_hp_lost(wo) * amount(cl, S))
    return expect(_hp_lost(w) == want, f"Strike {_hp_lost(wo)} -> {_hp_lost(w)}, expected {want}")


def t_damage_taken_add(case, cl):            # Tainted on the player: monster attack + amount
    w, wo = case.pair(encounter=ATTACKER, actions=[["end"]])
    lw = w[0]["player"]["hp"] - last(w)["player"]["hp"]
    lwo = wo[0]["player"]["hp"] - last(wo)["player"]["hp"]
    if lwo == 0:
        raise Skip("monster did not attack")
    return expect(lw - lwo == amount(cl, S), f"hp lost {lwo} -> {lw}")


def t_damage_dealt_mult(case, cl):           # Weak on the monster; Gigantification / Shrink on the player
    if case.player:
        w, wo = _strike(case)
        lw, lwo = _hp_lost(w), _hp_lost(wo)
        want = int(lwo * amount(cl, S))
        return expect(lw == want, f"Strike {lwo} -> {lw}, expected {want}")
    w, wo = case.pair(encounter=ATTACKER, actions=[["end"]])
    lw = w[0]["player"]["hp"] - last(w)["player"]["hp"]
    lwo = wo[0]["player"]["hp"] - last(wo)["player"]["hp"]
    if lwo == 0:
        raise Skip("monster did not attack")
    want = int(lwo * amount(cl, S))
    return expect(lw == want, f"monster hit {lwo} -> {lw}, expected {want}")


def _defend(case, **kw):
    return case.pair(hand=["DEFEND_IRONCLAD"], actions=[["play", "DEFEND_IRONCLAD", 0]], **kw)


def t_block_gain_mult(case, cl):
    w, wo = _defend(case)
    bw, bwo = last(w)["player"]["block"], last(wo)["player"]["block"]
    return expect(bw == int(bwo * amount(cl, S)), f"Defend block {bwo} -> {bw}")


def t_block_gain_add(case, cl):
    w, wo = _defend(case)
    d = last(w)["player"]["block"] - last(wo)["player"]["block"]
    return expect(d == amount(cl, S), f"Defend block +{d}")


def t_double_block_gain(case, cl):
    w, wo = _defend(case)
    bw, bwo = last(w)["player"]["block"], last(wo)["player"]["block"]
    return expect(bw == 2 * bwo, f"Defend block {bwo} -> {bw}")


def t_cap(case, cl):                         # hp_loss_cap / damage_cap: one Strike
    cap = amount(cl, S)
    if case.player:                          # Buffer: the monster's attack
        w, wo = case.pair(encounter=ATTACKER, actions=[["end"]])
        lw = w[0]["player"]["hp"] - last(w)["player"]["hp"]
        lwo = wo[0]["player"]["hp"] - last(wo)["player"]["hp"]
        if lwo == 0:
            raise Skip("monster did not hit")
        return expect(lw == min(cap, lwo), f"monster hit hp loss {lwo} -> {lw}, cap {cap}")
    w, wo = _strike(case)
    lw = mon(w[0])["hp"] - mon(last(w))["hp"]
    return expect(lw == min(cap, _hp_lost(wo)), f"Strike hp loss {lw}, cap {cap}")


def t_cap_per_turn(case, cl):
    stacks = 10
    hand = ["STRIKE_IRONCLAD"] * 3
    w, wo = case.pair(stacks, hand=hand, actions=[["play", "STRIKE_IRONCLAD", 0]] * 3)
    lw = mon(w[0])["hp"] - mon(last(w))["hp"]
    return expect(lw == min(stacks, _hp_lost(wo)), f"3 Strikes hp loss {lw}, cap {stacks}")


def t_keep_block(case, cl):
    if case.player:
        w, wo = case.pair(player_block=10, actions=[["end"]])
        bw, bwo = last(w)["player"]["block"], last(wo)["player"]["block"]
    else:
        mons = [{"hp": 200, "block": 10}]
        w, wo = case.pair(monsters=mons, actions=[["end"], ["end"]])
        bw, bwo = mon(last(w))["block"], mon(last(wo))["block"]
    return expect(bw >= 10 and bw > bwo, f"block after the turn change {bwo} -> {bw}")


def t_negate_debuff(case, cl):
    w, wo = case.pair(1, hand=["BASH"], actions=[["play", "BASH", 0]])
    vul = pid_index("POWER.VULNERABLE_POWER")
    vw, vwo = mon(last(w))["powers"].get(vul, 0), mon(last(wo))["powers"].get(vul, 0)
    return expect(vw == 0 and vwo > 0 and case.power(last(w)) == 0,
                  f"Vulnerable {vwo} -> {vw}, Artifact left {case.power(last(w))}")


def t_limit_cards(case, cl):
    cond = cl.get("if", {})
    if cond.get("card_affliction") == "AFFLICTION.BOUND":
        raise Skip("Bound comes from the draw template")
    first, other = ("DEFEND_IRONCLAD", "STRIKE_IRONCLAD") if cond.get("card_type") == "Skill" \
        else ("STRIKE_IRONCLAD", "STRIKE_IRONCLAD")
    n = amount(cl, S)                  # Sloth: as many cards as its stacks
    hand = [first] * (n + 1) + ([other] if first != other else [])
    w, wo = case.pair(hand=hand, actions=[["play", first, 0]] * n)
    pw = {last(w)["hand"][i]["key"] for i in last(w)["playable"]}
    pwo = {last(wo)["hand"][i]["key"] for i in last(wo)["playable"]}
    if cond.get("card_type") == "Skill":
        ok = first not in pw and other in pw and first in pwo
    else:
        ok = not pw and pwo
    return expect(ok, f"playable after one card: with {sorted(pw)}, without {sorted(pwo)}")


_TYPE_CARD = {"Attack": "STRIKE_IRONCLAD", "Skill": "DEFEND_IRONCLAD", "Power": "INFLAME"}


def t_cost_add(case, cl):
    card = _TYPE_CARD.get(cl.get("if", {}).get("card_type"), "STRIKE_IRONCLAD")
    w, wo = case.pair(hand=[card], actions=[["play", card, 0]])
    ew = w[0]["player"]["energy"] - last(w)["player"]["energy"]
    ewo = wo[0]["player"]["energy"] - last(wo)["player"]["energy"]
    return expect(ew - ewo == max(amount(cl, S), -ewo), f"{card} cost {ewo} -> {ew}")   # never below 0


def t_cost_zero(case, cl):
    card = _TYPE_CARD.get(cl.get("if", {}).get("card_type"), "DEFEND_IRONCLAD")
    w, wo = case.pair(hand=[card], actions=[["play", card, 0]])
    ew = w[0]["player"]["energy"] - last(w)["player"]["energy"]
    ewo = wo[0]["player"]["energy"] - last(wo)["player"]["energy"]
    return expect(ew == 0 and ewo > 0, f"{card} cost {ewo} -> {ew}")


def t_exhaust_after_play(case, cl):
    w, wo = _defend(case)
    return expect(count(last(w)["exhaust"], "DEFEND_IRONCLAD") == 1 and
                  count(last(wo)["exhaust"], "DEFEND_IRONCLAD") == 0, "Defend goes to the exhaust pile")


def t_vulnerable_bonus(case, cl):
    vul = pid_index("POWER.VULNERABLE_POWER")
    stacks = 50
    mons = [{"hp": 200, "powers": {vul: 2}}]
    w, wo = case.pair(stacks, monsters=mons, hand=["STRIKE_IRONCLAD"], actions=[["play", "STRIKE_IRONCLAD", 0]])
    want = int(6 * (1.5 + stacks / 100))
    return expect(_hp_lost(w) == want, f"Strike on Vulnerable {_hp_lost(wo)} -> {_hp_lost(w)}, expected {want}")


def t_max_energy(case, cl):
    w, wo = case.pair(actions=[["end"]])
    d = last(w)["player"]["energy"] - last(wo)["player"]["energy"]
    return expect(d == amount(cl, S), f"next-turn energy +{d}")


def _owner_snap(case, snap):
    return snap["player"] if case.player else mon(snap, case.owner)


def _power_or(snap, case, pid):
    return (snap["player"] if case.player else mon(snap, case.owner))["powers"].get(pid_index(pid), 0)


def t_turn_apply_power(case, cl):            # turn_start / turn_end: apply a power to the owner
    if cl.get("to") != "self":
        raise Skip("applies to another creature")
    want = amount(cl, S)
    turns = 2 if cl.get("if", {}).get("skip_first_if_applied_by_enemy") else 1
    w, wo = case.pair(actions=[["end"]] * turns)
    d = _power_or(last(w), case, cl["ref"]) - _power_or(last(wo), case, cl["ref"])
    allowed = {want, want * turns}
    return expect(d in allowed, f"{short(cl['ref'])} +{d} after {turns} turn(s), card says +{want}/turn")


def t_turn_gain_block(case, cl):
    cond = cl.get("if", {})
    if cond.get("first_round"):
        raise Skip("first-round-only rule needs a combat-start scenario")
    if cl["to"] == "allies":
        w, wo = case.pair(actions=[["end"]])
        idx = [i for i, m in enumerate(last(w)["monsters"]) if m["key"] == "TURRET_OPERATOR"]
        if not idx:
            raise Skip("no Turret Operator in the encounter")
        d = mon(last(w), idx[0])["block"] - mon(last(wo), idx[0])["block"]
        return expect(d == amount(cl, S), f"Turret Operator block +{d}")
    extra = {}
    if cl["when"] == "turn_end_before" and case.player:   # keep the block with Barricade to see it
        extra["player_powers"] = {pid_index("POWER.BARRICADE_POWER"): 1}
    w, wo = case.pair(actions=[["end"]], **extra)
    d = _owner_snap(case, last(w))["block"] - _owner_snap(case, last(wo))["block"]
    return expect(d == amount(cl, S), f"block +{d}")


def _countdown(case, cl, stacks=S, actions=(("end",),)):
    w, wo = case.pair(stacks, actions=[list(a) for a in actions])
    return w, wo


def t_turn_end_power(case, cl):              # decrement / remove / tick down at a turn end
    cond = cl.get("if", {})
    w, wo = case.pair(3, actions=[["end"]])
    got = case.power(last(w))
    want = {"decrement_self": 2, "tick_down": 2, "remove_self": 0}[cl["do"]]
    # not_first_turn: the probe starts on turn 1, so the next turn start (turn 2) does decrement.
    return expect(got == want, f"stacks 3 -> {got} after one turn, expected {want}")


def t_escape(case, cl):
    w, wo = case.pair(cl.get("if", {}).get("at_count", 1), actions=[["end"]])
    gone = last(w)["escaped"] > last(wo)["escaped"] or (not mon(last(w))["alive"] and mon(last(wo))["alive"])
    return expect(gone, f"escaped count {last(wo)['escaped']} -> {last(w)['escaped']}, "
                        f"alive {mon(last(wo))['alive']} -> {mon(last(w))['alive']}")


def t_take_damage(case, cl):                 # Constrict: player takes Amount at its turn end
    w, wo = case.pair(actions=[["end"]])
    if not case.player:                      # Demise: the owner monster at the end of its own turn
        d = mon(last(wo), case.owner)["hp"] - mon(last(w), case.owner)["hp"]
        return expect(d == amount(cl, S), f"owner extra hp lost {d}")
    d = last(wo)["player"]["hp"] - last(w)["player"]["hp"]
    return expect(d == amount(cl, S), f"extra hp lost {d}")


def t_toggle(case, cl):
    w, wo = case.pair(actions=[["end"], ["end"]])
    seen = [_power_or(s, case, cl["ref"]) for s in w]
    return expect(any(seen) and not any(_power_or(s, case, cl["ref"]) for s in wo), f"{short(cl['ref'])} by turn {seen}")


def t_card_played_power(case, cl):
    cond = cl.get("if", {})
    if cond.get("card_affliction"):
        raise Skip("needs an afflicted card (combat-start scenario)")
    card = "DEFEND_IRONCLAD" if cond.get("card_type") == "Skill" else "STRIKE_IRONCLAD"
    w, wo = case.pair(hand=[card], actions=[["play", card, 0]])
    who = "player" if (case.player and cl["to"] == "self") or (not case.player and cl["to"] == "opponent") else "m"
    get = (lambda s: s["player"]["powers"].get(pid_index(cl["ref"]), 0)) if who == "player" else \
        (lambda s: mon(s)["powers"].get(pid_index(cl["ref"]), 0))
    d = get(last(w)) - get(last(wo))
    return expect(d == amount(cl, S), f"{short(cl['ref'])} {d:+} after playing {card}")


def t_exhausted(case, cl):
    w, wo = case.pair(hand=["IMPERVIOUS"], actions=[["play", "IMPERVIOUS", 0]])
    if cl["do"] == "draw":
        d = len(last(w)["hand"]) - len(last(wo)["hand"])
    else:
        d = last(w)["player"]["block"] - last(wo)["player"]["block"]
    return expect(d == amount(cl, S), f"{cl['do']} {d:+} after exhausting Impervious")


def t_drawn(case, cl):
    if cl["do"] == "autoplay_card":
        w, wo = case.pair(draw=["STRIKE_IRONCLAD"] * 12, actions=[["end"]])
        d = _hp_lost(w) - _hp_lost(wo)
        return expect(d > 0, f"monster loses {d} more hp at the next draw")
    w, wo = case.pair(actions=[["end"]])
    bound = sum(c["bound"] for c in last(w)["hand"])
    return expect(bound == amount(cl, S) and not any(c["bound"] for c in last(wo)["hand"]),
                  f"{bound} Bound cards in the new hand")


def t_attack_played_copy(case, cl):
    n = cl.get("if", {}).get("nth_attack_this_turn", 1)
    hand = ["STRIKE_IRONCLAD"] * n
    w, wo = case.pair(hand=hand, actions=[["play", "STRIKE_IRONCLAD", 0]] * n)
    d = len(last(w)["hand"]) - len(last(wo)["hand"])
    want = amount(cl, S)
    return expect(d == want, f"hand {d:+} after {n} attacks, expected {want}")


def t_block_gained_damage(case, cl):
    w, wo = _defend(case)
    d = _hp_lost(w) - _hp_lost(wo)
    return expect(d == amount(cl, S), f"monster loses {d} after Defend")


def t_self_damage(case, cl):                 # unblocked damage on own turn: Bloodletting
    w, wo = case.pair(hand=["BLOODLETTING"], actions=[["play", "BLOODLETTING", 0]])
    if cl["do"] == "apply_power":
        d = _power_or(last(w), case, cl["ref"]) - _power_or(last(wo), case, cl["ref"])
    else:
        d = _hp_lost(w) - _hp_lost(wo)
    return expect(d == amount(cl, S), f"{cl['do']} {d:+} after Bloodletting")


def t_power_applied_draw(case, cl):
    w, wo = case.pair(hand=["BASH"], actions=[["play", "BASH", 0]])
    d = len(last(w)["hand"]) - len(last(wo)["hand"])
    return expect(d == amount(cl, S), f"hand {d:+} after Bash")


def t_aggression(case, cl):
    w, wo = case.pair(discard=["STRIKE_IRONCLAD"], actions=[["end"]])
    hw = [c for c in last(w)["hand"] if c["key"] == "STRIKE_IRONCLAD"]
    hwo = [c for c in last(wo)["hand"] if c["key"] == "STRIKE_IRONCLAD"]
    if cl["do"] == "move_to_hand":
        return expect(len(hw) == 1 and not hwo, f"Strikes in the new hand {len(hwo)} -> {len(hw)}")
    return expect(bool(hw) and hw[0]["up"], "the moved Strike is upgraded")


def t_turn_end_autoplay(case, cl):
    w, wo = case.pair(hand=["STRIKE_IRONCLAD"], actions=[["end"]])
    d = _hp_lost(w) - _hp_lost(wo)
    return expect(d > 0, f"monster loses {d} more hp at turn end")


def t_hit(case, cl):                         # player Strike on the owner
    if case.player:
        raise Skip("owner is the player")
    stacks = S
    mons = [{"hp": 200}]
    if cl["when"] == "block_broken":
        mons = [{"hp": 200, "block": 3}]
    if cl.get("if", {}).get("hp_at_most_stacks"):
        stacks = 500
    w, wo = case.pair(stacks, monsters=mons, hand=["STRIKE_IRONCLAD"], actions=[["play", "STRIKE_IRONCLAD", 0]])
    a, b = last(w), last(wo)
    do = cl["do"]
    if do == "gain_block":
        d = mon(a)["block"] - mon(b)["block"]
        return expect(d == amount(cl, stacks), f"block {d:+} after Strike")
    if do in ("remove_self", "wake_up"):
        return expect(case.power(a) == 0, f"power left {case.power(a)} after Strike")
    if do == "decrement_self":
        return expect(case.power(a) == stacks - 1, f"stacks {stacks} -> {case.power(a)}")
    if do == "stun_self":
        return expect(mon(a)["stunned"] and not mon(b)["stunned"], f"stunned {mon(b)['stunned']} -> {mon(a)['stunned']}")
    if do == "remove_power":
        return expect(_power_or(a, case, cl["ref"]) == 0, f"{short(cl['ref'])} left {_power_or(a, case, cl['ref'])}")
    if do == "add_card":
        d = count(a["draw"], SIM_CARD[cl["ref"]]) - count(b["draw"], SIM_CARD[cl["ref"]])
        return expect(d == amount(cl, stacks), f"{d} {SIM_CARD[cl['ref']]} added to the draw pile")
    if do == "deal_damage":
        d = b["player"]["hp"] - a["player"]["hp"]
        return expect(d == amount(cl, stacks), f"attacker takes {d}")
    raise Skip(f"no check for {do}")


def t_monster_hits(case, cl):                # the owner (monster) attacks the player
    block = 999 if cl["when"] == "attack_fully_blocked" else 0
    w, wo = case.pair(encounter=HOME.get(case.name, ATTACKER), player_block=block, actions=[["end"]])
    a, b = last(w), last(wo)
    if cl["when"] != "attack_fully_blocked" and w[0]["player"]["hp"] == b["player"]["hp"]:
        raise Skip("monster did not attack")
    do = cl["do"]
    unit = amount(cl, S)
    if do == "add_card":
        d = count(a["discard"], SIM_CARD[cl["ref"]]) - count(b["discard"], SIM_CARD[cl["ref"]])
        return expect(d > 0 and d % unit == 0, f"{d} {SIM_CARD[cl['ref']]} added to the discard pile")
    if do == "lose_max_hp":
        d = b["player"]["maxHp"] - a["player"]["maxHp"]
        return expect(d == unit, f"max hp -{d}")
    if do == "apply_power":
        d = _power_or(a, case, cl["ref"]) - _power_or(b, case, cl["ref"])
        return expect(d > 0 and d % unit == 0, f"{short(cl['ref'])} +{d}")
    if do == "stun_self":   # effect-level: the owner skips its next action
        w, wo = case.pair(encounter=HOME.get(case.name, ATTACKER), player_block=999,
                          actions=[["end"], ["set_player_block", 0], ["end"]])
        lw = w[2]["player"]["hp"] - last(w)["player"]["hp"]
        lwo = wo[2]["player"]["hp"] - last(wo)["player"]["hp"]
        own = mon(wo[2])["intentDamage"]          # what the owner would have hit for
        return expect(own > 0 and lwo - lw >= own,
                      f"hp lost on the following enemy turn {lwo} -> {lw}; owner's own hit {own}")
    raise Skip(f"no check for {do}")


def t_ally_died(case, cl):
    if case.player:
        raise Skip("owner is the player")
    enc = HOME.get(case.name, PAIR)
    case.owner = 1
    mons = [{"hp": 1}, {"hp": 200}]
    try:
        w, wo = case.pair(encounter=enc, owner=1, monsters=mons, hand=["STRIKE_IRONCLAD"],
                          actions=[["play", "STRIKE_IRONCLAD", 0]])
    finally:
        pass
    a, b = mon(last(w), 1), mon(last(wo), 1)
    if mon(last(w), 0)["alive"]:
        raise Skip("the ally did not die")
    do = cl["do"]
    if do == "apply_power":
        d = a["powers"].get(pid_index(cl["ref"]), 0) - b["powers"].get(pid_index(cl["ref"]), 0)
        return expect(d == amount(cl, S), f"{short(cl['ref'])} +{d}")
    if do == "gain_block":
        return expect(a["block"] - b["block"] == amount(cl, S), f"block +{a['block'] - b['block']}")
    if do == "stun_self":
        return expect(a["stunned"], f"stunned {a['stunned']}")
    if do == "remove_self":
        return expect(case.power(last(w)) == 0, f"power left {case.power(last(w))}")
    raise Skip(f"no check for {do}")


def t_self_died(case, cl):
    if case.player:
        raise Skip("owner is the player")
    vul, strength = pid_index("POWER.VULNERABLE_POWER"), pid_index("POWER.STRENGTH_POWER")
    mons = [{"hp": 1, "powers": {vul: 2, strength: 3}}]
    w, wo = case.pair(1, monsters=mons, hand=["STRIKE_IRONCLAD"], actions=[["play", "STRIKE_IRONCLAD", 0]])
    a, b = last(w), last(wo)
    do = cl["do"]
    if do == "summon":
        new = [m["key"] for m in a["monsters"] if m["alive"]]
        if cl.get("ref"):
            want = SIM_MONSTER(cl["ref"])
            n = sum(k == want for k in new) - sum(m["key"] == want and m["alive"] for m in b["monsters"])
            return expect(n == amount(cl, 1), f"{n} new {want}, alive now {new}")
        return expect(len(new) > len([m for m in b["monsters"] if m["alive"]]), f"alive now {new}")
    if do in ("revive", "wake_up"):
        alive = mon(a)["alive"] or mon(a)["reviving"]
        return expect(alive or a["outcome"] == 0 and b["outcome"] != 0,
                      f"after death: alive={mon(a)['alive']} reviving={mon(a)['reviving']} outcome={a['outcome']}")
    if do == "clear_other_powers":
        left = {k: v for k, v in mon(a)["powers"].items() if k in (vul, strength)}
        return expect(not left and (mon(a)["alive"] or mon(a)["reviving"]),
                      f"Strength/Vulnerable left after death: {left or 'none'}")
    if do == "clear_debuffs":
        return expect(mon(a)["powers"].get(vul, 0) == 0, f"Vulnerable left {mon(a)['powers'].get(vul, 0)}")
    raise Skip(f"no check for {do}")


def SIM_MONSTER(ref):
    return ref[len("MONSTER."):]


def t_on_zero(case, cl, entry):
    trig = next((c for c in entry["clauses"] if c["do"] == "decrement_self"), None)
    if trig is None:
        raise Skip("no decrement clause to reach zero")
    if trig["when"] in ("turn_end", "enemy_turn_end"):
        w, wo = case.pair(1, actions=[["end"]])
    else:
        w, wo = case.pair(1, hand=["STRIKE_IRONCLAD"], actions=[["play", "STRIKE_IRONCLAD", 0]])
    a = last(w)
    if cl["do"] == "stun_self":
        return expect(mon(a)["stunned"], f"stunned at zero: {mon(a)['stunned']}")
    if cl["do"] == "wake_up":
        return expect(case.power(a) == 0, f"power left {case.power(a)} at zero")
    if cl["do"] == "summon":
        n = len(a["monsters"]) - len(last(wo)["monsters"])
        return expect(n > 0, f"{n} creatures added at zero")
    raise Skip(f"no check for {cl['do']}")


TEMPLATES = {
    ("passive", "attack_damage_add"): t_attack_damage_add,
    ("passive", "damage_taken_mult"): t_damage_taken_mult,
    ("passive", "damage_taken_add"): t_damage_taken_add,
    ("passive", "damage_dealt_mult"): t_damage_dealt_mult,
    ("passive", "block_gain_mult"): t_block_gain_mult,
    ("passive", "block_gain_add"): t_block_gain_add,
    ("passive", "double_block_gain"): t_double_block_gain,
    ("passive", "hp_loss_cap"): t_cap,
    ("passive", "damage_cap"): t_cap,
    ("passive", "hp_loss_cap_per_turn"): t_cap_per_turn,
    ("passive", "keep_block"): t_keep_block,
    ("passive", "negate_debuff"): t_negate_debuff,
    ("passive", "limit_cards_per_turn"): t_limit_cards,
    ("passive", "cost_add"): t_cost_add,
    ("passive", "cost_zero"): t_cost_zero,
    ("passive", "exhaust_after_play"): t_exhaust_after_play,
    ("passive", "vulnerable_bonus_pct"): t_vulnerable_bonus,
    ("passive", "max_energy"): t_max_energy,
    ("turn_start", "apply_power"): t_turn_apply_power,
    ("turn_end", "apply_power"): t_turn_apply_power,
    ("turn_start", "gain_block"): t_turn_gain_block,
    ("turn_start_before_draw", "gain_block"): t_turn_gain_block,
    ("turn_end_before", "gain_block"): t_turn_gain_block,
    ("turn_start", "decrement_self"): t_turn_end_power,
    ("turn_end", "decrement_self"): t_turn_end_power,
    ("turn_end", "remove_self"): t_turn_end_power,
    ("enemy_turn_end", "decrement_self"): t_turn_end_power,
    ("enemy_turn_end", "tick_down"): t_turn_end_power,
    ("enemy_turn_end", "remove_self"): t_turn_end_power,
    ("turn_end", "escape"): t_escape,
    ("turn_end", "take_damage"): t_take_damage,
    ("turn_end", "toggle_power"): t_toggle,
    ("card_played", "apply_power"): t_card_played_power,
    ("card_exhausted", "draw"): t_exhausted,
    ("card_exhausted", "gain_block"): t_exhausted,
    ("card_drawn", "autoplay_card"): t_drawn,
    ("card_drawn", "afflict_cards"): t_drawn,
    ("attack_played", "add_copy_to_hand"): t_attack_played_copy,
    ("block_gained", "deal_damage"): t_block_gained_damage,
    ("unblocked_damage_taken", "apply_power"): t_self_damage,
    ("unblocked_damage_taken", "deal_damage"): t_self_damage,
    ("power_applied", "draw"): t_power_applied_draw,
    ("turn_start_before_draw", "move_to_hand"): t_aggression,
    ("turn_start_before_draw", "upgrade_card"): t_aggression,
    ("turn_end_autoplay", "autoplay_card"): t_turn_end_autoplay,
    ("attack_unblocked", "add_card"): t_monster_hits,
    ("attack_unblocked", "lose_max_hp"): t_monster_hits,
    ("attack_unblocked", "apply_power"): t_monster_hits,
    ("attack_fully_blocked", "stun_self"): t_monster_hits,
    ("ally_died", "apply_power"): t_ally_died,
    ("ally_died", "gain_block"): t_ally_died,
    ("ally_died", "stun_self"): t_ally_died,
    ("ally_died", "remove_self"): t_ally_died,
    ("self_died", "summon"): t_self_died,
    ("self_died", "revive"): t_self_died,
    ("self_died", "wake_up"): t_self_died,
    ("self_died", "clear_debuffs"): t_self_died,
    ("self_died", "clear_other_powers"): t_self_died,
}
for _when in ("hit_by_attack", "damaged", "block_broken"):
    for _do in ("gain_block", "remove_self", "wake_up", "decrement_self", "stun_self", "remove_power",
                "add_card", "deal_damage"):
        TEMPLATES[(_when, _do)] = t_hit


def check(probe, ident, entry, cl):
    if ident.startswith("CARD."):
        return card_value(probe, ident, entry, cl)
    if ident.startswith("ENCHANTMENT."):
        return ench_value(probe, ident, entry, cl)
    if ident.startswith("POTION."):
        return potion_value(probe, ident, entry, cl)
    if ident.startswith("RELIC."):
        if cl["when"] in RUN_VALUE_WHENS or (cl["when"] == "passive" and cl["do"] in ("price_mult", "gold_gain_mult")):
            return run_value(probe, ident, entry, cl)
        return relic_value(probe, ident, cl)
    case = Case(probe, ident)
    if case.name in NEEDS_SUMMON:
        raise Skip("owner only appears as a mid-combat summon")
    if cl["when"] == "on_zero":
        return t_on_zero(case, cl, entry)
    if (ident, cl["when"], cl["do"]) in PROBE_CANNOT:
        raise Skip(PROBE_CANNOT[(ident, cl["when"], cl["do"])])
    fn = TEMPLATES.get((cl["when"], cl["do"]))
    if fn is None:
        raise Skip("no template")
    return fn(case, cl)


# ---------------------------------------------------------------- completeness (DEVLOG 76)
# The clause templates only test what a card says.  This pass looks for what it does NOT
# say: every entry runs one fixed battery of scenarios with and without its power, every
# visible difference is collected, and each must be explainable by one of the entry's
# clauses (following applied powers one level down).  What is left is a possible missing
# clause -- or a gap in the explanation map below, which a human/Claude then reads.

BATTERY = (
    ("strike", dict(hand=["STRIKE_IRONCLAD"], actions=[["play", "STRIKE_IRONCLAD", 0]])),
    ("defend", dict(hand=["DEFEND_IRONCLAD"], actions=[["play", "DEFEND_IRONCLAD", 0]])),
    ("bash", dict(hand=["BASH"], actions=[["play", "BASH", 0]])),
    ("bloodletting", dict(hand=["BLOODLETTING"], actions=[["play", "BLOODLETTING", 0]])),
    ("impervious", dict(hand=["IMPERVIOUS"], actions=[["play", "IMPERVIOUS", 0]])),
    ("inflame", dict(hand=["INFLAME"], actions=[["play", "INFLAME", 0]])),
    ("three_attacks", dict(hand=["STRIKE_IRONCLAD"] * 3, actions=[["play", "STRIKE_IRONCLAD", 0]] * 3)),
    ("end_turn", dict(discard=["STRIKE_IRONCLAD"], actions=[["end"]])),
    ("monster_attacks", dict(encounter=ATTACKER, actions=[["end"], ["end"]])),
)

SIDE = {"self": "own", "all_enemies": "opp", "random_enemy": "opp", "opponent": "opp", "attacker": "opp",
        "allies": "own", "this_card": "own", "own_cards": "own", "random_cards": "own", "opponent_cards": "opp"}
# What a clause's action can change, per side ("own" = the side of the clause's target).  "*" = any power on that side.
EXPLAINS = {
    "gain_block": {"own": {"block", "hp"}}, "keep_block": {"own": {"block", "hp"}},
    "double_block_gain": {"own": {"block", "hp"}}, "block_gain_mult": {"own": {"block", "hp"}},
    "block_gain_add": {"own": {"block", "hp"}},
    # A kill also changes what the other side can target.
    "deal_damage": {"own": {"hp", "block", "status"}, "opp": {"playable", "action_refused"}},
    "take_damage": {"own": {"hp", "block", "status"}},
    "lose_hp": {"own": {"hp"}}, "lose_max_hp": {"own": {"maxHp", "hp"}},
    "attack_damage_add": {"opp": {"hp", "block", "status"}}, "damage_dealt_mult": {"opp": {"hp", "block", "status"}},
    "damage_taken_mult": {"own": {"hp", "block", "status"}}, "damage_taken_add": {"own": {"hp", "block", "status"}},
    "vulnerable_bonus_pct": {"own": {"hp", "block", "status"}},      # target = the Vulnerable creatures
    "damage_cap": {"own": {"hp", "block", "status"}}, "hp_loss_cap": {"own": {"hp", "block", "status"}},
    "hp_loss_cap_per_turn": {"own": {"hp", "block", "status"}},
    "draw": {"own": {"cards", "playable"}}, "move_to_hand": {"own": {"cards", "playable"}},
    # An upgraded card does more (damage, block, energy, draw, powers).
    "upgrade_card": {"own": {"upgrades", "*", "block", "energy", "cards", "playable", "hp"},
                     "opp": {"hp", "block", "status", "*"}},           # an upgraded Bash applies more Vulnerable
    "add_copy_to_hand": {"own": {"cards", "playable", "upgrades"}},     # a copy of an upgraded card is upgraded
    "add_card": {"own": {"cards", "playable"}}, "afflict_cards": {"own": {"cards", "playable"}},
    "downgrade_cards": {"own": {"cards", "upgrades"}},
    "autoplay_card": {"own": {"cards", "upgrades", "playable", "energy", "block", "hp", "*"},   # an autoplayed Inflame
                      "opp": {"hp", "block", "status", "*"}},
    "max_energy": {"own": {"energy", "playable", "cards", "*", "block"}, "opp": {"hp", "block", "status"}},
    "cost_zero": {"own": {"energy", "playable", "costs"}},
    "cost_add": {"own": {"energy", "playable", "action_refused", "costs"}}, "exhaust_after_play": {"own": {"cards"}},
    "limit_cards_per_turn": {"own": {"playable", "action_refused"}},
    "clear_other_powers": {"own": {"*"}},
    "decrement_self": {}, "tick_down": {}, "remove_self": {}, "toggle_power": {}, "remove_power": {},
    "clear_debuffs": {"own": {"*"}}, "negate_debuff": {"own": {"*", "hp", "block", "status"}},
    # A creature that stops, starts or skips acting changes what happens to the other side too.
    "stun_self": {"own": {"status"}, "opp": {"hp", "block", "*", "cards"}},
    "wake_up": {"own": {"status", "*"}, "opp": {"hp", "block", "*", "cards"}},
    "escape": {"own": {"status"}}, "revive": {"own": {"status", "hp"}},
    "summon": {"own": {"status", "hp", "block", "*"}}, "untargetable": {"own": {"status"}},
    "secondary_enemy": {"own": {"status"}}, "combat_continues": {"own": {"status"}},
    "steal_gold": {"own": {"gold"}}, "return_stolen_on_death": {"own": {"gold", "cards"}},
    "face_target": {"own": {"hp"}}, "back_attack_side": {"opp": {"hp"}}, "escape_countdown": {},
    # relics (DEVLOG 78)
    # Energy changes how much an X card does (opp side); upgrading a card changes what it does.
    # More or less energy also changes which cards get played (own cards and powers).
    "gain_energy": {"own": {"energy", "playable", "cards", "*", "block"}, "opp": {"hp", "block", "status"}},
    "lose_energy": {"own": {"energy", "playable", "cards", "*", "block"}, "opp": {"hp", "block", "status"}},
    "heal": {"own": {"hp"}}, "gain_max_hp": {"own": {"maxHp", "hp"}},
    "gain_gold": {"own": {"gold"}}, "lose_gold": {"own": {"gold"}},
    "hand_draw_add": {"own": {"cards", "playable"}}, "prevent_extra_draws": {"own": {"cards", "playable"}},
    "no_energy_reset": {"own": {"energy", "playable"}}, "keep_block_up_to": {"own": {"block", "hp"}},
    "prevent_death": {"own": {"hp", "status"}}, "hp_loss_add": {"own": {"hp"}},
    "hp_loss_min": {"own": {"hp", "status"}},
    "x_value_add": {"own": {"energy", "block", "hp", "cards", "playable"}, "opp": {"hp", "block", "status", "*"}},
    "generate_card": {"own": {"cards", "playable", "upgrades"}}, "free_this_turn": {"own": {"energy", "playable", "costs"}},
    "gain_potion": {"own": {"potions"}}, "fill_potion_slots": {"own": {"potions"}},
    "discard_and_redraw": {"own": {"cards", "playable"}},
    "autoplay_hand": {"own": {"cards", "upgrades", "playable", "energy", "block", "hp"}, "opp": {"hp", "block", "status", "*"}},
    "exhaust_chosen": {"own": {"cards", "playable"}}, "copy_to_deck": {"own": {"cards"}},
    # DEVLOG 79
    "retain_hand": {"own": {"cards", "playable", "costs"}}, "exhaust_cards": {"own": {"cards", "playable"}},
    "extra_turn": {"own": {"cards", "upgrades", "playable", "energy", "block", "hp", "*"}, "opp": {"hp", "block", "status", "*"}},
    "play_count_add": {"own": {"cards", "upgrades", "playable", "energy", "block", "hp", "*"}, "opp": {"hp", "block", "status", "*"}},
    "power_amount_mult": {"own": {"*", "hp", "block", "status"}}, "set_enemy_hp": {"own": {"hp", "status"}},
    "add_keyword": {"own": {"cards", "playable"}}, "randomize_cost": {"own": {"costs", "energy", "playable", "cards"}},
}
POWER_EXPLAINS = {"hp", "block", "status", "energy", "cards", "playable"}   # effects of an applied power


def _explained(ident, entry, owner_side, depth=0):
    """Set of (side, channel) the entry's clauses can account for; side in {'P', 'M'}."""
    other = {"P": "M", "M": "P"}
    out = set()
    for cl in entry["clauses"]:
        tgt = owner_side if SIDE.get(cl["to"], "own") == "own" else other[owner_side]
        if cl["do"] == "apply_power":
            out.add((tgt, "pow:" + short(cl["ref"])))
            sub = EFFECTS["entries"].get(cl["ref"])
            if sub and depth < 2:
                out |= _explained(cl["ref"], sub, tgt, depth + 1)
            elif not sub:
                out |= {(s, c) for s in "PM" for c in POWER_EXPLAINS}      # power without a card: be lenient
            continue
        if cl["do"] in ("remove_power", "toggle_power") and cl.get("ref"):
            out.add((owner_side, "pow:" + short(cl["ref"])))
        for side, chans in EXPLAINS.get(cl["do"], {}).items():   # "own" = the clause target's side
            s = tgt if side == "own" else other[tgt]
            out |= {(s, c) for c in chans}
        if cl.get("if", {}).get("free_this_turn"):                # a card made free this turn costs no energy
            out |= {(tgt, "energy"), (tgt, "costs")}
    out.add((owner_side, "pow:" + short(ident)))   # its own stacks move by design (clause-tested elsewhere)
    out |= {(s, "costs") for s, c in set(out) if c in ("cards", "energy")}     # a different hand has other costs
    return out


def _channels(snap):
    from collections import Counter
    power_name = {str(i): short(pid) for pid, i in POWER_INDEX.items()}
    ch = {}
    p = snap["player"]
    for k in ("hp", "maxHp", "block", "energy"):
        ch[("P", k)] = p[k]
    for k, v in p["powers"].items():
        ch[("P", "pow:" + power_name.get(k, k))] = v
    ms = snap["monsters"]
    ch[("M", "hp")] = sum(m["hp"] for m in ms if m["alive"])
    ch[("M", "block")] = sum(m["block"] for m in ms if m["alive"])
    ch[("M", "status")] = (tuple((m["key"], m["alive"], m["stunned"], m["reviving"]) for m in ms),
                           snap["outcome"], snap["escaped"])
    for m in ms:
        for k, v in m["powers"].items():
            key = ("M", "pow:" + power_name.get(k, k))
            ch[key] = ch.get(key, 0) + v
    cards = Counter()
    for pile in ("hand", "draw", "discard", "exhaust"):
        for c in snap[pile]:
            cards[(pile, c["key"], c["bound"], c["galvanized"], c["tainted"], c["dampened"])] += 1
    ch[("P", "cards")] = cards
    # Upgrades separately, so "moved a card" cannot also explain "upgraded it".
    ch[("P", "upgrades")] = sum(c["up"] and not c["dampened"] for pile in ("hand", "draw", "discard", "exhaust")
                                for c in snap[pile])
    ch[("P", "playable")] = tuple(sorted(snap["hand"][i]["key"] for i in snap["playable"]))
    ch[("P", "gold")] = snap["gold"]
    ch[("P", "potions")] = tuple(snap.get("potions", ()))
    ch[("P", "costs")] = tuple(sorted(c["cost"] for c in snap["hand"]))
    return ch


# Relics (DEVLOG 78): the combat starts naturally from a deck, with and without the relic, so its
# combat-start and turn-1 effects stay.  Every scenario keeps 10 gold (Seal of Gold) and starts at
# 60 / 80 HP (heals are visible).
MIX = ["STRIKE_IRONCLAD"] * 4 + ["DEFEND_IRONCLAD"] * 4 + ["BASH", "INFLAME", "IMPERVIOUS", "WHIRLWIND"]
RELIC_BATTERY = (
    ("start", dict(deck=MIX)),
    ("attacks", dict(deck=["STRIKE_IRONCLAD"] * 10, actions=[["play", "STRIKE_IRONCLAD", 0]] * 3 + [["end"]])),
    ("skills", dict(deck=["DEFEND_IRONCLAD"] * 12, actions=[["play", "DEFEND_IRONCLAD", 0]] * 3 + [["end"]])),
    ("power", dict(deck=["INFLAME"] * 6, actions=[["play", "INFLAME", 0]] * 2 + [["end"]])),
    ("exhaust", dict(deck=["IMPERVIOUS"] * 6, actions=[["play", "IMPERVIOUS", 0]] * 2 + [["end"]])),
    ("x_cost", dict(deck=["WHIRLWIND"] * 6, actions=[["play", "WHIRLWIND", 0]])),
    ("upgraded", dict(deck=["STRIKE_IRONCLAD"] * 8, upgraded=list(range(8)), actions=[["play", "STRIKE_IRONCLAD", 0]])),
    ("empty_hand", dict(deck=["STRIKE_IRONCLAD"] * 5, energy=10, actions=[["play", "STRIKE_IRONCLAD", 0]] * 5 + [["end"]])),
    ("three_turns", dict(deck=MIX, encounter=ATTACKER, actions=[["end"]] * 3)),
    ("elite", dict(deck=MIX, encounter="SETUP_DECIMILLIPEDE_ELITE")),
    ("self_damage", dict(deck=["BLOODLETTING"] * 6, actions=[["play", "BLOODLETTING", 0]])),
    ("blocked_hit", dict(deck=["STRIKE_IRONCLAD"] * 6, monsters=[{"block": 4}], actions=[["play", "STRIKE_IRONCLAD", 0]])),
    ("dying", dict(deck=MIX, encounter=ATTACKER, player_hp=2, actions=[["end"]])),
    ("win", dict(deck=["STRIKE_IRONCLAD"] * 6, monsters=[{"hp": 1}], actions=[["play", "STRIKE_IRONCLAD", 0]])),
    ("potion", dict(deck=MIX, potions=["BlockPotion"], actions=[["potion", 0, 0], ["end"]])),
    ("big_hit", dict(deck=MIX, encounter=ATTACKER, monsters=[{"powers": {pid_index("POWER.STRENGTH_POWER"): 30}}],
                     actions=[["end"]])),
    # Relic counters one short of their thresholds (Pen Nib, Nunchaku, Tuning Fork: 10; Iron Club: 4).
    ("counter9", dict(deck=["STRIKE_IRONCLAD", "DEFEND_IRONCLAD"] * 4, relic_aux=[9], energy=10,
                      actions=[["play", "STRIKE_IRONCLAD", 0], ["play", "DEFEND_IRONCLAD", 0]])),
    ("counter3", dict(deck=["STRIKE_IRONCLAD"] * 8, relic_aux=[3], actions=[["play", "STRIKE_IRONCLAD", 0]])),
    # DEVLOG 79
    ("kill_one", dict(deck=["STRIKE_IRONCLAD"] * 8, encounter=PAIR, monsters=[{"hp": 1}],
                      actions=[["play", "STRIKE_IRONCLAD", 0]])),
    ("seven_turns", dict(deck=MIX, encounter=ATTACKER, player_hp=80, actions=[["end"]] * 7)),
    # an Attack, a Skill and a Power in one turn (Rainbow Ring); five exhausts (Joss Paper)
    ("rainbow", dict(deck=["STRIKE_IRONCLAD", "DEFEND_IRONCLAD", "INFLAME"], energy=10,
                     actions=[["play", "STRIKE_IRONCLAD", 0], ["play", "DEFEND_IRONCLAD", 0], ["play", "INFLAME", 0]])),
    ("exhaust5", dict(deck=["IMPERVIOUS"] * 10, energy=10, actions=[["play", "IMPERVIOUS", 0]] * 5)),
    # the player's first debuff (Unsetting Lamp); an attack on a Vulnerable enemy (Paper Phrog)
    ("bash", dict(deck=["BASH"] * 6, actions=[["play", "BASH", 0]])),
    ("vulnerable_hit", dict(deck=["STRIKE_IRONCLAD"] * 6, monsters=[{"powers": {pid_index("POWER.VULNERABLE_POWER"): 2}}],
                            actions=[["play", "STRIKE_IRONCLAD", 0]])),
)


def relic_scenario(ident, with_relic, *, deck, encounter=BASE, actions=(), **kw):
    sc = {"relics": [ident.split(".", 1)[1]] if with_relic else [], "deck": list(deck), "encounter": encounter,
          "player_hp": 60, "player_max_hp": 80, "gold": 10, "actions": [list(a) for a in actions]}
    sc.update(kw)
    return sc


def relic_completeness(probe, ident, entry):
    ok = _explained(ident, entry, "P")
    scenarios = []
    for name, kw in RELIC_BATTERY:
        scenarios += [relic_scenario(ident, True, **kw), relic_scenario(ident, False, **kw)]
    try:
        results = probe.run(*scenarios)
    except Skip as e:
        return [("setup", "-", str(e), None, None)]
    found = []
    for (name, _), w, wo in zip(RELIC_BATTERY, results[0::2], results[1::2]):
        # Every step, not only the last: a turn-3 block or a drawn card can be gone again by the end.
        seen = set()
        for step, (sw, swo) in enumerate(zip(w, wo)):
            if step and sw["ok"] != swo["ok"]:
                # A relic that changes energy or the hand changes which later plays are possible.
                if ("P", "action_refused") not in ok and not ({("P", "energy"), ("P", "cards")} & ok):
                    found.append((name, "P", "action_refused", "", f"step {step}"))
                break
            a, b = _channels(sw), _channels(swo)
            # The combat ended differently (a monster or the player died) for an explained reason.
            if a[("M", "status")][1] != b[("M", "status")][1] and ({("M", "status"), ("P", "hp")} & ok):
                break
            for key in sorted(set(a) | set(b), key=str):
                va, vb = a.get(key, 0), b.get(key, 0)
                if va == vb or key in seen:
                    continue
                side, chan = key
                if key in ok or (chan.startswith("pow:") and (side, "*") in ok):
                    continue
                seen.add(key)
                if chan == "cards":
                    fmt = lambda c: {"/".join(str(x) for x in k if x not in (False, 0)): n for k, n in c.items()}
                    va, vb = fmt(va - vb), fmt(vb - va)
                found.append((f"{name}@{step}", side, chan, vb, va))
    return found


_RELIC_RUNS = {}


def _relic_runs(probe, ident):
    """{scenario name: (steps with the relic, steps without)} for the relic battery (cached)."""
    if ident not in _RELIC_RUNS:
        scenarios = []
        for name, kw in RELIC_BATTERY:
            scenarios += [relic_scenario(ident, True, **kw), relic_scenario(ident, False, **kw)]
        res = probe.run(*scenarios)
        _RELIC_RUNS[ident] = {name: (w, wo) for (name, _), w, wo in zip(RELIC_BATTERY, res[0::2], res[1::2])}
    return _RELIC_RUNS[ident]


# Conditions every battery scenario satisfies (10 gold, no other relic).
_SATISFIED = {"gold_at_least": lambda v: v <= 10}


# Quantities that stay once changed (HP, powers, gold): a clause is checked by what it adds at its turn.
_PERSISTENT = {"heal", "lose_hp", "lose_gold", "deal_damage", "apply_power"}


def _relic_measure(cl, a, b):
    do, n = cl["do"], cl["amount"]["const"]
    if do == "gain_block":
        return a["player"]["block"] - b["player"]["block"]
    if do in ("gain_energy", "max_energy"):
        return a["player"]["energy"] - b["player"]["energy"]
    if do == "lose_energy":
        return b["player"]["energy"] - a["player"]["energy"]
    if do == "heal":
        return a["player"]["hp"] - b["player"]["hp"]
    if do == "lose_hp":
        return b["player"]["hp"] - a["player"]["hp"]
    if do in ("hand_draw_add", "draw"):
        return len(a["hand"]) - len(b["hand"])
    if do == "lose_gold":
        return b["gold"] - a["gold"]
    if do == "deal_damage" and cl["to"] == "all_enemies":
        hp = lambda snap: sum(m["hp"] for m in snap["monsters"] if m["alive"])
        return hp(b) - hp(a)
    if do == "apply_power":
        key = pid_index(cl["ref"])
        if cl["to"] == "self":
            return a["player"]["powers"].get(key, 0) - b["player"]["powers"].get(key, 0)
        if cl["to"] == "all_enemies":
            return mon(a)["powers"].get(key, 0) - mon(b)["powers"].get(key, 0)
        raise Skip("apply_power target")
    raise Skip("no value check for " + do)


def relic_value(probe, ident, cl):
    """Numeric check of a simple relic clause from the battery: what the relic adds at the turn the
    clause names (turn 1 = "start" after setup; turns 2 and 3 = "three_turns" after 1 / 2 ends).
    Per-turn quantities (block, energy, hand) are compared directly; lasting ones (HP, powers, gold)
    by their increase since the previous turn, so a turn-1 effect is not mistaken for a turn-2 one."""
    cond = dict(cl.get("if", {}))
    turn = cond.pop("turn_is", None)
    for k, v in list(cond.items()):
        if k in _SATISFIED and _SATISFIED[k](v):
            cond.pop(k)
    if cond:
        raise Skip("conditional relic clause: --completeness only")
    when, do = cl["when"], cl["do"]
    if when == "enemy_died":                  # kill_one: one of two Nibbits dies to the first Strike
        w, wo = _relic_runs(probe, ident)["kill_one"]
        got = _relic_measure(cl, w[1], wo[1])
        return expect(got == cl["amount"]["const"], f"{do} when an enemy dies {got:+}; card says {cl['amount']['const']:+}")
    if when == "passive" and do == "max_energy":
        turns = [turn or 2]       # turn 2: turn-1 effects of the same relic (Whispering Earring's autoplay) are over
    elif when == "passive" and do == "hand_draw_add":
        turns = [turn or 1]
    elif when == "combat_start":
        turns = [1]
    elif when in ("turn_start", "turn_start_before_draw", "block_cleared"):
        turns = [turn] if turn else [1, 2]        # every turn: checked on turns 1 and 2
    else:
        raise Skip("relic clause timing without a value check")
    n = cl["amount"]["const"]
    results = []
    for t in turns:
        if t not in (1, 2, 3):
            raise Skip(f"turn {t}")
        w, wo = _relic_runs(probe, ident)["start" if t == 1 else "three_turns"]
        step = 0 if t == 1 else t - 1
        a, b = w[step], wo[step]
        if a["pending"]:
            raise Skip("the relic is waiting for a player choice at that point (e.g. pick a card to exhaust)")
        got = _relic_measure(cl, a, b)
        if do in _PERSISTENT and t > 1:
            got -= _relic_measure(cl, w[step - 1], wo[step - 1])
        results.append((t, got))
    if turn:                                   # a turn-limited clause adds nothing on the other turns
        for t in (1, 2, 3):
            if t != turn and do in _PERSISTENT | {"gain_energy", "gain_block"} and when != "passive":
                w, wo = _relic_runs(probe, ident)["start" if t == 1 else "three_turns"]
                step = 0 if t == 1 else t - 1
                got = _relic_measure(cl, w[step], wo[step])
                if do in _PERSISTENT and t > 1:
                    got -= _relic_measure(cl, w[step - 1], wo[step - 1])
                results.append((t, got))
    # On the other turns a turn-limited relic must not fire again: less than one more trigger is allowed
    # (Vulnerable ticking down, block kept by Blur are the applied power's own doing).
    bad = [(t, g) for t, g in results if (g != n if (not turn or t == turn) else g >= n)]
    detail = ", ".join(f"turn {t}: {g:+}" for t, g in results) + f"; card says {n:+}" + (f" on turn {turn}" if turn else "")
    return expect(not bad, f"{do} " + detail)


# ---------------------------------------------------------------- run level (DEVLOG 79)
# Out-of-combat relics: the probe's run mode starts from a deck at 60 / 80 HP and 100 gold, the relic is
# obtained through RunContext::add_relic (its pickup effect included; open choices are resolved by taking
# the first cards, rewards are left), then the run goes through combats, a rest site, a shop and so on.

RUN_DECK = MIX
ELITE, BOSS = "SETUP_DECIMILLIPEDE_ELITE", BASE
REST_HEAL = 3          # RunActionType::REST_HEAL
BUY_CARD = 7           # RunActionType::BUY_CARD
REST_CLONE = 28        # RunActionType::REST_CLONE (Pael's Growth)


def _fights(n, enc=ATTACKER, kind="monster"):
    return [a for _ in range(n) for a in (["combat", enc, kind], ["kill"], ["resolve"])]


TAKE_GOLD, OPEN_CARD_REWARD, COLLECT = 15, 18, 13
LOW = {"player_hp": 20}  # a rest heal (24) plus a relic's bonus stays under the cap

RUN_BATTERY = (
    ("obtain", []),
    ("monster", [["combat", ATTACKER, "monster"], ["kill"], ["resolve"]]),
    ("elite", [["combat", ELITE, "elite"], ["kill"], ["resolve"]]),
    ("boss", [["combat", BOSS, "boss"], ["kill"], ["resolve"]]),
    ("six_fights", _fights(6)),
    ("five_elites", _fights(5, ELITE, "elite")),
    ("rest", [["enter", "REST"], ["run", REST_HEAL, 0], ["resolve"]], LOW),
    ("shop", [["enter", "SHOP"], ["run", BUY_CARD, 0], ["resolve"]]),
    ("treasure", [["enter", "TREASURE"], ["run", COLLECT, 0]]),      # open the chest: its relic and gold show
    ("unknown", [["enter", "UNKNOWN"]]),
    # DEVLOG 79 (second pass): a fight after a rest site, a gold reward taken, a card reward opened,
    # a turn ended before the kill (ethereal cards, end-of-turn relics)
    ("rest_fight", [["enter", "REST"], ["run", REST_HEAL, 0], ["resolve"], ["combat", ATTACKER, "monster"], ["kill"],
                    ["resolve"]], LOW),
    ("gold", [["combat", ATTACKER, "monster"], ["kill"], ["run", TAKE_GOLD, 0], ["resolve"]]),
    ("card_reward", [["combat", ATTACKER, "monster"], ["kill"], ["run", OPEN_CARD_REWARD, 0], ["resolve"]]),
    ("end_turn", [["combat", ATTACKER, "monster"], ["end"], ["kill"], ["resolve"]]),
)
RUN_BATTERY = tuple(b if len(b) == 3 else b + ({},) for b in RUN_BATTERY)


def run_scenario(ident, with_relic, actions, **kw):
    me = ident.split(".", 1)[1]
    pre = [["obtain", me], ["resolve"]] if with_relic else [["resolve"], ["resolve"]]
    # The starter relic is there (Touch of Orobas replaces it), placed directly in both runs.
    sc = {"mode": "run", "deck": list(RUN_DECK), "player_hp": 60, "player_max_hp": 80, "gold": 100,
          "relics": [] if me == "BURNING_BLOOD" else ["BURNING_BLOOD"],
          "potions": ["BlockPotion"], "actions": pre + [list(a) for a in actions]}
    sc.update(kw)
    return sc


def _run_channels(snap, ident):
    """Run-level quantities.  Random content (which cards a reward or shop offers) is summarised by
    counts and discount, so a relic that used a random stream at pickup does not show up everywhere."""
    from collections import Counter
    me = ident.split(".", 1)[1]
    ch = {("R", k): snap[k] for k in ("hp", "maxHp", "gold", "potionSlots", "screen")}
    ch[("R", "deck")] = Counter((c["key"], c["up"], c["ench"], c["enchAmt"]) for c in snap["deck"])
    ch[("R", "potions")] = sum(1 for p in snap["potions"] if p)
    ch[("R", "relics")] = Counter((r["key"], r["wax"], r["melted"]) for r in snap["relics"] if r["key"] != me)
    rw = snap["rewards"]
    ch[("R", "rw_gold")] = rw["gold"] + sum(rw["extraGold"])
    ch[("R", "rw_potions")] = len(rw["potions"])
    ch[("R", "rw_relics")] = (len(rw["relics"]), sum(r["wax"] for r in rw["relics"]))
    ch[("R", "rw_cards")] = tuple(len(r) for r in rw["cards"]) + (len(rw["special"]), rw["removals"])
    cards = [c for r in rw["cards"] for c in r]
    ch[("R", "rw_up")] = sum(c["up"] for c in cards)
    ch[("R", "rw_ench")] = tuple(sorted(c["ench"] for c in cards if c["ench"]))
    ch[("R", "grid")] = (snap["grid"]["kind"], snap["grid"]["min"], snap["grid"]["max"])
    ch[("R", "actions")] = tuple(sorted({a[0] for a in snap["actions"]}))
    shop = snap["shop"]
    base = sum(x.get("base", 0) for x in shop)
    ch[("R", "shop")] = (len(shop), sum(x["sold"] for x in shop), round(sum(x["price"] for x in shop) / base, 2) if base else 0)
    b = snap.get("battle")
    if b:                                   # combat start: only what the deck order cannot change
        bc = _channels(b)
        for key in (("P", "hp"), ("P", "maxHp"), ("P", "energy"), ("M", "hp"), ("M", "status"), ("P", "cards")):
            ch[("B",) + key] = bc[key]
        for key, v in bc.items():
            if key[1].startswith("pow:"):
                ch[("B",) + key] = v
    return ch


_ALL = "*"
RUN_EXPLAINS = {
    "heal": {"hp"}, "lose_hp": {"hp"}, "gain_max_hp": {"maxHp", "hp"}, "lose_max_hp": {"maxHp", "hp"},
    "gain_gold": {"gold", "actions"}, "lose_gold": {"gold", "actions"}, "gold_gain_mult": {"gold", "rw_gold", "actions"},
    "add_card": {"deck"}, "generate_card": {"deck"}, "transform_card": {"deck"}, "copy_to_deck": {"deck"},
    "return_removed_card": {"deck"}, "remove_card": {"deck"},
    "upgrade_card": {"deck", "rw_up"}, "enchant_card": {"deck", "rw_ench"},
    "offer_relic": {"rw_relics", "screen", "actions"}, "offer_card_reward": {"rw_cards", "screen", "actions"},
    "offer_potion": {"rw_potions", "screen", "actions"}, "add_gold_reward": {"rw_gold", "actions"},
    "force_potion_reward": {"rw_potions", "actions", "rw_gold"},   # skips the drop roll: later rolls move
    "extra_card_option": {"rw_cards"}, "reroll_card_reward": {"actions"},
    "card_pool_add": set(), "add_sacrifice_option": {"actions"},
    "gain_potion_slots": {"potionSlots", "potions", "actions"}, "gain_potion": {"potions", "actions"},
    "block_potion_gain": {"potions", "rw_potions", "actions"},
    "gain_relic": {_ALL}, "replace_relic": {"relics"}, "melt_wax_relic": {"relics"},
    "rest_option_add": {"actions", "hp", "deck", "grid", "screen"}, "rest_extra_option": {"actions", "screen"},
    "rest_heal_add": {"hp"}, "price_mult": {"shop", "gold", "actions"}, "restock_shop": {"shop"}, "buy_everything": {_ALL},
    "skip_treasure": {"screen", "actions", "rw_relics", "relics", "gold"},     # the chest's relic and gold
    "free_travel": {_ALL}, "golden_path_map": {_ALL}, "mark_rooms": set(), "room_types_remove": {_ALL},
    "unknown_rooms_are_events": {_ALL},
}
# Choices a clause opens: a card grid, a reward screen.
_CHOICE = ("player_chooses", "choose_any", "choose_from")


def _run_explained(ident, entry):
    ok = set()
    battle = _explained(ident, entry, "P")
    ok |= {("B",) + k for k in battle}
    for cl in entry["clauses"]:
        chans = RUN_EXPLAINS.get(cl["do"], set())
        if _ALL in chans:
            return None                                   # anything may change
        ok |= {("R", c) for c in chans}
        if any(k in cl.get("if", {}) for k in _CHOICE) or cl["do"] in ("remove_card", "transform_card",
                                                                         "enchant_card", "upgrade_card"):
            ok |= {("R", "grid"), ("R", "actions"), ("R", "screen")}
        if cl["do"] in ("heal", "lose_hp", "gain_max_hp", "lose_max_hp", "rest_heal_add"):
            ok |= {("B", "P", "hp"), ("B", "P", "maxHp")}
        if cl["do"] in ("max_energy", "gain_energy", "lose_energy"):
            ok.add(("B", "P", "energy"))
        if cl["do"] in ("set_enemy_hp", "deal_damage"):
            ok |= {("B", "M", "hp"), ("B", "M", "status")}
    if ("R", "deck") in ok:                     # a different deck: other draws in a combat, other heals at rest
        ok |= {("R", "rw_up")} if any(cl["do"] == "upgrade_card" for cl in entry["clauses"]) else set()
    return ok


# An explained difference in these makes later combats, rewards and shops differ for that reason alone
# (other draws, other random numbers); from then on only the structural channels are compared.
_DIVERGE = {"deck", "rw_cards", "rw_relics", "rw_potions", "rw_gold", "rw_up", "rw_ench", "shop", "relics", "potions",
            "gold", "screen", "actions", "grid"}
_STRUCTURAL = {"maxHp", "potionSlots", "relics", "grid"}


# Times outside a combat; a relic with any other clause changes how a combat goes.
RUN_WHENS = {"obtained", "card_reward_created", "rewards_created", "shop_created", "rest_site", "rest_heal",
             "room_entered", "card_reward_sacrificed", "item_purchased", "combat_won", "card_added_to_deck",
             "gold_gained"}
RUN_PASSIVE = {"gold_gain_mult", "price_mult", "block_potion_gain", "room_types_remove", "unknown_rooms_are_events",
               "free_travel"}


def _acts_in_combat(entry):
    return any(cl["when"] not in RUN_WHENS and not (cl["when"] == "passive" and cl["do"] in RUN_PASSIVE)
               for cl in entry["clauses"])


def run_completeness(probe, ident, entry):
    ok = _run_explained(ident, entry)
    if ok is None:
        return []
    in_combat = _acts_in_combat(entry)
    scenarios = []
    for name, acts, kw in RUN_BATTERY:
        scenarios += [run_scenario(ident, True, acts, **kw), run_scenario(ident, False, acts, **kw)]
    try:
        results = probe.run(*scenarios)
    except Skip as e:
        return [("run:setup", "-", str(e), None, None)]
    found = []
    for (name, acts, _), w, wo in zip(RUN_BATTERY, results[0::2], results[1::2]):
        ops = [None, "obtain", "resolve"] + [a[0] for a in acts]       # the action before each snapshot
        seen = set()
        diverged = False
        for step, (sw, swo) in enumerate(zip(w, wo)):
            a, b = _run_channels(sw, ident), _run_channels(swo, ident)
            keys = sorted(set(a) | set(b), key=str)
            if in_combat and ops[step] == "kill":
                # The fight went differently because of the relic's combat clauses (checked by the combat
                # battery): HP after it, a death, and the rewards and random streams that follow differ.
                diverged = True
            if diverged:            # after an explained change of the deck or of a random stream: structure only
                keys = [k for k in keys if k[0] == "R" and k[1] in _STRUCTURAL]
            for key in keys:
                va, vb = a.get(key, 0), b.get(key, 0)
                if va == vb or key in seen:
                    continue
                if key in ok:
                    diverged |= key[0] == "R" and key[1] in _DIVERGE
                    continue
                if key[0] == "B" and key[2].startswith("pow:") and ("B", key[1], "*") in ok:
                    continue
                seen.add(key)
                if hasattr(va, "items"):
                    va, vb = ({"/".join(map(str, k)): n for k, n in d.items()} for d in (va - vb, vb - va))
                found.append((f"run:{name}@{step}", ".".join(key[:-1]), key[-1], vb, va))
    return found


ENCHANT = ["NONE", "SOWN", "VIGOROUS", "SWIFT", "GLAM", "CLONE", "SPIRAL", "STEADY", "NIMBLE", "INKY", "SLITHER",
           "PERFECT_FIT", "CORRUPTED", "SOULS_POWER", "SHARP", "IMBUED", "ADROIT", "MOMENTUM", "ROYALLY_APPROVED",
           "GOOPY", "INSTINCT", "TEZCATARAS_EMBER"]          # sim EnchantmentId order (common.h)
PUB_TO_SIM_CARD = {pub: sim[len("CARD."):] for sim, pub in CATALOG["simCardIds"].items() if pub}
_RUN_RUNS = {}


def _run_runs(probe, ident):
    """{scenario: (with, without)} for the run battery (cached).  Snapshot k + 3 follows action k."""
    if ident not in _RUN_RUNS:
        scenarios = []
        for name, acts, kw in RUN_BATTERY:
            scenarios += [run_scenario(ident, True, acts, **kw), run_scenario(ident, False, acts, **kw)]
        res = probe.run(*scenarios)
        _RUN_RUNS[ident] = {name: (w, wo) for (name, _, _), w, wo in zip(RUN_BATTERY, res[0::2], res[1::2])}
    return _RUN_RUNS[ident]


# Conditions a run scenario satisfies, or that only say how a choice is made (the probe takes the first cards).
_RUN_OK_IF = {"gains_block", "pile", "player_chooses", "random", "card_pool", "pct_of_max_hp", "result_upgraded", "card_type",
              "card_rarity", "card_tag", "enchantment", "enchant_amount", "card_is", "all_cards", "while_uses_left",
              "limited_uses", "relic_pool", "room_type", "unknown_room", "per_n_deck_cards", "no_unblocked_damage_this_combat"}
_ROOM = {"RestSite": "rest", "Shop": "shop", "Treasure": "treasure", "Monster": "monster", "Elite": "elite"}
_HP_DOS = ("gain_max_hp", "lose_max_hp", "heal", "lose_hp")
_DECK_DOS = ("add_card", "remove_card", "transform_card", "upgrade_card", "enchant_card", "generate_card", "copy_to_deck")


def _deck(snap):
    return collections.Counter((c["key"], c["up"], c["ench"], c["enchAmt"]) for c in snap["deck"])


def _hp_model(clauses, hp, mx):
    for c in clauses:
        n = c["amount"]["const"]
        if c["do"] == "gain_max_hp":
            mx, hp = mx + n, hp + n
        elif c["do"] == "lose_max_hp":
            mx, hp = mx - n, min(hp, mx - n)
        elif c["do"] == "heal":
            hp = min(mx, hp + (mx * n // 100 if c.get("if", {}).get("pct_of_max_hp") else n))
        elif c["do"] == "lose_hp":
            hp -= n
    return hp, mx


def run_value(probe, ident, entry, cl):
    """Numeric check of an out-of-combat relic clause on the run battery.  Clauses of the same moment
    and kind are checked together (two pickup heals, Large Capsule's two cards), as their sum is what
    the snapshot shows."""
    when, do, n = cl["when"], cl["do"], cl["amount"]["const"]
    cond = cl.get("if", {})
    bad = set(cond) - _RUN_OK_IF
    same = [c for c in entry["clauses"] if c["when"] == when]
    runs = _run_runs(probe, ident)
    if bad and when == "obtained":           # its own amount is not checked, the pickup's totals still are
        w, wo = runs["obtain"]
        rest = _obtained_totals(same, w[2], wo[2])
        if rest:
            return expect(False, "; ".join(rest))
    if bad:
        raise Skip("conditional run clause (" + ", ".join(sorted(bad)) + "): --completeness only")

    if when == "obtained":
        w, wo = runs["obtain"]
        a, b = w[2], wo[2]                       # after the pickup and its choices
        rest = _obtained_totals(same, a, b)      # everything else the pickup shows must add up too
        try:
            status, detail = _obtained_value(entry, cl, do, n, cond, same, a, b)
        except Skip as e:
            if not rest:
                raise
            status, detail = "pass", f"({e})"
        if rest:
            return expect(status == "pass" and not rest, detail + "; " + "; ".join(rest))
        return status, detail
    return _run_value_later(runs, when, do, n, cond)


def _obtained_totals(same, a, b):
    """What the catalog says the pickup does to HP, gold, potion slots, potions, deck size and relics,
    against the snapshot; returns the mismatches."""
    bad = []
    hp_group = [c for c in same if c["do"] in _HP_DOS]
    if not any(set(c.get("if", {})) - {"pct_of_max_hp"} for c in hp_group):
        hp, mx = _hp_model(hp_group, b["hp"], b["maxHp"])
        if (a["hp"], a["maxHp"]) != (hp, mx):
            bad.append(f"HP {a['hp']}/{a['maxHp']} but catalog {hp}/{mx}")
    gold = [c for c in same if c["do"] in ("gain_gold", "lose_gold")]
    if not any(set(c.get("if", {})) - {"all_gold"} for c in gold):
        want = sum(c["amount"]["const"] if c["do"] == "gain_gold" else
                   -(b["gold"] if c.get("if", {}).get("all_gold") else c["amount"]["const"]) for c in gold)
        if a["gold"] - b["gold"] != want:
            bad.append(f"gold {a['gold'] - b['gold']:+} but catalog {want:+}")
    slots = sum(c["amount"]["const"] for c in same if c["do"] == "gain_potion_slots")
    if a["potionSlots"] - b["potionSlots"] != slots:
        bad.append(f"potion slots {a['potionSlots'] - b['potionSlots']:+} but catalog {slots:+}")
    have = lambda s: sum(1 for x in s["potions"] if x)
    if not any(c["do"] in ("offer_potion", "fill_potion_slots") for c in same):
        want = min(sum(c["amount"]["const"] for c in same if c["do"] == "gain_potion"), a["potionSlots"] - have(b))
        if have(a) - have(b) != want:
            bad.append(f"potions {have(a) - have(b):+} but catalog {want:+}")
    if not any(c["do"] in ("generate_card", "copy_to_deck", "offer_card_reward") or
               (c["do"] in ("add_card", "remove_card") and set(c.get("if", {})) - _RUN_OK_IF) for c in same):
        size = len(a["deck"]) - len(b["deck"])
        want = sum(c["amount"]["const"] * {"add_card": 1, "remove_card": -1}.get(c["do"], 0) for c in same)
        if size != want:
            bad.append(f"deck size {size:+} but catalog {want:+}")
    if not any(c["do"] in ("offer_relic", "replace_relic") for c in same):
        rel = lambda s: len(s["relics"])
        want = 1 + sum(c["amount"]["const"] for c in same if c["do"] == "gain_relic")
        if rel(a) - rel(b) != want:
            bad.append(f"relics {rel(a) - rel(b):+} but catalog {want:+} (itself included)")
    return bad


def _obtained_value(entry, cl, do, n, cond, same, a, b):
    if True:
        if do in _HP_DOS:
            group = [c for c in same if c["do"] in _HP_DOS]
            if any(set(c.get("if", {})) - {"pct_of_max_hp"} for c in group):
                raise Skip("conditional HP clause")
            hp, mx = _hp_model(group, b["hp"], b["maxHp"])
            return expect((a["hp"], a["maxHp"]) == (hp, mx),
                          f"HP {b['hp']}/{b['maxHp']} -> {a['hp']}/{a['maxHp']}; catalog gives {hp}/{mx}")
        if do in ("gain_gold", "lose_gold"):
            want = sum((c["amount"]["const"] if c["do"] == "gain_gold" else
                        -(b["gold"] if c.get("if", {}).get("all_gold") else c["amount"]["const"]))
                       for c in same if c["do"] in ("gain_gold", "lose_gold"))
            return expect(a["gold"] - b["gold"] == want, f"gold {a['gold'] - b['gold']:+}; catalog {want:+}")
        if do == "gain_potion_slots":
            return expect(a["potionSlots"] - b["potionSlots"] == n, f"slots {a['potionSlots'] - b['potionSlots']:+}; catalog {n:+}")
        if do == "gain_potion":
            have = lambda s: sum(1 for x in s["potions"] if x)
            want = min(sum(c["amount"]["const"] for c in same if c["do"] == "gain_potion"), a["potionSlots"] - have(b))
            return expect(have(a) - have(b) == want, f"potions {have(a) - have(b):+}; catalog {want:+} (slots {a['potionSlots']})")
        if do in _DECK_DOS:
            da, db = _deck(a), _deck(b)
            size = sum(da.values()) - sum(db.values())
            notes = []
            want_size = sum(c["amount"]["const"] * {"add_card": 1, "remove_card": -1}.get(c["do"], 0) for c in same)
            if any(c["do"] in ("generate_card", "copy_to_deck") for c in same):
                want_size = None                 # card count of those depends on the choice
            if want_size is not None:
                notes.append(size == want_size)
            detail = f"deck size {size:+}" + (f" (catalog {want_size:+})" if want_size is not None else "")
            if do == "add_card" and cl.get("ref"):
                key = PUB_TO_SIM_CARD.get(cl["ref"], cl["ref"][len("CARD."):])
                cnt = lambda d: sum(v for k, v in d.items() if k[0] == key)
                want = sum(c["amount"]["const"] for c in same if c["do"] == "add_card" and c.get("ref") == cl["ref"])
                notes.append(cnt(da) - cnt(db) == want)
                detail += f"; {key} {cnt(da) - cnt(db):+} (catalog {want:+})"
            elif do == "upgrade_card":
                ups = lambda d: sum(v for k, v in d.items() if k[1])
                want = sum(c["amount"]["const"] for c in same if c["do"] == "upgrade_card")
                notes.append(ups(da) - ups(db) == want)
                detail += f"; upgraded {ups(da) - ups(db):+} (catalog {want:+})"
            elif do == "enchant_card":
                e = ENCHANT.index(cond["enchantment"])
                got = [(k, v) for k, v in da.items() if k[2] == e]
                cnt = sum(v for _, v in got)
                if cond.get("all_cards"):
                    notes.append(cnt >= 1 or not any(k[2] == 0 for k in db))
                    detail += f"; {cnt} cards {cond['enchantment']}"
                else:
                    notes.append(cnt == n)
                    detail += f"; {cnt} cards {cond['enchantment']} (catalog {n})"
                amt = {k[3] for k, _ in got}
                notes.append(not got or amt == {cond.get("enchant_amount", 1)})
                detail += f", amount {sorted(amt)}"
            elif do == "transform_card":
                gone = sum((db - da).values())
                if cond.get("all_cards"):
                    detail += f"; {gone} cards transformed (all that match)"
                else:
                    notes.append(gone == n)
                    detail += f"; {gone} transformed (catalog {n})"
                new = da - db
                if cl.get("ref"):
                    key = PUB_TO_SIM_CARD.get(cl["ref"], cl["ref"][len("CARD."):])
                    notes.append(all(k[0] == key for k in new))
                    detail += f" into {sorted({k[0] for k in new})}"
                if cond.get("result_upgraded"):
                    notes.append(all(k[1] for k in new))
                    detail += ", upgraded" if all(k[1] for k in new) else ", NOT upgraded"
            elif do in ("remove_card", "add_card"):
                pass
            else:
                raise Skip(f"no value check for obtained/{do}")
            return expect(all(notes), detail)
        if do == "gain_relic":
            return "pass", "relic count"         # checked by _obtained_totals
        raise Skip(f"no value check for obtained/{do}")


def _run_value_later(runs, when, do, n, cond):
    def delta(scen, step, field):
        w, wo = runs[scen]
        return (w[step][field] - w[step - 1][field]) - (wo[step][field] - wo[step - 1][field])

    if when == "combat_won" and do in ("heal", "gain_max_hp"):
        if set(cond) - {"room_type"}:
            raise Skip("conditional")
        scen = _ROOM.get(cond.get("room_type"), "monster")
        if do == "heal":
            got = delta(scen, 4, "hp")
        else:
            got = delta(scen, 4, "maxHp")
        return expect(got == n, f"{do} after the {scen} fight {got:+}; catalog {n:+}")
    if when == "room_entered" and do in ("heal", "gain_gold"):
        scen = "unknown" if cond.get("unknown_room") else _ROOM.get(cond.get("room_type"), "rest")
        want = n * (len(runs[scen][0][3]["deck"]) // cond["per_n_deck_cards"] if "per_n_deck_cards" in cond else 1)
        got = delta(scen, 3, "hp" if do == "heal" else "gold")
        return expect(got == want, f"{do} on entering {scen} {got:+}; catalog {want:+}")
    if when == "rest_heal" and do in ("rest_heal_add", "gain_max_hp"):
        got = delta("rest", 4, "hp" if do == "rest_heal_add" else "maxHp")
        return expect(got == n, f"{do} at the rest heal {got:+}; catalog {n:+}")
    if when == "passive" and do == "price_mult":
        w, wo = runs["shop"]
        ratio = lambda s: sum(x["price"] for x in s["shop"]) / max(1, sum(x["price"] for x in wo[3]["shop"]))
        got = ratio(w[3])
        return expect(abs(got - n) < 0.04, f"shop prices x{got:.3f}; catalog x{n}")
    if when == "passive" and do == "gold_gain_mult":
        w, wo = runs["gold"]
        gw, gwo = w[5]["gold"] - w[4]["gold"], wo[5]["gold"] - wo[4]["gold"]
        return expect(gwo > 0 and abs(gw - n * gwo) < 1, f"gold reward {gwo} -> {gw}; catalog x{n}")
    if when == "item_purchased" and do == "restock_shop":
        w, wo = runs["shop"]
        sold = lambda s: sum(x["sold"] for x in s["shop"])
        return expect(sold(wo[4]) == 1 and sold(w[4]) == 0, f"sold slots after a purchase {sold(wo[4])} -> {sold(w[4])}")
    if when == "card_reward_created" and do in ("upgrade_card", "enchant_card"):
        w, wo = runs["monster"]
        cards = [c for r in w[4]["rewards"]["cards"] for c in r]
        if not cards:
            raise Skip("no card reward")
        if do == "upgrade_card":
            k = sum(c["up"] for c in cards)
            want = len(cards) if cond.get("all_cards") else n
            return expect(k == want, f"{k} of {len(cards)} reward cards upgraded; catalog {want}")
        e = ENCHANT.index(cond["enchantment"])
        hit = [c for c in cards if c["ench"] == e]
        want = len(cards) if cond.get("all_cards") else n
        amt = {c["enchAmt"] for c in hit}
        if {"gains_block", "card_type", "card_tag"} & set(cond):     # only the cards the enchantment fits
            return expect(len(hit) <= want and amt <= {cond.get("enchant_amount", 1)},
                          f"{len(hit)} of {len(cards)} reward cards {cond['enchantment']} {sorted(amt)} (eligible ones only)")
        return expect(len(hit) == want and amt <= {cond.get("enchant_amount", 1)},
                      f"{len(hit)} of {len(cards)} reward cards {cond['enchantment']} {sorted(amt)}; catalog {want}")
    raise Skip("run clause without a value check")


RUN_VALUE_WHENS = RUN_WHENS - {"card_added_to_deck", "gold_gained"}


# ---------------------------------------------------------------- potions (DEVLOG 80)
# A potion is checked like a relic: the same combat (or run) twice, once using the potion first ("settle"
# resolves any choice it opens by taking the first option), once with an empty belt, and every visible
# difference must be explained by its clauses.
import re as _re
POTION_KEY = dict(_re.findall(r'\{PotionId::(\w+), "(\w+)"', (REPO / "sim/include/sts2/potions_generated.inc").read_text()))
_POTION_DEF = {k: line for k, line in _re.findall(r'\{PotionId::(\w+), (.*)\}', (REPO / "sim/include/sts2/potions_generated.inc").read_text())}


def _potion(ident):
    name = ident.split(".", 1)[1]
    key = POTION_KEY.get(name) or POTION_KEY.get(name.replace("_A_", "_A"))
    if not key:
        raise Skip(f"{ident}: no simulator potion")
    line = _POTION_DEF.get(name) or _POTION_DEF.get(name.replace("_A_", "_A"))
    return key, "AUTOMATIC" in line, "ANY_ENEMY" in line


def potion_scenarios(ident, kw):
    key, automatic, enemy = _potion(ident)
    kw = dict(kw)
    acts = [list(a) for a in kw.pop("actions", ())]
    use = [["settle"], ["settle"]] if automatic else [["potion", 0, 0], ["settle"]]
    w = relic_scenario("RELIC.NONE", False, actions=use + acts, potions=[key], **kw)
    wo = relic_scenario("RELIC.NONE", False, actions=[["settle"], ["settle"]] + acts, potions=[], **kw)
    return w, wo


POTION_BATTERY = tuple(b for b in RELIC_BATTERY if b[0] not in ("potion", "counter9", "counter3")) + (
    ("has_block", dict(deck=MIX, player_block=5)),                                  # Fortifier
    ("discard_pile", dict(deck=MIX, discard=["INFLAME", "STRIKE_IRONCLAD"])),       # Liquid Memories
)


def potion_completeness(probe, ident, entry):
    ok = _explained(ident, entry, "P")
    automatic = _potion(ident)[1]
    scenarios = []
    for name, kw in POTION_BATTERY:
        scenarios += list(potion_scenarios(ident, kw))
    results = probe.run(*scenarios)
    found = []
    for (name, _), w, wo in zip(POTION_BATTERY, results[0::2], results[1::2]):
        seen = set()
        for step, (sw, swo) in enumerate(zip(w, wo)):
            if step and sw["ok"] != swo["ok"]:
                if ("P", "action_refused") not in ok and not ({("P", "energy"), ("P", "cards")} & ok):
                    found.append((name, "P", "action_refused", "", f"step {step}"))
                break
            a, b = _channels(sw), _channels(swo)
            if step == 0 or automatic:       # the belt before use (or an unused automatic potion) is the potion itself
                a.pop(("P", "potions")), b.pop(("P", "potions"))
            if a[("M", "status")][1] != b[("M", "status")][1] and ({("M", "status"), ("P", "hp")} & ok):
                break
            for key in sorted(set(a) | set(b), key=str):
                va, vb = a.get(key, 0), b.get(key, 0)
                if va == vb or key in seen:
                    continue
                side, chan = key
                if key in ok or (chan.startswith("pow:") and (side, "*") in ok):
                    continue
                seen.add(key)
                if chan == "cards":
                    fmt = lambda c: {"/".join(str(x) for x in k if x not in (False, 0)): n for k, n in c.items()}
                    va, vb = fmt(va - vb), fmt(vb - va)
                found.append((f"{name}@{step}", side, chan, vb, va))
    return found + potion_run_completeness(probe, ident, entry)


USE_POTION = 14
_ANYTIME = {"heal", "gain_max_hp", "fill_potion_slots", "gain_gold"}


def potion_run_completeness(probe, ident, entry):
    """Out of combat: use it on the map and in a shop (a potion that cannot be used there must change nothing)."""
    key, automatic, _ = _potion(ident)
    if automatic:
        return []
    ok = _run_explained(ident, entry) or set()
    ok |= {("R", "potions"), ("R", "actions")}
    found = []
    for name, pre in (("map", []), ("shop", [["enter", "SHOP"]])):
        base = {"mode": "run", "deck": list(RUN_DECK), "player_hp": 60, "player_max_hp": 80, "gold": 100,
                "relics": ["BURNING_BLOOD"], "potions": [key]}
        w, wo = probe.run(dict(base, actions=pre + [["run", USE_POTION, 0]]), dict(base, actions=pre + [["resolve"]]))
        a, b = _run_channels(w[-1], ident), _run_channels(wo[-1], ident)
        for k in sorted(set(a) | set(b), key=str):
            if a.get(k, 0) != b.get(k, 0) and k not in ok:
                found.append((f"run:{name}", ".".join(k[:-1]), k[-1], b.get(k), a.get(k)))
    return found


_POTION_RUNS = {}


def potion_value(probe, ident, entry, cl):
    cond = dict(cl.get("if", {}))
    cond.pop("pct_of_max_hp", None)
    cond.pop("in_combat", None)             # the check runs in a combat
    if cond:
        raise Skip("conditional potion clause: --completeness only")
    if cl["when"] != "on_use":
        raise Skip("potion clause timing without a value check")
    if ident not in _POTION_RUNS:
        _POTION_RUNS[ident] = probe.run(*potion_scenarios(ident, dict(deck=MIX)))
    w, wo = _POTION_RUNS[ident]
    a, b = w[1], wo[1]
    do, n = cl["do"], cl["amount"]["const"]
    pa, pb = a["player"], b["player"]
    if do == "gain_block":
        got = pa["block"] - pb["block"]
    elif do == "heal":
        want = min(pb["maxHp"], pb["hp"] + (pb["maxHp"] * n // 100 if cl.get("if", {}).get("pct_of_max_hp") else n)) - pb["hp"]
        got = pa["hp"] - pb["hp"]
        return expect(got == want, f"heal {got:+}; catalog {want:+}")
    elif do == "gain_max_hp":
        got = pa["maxHp"] - pb["maxHp"]
    elif do == "gain_energy":
        got = pa["energy"] - pb["energy"]
    elif do == "draw":
        # what the potion drew: up to the hand limit of 10 and what is left to draw, after it emptied or returned
        # the hand (Glowwater, Bottled Potential)
        empties = any(c["do"] in ("hand_to_draw_pile", "exhaust_cards") and c.get("if", {}).get("pile") == "hand"
                      for c in entry["clauses"])
        returns = any(c["do"] == "hand_to_draw_pile" for c in entry["clauses"])
        base = 0 if empties else len(b["hand"])
        pile = len(b["draw"]) + len(b["discard"]) + (len(b["hand"]) if returns else 0)
        want = min(n, 10 - base, pile)
        got = len(a["hand"]) - base
        return expect(got == want, f"hand after {len(a['hand'])}: drew {got}; catalog {n} -> {want} (hand limit / pile)")
    elif do == "deal_damage" and cl["to"] in ("opponent", "all_enemies"):
        hp = lambda snap: sum(m["hp"] for m in snap["monsters"] if m["alive"])
        got = hp(b) - hp(a)
    elif do == "deal_damage" and cl["to"] == "self":
        got = pb["hp"] - pa["hp"]
    elif do == "apply_power":
        side = (lambda snap: snap["player"]) if cl["to"] == "self" else mon
        k = pid_index(cl["ref"])
        got = side(a)["powers"].get(k, 0) - side(b)["powers"].get(k, 0)
        under = [c for c in EFFECTS["entries"].get(cl["ref"], {}).get("clauses", ())
                 if c["when"] == "self_applied" and c["do"] == "apply_power"]
        if got != n and under:               # a temporary wrapper the sim keeps as plain Strength / Dexterity
            u = under[0]
            k2 = pid_index(u["ref"])
            want = n * u["amount"]["stacks"]
            got2 = side(a)["powers"].get(k2, 0) - side(b)["powers"].get(k2, 0)
            return expect(got2 == want, f"{short(u['ref'])} {got2:+}; catalog {cl['ref']} {n} -> {want:+}")
    else:
        raise Skip("no value check for potion " + do)
    return expect(got == n, f"{do} {got:+}; catalog {n:+}")


# ---------------------------------------------------------------- cards (DEVLOG 81)
# One fixed battery of explicit combat states.  "With": the card sits first in hand and is played
# (then any choice it opens is settled); "without": an effect-free Wound holds its place and
# nothing is played.  A second battery only holds the card (unplayable curses, in-hand passives,
# turn-end-in-hand damage) and ends the turn.  What the card itself does by being played -- energy
# spent, leaving the hand -- is taken out; everything else must be explained by its clauses.
SUB = "WOUND"
ALT = "IRON_WAVE"                  # stands in for a filler that is the card under test
C_HAND = ["STRIKE_IRONCLAD", "DEFEND_IRONCLAD", "BASH", "INFLAME"]
C_DRAW = ["STRIKE_IRONCLAD", "DEFEND_IRONCLAD", "POMMEL_STRIKE", "SHRUG_IT_OFF", "IMPERVIOUS", "INFLAME",
          "TWIN_STRIKE", "ANGER", "STRIKE_IRONCLAD", "DEFEND_IRONCLAD", "STRIKE_IRONCLAD", "DEFEND_IRONCLAD",
          "STRIKE_IRONCLAD", "DEFEND_IRONCLAD", "HEADBUTT", "TRUE_GRIT"]   # two turns of draws without a reshuffle
C_DISCARD = ["STRIKE_IRONCLAD", "INFLAME", "DEFEND_IRONCLAD"]
_VULN = lambda: pid_index("POWER.VULNERABLE_POWER")
CARD_BATTERY = (
    ("basic", {}),
    ("end_turn", dict(encounter=ATTACKER, post=[["end"]])),
    ("two_turns", dict(encounter=ATTACKER, post=[["end"], ["end"]])),
    ("vulnerable", dict(monsters=[{"powers": {"VULN": 2}}])),
    ("pair", dict(encounter=PAIR)),
    ("has_block", dict(player_block=10)),
    ("exhausted", dict(exhaust=["STRIKE_IRONCLAD"] * 4)),
    ("kill", dict(monsters=[{"hp": 1}])),
    ("hurt", dict(hand=["BLOODLETTING"] + C_HAND, pre=[["play", "BLOODLETTING", 0]])),
    ("no_attacks", dict(hand=["DEFEND_IRONCLAD", "INFLAME"])),
    ("alone", dict(hand=[])),
    ("upgraded", dict(upgraded=True)),
    ("strength", dict(player_powers={"STR": 3})),
    ("empty_draw", dict(draw=[])),
    # a card exhausted earlier this turn (Evil Eye): Burning Pact exhausts the first hand card, the card is last
    ("exhausted_turn", dict(hand=["BURNING_PACT"] + C_HAND, where="hand_end",
                            pre=[["play", "BURNING_PACT", 0], ["settle"]])),
)
HOLD_BATTERY = (
    ("hold_end", dict(encounter=ATTACKER, post=[["end"]])),
    ("hold_cards", dict(hand=["STRIKE_IRONCLAD"] * 3 + ["DEFEND_IRONCLAD"] * 3,
                        post=[["play", "STRIKE_IRONCLAD", 0]] * 3 + [["play", "DEFEND_IRONCLAD", 0]] * 3)),
    ("drawn", dict(where="draw", draw=["STRIKE_IRONCLAD", "DEFEND_IRONCLAD"], post=[["end"]])),
    # exhausted by another card (Drum of Battle): Burning Pact's choice takes the first hand card, this one
    ("exhausted_by", dict(hand=["BURNING_PACT"] + C_HAND, post=[["play", "BURNING_PACT", 0], ["settle"]])),
)
_ALIASES = {"VULN": "POWER.VULNERABLE_POWER", "STR": "POWER.STRENGTH_POWER"}


def _powers(d):
    return {pid_index(_ALIASES[k]): v for k, v in d.items()}


def card_scenario(key, with_card, kw, play):
    kw = json.loads(json.dumps(kw))
    swap = lambda pile: [ALT if x == key else x for x in pile]
    hand, draw = swap(kw.pop("hand", C_HAND)), swap(kw.pop("draw", C_DRAW))
    discard = swap(kw.pop("discard", C_DISCARD))
    pre, post = kw.pop("pre", []), kw.pop("post", [])
    pre, post = ([[ALT if x == key else x for x in a] for a in acts] for acts in (pre, post))
    me = (key + "+" if kw.pop("upgraded", False) else key) if with_card else _sub(key)
    where = kw.pop("where", "hand")
    if where == "hand":
        hand = [me] + hand
    elif where == "hand_end":
        hand = hand + [me]
    else:
        draw = draw + [me]             # the end of the list is the top of the draw pile
    acts = pre + ([["play", key, 0]] if with_card and play else [["settle"]]) + [["settle"], ["settle"]] + post
    sc = {"encounter": BASE, "hand": hand, "draw": draw, "discard": discard, "energy": 10, "player_hp": 60,
          "player_max_hp": 80, "gold": 50, "actions": acts}
    if "player_powers" in kw:
        kw["player_powers"] = _powers(kw["player_powers"])
    for m in kw.get("monsters", ()):
        if "powers" in m:
            m["powers"] = _powers(m["powers"])
    sc.update(kw)
    return sc


def _sub(key):
    return "SOOT" if key == SUB else SUB


def _card_channels(snap, key, spent, is_with):
    ch = _channels(snap)
    cards = ch[("P", "cards")]
    n = sum(v for k, v in cards.items() if k[1] == key)
    for k in [k for k in cards if k[1] in (key, _sub(key))]:
        del cards[k]
    ch[("P", "copies")] = max(n - 1, 0) if is_with else n
    mine = lambda c: c["key"] in (key, _sub(key))
    ch[("P", "playable")] = tuple(sorted(snap["hand"][i]["key"] for i in snap["playable"] if not mine(snap["hand"][i])))
    ch[("P", "costs")] = tuple(sorted(c["cost"] for c in snap["hand"] if not mine(c)))
    ch[("P", "upgrades")] = sum(c["up"] and not c["dampened"] and not mine(c)
                                for pile in ("hand", "draw", "discard", "exhaust") for c in snap[pile])
    if spent is None:
        ch.pop(("P", "energy"))
    else:
        ch[("P", "energy")] += spent
    return ch


_CARD_RUNS = {}


def _card_runs(probe, ident):
    """{scenario: (with steps, without steps, play step index)} for both batteries (cached)."""
    if ident not in _CARD_RUNS:
        key = SIM_CARD.get(ident)
        if key is None:
            raise Skip("card has no simulator id")
        names, scenarios = [], []
        for battery, play in ((CARD_BATTERY, True), (HOLD_BATTERY, False)):
            for name, kw in battery:
                names.append((name, kw, play))
                scenarios += [card_scenario(key, True, kw, play), card_scenario(key, False, kw, play)]
        res = probe.run(*scenarios)
        _CARD_RUNS[ident] = {name: (w, wo, len(kw.get("pre", ())) + 1, play, kw)
                             for (name, kw, play), w, wo in zip(names, res[0::2], res[1::2])}
    return _CARD_RUNS[ident]


_COPIES = {"add_card", "add_copy_to_hand", "generate_card", "transform_card"}
_CARD_EXPLAINS = {
    "move_to_draw_pile": {"own": {"cards", "playable"}}, "result_to_draw_top": {"own": {"cards"}},
    "cost_set": {"own": {"costs", "energy", "playable"}}, "stun": {"own": {"status"}, "opp": {"hp", "block", "*", "cards"}},
    "die": {"own": {"status", "hp"}, "opp": {"status"}}, "block_other_cards": {"own": {"playable", "action_refused"}},
    "playable_only_if": {"own": {"playable"}}, "this_card_damage_add": {}, "replay_add": {}, "increase_self": {},
    "transform_card": {"own": {"cards", "playable", "upgrades", "costs", "action_refused"}},   # Entropy asks first
}
EXPLAINS.update(_CARD_EXPLAINS)


def card_completeness(probe, ident, entry):
    key = SIM_CARD.get(ident)
    if key is None:
        return [("setup", "-", "card has no simulator id", None, None)]
    if entry["clauses"] and all(c["when"] == "chosen" for c in entry["clauses"]):
        return []                      # Knowledge Demon's offers: chosen on a screen, never in a pile
    ok = _explained(ident, entry, "P")
    if any(c["do"] in _COPIES for c in entry["clauses"]):
        ok.add(("P", "copies"))
    try:
        runs = _card_runs(probe, ident)
    except Skip as e:
        return [("setup", "-", str(e), None, None)]
    found = []
    gates = {"playable_only_if", "block_other_cards", "limit_cards_per_turn"}
    for name, (w, wo, at, play, kw) in runs.items():
        cost = next((c["cost"] for c in w[0]["hand"] if c["key"] == key), 0)
        if play and not w[at]["ok"]:
            # Refused although affordable and not Unplayable (cost -1): its own rule must say so (Clash).
            if all(st["ok"] for st in w[1:at] + wo[1:at + 1]) and (cost >= 0 or CATALOG["cardCostsX"].get(ident)) \
                    and not any(c["do"] in gates for c in entry["clauses"]):
                found.append((name, "P", "unplayable", "playable", "refused"))
            continue                   # nothing more to compare
        acts = card_scenario(key, True, kw, play)["actions"]
        seen, ended = set(), False
        for step, (sw, swo) in enumerate(zip(w, wo)):
            if step and acts[step - 1][0] == "end":
                ended = True
            if step and sw["ok"] != swo["ok"]:
                if ("P", "action_refused") not in ok and not ({("P", "energy"), ("P", "cards")} & ok):
                    found.append((name, "P", "action_refused", "", f"step {step}"))
                break
            spent = 0 if (not play or step < at or ended) else (cost if cost >= 0 else None)
            a, b = _card_channels(sw, key, spent, True), _card_channels(swo, key, 0, False)
            if spent is None:
                b.pop(("P", "energy"))
            if a[("M", "status")][1] != b[("M", "status")][1] and ({("M", "status"), ("P", "hp")} & ok):
                break
            for k in sorted(set(a) | set(b), key=str):
                va, vb = a.get(k, 0), b.get(k, 0)
                if va == vb or k in seen:
                    continue
                side, chan = k
                if k in ok or (chan.startswith("pow:") and (side, "*") in ok):
                    continue
                seen.add(k)
                if chan == "cards":
                    fmt = lambda c: {"/".join(str(x) for x in kk if x not in (False, 0)): nn for kk, nn in c.items()}
                    va, vb = fmt(va - vb), fmt(vb - va)
                found.append((f"{name}@{step}", side, chan, vb, va))
    return found + card_totals(probe, ident, entry)


# Value checks: the conditions a scenario satisfies, and the clause conditions that do not change the
# amount.  A clause is checked where its conditions hold; all clauses of the entry with the same
# (do, to) that also hold there add up.
_CARD_SCEN = {"basic": {}, "upgraded": {"this_upgraded": True}, "kill": {"on_kill": True},
              "vulnerable": {"target_has_power": "POWER.VULNERABLE_POWER"}, "hurt": {"lost_hp_this_turn": True},
              "no_attacks": {"hand_has_no_type": "Attack"}, "alone": {"only_card_in_hand": True, "hand_has_no_type": "Attack"},
              "pair": {}, "hold_end": {}, "exhausted_turn": {"exhausted_this_turn": True}}
_NEUTRAL = {"hits", "unblockable", "from_pile", "pile", "random", "player_chooses", "choose_any", "card_type",
            "all_cards", "card_rarity", "card_pool", "free_this_turn", "free_this_combat", "result_upgraded",
            "choose_from", "can_skip", "card_cost"}
_FALSE_DEFAULT = {"this_upgraded", "lost_hp_this_turn", "on_kill"}


_SCEN_KEYS = {"this_upgraded", "on_kill", "target_has_power", "lost_hp_this_turn", "hand_has_no_type",
              "only_card_in_hand", "exhausted_this_turn", "variant", "rider"}
_SCEN_DEFAULT = {"variant": "Attack"}      # the simulator's Mad Science before Tinker Time: an Attack, no rider


def _holds3(cond, scen):
    """True / False where the scenario decides the clause's conditions, None where it cannot tell."""
    if any(k not in _NEUTRAL and k not in _SCEN_KEYS for k in cond):
        return None
    have = _CARD_SCEN[scen]
    return all(have.get(k, _SCEN_DEFAULT.get(k, False)) == v for k, v in cond.items() if k in _SCEN_KEYS)


def _holds(cond, scen):
    have = _CARD_SCEN[scen]
    for k, v in cond.items():
        if k in _NEUTRAL:
            continue
        if have.get(k, False if k in _FALSE_DEFAULT else None) != v:
            return False
    return True


def _cvar(ident, a, up):
    if "const" in a:
        return a["const"]
    if "var" in a:
        return CARD_VARS[ident][1 if up else 0][a["var"]]
    raise Skip("stack amount on a card")


def _hits(ident, cl, up):
    h = cl.get("if", {}).get("hits", 1)
    return _cvar(ident, h, up) if isinstance(h, dict) else h


# Totals (DEVLOG 81): overlapping explanations (Bash's Vulnerable can "explain" monster HP) hide a missing
# clause, so in the plain scenarios each measured quantity must equal the sum of the clauses that hold there.
_TOTAL_SCENS = ("basic", "upgraded", "kill", "hurt", "no_attacks", "alone", "pair", "has_block", "exhausted",
                "empty_draw", "vulnerable", "exhausted_turn")
for _s in ("has_block", "exhausted", "empty_draw", "exhausted_turn"):
    _CARD_SCEN.setdefault(_s, {})
_STATEFUL = ("bonus", "bonus_per", "x_times", "extra_hits_per", "amount_is_damage", "times_current_block",
             "up_to_hand_limit", "repeat_while_drawn_type", "rider", "variant", "exhaust_pile_at_least",
             "exhausted_this_turn", "per_exhausted_here", "per_target_stack", "per_card_in_hand")
_NOISY = {"autoplay_card", "play_count_add"}     # they play other cards


def card_totals(probe, ident, entry):
    runs = _card_runs(probe, ident)
    key = SIM_CARD[ident]
    plays = [c for c in entry["clauses"] if c["when"] == "on_play"
             or (c["when"] == "card_exhausted" and c.get("if") == {"card_is": "this"})]
    if any(c["do"] in _NOISY for c in plays):
        return []
    found = []
    for scen in _TOTAL_SCENS:
        w, wo, at, play, kw = runs[scen]
        if not all(st["ok"] for st in w[1:at + 3] + wo[1:at + 3]):
            continue
        a, b = w[at + 2], wo[at + 2]          # after the play and its choices, before any turn end
        up = scen == "upgraded"
        state = {id(c): _holds3(c.get("if", {}), scen) for c in plays}
        gone = any(c["key"] == key for c in a["exhaust"])       # it exhausted itself (Exhaust keyword)
        state.update({id(c): gone for c in plays if c["when"] == "card_exhausted"})
        alive0 = sum(m["alive"] for m in b["monsters"])
        state.update({id(c): False for c in plays if c.get("if", {}).get("other_enemies") and alive0 == 1})
        live = [c for c in plays if state[id(c)] is not False]
        alive = sum(m["alive"] for m in b["monsters"])
        hp = lambda snap: sum(m["hp"] for m in snap["monsters"] if m["alive"] or True)
        cost = next((c["cost"] for c in w[0]["hand"] if c["key"] == key), 0)

        def total(dos, to=None, per_target=False, hand_only=False):
            cs = [c for c in live if c["do"] in dos and (to is None or c["to"] in to)
                  and (not hand_only or c.get("if", {}).get("from_pile") == "hand")]
            if any(state[id(c)] is None for c in cs):
                return None
            vuln = 1.5 if scen == "vulnerable" and per_target else 1
            try:
                return sum(int(_cvar(ident, c["amount"], up) * vuln) * _hits(ident, c, up)
                           * (alive if per_target and c["to"] == "all_enemies" else 1) for c in cs)
            except (KeyError, Skip):
                return None
        meas = {}
        dmg = total({"deal_damage"}, {"opponent", "all_enemies", "random_enemy"}, per_target=True)
        if dmg is not None and scen != "kill":
            meas["monster hp lost"] = (hp(b) - hp(a), dmg)
        blk = total({"gain_block"})
        if blk is not None:
            meas["block"] = (a["player"]["block"] - b["player"]["block"], blk)
        loss = total({"lose_hp"})
        heal = total({"heal"})
        heal = heal + total({"gain_max_hp"}) if heal is not None and total({"gain_max_hp"}) is not None else None
        if loss is not None and heal is not None and not any(c["do"] == "lose_max_hp" for c in live):
            meas["player hp"] = (a["player"]["hp"] - b["player"]["hp"],
                                 min(heal, b["player"]["maxHp"] - b["player"]["hp"] + loss) - loss if heal else -loss)
        en = total({"gain_energy"})
        if en is not None and cost >= 0 and not any(c["do"] == "lose_energy" for c in live):
            meas["energy"] = (a["player"]["energy"] + cost - b["player"]["energy"], en)
        hand_dos = {c["do"] for c in live} & {"move_to_hand", "add_copy_to_hand", "add_card",
                                                "exhaust_cards", "hand_to_draw_pile"}
        gen = [c for c in live if c["do"] == "generate_card"]
        made = 0
        if any(c.get("if", {}).get("pile") != "hand" or state[id(c)] is None for c in gen):
            hand_dos.add("generate_card")
        try:
            made = sum(1 if c["if"].get("choose_from") else _cvar(ident, c["amount"], up) for c in gen)
        except (KeyError, Skip):
            hand_dos.add("generate_card")
        n = total({"draw"})
        out = total({"exhaust_chosen", "move_to_draw_pile"}, hand_only=True)
        if n is not None and out is not None and not hand_dos and not any(
                c.get("if", {}).get("choose_any") for c in live):
            held = len(b["hand"]) - 1
            first = [c["do"] for c in live if c["do"] == "draw" or (c["do"] in ("exhaust_chosen", "move_to_draw_pile")
                                                                   and c.get("if", {}).get("from_pile") == "hand")][:1]
            if first == ["draw"]:          # Thinking Ahead: draw, then put one back
                want = min(n, 10 - held, len(b["draw"]) + len(b["discard"])) - out
            else:                           # Burning Pact: exhaust one, then draw
                want = min(n, 10 - max(held - out, 0), len(b["draw"]) + len(b["discard"])) - min(out, held)
            meas["hand"] = (len(a["hand"]) - held, want + made)
        # upgrades: chosen ones up to what the hand can take, "all" = every upgradable hand card; generated
        # upgraded cards count too
        ups = [c for c in live if c["do"] == "upgrade_card"]
        if all(c.get("if", {}).get("from_pile") == "hand" for c in ups) and "generate_card" not in hand_dos \
                and not any(c["do"] == "transform_card" for c in live):
            room = sum(1 for c in b["hand"] if not c["up"] and c["key"] not in (key, _sub(key)))
            try:
                want_up = sum(room if c["if"].get("all_cards") else min(_cvar(ident, c["amount"], up), room) for c in ups)
                want_up += sum((1 if c["if"].get("choose_from") else _cvar(ident, c["amount"], up))
                               for c in gen if c["if"].get("result_upgraded"))
                count_up = lambda snap: sum(c["up"] for pile in ("hand", "draw", "discard", "exhaust") for c in snap[pile]
                                            if c["key"] not in (key, _sub(key)))
                if not any(state[id(c)] is None for c in ups):
                    meas["upgrades"] = (count_up(a) - count_up(b), want_up)
            except (KeyError, Skip):
                pass
        mx = total({"gain_max_hp"})
        if mx is not None and not any(c["do"] == "lose_max_hp" for c in live):
            meas["max hp"] = (a["player"]["maxHp"] - b["player"]["maxHp"], mx)
        gold = total({"gain_gold"})
        if gold is not None:
            meas["gold"] = (a["gold"] - b["gold"], gold)
        for side, tos, get in (("P", {"self"}, lambda s: s["player"]["powers"]),
                               ("M", {"opponent", "all_enemies"}, lambda s: mon(s)["powers"])):
            refs = {c["ref"] for c in live if c["do"] == "apply_power" and c["to"] in tos}
            for k in set(get(a)) | set(get(b)):
                got = get(a).get(k, 0) - get(b).get(k, 0)
                cs = [c for c in live if c["do"] == "apply_power" and c["to"] in tos and str(POWER_INDEX.get(c["ref"])) == k]
                if any(state[id(c)] is None for c in cs):
                    continue
                wrappers = [r for r in refs if r not in POWER_INDEX or any(
                    u["when"] == "self_applied" for u in EFFECTS["entries"].get(r, {}).get("clauses", ()))]
                if wrappers or any(c["ref"] not in EFFECTS["entries"] for c in cs):
                    continue                  # temporary wrappers live as Strength in the sim
                if scen == "kill" and side == "M":
                    continue
                try:
                    want = sum(_cvar(ident, c["amount"], up) for c in cs)
                except (KeyError, Skip):
                    continue
                meas[f"{side} {k}"] = (got, want)
        for what, (got, want) in meas.items():
            if got != want:
                found.append((f"total:{scen}", "P", what, want, got))
    return found


_PUB_CARD = {sim: pub for pub, sim in SIM_CARD.items()}
# State-dependent amounts the battery can recompute (DEVLOG 81): (scenario, count from the state before the play).
_BONUS = {
    "exhaust_pile_card": ("exhausted", lambda s, me: len(s["exhaust"])),
    "own_block": ("has_block", lambda s, me: s["player"]["block"]),
    "target_vulnerable": ("vulnerable", lambda s, me: mon(s)["powers"].get(_VULN(), 0)),
    "strike_card_in_combat": ("basic", lambda s, me: sum("Strike" in CATALOG["cardTags"].get(_PUB_CARD.get(c["key"], ""), ())
                                                         for p in ("hand", "draw", "discard", "exhaust") for c in s[p])),
    "draw_pile_card": ("basic", lambda s, me: len(s["draw"])),
    "discard_pile_card": ("basic", lambda s, me: len(s["discard"])),
    "own_strength": ("strength", lambda s, me: max(0, s["player"]["powers"].get(pid_index("POWER.STRENGTH_POWER"), 0))),
    "card_played_this_combat": ("hurt", lambda s, me: 1),          # the Bloodletting played before it
}
_CALC_BASE = {"CalculatedDamage": "CalculationBase", "CalculatedBlock": "CalculationBase"}
for _s in ("strength", "has_block", "exhausted", "drawn", "exhausted_by"):
    _CARD_SCEN.setdefault(_s, {})


def card_value(probe, ident, entry, cl):
    do, to = cl["do"], cl["to"]
    if do not in ("deal_damage", "gain_block", "lose_hp", "gain_energy", "draw", "apply_power", "heal", "gain_max_hp",
                  "lose_max_hp", "gain_gold", "lose_gold", "take_damage", "lose_energy"):
        raise Skip("card clause without a value check")
    cond = dict(cl.get("if", {}))
    special = {k: cond.pop(k) for k in ("bonus", "bonus_per", "x_times", "per_exhausted_here", "up_to_hand_limit",
                                         "times_current_block", "amount_is_damage", "exhaust_pile_at_least",
                                         "per_target_stack", "per_card_in_hand", "card_is", "other_enemies")
               if k in cond}
    if any(k.startswith(("bonus", "per_", "x_", "extra_hits")) or k in ("repeat_while_drawn_type", "rider", "variant")
           for k in cond):
        raise Skip("amount depends on the state: --completeness only")
    if "bonus_per" in special and special["bonus_per"] not in _BONUS:
        raise Skip(f"no recount for {special['bonus_per']}")
    if "per_exhausted_here" in special and do != "deal_damage":
        raise Skip("which cards it exhausts depends on card types")
    timing = {"on_play": ("basic", "upgraded", "kill", "vulnerable", "hurt", "no_attacks", "alone", "exhausted_turn"),
              "turn_end_in_hand": ("hold_end",), "card_drawn": ("drawn",), "card_exhausted": ("exhausted_by",)}.get(cl["when"])
    if timing is None:
        raise Skip("card clause timing without a value check")
    if "bonus_per" in special:
        timing = (_BONUS[special["bonus_per"]][0],)
    elif "times_current_block" in special:
        timing = ("has_block",)
    elif "exhaust_pile_at_least" in special:
        timing = ("exhausted",)
    elif "per_target_stack" in special:
        timing = ("vulnerable", "basic")
    scen = next((s for s in timing if _holds(cond, s)), None)
    if scen is None:
        raise Skip("no scenario satisfies the clause's conditions")
    if to in ("all_enemies", "random_enemy") and scen == "basic" and "x_times" not in special \
            or "other_enemies" in special:
        scen = "pair"
    runs = _card_runs(probe, ident)
    w, wo, at, play, kw = runs[scen]
    if play and not w[at]["ok"]:
        raise Skip(f"not playable in {scen}")
    up = scen == "upgraded"
    a, b, before = w[-1], wo[-1], w[at - 1]
    if cl["when"] == "on_play":
        a, b = w[at + 2], wo[at + 2]
    key = SIM_CARD[ident]

    def one(c):
        cc = c.get("if", {})
        amt = c["amount"]
        if "var" in amt and amt["var"] in _CALC_BASE and "bonus_per" in cc:
            amt = {"var": _CALC_BASE[amt["var"]]}
        n = _cvar(ident, amt, up)
        if "bonus_per" in cc:
            n += _cvar(ident, cc["bonus"], up) * _BONUS[cc["bonus_per"]][1](before, key)
        if cc.get("times_current_block"):
            n *= before["player"]["block"]
        if "per_target_stack" in cc:
            k = pid_index(cc["per_target_stack"])
            earlier = [x for x in entry["clauses"][:entry["clauses"].index(c)]
                       if x["do"] == "apply_power" and x["to"] == "opponent" and x.get("ref") == cc["per_target_stack"]]
            n *= mon(before)["powers"].get(k, 0) + sum(_cvar(ident, x["amount"], up) for x in earlier)
        if cc.get("per_card_in_hand"):
            n *= len(w[-2]["hand"]) if len(w) > 1 else 0
        if cc.get("amount_is_damage"):
            dealt = [x for x in entry["clauses"] if x["do"] == "deal_damage" and not x.get("if")]
            n *= sum(_cvar(ident, x["amount"], up) for x in dealt)
        hits = _hits(ident, c, up)
        if cc.get("x_times"):
            hits = before["player"]["energy"]
        if cc.get("per_exhausted_here"):
            hits = len(before["hand"]) - 1
        if "exhaust_pile_at_least" in cc and len(before["exhaust"]) < _cvar(ident, cc["exhaust_pile_at_least"], up):
            return 0
        return n, hits

    same = [c for c in entry["clauses"] if c["do"] == do and c["to"] == to and c["when"] == cl["when"]
            and (c.get("ref") == cl.get("ref")) and _holds({k: v for k, v in c.get("if", {}).items()
                                                             if k not in special}, scen)]
    try:
        parts = [one(c) for c in same]
    except KeyError as e:
        raise Skip(f"variable {e} missing")
    parts = [p if isinstance(p, tuple) else (0, 1) for p in parts]
    want = sum(n * h for n, h in parts)
    pa, pb = a["player"], b["player"]
    cost = next((c["cost"] for c in w[0]["hand"] if c["key"] == key), 0) if play else 0
    hp = lambda snap: sum(m["hp"] for m in snap["monsters"] if m["alive"])
    if do == "deal_damage" and to != "self":
        got = hp(b) - hp(a)
        alive = sum(m["alive"] for m in b["monsters"])
        if scen == "vulnerable":
            want = sum(int(n * 1.5) * h for n, h in parts)
        if to == "all_enemies":
            want *= alive - (1 if "other_enemies" in special else 0)
        if "other_enemies" in special:     # Omnislice: the first hit plus what it dealt, on the others
            got -= sum(_cvar(ident, x["amount"], up) for x in entry["clauses"] if x["do"] == "deal_damage" and not x.get("if"))
        want = min(want, hp(b))            # overkill is not lost HP
    elif do == "gain_block":
        got = pa["block"] - pb["block"]
    elif do in ("lose_hp", "take_damage"):
        got = pb["hp"] - pa["hp"]
    elif do == "gain_energy":
        got = pa["energy"] + cost - pb["energy"]
    elif do == "lose_energy":
        got = pb["energy"] - pa["energy"] - cost
    elif do == "draw":
        if any(c["do"] in ("exhaust_chosen", "move_to_draw_pile") for c in entry["clauses"]):
            raise Skip("hand also loses cards: checked by --completeness totals")
        held = len(b["hand"]) - (1 if play else 0)
        if "up_to_hand_limit" in special:
            want = 10 - held
        want = min(want, 10 - held, len(b["draw"]) + len(b["discard"]))
        got = len(a["hand"]) - held
    elif do == "apply_power":
        side = (lambda snap: snap["player"]) if to == "self" else mon
        k = pid_index(cl["ref"])
        got = side(a)["powers"].get(k, 0) - side(b)["powers"].get(k, 0)
        under = [c for c in EFFECTS["entries"].get(cl["ref"], {}).get("clauses", ())
                 if c["when"] == "self_applied" and c["do"] == "apply_power"]
        if got != want and under:            # a temporary wrapper the sim keeps as plain Strength
            u = under[0]
            k2 = pid_index(u["ref"])
            want2 = want * u["amount"]["stacks"]
            got2 = side(a)["powers"].get(k2, 0) - side(b)["powers"].get(k2, 0)
            return expect(got2 == want2, f"[{scen}] {short(u['ref'])} {got2:+}; catalog {short(cl['ref'])} {want} -> {want2:+}")
    elif do == "heal":
        want = min(want, pb["maxHp"] - pb["hp"])
        got = pa["hp"] - pb["hp"]
    elif do in ("gain_max_hp", "lose_max_hp"):
        got = (pa["maxHp"] - pb["maxHp"]) * (1 if do == "gain_max_hp" else -1)
    elif do in ("gain_gold", "lose_gold"):
        got = (a["gold"] - b["gold"]) * (1 if do == "gain_gold" else -1)
        if do == "lose_gold":
            want = min(want, b["gold"])
    else:
        raise Skip("no value check for " + do)
    return expect(got == want, f"[{scen}] {do} {got:+}; catalog {want:+}")


# ---------------------------------------------------------------- enchantments (DEVLOG 82)
# Eligibility: each entry's can_enchant clause is evaluated on every card (plain and upgraded) and must
# give exactly the simulator's card_can_enchant.  Effects: the same scenario runs once with the
# enchanted card and once with the same card plain; the entry's clauses predict every difference in
# a fixed set of channels, and any other difference is a finding.

ENCH_AMT = 3                                   # the enchantment Amount in every scenario
DRAW_SEEDS = range(1, 9)                       # Slither's random cost needs a few draws to show
ENCH_BASES = ("STRIKE_IRONCLAD", "DEFEND_IRONCLAD", "IMPERVIOUS")
# The simulator applies Inky only to Shivs; natively only Blade of Ink (Silent) grants it, to Shivs.
ENCH_BASE_FIRST = {"INKY": "SHIV"}
CARD_TYPES = ["Attack", "Skill", "Power", "Status", "Curse", "Quest"]
RARITIES = ["Basic", "Common", "Uncommon", "Rare", "Special", "Ancient", "Event", "Token", "Status", "Curse", "Quest"]
_ENCH_ROWS = []


def _enchantable_rows(probe):
    if not _ENCH_ROWS:
        out = subprocess.run([probe.exe], input=json.dumps([{"mode": "enchantable"}]), capture_output=True, text=True)
        if out.returncode:
            raise RuntimeError(f"probe exited {out.returncode}: {out.stderr[-500:]}")
        _ENCH_ROWS.extend(json.loads(out.stdout)[0]["cards"])
    return _ENCH_ROWS


def gains_block(pub, card_type):
    """Native CardModel.GainsBlock from the public catalog (out of combat: no Parry)."""
    kind = CATALOG["cardGainsBlock"].get(pub)
    return kind == "always" or (kind == "skill_variant" and card_type == "Skill")


def _as_list(v):
    return v if isinstance(v, list) else [v]


def can_enchant(cond, row):
    """The base rule of EnchantmentModel.CanEnchant plus the clause's restrictions."""
    pub = _PUB_CARD.get(row["key"], "CARD." + row["key"])
    if CARD_TYPES[row["type"]] in ("Status", "Curse", "Quest") or row["unplayable"]:
        return False
    for k, v in cond.items():
        if k == "card_type" and CARD_TYPES[row["type"]] not in _as_list(v):
            return False
        if k == "card_tag" and not any(row[t.lower()] for t in _as_list(v)):
            return False
        if k == "card_rarity" and RARITIES[row["rarity"]] not in _as_list(v):
            return False
        if k == "gains_block" and not gains_block(pub, CARD_TYPES[row["type"]]):
            return False
        if k == "has_keyword" and not (v == "Exhaust" and row["exhaust"]):
            return False
        if k == "not_x_cost" and CATALOG["cardCostsX"].get(pub):
            return False
    return True


def ench_eligibility(probe, name, cl):
    wrong = [f"{r['key']}{'+' if r['up'] else ''}" for r in _enchantable_rows(probe)
             if can_enchant(cl.get("if", {}), r) != (name in r["can"])]
    return wrong


def _ench_base(probe, name):
    order = (ENCH_BASE_FIRST[name],) if name in ENCH_BASE_FIRST else ENCH_BASES
    for key in order:
        if any(r["key"] == key and not r["up"] and name in r["can"] for r in _enchantable_rows(probe)):
            return key
    raise Skip(f"no base card takes {name}")


def _ench_scenarios(base, spec):
    """(name, scenario) pairs; spec is the hand/deck entry of the card under test."""
    play = ["play", base, 0]
    fill = ["INFLAME"] * 14
    swap = lambda pile: [ALT if x == base else x for x in pile]      # only one card has the base key
    C_HAND, C_DRAW, C_DISCARD = swap(globals()["C_HAND"]), swap(globals()["C_DRAW"]), swap(globals()["C_DISCARD"])
    common = {"encounter": BASE, "energy": 10, "player_hp": 60, "player_max_hp": 80, "gold": 50}
    out = [("play", dict(common, hand=[spec] + C_HAND, draw=C_DRAW, discard=C_DISCARD,
                         actions=[play, ["settle"], ["settle"]])),
           ("twice", dict(common, hand=[spec], draw=[], discard=[], actions=[play, ["end"], play])),
           ("end", dict(common, hand=[spec] + C_HAND, draw=C_DRAW, discard=C_DISCARD, actions=[["end"]]))]
    for seed in DRAW_SEEDS:
        out.append((f"drawn{seed}", dict(common, seed=seed, hand=[], draw=C_DRAW + [spec], discard=[], actions=[["end"]])))
    for seed in (1, 2, 3):
        out += [(f"start{seed}", {"encounter": BASE, "seed": seed, "relics": [], "deck": [spec] + fill + ["BASH"] * 5}),
                (f"shuffle{seed}", dict(common, seed=seed, hand=[], draw=[], discard=[spec] + fill, actions=[["end"]]))]
    return out


_ENCH_RUNS = {}


def _ench_runs(probe, ident):
    if ident not in _ENCH_RUNS:
        name = ident.split(".", 1)[1]
        base = _ench_base(probe, name)
        scen = _ench_scenarios(base, f"{base}@{name}:{ENCH_AMT}")
        plain = _ench_scenarios(base, base)
        res = probe.run(*[s for _, s in scen], *[s for _, s in plain])
        n = len(scen)
        _ENCH_RUNS[ident] = (base, {nm: (w, wo) for (nm, _), w, wo in zip(scen, res[:n], res[n:])})
    return _ENCH_RUNS[ident]


def _x(snap, base):
    """(pile, card) of the card under test: the enchanted one in the with run, the base card otherwise."""
    for pile in ("hand", "draw", "discard", "exhaust"):
        for c in snap[pile]:
            if c["key"] == base:
                return pile, c
    return None, None


def _ench_model(entry, base, skip=()):
    """What the clauses say, as numbers for the channel predictions."""
    pub = _PUB_CARD.get(base, "CARD." + base)
    v = (CARD_VARS.get(pub) or [{}])[0]
    m = {"D": v.get("Damage", 0), "B": v.get("Block", 0), "add": [0, 0], "mult": 1.0, "plays": [0, 0], "badd": 0,
         "adroit": 0, "hp": 0, "weak": 0, "energy": [0, 0], "draw": [0, 0], "momentum": 0, "grow": 0, "kw_add": set(),
         "kw_remove": set(), "cost": None, "autoplay": False, "top": False, "random_cost": False}
    for i, cl in enumerate(entry["clauses"]):
        if i in skip:
            continue
        do, cond = cl["do"], cl.get("if", {})
        n = ENCH_AMT * cl["amount"]["stacks"] if "stacks" in cl["amount"] else cl["amount"]["const"]
        once = 0 if cond.get("once_per_combat") else 1        # index 1: still there on later plays
        if do == "attack_damage_add":
            m["add"][0] += n
            m["add"][1] += n * once
        elif do == "damage_dealt_mult":
            m["mult"] *= n
        elif do == "play_count_add":
            m["plays"][0] += n
            m["plays"][1] += n * once
        elif do == "block_gain_add":
            m["badd"] += n
        elif do == "gain_block" and cl["when"] == "on_play":
            m["adroit"] += n
        elif do == "lose_hp":
            m["hp"] += n
        elif do == "apply_power" and cl.get("ref") == "POWER.WEAK_POWER":
            m["weak"] += n
        elif do in ("gain_energy", "draw"):
            k = "energy" if do == "gain_energy" else "draw"
            m[k][0] += n
            m[k][1] += n * once
        elif do == "this_card_damage_add":
            m["momentum"] += n
        elif do == "increase_self":
            m["grow"] += n
        elif do == "add_keyword":
            m["kw_add"].add(cond["keyword"])
        elif do == "remove_keyword":
            m["kw_remove"].add(cond["keyword"])
        elif do == "cost_set":
            m["cost"] = n
        elif do == "autoplay_card":
            m["autoplay"] = True
        elif do == "move_to_draw_pile" and cond.get("draw_top"):
            m["top"] = True
        elif do == "randomize_cost":
            m["random_cost"] = True
    return m


def _play_totals(m, later, momentum0=0):
    """(damage, block, hp, weak, energy, hand) of one play; later = not the first play this combat."""
    plays = 1 + m["plays"][later]
    dmg = sum(int((m["D"] + m["add"][later] + momentum0 + i * m["momentum"]) * m["mult"]) for i in range(plays)) \
        if m["D"] else 0
    block = plays * ((m["B"] + m["badd"] if m["B"] else 0) + m["adroit"])
    return dmg, block, -plays * m["hp"], plays * m["weak"], m["energy"][later], m["draw"][later], plays


def _ench_channels(snap, base):
    p, ms = snap["player"], snap["monsters"]
    pile, c = _x(snap, base)
    weak = str(pid_index("POWER.WEAK_POWER"))
    others = {("P", k): v for k, v in p["powers"].items()}
    for i, mm in enumerate(ms):
        others.update({(i, k): v for k, v in mm["powers"].items() if k != weak})
    return {"dmg": -sum(mm["hp"] for mm in ms), "block": p["block"], "hp": p["hp"],
            "weak": sum(mm["powers"].get(weak, 0) for mm in ms), "energy": p["energy"], "hand": len(snap["hand"]),
            "pile": pile, "others": others,
            "piles": tuple(len(snap[k]) for k in ("hand", "draw", "discard", "exhaust"))}


def ench_findings(probe, ident, entry, skip=()):
    """[(scenario, channel, predicted, measured)] for every mismatch."""
    base, runs = _ench_runs(probe, ident)
    m = _ench_model(entry, base, skip)
    rows = {r["key"]: r for r in _enchantable_rows(probe) if not r["up"]}
    base_cost = rows[base]["cost"]
    exhausts = (rows[base]["exhaust"] or "Exhaust" in m["kw_add"]) and "Exhaust" not in m["kw_remove"]
    out = []

    def cmp(scen, chan, want, got):
        if want != got:
            out.append((scen, chan, want, got))

    def diff(scen, w, wo, i, j, later, momentum0=0):
        a0, a1 = _ench_channels(w[i], base), _ench_channels(w[j], base)
        b0, b1 = _ench_channels(wo[i], base), _ench_channels(wo[j], base)
        d = {k: (a1[k] - a0[k]) - (b1[k] - b0[k]) for k in ("dmg", "block", "hp", "weak", "energy", "hand")}
        dw, bw, hw, ww, ew, hdw, plays = _play_totals(m, later, momentum0)
        db, bb = m["D"], m["B"]
        spent = (m["cost"] if m["cost"] is not None else base_cost)
        cmp(scen, "damage", dw - db, d["dmg"])
        cmp(scen, "block", bw - bb, d["block"])
        cmp(scen, "hp", hw, d["hp"])
        cmp(scen, "weak", ww, d["weak"])
        cmp(scen, "energy", ew + base_cost - spent, d["energy"])
        cmp(scen, "hand", hdw, d["hand"])
        cmp(scen, "pile", "exhaust" if exhausts else "discard", a1["pile"])
        cmp(scen, "others", b1["others"], a1["others"])
        return plays

    w, wo = runs["play"]
    if not w[1]["ok"]:
        return [("play", "playable", True, False)]
    plays1 = diff("play", w, wo, 0, 3, 0)
    pile, card = _x(w[3], base)
    cmp("play", "amount", ENCH_AMT + plays1 * m["grow"], card["enchAmt"] if card else None)
    w, wo = runs["twice"]
    cmp("twice", "pile", "exhaust" if exhausts else "hand", _x(w[2], base)[0])   # drawn back after the reshuffle
    if _x(w[2], base)[0] == "hand" and _x(wo[2], base)[0] == "hand":
        diff("twice", w, wo, 2, 3, 1, momentum0=plays1 * m["momentum"])
    w, wo = runs["end"]
    cmp("end", "pile", "hand" if "Retain" in m["kw_add"] else "discard", _x(w[1], base)[0])
    cmp("end", "others", _ench_channels(wo[1], base)["others"], _ench_channels(w[1], base)["others"])
    in_hand = []
    for seed in (1, 2, 3):
        w, wo = runs[f"start{seed}"]
        a, b = _ench_channels(w[0], base), _ench_channels(wo[0], base)
        if m["autoplay"]:
            cmp(f"start{seed}", "block", b["block"] + _play_totals(m, 0)[1], a["block"])
            cmp(f"start{seed}", "pile", "exhaust" if exhausts else "discard", a["pile"])
        elif "Innate" in m["kw_add"]:
            cmp(f"start{seed}", "pile", "hand", a["pile"])
        else:
            in_hand.append(b["pile"] == "hand")
            cmp(f"start{seed}", "pile", b["pile"], a["pile"])
        w, wo = runs[f"shuffle{seed}"]
        a, b = _ench_channels(w[1], base), _ench_channels(wo[1], base)
        if m["top"]:
            cmp(f"shuffle{seed}", "pile", "hand", a["pile"])
        else:
            cmp(f"shuffle{seed}", "pile", b["pile"], a["pile"])
    costs = set()
    for seed in DRAW_SEEDS:
        w, wo = runs[f"drawn{seed}"]
        ca, cb = _x(w[1], base)[1], _x(wo[1], base)[1]
        want = cb["cost"] if m["cost"] is None else m["cost"]
        costs.add(ca["cost"])
        if m["random_cost"]:
            cmp(f"drawn{seed}", "cost", "0..3", "0..3" if 0 <= ca["cost"] <= 3 else ca["cost"])
        else:
            cmp(f"drawn{seed}", "cost", want, ca["cost"])
    if m["random_cost"]:
        cmp("drawn", "cost", "varies", "varies" if len(costs) > 1 else sorted(costs))
    return out


# Channels each clause is responsible for (a clause passes when none of them mismatches).
_ENCH_CHANNELS = {"attack_damage_add": {"damage"}, "damage_dealt_mult": {"damage"}, "play_count_add": {"damage", "block"},
                  "block_gain_add": {"block"}, "gain_block": {"block"}, "lose_hp": {"hp"}, "apply_power": {"weak"},
                  "gain_energy": {"energy"}, "draw": {"hand"}, "this_card_damage_add": {"damage"},
                  "increase_self": {"amount"}, "cost_set": {"energy", "cost"}, "autoplay_card": {"block", "pile"},
                  "randomize_cost": {"cost"}}


def ench_value(probe, ident, entry, cl):
    name = ident.split(".", 1)[1]
    if cl["do"] == "can_enchant":
        wrong = ench_eligibility(probe, name, cl)
        n = len(_enchantable_rows(probe))
        return expect(not wrong, f"{n - len(wrong)}/{n} cards agree" + (f"; differ: {wrong[:8]}" if wrong else ""))
    do, cond = cl["do"], cl.get("if", {})
    if do == "copy_to_deck" and cond.get("rest_option") == "CLONE":
        # Pael's Growth's rest option copies every Clone card (run mode); without the enchantment nothing.
        base = _ench_base(probe, name)
        deck = lambda x: [x, "DEFEND_IRONCLAD", "DEFEND_IRONCLAD"]
        acts = [["enter", "REST"], ["run", REST_CLONE, 0]]
        w, wo = probe.run(*({"mode": "run", "deck": deck(x), "relics": ["PAELS_GROWTH"], "actions": acts}
                            for x in (f"{base}@{name}:{ENCH_AMT}", base)))
        got = (len(w[-1]["deck"]) - len(w[0]["deck"])) - (len(wo[-1]["deck"]) - len(wo[0]["deck"]))
        copy = w[-1]["deck"][-1]
        want = amount(cl, ENCH_AMT)
        return expect(got == want and copy["key"] == base and copy["ench"] == ENCHANT.index(name),
                      f"rest CLONE: {got:+} cards (catalog {want:+}), copy {copy['key']} keeps {ENCHANT[copy['ench']]}")
    if do in ("add_keyword", "remove_keyword"):
        chans = {"pile"} if cond["keyword"] in ("Retain", "Innate", "Exhaust") else None
    elif do == "move_to_draw_pile":
        chans = {"pile"} if cond.get("draw_top") else None
    else:
        chans = _ENCH_CHANNELS.get(do)
    if not chans:
        raise Skip("not visible in a combat scenario (run level or no visible effect)")
    i = entry["clauses"].index(cl)
    found = [f for f in ench_findings(probe, ident, entry) if f[1] in chans]
    if found:
        return expect(False, "; ".join(f"[{s}] {c}: catalog {w}, sim {g}" for s, c, w, g in found[:3]))
    # Also require the clause to matter: without it the same channels must disagree.
    without = [f for f in ench_findings(probe, ident, entry, skip=(i,)) if f[1] in chans]
    if not without:
        raise Skip("same prediction without this clause in these scenarios")
    return expect(True, f"{sorted(chans)} match; removing it breaks {len(without)} predictions")


def ench_completeness(probe, ident, entry):
    name = ident.split(".", 1)[1]
    found = []
    for cl in entry["clauses"]:
        if cl["do"] == "can_enchant":
            wrong = ench_eligibility(probe, name, cl)
            if wrong:
                found.append(("eligibility", "P", "can_enchant", "catalog", ",".join(wrong[:10])))
    if not any(c["do"] == "can_enchant" for c in entry["clauses"]):
        found.append(("eligibility", "P", "can_enchant", "missing", "clause"))
    try:
        found += [(s, "P", c, w, g) for s, c, w, g in ench_findings(probe, ident, entry)]
    except Skip as e:
        found.append(("setup", "-", str(e), None, None))
    return found


def completeness(probe, ident, entry):
    """Unexplained differences for one power entry: list of (scenario, side, channel, without, with)."""
    if ident.startswith("RELIC."):
        return relic_completeness(probe, ident, entry) + run_completeness(probe, ident, entry)
    if ident.startswith("CARD."):
        return card_completeness(probe, ident, entry)
    if ident.startswith("ENCHANTMENT."):
        return ench_completeness(probe, ident, entry)
    if ident.startswith("POTION."):
        try:
            return potion_completeness(probe, ident, entry)
        except Skip as e:
            return [("setup", "-", str(e), None, None)]
    if not ident.startswith("POWER.") or short(ident) in NEEDS_SUMMON:
        return None
    case = Case(probe, ident)
    owner_side = "P" if case.player else "M"
    ok = _explained(ident, entry, owner_side)
    battery = list(BATTERY)
    if not case.player:
        # Strength and Vulnerable on the owner make "what survives its death" visible.
        marks = {pid_index("POWER.STRENGTH_POWER"): 3, pid_index("POWER.VULNERABLE_POWER"): 2}
        battery.append(("owner_dies", dict(monsters=[{"hp": 1, "powers": marks}], hand=["STRIKE_IRONCLAD"],
                                           actions=[["play", "STRIKE_IRONCLAD", 0]])))
    scenarios = []
    for name, kw in battery:
        scenarios += [case.scenario(S, **kw), case.scenario(0, **kw)]
    try:
        results = probe.run(*scenarios)
    except Skip as e:
        return [("setup", "-", str(e), None, None)]
    found = []
    for (name, _), w, wo in zip(battery, results[0::2], results[1::2]):
        a, b = _channels(last(w)), _channels(last(wo))
        only = None
        if a[("M", "status")][1] != b[("M", "status")][1] and ("M", "status") in ok:
            # The combat ended differently for an explained reason: what follows is a consequence.
            # On the owner's own death still read what its powers became.
            if name != "owner_dies":
                continue
            only = "M.pow"
        if only is None and not all(s["ok"] for s in w[1:]) and all(s["ok"] for s in wo[1:]):
            if ("P", "action_refused") not in ok:
                found.append((name, "P", "action_refused", "ok", "refused"))
            continue
        for key in sorted(set(a) | set(b), key=str):
            va, vb = a.get(key, 0), b.get(key, 0)
            if va == vb:
                continue
            side, chan = key
            if only and not (side == "M" and chan.startswith("pow:")):
                continue
            if key in ok or (chan.startswith("pow:") and (side, "*") in ok):
                continue
            if chan == "cards":                              # show only the moved cards
                fmt = lambda c: {"/".join(str(x) for x in k if x not in (False, 0)): n for k, n in c.items()}
                va, vb = fmt(va - vb), fmt(vb - va)
            found.append((name, side, chan, vb, va))
    return found


def build(args):
    obj = Path(args.obj)
    objects = sorted(str(p) for p in obj.glob("*.o"))
    if not objects:
        sys.exit(f"no simulator objects in {obj}; run sim/build.py first or pass --obj")
    cmd = [args.cxx, "-std=c++17", "-O1", "-w", "-I", str(REPO / "sim/include"), "-I", str(REPO / "sim/json/include"),
           str(REPO / "sim/tools/effect_probe.cpp"), *objects, "-o", args.probe]
    subprocess.run(cmd, check=True)
    print("built", args.probe)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", default=str(REPO / "sim/build/effect_probe"))
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--cxx", default="c++")
    ap.add_argument("--obj", default=str(REPO / "sim/build/obj"))
    ap.add_argument("--only")
    ap.add_argument("--json")
    ap.add_argument("--completeness", action="store_true",
                    help="look for effects the catalog does not mention (DEVLOG 76)")
    args = ap.parse_args()
    if args.build:
        build(args)
        return
    probe = Probe(args.probe)
    if args.completeness:
        report = {}
        for ident, entry in EFFECTS["entries"].items():
            if args.only and ident != args.only:
                continue
            found = completeness(probe, ident, entry)
            if found is None:
                continue
            report[ident] = [list(f) for f in found]
            for name, side, chan, without, with_ in found:
                print(f"{ident:40s} {name:16s} {side}.{chan}: without {without} -> with {with_}")
        clean = sum(not v for v in report.values())
        print(f"\n{len(report)} entries (powers, relics, potions, cards, enchantments): {clean} fully explained, "
              f"{len(report) - clean} with unexplained differences")
        if args.json:
            Path(args.json).write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str) + "\n")
        return
    rows = []
    for ident, entry in EFFECTS["entries"].items():
        if args.only and ident != args.only:
            continue
        for cl in entry["clauses"]:
            try:
                status, detail = check(probe, ident, entry, cl)
            except Skip as e:
                status, detail = "untested", str(e)
            except Exception as e:  # a template crash is a finding, not a pass
                status, detail = "error", f"{type(e).__name__}: {e}"
            if status == "fail" and (ident, cl["when"], cl["do"]) in KNOWN:
                status, detail = "known", KNOWN[(ident, cl["when"], cl["do"])] + f" ({detail})"
            rows.append({"id": ident, "when": cl["when"], "do": cl["do"], "status": status, "detail": detail})
    tally = collections.Counter(r["status"] for r in rows)
    for r in rows:
        if r["status"] != "pass" or args.only:
            print(f"{r['status']:8s} {r['id']:40s} {r['when']}/{r['do']}: {r['detail']}")
    print(f"\n{len(rows)} clauses: " + ", ".join(f"{k} {v}" for k, v in sorted(tally.items())))
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
    sys.exit(1 if tally["fail"] or tally["error"] else 0)


if __name__ == "__main__":
    main()
