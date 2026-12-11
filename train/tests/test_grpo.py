"""DEVLOG 85: forked GRPO next to whole-run PPO (fork_rollout.py, grpo.py; plan: docs/plan.md section 8)."""
import json
import random

import numpy as np
import pytest

from spire_rl import fork_rollout as F
from spire_rl.grpo import fork_advantage


def test_stage_boundaries():
    assert [F.stage_of(0, 0), F.stage_of(1, 1), F.stage_of(2, 2), F.stage_of(2, 3), F.stage_of(2, 4)] == [0, 1, 2, 3, 3]


def test_fork_advantage_matches_the_plan_example():
    """Two options tried 4 times: A always passes with V 0.2; B passes twice with V 0.8.
    alpha = 0 (pass rate C) prefers A; alpha = 1 (long-run Y, death = 0) prefers B."""
    p = np.array([0.5, 0.5])
    c = np.array([1.0, 0.5])                      # A: 4/4, B: 2/4
    y = np.array([0.2, (0.8 + 0.8 + 0 + 0) / 4])  # A 0.2, B 0.4
    ac, ay = fork_advantage(c, p), fork_advantage(y, p)
    assert ac[0] > 0 > ac[1] and ay[1] > 0 > ay[0]
    assert np.isclose((p * ac).sum(), 0) and np.isclose((p * ac * ac).sum(), 1)   # p-weighted mean 0, std 1
    assert not fork_advantage(np.array([1.0, 1.0, 1.0]), np.array([0.2, 0.3, 0.5])).any()   # same score: no gradient


def test_fork_advantage_min_std_does_not_blow_up_tiny_differences():
    """DEVLOG 90: C is a return now; a gap far below one floor (0.01) must not become a unit-size advantage."""
    p = np.array([0.5, 0.5])
    tiny = np.array([0.0201, 0.0200])
    assert np.allclose(np.abs(fork_advantage(tiny, p)), 1.0)                  # plain: amplified to +-1
    small = fork_advantage(tiny, p, 0.01)
    assert np.allclose(small, [0.005, -0.005])                                 # floored: kept small
    big = np.array([0.30, 0.10])                                              # a real gap: unchanged
    assert np.allclose(fork_advantage(big, p, 0.01), fork_advantage(big, p))


def test_root_sampler_draws_stages_evenly():
    s = F.RootSampler(0, capacity=4)
    for i in range(200):
        s.offer(0, lambda i=i: ("act1", i))
    s.offer(3, lambda: ("final", 0))
    assert s.seen[0] == 200 and len(s.res[0]) == 4
    got = s.take(2)
    assert sorted(x[0] for x in got) == ["act1", "final"]          # the rare stage is not drowned
    assert s.take(1) == [] and s.seen == [0, 0, 0, 0]               # cleared after each round


def _roots(seed=8801, need=1, limit=400):
    """Play random full games with a ForkGame and collect fork roots."""
    sampler = F.RootSampler(seed, capacity=64)
    g = F.ForkGame(seed, 10, sampler=sampler)
    rng = random.Random(seed)
    step = g.next_decision()
    for _ in range(limit):
        if sum(len(r) for r in sampler.res) >= need:
            break
        step = g.act(int(rng.choice(np.flatnonzero(step.allowed))))
    roots = [r for res in sampler.res for r in res]
    assert len(roots) >= need
    return roots


def _play(branch, out, rng, limit=3000):
    for _ in range(limit):
        if out[0] == "done":
            return out[1]
        out = branch.act(int(rng.choice(np.flatnonzero(out[2]))))
    raise AssertionError("branch did not finish")


def test_branch_restores_checks_and_replays_deterministically():
    root = _roots()[0]
    assert F.MIN_ALLOWED <= root.allowed.sum() <= F.MAX_ALLOWED
    action = int(np.flatnonzero(root.allowed)[0])
    finals = []
    for _ in range(2):          # same snapshot, same first action, same policy choices -> same game
        b = F.Branch(root, 0, action, 3000)
        out = b.start()
        assert "decide" not in b.driver.__dict__                     # a clean driver, no root hook
        r = _play(b, out, random.Random(5))
        assert r["status"] == "ok" and r["reached"] in (0, 1) and isinstance(r["C"], float)
        finals.append((r["reason"], r["decisions"], int(b.rc.floor), int(b.rc.hp)))
    assert finals[0] == finals[1]
    bad = F.Root(**{**root.__dict__, "digest": b"x" * 16})
    assert F.Branch(bad, 0, action, 100).start()[1]["reason"] == "restore_mismatch"


