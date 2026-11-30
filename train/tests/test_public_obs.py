"""Shared actor contract: actual simulator states, public metadata and NoSL.

Synthetic transport rewrites below test encoding/routing, not native game parity.
Native execution parity is checked by parity.compare against recorded host frames.
"""
from copy import deepcopy
import json

import numpy as np
import pytest
import torch

from spire_rl.sim import sim
from spire_rl import public_obs as p
from spire_rl.net import UnifiedNet, UnifiedNetConfig, collate, save, load
from parity.semantic import project_simulator


def initial():
    rc=sim.RunContext();rc.init_seed("PARITY0001",10)
    return rc


def combat():
    rc=initial()
    for _ in range(12):
        if rc.screen==sim.RunScreen.COMBAT:return rc
        state=p.from_simulator(rc)
        preferred=next((i for i,a in enumerate(state.actions) if a.key.kind=="neow_relic" and a.key.args[0]=="GOLDEN_PEARL"),0)
        assert p.step_simulator(rc,state,preferred)
    raise AssertionError("deterministic opening did not enter combat")


def equal_encoding(a,b):
    assert a.in_combat==b.in_combat and a.n_ctx==b.n_ctx
    for field in ("kind","id","num","edges","global_row","player_row","cand_type","cand_index","cand_t1","cand_t2","cand_num"):
        np.testing.assert_array_equal(getattr(a,field),getattr(b,field),err_msg=field)


def test_actual_simulator_public_state_encodes_all_decisions_to_first_combat():
    rc=combat();state=p.from_simulator(rc);obs=p.encode(state)
    assert obs.schema_id==p.SCHEMA_ID and obs.in_combat
    assert len(state.actions)==len(obs.cand_type)>1
    assert any(c["pile"]=="hand" for c in state.facts["cards"])
    assert state.facts["enemies"]
    assert p.differences(state,p.from_simulator(rc.clone()))==[]


def test_actual_hidden_rng_and_draw_resampling_preserve_actor_input():
    rc=combat();before=p.from_simulator(rc);encoded=p.encode(before)
    original_draw=list(rc.battle.draw);different=False
    for seed in range(1,8):
        copy=rc.clone();copy.battle.resample_hidden(seed)
        different|=list(copy.battle.draw)!=original_draw
        state=p.from_simulator(copy)
        assert p.differences(before,state)==[]
        equal_encoding(encoded,p.encode(state))
    assert different,"test must really change the hidden draw order"


def test_transport_ids_unknown_payload_and_unordered_piles_are_not_features():
    rc=combat();projection=project_simulator(rc,sim);raw=sim.public_model_state(rc)
    before=p._common(raw,projection,"simulator")
    altered=deepcopy(raw);altered["seed"]="hidden";altered["rng"]=[999];altered["hiddenDrawOrder"]=[4,3,2,1]
    altered["run"]["futureActs"]=["UNKNOWN"]
    for card in altered["cards"]:card["transportId"]="renamed-"+card["transportId"]
    for card in altered["knownTop"]:card["transportId"]="renamed-"+card["transportId"]
    altered["cards"].reverse()
    after=p._common(altered,projection,"simulator")
    assert p.differences(before,after)==[]
    equal_encoding(p.encode(before),p.encode(after))


def test_missing_fields_fail_with_path_instead_of_zero():
    rc=initial();raw=sim.public_model_state(rc);del raw["cards"][0]["bonusDamage"]
    raw["eventPage"]=sim.event_page_key(rc)
    with pytest.raises(p.ObservationCoverageError,match=r"simulator.cards\[0\].bonusDamage"):
        p._common(raw,project_simulator(rc,sim),"simulator")


def test_visible_dynamic_vars_temporary_keywords_and_slot_change_features():
    rc=combat();state=p.from_simulator(rc);original=p.encode(state)
    for field in ("retainThisTurn","slyThisTurn","dampened"):
        modified=deepcopy(state);card=next(c for c in modified.facts["cards"] if c["pile"]=="hand")
        card[field]=not card[field]
        assert not np.array_equal(original.num,p.encode(modified).num),field
    modified=deepcopy(state);card=next(c for c in modified.facts["cards"] if c["dynamicVars"])
    name,value=card["dynamicVars"][0];card["dynamicVars"]=((name,value+1),)+card["dynamicVars"][1:]
    assert not np.array_equal(original.num,p.encode(modified).num)
    modified=deepcopy(state);modified.facts["enemies"][0]["slotName"]="different-visible-slot"
    assert not np.array_equal(original.num,p.encode(modified).num)


