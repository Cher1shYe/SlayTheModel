"""把结构化效果表 public_effects.json 变成网络可读的静态整数表（DEVLOG 84）。

效果只取决于物品身份（卡牌、能力、遗物、药水、附魔）或事件选项文字键，与局面无关，所以整张表
在网络里每次前向算一遍（约 1,300 条条款），再按实体身份查表加到实体嵌入上，不增加实体数，
观察张量也不变（只多了候选动作的选项编号 cand_eff）。原生端只要能给出同样的模型 ID 和选项键
就能用同一份表，不依赖模拟器状态。

编号约定：
* 模型编号 model index：0 = 无；其余按 public_catalog.json 的 models 类别顺序连续排列
  （类别起点 + 类别内 1 起的编号，与 public_obs._IDS 相同）。同一张牌在牌组、手牌、抽牌堆
  里是不同的实体种类、各有自己的 id 嵌入，但模型编号相同，共享效果向量和模型嵌入。
* 拥有者编号 owner：模型编号，或 N_MODELS + 选项序号（事件 / 先古选项）。
* 条款：时机 when、动作 do、对象 to、引用 ref（模型编号）、数值（种类 const / var / stacks、
  变量名、数值）、条件 if（"键=值" 词，值是模型 ID 的再给模型编号）。
* 共享事件词 EVENTS：把"产生某件事的动作"和"响应这件事的时机"映射到同一个词（例如
  exhaust_chosen 与 card_exhausted 都是 exhaust），网络里共用一个嵌入，产生方和响应方在
  输入上就有共同成分（用户 2026-12-09 同意的设计）。
"""
from __future__ import annotations

import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path

import numpy as np

from .public_effects import catalog, option_effect_key

_CATALOG_PATH = Path(__file__).with_name("public_catalog.json")
EFFECTS_SHA256 = hashlib.sha256(Path(__file__).with_name("public_effects.json").read_bytes()).hexdigest()

# 共享事件词：动作（do）与时机（when）指向同一件事时用同一个词。只是给网络的先验，不参与规则。
EVENTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # 事件词: (响应它的时机 when, 产生它的动作 do)
    "exhaust": (("card_exhausted",), ("exhaust_chosen", "exhaust_cards", "exhaust_after_play")),
    "draw": (("card_drawn", "hand_emptied"), ("draw", "hand_draw_add", "discard_and_redraw")),
    "block": (("block_gained",), ("gain_block", "block_gain_add", "block_gain_mult", "double_block_gain")),
    "block_cleared": (("block_cleared",), ("keep_block", "keep_block_up_to")),
    "power": (("power_applied", "self_applied"), ("apply_power",)),
    "hp_loss": (("damaged", "unblocked_damage_taken"), ("lose_hp", "take_damage")),
    "attack_hit": (("hit_by_attack", "attack_unblocked", "attack_fully_blocked", "block_broken"), ("deal_damage",)),
    "card_play": (("card_played", "attack_played", "card_about_to_play"),
                  ("autoplay_card", "autoplay_hand", "play_count_add", "replay_add")),
    "card_created": (("card_enters_combat",), ("generate_card", "add_copy_to_hand", "add_card")),
    "deck_add": (("card_added_to_deck",), ("copy_to_deck", "offer_card_reward")),
    "potion": (("potion_used",), ("gain_potion", "fill_potion_slots", "offer_potion", "force_potion_reward")),
    "gold": (("gold_gained",), ("gain_gold", "add_gold_reward")),
    "heal": (("rest_heal",), ("heal", "rest_heal_add")),
    "relic": (("obtained",), ("gain_relic", "offer_relic", "replace_relic")),
    "rewards": (("card_reward_created", "rewards_created"), ("extra_card_option", "reroll_card_reward")),
    "shop": (("shop_created", "item_purchased"), ("price_mult", "restock_shop", "buy_everything")),
    "rest": (("rest_site",), ("rest_option_add", "rest_extra_option")),
    "combat": (("combat_start", "combat_won"), ("start_combat",)),
    "death": (("enemy_died", "ally_died", "self_died", "applier_died"), ("die",)),
    "shuffle": (("shuffled",), ("hand_to_draw_pile", "move_to_draw_pile")),
}
AMOUNT_KINDS = ("const", "var", "stacks")
# 条件值是模型 ID 但省略了类别前缀时按键名补上。
_COND_MODEL_PREFIX = {"enchantment": "ENCHANTMENT", "card_is": "CARD", "power_is": "POWER",
                      "card_affliction": "AFFLICTION", "relic_is": "RELIC", "potion_is": "POTION"}


def _sq(x: float, scale: float) -> float:
    """与 public_obs._sq 相同的有界压缩（FEATURE_VERSION 12 起所有数值输入 ≤ 6）。"""
    v = float(x) / scale
    a = abs(v)
    return v if a <= 1.0 else math.copysign(min(1.0 + math.log(a), 6.0), v)


@lru_cache(maxsize=1)
def _models() -> dict[str, list[str]]:
    return json.loads(_CATALOG_PATH.read_text())["models"]


@lru_cache(maxsize=1)
def model_layout() -> tuple[dict[str, int], dict[str, int], int]:
    """(类别起点, 模型 ID -> 模型编号, N_MODELS)。"""
    start, index, n = {}, {}, 1
    for category, keys in _models().items():
        start[category] = n - 1
        for i, key in enumerate(keys):
            index[key] = n + i
        n += len(keys)
    return start, index, n


def model_index(model_id: str) -> int:
    return model_layout()[1].get(model_id, 0)


