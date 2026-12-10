"""Structured effect catalog (train/spire_rl/public_effects.json, docs/effect-catalog.md).

Pure JSON checks: vocabulary, model IDs, card variable names, power expansion and coverage.
No simulator or numpy needed, so it also runs on machines without the training environment.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "spire_rl"
EFFECTS = json.loads((ROOT / "public_effects.json").read_text())
CATALOG = json.loads((ROOT / "public_catalog.json").read_text())
NATIVE = Path(__file__).resolve().parents[2] / "artifacts/native-source/v0.111.0/MegaCrit/sts2/Core/Models"

# Ironclad pool power cards (CardPools/IroncladCardPool.cs, CardType.Power); TANK is MultiplayerOnly.
IRONCLAD_POWER_CARDS = (
    "AGGRESSION", "BARRICADE", "CORRUPTION", "CRIMSON_MANTLE", "CRUELTY", "DARK_EMBRACE", "DEMON_FORM",
    "FEEL_NO_PAIN", "HELLRAISER", "INFERNO", "INFLAME", "JUGGERNAUT", "JUGGLING", "PYRE", "RUPTURE",
    "STAMPEDE", "STONE_ARMOR", "UNMOVABLE", "VICIOUS")


# Powers only monsters apply (DEVLOG 67; GUARDED is multiplayer-only) plus the shared ones monsters use.
MONSTER_POWERS = (
    "ASLEEP", "BACK_ATTACK_LEFT", "BACK_ATTACK_RIGHT", "BATTLEWORN_DUMMY_TIME_LIMIT", "BURROWED", "CHAINS_OF_BINDING",
    "CONSTRICT", "CRAB_RAGE", "CURL_UP", "ENRAGE", "ESCAPE_ARTIST", "FLUTTER", "HARD_TO_KILL", "HIGH_VOLTAGE",
    "IMBALANCED", "INFESTED", "NEMESIS", "PAINFUL_STABS", "PAPER_CUTS", "PERSONAL_HIVE", "PLOW", "RAMPART",
    "RAVENOUS", "REATTACH", "RINGING", "SHRIEK", "SKITTISH", "SLIPPERY", "SLOW", "SLUMBER", "SMOGGY", "SOAR", "SUCK",
    "SWIPE", "TANGLED", "TAINTED", "TENDER", "TERRITORIAL", "THIEVERY", "VITAL_SPARK", "HARDENED_SHELL", "GALVANIC",
    "SURROUNDED", "ADAPTABLE", "ILLUSION", "MINION", "STEAM_ERUPTION", "STOCK", "SURPRISE", "HEIST", "HATCH",
    "POSSESS_SPEED", "POSSESS_STRENGTH", "DAMPEN", "WITHERING_PRESENCE",
    "VULNERABLE", "WEAK", "FRAIL", "ARTIFACT", "RITUAL", "THORNS", "INTANGIBLE", "DEXTERITY", "STRENGTH", "PLATING")


# Relics whose native hooks all act inside a combat (DEVLOG 78; Ironclad-obtainable, implemented).
COMBAT_RELICS = (
    "AKABEKO", "ANCHOR", "BAG_OF_MARBLES", "BAG_OF_PREPARATION", "BEATING_REMNANT", "BELLOWS", "BING_BONG",
    "BLESSED_ANTLER", "BLOOD_VIAL", "BONE_TEA", "BOOK_OF_FIVE_RINGS", "BOOMING_CONCH", "BREAD", "BRIMSTONE",
    "CANDELABRA", "CAPTAINS_WHEEL", "CHANDELIER", "CHARONS_ASHES", "CHEMICAL_X", "CHOICES_PARADOX", "CLOAK_CLASP",
    "CROSSBOW", "DARKSTONE_PERIAPT", "DAUGHTER_OF_THE_WIND", "DELICATE_FROND", "DEMON_TONGUE", "DIAMOND_DIADEM",
    "DRAGON_FRUIT", "FAKE_ANCHOR", "FAKE_BLOOD_VIAL", "FAKE_ORICHALCUM", "FAKE_STRIKE_DUMMY", "FESTIVE_POPPER",
    "FIDDLE", "FORGOTTEN_SOUL", "GAMBLING_CHIP", "GAME_PIECE", "HORN_CLEAT", "ICE_CREAM", "INTIMIDATING_HELMET",
    "IRON_CLUB", "JEWELED_MASK", "LANTERN", "LIZARD_TAIL", "LOST_WISP", "LUCKY_FYSH", "MEAT_ON_THE_BONE",
    "MERCURY_HOURGLASS", "MINIATURE_CANNON", "MR_STRUGGLES", "MUMMIFIED_HAND", "MYSTIC_LIGHTER", "NUNCHAKU",
    "ORICHALCUM", "PAELS_BLOOD", "PARRYING_SHIELD", "PEN_NIB", "PETRIFIED_TOAD", "RADIANT_PEARL", "RAZOR_TOOTH",
    "RED_MASK", "REPTILE_TRINKET", "ROYAL_POISON", "SAI", "SCREAMING_FLAGON", "SEAL_OF_GOLD", "SELF_FORMING_CLAY",
    "SPARKLING_ROUGE", "SPIKED_GAUNTLETS", "STRIKE_DUMMY", "STURDY_CLAMP", "TEA_OF_DISCOURTESY", "THE_ABACUS",
    "THE_BOOT", "TOASTY_MITTENS", "TOOLBOX", "TUNGSTEN_ROD", "TUNING_FORK", "UNCEASING_TOP", "VERY_HOT_COCOA",
    "VEXING_PUZZLEBOX", "WHISPERING_EARRING")


def _exported_power_variables():
    """Power dynamicVars the public view exports (public_obs._powers required_variables)."""
    import re
    src = (ROOT / "public_obs.py").read_text()
    block = src[src.index("required_variables = {"):src.index("}.get(ident, ())")]
    return {(k, v) for k, v in re.findall(r'"(POWER\.[A-Z_]+)": \("(\w+)",\)', block)}


def _models(category):
    return set(CATALOG["models"][category])


def _clauses():
    for ident, entry in EFFECTS["entries"].items():
        for clause in entry["clauses"]:
            yield ident, clause


def test_format_and_vocabulary():
    assert EFFECTS["format"] == "spire.effects/1"
    vocab = EFFECTS["vocab"]
    for ident, clause in _clauses():
        assert clause["when"] in vocab["when"], (ident, clause)
        assert clause["do"] in vocab["do"], (ident, clause)
        assert clause["to"] in vocab["to"], (ident, clause)
        for key in clause.get("if", {}):
            assert key in vocab["if"], (ident, key)
        amount = clause["amount"]
        assert len(amount) == 1 and next(iter(amount)) in ("var", "stacks", "const"), (ident, amount)


def test_every_id_is_a_public_model():
    for ident, clause in _clauses():
        category = ident.split(".", 1)[0]
        assert ident in _models(category), ident
        for ref in (clause.get("ref"), clause.get("if", {}).get("power_is")):
            if ref is not None:
                assert ref in _models(ref.split(".", 1)[0]), (ident, ref)


def test_card_amount_variables_exist_on_the_card():
    for ident, clause in _clauses():
        var = clause["amount"].get("var")
        if ident.startswith("CARD.") and var is not None:
            names = {name for variant in CATALOG["cardVars"][ident] for name in variant}
            assert var in names, (ident, var)


def test_power_amount_variables_are_exported():
    exported = _exported_power_variables()
    assert ("POWER.SLOW_POWER", "SlowAmount") in exported     # the parser itself works
    for ident, clause in _clauses():
        for value in (clause["amount"], *clause.get("if", {}).values()):
            if ident.startswith("POWER.") and isinstance(value, dict) and "var" in value:
                assert (ident, value["var"]) in exported, (ident, value["var"])


def test_monster_powers_are_covered():
    missing = [p for p in MONSTER_POWERS if f"POWER.{p}_POWER" not in EFFECTS["entries"]]
    assert not missing, missing


def test_combat_relics_are_covered():
    missing = [r for r in COMBAT_RELICS if "RELIC." + r not in EFFECTS["entries"]]
    assert len(COMBAT_RELICS) == 82 and not missing, missing


# Relics in the registry (public_catalog models) with no entry: other characters' pools and the event relics
# only they can get (docs/item-audit.json "not-implemented", DEVLOG 58: Ironclad never sees them), Twisted
# Funnel (Silent pool) and the deprecated placeholder ("out-of-scope").  Every other relic must have an entry
# (DEVLOG 79: 262, Driftwood and Sea Glass come from the Orobas ancient).
NOT_IRONCLAD_RELICS = frozenset((
    "BIG_HAT", "BONE_FLUTE", "BOOKMARK", "BOOK_REPAIR_KNIFE", "BOUND_PHYLACTERY", "FUNERARY_MASK", "IVORY_TILE",
    "UNDYING_SIGIL", "PHYLACTERY_UNBOUND",                                                      # Necrobinder
    "CRACKED_CORE", "DATA_DISK", "EMOTION_CHIP", "GOLD_PLATED_CABLES", "METRONOME", "POWER_CELL",
    "RUNIC_CAPACITOR", "SYMBIOTIC_VIRUS", "INFUSED_CORE",                                       # Defect
    "DIVINE_RIGHT", "FENCING_MANUAL", "GALACTIC_DUST", "LUNAR_PASTRY", "MINI_REGENT", "ORANGE_DOUGH", "REGALITE",
    "VITRUVIAN_MINION", "DIVINE_DESTINY",                                                       # Regent
    "HELICAL_DART", "NINJA_SCROLL", "PAPER_KRANE", "RING_OF_THE_SNAKE", "SNECKO_SKULL", "TINGSHA",
    "TOUGH_BANDAGES", "TWISTED_FUNNEL", "RING_OF_THE_DRAKE",                                    # Silent
    "DEPRECATED_RELIC"))


def test_every_ironclad_relic_has_an_entry():
    relics = {r[len("RELIC."):] for r in CATALOG["models"]["RELIC"] if r}
    have = {i[len("RELIC."):] for i in EFFECTS["entries"] if i.startswith("RELIC.")}
    assert NOT_IRONCLAD_RELICS <= relics
    assert not have & NOT_IRONCLAD_RELICS, sorted(have & NOT_IRONCLAD_RELICS)
    missing = sorted(relics - NOT_IRONCLAD_RELICS - have)
    assert not missing, missing
    assert len(have) == 262


def test_every_implemented_potion_has_an_entry():
    """DEVLOG 80: the 52 potions docs/item-audit.json marks "ok"; the other 13 are other characters' (not
    implemented in the simulator) or out of scope (Cosmic Concoction, Ghost in a Jar, the deprecated one)."""
    not_ironclad = {"BONE_BREW", "CUNNING_POTION", "ESSENCE_OF_DARKNESS", "FOCUS_POTION", "KINGS_COURAGE",
                    "POISON_POTION", "POTION_OF_CAPACITY", "POTION_OF_DOOM", "POT_OF_GHOULS", "STAR_POTION",
                    "COSMIC_CONCOCTION", "GHOST_IN_A_JAR", "DEPRECATED_POTION"}
    potions = {p[len("POTION."):] for p in CATALOG["models"]["POTION"] if p}
    have = {i[len("POTION."):] for i in EFFECTS["entries"] if i.startswith("POTION.")}
    assert not_ironclad <= potions, sorted(not_ironclad - potions)
    assert not have & not_ironclad and not sorted(potions - not_ironclad - have) and len(have) == 52


def test_relic_amounts_are_constants():
    """Relics export no live dynamicVars in the public view: their amounts are written as constants."""
    for ident, clause in _clauses():
        if ident.startswith("RELIC."):
            assert "const" in clause["amount"], (ident, clause)


def test_applied_powers_can_be_expanded():
    for ident, clause in _clauses():
        if ident.startswith(("CARD.", "RELIC.")) and clause["do"] == "apply_power":
            assert clause["ref"] in EFFECTS["entries"], (ident, clause["ref"])


def test_ironclad_power_cards_are_covered():
    missing = [c for c in IRONCLAD_POWER_CARDS if "CARD." + c not in EFFECTS["entries"]]
    assert not missing, missing


# Multiplayer-only cards of the pools an Ironclad run can draw from (item audit: out-of-scope).
MULTIPLAYER_CARDS = {"BLAZE", "DEMONIC_SHIELD", "MIDNIGHT", "OUTRAGE", "TANK", "BEACON_OF_HOPE", "BELIEVE_IN_YOU",
                     "COORDINATE", "GANG_UP", "HUDDLE_UP", "INTERCEPT", "KNOCKDOWN", "LIFT", "MIMIC", "RALLY",
                     "TAG_TEAM", "THE_BALL"}
IRONCLAD_RUN_POOLS = ("Ironclad", "Colorless", "Curse", "Event", "Status", "Token", "Quest")


def test_every_card_an_ironclad_run_can_meet_has_an_entry():
    """DEVLOG 81: 214 entries = 19 power cards + 195 others; with native source, every pool card is checked."""
    cards = {k for k in EFFECTS["entries"] if k.startswith("CARD.")}
    assert len(cards) == 214
    if not NATIVE.is_dir():
        return
    import re
    public = {p.replace("_", ""): p for p in CATALOG["models"]["CARD"] if p}
    for pool in IRONCLAD_RUN_POOLS:
        for name in re.findall(r"Card<(\w+)>", (NATIVE / f"CardPools/{pool}CardPool.cs").read_text()):
            ident = public["CARD." + name.upper()]
            if ident[len("CARD."):] not in MULTIPLAYER_CARDS:
                assert ident in cards, (pool, ident)


def test_every_enchantment_has_an_entry_with_its_eligibility():
    """DEVLOG 82: 21 enchantments; Slumbering Essence (not in the simulator) and the deprecated one are left out."""
    skip = {"ENCHANTMENT.SLUMBERING_ESSENCE", "ENCHANTMENT.DEPRECATED_ENCHANTMENT"}
    for ident in CATALOG["models"]["ENCHANTMENT"]:
        if ident in skip:
            continue
        clauses = EFFECTS["entries"][ident]["clauses"]
        assert sum(c["do"] == "can_enchant" for c in clauses) == 1, ident
        for c in clauses:
            assert c["do"] != "can_enchant" or c["when"] == "enchantable", ident


def test_gains_block_rules_are_known():
    assert set(CATALOG["cardGainsBlock"].values()) <= {"always", "skill_variant", "parry"}
    assert CATALOG["cardGainsBlock"]["CARD.DEFEND_IRONCLAD"] == "always"


def test_sources_exist_when_native_source_is_present():
    if not NATIVE.is_dir():
        return
    for ident, entry in EFFECTS["entries"].items():
        assert (NATIVE / entry["source"]).is_file(), (ident, entry["source"])


def test_effects_match_the_simulator():
    """Counterfactual check of every clause against the C++ simulator (DEVLOG 75).

    Needs the probe: python train/scripts/verify_effects.py --build --cxx <c++>.
    """
    import subprocess
    import sys

    import pytest
    probe = ROOT.parents[1] / "sim/build/effect_probe"
    if not probe.exists():
        pytest.skip("effect probe not built")
    script = ROOT.parent / "scripts/verify_effects.py"
    out = subprocess.run([sys.executable, str(script), "--probe", str(probe)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout[-3000:]
    # Completeness (DEVLOG 76): no visible difference the catalog does not account for.
    out = subprocess.run([sys.executable, str(script), "--probe", str(probe), "--completeness"],
                         capture_output=True, text=True)
    assert out.returncode == 0 and "0 with unexplained differences" in out.stdout, out.stdout[-3000:]


# --- Event and ancient options (DEVLOG 83) ---------------------------------------------------------

REPO = Path(__file__).resolve().parents[2]
OPTION_VARS = {"goldDelta", "hpDelta", "maxHpDelta"}     # |hint field| of the option's public hint


def _option_clauses():
    for key, entry in EFFECTS["options"].items():
        for clause in entry["clauses"]:
            yield key, clause


def test_event_option_vocabulary_and_ids():
    vocab = EFFECTS["vocab"]
    for key, clause in _option_clauses():
        assert clause["when"] == "event_option", (key, clause)
        assert clause["do"] in vocab["do"] and clause["to"] in vocab["to"], (key, clause)
        for k in clause.get("if", {}):
            assert k in vocab["if"], (key, k)
        amount = clause["amount"]
        assert len(amount) == 1 and next(iter(amount)) in ("var", "const"), (key, amount)
        assert amount.get("var", "goldDelta") in OPTION_VARS, (key, amount)
        for ref in (clause.get("ref"), clause.get("if", {}).get("card_is")):
            if ref is not None:
                assert ref in _models(ref.split(".", 1)[0]), (key, ref)
    if NATIVE.is_dir():
        for key, entry in EFFECTS["options"].items():
            assert (NATIVE / entry["source"]).is_file(), (key, entry["source"])


def _all_option_keys():
    """Every option text key an event or ancient can show: the static tables of parity/event_contract.py
    plus the dynamic ones sim/bindings/event_contract.inc builds (dish and rider names parsed from it)."""
    import re
    import sys
    sys.path.insert(0, str(REPO))
    from parity.event_contract import INITIAL_OPTIONS, PAGES
    keys = set()
    k = lambda ev, page, opt: f"{ev}.pages.{page}.options.{opt}"
    for ev, opts in INITIAL_OPTIONS.items():
        keys.update(k(ev, "INITIAL", o) for o in opts)
    for (ev, _), opts in PAGES.items():
        keys.update(k(ev, *o.split(".")) for o in opts)
    keys.add(k("SELF_HELP_BOOK", "INITIAL", "NO_OPTIONS"))
    inc = (REPO / "sim/bindings/event_contract.inc").read_text()
    array = lambda name: re.findall(r'"([A-Z_]+)"', re.search(name + r"\[\]=\{([^}]*)\}", inc).group(1))
    keys.update(k("ENDLESS_CONVEYOR", "ALL", d) for d in array("dishes"))
    keys.add(k("ENDLESS_CONVEYOR", "GRAB_SOMETHING_OFF_THE_BELT", "LEAVE"))
    keys.add(k("ENDLESS_CONVEYOR", "INITIAL", "OBSERVE_CHEF"))
    keys.update(k("TINKER_TIME", "CHOOSE_CARD_TYPE", t) for t in array("types") if t)
    keys.update(k("TINKER_TIME", "CHOOSE_RIDER", r) for r in array("riders") if r)
    keys.update(k("TRIAL", c, v) for c in array("cases") for v in ("GUILTY", "INNOCENT"))
    keys.update(k("RELIC_TRADER", "INITIAL", c) for c in array("choices"))
    keys.add("PROCEED")
    keys.update(k("COLORFUL_PHILOSOPHERS", "INITIAL", p) for p in ("IRONCLAD", "SILENT", "DEFECT", "NECROBINDER", "REGENT"))
    for n in range(1, 5):
        keys.add(k("TABLET_OF_TRUTH", f"DECIPHER_{n}", "DECIPHER"))
    keys.add(k("TABLET_OF_TRUTH", "DECIPHER", "GIVE_UP"))
    sfx = lambda n: "LOOP" if n >= 7 else str(n)
    keys.update(k("SLIPPERY_BRIDGE", f"HOLD_ON_{sfx(n)}", f"HOLD_ON_{sfx(n + 1)}") for n in range(8))
    keys.update({k("COLOSSAL_FLOWER", "INITIAL", "EXTRACT_CURRENT_PRIZE_1"), k("COLOSSAL_FLOWER", "INITIAL", "REACH_DEEPER_1"),
                 k("COLOSSAL_FLOWER", "REACH_DEEPER_1", "EXTRACT_CURRENT_PRIZE_2"), k("COLOSSAL_FLOWER", "REACH_DEEPER_1", "REACH_DEEPER_2"),
                 k("COLOSSAL_FLOWER", "REACH_DEEPER_2", "EXTRACT_INSTEAD"), k("COLOSSAL_FLOWER", "REACH_DEEPER_2", "POLLINOUS_CORE")})
    keys.update("DOLL_ROOM.choice.RELIC." + r for r in ("DAUGHTER_OF_THE_WIND", "MR_STRUGGLES", "BING_BONG"))
    keys.add("THE_FUTURE_OF_POTIONS.pages.INITIAL.options.POTION@0:POTION.FIRE_POTION:ATTACK")
    keys.update({"RELIC.GOLDEN_PEARL", "DARV.pages.INITIAL.options.DUSTY_TOME"})
    return keys


def test_every_event_option_key_has_an_entry():
    from spire_rl.public_effects import option_effect_key
    keys = _all_option_keys()
    assert len(keys) > 150
    missing = sorted(key for key in keys if option_effect_key(key) not in EFFECTS["options"])
    assert not missing, missing
    used = {option_effect_key(key) for key in keys}
    assert set(EFFECTS["options"]) <= used, sorted(set(EFFECTS["options"]) - used)   # no stale entries


def test_option_effect_key_normalisation():
    from spire_rl.public_effects import option_effect_key, option_effects
    assert option_effect_key("RELIC.NEOWS_TORMENT") == "ANCIENT.RELIC"
    assert option_effect_key("OROBAS.pages.INITIAL.options.SEA_GLASS") == "ANCIENT.RELIC"
    assert option_effect_key("DOLL_ROOM.choice.RELIC.BING_BONG") == "DOLL_ROOM.choice.RELIC"
    assert option_effect_key("THE_FUTURE_OF_POTIONS.pages.INITIAL.options.POTION@2:POTION.X:SKILL") == \
        "THE_FUTURE_OF_POTIONS.pages.INITIAL.options.POTION"
    assert option_effect_key("ABYSSAL_BATHS.pages.ALL.options.LINGER") == "ABYSSAL_BATHS.pages.ALL.options.LINGER"
    assert option_effects("NOT_AN_EVENT.pages.INITIAL.options.X") is None


def test_event_option_effects_match_the_simulator():
    """Every option of every event, taken on a prepared run, against the simulator (DEVLOG 83).

    Needs the built sts2_sim extension; the event fights also need the probe (else they are skipped).
    """
    import subprocess
    import sys

    import pytest
    if not list((REPO / "sim/build").glob("sts2_sim*.so")) and not list((REPO / "sim/build").glob("sts2_sim*.pyd")):
        pytest.skip("simulator extension not built")
    script = ROOT.parent / "scripts/verify_event_options.py"
    out = subprocess.run([sys.executable, str(script), "--probe", str(REPO / "sim/build/effect_probe")],
                         capture_output=True, text=True)
    assert out.returncode == 0, (out.stdout + out.stderr)[-3000:]
