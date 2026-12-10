"""Check the event / ancient option effects of public_effects.json against the simulator (DEVLOG 83).

Every event is opened on a prepared run (gold, potions, relics, upgraded cards, a Lantern Key), and
every option on every page reachable by choosing options is taken once on a copy of the run.  The
state before and after (gold, HP, max HP, deck, relics, potions, rewards on offer, where the run is:
same event with more options, a fight, the Crystal Sphere game, run over) is compared with what the
option's clauses say.  A clause whose prediction matches is "pass", one that disagrees is "fail",
and a change no clause explains is reported as "unexplained" (the completeness check).

Values marked {"var": f} are read from the option's public hint, exactly as the network would see
it (sim.public_model_state()["eventOptions"] merged with public_obs._STATIC_EVENT_OPTIONS).
Option keys come from parity.event_contract, the same table the observation uses.  A relic the
option gives also does its own 'obtained' clauses (from the relic's entry).  Clauses given after
winning an event fight (after_combat_win) are checked through sim/tools/effect_probe ("kill").

Runs on plain Python 3.9 with the built sts2_sim extension (no numpy / torch):

    python train/scripts/verify_event_options.py [--probe sim/build/effect_probe] [--json out.json]

Evidence level: agreement with the simulator, which is a source-read port, not a DLL diff.
"""
from __future__ import annotations

import argparse
import ast
import collections
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "sim/build"), str(REPO), str(REPO / "train")]
import sts2_sim as sim                                    # noqa: E402
from parity.event_contract import simulator_event_option  # noqa: E402
from spire_rl.public_effects import catalog, option_effect_key  # noqa: E402

EFFECTS = catalog()
OPTIONS = EFFECTS["options"]
A = sim.RunActionType
CHOICE, SELECT, GRID, CONFIRM = (int(A.EVENT_CHOICE), int(A.EVENT_SELECT_CARD), int(A.SELECT_GRID_CARD),
                                 int(A.CONFIRM_GRID_CARDS))
EVENT_ID = {sim.event_info(i)[0]: i for i in range(sim.event_count())}
RELIC_ID = {sim.relic_name(i): i for i in range(1, 400) if sim.relic_name(i)}
ENCHANT = [None, "SOWN", "VIGOROUS", "SWIFT", "GLAM", "CLONE", "SPIRAL", "STEADY", "NIMBLE", "INKY", "SLITHER",
           "PERFECT_FIT", "CORRUPTED", "SOULS_POWER", "SHARP", "IMBUED", "ADROIT", "MOMENTUM", "ROYALLY_APPROVED",
           "GOOPY", "INSTINCT", "TEZCATARAS_EMBER"]
ANCIENTS = {"NEOW", "DARV", "OROBAS", "PAEL", "TEZCATARA", "NONUPEIPE", "TANX", "VAKUU"}
SKIP_EVENTS = {"AROMA_PLACEHOLDER", "FAKE_MERCHANT"}   # a placeholder; Fake Merchant is a shop (buy_relic actions)
SIM_TO_PUB = {k: v for k, v in json.loads((REPO / "train/spire_rl/public_catalog.json").read_text())["simCardIds"].items() if v}


def card_model(cid, up=False):
    m = sim.public_card_template(cid, up)["modelId"]
    return SIM_TO_PUB.get(m, m)


CARD_ID = {}
for _i in range(1, sim.CARD_COUNT):
    try:
        CARD_ID.setdefault(card_model(_i), _i)
    except Exception:
        pass


def _static_hints():
    """public_obs._STATIC_EVENT_OPTIONS without importing numpy."""
    src = (REPO / "train/spire_rl/public_obs.py").read_text()
    for node in ast.parse(src).body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "_STATIC_EVENT_OPTIONS":
            return ast.literal_eval(node.value)
    raise RuntimeError("no _STATIC_EVENT_OPTIONS")


STATIC = _static_hints()


