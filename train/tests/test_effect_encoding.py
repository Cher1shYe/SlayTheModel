"""DEVLOG 84: the structured effect catalog enters the network (effect_encoding.py + net.EffectEncoder)."""
import random

import numpy as np
import pytest

from spire_rl import effect_encoding as ee
from spire_rl.public_effects import catalog

from test_public_effects import _all_option_keys


def test_tables_cover_every_entry_and_option():
    t = ee.tables()
    cat = catalog()
    n_clauses = sum(len(e["clauses"]) for e in cat["entries"].values()) + sum(len(e["clauses"]) for e in cat["options"].values())
    assert len(t["owner"]) == n_clauses
    owners = set(t["owner"].tolist())
    assert {ee.model_index(k) for k, e in cat["entries"].items() if e["clauses"]} == owners - {
        o for o in owners if o >= t["sizes"]["models"]}
    n_models = t["sizes"]["models"]
    assert {n_models + i for i, k in enumerate(ee.option_keys()) if cat["options"][k]["clauses"]} == {
        o for o in owners if o >= n_models}
    assert (t["owner_scale"][list(owners)] > 0).all() and t["owner_scale"][0] == 0
    # every entry (also an empty one) is marked known; model 0 and models without entries are not
    assert t["owner_known"].sum() == len(cat["entries"]) + len(cat["options"]) and t["owner_known"][0] == 0
    assert t["owner_known"][ee.model_index("CARD.CLUMSY")] == 1 and t["owner_scale"][ee.model_index("CARD.CLUMSY")] == 0
    refs = [c["ref"] for src in ("entries", "options") for e in cat[src].values() for c in e["clauses"] if "ref" in c]
    assert int((t["ref"] > 0).sum()) == len(refs)
    assert np.abs(t["amount_value"]).max() <= 6.0              # bounded inputs (FEATURE_VERSION 12)


def test_model_index_matches_public_obs_ids():
    from spire_rl import public_obs as p
    start, index, _ = ee.model_layout()
    for category, ids in p._IDS.items():
        for key, local in ids.items():
            assert index[key] == start[category] + local


def test_every_event_option_key_has_an_owner():
    missing = [k for k in _all_option_keys() if not ee.option_owner(k)]
    assert not missing
    assert ee.option_owner("RELIC.BURNING_BLOOD") == ee.option_owner("NEOW.pages.INITIAL.options.ANYTHING")
    assert ee.option_owner("NOT_AN_EVENT.pages.INITIAL.options.X") == 0


def test_shared_event_words_link_producers_and_responders():
    t = ee.tables()
    def clauses(model_id):
        rows = t["owner"] == ee.model_index(model_id)
        return set(t["event_when"][rows].tolist()), set(t["event_do"][rows].tolist())
    _, grit_do = clauses("CARD.TRUE_GRIT")
    embrace_when, _ = clauses("POWER.DARK_EMBRACE_POWER")
    fnp_when, _ = clauses("POWER.FEEL_NO_PAIN_POWER")
    exhaust = sorted(ee.EVENTS).index("exhaust") + 1
    assert exhaust in grit_do and exhaust in embrace_when and exhaust in fnp_when


def _sim_states(seeds, steps=300):
    from spire_rl import public_obs as p
    from spire_rl.sim import sim
    for seed in seeds:
        rng = random.Random(seed)
        rc = sim.RunContext(); rc.init(seed, 10)
        for _ in range(steps):
            if rc.is_terminal:
                break
            s = p.from_simulator(rc)
            if not s.actions:
                break
            yield s
            plays = [i for i, a in enumerate(s.actions) if a.key.kind == "play"]
            p.step_simulator(rc, s, rng.choice(plays) if plays and rng.random() < 0.8 else rng.randrange(len(s.actions)))


def test_event_and_ancient_candidates_carry_their_option_owner():
    pytest.importorskip("spire_rl.sim")
    from spire_rl import public_obs as p
    found = 0
    for s in _sim_states(range(5200, 5212)):
        o = p.encode(s)
        assert o.cand_eff.shape == o.cand_type.shape
        for action, eff in zip(s.actions, o.cand_eff):
            if action.key.kind == "event_option":
                assert eff == ee.option_owner(action.key.args[1]) > 0
                found += 1
            elif action.key.kind == "neow_relic":
                assert eff == ee.option_owner("RELIC." + action.key.args[0]) > 0
                found += 1
            else:
                assert eff == 0
    assert found >= 12


# ------------------------------------------------------------------------------- network side
def _net(effects=True, dim=32):
    global torch
    torch = pytest.importorskip("torch")
    from spire_rl import net as N
    from spire_rl import public_obs as p
    torch.manual_seed(0)
    return N.UnifiedNet(N.UnifiedNetConfig(dim=dim, ctx_layers=1, combat_layers=1, heads=2,
                                           observation_schema=p.SCHEMA_ID, effects=effects)).eval()


