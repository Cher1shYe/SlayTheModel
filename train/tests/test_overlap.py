"""DEVLOG 77: overlapped sampling (two worker groups in turn) must collect exactly the batch the
lockstep loop collects when the policy is deterministic."""
import numpy as np

from spire_rl import ppo
from spire_rl.rollout import Pool


def _first_allowed(self, packed, allowed, hidden=None, outcome=False):
    n = len(packed)
    act = np.array([int(np.flatnonzero(a)[0]) for a in allowed], np.int64)
    # A value that depends on the state, so GAE/targets are compared on real numbers.
    val = np.array([len(x["kind"]) / 100.0 for x in packed], np.float32)
    if outcome:     # DEVLOG 88: state-dependent outcome probabilities, so their targets are compared too
        prob = np.stack([val, val / 2, val / 4], 1).astype(np.float32)
        return act, np.zeros(n, np.float32), val, prob
    return act, np.zeros(n, np.float32), val


def _collect(tmp_path, overlap, monkeypatch):
    args = ppo.parse(["--run", str(tmp_path / ("o" if overlap else "l")), "--size", "tiny", "--workers", "2",
                      "--games", "3", "--samples", "60", "--device", "cpu", "--practice", "0"]
                     + ([] if overlap else ["--no-overlap"]))
    monkeypatch.setattr(ppo.Trainer, "policy", _first_allowed)
    t = ppo.Trainer(args)
    pool = Pool(args.workers, args.games, 11, args.ascension, None, 0.0, False)
    try:
        steps = pool.reset()
        batch, finished, steps, _ = t.collect(pool, steps)
        batch2, _, _, _ = t.collect(pool, steps)        # a second batch continues the same games
    finally:
        pool.close()
    return batch, batch2, finished


def _same_packed(a, b):
    assert a.keys() == b.keys()
    for k in a:
        x, y = a[k], b[k]
        if isinstance(x, tuple):
            assert x[0] == y[0] and np.array_equal(x[1], y[1]) and np.array_equal(x[2], y[2]), k
        elif isinstance(x, np.ndarray):
            assert np.array_equal(x, y), k
        else:
            assert x == y, k


def test_overlap_collects_the_same_batch_as_lockstep(tmp_path, monkeypatch):
    lock = _collect(tmp_path, False, monkeypatch)
    over = _collect(tmp_path, True, monkeypatch)
    assert len(lock[2]) == len(over[2])
    for bl, bo in ((lock[0], over[0]), (lock[1], over[1])):
        for k in ("act", "logp", "adv", "ret", "val", "combat", "out_t", "out_m"):
            assert np.array_equal(bl[k], bo[k]), k
        assert len(bl["obs"]) == len(bo["obs"]) == 60
        for x, y in zip(bl["obs"], bo["obs"]):
            _same_packed(x, y)
        for x, y in zip(bl["allowed"], bo["allowed"]):
            assert np.array_equal(x, y)


def test_halves_split_workers_in_order():
    class _P:
        conns = [None] * 6
    assert Pool.halves(_P()) == [[0, 1, 2], [3, 4, 5]]
    _P.conns = [None]
    assert Pool.halves(_P()) == [[0]]


def _run_recording(tmp_path, name, extra, monkeypatch):
    """Three updates through ppo.main with a weight-independent policy; record what learn() sees."""
    seen = []

    def fake_learn(self, batch):
        seen.append({k: batch[k] for k in ("act", "adv", "ret", "val", "combat")} | {"obs": batch["obs"]})
        return {"kl": 0.0, "entropy": 0.0}

    monkeypatch.setattr(ppo.Trainer, "policy", _first_allowed)
    monkeypatch.setattr(ppo.Trainer, "learn", fake_learn)
    ppo.main(["--run", str(tmp_path / name), "--dim", "32", "--ctx-layers", "1", "--combat-layers", "1",
              "--heads", "2", "--workers", "2", "--games", "3", "--samples", "48", "--device", "cpu",
              "--practice", "0", "--max-updates", "3"] + extra)
    import json
    log = [json.loads(x) for x in (tmp_path / name / "log.jsonl").read_text().splitlines()]
    return seen, log