def test_branch_timeout_is_missing_not_death():
    root = _roots()[0]
    b = F.Branch(root, 0, int(np.flatnonzero(root.allowed)[0]), 0)
    out = b.start()
    assert out[0] == "done" and out[1]["status"] in ("missing", "ok")
    if out[1]["status"] == "missing":
        assert out[1]["reason"] == "timeout" and out[1]["C"] is None and out[1]["reached"] is None


def test_branch_stops_at_the_stage_boundary():
    """A root whose recorded act is one lower (stage 0/1) or with three bosses beaten (stage 2) is
    already past its end: the first state reached is the boundary, scored C = 1 with a V input."""
    root = _roots()[0]
    action = int(np.flatnonzero(root.allowed)[0])
    early = F.Root(**{**root.__dict__, "act": root.act - 1, "stage": 0})
    r = F.Branch(early, 0, action, 3000).start()[1]
    assert r["status"] == "ok" and r["reason"] == "boundary" and r["reached"] == 1 and r["boot"] is not None
    assert isinstance(r["C"], float)            # the return so far; the trainer adds V(boot)
    boss = F.Root(**{**root.__dict__, "stage": 2, "bosses": 3})
    r = F.Branch(boss, 0, action, 3000).start()[1]
    assert r["reason"] == "boundary" and r["reached"] == 1
    final = F.Root(**{**root.__dict__, "stage": 3, "bosses": 3})   # stage 3 ends only with a win
    b = F.Branch(final, 0, action, 3000)
    out = b.start()
    assert out[0] == "decide" or out[1]["reason"] != "boundary"


def test_branch_score_is_the_run_reward_from_the_root():
    """DEVLOG 90: a branch scores C with the same reward as the whole game. Dying in act 1 with the default
    weights: +0.01 per floor climbed, and the HP potential falls from the root's value to 0."""
    import zlib
    from spire_rl.sim import sim
    roots = _roots(need=3)
    died = 0
    for k, root in enumerate(roots[:3]):
        rc = sim.RunContext(); rc.restore(zlib.decompress(root.snapshot))
        floor0, phi0 = int(rc.floor), 0.05 * int(rc.hp) / max(1, int(rc.max_hp))
        for action in np.flatnonzero(root.allowed):
            b = F.Branch(root, k, int(action), 3000)
            r = _play(b, b.start(), random.Random(int(action)))
            if r["reason"] == "died":
                died += 1
                assert abs(r["C"] - (0.01 * (int(b.rc.floor) - floor0) - phi0)) < 1e-9
            old = F.Branch(root, k, int(action), 3000, {"relic": 0.02})       # weights reach the branch
            assert old.reward.weights["relic"] == 0.02
    assert died


def test_fork_phase_runs_every_action_m_times():
    roots = _roots(need=2)[:2]
    phase = F.ForkPhase(roots, 3, 4, 3000)
    rng = random.Random(0)
    pending, results, done = phase.begin()
    while not done:
        pending, res, done = phase.act([int(rng.choice(np.flatnonzero(x[1]))) if x else -1 for x in pending])
        results += res
    want = sorted((rid, int(a)) for rid, r in enumerate(roots) for a in np.flatnonzero(r.allowed) for _ in range(3))
    assert sorted((r["root"], r["action"]) for r in results) == want


# ------------------------------------------------------------------------------- trainer side
torch = pytest.importorskip("torch")
ARGS = ["--dim", "32", "--ctx-layers", "1", "--combat-layers", "1", "--heads", "2", "--workers", "1",
        "--games", "4", "--samples", "64", "--minibatch", "32", "--micro", "16", "--infer-batch", "16",
        "--device", "cpu"]


def test_parse_defaults_and_alpha_range():
    from spire_rl import grpo
    a = grpo.parse(["--run", "x"] + ARGS)
    assert a.gamma_floor == 1.0 and a.credit == "two-level" and a.fork_alpha is None and a.fork
    assert grpo.parse(["--run", "x", "--gamma-floor", "0.99"]).gamma_floor == 0.99
    with pytest.raises(SystemExit):
        grpo.parse(["--run", "x", "--fork-alpha", "1.5"])
    with pytest.raises(SystemExit):
        grpo.parse(["--run", "x", "--fork-alpha", "-0.1"])


