"""FEATURE_VERSION 14: the map keeps only the current point and what can still be reached (DEVLOG 77)."""
import ast
from pathlib import Path


def _load():
    # Pure-Python helper; load it without importing numpy so it also runs on a bare interpreter.
    src = (Path(__file__).resolve().parents[1] / "spire_rl/public_obs.py").read_text()
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "reachable_map_points")
    ns = {}
    exec(compile(ast.Module([fn], []), "public_obs.py", "exec"), ns)
    return ns["reachable_map_points"]


reachable = _load()


def P(row, col, children=(), current=False):
    return {"row": row, "col": col, "current": current,
            "children": [{"row": r, "col": c} for r, c in children]}


# row 1: (1,0) (1,2) ; row 2: (2,0) (2,1) (2,2) ; row 3: (3,1)
MAP = [P(1, 0, [(2, 0), (2, 1)]), P(1, 2, [(2, 2)]), P(2, 0, [(3, 1)]), P(2, 1, [(3, 1)]), P(2, 2, [(3, 1)]), P(3, 1)]


def with_current(row, col):
    return [dict(p, current=(p["row"], p["col"]) == (row, col)) for p in MAP]


def test_act_start_keeps_everything():
    assert reachable(MAP, []) == {(p["row"], p["col"]) for p in MAP}


def test_keeps_current_and_descendants_only():
    assert reachable(with_current(1, 2), []) == {(1, 2), (2, 2), (3, 1)}
    assert reachable(with_current(2, 0), []) == {(2, 0), (3, 1)}
    assert reachable(with_current(3, 1), []) == {(3, 1)}


def test_winged_boots_with_charges_keep_every_later_row():
    boots = [{"modelId": "RELIC.WINGED_BOOTS", "counterVisible": True}]
    assert reachable(with_current(1, 2), boots) == {(1, 2), (2, 0), (2, 1), (2, 2), (3, 1)}
    used_up = [{"modelId": "RELIC.WINGED_BOOTS", "counterVisible": False}]
    assert reachable(with_current(1, 2), used_up) == {(1, 2), (2, 2), (3, 1)}


def test_legal_move_targets_are_always_kept():
    assert (2, 0) in reachable(with_current(1, 2), [], {(2, 0)})
    assert (3, 1) in reachable(with_current(1, 2), [], {(2, 0)})
