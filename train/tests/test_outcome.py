"""DEVLOG 88: outcome heads (P(clear act 1), P(clear act 2), P(win)), their targets, the rest-site forks and
the evaluation split by the estimated win probability."""
import json
import random

import numpy as np
import pytest

from spire_rl import fork_rollout as F
from spire_rl import rollout
from spire_rl.rollout import Step

torch = pytest.importorskip("torch")
from spire_rl import evaluate as E, ppo  # noqa: E402


def _step(done=False, acts=0, won=False, info_acts=None):
    info = {"acts": acts if info_acts is None else info_acts, "won": won} if done else None
    return Step(None, None, 0.0, done, info)


def test_outcome_end_labels():
    assert ppo.outcome_end(_step(True, info_acts=0)).tolist() == [0, 0, 0]          # died in act 1
    assert ppo.outcome_end(_step(True, info_acts=1)).tolist() == [1, 0, 0]          # died in act 2
    assert ppo.outcome_end(_step(True, info_acts=2, won=True)).tolist() == [1, 1, 1]
    # practice win: milestones not yet reached take the post-fight prediction
    got = ppo.outcome_end(_step(True, info_acts=1), np.array([0.9, 0.4, 0.1]))
    assert np.allclose(got, [1, 0.4, 0.1])


def test_outcome_targets_monte_carlo_and_bootstrap():
    """One game: 4 samples, act 1 cleared between t=1 and t=2, dies at t=3 (in act 2). A second game is
    cut by the end of the batch and bootstraps from the old prediction of the next state."""
    T, n = 4, 2
    prob = np.full((T, n, 3), 0.5, np.float32)
    acts = np.array([[0, 0], [0, 0], [1, 0], [1, 0]])
    done = np.zeros((T, n), bool); done[3, 0] = True
    end = np.zeros((T, n, 3), np.float32); end[3, 0] = [1, 0, 0]
    last_prob = np.array([[0.2, 0.2, 0.2], [0.7, 0.3, 0.05]], np.float32)
    tgt, mask = ppo.outcome_targets(prob, acts, done, end, last_prob, np.array([0, 0]), lam=1.0)
    assert np.allclose(tgt[:, 0], [[1, 0, 0]] * 4)
    assert mask[:, 0, 0].tolist() == [True, True, False, False]          # act 1 already cleared from t=2
    assert mask[:, 0, 1].all() and mask[:, 0, 2].all()
    assert np.allclose(tgt[:, 1], [[0.7, 0.3, 0.05]] * 4)                 # truncated: next-state prediction
    # lam < 1 mixes in the old predictions of the following states
    tgt, _ = ppo.outcome_targets(prob, acts, done, end, last_prob, np.array([0, 0]), lam=0.5)
    assert abs(tgt[2, 0, 1] - 0.25) < 1e-6      # t=2: 0.5 x old prediction 0.5 + 0.5 x terminal 0
    assert abs(tgt[1, 1, 2] - (0.5 * 0.5 + 0.5 * (0.5 * 0.5 + 0.5 * (0.5 * 0.05 + 0.5 * 0.05)))) < 1e-6


def test_outcome_targets_reset_after_a_finished_game():
    """After done, the slot holds a new game: its targets never leak into the finished one."""
    prob = np.full((3, 1, 3), 0.5, np.float32)
    acts = np.array([[1], [0], [0]])
    done = np.array([[True], [False], [False]])
    end = np.zeros((3, 1, 3), np.float32); end[0, 0] = [1, 1, 1]
    tgt, _ = ppo.outcome_targets(prob, acts, done, end, np.array([[0.1, 0.1, 0.1]]), np.array([0]))
    assert np.allclose(tgt[0, 0], [1, 1, 1]) and np.allclose(tgt[1:, 0], [[0.1, 0.1, 0.1]] * 2)