def slug(name):
    out = ""
    for i, ch in enumerate(name):
        if i and ch.isupper() and name[i - 1] != "_":
            out += "_"
        out += ch.upper()
    return out


def potion_key(pid):
    if isinstance(pid, tuple):
        pid = pid[0]
    return "POTION." + slug(sim.potion_def(pid)[0])


def relic_key(rid):
    if isinstance(rid, tuple):     # reward relics are (id, wax)
        rid = rid[0]
    return "RELIC." + sim.relic_info(rid)[0]


def encounter_key(eid):
    name = sim.encounter_info(eid)[0][len("SETUP_"):]
    if name.startswith("BATTLEWORN_DUMMY_V"):
        return f"ENCOUNTER.BATTLEWORN_DUMMY_EVENT_{name[-2:]}_ENCOUNTER"
    return f"ENCOUNTER.{name}_EVENT_ENCOUNTER"


def state(rc):
    deck = []
    for card, ench in zip(rc.deck, rc.deck_enchantments):
        deck.append((card_model(card[0], card[1]), bool(card[1]), ENCHANT[ench[0]], ench[1]))
    screen = str(rc.screen).split(".")[-1]
    s = {"gold": rc.gold, "hp": rc.hp, "maxHp": rc.max_hp, "deck": collections.Counter(deck),
         "relics": collections.Counter(relic_key(r) for r in rc.relics),
         "potions": collections.Counter(potion_key(p) for p in rc.potions if p),
         "rw_cards": sum(bool(x) for x in rc.reward_card_slots) if screen == "REWARDS" else 0,
         "rw_relics": collections.Counter(relic_key(r) for r in rc.reward_relics) if screen == "REWARDS" else collections.Counter(),
         "rw_potions": collections.Counter(potion_key(p) for p in rc.reward_potions if p) if screen == "REWARDS" else collections.Counter(),
         "rw_special": collections.Counter(card_model(c[0], c[1]) for c in rc.reward_special_cards)
         if screen == "REWARDS" else collections.Counter(),
         "screen": screen, "terminal": bool(rc.is_terminal)}
    # reward_potion mirrors reward_potions[0]: not counted again
    if screen == "EVENT":
        s["flow"] = "sphere" if rc.event_name == "CRYSTAL_SPHERE" and rc.event_page == 1 else \
            ("done" if rc.event_page == 127 else f"more:{rc.event_choices}")
    elif screen == "REWARDS":
        nxt = rc.clone()                        # where the event goes once the rewards are left
        nxt.step(int(A.LEAVE_REWARDS), 0)
        s["flow"] = state(nxt)["flow"] if nxt.screen == sim.RunScreen.EVENT else "done"
    elif screen == "COMBAT":
        s["flow"] = "combat:" + encounter_key(rc.battle.encounter_id)
    elif s["terminal"]:
        s["flow"] = "dead"
    else:
        s["flow"] = "done"
    return s


def pick(rc):
    """An open card choice: the first allowed cards, then confirm (what the probe's "pick" does)."""
    for _ in range(64):
        if not (rc.event_card_selection or rc.card_grid_kind):
            return
        acts = rc.legal_actions()
        sel = [a for a in acts if a[0] == SELECT or (a[0] == GRID and not rc.card_grid_selected[a[1]])]
        conf = [a for a in acts if a[0] == CONFIRM]
        enough = rc.card_grid_kind and sum(rc.card_grid_selected) >= rc.card_grid_min
        a = conf[0] if conf and (enough or not sel) else (sel[0] if sel else None)
        if a is None or not rc.step(*a):
            raise RuntimeError("card choice stuck")