def test_card_effect_expands_the_power_it_applies():
    """Dark Embrace (card) applies DARK_EMBRACE_POWER: the card's vector depends on the power's own
    clause (card_exhausted -> draw), one level deep; Strike does not."""
    net = _net()
    enc = net.effects
    table = enc.table()
    card, strike = ee.model_index("CARD.DARK_EMBRACE"), ee.model_index("CARD.STRIKE_IRONCLAD")
    word = catalog()["vocab"]["when"].index("card_exhausted") + 1
    grad, = torch.autograd.grad(table[card].sum(), enc.when_emb.weight, retain_graph=True)
    assert grad[word].abs().sum() > 0
    grad, = torch.autograd.grad(table[strike].sum(), enc.when_emb.weight)
    assert grad[word].abs().sum() == 0


def test_same_model_in_every_pile_shares_the_effect_part():
    net = _net()
    from spire_rl import public_obs as p
    from spire_rl import net as N
    enc = net.effects
    table = enc.table()
    offs = N._offsets(p.SCHEMA_ID)
    local = p._IDS["CARD"]["CARD.TRUE_GRIT"]
    kinds = torch.tensor([[2, 7, 16, 17, 18, 19]])            # deck, offer, hand, draw, discard, exhaust
    ids = torch.tensor([[local + int(offs[k]) for k in kinds[0]]])
    out = enc.entity(kinds, ids, torch.zeros(1, 6, p.NUM), table)
    assert torch.allclose(out[0, :1].expand(6, -1), out[0])
    model = ee.model_index("CARD.TRUE_GRIT")
    assert torch.allclose(out[0, 0], enc.model.weight[model] + table[model])
    # a monster has no entry: identity embedding only, no effect vector
    monster = ee.model_index("MONSTER." + p._MODELS["MONSTER"][0].split(".", 1)[1])
    assert table[monster].abs().max() == 0
    # a map point (kind 5) has no model identity: nothing added
    zero = enc.entity(torch.tensor([[5]]), torch.tensor([[int(offs[5]) + 3]]), torch.zeros(1, 1, p.NUM), table)
    assert zero.abs().max() == 0


def test_enchantment_adds_its_effects_to_cards_only():
    net = _net()
    from spire_rl import public_obs as p
    from spire_rl import net as N
    enc = net.effects
    table = enc.table()
    offs = N._offsets(p.SCHEMA_ID)
    num = torch.zeros(1, 2, p.NUM)
    col = p._enchantment_offset(p.ENCHANTMENTS.index("SHARP"))
    num[0, :, col] = 1
    kinds = torch.tensor([[16, 3]])                            # hand card, owned relic
    ids = torch.tensor([[p._IDS["CARD"]["CARD.TRUE_GRIT"] + int(offs[16]), p._IDS["RELIC"]["RELIC.ANCHOR"] + int(offs[3])]])
    with_e = enc.entity(kinds, ids, num, table)
    without = enc.entity(kinds, ids, torch.zeros_like(num), table)
    sharp = ee.model_index("ENCHANTMENT.SHARP")
    assert torch.allclose(with_e[0, 0] - without[0, 0], enc.model.weight[sharp] + table[sharp], atol=1e-6)
    assert torch.equal(with_e[0, 1], without[0, 1])


def test_forward_uses_option_effects_and_stays_finite():
    pytest.importorskip("spire_rl.sim")
    pytest.importorskip("torch")
    from spire_rl import net as N
    from spire_rl import public_obs as p
    from spire_rl import rollout
    obs = []
    for s in _sim_states(range(5300, 5306), steps=200):
        obs.append(p.encode(s))
    with_opts = [o for o in obs if (o.cand_eff > 0).any()]
    assert with_opts
    net = _net()
    batch = N.collate(obs)
    assert torch.equal(N.collate_packed([rollout.pack(o) for o in obs]).cand_eff, batch.cand_eff)
    out = net(batch)
    assert torch.isfinite(out["value"]).all()
    assert torch.isfinite(out["logp"][batch.cmask]).all()
    # the option effect changes the event candidates' scores and nothing else
    b1 = N.collate(with_opts)
    b0 = N.collate(with_opts); b0.cand_eff = torch.zeros_like(b0.cand_eff)
    s1, s0 = net(b1)["logp"], net(b0)["logp"]
    changed = (s1 - s0).abs() > 1e-6
    assert changed[b1.cand_eff > 0].any()
    # without effects the network is the old one: no effect parameters at all
    assert _net(effects=False).effects is None


def test_effect_encoder_cost_is_small():
    net = _net(dim=512)  # skips without torch
    n_eff = sum(p.numel() for p in net.effects.parameters())
    assert n_eff < 2_000_000                                    # about 1.6M at d=512 (model embedding 1534 x 512)
