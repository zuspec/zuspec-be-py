"""Every constraint feature documented in zuspec-dataclasses, on both
backends, checked against the constraint evaluated as Python.

The native (default) backend solves them all. The Python backend may refuse
some -- listed in PYTHON_GAPS -- but neither may return values that break the
constraint.
"""
import pytest

pytest.importorskip("dv_solve")

from zuspec.be.py.solver._core_solve import RandomizationError
from zuspec.be.py.solver.backend.native_backend import NativeSolverBackend
from zuspec.be.py.solver.backend.python_backend import PythonSolverBackend

from feature_cases import C, StateField

_NATIVE = NativeSolverBackend()
pytestmark = pytest.mark.skipif(not _NATIVE.available, reason="dv-solve library not found")

SEEDS = range(1, 21)

# What the Python backend refuses (an error, never a wrong value), and why.
PYTHON_GAPS = {
    "Slices": "no bit slices",
    "SubNeg": "answers UNSAT: its temporaries do not follow Python integers",
    "Nested": "answers UNSAT on most seeds (as SubNeg)",
    "Big": "answers UNSAT (as SubNeg)",
    "SignedView": "no unary minus",
    "Sext": "no unary minus",
    "SignedField": "no unary minus",
    "StateField": "does not read non-rand fields",
    "U64": "no '**'",
    "U64Sum": "no '**'",
    "FloorDiv": "no unary minus",
}


@pytest.mark.parametrize("name", sorted(C))
def test_native(name):
    cls, check = C[name]
    for seed in SEEDS:
        obj = cls()
        _NATIVE.randomize(obj, seed=seed)
        assert check(obj), (name, seed, vars(obj))


@pytest.mark.parametrize("name", sorted(C))
def test_python(name):
    cls, check = C[name]
    be = PythonSolverBackend()
    for seed in SEEDS:
        obj = cls()
        try:
            be.randomize(obj, seed=seed)
        except RandomizationError:
            if name in PYTHON_GAPS:
                continue
            raise
        assert check(obj), (name, seed, vars(obj))


def test_non_rand_field_is_read_each_call():
    """`a < self.limit` with limit changed between calls: each call uses the
    value then (the problem is cached per value, not per class)."""
    for limit in (10, 3, 200, 3, 1):
        obj = StateField()
        obj.limit = limit
        _NATIVE.randomize(obj, seed=limit)
        assert obj.a < limit and obj.limit == limit


def test_randc_cycles_per_object():
    """A randc field takes every value of its range once per cycle, per
    object (IEEE 1800 18.4.2), as with the Python backend."""
    from feature_cases import Randc
    for obj in (Randc(), Randc()):
        got = []
        for seed in range(1, 13):
            _NATIVE.randomize(obj, seed=seed)
            got.append(obj.a)
        for c in range(3):
            assert sorted(got[4 * c:4 * c + 4]) == [0, 1, 2, 3], got


def test_dist_follows_its_weights():
    """zdc.dist(t, {0: 40, 1: 30, 2: 20, 3: 10}) over 2000 seeds."""
    from feature_cases import Dist
    n = [0] * 4
    for seed in range(2000):
        obj = Dist()
        _NATIVE.randomize(obj, seed=seed)
        n[obj.t] += 1
    for v, w in enumerate((40, 30, 20, 10)):
        assert abs(n[v] / 2000 - w / 100) < 0.05, n