def hints(rc, key):
    h = dict(STATIC.get(key, {}))
    if key.startswith("DOLL_ROOM.choice.RELIC."):          # items parsed from the key, as public_obs does
        h["relic"] = "RELIC." + key.split("DOLL_ROOM.choice.RELIC.", 1)[1]
    elif option_effect_key(key) == "ANCIENT.RELIC":     # the relic an ancient offers is the option itself
        h["relic"] = "RELIC." + key.rsplit(".", 1)[1]
    elif "@" in key:
        slot, pot, _ = key.split("@", 1)[1].split(":", 2)
        h.update(potionSlot=int(slot), potion=pot, losePotion=True)
    h.update(sim.public_model_state(rc)["eventOptions"].get(key) or {})
    return h


def amount(cl, hint):
    a = cl["amount"]
    if "const" in a:
        return a["const"]
    return abs(hint[a["var"]])


def setup(seed, event):
    rc = sim.RunContext()
    rc.init_seed(seed, 10)
    for card, up in (("CARD.ANGER", True), ("CARD.SHRUG_IT_OFF", False), ("CARD.INFLAME", False),
                     ("CARD.POMMEL_STRIKE", False), ("CARD.TRUE_GRIT", False), ("CARD.TWIN_STRIKE", True),
                     ("CARD.IMPERVIOUS", False)):
        rc.add_card(CARD_ID[card], up)
    if event == "WAR_HISTORIAN_REPY":
        rc.add_card(CARD_ID["CARD.LANTERN_KEY"], False)
        rc.add_card(CARD_ID["CARD.LANTERN_KEY"], False)
    for r in ("GoldenPearl", "OldCoin", "Anchor", "Vajra", "BagOfMarbles", "Lantern", "HappyFlower"):
        if event not in ANCIENTS:              # an ancient could offer one of these: it never offers an owned relic
            rc.add_relic(RELIC_ID[r])
    for p in ((1, 2) if int(seed[-1]) % 2 == 0 else (1,)):   # odd seeds leave a potion slot open
        rc.add_potion(p)
    if int(seed[-1]) % 4 == 1 and event not in ANCIENTS:   # lower HP first so heals are not capped at max HP
        for _ in range(2):
            rc.begin_event(EVENT_ID["JUNGLE_MAZE_ADVENTURE"])
            rc.step(CHOICE, 0)                 # Solo Quest: 18 damage
    rc.begin_event(EVENT_ID[event])
    return rc