def test_same_public_network_batch_and_checkpoint(tmp_path):
    torch.set_num_threads(1)
    state=p.from_simulator(combat());native=deepcopy(state);native.source="native"
    a,b=p.encode(state),p.encode(native);equal_encoding(a,b)
    cfg=UnifiedNetConfig(dim=32,ctx_layers=1,combat_layers=1,heads=4,observation_schema=p.SCHEMA_ID)
    net=UnifiedNet(cfg).eval();batch=collate([a,b])
    with torch.no_grad():output=net(batch)
    torch.testing.assert_close(output["logp"][0],output["logp"][1],rtol=0,atol=0)
    assert torch.isfinite(output["logp"]).all()
    with pytest.raises(ValueError,match="live visible"):
        net(batch,ctx=net.encode_context(batch))
    path=tmp_path/"public.pt";save(path,net);restored=load(path)
    with torch.no_grad():torch.testing.assert_close(output["logp"],restored(batch)["logp"])


@pytest.mark.parametrize("device", ["cpu", "cuda"])
def test_public_network_bf16_map_messages_forward_and_backward(device):
    if device == "cuda" and (not torch.cuda.is_available() or not torch.cuda.is_bf16_supported()):
        pytest.skip("requires a CUDA device with BF16 support")
    torch.manual_seed(0)
    cfg = UnifiedNetConfig(dim=32, ctx_layers=1, combat_layers=1, heads=4, observation_schema=p.SCHEMA_ID)
    net = UnifiedNet(cfg).to(device)
    batch = collate([p.encode(p.from_simulator(rc)) for rc in (initial(), combat())]).to(device)
    assert batch.edge_src.numel() > 0
    # Reproduce autocast's mixed map-message dtypes even on CPUs without BF16
    # matrix backward support. CUDA exercises actual autocast for the whole net.
    if device == "cpu":
        for projection in (net.down, net.up):
            projection.register_forward_hook(lambda module, args, output: output.to(torch.bfloat16))
    net.eval()
    with torch.no_grad(), torch.autocast(device, dtype=torch.bfloat16, enabled=device == "cuda"):
        sampled = net(batch)
    assert torch.isfinite(sampled["logp"][batch.cmask]).all()
    assert torch.isfinite(sampled["value"]).all()
    net.train()
    with torch.autocast(device, dtype=torch.bfloat16, enabled=device == "cuda"):
        output = net(batch)
        loss = -output["logp"][:, 0].float().mean() + output["value"].float().square().mean()
    assert torch.isfinite(loss)
    loss.backward()
    for projection in (net.down, net.up):
        grad = projection.weight.grad
        assert grad is not None and torch.isfinite(grad).all() and grad.abs().sum() > 0
    for parameter in net.parameters():
        if parameter.grad is not None:
            assert torch.isfinite(parameter.grad).all()


def test_full_differences_are_json_serializable_and_candidate_indices_are_checked():
    state=p.from_simulator(initial());other=deepcopy(state);other.facts["player"]["gold"]+=1
    assert "public.player.gold" in json.dumps(p.differences(state,other))
    other.actions=other.actions[:-1]
    json.dumps(p.differences(state,other))
    with pytest.raises(IndexError):p.candidate_handle(state,-1)


def test_old_native_subset_cannot_be_claimed_as_full_observation():
    with pytest.raises(p.ObservationCoverageError,match="publicObservation"):
        p.from_native({},projection=project_simulator(initial(),sim))


