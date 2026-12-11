"""Policy/value network for in-combat and out-of-combat decisions. Input: ``obs.UObs``.

Starting point for the new network (written 2026-11-16 for the unified network with the
act-boss value head; kept through the 2026-11-18 cleanup, to be reworked for PPO with
dense rewards, docs/plan.md).

Two parts, one network:
* **run context** (deck, relics, map with its edges, boss, offers, GLOBAL, ...): entity
  embeddings -> one round of message passing along map edges -> Transformer encoder.
  Out of combat this is the whole observation. In combat it is constant for the fight, so
  its encoding can be computed once per combat and reused for every search leaf
  (``encode_context`` + ``forward(..., ctx=...)``).
* **combat** (player, hand, piles, monsters, ...; in combat only): a learned summary token
  plus the combat entities; Transformer decoder layers = self-attention among them +
  cross-attention to the run context. Out of combat only the summary token is present.
No positional encodings: both parts are sets. The GLOBAL row (patched with the current HP
and potions in a fight) and the combat PLAYER row go straight into the heads (lesson of
run small-b-d1: the policy ignored HP when it was only one entity among many).

Heads:
* policy: one score per legal candidate (action type + candidate numerics + the encoded
  entities it points at, with the state vector); softmax over candidates.
* value ``q`` (3 probabilities, never discounted):
    q[0] = P(beat this act's boss)                 (act 3 at A10: both bosses)
    q[1] = P(beat the next act | this act passed)
    q[2] = P(beat the act after | both passed)
* combat auxiliary (in combat only, helps the trunk): death logit, HP left / max HP,
  potions used.
* ``value`` (scalar, 2026-11-20): expected remaining dense reward for PPO (docs/plan.md 6.2).
  ``q`` stays as an auxiliary output.

``combine`` turns q into the decision value U with per-act rewards r and cross-act weights
w applied only at use time:
  act 1: U = q0 (r1 + w1 q1 (r2 + w2 r3 q2)); act 2: U = q0 (r2 + w2 r3 q1); act 3: U = r3 q0.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import torch
import torch.nn as nn

from . import obs as uo


@dataclass
class UnifiedNetConfig:
    dim: int = 128
    ctx_layers: int = 3
    combat_layers: int = 2
    heads: int = 4
    ff_mult: int = 4
    dropout: float = 0.0
    observation_schema: str = "legacy"
    value_hidden: bool = False      # training-only value input; the policy never reads it
    effects: bool = True            # structured effects (DEVLOG 84); only used with observation_schema="spire.public/1"


@dataclass
class ValueWeights:
    """Per-act rewards and cross-act weights (user 2026-11-16: r3 = 3, w1 = 0.2, w2 = 0.5)."""
    r: tuple = (1.0, 1.0, 3.0)
    w: tuple = (0.2, 0.5)


@dataclass
class UBatch:
    kind: torch.Tensor        # [B, M] run-context entities
    ids: torch.Tensor
    num: torch.Tensor         # [B, M, NUM]
    mask: torch.Tensor        # [B, M]
    edge_src: torch.Tensor    # [E] flat index into B*M
    edge_dst: torch.Tensor
    c_kind: torch.Tensor      # [B, K] combat entities (position 0 = summary token slot)
    c_ids: torch.Tensor
    c_num: torch.Tensor       # [B, K, NUM]
    c_mask: torch.Tensor      # [B, K] (position 0 always valid)
    global_row: torch.Tensor  # [B, MACRO_NUM]
    player_row: torch.Tensor  # [B, COMBAT_NUM]
    in_combat: torch.Tensor   # [B] float
    act: torch.Tensor         # [B] long
    ctype: torch.Tensor       # [B, C]
    ct1: torch.Tensor         # [B, C] index into cat(context, combat) = [0, M + K), -1 = none
    ct2: torch.Tensor
    cnum: torch.Tensor        # [B, C, CAND_NUM]
    cmask: torch.Tensor       # [B, C]
    hidden: torch.Tensor | None = None  # [B, HIDDEN_CARDS] value-only hidden input
    cand_eff: torch.Tensor | None = None  # [B, C] effect-table owner of an event option, 0 = none

    def to(self, device, non_blocking: bool = False) -> "UBatch":
        return UBatch(**{k: None if v is None else v.to(device, non_blocking=non_blocking)
                         for k, v in self.__dict__.items()})

    def pin_memory(self) -> "UBatch":
        """将 CPU 张量锁页（pinned memory），使后续 .to(cuda, non_blocking=True) 真正异步传输。"""
        return UBatch(**{k: None if v is None else v.pin_memory()
                         for k, v in self.__dict__.items()})


_OFFS = {}


def _schema(name):
    if name == "legacy":
        return uo
    if name == "spire.public/1":
        from . import public_obs
        return public_obs
    raise ValueError(f"unknown observation schema: {name}")


def _offsets(name="legacy") -> np.ndarray:
    if name not in _OFFS:
        _OFFS[name] = np.concatenate([[0], np.cumsum(_schema(name).vocab_sizes())[:-1]]).astype(np.int64)
    return _OFFS[name]


def _align_up(value: int, multiple: int) -> int:
    return ((value + multiple - 1) // multiple) * multiple if multiple > 1 else value


def collate(obs: list[uo.UObs], pad_to: int = 1, pin_memory: bool = False) -> UBatch:
    """把多条单步观察拼成一个批次张量。
    - ``pad_to`` > 1（GPU 训练/推理传 16）时，把局外长度 M 和战斗长度 K 向上取整到固定步长：
      1) 避免每次小批形状都差 1～2 列导致 PyTorch CUDA 缓存池产生十多 GB 碎片并溢出到系统内存；
      2) 满足 GPU Tensor Core 与高效注意力（Cutlass SDPA）的 8/16 对齐要求，避免退化回慢速 Math 注意力。
      纯局外批次（k_raw == 1，只有 1 个 summary token）最多只对齐到 8，避免白算长序列。
    - 动作候选数 ``c_max`` 保持本批真实最大值，不在有效候选外多填多余的 -inf 列。"""
    names = {getattr(o, "schema_id", "legacy") for o in obs}
    if len(names) != 1:
        raise ValueError("cannot mix observation schemas in one policy batch")
    name = names.pop()
    uo = _schema(name)
    offs = _offsets(name)
    b = len(obs)
    m_raw = max(1, max(o.n_ctx for o in obs))
    k_raw = 1 + max(len(o.kind) - o.n_ctx for o in obs)
    m_max = _align_up(m_raw, pad_to)
    k_max = (min(8, pad_to) if (pad_to > 1 and k_raw == 1) else _align_up(k_raw, pad_to))
    c_max = max(1, max(len(o.cand_type) for o in obs))
    kind = np.zeros((b, m_max), np.int64); ids = np.zeros((b, m_max), np.int64)
    num = np.zeros((b, m_max, uo.NUM), np.float32); mask = np.zeros((b, m_max), bool)
    c_kind = np.zeros((b, k_max), np.int64); c_ids = np.zeros((b, k_max), np.int64)
    c_num = np.zeros((b, k_max, uo.NUM), np.float32); c_mask = np.zeros((b, k_max), bool)
    c_mask[:, 0] = True
    ctype = np.zeros((b, c_max), np.int64); ct1 = np.full((b, c_max), -1, np.int64); ct2 = np.full((b, c_max), -1, np.int64)
    cnum = np.zeros((b, c_max, uo.CAND_NUM), np.float32); cmask = np.zeros((b, c_max), bool)
    cand_eff = np.zeros((b, c_max), np.int64)
    src, dst = [], []
    for i, o in enumerate(obs):
        m = o.n_ctx
        kind[i, :m] = o.kind[:m]; ids[i, :m] = o.id[:m] + offs[o.kind[:m]]; num[i, :m] = o.num[:m]; mask[i, :m] = True
        k = len(o.kind) - m
        if k:
            c_kind[i, 1:k + 1] = o.kind[m:]; c_ids[i, 1:k + 1] = o.id[m:] + offs[o.kind[m:]]
            c_num[i, 1:k + 1] = o.num[m:]; c_mask[i, 1:k + 1] = True
        remap = lambda t: np.where(t < 0, -1, np.where(t < m, t, m_max + 1 + (t - m)))
        q = len(o.cand_type)
        ctype[i, :q] = o.cand_type; ct1[i, :q] = remap(o.cand_t1); ct2[i, :q] = remap(o.cand_t2)
        cnum[i, :q] = o.cand_num; cmask[i, :q] = True
        if getattr(o, "cand_eff", None) is not None: cand_eff[i, :q] = o.cand_eff
        if len(o.edges):
            src.append(o.edges[:, 0] + i * m_max); dst.append(o.edges[:, 1] + i * m_max)
    t = torch.from_numpy
    e_src = t(np.concatenate(src)) if src else torch.zeros(0, dtype=torch.long)
    e_dst = t(np.concatenate(dst)) if dst else torch.zeros(0, dtype=torch.long)
    out = UBatch(t(kind), t(ids), t(num), t(mask), e_src, e_dst, t(c_kind), t(c_ids), t(c_num), t(c_mask),
                 t(np.stack([o.global_row for o in obs])), t(np.stack([o.player_row for o in obs])),
                 torch.tensor([float(o.in_combat) for o in obs]), torch.tensor([o.act for o in obs]),
                 t(ctype), t(ct1), t(ct2), t(cnum), t(cmask), cand_eff=t(cand_eff))
    return out.pin_memory() if pin_memory else out


def collate_packed(packed: list[dict], pad_to: int = 1, pin_memory: bool = False) -> UBatch:
    """Same batch as ``collate([rollout.unpack(d) for d in packed])``, built straight from the
    sparse packed form (DEVLOG 77). The unpack path first expands every sample to a dense
    [entities x NUM] array (98% zeros) and then copies it again into the padded batch; here each
    stored non-zero is written once into the batch array. The result is bit-identical (see
    tests/test_collate_packed.py); ``--collate unpack`` in ppo.py keeps the old path."""
    names = {d["schema_id"] for d in packed}
    if len(names) != 1:
        raise ValueError("cannot mix observation schemas in one policy batch")
    name = names.pop()
    uo_ = _schema(name)
    offs = _offsets(name)
    b = len(packed)
    m_raw = max(1, max(d["n_ctx"] for d in packed))
    k_raw = 1 + max(len(d["kind"]) - d["n_ctx"] for d in packed)
    m_max = _align_up(m_raw, pad_to)
    k_max = (min(8, pad_to) if (pad_to > 1 and k_raw == 1) else _align_up(k_raw, pad_to))
    c_max = max(1, max(len(d["cand_type"]) for d in packed))
    g_width = int(packed[0]["global_row"][0][0])
    p_width = int(packed[0]["player_row"][0][0])
    kind = np.zeros((b, m_max), np.int64); ids = np.zeros((b, m_max), np.int64)
    num = np.zeros((b, m_max, uo_.NUM), np.float32); mask = np.zeros((b, m_max), bool)
    c_kind = np.zeros((b, k_max), np.int64); c_ids = np.zeros((b, k_max), np.int64)
    c_num = np.zeros((b, k_max, uo_.NUM), np.float32); c_mask = np.zeros((b, k_max), bool)
    c_mask[:, 0] = True
    ctype = np.zeros((b, c_max), np.int64); ct1 = np.full((b, c_max), -1, np.int64); ct2 = np.full((b, c_max), -1, np.int64)
    cnum = np.zeros((b, c_max, uo_.CAND_NUM), np.float32); cmask = np.zeros((b, c_max), bool)
    cand_eff = np.zeros((b, c_max), np.int64)
    g_rows = np.zeros((b, g_width), np.float32); p_rows = np.zeros((b, p_width), np.float32)
    in_combat = np.zeros(b, np.float32); act = np.zeros(b, np.int64)
    src, dst = [], []
    for i, d in enumerate(packed):
        m = d["n_ctx"]
        kind_a = np.asarray(d["kind"], np.int64); id_a = np.asarray(d["id"], np.int64)
        kind[i, :m] = kind_a[:m]; ids[i, :m] = id_a[:m] + offs[kind_a[:m]]; mask[i, :m] = True
        k = len(kind_a) - m
        if k:
            c_kind[i, 1:k + 1] = kind_a[m:]; c_ids[i, 1:k + 1] = id_a[m:] + offs[kind_a[m:]]
            c_mask[i, 1:k + 1] = True
        shape, idx, vals = d["num"]
        if len(idx):
            if shape[1] != uo_.NUM:
                raise ValueError(f"entity row width {shape[1]} != schema NUM {uo_.NUM}")
            idx = idx.astype(np.int64)
            row, col = idx // shape[1], idx % shape[1]
            ctx = row < m
            num[i, row[ctx], col[ctx]] = vals[ctx]
            cmb = ~ctx
            c_num[i, row[cmb] - m + 1, col[cmb]] = vals[cmb]
        remap = lambda t: np.where(t < 0, -1, np.where(t < m, t, m_max + 1 + (t - m)))
        q = len(d["cand_type"])
        ctype[i, :q] = d["cand_type"]
        ct1[i, :q] = remap(np.asarray(d["cand_t1"])); ct2[i, :q] = remap(np.asarray(d["cand_t2"]))
        cmask[i, :q] = True
        if d.get("cand_eff") is not None: cand_eff[i, :q] = d["cand_eff"]
        shape, idx, vals = d["cand_num"]
        if len(idx):
            idx = idx.astype(np.int64)
            cnum[i, idx // shape[1], idx % shape[1]] = vals
        _, idx, vals = d["global_row"]
        g_rows[i, idx] = vals
        _, idx, vals = d["player_row"]
        p_rows[i, idx] = vals
        in_combat[i] = float(d["in_combat"])
        act[i] = int(np.argmax(g_rows[i, _LEGACY_ACT0:_LEGACY_ACT0 + 3]))    # == UObs.act
        edges = d["edges"]
        if len(edges):
            src.append(edges[:, 0] + i * m_max); dst.append(edges[:, 1] + i * m_max)
    t = torch.from_numpy
    e_src = t(np.concatenate(src)) if src else torch.zeros(0, dtype=torch.long)
    e_dst = t(np.concatenate(dst)) if dst else torch.zeros(0, dtype=torch.long)
    out = UBatch(t(kind), t(ids), t(num), t(mask), e_src, e_dst, t(c_kind), t(c_ids), t(c_num), t(c_mask),
                 t(g_rows), t(p_rows), t(in_combat), t(act), t(ctype), t(ct1), t(ct2), t(cnum), t(cmask),
                 cand_eff=t(cand_eff))
    return out.pin_memory() if pin_memory else out


_LEGACY_ACT0 = uo.G_ACT0   # UObs.act reads the act one-hot at this offset for every schema


class EffectEncoder(nn.Module):
    """结构化效果表的编码（DEVLOG 84，静态表见 effect_encoding.py）。

    每条条款 = 时机 + 动作 + 对象 + 共享事件词（时机与动作各一个） + 数值（种类、变量名、常数投影）
    + 条件词 + 引用的模型嵌入；同一拥有者的条款求和后除以 sqrt(条数)。第二遍给引用的条款加上
    被引用者自己的效果（例如黑暗之拥这张牌"施加黑暗之拥能力"带上能力的"有牌被消耗时抽牌"），
    只展开一层，不会循环。输出是 [拥有者数, d] 的表：前 N_MODELS 行按模型编号，之后是事件选项。
    ``model`` 是按模型编号共享的身份嵌入：实体加它，条款的引用也用它，所以"施加某能力"的牌与
    身上的那个能力在输入上共享成分。全部随机初始化（从零训练，不需要零初始化保持旧输出）。"""

    def __init__(self, d: int, schema):
        super().__init__()
        from . import effect_encoding as ee
        tab = ee.tables()
        n = tab["sizes"]
        for name in ("owner", "when", "do", "to", "ref", "event_when", "event_do", "amount_kind", "amount_var",
                     "amount_value", "cond_word", "cond_model", "owner_scale", "owner_known"):
            # 前缀 c_：buffer 名不能与 nn.Module 的属性重名（"to" 就是 Module.to）
            self.register_buffer("c_" + name, torch.from_numpy(np.ascontiguousarray(tab[name])), persistent=False)
        self.n_owners = n["owners"]
        self.when_emb = nn.Embedding(n["when"], d)
        self.do_emb = nn.Embedding(n["do"], d)
        self.to_emb = nn.Embedding(n["to"], d)
        self.event_emb = nn.Embedding(n["event"], d, padding_idx=0)
        self.amount_kind_emb = nn.Embedding(len(ee.AMOUNT_KINDS), d)
        self.var_emb = nn.Embedding(n["var"], d, padding_idx=0)
        self.amount_proj = nn.Linear(2, d)
        self.cond_emb = nn.Embedding(n["cond"], d, padding_idx=0)
        self.model = nn.Embedding(n["models"], d, padding_idx=0)
        self.ref_proj = nn.Linear(d, d)
        self.out = nn.Sequential(nn.LayerNorm(d), nn.Linear(d, d))
        # 有条目（哪怕为空，如 Clumsy、"离开"）与没有条目（其他职业的牌、怪物）区分开
        self.known = nn.Parameter(torch.randn(d) * 0.02)
        # 实体种类 -> 该种类模型编号的类别起点（-1 = 这种实体没有模型身份，如地图点、玩家行）
        start, _, _ = ee.model_layout()
        kind_start = [start[c] if c in start else -1 for c in schema._KIND_CATEGORY]
        self.register_buffer("kind_start", torch.tensor(kind_start, dtype=torch.long), persistent=False)
        self.register_buffer("kind_offset", torch.from_numpy(_offsets(schema.SCHEMA_ID)), persistent=False)
        card_kinds = [c == "CARD" for c in schema._KIND_CATEGORY]
        self.register_buffer("card_kind", torch.tensor(card_kinds, dtype=torch.bool), persistent=False)
        # 牌上的附魔：实体行里的 one-hot 列 -> 附魔的模型编号（只对牌类实体读这些列）
        cols = [schema._enchantment_offset(i) for i in range(1, len(schema.ENCHANTMENTS))]
        models = [ee.model_index("ENCHANTMENT." + name) for name in schema.ENCHANTMENTS[1:]]
        if not all(models):
            raise ValueError("enchantment missing from public_catalog")
        self.register_buffer("ench_cols", torch.tensor(cols, dtype=torch.long), persistent=False)
        self.register_buffer("ench_models", torch.tensor(models, dtype=torch.long), persistent=False)

    def table(self) -> torch.Tensor:
        """[拥有者数, d] 效果向量（FP32）：无条款的拥有者只有"有条目"标记，没有条目的为 0。"""
        with torch.autocast(self.c_owner.device.type, enabled=False):
            c = (self.when_emb(self.c_when) + self.do_emb(self.c_do) + self.to_emb(self.c_to)
                 + self.event_emb(self.c_event_when) + self.event_emb(self.c_event_do)
                 + self.amount_kind_emb(self.c_amount_kind) + self.var_emb(self.c_amount_var)
                 + self.amount_proj(self.c_amount_value)
                 + self.cond_emb(self.c_cond_word).sum(1) + self.model(self.c_cond_model).sum(1)
                 + self.model(self.c_ref))
            scale = self.c_owner_scale[:, None]
            base = torch.zeros(self.n_owners, c.shape[1], device=c.device).index_add_(0, self.c_owner, c) * scale
            c = c + self.ref_proj(base[self.c_ref]) * (self.c_ref > 0)[:, None]
            eff = torch.zeros_like(base).index_add_(0, self.c_owner, c) * scale
            return self.out(eff) * (scale > 0) + self.known * self.c_owner_known[:, None]

    def entity(self, kind: torch.Tensor, ids: torch.Tensor, num: torch.Tensor, table: torch.Tensor) -> torch.Tensor:
        """加到实体嵌入上的部分：模型身份嵌入 + 效果向量（牌再加上它附魔的两项）。"""
        start = self.kind_start[kind]
        local = ids - self.kind_offset[kind]
        model = torch.where((start >= 0) & (local > 0), start + local, torch.zeros_like(ids))
        out = self.model(model) + table[model]
        # 不用 ench.any() 跳过：那会让 GPU 同步（DEVLOG 61 去掉了每小批同步）；[*, 21] @ [21, d] 很便宜
        ench = num[..., self.ench_cols].float() * self.card_kind[kind][..., None]
        return out + ench @ (self.model(self.ench_models) + table[self.ench_models])


class UnifiedNet(nn.Module):
    def __init__(self, cfg: UnifiedNetConfig | None = None):
        super().__init__()
        self.cfg = cfg = cfg or UnifiedNetConfig()
        uo = _schema(cfg.observation_schema)
        d = cfg.dim
        self.kind_emb = nn.Embedding(uo.KINDS, d)
        self.id_emb = nn.Embedding(int(sum(uo.vocab_sizes())), d)
        self.macro_proj = nn.Linear(uo.MACRO_NUM, d)
        self.combat_proj = nn.Linear(uo.COMBAT_NUM, d)
        self.in_norm = nn.LayerNorm(d)
        self.down = nn.Linear(d, d)       # parent -> child (map edges)
        self.up = nn.Linear(d, d)         # child -> parent
        enc = nn.TransformerEncoderLayer(d, cfg.heads, d * cfg.ff_mult, cfg.dropout, activation="gelu",
                                         batch_first=True, norm_first=True)
        self.ctx_encoder = nn.TransformerEncoder(enc, cfg.ctx_layers, enable_nested_tensor=False)
        self.ctx_norm = nn.LayerNorm(d)
        self.summary = nn.Parameter(torch.randn(1, 1, d) * 0.02)
        dec = nn.TransformerDecoderLayer(d, cfg.heads, d * cfg.ff_mult, cfg.dropout, activation="gelu",
                                         batch_first=True, norm_first=True)
        self.combat_decoder = nn.TransformerDecoder(dec, cfg.combat_layers)
        self.combat_norm = nn.LayerNorm(d)
        self.pool_q = nn.Parameter(torch.randn(1, 1, d) * 0.02)
        self.pool = nn.MultiheadAttention(d, cfg.heads, batch_first=True)
        self.global_proj = nn.Sequential(nn.Linear(uo.MACRO_NUM, d), nn.GELU(), nn.Linear(d, d))
        self.player_proj = nn.Sequential(nn.Linear(uo.COMBAT_NUM + 1, d), nn.GELU(), nn.Linear(d, d))
        self.state_mlp = nn.Sequential(nn.Linear(3 * d, d), nn.GELU(), nn.Linear(d, d))
        self.q_head = nn.Sequential(nn.Linear(d, d), nn.GELU(), nn.Linear(d, 3))
        self.aux_head = nn.Sequential(nn.Linear(d, d), nn.GELU(), nn.Linear(d, 3))
        self.value_head = nn.Sequential(nn.Linear(d, d), nn.GELU(), nn.Linear(d, 1))
        if cfg.value_hidden:
            from .rollout import HIDDEN_CARDS, HIDDEN_VOCAB
            self.hidden_cards = HIDDEN_CARDS
            self.hidden_emb = nn.Embedding(HIDDEN_VOCAB, 64, padding_idx=0)
            self.hidden_value = nn.Sequential(nn.Linear(d + 64 * HIDDEN_CARDS, d), nn.GELU(), nn.Linear(d, 1))
        self.type_emb = nn.Embedding(uo.CAND_TYPES, d)
        self.cnum_proj = nn.Linear(uo.CAND_NUM, d)
        self.effects = EffectEncoder(d, uo) if cfg.effects and cfg.observation_schema != "legacy" else None
        self.ref = nn.Parameter(torch.zeros(2, d))
        self.cand_mlp = nn.Sequential(nn.Linear(3 * d, d), nn.GELU(), nn.Linear(d, d), nn.GELU(), nn.Linear(d, 1))

    @property
    def observation_schema(self):
        """观察布局模块。不存成属性：模块对象不能被 copy.deepcopy（ppo._setup_actor 复制采样网络时会报
        "cannot pickle 'module' object"，DEVLOG 84 发现）。"""
        return _schema(self.cfg.observation_schema)

    @staticmethod
    def _fp32(module, x):
        """小规模输入投影与输出头强制用 FP32 计算：BF16 只有约 3 位十进制有效数字，
        对微小价值差（如掉 1 滴血对应 0.00125 奖励）和大 logit 容易产生舍入台阶。"""
        with torch.autocast(x.device.type, enabled=False):
            return module(x.float())

    @staticmethod
    def _body_dtype(x: torch.Tensor) -> torch.dtype:
        """当外层开启 BF16 autocast 时，让 Transformer 主干的残差流和上下文记忆也保持 BF16。
        原先残差流是 FP32，每层相加（FP32 + BF16 -> FP32）会把主干拉回 FP32，白占约 30% 激活显存并反复转类型。"""
        dev_type = x.device.type
        if dev_type in ("cuda", "cpu") and torch.is_autocast_enabled(dev_type):
            return torch.get_autocast_dtype(dev_type)
        return x.dtype

    def _embed(self, kind, ids, num, is_combat: bool = False, eff_table=None):
        """实体嵌入 = 实体大类嵌入 + 具体物品 ID 嵌入 + 数值特征线性投影
        （+ 模型身份嵌入与结构化效果向量，DEVLOG 84）。
        局外实体只走 macro_proj，战斗实体只走 combat_proj（原先两边都算一遍再丢掉一半）。"""
        uo = self.observation_schema
        numx = (self._fp32(self.combat_proj, num) if is_combat
                else self._fp32(self.macro_proj, num[..., :uo.MACRO_NUM]))
        x = self.kind_emb(kind) + self.id_emb(ids) + numx
        if self.effects is not None:
            if eff_table is None:
                eff_table = self.effects.table()
            x = x + self.effects.entity(kind, ids, num, eff_table)
        return self.in_norm(x)

    def encode_context(self, b: UBatch, eff_table=None) -> tuple[torch.Tensor, torch.Tensor]:
        """编码局外上下文 [B, M, d]（牌组、遗物、地图节点及连边消息传递、Boss、商店/事件选项）。"""
        x = self._embed(b.kind, b.ids, b.num, is_combat=False, eff_table=eff_table)
        if b.edge_src.numel():
            bsz, n, d = x.shape
            flat = x.reshape(bsz * n, d)
            ones = torch.ones(b.edge_src.shape[0], dtype=flat.dtype, device=flat.device)
            deg_dst = torch.zeros(bsz * n, dtype=flat.dtype, device=flat.device).index_add_(0, b.edge_dst, ones).clamp(min=1)[:, None]
            deg_src = torch.zeros(bsz * n, dtype=flat.dtype, device=flat.device).index_add_(0, b.edge_src, ones).clamp(min=1)[:, None]
            # Autocast 下线性层输出 BF16 而嵌入是 FP32，index_add_ 要求同类型，统一按 flat.dtype 累加。
            parent_messages = self.down(flat)[b.edge_src].to(dtype=flat.dtype)
            child_messages = self.up(flat)[b.edge_dst].to(dtype=flat.dtype)
            from_parents = torch.zeros_like(flat).index_add_(0, b.edge_dst, parent_messages) / deg_dst
            from_children = torch.zeros_like(flat).index_add_(0, b.edge_src, child_messages) / deg_src
            x = (flat + from_parents + from_children).reshape(bsz, n, d)
        body_dt = self._body_dtype(x)
        x = self.ctx_encoder(x.to(dtype=body_dt), src_key_padding_mask=~b.mask)
        return self.ctx_norm(x).to(dtype=body_dt).masked_fill(~b.mask[..., None], 0.0), b.mask

    def forward(self, b: UBatch, ctx: tuple[torch.Tensor, torch.Tensor] | None = None,
                need_aux: bool = True) -> dict:
        """前向传播：局外编码 -> 战斗解码（自注意 + 交叉注意局外）-> 汇总成局面向量 s -> 候选动作打分与价值估计。
        ``need_aux=False`` 时跳过 aux_head 辅助头，节省算力。
        DEVLOG 88：``outcome`` 总是输出：q_head 的三个对数几率 = 过第一幕、过第二幕、通关的概率（sigmoid 后）。
        它和奖励无关，按每局实际结果训练（ppo.outcome_targets）。"""
        if ctx is not None and self.cfg.observation_schema != "legacy":
            raise ValueError("public context includes live visible relic/selection state; recompute it for each decision")
        eff_table = self.effects.table() if self.effects is not None else None
        cx, cmask_ctx = self.encode_context(b, eff_table) if ctx is None else ctx
        body_dt = cx.dtype
        summary = self.summary.to(dtype=body_dt).expand(b.c_kind.shape[0], -1, -1)
        if b.c_kind.shape[1] > 1:
            y_rest = self._embed(b.c_kind[:, 1:], b.c_ids[:, 1:], b.c_num[:, 1:], is_combat=True,
                                 eff_table=eff_table).to(dtype=body_dt)
            y = torch.cat([summary, y_rest], 1)
        else:
            y = summary
        y = self.combat_decoder(y, cx, tgt_key_padding_mask=~b.c_mask, memory_key_padding_mask=~cmask_ctx)
        y = self.combat_norm(y).to(dtype=body_dt).masked_fill(~b.c_mask[..., None], 0.0)
        x = torch.cat([cx, y], 1)
        xmask = torch.cat([cmask_ctx, b.c_mask], 1)
        pooled, _ = self.pool(self.pool_q.to(dtype=body_dt).expand(x.shape[0], -1, -1), x, x,
                              key_padding_mask=~xmask, need_weights=False)
        player = torch.cat([b.player_row, b.in_combat[:, None]], -1)
        s = self._fp32(self.state_mlp, torch.cat([pooled[:, 0].float(), self._fp32(self.global_proj, b.global_row),
                                                  self._fp32(self.player_proj, player)], -1))

        def gather(t):
            g = torch.gather(x, 1, t.clamp(min=0)[..., None].expand(-1, -1, x.shape[-1]))
            return (g * (t >= 0)[..., None]).float()
        cand = (self.type_emb(b.ctype) + self._fp32(self.cnum_proj, b.cnum) + gather(b.ct1) + gather(b.ct2)
                + (b.ct1 >= 0)[..., None] * self.ref[0] + (b.ct2 >= 0)[..., None] * self.ref[1])
        if eff_table is not None and b.cand_eff is not None:
            cand = cand + eff_table[b.cand_eff]          # event / ancient option effects (row 0 = none = 0)
        sc = s[:, None].expand_as(cand)
        scores = self._fp32(self.cand_mlp, torch.cat((cand, sc, cand * sc), -1))[..., 0]
        logp = torch.log_softmax(scores.masked_fill(~b.cmask, float("-inf")), -1)
        value = self._fp32(self.value_head, s)[..., 0]
        if self.cfg.value_hidden:       # 只进价值头，策略打分 logp 完全读不到隐藏信息（严守 NoSL）
            h = b.hidden if b.hidden is not None else torch.zeros(s.shape[0], self.hidden_cards, dtype=torch.long, device=s.device)
            e = self.hidden_emb(h).flatten(1).to(dtype=s.dtype)
            value = value + self._fp32(self.hidden_value, torch.cat([s, e], -1))[..., 0]
        outcome = self._fp32(self.q_head, s)
        out = {"logp": logp, "value": value, "outcome": outcome}
        if need_aux:
            out["q_logit"] = outcome
            out["aux"] = self._fp32(self.aux_head, s)
        return out


def combine(q: torch.Tensor, act: torch.Tensor, vw: ValueWeights = ValueWeights()) -> torch.Tensor:
    """Decision value U from q = [B, 3] probabilities and the act index (0, 1, 2)."""
    r1, r2, r3 = vw.r
    w1, w2 = vw.w
    q0, q1, q2 = q[:, 0], q[:, 1], q[:, 2]
    u1 = q0 * (r1 + w1 * q1 * (r2 + w2 * r3 * q2))
    u2 = q0 * (r2 + w2 * r3 * q1)
    u3 = r3 * q0
    return torch.where(act == 0, u1, torch.where(act == 1, u2, u3))


def count_params(net: nn.Module) -> int:
    return sum(p.numel() for p in net.parameters())


def save(path, net: UnifiedNet, extra: dict | None = None) -> None:
    from .sim import sim
    schema = _schema(net.cfg.observation_schema)
    torch.save({"format": "spire_rl.unified/1", "config": asdict(net.cfg), "state": net.state_dict(),
                "macro_obs_version": int(sim.MACRO_OBS_VERSION), "combat_obs_version": int(sim.COMBAT_OBS_VERSION),
                "public_catalog_sha256": getattr(schema, "CATALOG_SHA256", None),
                "public_feature_version": getattr(schema, "FEATURE_VERSION", None),
                "ruleset": sim.ENGINE_RULESET_ID, "extra": extra or {}}, path)


def load(path, device="cpu") -> UnifiedNet:
    from .sim import sim
    p = torch.load(path, map_location="cpu", weights_only=False)
    schema_name = p.get("config", {}).get("observation_schema", "legacy")
    schema = _schema(schema_name)
    if (p.get("format") != "spire_rl.unified/1" or (schema_name == "legacy" and
            (p.get("macro_obs_version") != int(sim.MACRO_OBS_VERSION)
             or p.get("combat_obs_version") != int(sim.COMBAT_OBS_VERSION))) or
            (schema_name != "legacy" and (p.get("public_catalog_sha256") != schema.CATALOG_SHA256
                                          or p.get("public_feature_version") != schema.FEATURE_VERSION))):
        raise ValueError(f"{path}: not a unified net for the current observation versions")
    net = UnifiedNet(UnifiedNetConfig(**p["config"]))
    net.load_state_dict(p["state"])
    return net.to(device).eval()