def test_async_feeds_learn_the_same_batches_as_serial(tmp_path, monkeypatch):
    """Sampling in a background thread while learning must not change which batches learn() gets,
    nor their order (with a policy that does not depend on the weights)."""
    serial, log_s = _run_recording(tmp_path, "serial", ["--no-async"], monkeypatch)
    par, log_a = _run_recording(tmp_path, "async", [], monkeypatch)
    assert len(serial) == len(par) == 3
    assert [x["async"] for x in log_s] == [False] * 3 and [x["async"] for x in log_a] == [True] * 3
    assert all({"samples_per_s", "collect_wait_s"} <= set(x) for x in log_a)
    for bs, ba in zip(serial, par):
        for k in ("act", "adv", "ret", "val", "combat"):
            assert np.array_equal(bs[k], ba[k]), k
        for x, y in zip(bs["obs"], ba["obs"]):
            _same_packed(x, y)


def test_actor_copy_is_separate_and_syncs(tmp_path):
    import torch
    args = ppo.parse(["--run", str(tmp_path / "r"), "--dim", "32", "--ctx-layers", "1", "--combat-layers", "1",
                      "--heads", "2", "--device", "cpu"])
    t = ppo.Trainer(args)
    t._setup_actor()
    with torch.no_grad():
        for p_ in t.net.parameters():
            p_.add_(0.1)
    t.vnorm.update(np.array([1.0, 2.0, 3.0]))
    assert not all(torch.equal(x, y) for x, y in zip(t.actor.parameters(), t.net.parameters()))
    assert t.actor_vnorm.mean != t.vnorm.mean
    t._sync_actor()
    assert all(torch.equal(x, y) for x, y in zip(t.actor.parameters(), t.net.parameters()))
    assert t.actor_vnorm.mean == t.vnorm.mean and t.actor_vnorm.std == t.vnorm.std
    assert not any(p_.requires_grad for p_ in t.actor.parameters())


def test_kl_early_stop_counts_from_the_lagged_start(tmp_path):
    """Serial: no baseline (kl_lag 0). Async: the KL measured before the first optimizer step is the baseline."""
    from spire_rl import public_obs as p
    from spire_rl import rollout
    from spire_rl.sim import sim
    import random
    rc = sim.RunContext(); rc.init(77, 10)
    obs, allowed = [], []
    rng = random.Random(1)
    while len(obs) < 32:
        s = p.from_simulator(rc)
        obs.append(rollout.pack(p.encode(s))); allowed.append(np.ones(len(s.actions), bool))
        p.step_simulator(rc, s, rng.randrange(len(s.actions)))
    n = len(obs)
    batch = {"obs": obs, "allowed": allowed, "act": np.zeros(n, np.int64),
             "logp": np.zeros(n, np.float32),     # behaviour policy "certain": lag KL = mean(-log p) >= 0
             "adv": np.random.default_rng(0).standard_normal(n).astype(np.float32),
             "ret": np.zeros(n, np.float32), "val": np.zeros(n, np.float32), "combat": np.zeros(n, bool)}
    base = ["--dim", "32", "--ctx-layers", "1", "--combat-layers", "1", "--heads", "2", "--device", "cpu",
            "--minibatch", "8", "--micro", "8", "--target-kl", "0.05"]
    import torch
    torch.manual_seed(0); np.random.seed(0)
    t = ppo.Trainer(ppo.parse(["--run", str(tmp_path / "s")] + base))
    st = t.learn(dict(batch))
    assert st["kl_lag"] == 0.0
    assert st["kl_stop"]          # serial rule: the lag alone already exceeds target_kl, it stops early
    torch.manual_seed(0); np.random.seed(0)
    t2 = ppo.Trainer(ppo.parse(["--run", str(tmp_path / "a")] + base + ["--kl-lag-cap", "100"]))
    t2._setup_actor()
    st2 = t2.learn(dict(batch))
    assert st2["kl_lag"] > 0.05 and st2["kl_lag"] <= st2["kl_max"]
    assert st2["optimizer_steps"] > st["optimizer_steps"]       # async: only the update's own drift counts
    if st2["kl_stop_at"]:
        assert st2["kl_stop_at"]["kl"] > st2["kl_lag"] + 0.05
    # DEVLOG 90: by default at most --kl-lag-cap (0.03) of the lag is forgiven; a huge lag stops after one step
    torch.manual_seed(0); np.random.seed(0)
    t3 = ppo.Trainer(ppo.parse(["--run", str(tmp_path / "c")] + base))
    t3._setup_actor()
    st3 = t3.learn(dict(batch))
    assert t3.args.kl_lag_cap == 0.03 and st3["kl_lag"] > 0.08
    assert st3["kl_stop"] and st3["optimizer_steps"] == 1 and st3["kl_stop_at"]["kl"] > 0.03 + 0.05