def model(clauses, hint, before, after):
    """Predict each channel from the clauses; returns ({channel: expected}, {channel: clause indexes})."""
    exp = {"gold": before["gold"], "hp": before["hp"], "maxHp": before["maxHp"],
           "deck_n": sum(before["deck"].values()), "upgraded": _ups(before["deck"]),
           "relic_n": sum(before["relics"].values()), "potion_n": sum(before["potions"].values()),
           "rw_cards": 0, "rw_relics": 0, "rw_potions": 0, "rw_special": 0, "flow": "done"}
    ench = collections.Counter()
    refs = []                       # (channel, model id, count) that must be present in the after-state
    loose = set()
    who = collections.defaultdict(list)
    upgradable = sum(n for (m, up, _, _), n in before["deck"].items() if not up and _upgradable(m))
    for i, cl in enumerate(clauses):
        do, iff, n = cl["do"], cl.get("if", {}), amount(cl, hint)
        if iff.get("after_combat_win"):
            continue                # checked by the probe
        if do == "gain_gold":
            exp["gold"] += n; who["gold"].append(i)
        elif do == "lose_gold":
            exp["gold"] = 0 if iff.get("all_gold") else exp["gold"] - n; who["gold"].append(i)
        elif do in ("lose_hp", "heal", "gain_max_hp", "lose_max_hp"):
            hp, mx = exp["hp"], exp["maxHp"]
            if do == "gain_max_hp":
                mx, hp = mx + n, hp + n
            elif do == "lose_max_hp":
                mx = mx - n; hp = min(hp, mx)
            elif do == "heal":
                hp = min(mx, hp + (mx * n // 100 if iff.get("pct_of_max_hp") else n))
                if iff.get("mimic_rest_site"):
                    hp = min(mx, exp["hp"] + int(mx * n / 100))
            else:
                hp -= n
            exp["hp"], exp["maxHp"] = hp, mx
            who["hp"].append(i); who["maxHp"].append(i)
        elif do == "add_card":
            exp["deck_n"] += n; who["deck_n"].append(i)
            if cl.get("ref"):
                refs.append(("deck", cl["ref"], n)); who["deck_ref"].append(i)
        elif do == "remove_card":
            exp["deck_n"] -= n; who["deck_n"].append(i)
            if iff.get("card_is"):
                refs.append(("deck_gone", iff["card_is"], n))
        elif do == "copy_to_deck":
            exp["deck_n"] += exp["deck_n"]; exp["upgraded"] *= 2; who["deck_n"].append(i); who["upgraded"].append(i)
        elif do == "transform_card":
            who["deck_n"].append(i); who["deck_cards"].append(i)
            if cl.get("ref"):
                refs.append(("deck", cl["ref"], n)); who["deck_ref"].append(i)
        elif do == "upgrade_card":
            k = upgradable if iff.get("all_cards") else min(n, upgradable)
            exp["upgraded"] += k; upgradable -= k; who["upgraded"].append(i)
        elif do == "downgrade_cards":
            exp["upgraded"] -= n; upgradable += n; who["upgraded"].append(i)
        elif do == "enchant_card":
            ench[iff["enchantment"]] += n; who["ench"].append(i)
        elif do == "gain_relic":
            exp["relic_n"] += n; who["relic_n"].append(i)
            if cl.get("ref"):
                refs.append(("relics", cl["ref"], n))
            if iff.get("shown_item"):
                refs.append(("relics", hint["relic"], 1))
        elif do == "lose_relic":
            exp["relic_n"] -= n; who["relic_n"].append(i)
            refs.append(("relics_gone", hint["loseRelic"], 1))
        elif do == "lose_potion":
            exp["potion_n"] -= n; who["potion_n"].append(i)
            refs.append(("potions_gone", hint["potion"], 1))
        elif do == "gain_potion":
            exp["potion_n"] += n; who["potion_n"].append(i)
        elif do == "offer_card_reward":
            ch = "rw_special" if cl.get("ref") else "rw_cards"
            exp[ch] += n; who[ch].append(i)
        elif do == "offer_relic":
            exp["rw_relics"] += n; who["rw_relics"].append(i)
        elif do == "offer_potion":
            exp["rw_potions"] += n; who["rw_potions"].append(i)
            if cl.get("ref"):
                refs.append(("rw_potions", cl["ref"], n))
        elif do == "start_combat":
            exp["flow"] = "combat:" + cl["ref"]; who["flow"].append(i)
        elif do == "more_options":
            if iff.get("card_is"):             # only while a copy of that card is left in the deck
                have = sum(c for (m, _, _, _), c in before["deck"].items() if m == iff["card_is"])
                gone = sum(amount(x, hint) for x in clauses if x["do"] == "remove_card"
                           and x.get("if", {}).get("card_is") == iff["card_is"])
                if have <= gone:
                    continue
            exp["flow"] = f"more:{n}"; who["flow"].append(i)
        elif do == "minigame":
            exp["flow"] = "sphere"; who["flow"].append(i)
        elif do == "die":
            exp["flow"] = "dead"; who["flow"].append(i)
        elif do == "skip_combat_rewards":
            pass
        else:
            raise KeyError(do)
    # A {"var": f} amount reads |f| of the hint: the hint's sign must agree with the clause's direction.
    for i, cl in enumerate(clauses):
        var = cl["amount"].get("var")
        if var and var in hint:
            gain = cl["do"] in ("gain_gold", "heal", "gain_max_hp")
            if (hint[var] > 0) != gain:
                who["hint_sign"].append(i)
                exp["hint_sign:" + var] = "+" if gain else "-"
    if exp["hp"] <= 0 or exp["flow"] == "dead":    # HP loss that kills ends the run where it happens
        exp["hp"], exp["flow"] = 0, "dead"
        who["flow"] += who["hp"]
    # The player picks which cards go: an upgraded card removed or transformed takes its upgrade with it.
    if any(clauses[i]["do"] in ("remove_card", "transform_card") for i in who["deck_n"]):
        exp["upgraded"] -= sum(n for (m, up, _, _), n in (before["deck"] - after["deck"]).items() if up)
        exp["upgraded"] += sum(n for (m, up, _, _), n in (after["deck"] - before["deck"]).items()
                               if up and not any(m == r for c, r, _ in refs if c == "deck"))
    # A gained relic does its own pickup clauses; whatever those touch is not judged here.
    gained = after["relics"] - before["relics"]
    if any(cl["when"] == "card_added_to_deck" for r in after["relics"] for cl in EFFECTS["entries"].get(r, {}).get("clauses", [])):
        loose.add("gold")                       # Lucky Fysh and the like pay for every card the option adds
    for rk in gained.elements():
        for cl in EFFECTS["entries"].get(rk, {}).get("clauses", []):
            if cl["when"] != "obtained":
                continue
            do = cl["do"]
            if do == "gain_gold" and "const" in cl["amount"]:
                exp["gold"] += cl["amount"]["const"]
            elif do in ("lose_hp", "heal", "gain_max_hp", "lose_max_hp") and "const" in cl["amount"]:
                n = cl["amount"]["const"]
                if do == "lose_hp":
                    exp["hp"] -= n
                elif do == "gain_max_hp":
                    exp["hp"] += n; exp["maxHp"] += n
                else:
                    loose.update(("hp", "maxHp"))
            elif do in ("add_card", "generate_card", "remove_card") and "const" in cl["amount"] \
                    and cl.get("if", {}).get("pile", "deck") == "deck" and not cl.get("if", {}).get("card_is") \
                    and not {"choose_from", "choose_any", "can_skip", "player_chooses"} & set(cl.get("if", {})):
                exp["deck_n"] += cl["amount"]["const"] * (-1 if do == "remove_card" else 1)
                loose.update(("upgraded", "ench", "deck_cards"))
            elif do in ("add_card", "generate_card", "remove_card", "transform_card", "copy_to_deck"):
                loose.update(("deck_n", "upgraded", "ench", "deck_cards"))
            elif do in ("upgrade_card", "enchant_card", "downgrade_cards"):
                loose.update(("upgraded", "ench"))
            elif do in ("gain_relic", "replace_relic", "melt_wax_relic"):
                loose.add("relic_n")
            elif do in ("gain_potion", "fill_potion_slots", "gain_potion_slots"):
                loose.add("potion_n")
            elif do.startswith("offer_"):
                loose.update(("rw_cards", "rw_relics", "rw_potions", "rw_special"))
            elif do in ("lose_gold", "gain_gold"):
                loose.add("gold")
    return exp, ench, refs, loose, who


def _ups(deck):
    return sum(n for (_, up, _, _), n in deck.items() if up)


_UPG = {}


def _upgradable(model_id):
    if model_id not in _UPG:
        t = sim.public_card_template(CARD_ID[model_id], False)   # maxUpgrade -1: upgradable without limit
        _UPG[model_id] = t["maxUpgrade"] > 0 or t["maxUpgrade"] < 0
    return _UPG[model_id]


def observe(before, after):
    o = {"gold": after["gold"], "hp": after["hp"], "maxHp": after["maxHp"], "deck_n": sum(after["deck"].values()),
         "upgraded": _ups(after["deck"]), "relic_n": sum(after["relics"].values()),
         "potion_n": sum(after["potions"].values()), "rw_cards": after["rw_cards"],
         "rw_relics": sum(after["rw_relics"].values()), "rw_potions": sum(after["rw_potions"].values()),
         "rw_special": sum(after["rw_special"].values()), "flow": after["flow"]}
    return o


def judge(key, clauses, hint, before, after):
    exp, ench, refs, loose, who = model(clauses, hint, before, after)
    obs = observe(before, after)
    for ch in [c for c in exp if c.startswith("hint_sign:")]:
        obs[ch] = "+" if hint[ch.split(":")[1]] > 0 else "-"
    bad = {}                                     # channel -> (expected, observed)
    for ch, v in exp.items():
        if ch in loose:
            continue
        if obs[ch] != v:
            bad[ch] = (v, obs[ch])
    if "ench" not in loose:
        got = collections.Counter()
        for (m, up, e, amt), n in (after["deck"] - before["deck"]).items():
            if e:
                got[e] += n
        for (m, up, e, amt), n in (before["deck"] - after["deck"]).items():
            if e:
                got[e] -= n
        got = +got
        if got != ench:
            bad["ench"] = (dict(ench), dict(got))
    if "deck_cards" not in who and not loose & {"deck_n", "deck_cards"} and not bad.get("deck_n"):
        # deck content changes without a deck clause (beyond upgrades / enchantments)
        strip = lambda d: collections.Counter({m: n for (m, _, _, _), n in d.items()}) if d else d
        base = lambda d: collections.Counter(m for (m, _, _, _), n in d.items() for _ in range(n))
        added, gone = base(after["deck"]) - base(before["deck"]), base(before["deck"]) - base(after["deck"])
        allowed_add = sum(clauses[i]["amount"].get("const", 0) for i in who["deck_n"]
                          if clauses[i]["do"] in ("add_card", "copy_to_deck"))
        if not who["deck_n"] and (added or gone):
            bad["deck_cards"] = ({}, {"added": dict(added), "removed": dict(gone)})
    # Transforms: as many cards change identity as the clauses say (deck size unchanged by them).
    tf = [i for i in who["deck_cards"] if clauses[i]["do"] == "transform_card"]
    if not loose & {"deck_n", "deck_cards"} and not bad.get("deck_n"):
        base = lambda d: collections.Counter(m for (m, _, _, _), n in d.items() for _ in range(n))
        gone = sum((base(before["deck"]) - base(after["deck"])).values())
        removed = sum(amount(clauses[i], hint) for i in who["deck_n"] if clauses[i]["do"] == "remove_card")
        want = sum(amount(clauses[i], hint) for i in tf) + removed
        if gone != want:
            bad["transformed"] = (want, gone)
            who["transformed"] = tf or who["deck_n"]
    # Relics that change with no relic clause (a trade keeps the count).
    if not who["relic_n"] and "relic_n" not in loose and after["relics"] != before["relics"]:
        bad["relics"] = ({}, {"gained": dict(after["relics"] - before["relics"]), "lost": dict(before["relics"] - after["relics"])})
    for ch, ref, n in refs:
        if ch == "deck":
            d = lambda s: sum(c for (m, _, _, _), c in s["deck"].items() if m == ref)
            if d(after) - d(before) < n:
                bad["deck_ref:" + ref] = (n, d(after) - d(before))
        elif ch == "deck_gone":
            d = lambda s: sum(c for (m, _, _, _), c in s["deck"].items() if m == ref)
            if d(before) - d(after) < n:
                bad["deck_gone:" + ref] = (n, d(before) - d(after))
        elif ch == "relics":
            if (after["relics"] - before["relics"])[ref] < n:
                bad["relic_ref:" + ref] = (n, dict(after["relics"] - before["relics"]))
        elif ch == "relics_gone":
            if (before["relics"] - after["relics"])[ref] < n:
                bad["relic_gone:" + ref] = (n, dict(before["relics"] - after["relics"]))
        elif ch == "potions_gone":
            if (before["potions"] - after["potions"])[ref] < n:
                bad["potion_gone:" + ref] = (n, dict(before["potions"] - after["potions"]))
        elif ch == "rw_potions":
            if after["rw_potions"][ref] < n:
                bad["rw_potion_ref:" + ref] = (n, dict(after["rw_potions"]))
    return bad, who


def explore(seed, event, out, depth=0, rc=None, path=()):
    rc = rc or setup(seed, event)
    if rc.screen != sim.RunScreen.EVENT or rc.event_page == 127 or depth > 10:
        return
    for a in rc.legal_actions():
        if a[0] != CHOICE:
            continue
        key = simulator_event_option(rc, a[1], sim)
        hint = hints(rc, key)
        before = state(rc)
        nxt = rc.clone()
        nxt.step(*a)
        pick(nxt)
        after = state(nxt)
        out.append((event, seed, path + (key,), key, hint, before, after))
        if after["flow"].startswith("more:") and len(path) < 10:
            explore(seed, event, out, depth + 1, nxt, path + (key,))


def fights(probe):
    """after_combat_win clauses: open the event in the probe, take the fight, win it, look at the rewards."""
    cases = {"BATTLEWORN_DUMMY": [[["choose", i]] for i in range(3)],
             "PUNCH_OFF": [[["choose", 1], ["choose", 0]]],
             "THE_LANTERN_KEY": [[["choose", 1], ["choose", 0]]]}
    rows = []
    deck = ["STRIKE_IRONCLAD"] * 5 + ["DEFEND_IRONCLAD"] * 4 + ["BASH", "ANGER", "SHRUG_IT_OFF"]
    for event, paths in cases.items():
        for acts in paths:
            sc = {"mode": "run", "gold": 300, "deck": deck, "player_hp": 70,
                  "actions": [["event", event]] + acts + [["kill"]]}
            out = subprocess.run([probe], input=json.dumps([sc]), capture_output=True, text=True)
            steps = json.loads(out.stdout)[0]["steps"]
            before, after = steps[0], steps[-1]
            rows.append((event, acts, before, after))
    return rows


def fight_key(event, acts):
    if event == "BATTLEWORN_DUMMY":
        return f"BATTLEWORN_DUMMY.pages.INITIAL.options.SETTING_{acts[0][1] + 1}"
    return {"PUNCH_OFF": "PUNCH_OFF.pages.I_CAN_TAKE_THEM.options.FIGHT",
            "THE_LANTERN_KEY": "THE_LANTERN_KEY.pages.KEEP_THE_KEY.options.FIGHT"}[event]


def check_fights(probe, rows=None):
    res = []
    for event, acts, before, after in rows if rows is not None else fights(probe):
        key = fight_key(event, acts)
        cls = OPTIONS[key]["clauses"]
        rw = after["rewards"]
        exp = {"relics": 0, "potions": 0, "special": 0, "upgraded": 0, "gold_reward": "some", "special_ids": []}
        for cl in cls:
            if cl["do"] == "skip_combat_rewards":
                exp["gold_reward"] = 0
            if not cl.get("if", {}).get("after_combat_win"):
                continue
            n = cl["amount"]["const"]
            if cl["do"] == "offer_relic":
                exp["relics"] += n
            elif cl["do"] == "offer_potion":
                exp["potions"] += n
            elif cl["do"] == "offer_card_reward" and cl.get("ref"):
                exp["special"] += n
                exp["special_ids"] += [cl["ref"]] * n
            elif cl["do"] == "upgrade_card":
                exp["upgraded"] += n
        ups = lambda s: sum(1 for c in s["deck"] if c["up"])
        obs = {"relics": len(rw["relics"]), "potions": len(rw["potions"]), "special": len(rw["special"]),
               "upgraded": ups(after) - ups(before), "gold_reward": "some" if rw["gold"] > 0 else rw["gold"],
               "special_ids": sorted(SIM_TO_PUB.get("CARD." + c["key"], "CARD." + c["key"]) for c in rw["special"])}
        exp["special_ids"].sort()
        # a fight with the ordinary rewards also drops a potion by chance: allow that one extra potion
        if exp["gold_reward"] == "some" and obs["potions"] == exp["potions"] + 1:
            obs["potions"] -= 1
        bad = {k: (exp[k], obs[k]) for k in exp if exp[k] != obs[k]}
        res.append((key, bad, obs))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", default=str(REPO / "sim/build/effect_probe"))
    ap.add_argument("--seeds", type=int, default=8)
    ap.add_argument("--only")
    ap.add_argument("--json")
    args = ap.parse_args()
    runs = []
    for event in EVENT_ID:
        if event in SKIP_EVENTS or (args.only and event != args.only):
            continue
        for s in range(args.seeds):
            explore(f"EVOPT{s}", event, runs)
    seen = collections.Counter()
    status = collections.defaultdict(lambda: collections.Counter())   # (entry, clause index) -> outcomes
    findings, missing = [], set()
    for event, seed, path, key, hint, before, after in runs:
        ek = option_effect_key(key)
        if ek not in OPTIONS:
            missing.add(key)
            continue
        seen[ek] += 1
        cls = OPTIONS[ek]["clauses"]
        bad, who = judge(key, cls, hint, before, after)
        blamed = set()
        for ch in bad:
            base = ch.split(":")[0]
            idx = who.get({"deck_ref": "deck_ref", "deck_gone": "deck_n", "relic_ref": "relic_n", "relic_gone": "relic_n",
                           "potion_gone": "potion_n", "rw_potion_ref": "rw_potions"}.get(base, base), [])
            blamed.update(idx)
            findings.append({"key": key, "seed": seed, "path": list(path), "channel": ch, "expected": bad[ch][0],
                             "observed": bad[ch][1], "explained_by": idx})
        for i, cl in enumerate(cls):
            if cl.get("if", {}).get("after_combat_win"):
                continue
            status[(ek, i)]["fail" if i in blamed else "pass"] += 1
    if Path(args.probe).exists() and not args.only:
        for key, bad, obs in check_fights(args.probe):
            seen[key] += 1
            for i, cl in enumerate(OPTIONS[key]["clauses"]):
                if cl.get("if", {}).get("after_combat_win") or cl["do"] == "skip_combat_rewards":
                    status[(key, i)]["fail" if bad else "pass"] += 1
            for ch, (e, o) in bad.items():
                findings.append({"key": key, "seed": "probe", "path": [], "channel": ch, "expected": e, "observed": o,
                                 "explained_by": []})
    rows = []
    for ek, entry in OPTIONS.items():
        for i, cl in enumerate(entry["clauses"]):
            st = status.get((ek, i))
            s = "untested" if not st else ("fail" if st["fail"] else "pass")
            rows.append({"key": ek, "do": cl["do"], "status": s, "runs": dict(st or {})})
    unexplained = [f for f in findings if not f["explained_by"]]
    for f in findings:
        print(f"{'UNEXPLAINED' if not f['explained_by'] else 'mismatch':11s} {f['key']} [{f['seed']}] {f['channel']}: "
              f"expected {f['expected']} observed {f['observed']}")
    for k in sorted(missing):
        print("NO ENTRY   ", k)
    never = [ek for ek in OPTIONS if not seen[ek]]
    tally = collections.Counter(r["status"] for r in rows)
    print(f"\n{len(runs)} option runs; {len(OPTIONS)} entries, {len(OPTIONS) - len(never)} exercised; "
          f"clauses: " + ", ".join(f"{k} {v}" for k, v in sorted(tally.items())) +
          f"; unexplained changes {len(unexplained)}; keys with no entry {len(missing)}")
    if never and not args.only:
        print("never reached:", ", ".join(never))
    if args.json:
        Path(args.json).write_text(json.dumps({"rows": rows, "findings": findings, "missing": sorted(missing),
                                               "never": never}, indent=1, ensure_ascii=False, default=str) + "\n")
    sys.exit(1 if tally["fail"] or unexplained or missing else 0)


if __name__ == "__main__":
    main()
