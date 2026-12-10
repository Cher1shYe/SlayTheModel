"""DEVLOG 77: collate_packed (straight from the sparse form) must equal collate(unpack(...)) bit for bit."""
import dataclasses
import random

import numpy as np
import torch

from spire_rl import net as N
from spire_rl import public_obs as p
from spire_rl import rollout
from spire_rl.sim import sim


def _samples(seeds=(4101, 4102, 4103), steps=500):
    """Packed observations from random play: every screen kind, in and out of combat."""
    out = []
    for seed in seeds:
        rng = random.Random(seed)
        rc = sim.RunContext(); rc.init(seed, 10)
        for _ in range(steps):
            if rc.is_terminal:
                break
            s = p.from_simulator(rc)
            if not s.actions:
                break
            out.append(rollout.pack(p.encode(s)))
            plays = [i for i, a in enumerate(s.actions) if a.key.kind == "play"]
            p.step_simulator(rc, s, rng.choice(plays) if plays and rng.random() < 0.8 else rng.randrange(len(s.actions)))
    return out


def _same(a, b):
    for f in dataclasses.fields(N.UBatch):
        x, y = getattr(a, f.name), getattr(b, f.name)
        if x is None or y is None:
            assert x is None and y is None, f.name
            continue
        assert x.dtype == y.dtype and x.shape == y.shape, (f.name, x.dtype, y.dtype, x.shape, y.shape)
        assert torch.equal(x, y), f.name


def test_packed_collate_is_bit_identical():
    samples = _samples()
    assert sum(d["in_combat"] for d in samples) > 50 and sum(not d["in_combat"] for d in samples) > 50
    rng = random.Random(0)
    batches = [samples[:1], samples[-1:], samples[:64], samples]
    batches += [rng.sample(samples, min(len(samples), n)) for n in (2, 7, 33, 128)]
    for batch in batches:
        for pad_to in (1, 16):
            _same(N.collate([rollout.unpack(d) for d in batch], pad_to=pad_to),
                  N.collate_packed(batch, pad_to=pad_to))


def test_trainer_uses_packed_collate_by_default():
    from spire_rl import ppo
    assert ppo.parse(["--run", "x"]).collate == "packed"
    assert ppo.parse(["--run", "x", "--collate", "unpack"]).collate == "unpack"


def test_packed_collate_is_faster_than_unpack():
    """Not a strict benchmark; guards against an accidental slow path (e.g. a Python per-value loop)."""
    import time
    samples = _samples(seeds=(4104,), steps=300)
    batch = (samples * 4)[:256]
    t0 = time.perf_counter()
    for _ in range(3):
        N.collate([rollout.unpack(d) for d in batch], pad_to=16)
    t1 = time.perf_counter()
    for _ in range(3):
        N.collate_packed(batch, pad_to=16)
    t2 = time.perf_counter()
    print(f"unpack+collate {1e3 * (t1 - t0) / 3:.1f} ms, collate_packed {1e3 * (t2 - t1) / 3:.1f} ms for 256 samples")
    assert t2 - t1 < t1 - t0