def test_observation_caches_match_uncached_results_and_keep_types_exact():
    """Speed caches (2026-11-18) must not change facts or tensors and must hand out copies."""
    from parity.semantic import SimulatorCatalog, _REPO_ROOT
    rc=combat();raw=sim.public_model_state(rc);raw["eventPage"]=None
    projection=project_simulator(rc,sim)
    p._CARD_CACHE.clear();p._ROW_CACHE.clear()
    cold_state=p._common(deepcopy(raw),projection,"simulator");cold=p.encode(cold_state)
    warm_state=p._common(deepcopy(raw),projection,"simulator");warm=p.encode(warm_state)
    assert p._CARD_CACHE and p._ROW_CACHE,"second pass must actually use the caches"
    assert p.differences(cold_state,warm_state)==[] and repr(cold_state.facts)==repr(warm_state.facts)
    equal_encoding(cold,warm)
    for i,card in enumerate(raw["cards"]):
        assert p._card_cached(card,"simulator","x")[0]==p._card(card,"simulator","x")
    # Returned cards are copies: mutating one (as _common does for knownTop/choices) cannot leak.
    first=p._card_cached(raw["cards"][0],"simulator","x")[0];first["knownTopPosition"]=7
    assert p._card_cached(raw["cards"][0],"simulator","x")[0]["knownTopPosition"]==-1
    # bool and int are equal in Python but encode differently (x/1 vs x/10): keys must differ.
    as_bool=dict(raw["cards"][0],retain=True);as_int=dict(raw["cards"][0],retain=1)
    card_bool=p._card_cached(as_bool,"simulator","x")[0];card_int=p._card_cached(as_int,"simulator","x")[0]
    assert type(card_bool["retain"]) is bool and type(card_int["retain"]) is int
    row_bool=np.zeros(p.NUM,np.float32);row_int=np.zeros(p.NUM,np.float32)
    p._card_row(card_bool,row_bool);p._card_row(card_int,row_int)
    reference=np.zeros(p.NUM,np.float32);p._fill_card_row(card_int,reference)
    np.testing.assert_array_equal(row_int,reference)
    assert not np.array_equal(row_bool,row_int)
    # The parsed simulator card catalog is reused but identical to a fresh parse.
    assert SimulatorCatalog.from_repo() is SimulatorCatalog.from_repo()
    assert SimulatorCatalog.from_repo().cards==SimulatorCatalog._parse(_REPO_ROOT).cards


def test_v16_ancient_enchantments_are_public_and_use_appended_feature_slots():
    """Nutritious Soup / Pael's Claw enchantments: visible cost, keywords and one-hot slots 238+."""
    import json
    from pathlib import Path
    lock = json.loads((Path(__file__).resolve().parents[2] / "sim/content/registry_identity_lock.json").read_text())
    relic = {e["key"]: e["id"] for e in lock["categories"]["RELIC"]}
    rc = initial()
    assert rc.add_relic(relic["NUTRITIOUS_SOUP"]) and rc.add_relic(relic["PAELS_CLAW"])
    state = p.from_simulator(rc)
    deck = [c for c in state.facts["cards"] if c["pile"] == "deck"]
    strikes = [c for c in deck if c["modelId"] == "CARD.STRIKE_IRONCLAD"]
    defends = [c for c in deck if c["modelId"] == "CARD.DEFEND_IRONCLAD"]
    assert strikes and defends
    for c in strikes:
        assert c["enchantment"][0] == "ENCHANTMENT.TEZCATARAS_EMBER"
        assert c["cost"] == 0 and c["baseCost"] == 0 and "Eternal" in c["keywords"]
    for c in defends:
        assert c["enchantment"][:2] == ("ENCHANTMENT.GOOPY", 1) and "Exhaust" in c["keywords"]
    obs = p.encode(state)
    rows = [obs.num[i] for i in range(len(obs.kind)) if int(obs.kind[i]) == 2]  # deck cards
    ember = p.ENCHANTMENTS.index("TEZCATARAS_EMBER")
    goopy = p.ENCHANTMENTS.index("GOOPY")
    assert p._enchantment_offset(ember) == 240 and p._enchantment_offset(goopy) == 238
    assert p._enchantment_offset(p.ENCHANTMENTS.index("ROYALLY_APPROVED")) == 74  # old slots unchanged
    assert sum(int(r[240]) for r in rows) == len(strikes) and sum(int(r[238]) for r in rows) == len(defends)
    assert all(r[56:75].sum() == 0 for r in rows)  # no collision with the original one-hot block