@lru_cache(maxsize=1)
def option_keys() -> tuple[str, ...]:
    return tuple(sorted(catalog()["options"]))


def option_owner(opt_key: str) -> int:
    """事件 / 先古选项的拥有者编号；选项表里没有时返回 0。"""
    keys = option_keys()
    norm = option_effect_key(opt_key)
    i = int(np.searchsorted(np.asarray(keys), norm))
    if i < len(keys) and keys[i] == norm:
        return model_layout()[2] + i
    return 0


def _resolve_model(key: str, value) -> int:
    if not isinstance(value, str):
        return 0
    found = model_index(value)
    if found:
        return found
    prefix = _COND_MODEL_PREFIX.get(key)
    return model_index(prefix + "." + value) if prefix else 0


def _cond_tokens(cond: dict) -> list[tuple[str, int]]:
    """条件拆成 ("键=值" 词, 值的模型编号) 列表。列表值每个元素一个词；{"var": X} 记为 var:X。"""
    out = []
    for key in sorted(cond):
        value = cond[key]
        values = value if isinstance(value, list) else [value]
        for v in values:
            if isinstance(v, dict):
                text = ",".join(f"{k}:{v[k]}" for k in sorted(v))
            elif isinstance(v, bool):
                text = "true" if v else "false"
            else:
                text = str(v)
            out.append((f"{key}={text}", _resolve_model(key, v)))
    return out


@lru_cache(maxsize=1)
def tables() -> dict[str, object]:
    """全部条款的静态整数 / 数值表（numpy）。词表索引 0 都表示"无"。"""
    cat = catalog()
    vocab = cat["vocab"]
    when_ix = {w: i + 1 for i, w in enumerate(vocab["when"])}
    do_ix = {d: i + 1 for i, d in enumerate(vocab["do"])}
    to_ix = {t: i + 1 for i, t in enumerate(vocab["to"])}
    ev_when, ev_do = {}, {}
    for e, (event, (whens, dos)) in enumerate(sorted(EVENTS.items())):
        for w in whens:
            if w not in when_ix or w in ev_when:
                raise ValueError(f"EVENTS: unknown or repeated when {w!r}")
            ev_when[w] = e + 1
        for d in dos:
            if d not in do_ix or d in ev_do:
                raise ValueError(f"EVENTS: unknown or repeated do {d!r}")
            ev_do[d] = e + 1
    _, index, n_models = model_layout()
    owners = [(model_index(k), e) for k, e in sorted(cat["entries"].items())]
    if any(o == 0 for o, _ in owners):
        raise ValueError("public_effects entries: model id missing from public_catalog")
    owners += [(n_models + i, cat["options"][k]) for i, k in enumerate(option_keys())]
    rows, conds = [], []
    var_names = sorted({c["amount"]["var"] for _, e in owners for c in e["clauses"] if "var" in c["amount"]})
    var_ix = {v: i + 1 for i, v in enumerate(var_names)}
    cond_words = sorted({w for _, e in owners for c in e["clauses"] for w, _ in _cond_tokens(c.get("if") or {})})
    cond_ix = {w: i + 1 for i, w in enumerate(cond_words)}
    for owner, entry in owners:
        for c in entry["clauses"]:
            amount = c["amount"]
            (kind, value), = amount.items()
            ref = index.get(c["ref"], 0) if "ref" in c else 0
            if "ref" in c and ref == 0:
                raise ValueError(f"public_effects: ref {c['ref']!r} missing from public_catalog")
            numeric = (_sq(value, 10), 1.0) if kind in ("const", "stacks") else (0.0, 0.0)
            rows.append((owner, when_ix[c["when"]], do_ix[c["do"]], to_ix[c["to"]], ref,
                         ev_when.get(c["when"], 0), ev_do.get(c["do"], 0), AMOUNT_KINDS.index(kind),
                         var_ix.get(value, 0) if kind == "var" else 0) + numeric)
            conds.append(_cond_tokens(c.get("if") or {}))
    width = max(1, max(len(x) for x in conds))
    cond_word = np.zeros((len(rows), width), np.int64)
    cond_model = np.zeros((len(rows), width), np.int64)
    for i, tokens in enumerate(conds):
        for j, (word, model) in enumerate(tokens):
            cond_word[i, j], cond_model[i, j] = cond_ix[word], model
    a = np.asarray([r[:9] for r in rows], np.int64)
    n_owners = n_models + len(option_keys())
    count = np.bincount(a[:, 0], minlength=n_owners).astype(np.float32)
    known = np.zeros(n_owners, np.float32)       # has an entry, even an empty one (Clumsy, "Leave")
    known[[o for o, _ in owners]] = 1.0
    return {
        "owner": a[:, 0], "when": a[:, 1], "do": a[:, 2], "to": a[:, 3], "ref": a[:, 4],
        "event_when": a[:, 5], "event_do": a[:, 6], "amount_kind": a[:, 7], "amount_var": a[:, 8],
        "amount_value": np.asarray([r[9:] for r in rows], np.float32),
        "cond_word": cond_word, "cond_model": cond_model,
        "owner_known": known,
        "owner_scale": np.where(count > 0, 1.0 / np.sqrt(np.maximum(count, 1)), 0.0).astype(np.float32),
        "sizes": {"when": len(when_ix) + 1, "do": len(do_ix) + 1, "to": len(to_ix) + 1, "event": len(EVENTS) + 1,
                  "var": len(var_ix) + 1, "cond": len(cond_ix) + 1, "models": n_models, "owners": n_owners},
    }