def test_trainer_logs_and_trains_outcome_heads(tmp_path):
    args = ["--run", str(tmp_path / "run"), "--dim", "32", "--ctx-layers", "1", "--combat-layers", "1",
            "--heads", "2", "--workers", "1", "--games", "4", "--samples", "64", "--minibatch", "32",
            "--micro", "16", "--epochs", "1", "--max-updates", "1", "--device", "cpu", "--practice", "0"]
    t = ppo.Trainer(ppo.parse(args))
    before = [x.detach().clone() for x in t.net.q_head.parameters()]
    t.run()
    log = [json.loads(x) for x in (tmp_path / "run" / "log.jsonl").read_text().splitlines()]
    last = log[-1]
    assert set(last["outcome"]) == {"act1", "act2", "win"} and last["outcome"]["act1"]["samples"] > 0
    assert last["outcome_loss"] is not None and last["outcome_loss"] > 0
    assert any(not torch.equal(a, b.detach()) for a, b in zip(before, t.net.q_head.parameters()))


def test_outcome_coef_zero_gives_no_head_gradient(tmp_path):
    from spire_rl import net as N
    t = ppo.Trainer(ppo.parse(["--run", str(tmp_path / "r"), "--dim", "32", "--ctx-layers", "1",
                               "--combat-layers", "1", "--heads", "2", "--workers", "1", "--games", "2",
                               "--samples", "16", "--minibatch", "16", "--micro", "16", "--epochs", "1",
                               "--device", "cpu", "--practice", "0", "--outcome-coef", "0"]))
    pool = t.make_pool(0)
    try:
        batch, *_ = t.collect(pool, pool.reset())
    finally:
        pool.close()
    assert batch["out_t"].shape == (len(batch["act"]), 3) and batch["out_m"].dtype == bool
    head = [x.detach().clone() for x in t.net.q_head.parameters()]
    t.learn(batch)
    assert all(torch.equal(a, b.detach()) for a, b in zip(head, t.net.q_head.parameters()))
    assert isinstance(t.net, N.UnifiedNet)


def test_rest_sites_are_fork_points():
    assert "rest" in F.FORK_SCREENS
    sampler = F.RootSampler(0, capacity=64)
    rng = random.Random(0)
    for seed in range(200):
        g = F.ForkGame(seed, 10, sampler=sampler)
        s = g.next_decision()
        for _ in range(400):
            if s.done or s.obs is None:
                break
            s = g.act(rng.choice(list(np.flatnonzero(s.allowed))))
        rest = [r for res in sampler.res for r in res if r.screen == "rest"]
        if rest:
            break
    assert rest, "random play never offered a rest-site root"
    r = rest[0]
    labels = [r.labels[i] for i in np.flatnonzero(r.allowed)]
    assert "rest:HEAL" in labels and "rest:SMITH" in labels
    # a smith branch restores, upgrades through the card selection and keeps playing
    smith = r.labels.index("rest:SMITH")
    out = F.Branch(r, 0, smith, 3000).start()
    assert out[0] == "decide" or out[1]["status"] == "ok"


def test_stage_report_split():
    def g(won, probs):
        return {"won": won, "stage_probs": probs}
    results = [g(False, {0: [.5, .1, .01]}),
               g(False, {0: [.5, .1, .01], 1: [1, .3, .05]}),
               g(True, {0: [.5, .1, .01], 1: [1, .6, .30], 2: [1, 1, .5], 3: [1, 1, .8]}),
               g(False, {0: [.5, .1, .01], 1: [1, .5, .20], 2: [1, 1, .4]})]
    rep = E.stage_report(results)
    assert rep["act1"] == {"reached": 4, "passed": 3, "pass_rate": 0.75}
    assert rep["act2"]["reached"] == 3 and rep["act2"]["passed"] == 2
    split = rep["act2"]["split"]
    assert split["median_p_win"] == 0.2 and split["high"] == {"games": 1, "wins": 1}
    assert split["low"] == {"games": 2, "wins": 0}
    assert rep["act3_final_boss"]["split"] == "indistinguishable" and rep["act3_final_boss"]["pass_rate"] == 1.0