def test_v18_fur_coat_marks_are_public_map_quests_in_appended_slot():
    """Fur Coat's 8 marked Monster/Elite points: MapPoint.Quests -> map row slot 17 (16 = Spoils Map)."""
    import json
    from pathlib import Path
    lock = json.loads((Path(__file__).resolve().parents[2] / "sim/content/registry_identity_lock.json").read_text())
    relic = {e["key"]: e["id"] for e in lock["categories"]["RELIC"]}
    rc = initial()
    before = p.encode(p.from_simulator(rc))
    assert rc.add_relic(relic["FUR_COAT"])
    state = p.from_simulator(rc)
    marked = [pt for pt in state.facts["map"] if "RELIC.FUR_COAT" in pt["quests"]]
    assert len(marked) == 8 and all(pt["type"] in ("Monster", "Elite") for pt in marked)
    obs = p.encode(state)
    rows = [obs.num[i] for i in range(len(obs.kind)) if int(obs.kind[i]) == 5]
    assert sum(int(r[17]) for r in rows) == 8 and all(int(r[16]) == 0 for r in rows)
    old = [before.num[i] for i in range(len(before.kind)) if int(before.kind[i]) == 5]
    assert all(int(r[17]) == 0 for r in old)


def _catalog_maps():
    from pathlib import Path
    lock = json.loads((Path(__file__).resolve().parents[2] / "sim/content/registry_identity_lock.json").read_text())
    cats = {cat: {e["key"]: e["id"] for e in items} for cat, items in lock["categories"].items()}
    rc = initial()
    ev_ids = {}
    for eid in range(100):
        copy = rc.clone()
        if copy.begin_event(eid) and copy.event_name:
            ev_ids[copy.event_name] = eid
    return cats, ev_ids


def test_all_ancients_route_via_neow_relic_and_expose_dynamic_relic_hints():
    """全部 8 位先古均走 neow_relic 路线直接指向遗物实体本身，并导出先古遗物动态附带卡牌/遗物/职业池。"""
    from parity.action_contract import ANCIENT_EVENTS, ANCIENT_MODELS, native_screen
    cats, ev_ids = _catalog_maps()
    assert set(ANCIENT_EVENTS) == {"NEOW", "DARV", "OROBAS", "PAEL", "TEZCATARA", "NONUPEIPE", "TANX", "VAKUU"}
    for model_id in ANCIENT_MODELS:
        assert native_screen({"screen": "NEventRoom", "surfaceModelId": model_id}) == "neow"

    seen_dusty = seen_sea_glass = seen_touch = seen_tooth = False
    for ancient in sorted(ANCIENT_EVENTS):
        for seed_idx in range(24):
            rc = sim.RunContext()
            rc.init_seed(f"ANC_{ancient}_{seed_idx}", 10)
            assert rc.begin_event(ev_ids[ancient])
            state = p.from_simulator(rc)
            obs = p.encode(state)
            assert float(np.max(np.abs(obs.num))) <= 6.0 and float(np.max(np.abs(obs.cand_num))) <= 6.0
            relic_actions = [(i, a) for i, a in enumerate(state.actions) if a.key.kind == "neow_relic"]
            assert len(relic_actions) == 3, f"{ancient} should expose 3 neow_relic options"
            assert not any(a.key.kind == "event_option" for a in state.actions)
            for idx, act in relic_actions:
                r_name = act.key.args[0]
                t1 = int(obs.cand_t1[idx])
                assert t1 >= 0 and int(obs.kind[t1]) == 8, f"{ancient}:{r_name} cand_t1 must point to RELIC offer entity"
                opt_info = state.facts["eventOptions"].get("RELIC." + r_name)
                if r_name == "DUSTY_TOME":
                    seen_dusty = True
                    assert opt_info is not None and opt_info["card"] is not None
                    assert opt_info["card"]["upgrade"] >= 1
                    t2 = int(obs.cand_t2[idx])
                    assert t2 >= 0 and int(obs.kind[t2]) == 7
                elif r_name == "SEA_GLASS":
                    seen_sea_glass = True
                    assert opt_info is not None and opt_info["characterPool"] in p._CHARACTER_POOLS
                    pool_slice = obs.cand_num[idx, p.EVENT_HINT_OFFSET + 9 : p.EVENT_HINT_OFFSET + 14]
                    assert float(pool_slice.sum()) == 1.0
                elif r_name == "TOUCH_OF_OROBAS":
                    seen_touch = True
                    assert opt_info is not None and opt_info["relic"] == "RELIC.BLACK_BLOOD"
                    t2 = int(obs.cand_t2[idx])
                    assert t2 >= 0 and int(obs.kind[t2]) == 8
                elif r_name == "ARCHAIC_TOOTH":
                    seen_tooth = True
                    assert opt_info is not None and opt_info["card"] is not None
                    assert opt_info["card"]["modelId"] == "CARD.BREAK"
                    t2 = int(obs.cand_t2[idx])
                    assert t2 >= 0 and int(obs.kind[t2]) == 7
            # 选中任一先古遗物后：若挂起选牌则进入 card_selection，若直接进入结束页则走 neow_proceed 而非 event_proceed
            assert p.step_simulator(rc, state, relic_actions[0][0])
            if rc.screen == sim.RunScreen.EVENT and rc.event_page == 127 and not rc.card_grid_kind and not rc.event_card_selection:
                after = p.from_simulator(rc)
                assert any(a.key.kind == "neow_proceed" for a in after.actions)
    assert seen_dusty and seen_sea_glass and seen_touch and seen_tooth