def test_alpha_is_manual_and_logged_across_resumes(tmp_path):
    from spire_rl import grpo
    run = ["--run", str(tmp_path / "run")] + ARGS + ["--fork-roots", "0", "--no-async"]
    grpo.main(run + ["--max-updates", "1"])                          # new run: 0
    grpo.main(run + ["--max-updates", "2", "--fork-alpha", "0.1"])   # explicit change
    grpo.main(run + ["--max-updates", "3"])                          # omitted: keep 0.1
    grpo.main(run + ["--max-updates", "4", "--fork-alpha", "0"])     # explicit 0 is a change too
    changes = [json.loads(x)["fork_alpha_change"] for x in (tmp_path / "run" / "log.jsonl").read_text().splitlines()
               if "fork_alpha_change" in x]
    assert [(c["update"], c["old"], c["new"]) for c in changes] == [(0, None, 0.0), (1, 0.0, 0.1), (3, 0.1, 0.0)]
    ck = torch.load(tmp_path / "run" / "latest.pt", weights_only=False)
    assert ck["fork_alpha"] == 0.0 and len(ck["fork_alpha_history"]) == 3


def _trainer(tmp_path, alpha):
    from spire_rl import grpo
    t = grpo.GRPOTrainer(grpo.parse(["--run", str(tmp_path / f"a{alpha}")] + ARGS + ["--fork-alpha", str(alpha)]))
    torch.manual_seed(0)
    return t


def _fork_batch(roots, adv_c, adv_y):
    p, ac, ay = [], [], []
    for r in roots:
        acts = np.flatnonzero(r.allowed)
        full = lambda v: (lambda z: (z.__setitem__(acts, v), z)[1])(np.zeros(len(r.allowed), np.float32))
        p.append(full(np.full(len(acts), 1.0 / len(acts))))
        ac.append(full(adv_c(len(acts)))); ay.append(full(adv_y(len(acts))))
    return {"obs": [r.obs for r in roots], "allowed": [r.allowed for r in roots], "p": p, "adv_c": ac,
            "adv_y": ay, "w": np.ones(len(roots), np.float32), "stage": [0] * len(roots)}


def _grad(t, fork):
    t.net.zero_grad(set_to_none=True)
    t._fork, t._fork_perm, t._fork_acc = fork, {}, None
    t.minibatch_extra(0, 0, 1)
    return torch.cat([p.grad.flatten() for p in t.net.parameters() if p.grad is not None]) \
        if any(p.grad is not None for p in t.net.parameters()) else torch.zeros(1)


def test_alpha_ends_use_only_their_own_score(tmp_path):
    roots = _roots(need=3)[:3]
    signal = lambda k: np.linspace(-1, 1, k).astype(np.float32)
    zero = lambda k: np.zeros(k, np.float32)
    t0, t1 = _trainer(tmp_path, 0.0), _trainer(tmp_path, 1.0)
    t1.net.load_state_dict(t0.net.state_dict())
    assert _grad(t0, _fork_batch(roots, zero, signal)).abs().max() == 0      # alpha 0: Y ignored
    assert _grad(t1, _fork_batch(roots, signal, zero)).abs().max() == 0      # alpha 1: C ignored
    g0 = _grad(t0, _fork_batch(roots, signal, zero))
    g1 = _grad(t1, _fork_batch(roots, zero, signal))
    assert g0.abs().max() > 0 and torch.allclose(g0, g1)                     # same signal, same gradient
    assert _grad(t0, _fork_batch(roots, zero, zero)).abs().max() == 0        # tied group: no gradient


def test_grpo_smoke_with_forks(tmp_path):
    from spire_rl import grpo
    grpo.main(["--run", str(tmp_path / "run")] + ARGS + ["--fork-roots", "2", "--fork-m", "1",
                                                         "--fork-max-decisions", "400", "--max-updates", "2"])
    log = [x for x in map(json.loads, (tmp_path / "run" / "log.jsonl").read_text().splitlines()) if "update" in x]
    assert [x["update"] for x in log] == [1, 2]
    for x in log:
        f = x["fork"]
        assert f["alpha"] == 0.0 and f["roots"] >= 1 and f["branches"] >= f["roots"] * 2
        assert set(f["stages"]) == set(F.STAGE_NAMES) and f["seconds"] > 0


def test_no_fork_uses_the_plain_pool(tmp_path):
    from spire_rl import grpo
    from spire_rl.rollout import Pool
    t = grpo.GRPOTrainer(grpo.parse(["--run", str(tmp_path / "r")] + ARGS + ["--no-fork"]))
    pool = t.make_pool(1)
    try:
        assert type(pool) is Pool
    finally:
        pool.close()