def test_dynamic_and_static_event_options_link_visible_items_without_nosl_leak():
    """核验普通事件动态/静态物品直连、WOOD_CARVINGS 正确顺序及隐藏随机不泄漏（NoSL）。"""
    cats, ev_ids = _catalog_maps()
    relic_id = cats["RELIC"]
    pot_id = cats["POTION"]

    # 1. WELCOME_TO_WONGOS：FEATURED_ITEM 暴露具体稀有遗物，BARGAIN_BIN 绝不泄露未揭晓普通遗物
    rc = initial()
    assert rc.add_relic(relic_id["OLD_COIN"])  # +300 金币，解锁全部三档选项
    assert rc.begin_event(ev_ids["WELCOME_TO_WONGOS"])
    state = p.from_simulator(rc)
    obs = p.encode(state)
    by_opt = {a.key.args[1]: (i, a) for i, a in enumerate(state.actions) if a.key.kind == "event_option"}
    feat_idx, _ = by_opt["WELCOME_TO_WONGOS.pages.INITIAL.options.FEATURED_ITEM"]
    bin_idx, _ = by_opt["WELCOME_TO_WONGOS.pages.INITIAL.options.BARGAIN_BIN"]
    feat_info = state.facts["eventOptions"]["WELCOME_TO_WONGOS.pages.INITIAL.options.FEATURED_ITEM"]
    assert feat_info["relic"].startswith("RELIC.") and feat_info["goldDelta"] == -200
    assert int(obs.kind[int(obs.cand_t1[feat_idx])]) == 8
    assert obs.cand_num[feat_idx, p.EVENT_HINT_OFFSET] == 1.0 and obs.cand_num[feat_idx, p.EVENT_HINT_OFFSET + 1] == 1.0
    bin_info = state.facts["eventOptions"]["WELCOME_TO_WONGOS.pages.INITIAL.options.BARGAIN_BIN"]
    assert bin_info["relic"] is None and bin_info["goldDelta"] == -100
    assert int(obs.kind[int(obs.cand_t1[bin_idx])]) == 11  # 无公开物品时仍指向事件实体本身

    # 2. SLIPPERY_BRIDGE：OVERCOME 暴露将失去的具体牌组卡牌并标 loseCard，HOLD_ON 暴露动态掉血
    rc = initial()
    assert rc.begin_event(ev_ids["SLIPPERY_BRIDGE"])
    state = p.from_simulator(rc)
    obs = p.encode(state)
    by_opt = {a.key.args[1]: i for i, a in enumerate(state.actions) if a.key.kind == "event_option"}
    ov_idx = by_opt["SLIPPERY_BRIDGE.pages.INITIAL.options.OVERCOME"]
    hold_idx = by_opt["SLIPPERY_BRIDGE.pages.INITIAL.options.HOLD_ON_0"]
    ov_info = state.facts["eventOptions"]["SLIPPERY_BRIDGE.pages.INITIAL.options.OVERCOME"]
    assert ov_info["card"] is not None and ov_info["loseCard"] is True
    assert int(obs.kind[int(obs.cand_t1[ov_idx])]) == 7
    assert obs.cand_num[ov_idx, p.EVENT_HINT_OFFSET + 2] == 1.0  # t1 失去卡牌标志
    assert state.facts["eventOptions"]["SLIPPERY_BRIDGE.pages.INITIAL.options.HOLD_ON_0"]["hpDelta"] == -3
    assert obs.cand_num[hold_idx, p.EVENT_HINT_OFFSET + 5] < 0   # hpDelta 在 base + 5

    # 3. RELIC_TRADER：同时连线获得的新遗物（cand_t1, kind=8）与失去的已有遗物（cand_t2, kind=3）
    rc = initial()
    for k in ("VAJRA", "ANCHOR", "BAG_OF_MARBLES"):
        assert rc.add_relic(relic_id[k])
    assert rc.begin_event(ev_ids["RELIC_TRADER"])
    state = p.from_simulator(rc)
    obs = p.encode(state)
    top_idx = next(i for i, a in enumerate(state.actions) if a.key.args[1].endswith(".TOP"))
    top_info = state.facts["eventOptions"]["RELIC_TRADER.pages.INITIAL.options.TOP"]
    assert top_info["relic"].startswith("RELIC.") and top_info["loseRelic"].startswith("RELIC.")
    assert int(obs.kind[int(obs.cand_t1[top_idx])]) == 8
    assert int(obs.kind[int(obs.cand_t2[top_idx])]) == 3
    assert obs.cand_num[top_idx, p.EVENT_HINT_OFFSET + 3] == 1.0

    # 4. WOOD_CARVINGS：核验修正后的首屏顺序 BIRD(Peck) / SNAKE(Slither) / TORUS(ToricToughness)
    rc = initial()
    assert rc.begin_event(ev_ids["WOOD_CARVINGS"])
    state = p.from_simulator(rc)
    obs = p.encode(state)
    ev_opts = state.facts["eventOptions"]
    assert ev_opts["WOOD_CARVINGS.pages.INITIAL.options.BIRD"]["cardId"] == "CARD.PECK"
    assert ev_opts["WOOD_CARVINGS.pages.INITIAL.options.SNAKE"]["enchantment"] == "ENCHANTMENT.SLITHER"
    assert ev_opts["WOOD_CARVINGS.pages.INITIAL.options.TORUS"]["cardId"] == "CARD.TORIC_TOUGHNESS"
    assert float(np.max(np.abs(obs.num))) <= 6.0 and float(np.max(np.abs(obs.cand_num))) <= 6.0

    # 5. STONE_OF_ALL_TIME：LIFT 直接指向将被喝掉的药水槽位实体（kind=4）
    rc = initial()
    rc.add_potion(pot_id["FIRE_POTION"])
    assert rc.begin_event(ev_ids["STONE_OF_ALL_TIME"])
    state = p.from_simulator(rc)
    obs = p.encode(state)
    lift_idx = next(i for i, a in enumerate(state.actions) if a.key.args[1].endswith(".LIFT"))
    lift_info = state.facts["eventOptions"]["STONE_OF_ALL_TIME.pages.INITIAL.options.LIFT"]
    assert lift_info["potion"] == "POTION.FIRE_POTION" and lift_info["potionSlot"] == 0 and lift_info["maxHpDelta"] == 10
    assert int(obs.kind[int(obs.cand_t1[lift_idx])]) == 4
    assert obs.cand_num[lift_idx, p.EVENT_HINT_OFFSET + 2] == 1.0  # t1 为消耗掉的药水
    assert obs.cand_num[lift_idx, p.EVENT_HINT_OFFSET + 6] > 0     # maxHpDelta 在 base + 6


def test_potions_usable_and_discardable_in_and_out_of_combat():
    """核验模型在战斗内与战斗外均具备使用药水（use_potion）和丢弃药水（discard_potion）的能力，且受事件锁约束。"""
    cats, ev_ids = _catalog_maps()
    pot_id = cats["POTION"]

    # 1. 局外（地图界面）：ANY_TIME 药水（FRUIT_JUICE）可使用也可丢弃；COMBAT_ONLY 药水（FIRE_POTION）仅可丢弃不可使用
    rc = initial()
    state0 = p.from_simulator(rc)
    neow_pick = next(i for i, a in enumerate(state0.actions) if a.key.kind == "neow_relic" and a.key.args[0] == "GOLDEN_PEARL")
    assert p.step_simulator(rc, state0, neow_pick)
    while rc.screen == sim.RunScreen.EVENT:
        st = p.from_simulator(rc)
        assert p.step_simulator(rc, st, 0)
    assert rc.screen == sim.RunScreen.MAP
    rc.add_potion(pot_id["FRUIT_JUICE"])  # 槽 0：战斗内外皆可用
    rc.add_potion(pot_id["FIRE_POTION"])  # 槽 1：仅战斗中可用
    map_state = p.from_simulator(rc)
    map_obs = p.encode(map_state)
    use_acts = [(i, a) for i, a in enumerate(map_state.actions) if a.key.kind == "use_potion"]
    disc_acts = [(i, a) for i, a in enumerate(map_state.actions) if a.key.kind == "discard_potion"]
    assert [a.key.args[:2] for _, a in use_acts] == [(0, "FRUIT_JUICE")]
    assert sorted(a.key.args for _, a in disc_acts) == [(0, "FRUIT_JUICE"), (1, "FIRE_POTION")]
    for idx, _ in use_acts + disc_acts:
        assert int(map_obs.kind[int(map_obs.cand_t1[idx])]) == 4  # 均指向玩家药水槽实体

    # 实际在局外喝掉 FRUIT_JUICE（最大血量 +5），并在局外丢弃槽 1 的 FIRE_POTION
    old_max_hp = rc.max_hp
    assert p.step_simulator(rc, map_state, use_acts[0][0])
    assert rc.max_hp == old_max_hp + 5
    map_state2 = p.from_simulator(rc)
    disc_fire = next(i for i, a in enumerate(map_state2.actions) if a.key.kind == "discard_potion" and a.key.args == (1, "FIRE_POTION"))
    assert p.step_simulator(rc, map_state2, disc_fire)
    assert rc.potions == []

    # 2. 禁止动药水的事件（STONE_OF_ALL_TIME）：原生 CanUseOrRemovePotions=false，不暴露 use_potion / discard_potion
    rc_lock = rc.clone()
    rc_lock.add_potion(pot_id["FRUIT_JUICE"])
    assert rc_lock.begin_event(ev_ids["STONE_OF_ALL_TIME"])
    lock_state = p.from_simulator(rc_lock)
    assert not any(a.key.kind in ("use_potion", "discard_potion") for a in lock_state.actions)

    # 3. 战斗内：进战斗前在局外装入 ANY_TIME 与目标型 COMBAT_ONLY 药水，进战后均可使用且均可丢弃
    rc_c = rc.clone()
    rc_c.add_potion(pot_id["BLOOD_POTION"])
    rc_c.add_potion(pot_id["FIRE_POTION"])
    move_st = p.from_simulator(rc_c)
    move_idx = next(i for i, a in enumerate(move_st.actions) if a.key.kind == "move")
    assert p.step_simulator(rc_c, move_st, move_idx)
    assert rc_c.screen == sim.RunScreen.COMBAT
    c_state = p.from_simulator(rc_c)
    c_obs = p.encode(c_state)
    c_use = [(i, a) for i, a in enumerate(c_state.actions) if a.key.kind == "use_potion"]
    c_disc = [(i, a) for i, a in enumerate(c_state.actions) if a.key.kind == "discard_potion"]
    assert any(a.key.args[:2] == (0, "BLOOD_POTION") for _, a in c_use)
    fire_uses = [(i, a) for i, a in c_use if a.key.args[:2] == (1, "FIRE_POTION")]
    assert fire_uses
    for idx, _ in fire_uses:
        assert int(c_obs.kind[int(c_obs.cand_t1[idx])]) == 24  # 战斗中玩家药水槽实体为 kind=24
        assert int(c_obs.kind[int(c_obs.cand_t2[idx])]) == 22  # 指向目标敌人实体 kind=22
    assert sorted(a.key.args for _, a in c_disc) == [(0, "BLOOD_POTION"), (1, "FIRE_POTION")]

